import asyncio
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session, joinedload

from app.audit import record_audit
from app.database import get_db
from app.models import AuditLog, InviteCode, Job, NatMapping, OaApiClient, OsTemplate, User, VM
from app.routers.helpers import client_ip_from_request, serialize_nat, serialize_user, serialize_vm
from app.schemas import (
    AuditLogOut,
    InviteCreateRequest,
    InviteOut,
    JobOut,
    NatMappingOut,
    NatMappingUpdateRequest,
    OaNatMappingCreateRequest,
    OaUserCreateRequest,
    OaUserUpdateRequest,
    OaVmCreateRequest,
    OsTemplateOut,
    UserOut,
    VmActionAccepted,
    VmOut,
    VmPowerRequest,
    VmReinstallRequest,
    VmResetPasswordRequest,
)
from app.security import bump_token_version, generate_readable_password, hash_password, verify_oa_admin_client
from app.services.dbaas_manager import delete_db_instance
from app.services.openwrt_client import OpenWrtError, openwrt_client
from app.services.pve_client import PveError, pve_client
from app.services.vm_manager import (
    _alloc_lock,
    allocate_wan_port,
    delete_vm_and_cleanup,
    initiate_create_vm,
    initiate_reinstall_vm,
    reset_vm_root_password,
)

router = APIRouter(prefix="/api/oa/v1", tags=["OA Integration API (Signed)"])


# ---------- Invite Codes (for Employee Self-Registration) ----------

@router.post("/invites", response_model=InviteOut, status_code=status.HTTP_201_CREATED)
def oa_create_invite(
    payload: InviteCreateRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    code = f"OA-{secrets.token_hex(8).upper()}"
    invite = InviteCode(
        code=code,
        employee_id=payload.employee_id,
        email=payload.email,
        display_name=payload.display_name,
        note=payload.note,
        max_uses=payload.max_uses,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=payload.expires_in_hours),
        created_by=f"oa:{oa.name}",
    )
    db.add(invite)
    db.commit()
    db.refresh(invite)
    record_audit(
        db,
        actor_type="oa_api",
        actor_id=oa.name,
        action="oa.invite.create",
        target_type="invite_code",
        target_id=invite.id,
        detail={"employee_id": invite.employee_id, "max_uses": invite.max_uses},
        ip_address=client_ip_from_request(request),
    )
    return InviteOut.model_validate(invite)


@router.get("/invites", response_model=list[InviteOut])
def oa_list_invites(
    employee_id: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    _oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    q = db.query(InviteCode)
    if employee_id:
        q = q.filter(InviteCode.employee_id == employee_id)
    return [InviteOut.model_validate(x) for x in q.order_by(InviteCode.id.desc()).limit(limit).all()]


@router.delete("/invites/{invite_id}")
def oa_revoke_invite(
    invite_id: int,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    invite = db.get(InviteCode, invite_id)
    if not invite:
        raise HTTPException(status_code=404, detail="邀请码不存在")
    invite.is_revoked = True
    db.commit()
    record_audit(
        db,
        actor_type="oa_api",
        actor_id=oa.name,
        action="oa.invite.revoke",
        target_type="invite_code",
        target_id=invite.id,
        ip_address=client_ip_from_request(request),
    )
    return {"status": "revoked", "id": invite.id}


# ---------- Users Management ----------

@router.post("/users", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def oa_create_user(
    payload: OaUserCreateRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    if db.query(User).filter(User.username == payload.username).first():
        raise HTTPException(status_code=409, detail="用户名已存在")
    if payload.employee_id and db.query(User).filter(User.employee_id == payload.employee_id).first():
        raise HTTPException(status_code=409, detail="工号已存在")

    user = User(
        username=payload.username,
        employee_id=payload.employee_id,
        email=payload.email,
        display_name=payload.display_name or payload.username,
        password_hash=hash_password(payload.password),
        role=payload.role,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    record_audit(
        db,
        actor_type="oa_api",
        actor_id=oa.name,
        action="oa.user.create",
        target_type="user",
        target_id=user.id,
        detail={"username": user.username, "employee_id": user.employee_id, "role": user.role},
        ip_address=client_ip_from_request(request),
    )
    return serialize_user(user, vm_count=0)


@router.get("/users", response_model=list[UserOut])
def oa_list_users(
    employee_id: str | None = None,
    username: str | None = None,
    _oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    q = db.query(User).options(joinedload(User.vms))
    if employee_id:
        q = q.filter(User.employee_id == employee_id)
    if username:
        q = q.filter(User.username == username)
    return [serialize_user(u) for u in q.order_by(User.id.desc()).all()]


@router.get("/users/{user_id}", response_model=UserOut)
def oa_get_user(
    user_id: int,
    _oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    user = db.query(User).options(joinedload(User.vms)).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    return serialize_user(user)


@router.patch("/users/{user_id}", response_model=UserOut)
def oa_update_user(
    user_id: int,
    payload: OaUserUpdateRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    user = db.query(User).options(joinedload(User.vms)).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    if payload.employee_id is not None:
        dup = db.query(User).filter(User.employee_id == payload.employee_id, User.id != user.id).first()
        if dup:
            raise HTTPException(status_code=409, detail="工号已被其他用户使用")
        user.employee_id = payload.employee_id
    if payload.email is not None:
        user.email = payload.email
    if payload.display_name is not None:
        user.display_name = payload.display_name
    if payload.password is not None:
        user.password_hash = hash_password(payload.password)
        bump_token_version(user)
    if payload.role is not None and payload.role != user.role:
        user.role = payload.role
        bump_token_version(user)
    if payload.is_active is not None:
        user.is_active = payload.is_active
        if not payload.is_active:
            bump_token_version(user)
    if payload.max_vms is not None:
        user.max_vms = payload.max_vms
    if payload.db_quota_mb is not None:
        user.db_quota_mb = payload.db_quota_mb
    if payload.redis_quota_mb is not None:
        user.redis_quota_mb = payload.redis_quota_mb
    if payload.max_db_instances is not None:
        user.max_db_instances = payload.max_db_instances
    db.commit()
    db.refresh(user)
    record_audit(
        db,
        actor_type="oa_api",
        actor_id=oa.name,
        action="oa.user.update",
        target_type="user",
        target_id=user.id,
        detail={"is_active": user.is_active, "role": user.role},
        ip_address=client_ip_from_request(request),
    )
    return serialize_user(user)


@router.delete("/users/{user_id}")
async def oa_delete_user(
    user_id: int,
    request: Request,
    force: bool = Query(default=False, description="为 true 时一并删除该用户名下全部虚拟机与 OpenWrt NAT 映射"),
    oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    user = (
        db.query(User)
        .options(joinedload(User.vms).joinedload(VM.nat_mappings), joinedload(User.db_instances))
        .filter(User.id == user_id)
        .first()
    )
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    if (user.vms or user.db_instances) and not force:
        raise HTTPException(status_code=409, detail="该用户仍有虚拟机或数据库实例，请先删除或传 force=true")

    deleted_vms = 0
    for vm in list(user.vms):
        await delete_vm_and_cleanup(
            db, vm=vm, actor_type="oa_api", actor_id=oa.name, ip_address=client_ip_from_request(request)
        )
        deleted_vms += 1

    deleted_dbs = 0
    for inst in list(user.db_instances):
        await delete_db_instance(
            db, inst=inst, actor_type="oa_api", actor_id=oa.name, ip_address=client_ip_from_request(request)
        )
        deleted_dbs += 1

    username = user.username
    db.delete(user)
    db.commit()
    record_audit(
        db,
        actor_type="oa_api",
        actor_id=oa.name,
        action="oa.user.delete",
        target_type="user",
        target_id=user_id,
        detail={"username": username, "deleted_vms": deleted_vms, "deleted_dbs": deleted_dbs},
        ip_address=client_ip_from_request(request),
    )
    return {"status": "deleted", "user_id": user_id, "deleted_vms": deleted_vms, "deleted_dbs": deleted_dbs}


# ---------- OS Templates & VMs ----------

@router.get("/os-templates", response_model=list[OsTemplateOut])
def oa_list_os_templates(_oa: OaApiClient = Depends(verify_oa_admin_client), db: Session = Depends(get_db)):
    return db.query(OsTemplate).filter(OsTemplate.is_active.is_(True)).order_by(OsTemplate.id).all()


@router.get("/vms", response_model=list[VmOut])
def oa_list_vms(
    user_id: int | None = None,
    employee_id: str | None = None,
    _oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    q = db.query(VM).options(joinedload(VM.nat_mappings), joinedload(VM.owner))
    if user_id is not None:
        q = q.filter(VM.user_id == user_id)
    if employee_id:
        q = q.join(User, VM.user_id == User.id).filter(User.employee_id == employee_id)
    return [serialize_vm(vm) for vm in q.order_by(VM.id.desc()).all()]


@router.post("/vms", response_model=VmActionAccepted, status_code=status.HTTP_202_ACCEPTED)
async def oa_create_vm(
    payload: OaVmCreateRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    owner = db.get(User, payload.user_id)
    if not owner or not owner.is_active:
        raise HTTPException(status_code=404, detail="目标用户不存在或已禁用")
    tpl = db.query(OsTemplate).filter(OsTemplate.code == payload.os_template_code, OsTemplate.is_active.is_(True)).first()
    if not tpl:
        raise HTTPException(status_code=400, detail=f"不支持的系统模板: {payload.os_template_code}")
    root_pwd = payload.root_password or generate_readable_password(14)
    try:
        vm, job = await initiate_create_vm(
            db,
            owner=owner,
            name=payload.name,
            os_template=tpl,
            cores=payload.cores,
            memory_gb=payload.memory_gb,
            disk_gb=payload.disk_gb,
            root_password=root_pwd,
            actor_type="oa_api",
            actor_id=oa.name,
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    vm_full = db.query(VM).options(joinedload(VM.nat_mappings), joinedload(VM.owner)).filter(VM.id == vm.id).first()
    return VmActionAccepted(vm=serialize_vm(vm_full), job=JobOut.model_validate(job), root_password=root_pwd)


@router.get("/vms/{vm_id}", response_model=VmOut)
def oa_get_vm(vm_id: int, _oa: OaApiClient = Depends(verify_oa_admin_client), db: Session = Depends(get_db)):
    vm = db.query(VM).options(joinedload(VM.nat_mappings), joinedload(VM.owner)).filter(VM.id == vm_id).first()
    if not vm:
        raise HTTPException(status_code=404, detail="虚拟机不存在")
    return serialize_vm(vm)


@router.post("/vms/{vm_id}/power")
async def oa_power_vm(
    vm_id: int,
    payload: VmPowerRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    vm = db.get(VM, vm_id)
    if not vm:
        raise HTTPException(status_code=404, detail="虚拟机不存在")
    try:
        upid = await pve_client.power_action(vm.vmid, payload.action)
        await pve_client.wait_task(upid, timeout=90.0)
    except PveError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    record_audit(
        db,
        actor_type="oa_api",
        actor_id=oa.name,
        action=f"oa.vm.power.{payload.action}",
        target_type="vm",
        target_id=vm.id,
        ip_address=client_ip_from_request(request),
    )
    return {"status": "ok", "action": payload.action, "vm_id": vm.id}


@router.post("/vms/{vm_id}/reinstall", response_model=VmActionAccepted, status_code=status.HTTP_202_ACCEPTED)
async def oa_reinstall_vm(
    vm_id: int,
    payload: VmReinstallRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    vm = db.query(VM).options(joinedload(VM.nat_mappings), joinedload(VM.owner)).filter(VM.id == vm_id).first()
    if not vm:
        raise HTTPException(status_code=404, detail="虚拟机不存在")
    code = payload.os_template_code or vm.os_template_code
    tpl = db.query(OsTemplate).filter(OsTemplate.code == code, OsTemplate.is_active.is_(True)).first()
    if not tpl:
        raise HTTPException(status_code=400, detail=f"不支持的系统模板: {code}")
    root_pwd = payload.root_password or generate_readable_password(14)
    try:
        job = await initiate_reinstall_vm(
            db,
            vm=vm,
            owner_username=vm.owner.username if vm.owner else "unknown",
            os_template=tpl,
            root_password=root_pwd,
            actor_type="oa_api",
            actor_id=oa.name,
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return VmActionAccepted(vm=serialize_vm(vm), job=JobOut.model_validate(job), root_password=root_pwd)


@router.post("/vms/{vm_id}/reset-password")
async def oa_reset_password(
    vm_id: int,
    payload: VmResetPasswordRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    vm = db.get(VM, vm_id)
    if not vm:
        raise HTTPException(status_code=404, detail="虚拟机不存在")
    new_pwd = payload.new_password or generate_readable_password(14)
    try:
        res = await reset_vm_root_password(
            db,
            vm=vm,
            new_password=new_pwd,
            actor_type="oa_api",
            actor_id=oa.name,
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {**res, "new_password": new_pwd}


@router.delete("/vms/{vm_id}")
async def oa_delete_vm(
    vm_id: int,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    vm = db.query(VM).options(joinedload(VM.nat_mappings)).filter(VM.id == vm_id).first()
    if not vm:
        raise HTTPException(status_code=404, detail="虚拟机不存在")
    try:
        return await delete_vm_and_cleanup(
            db, vm=vm, actor_type="oa_api", actor_id=oa.name, ip_address=client_ip_from_request(request)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/jobs/{job_id}", response_model=JobOut)
def oa_get_job(job_id: int, _oa: OaApiClient = Depends(verify_oa_admin_client), db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return JobOut.model_validate(job)


# ---------- NAT Mappings ----------

@router.get("/nat-mappings", response_model=list[NatMappingOut])
def oa_list_nats(
    vm_id: int | None = None,
    user_id: int | None = None,
    _oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    q = db.query(NatMapping).options(joinedload(NatMapping.vm))
    if vm_id is not None:
        q = q.filter(NatMapping.vm_id == vm_id)
    if user_id is not None:
        q = q.filter(NatMapping.user_id == user_id)
    return [serialize_nat(m) for m in q.order_by(NatMapping.id.desc()).all()]


@router.post("/nat-mappings", response_model=NatMappingOut, status_code=status.HTTP_201_CREATED)
async def oa_create_nat(
    payload: OaNatMappingCreateRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    vm = db.get(VM, payload.vm_id)
    if not vm:
        raise HTTPException(status_code=404, detail="虚拟机不存在")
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
        actor_type="oa_api",
        actor_id=oa.name,
        action="oa.nat.create",
        target_type="nat_mapping",
        target_id=mapping.id,
        detail={"vm_id": vm.id, "wan_port": mapping.wan_port, "lan_port": mapping.lan_port},
        ip_address=client_ip_from_request(request),
    )
    return serialize_nat(mapping, lan_ip=vm.lan_ip)


@router.patch("/nat-mappings/{mapping_id}", response_model=NatMappingOut)
async def oa_update_nat(
    mapping_id: int,
    payload: NatMappingUpdateRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    mapping = db.query(NatMapping).options(joinedload(NatMapping.vm)).filter(NatMapping.id == mapping_id).first()
    if not mapping or not mapping.vm:
        raise HTTPException(status_code=404, detail="NAT 映射不存在")
    vm = mapping.vm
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
            raise HTTPException(status_code=502, detail=str(exc))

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
        actor_type="oa_api",
        actor_id=oa.name,
        action="oa.nat.update",
        target_type="nat_mapping",
        target_id=mapping.id,
        detail={"wan_port": mapping.wan_port, "lan_port": mapping.lan_port},
        ip_address=client_ip_from_request(request),
    )
    return serialize_nat(mapping, lan_ip=vm.lan_ip)


@router.delete("/nat-mappings/{mapping_id}")
async def oa_delete_nat(
    mapping_id: int,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    mapping = db.query(NatMapping).options(joinedload(NatMapping.vm)).filter(NatMapping.id == mapping_id).first()
    if not mapping:
        raise HTTPException(status_code=404, detail="NAT 映射不存在")
    uci_section = mapping.uci_section
    wan_port = mapping.wan_port
    vm = mapping.vm
    was_ssh = mapping.is_ssh
    try:
        await asyncio.to_thread(openwrt_client.delete_redirects, [uci_section])
    except OpenWrtError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    db.delete(mapping)
    if was_ssh and vm:
        vm.ssh_wan_port = None
    db.commit()
    record_audit(
        db,
        actor_type="oa_api",
        actor_id=oa.name,
        action="oa.nat.delete",
        target_type="nat_mapping",
        target_id=mapping_id,
        detail={"wan_port": wan_port, "uci_section": uci_section},
        ip_address=client_ip_from_request(request),
    )
    return {"status": "deleted", "id": mapping_id, "wan_port": wan_port}


# ---------- Audit Logs ----------

@router.get("/audit-logs", response_model=list[AuditLogOut])
def oa_list_audit_logs(
    limit: int = Query(default=100, ge=1, le=500),
    action: str | None = None,
    _oa: OaApiClient = Depends(verify_oa_admin_client),
    db: Session = Depends(get_db),
):
    q = db.query(AuditLog)
    if action:
        q = q.filter(AuditLog.action == action)
    return [AuditLogOut.model_validate(a) for a in q.order_by(AuditLog.id.desc()).limit(limit).all()]
