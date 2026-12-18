import asyncio
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session, joinedload

from app.audit import record_audit
from app.database import get_db
from app.models import NatMapping, User, VM
from app.routers.helpers import client_ip_from_request, serialize_nat
from app.schemas import NatMappingCreateRequest, NatMappingOut, NatMappingUpdateRequest
from app.security import get_current_user, is_personal_api_key_auth
from app.services.openwrt_client import OpenWrtError, openwrt_client
from app.services.vm_manager import _alloc_lock, allocate_wan_port

router = APIRouter(prefix="/api/v1", tags=["NAT Port Mappings"])


def _get_owned_vm(db: Session, vm_id: int, user: User) -> VM:
    vm = db.query(VM).options(joinedload(VM.nat_mappings)).filter(VM.id == vm_id).first()
    if not vm:
        raise HTTPException(status_code=404, detail="虚拟机不存在")
    if vm.user_id != user.id and (user.role != "admin" or is_personal_api_key_auth(user)):
        raise HTTPException(status_code=403, detail="无权操作其他用户的虚拟机")
    return vm


@router.get("/vms/{vm_id}/nat-mappings", response_model=list[NatMappingOut])
def list_vm_nats(vm_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    vm = _get_owned_vm(db, vm_id, user)
    return [serialize_nat(m, lan_ip=vm.lan_ip) for m in sorted(vm.nat_mappings, key=lambda x: (not x.is_ssh, x.id))]


@router.post("/vms/{vm_id}/nat-mappings", response_model=NatMappingOut, status_code=status.HTTP_201_CREATED)
async def create_vm_nat(
    vm_id: int,
    payload: NatMappingCreateRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    vm = _get_owned_vm(db, vm_id, user)
    async with _alloc_lock:
        try:
            wan_port = await allocate_wan_port(db, requested_port=payload.wan_port)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        mapping = NatMapping(
            vm_id=vm.id,
            user_id=vm.user_id,
            name=payload.name.strip(),
            protocol=payload.protocol,
            wan_port=wan_port,
            lan_port=payload.lan_port,
            is_ssh=(payload.lan_port == 22 and payload.protocol == "tcp" and vm.ssh_wan_port is None),
            uci_section=f"pve_nat_tmp_{vm.id}_{wan_port}",
        )
        db.add(mapping)
        db.flush()
        mapping.uci_section = f"pve_nat_{mapping.id}"

        try:
            await asyncio.to_thread(
                openwrt_client.upsert_redirect,
                uci_section=mapping.uci_section,
                name=f"VM{vm.vmid}-{mapping.name}",
                protocol=mapping.protocol,
                wan_port=mapping.wan_port,
                lan_ip=vm.lan_ip,
                lan_port=mapping.lan_port,
            )
        except OpenWrtError as exc:
            db.rollback()
            raise HTTPException(status_code=502, detail=f"写入 OpenWrt NAT 失败: {exc}")

        if mapping.is_ssh:
            vm.ssh_wan_port = mapping.wan_port
        db.commit()
        db.refresh(mapping)

    record_audit(
        db,
        actor_type="admin" if user.role == "admin" else "user",
        actor_id=user.username,
        action="nat.create",
        target_type="nat_mapping",
        target_id=mapping.id,
        detail={
            "vm_id": vm.id,
            "vmid": vm.vmid,
            "name": mapping.name,
            "protocol": mapping.protocol,
            "wan_port": mapping.wan_port,
            "lan_ip": vm.lan_ip,
            "lan_port": mapping.lan_port,
        },
        ip_address=client_ip_from_request(request),
    )
    return serialize_nat(mapping, lan_ip=vm.lan_ip)


@router.patch("/vms/{vm_id}/nat-mappings/{mapping_id}", response_model=NatMappingOut)
async def update_vm_nat(
    vm_id: int,
    mapping_id: int,
    payload: NatMappingUpdateRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    vm = _get_owned_vm(db, vm_id, user)
    mapping = db.query(NatMapping).filter(NatMapping.id == mapping_id, NatMapping.vm_id == vm.id).first()
    if not mapping:
        raise HTTPException(status_code=404, detail="NAT 映射不存在")

    async with _alloc_lock:
        new_name = payload.name.strip() if payload.name is not None else mapping.name
        new_proto = payload.protocol if payload.protocol is not None else mapping.protocol
        new_lan_port = payload.lan_port if payload.lan_port is not None else mapping.lan_port
        new_wan_port = mapping.wan_port
        if payload.wan_port is not None and payload.wan_port != mapping.wan_port:
            try:
                new_wan_port = await allocate_wan_port(
                    db, requested_port=payload.wan_port, exclude_section=mapping.uci_section
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))

        try:
            await asyncio.to_thread(
                openwrt_client.upsert_redirect,
                uci_section=mapping.uci_section,
                name=f"VM{vm.vmid}-{new_name}",
                protocol=new_proto,
                wan_port=new_wan_port,
                lan_ip=vm.lan_ip,
                lan_port=new_lan_port,
            )
        except OpenWrtError as exc:
            raise HTTPException(status_code=502, detail=f"更新 OpenWrt NAT 失败: {exc}")

        mapping.name = new_name
        mapping.protocol = new_proto
        mapping.wan_port = new_wan_port
        mapping.lan_port = new_lan_port
        if mapping.is_ssh:
            vm.ssh_wan_port = new_wan_port
        db.commit()
        db.refresh(mapping)

    record_audit(
        db,
        actor_type="admin" if user.role == "admin" else "user",
        actor_id=user.username,
        action="nat.update",
        target_type="nat_mapping",
        target_id=mapping.id,
        detail={"wan_port": mapping.wan_port, "lan_port": mapping.lan_port, "protocol": mapping.protocol},
        ip_address=client_ip_from_request(request),
    )
    return serialize_nat(mapping, lan_ip=vm.lan_ip)


@router.delete("/vms/{vm_id}/nat-mappings/{mapping_id}")
async def delete_vm_nat(
    vm_id: int,
    mapping_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    vm = _get_owned_vm(db, vm_id, user)
    mapping = db.query(NatMapping).filter(NatMapping.id == mapping_id, NatMapping.vm_id == vm.id).first()
    if not mapping:
        raise HTTPException(status_code=404, detail="NAT 映射不存在")

    uci_section = mapping.uci_section
    wan_port = mapping.wan_port
    was_ssh = mapping.is_ssh

    try:
        await asyncio.to_thread(openwrt_client.delete_redirects, [uci_section])
    except OpenWrtError as exc:
        raise HTTPException(status_code=502, detail=f"删除 OpenWrt NAT 失败: {exc}")

    db.delete(mapping)
    if was_ssh:
        vm.ssh_wan_port = None
    db.commit()

    record_audit(
        db,
        actor_type="admin" if user.role == "admin" else "user",
        actor_id=user.username,
        action="nat.delete",
        target_type="nat_mapping",
        target_id=mapping_id,
        detail={"vm_id": vm.id, "wan_port": wan_port, "uci_section": uci_section},
        ip_address=client_ip_from_request(request),
    )
    return {"status": "deleted", "id": mapping_id, "wan_port": wan_port}
