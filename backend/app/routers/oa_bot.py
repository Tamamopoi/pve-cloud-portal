import asyncio
import re
from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.audit import record_audit
from app.config import get_settings
from app.database import get_db
from app.models import DbInstance, Job, NatMapping, OaApiClient, OsTemplate, User, UserApiKey, VM
from app.routers.api_keys import create_user_api_key_record
from app.routers.helpers import client_ip_from_request, fetch_vm_runtime, serialize_nat, serialize_user, serialize_vm
from app.schemas import (
    DbInstanceCreatedOut,
    DbInstanceExpandRequest,
    DbInstanceExternalAccessRequest,
    DbInstanceOut,
    DbInstancePowerRequest,
    DbInstanceResetPasswordRequest,
    DbSummaryResponse,
    JobOut,
    NatMappingCreateRequest,
    NatMappingOut,
    NatMappingUpdateRequest,
    OaBotApiKeyCreateRequest,
    OaBotDbCreateRequest,
    OaBotResetPasswordRequest,
    OaBotVmCreateAccepted,
    OaBotVmCreateRequest,
    OaBotVmReinstallAccepted,
    OaBotVmReinstallRequest,
    OaEmployeeAutoRegisterOut,
    OaEmployeeAutoRegisterRequest,
    OaEmployeeResetPortalPasswordOut,
    OaEmployeeSsoOut,
    OaEmployeeSsoRequest,
    UserApiKeyCreatedOut,
    UserApiKeyOut,
    UserApiKeyToggleRequest,
    VmOut,
    VmPowerRequest,
    VmRuntimeStats,
)
from app.security import (
    bump_token_version,
    generate_readable_password,
    hash_password,
    sso_ticket_store,
    verify_oa_client,
)
from app.services.dbaas_manager import (
    CAPACITY_GUIDE,
    build_connect_command_with_password,
    create_db_instance,
    delete_db_instance,
    expand_db_instance,
    fetch_live_stats_map,
    get_user_quota_summary,
    power_db_instance,
    reset_db_password,
    serialize_db_instance,
    set_db_external_access,
)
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

router = APIRouter(prefix="/api/oa/v1", tags=["OA Service Account / Bot (Employee-Scoped)"])
settings = get_settings()

EMP_ID_RE = re.compile(r"^[a-zA-Z0-9_.\-]{2,64}$")


def _validate_employee_id(emp_id: str | None) -> str:
    val = (emp_id or "").strip()
    if not val or not EMP_ID_RE.match(val):
        raise HTTPException(
            status_code=400,
            detail="缺少有效员工工号（需为 2~64 位字母、数字、下划线、点或连字符）",
        )
    return val


def _find_employee_user(db: Session, employee_id: str) -> User | None:
    user = db.query(User).options(joinedload(User.vms)).filter(User.employee_id == employee_id).first()
    if not user:
        user = db.query(User).options(joinedload(User.vms)).filter(User.username == employee_id).first()
    if user and user.role == "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="系统管理员账号不允许通过员工自助接口操作",
        )
    return user


def _get_or_create_employee(
    db: Session,
    *,
    employee_id: str,
    oa_name: str,
    display_name: str | None = None,
    email: str | None = None,
    auto_register: bool = True,
    ip_address: str | None = None,
) -> tuple[User, bool, str | None]:
    emp = _validate_employee_id(employee_id)
    user = _find_employee_user(db, emp)
    if user:
        if user.role == "admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="系统管理员账号不允许通过员工自助接口操作",
            )
        if not user.is_active:
            raise HTTPException(status_code=403, detail=f"工号 {emp} 对应账号已被禁用")
        # Backfill employee_id if matched by username
        if not user.employee_id:
            user.employee_id = emp
            db.commit()
        return user, False, None

    if emp.lower() == settings.initial_admin_username.lower():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="系统保留管理员用户名不允许通过员工自助接口注册",
        )

    if not auto_register:
        raise HTTPException(status_code=404, detail=f"工号 {emp} 尚未注册，请先在服务号执行自动注册")

    initial_password = generate_readable_password(12)
    user = User(
        username=emp,
        employee_id=emp,
        display_name=display_name or emp,
        email=email,
        password_hash=hash_password(initial_password),
        role="user",
        is_active=True,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = _find_employee_user(db, emp)
        if not existing:
            raise HTTPException(status_code=409, detail=f"工号 {emp} 注册并发冲突，请重试")
        if not existing.is_active:
            raise HTTPException(status_code=403, detail=f"工号 {emp} 对应账号已被禁用")
        return existing, False, None
    db.refresh(user)

    record_audit(
        db,
        actor_type="oa_api",
        actor_id=f"{oa_name}({emp})",
        action="oa.bot.auto_register",
        target_type="user",
        target_id=user.id,
        detail={"employee_id": emp, "username": user.username},
        ip_address=ip_address,
    )
    return user, True, initial_password


def _get_employee_vm(db: Session, user: User, vm_id: int) -> VM:
    vm = (
        db.query(VM)
        .options(joinedload(VM.nat_mappings), joinedload(VM.owner))
        .filter(VM.id == vm_id)
        .first()
    )
    if not vm:
        raise HTTPException(status_code=404, detail="虚拟机不存在")
    if vm.user_id != user.id:
        raise HTTPException(status_code=403, detail="无权操作其他员工名下的虚拟机")
    return vm


async def _fetch_runtime(vm: VM) -> VmRuntimeStats | None:
    return await fetch_vm_runtime(vm)


# =====================================================================
# Core Implementations (shared by /employees/{employee_id}/* & /bot/*)
# =====================================================================

def _do_auto_register(
    employee_id: str,
    payload: OaEmployeeAutoRegisterRequest,
    request: Request,
    oa: OaApiClient,
    db: Session,
) -> OaEmployeeAutoRegisterOut:
    emp = _validate_employee_id(employee_id)
    ip = client_ip_from_request(request)
    user, created, initial_password = _get_or_create_employee(
        db,
        employee_id=emp,
        oa_name=oa.name,
        display_name=payload.display_name,
        email=payload.email,
        auto_register=True,
        ip_address=ip,
    )
    password_reset = False
    if not created and payload.reset_if_exists:
        initial_password = generate_readable_password(12)
        user.password_hash = hash_password(initial_password)
        bump_token_version(user)
        if payload.display_name:
            user.display_name = payload.display_name
        if payload.email:
            user.email = payload.email
        db.commit()
        db.refresh(user)
        password_reset = True
        record_audit(
            db,
            actor_type="oa_api",
            actor_id=f"{oa.name}({emp})",
            action="oa.bot.reset_portal_password",
            target_type="user",
            target_id=user.id,
            detail={"employee_id": emp},
            ip_address=ip,
        )

    portal_url = settings.portal_public_url.rstrip("/")
    if created:
        msg = f"工号 {emp} 自动注册成功，请使用工号与随机初始密码登录，或直接从服务号免密进入"
    elif password_reset:
        msg = f"工号 {emp} 已存在，已为你重新生成新的随机登录密码"
    else:
        msg = f"工号 {emp} 已注册，可直接登录、从服务号免密进入或通过服务号重置密码"

    return OaEmployeeAutoRegisterOut(
        created=created,
        password_reset=password_reset,
        user=serialize_user(user),
        initial_password=initial_password,
        portal_url=portal_url,
        message=msg,
    )


def _do_reset_portal_password(
    employee_id: str,
    request: Request,
    oa: OaApiClient,
    db: Session,
) -> OaEmployeeResetPortalPasswordOut:
    emp = _validate_employee_id(employee_id)
    user = _find_employee_user(db, emp)
    if not user:
        raise HTTPException(status_code=404, detail=f"工号 {emp} 尚未注册")
    if not user.is_active:
        raise HTTPException(status_code=403, detail=f"工号 {emp} 对应账号已被禁用")
    new_pwd = generate_readable_password(12)
    user.password_hash = hash_password(new_pwd)
    bump_token_version(user)
    db.commit()
    db.refresh(user)
    record_audit(
        db,
        actor_type="oa_api",
        actor_id=f"{oa.name}({emp})",
        action="oa.bot.reset_portal_password",
        target_type="user",
        target_id=user.id,
        detail={"employee_id": emp},
        ip_address=client_ip_from_request(request),
    )
    return OaEmployeeResetPortalPasswordOut(
        user=serialize_user(user),
        new_password=new_pwd,
        portal_url=settings.portal_public_url.rstrip("/"),
        message="平台登录密码已重置，请使用新密码登录",
    )


def _do_sso_login(
    employee_id: str,
    payload: OaEmployeeSsoRequest,
    request: Request,
    oa: OaApiClient,
    db: Session,
) -> OaEmployeeSsoOut:
    emp = _validate_employee_id(employee_id)
    ip = client_ip_from_request(request)
    user, created, init_pwd = _get_or_create_employee(
        db,
        employee_id=emp,
        oa_name=oa.name,
        display_name=payload.display_name,
        email=payload.email,
        auto_register=payload.auto_register,
        ip_address=ip,
    )
    ticket = sso_ticket_store.issue(
        user_id=user.id,
        employee_id=emp,
        actor=f"oa:{oa.name}",
        ttl=payload.ttl_seconds,
    )
    portal_url = settings.portal_public_url.rstrip("/")
    record_audit(
        db,
        actor_type="oa_api",
        actor_id=f"{oa.name}({emp})",
        action="oa.bot.sso_issue",
        target_type="user",
        target_id=user.id,
        detail={"employee_id": emp, "auto_registered": created, "ttl": payload.ttl_seconds},
        ip_address=ip,
    )
    return OaEmployeeSsoOut(
        sso_ticket=ticket,
        login_url=f"{portal_url}/?sso_ticket={ticket}",
        expires_in=payload.ttl_seconds,
        user=serialize_user(user),
        auto_registered=created,
        initial_password=init_pwd,
    )


async def _do_list_vms(employee_id: str, db: Session) -> list[VmOut]:
    emp = _validate_employee_id(employee_id)
    user = _find_employee_user(db, emp)
    if not user:
        return []
    vms = (
        db.query(VM)
        .options(joinedload(VM.nat_mappings), joinedload(VM.owner))
        .filter(VM.user_id == user.id)
        .order_by(VM.id.desc())
        .all()
    )
    runtimes = await asyncio.gather(*[_fetch_runtime(vm) for vm in vms])
    return [serialize_vm(vm, runtime=rt) for vm, rt in zip(vms, runtimes)]


async def _do_create_vm(
    employee_id: str,
    payload: OaBotVmCreateRequest,
    request: Request,
    oa: OaApiClient,
    db: Session,
) -> OaBotVmCreateAccepted:
    emp = _validate_employee_id(employee_id)
    ip = client_ip_from_request(request)
    user, created, init_portal_pwd = _get_or_create_employee(
        db,
        employee_id=emp,
        oa_name=oa.name,
        display_name=payload.display_name,
        email=payload.email,
        auto_register=payload.auto_register,
        ip_address=ip,
    )
    tpl = db.query(OsTemplate).filter(OsTemplate.code == payload.os_template_code, OsTemplate.is_active.is_(True)).first()
    if not tpl:
        raise HTTPException(status_code=400, detail=f"不支持的系统模板: {payload.os_template_code}")
    root_pwd = payload.root_password or generate_readable_password(14)
    try:
        vm, job = await initiate_create_vm(
            db,
            owner=user,
            name=payload.name,
            os_template=tpl,
            cores=payload.cores,
            memory_gb=payload.memory_gb,
            disk_gb=payload.disk_gb,
            root_password=root_pwd,
            actor_type="oa_api",
            actor_id=f"{oa.name}({emp})",
            ip_address=ip,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    vm_full = _get_employee_vm(db, user, vm.id)
    return OaBotVmCreateAccepted(
        vm=serialize_vm(vm_full),
        job=JobOut.model_validate(job),
        root_password=root_pwd,
        auto_registered=created,
        initial_portal_password=init_portal_pwd,
    )


async def _do_get_vm(employee_id: str, vm_id: int, db: Session) -> VmOut:
    user, _, _ = _get_or_create_employee(db, employee_id=employee_id, oa_name="", auto_register=False)
    vm = _get_employee_vm(db, user, vm_id)
    rt = await _fetch_runtime(vm)
    return serialize_vm(vm, runtime=rt)


async def _do_power_vm(
    employee_id: str, vm_id: int, payload: VmPowerRequest, request: Request, oa: OaApiClient, db: Session
):
    emp = _validate_employee_id(employee_id)
    user, _, _ = _get_or_create_employee(db, employee_id=emp, oa_name=oa.name, auto_register=False)
    vm = _get_employee_vm(db, user, vm_id)
    if vm.status in {"creating", "reinstalling", "deleting"}:
        raise HTTPException(status_code=409, detail=f"虚拟机正在执行 {vm.status} 任务")
    try:
        upid = await pve_client.power_action(vm.vmid, payload.action)
        await pve_client.wait_task(upid, timeout=90.0)
    except PveError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    rt = await _fetch_runtime(vm)
    if rt and rt.pve_status in {"running", "stopped"}:
        vm.status = rt.pve_status
        db.commit()
    record_audit(
        db,
        actor_type="oa_api",
        actor_id=f"{oa.name}({emp})",
        action=f"oa.bot.vm.power.{payload.action}",
        target_type="vm",
        target_id=vm.id,
        ip_address=client_ip_from_request(request),
    )
    return {"status": "ok", "action": payload.action, "vm": serialize_vm(vm, runtime=rt)}


async def _do_reinstall_vm(
    employee_id: str, vm_id: int, payload: OaBotVmReinstallRequest, request: Request, oa: OaApiClient, db: Session
) -> OaBotVmReinstallAccepted:
    emp = _validate_employee_id(employee_id)
    user, _, _ = _get_or_create_employee(db, employee_id=emp, oa_name=oa.name, auto_register=False)
    vm = _get_employee_vm(db, user, vm_id)
    code = payload.os_template_code or vm.os_template_code
    tpl = db.query(OsTemplate).filter(OsTemplate.code == code, OsTemplate.is_active.is_(True)).first()
    if not tpl:
        raise HTTPException(status_code=400, detail=f"不支持的系统模板: {code}")
    root_pwd = payload.root_password or generate_readable_password(14)
    try:
        job = await initiate_reinstall_vm(
            db,
            vm=vm,
            owner_username=user.username,
            os_template=tpl,
            root_password=root_pwd,
            actor_type="oa_api",
            actor_id=f"{oa.name}({emp})",
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    vm_full = _get_employee_vm(db, user, vm.id)
    return OaBotVmReinstallAccepted(vm=serialize_vm(vm_full), job=JobOut.model_validate(job), root_password=root_pwd)


async def _do_reset_vm_password(
    employee_id: str, vm_id: int, payload: OaBotResetPasswordRequest, request: Request, oa: OaApiClient, db: Session
):
    emp = _validate_employee_id(employee_id)
    user, _, _ = _get_or_create_employee(db, employee_id=emp, oa_name=oa.name, auto_register=False)
    vm = _get_employee_vm(db, user, vm_id)
    new_pwd = payload.new_password or generate_readable_password(14)
    try:
        res = await reset_vm_root_password(
            db,
            vm=vm,
            new_password=new_pwd,
            actor_type="oa_api",
            actor_id=f"{oa.name}({emp})",
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {**res, "new_password": new_pwd}


async def _do_delete_vm(employee_id: str, vm_id: int, request: Request, oa: OaApiClient, db: Session):
    emp = _validate_employee_id(employee_id)
    user, _, _ = _get_or_create_employee(db, employee_id=emp, oa_name=oa.name, auto_register=False)
    vm = _get_employee_vm(db, user, vm_id)
    try:
        return await delete_vm_and_cleanup(
            db, vm=vm, actor_type="oa_api", actor_id=f"{oa.name}({emp})", ip_address=client_ip_from_request(request)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


def _do_list_vm_nats(employee_id: str, vm_id: int, db: Session) -> list[NatMappingOut]:
    user, _, _ = _get_or_create_employee(db, employee_id=employee_id, oa_name="", auto_register=False)
    vm = _get_employee_vm(db, user, vm_id)
    return [serialize_nat(m, lan_ip=vm.lan_ip) for m in sorted(vm.nat_mappings, key=lambda x: (not x.is_ssh, x.id))]


async def _do_create_vm_nat(
    employee_id: str, vm_id: int, payload: NatMappingCreateRequest, request: Request, oa: OaApiClient, db: Session
) -> NatMappingOut:
    emp = _validate_employee_id(employee_id)
    user, _, _ = _get_or_create_employee(db, employee_id=emp, oa_name=oa.name, auto_register=False)
    vm = _get_employee_vm(db, user, vm_id)
    async with _alloc_lock:
        try:
            wan_port = await allocate_wan_port(db, requested_port=payload.wan_port)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        mapping = NatMapping(
            vm_id=vm.id,
            user_id=user.id,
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
        actor_id=f"{oa.name}({emp})",
        action="oa.bot.nat.create",
        target_type="nat_mapping",
        target_id=mapping.id,
        detail={"vm_id": vm.id, "wan_port": mapping.wan_port, "lan_port": mapping.lan_port},
        ip_address=client_ip_from_request(request),
    )
    return serialize_nat(mapping, lan_ip=vm.lan_ip)


async def _do_update_vm_nat(
    employee_id: str,
    vm_id: int,
    mapping_id: int,
    payload: NatMappingUpdateRequest,
    request: Request,
    oa: OaApiClient,
    db: Session,
) -> NatMappingOut:
    emp = _validate_employee_id(employee_id)
    user, _, _ = _get_or_create_employee(db, employee_id=emp, oa_name=oa.name, auto_register=False)
    vm = _get_employee_vm(db, user, vm_id)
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
        actor_id=f"{oa.name}({emp})",
        action="oa.bot.nat.update",
        target_type="nat_mapping",
        target_id=mapping.id,
        detail={"wan_port": mapping.wan_port, "lan_port": mapping.lan_port},
        ip_address=client_ip_from_request(request),
    )
    return serialize_nat(mapping, lan_ip=vm.lan_ip)


async def _do_delete_vm_nat(
    employee_id: str, vm_id: int, mapping_id: int, request: Request, oa: OaApiClient, db: Session
):
    emp = _validate_employee_id(employee_id)
    user, _, _ = _get_or_create_employee(db, employee_id=emp, oa_name=oa.name, auto_register=False)
    vm = _get_employee_vm(db, user, vm_id)
    mapping = db.query(NatMapping).filter(NatMapping.id == mapping_id, NatMapping.vm_id == vm.id).first()
    if not mapping:
        raise HTTPException(status_code=404, detail="NAT 映射不存在")
    uci_section = mapping.uci_section
    wan_port = mapping.wan_port
    was_ssh = mapping.is_ssh
    try:
        await asyncio.to_thread(openwrt_client.delete_redirects, [uci_section])
    except OpenWrtError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    db.delete(mapping)
    if was_ssh:
        vm.ssh_wan_port = None
    db.commit()
    record_audit(
        db,
        actor_type="oa_api",
        actor_id=f"{oa.name}({emp})",
        action="oa.bot.nat.delete",
        target_type="nat_mapping",
        target_id=mapping_id,
        detail={"vm_id": vm.id, "wan_port": wan_port},
        ip_address=client_ip_from_request(request),
    )
    return {"status": "deleted", "id": mapping_id, "wan_port": wan_port}


def _do_get_job(employee_id: str, job_id: int, db: Session) -> JobOut:
    user, _, _ = _get_or_create_employee(db, employee_id=employee_id, oa_name="", auto_register=False)
    job = db.get(Job, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    if job.user_id != user.id:
        raise HTTPException(status_code=403, detail="无权查看其他员工的任务")
    return JobOut.model_validate(job)


# =====================================================================
# Path-Scoped Employee Routes (/api/oa/v1/employees/{employee_id}/...)
# employee_id is part of the URL path and cryptographically signed by HMAC
# =====================================================================

@router.post("/employees/auto-register", response_model=OaEmployeeAutoRegisterOut)
def employee_auto_register(
    payload: OaEmployeeAutoRegisterRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    """按员工工号自动注册并返回随机初始密码（工号在已签名的请求体中，幂等）。"""
    return _do_auto_register(payload.employee_id or "", payload, request, oa, db)


@router.post("/employees/{employee_id}/register", response_model=OaEmployeeAutoRegisterOut)
def employee_path_register(
    employee_id: str,
    request: Request,
    payload: OaEmployeeAutoRegisterRequest | None = Body(default=None),
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    """按路径工号自动注册并返回随机初始密码（幂等，路径工号参与 HMAC 签名）。"""
    return _do_auto_register(employee_id, payload or OaEmployeeAutoRegisterRequest(), request, oa, db)


@router.post("/employees/{employee_id}/reset-portal-password", response_model=OaEmployeeResetPortalPasswordOut)
def employee_reset_portal_password(
    employee_id: str,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return _do_reset_portal_password(employee_id, request, oa, db)


@router.post("/employees/{employee_id}/sso-login", response_model=OaEmployeeSsoOut)
def employee_sso_login(
    employee_id: str,
    request: Request,
    payload: OaEmployeeSsoRequest | None = Body(default=None),
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    """签发一次性免密 Web 控制台登录链接（支持未注册时自动注册）。"""
    return _do_sso_login(employee_id, payload or OaEmployeeSsoRequest(), request, oa, db)


@router.get("/employees/{employee_id}/vms", response_model=list[VmOut])
async def employee_list_vms(
    employee_id: str,
    _oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_list_vms(employee_id, db)


@router.post("/employees/{employee_id}/vms", response_model=OaBotVmCreateAccepted, status_code=status.HTTP_202_ACCEPTED)
async def employee_create_vm(
    employee_id: str,
    payload: OaBotVmCreateRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_create_vm(employee_id, payload, request, oa, db)


@router.get("/employees/{employee_id}/vms/{vm_id}", response_model=VmOut)
async def employee_get_vm(
    employee_id: str,
    vm_id: int,
    _oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_get_vm(employee_id, vm_id, db)


@router.post("/employees/{employee_id}/vms/{vm_id}/power")
async def employee_power_vm(
    employee_id: str,
    vm_id: int,
    payload: VmPowerRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_power_vm(employee_id, vm_id, payload, request, oa, db)


@router.post("/employees/{employee_id}/vms/{vm_id}/reinstall", response_model=OaBotVmReinstallAccepted, status_code=status.HTTP_202_ACCEPTED)
async def employee_reinstall_vm(
    employee_id: str,
    vm_id: int,
    payload: OaBotVmReinstallRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_reinstall_vm(employee_id, vm_id, payload, request, oa, db)


@router.post("/employees/{employee_id}/vms/{vm_id}/reset-password")
async def employee_reset_vm_password(
    employee_id: str,
    vm_id: int,
    request: Request,
    payload: OaBotResetPasswordRequest | None = Body(default=None),
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_reset_vm_password(employee_id, vm_id, payload or OaBotResetPasswordRequest(), request, oa, db)


@router.delete("/employees/{employee_id}/vms/{vm_id}")
async def employee_delete_vm(
    employee_id: str,
    vm_id: int,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_delete_vm(employee_id, vm_id, request, oa, db)


@router.get("/employees/{employee_id}/vms/{vm_id}/nat-mappings", response_model=list[NatMappingOut])
def employee_list_vm_nats(
    employee_id: str,
    vm_id: int,
    _oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return _do_list_vm_nats(employee_id, vm_id, db)


@router.post("/employees/{employee_id}/vms/{vm_id}/nat-mappings", response_model=NatMappingOut, status_code=status.HTTP_201_CREATED)
async def employee_create_vm_nat(
    employee_id: str,
    vm_id: int,
    payload: NatMappingCreateRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_create_vm_nat(employee_id, vm_id, payload, request, oa, db)


@router.patch("/employees/{employee_id}/vms/{vm_id}/nat-mappings/{mapping_id}", response_model=NatMappingOut)
async def employee_update_vm_nat(
    employee_id: str,
    vm_id: int,
    mapping_id: int,
    payload: NatMappingUpdateRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_update_vm_nat(employee_id, vm_id, mapping_id, payload, request, oa, db)


@router.delete("/employees/{employee_id}/vms/{vm_id}/nat-mappings/{mapping_id}")
async def employee_delete_vm_nat(
    employee_id: str,
    vm_id: int,
    mapping_id: int,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_delete_vm_nat(employee_id, vm_id, mapping_id, request, oa, db)


@router.get("/employees/{employee_id}/jobs/{job_id}", response_model=JobOut)
def employee_get_job(
    employee_id: str,
    job_id: int,
    _oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return _do_get_job(employee_id, job_id, db)


def _get_employee_db(db: Session, user: User, inst_id: int) -> DbInstance:
    inst = (
        db.query(DbInstance)
        .options(joinedload(DbInstance.owner))
        .filter(DbInstance.id == inst_id)
        .first()
    )
    if not inst:
        raise HTTPException(status_code=404, detail="数据库/缓存实例不存在")
    if inst.user_id != user.id:
        raise HTTPException(status_code=403, detail="无权操作其他员工名下的数据库/缓存实例")
    return inst


async def _do_db_summary(employee_id: str, db: Session) -> DbSummaryResponse:
    emp = _validate_employee_id(employee_id)
    user = _find_employee_user(db, emp)
    if not user:
        return DbSummaryResponse(
            quota=get_user_quota_summary(db, None),
            instances=[],
            capacity_guide=CAPACITY_GUIDE,
        )
    instances = (
        db.query(DbInstance)
        .options(joinedload(DbInstance.owner))
        .filter(DbInstance.user_id == user.id)
        .order_by(DbInstance.id.desc())
        .all()
    )
    live_map = await fetch_live_stats_map(instances)
    return DbSummaryResponse(
        quota=get_user_quota_summary(db, user),
        instances=[serialize_db_instance(i, live=live_map.get(i.id)) for i in instances],
        capacity_guide=CAPACITY_GUIDE,
    )


async def _do_db_create(
    employee_id: str,
    payload: OaBotDbCreateRequest,
    request: Request,
    oa: OaApiClient,
    db: Session,
) -> DbInstanceCreatedOut:
    emp = _validate_employee_id(employee_id)
    ip = client_ip_from_request(request)
    user, created, init_portal_pwd = _get_or_create_employee(
        db,
        employee_id=emp,
        oa_name=oa.name,
        display_name=payload.display_name,
        email=payload.email,
        auto_register=payload.auto_register,
        ip_address=ip,
    )
    try:
        inst, pwd = await create_db_instance(
            db,
            owner=user,
            engine=payload.engine,
            name=payload.name,
            quota_mb=payload.quota_mb,
            password=payload.password,
            redis_policy=payload.redis_policy,
            allow_external=payload.allow_external,
            actor_type="oa_api",
            actor_id=f"{oa.name}({emp})",
            ip_address=ip,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    live_map = await fetch_live_stats_map([inst])
    return DbInstanceCreatedOut(
        instance=serialize_db_instance(inst, live=live_map.get(inst.id), owner_username=user.username, owner_employee_id=user.employee_id),
        password=pwd,
        connect_command_with_password=build_connect_command_with_password(inst, pwd),
        auto_registered=created,
        initial_portal_password=init_portal_pwd,
    )


async def _do_db_get(employee_id: str, inst_id: int, db: Session) -> DbInstanceOut:
    user, _, _ = _get_or_create_employee(db, employee_id=employee_id, oa_name="", auto_register=False)
    inst = _get_employee_db(db, user, inst_id)
    live_map = await fetch_live_stats_map([inst])
    return serialize_db_instance(inst, live=live_map.get(inst.id))


async def _do_db_expand(
    employee_id: str,
    inst_id: int,
    payload: DbInstanceExpandRequest,
    request: Request,
    oa: OaApiClient,
    db: Session,
) -> DbInstanceOut:
    emp = _validate_employee_id(employee_id)
    user, _, _ = _get_or_create_employee(db, employee_id=emp, oa_name=oa.name, auto_register=False)
    inst = _get_employee_db(db, user, inst_id)
    try:
        inst = await expand_db_instance(
            db,
            inst=inst,
            owner=user,
            new_quota_mb=payload.quota_mb,
            actor_type="oa_api",
            actor_id=f"{oa.name}({emp})",
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    live_map = await fetch_live_stats_map([inst])
    return serialize_db_instance(inst, live=live_map.get(inst.id))


async def _do_db_reset_password(
    employee_id: str,
    inst_id: int,
    payload: DbInstanceResetPasswordRequest,
    request: Request,
    oa: OaApiClient,
    db: Session,
):
    emp = _validate_employee_id(employee_id)
    user, _, _ = _get_or_create_employee(db, employee_id=emp, oa_name=oa.name, auto_register=False)
    inst = _get_employee_db(db, user, inst_id)
    try:
        new_pwd = await reset_db_password(
            db,
            inst=inst,
            new_password=payload.new_password,
            actor_type="oa_api",
            actor_id=f"{oa.name}({emp})",
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {
        "status": "ok",
        "id": inst.id,
        "engine": inst.engine,
        "name": inst.name,
        "new_password": new_pwd,
        "connect_command_with_password": build_connect_command_with_password(inst, new_pwd),
        "message": "密码已实时重置生效",
    }


async def _do_db_external_access(
    employee_id: str,
    inst_id: int,
    payload: DbInstanceExternalAccessRequest,
    request: Request,
    oa: OaApiClient,
    db: Session,
) -> DbInstanceOut:
    emp = _validate_employee_id(employee_id)
    user, _, _ = _get_or_create_employee(db, employee_id=emp, oa_name=oa.name, auto_register=False)
    inst = _get_employee_db(db, user, inst_id)
    try:
        inst = await set_db_external_access(
            db,
            inst=inst,
            allow_external=payload.allow_external,
            actor_type="oa_api",
            actor_id=f"{oa.name}({emp})",
            ip_address=client_ip_from_request(request),
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    live_map = await fetch_live_stats_map([inst])
    return serialize_db_instance(inst, live=live_map.get(inst.id))


async def _do_db_power(
    employee_id: str,
    inst_id: int,
    payload: DbInstancePowerRequest,
    request: Request,
    oa: OaApiClient,
    db: Session,
) -> DbInstanceOut:
    emp = _validate_employee_id(employee_id)
    user, _, _ = _get_or_create_employee(db, employee_id=emp, oa_name=oa.name, auto_register=False)
    inst = _get_employee_db(db, user, inst_id)
    try:
        inst = await power_db_instance(
            db,
            inst=inst,
            action=payload.action,
            actor_type="oa_api",
            actor_id=f"{oa.name}({emp})",
            ip_address=client_ip_from_request(request),
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    live_map = await fetch_live_stats_map([inst])
    return serialize_db_instance(inst, live=live_map.get(inst.id))


async def _do_db_delete(employee_id: str, inst_id: int, request: Request, oa: OaApiClient, db: Session):
    emp = _validate_employee_id(employee_id)
    user, _, _ = _get_or_create_employee(db, employee_id=emp, oa_name=oa.name, auto_register=False)
    inst = _get_employee_db(db, user, inst_id)
    try:
        return await delete_db_instance(
            db,
            inst=inst,
            actor_type="oa_api",
            actor_id=f"{oa.name}({emp})",
            ip_address=client_ip_from_request(request),
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


# ---------- Employee-Scoped Department DBaaS (MySQL / Redis) ----------

@router.get("/employees/{employee_id}/db/summary", response_model=DbSummaryResponse)
async def employee_db_summary(
    employee_id: str,
    _oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_db_summary(employee_id, db)


@router.post("/employees/{employee_id}/db/instances", response_model=DbInstanceCreatedOut, status_code=status.HTTP_201_CREATED)
async def employee_db_create(
    employee_id: str,
    payload: OaBotDbCreateRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_db_create(employee_id, payload, request, oa, db)


@router.get("/employees/{employee_id}/db/instances/{inst_id}", response_model=DbInstanceOut)
async def employee_db_get(
    employee_id: str,
    inst_id: int,
    _oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_db_get(employee_id, inst_id, db)


@router.post("/employees/{employee_id}/db/instances/{inst_id}/expand", response_model=DbInstanceOut)
async def employee_db_expand(
    employee_id: str,
    inst_id: int,
    payload: DbInstanceExpandRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_db_expand(employee_id, inst_id, payload, request, oa, db)


@router.post("/employees/{employee_id}/db/instances/{inst_id}/reset-password")
async def employee_db_reset_password(
    employee_id: str,
    inst_id: int,
    request: Request,
    payload: DbInstanceResetPasswordRequest | None = Body(default=None),
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_db_reset_password(employee_id, inst_id, payload or DbInstanceResetPasswordRequest(), request, oa, db)


@router.post("/employees/{employee_id}/db/instances/{inst_id}/external-access", response_model=DbInstanceOut)
async def employee_db_external_access(
    employee_id: str,
    inst_id: int,
    payload: DbInstanceExternalAccessRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_db_external_access(employee_id, inst_id, payload, request, oa, db)


@router.post("/employees/{employee_id}/db/instances/{inst_id}/power", response_model=DbInstanceOut)
async def employee_db_power(
    employee_id: str,
    inst_id: int,
    payload: DbInstancePowerRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_db_power(employee_id, inst_id, payload, request, oa, db)


@router.delete("/employees/{employee_id}/db/instances/{inst_id}")
async def employee_db_delete(
    employee_id: str,
    inst_id: int,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return await _do_db_delete(employee_id, inst_id, request, oa, db)


# ---------- Bot & Employee-Scoped Personal API Keys (`pve api`) ----------

def _do_list_api_keys(employee_id: str, db: Session) -> list[UserApiKeyOut]:
    emp = _validate_employee_id(employee_id)
    user = _find_employee_user(db, emp)
    if not user:
        return []
    keys = (
        db.query(UserApiKey)
        .filter(UserApiKey.user_id == user.id)
        .order_by(UserApiKey.id.desc())
        .all()
    )
    return [UserApiKeyOut.model_validate(k) for k in keys]


def _do_create_api_key(
    employee_id: str,
    payload: OaBotApiKeyCreateRequest,
    request: Request,
    oa: OaApiClient,
    db: Session,
) -> UserApiKeyCreatedOut:
    emp = _validate_employee_id(employee_id)
    ip = client_ip_from_request(request)
    user, created, init_portal_pwd = _get_or_create_employee(
        db,
        employee_id=emp,
        oa_name=oa.name,
        auto_register=payload.auto_register,
        ip_address=ip,
    )
    try:
        record, raw_key = create_user_api_key_record(
            db,
            owner=user,
            name=payload.name,
            expires_in_days=payload.expires_in_days,
            actor_type="oa_api",
            actor_id=f"{oa.name}({emp})",
            ip_address=ip,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return UserApiKeyCreatedOut(
        key=UserApiKeyOut.model_validate(record),
        api_key=raw_key,
        portal_url=settings.portal_public_url.rstrip("/"),
        auto_registered=created,
        initial_portal_password=init_portal_pwd,
    )


def _do_toggle_api_key(
    employee_id: str,
    key_id: int,
    payload: UserApiKeyToggleRequest | None,
    request: Request,
    oa: OaApiClient,
    db: Session,
) -> UserApiKeyOut:
    emp = _validate_employee_id(employee_id)
    user, _, _ = _get_or_create_employee(db, employee_id=emp, oa_name=oa.name, auto_register=False)
    key = db.get(UserApiKey, key_id)
    if not key:
        raise HTTPException(status_code=404, detail="API Key 不存在")
    if key.user_id != user.id:
        raise HTTPException(status_code=403, detail="无权操作其他员工的 API Key")
    key.is_active = (not key.is_active) if (payload is None or payload.is_active is None) else bool(payload.is_active)
    db.commit()
    db.refresh(key)
    record_audit(
        db,
        actor_type="oa_api",
        actor_id=f"{oa.name}({emp})",
        action="oa.bot.api_key.toggle",
        target_type="user_api_key",
        target_id=key.id,
        detail={"name": key.name, "is_active": key.is_active},
        ip_address=client_ip_from_request(request),
    )
    return UserApiKeyOut.model_validate(key)


def _do_delete_api_key(
    employee_id: str,
    key_id: int,
    request: Request,
    oa: OaApiClient,
    db: Session,
):
    emp = _validate_employee_id(employee_id)
    user, _, _ = _get_or_create_employee(db, employee_id=emp, oa_name=oa.name, auto_register=False)
    key = db.get(UserApiKey, key_id)
    if not key:
        raise HTTPException(status_code=404, detail="API Key 不存在")
    if key.user_id != user.id:
        raise HTTPException(status_code=403, detail="无权操作其他员工的 API Key")
    name = key.name
    prefix = key.key_prefix
    db.delete(key)
    db.commit()
    record_audit(
        db,
        actor_type="oa_api",
        actor_id=f"{oa.name}({emp})",
        action="oa.bot.api_key.delete",
        target_type="user_api_key",
        target_id=key_id,
        detail={"name": name, "prefix": prefix},
        ip_address=client_ip_from_request(request),
    )
    return {"status": "deleted", "id": key_id, "name": name}


@router.get("/employees/{employee_id}/api-keys", response_model=list[UserApiKeyOut])
def employee_list_api_keys(
    employee_id: str,
    _oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return _do_list_api_keys(employee_id, db)


@router.post("/employees/{employee_id}/api-keys", response_model=UserApiKeyCreatedOut, status_code=status.HTTP_201_CREATED)
def employee_create_api_key(
    employee_id: str,
    payload: OaBotApiKeyCreateRequest,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return _do_create_api_key(employee_id, payload, request, oa, db)


@router.post("/employees/{employee_id}/api-keys/{key_id}/toggle", response_model=UserApiKeyOut)
def employee_toggle_api_key(
    employee_id: str,
    key_id: int,
    request: Request,
    payload: UserApiKeyToggleRequest | None = Body(default=None),
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return _do_toggle_api_key(employee_id, key_id, payload, request, oa, db)


@router.delete("/employees/{employee_id}/api-keys/{key_id}")
def employee_delete_api_key(
    employee_id: str,
    key_id: int,
    request: Request,
    oa: OaApiClient = Depends(verify_oa_client),
    db: Session = Depends(get_db),
):
    return _do_delete_api_key(employee_id, key_id, request, oa, db)
