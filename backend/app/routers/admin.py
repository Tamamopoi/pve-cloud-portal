import asyncio
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session, joinedload

from app.audit import record_audit
from app.database import get_db
from app.models import AuditLog, DbInstance, InviteCode, NatMapping, OaApiClient, User, VM
from app.routers.helpers import client_ip_from_request, serialize_nat, serialize_user, serialize_vm
from app.schemas import (
    AuditLogOut,
    DbInstanceOut,
    EncryptedSecretEnvelopeOut,
    EncryptedSecretRequest,
    InviteCreateRequest,
    InviteOut,
    NatMappingOut,
    OaClientCreatedOut,
    OaClientCreateRequest,
    OaClientOut,
    OaClientUpdateRequest,
    OaUserCreateRequest,
    OaUserUpdateRequest,
    UserOut,
    VmOut,
)
from app.security import (
    bump_token_version,
    decrypt_managed_secret,
    encrypt_secret_for_transit,
    get_current_admin,
    hash_password,
    sha256_hex,
)
from app.services.dbaas_manager import (
    delete_db_instance,
    fetch_live_stats_map,
    get_backup_status,
    serialize_db_instance,
    trigger_backup_now,
)
from app.services.openwrt_client import openwrt_client
from app.services.vm_manager import delete_vm_and_cleanup

router = APIRouter(prefix="/api/v1/admin", tags=["Admin Panel"])


@router.get("/overview")
async def admin_overview(_admin: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    users_count = db.query(User).count()
    vms_count = db.query(VM).count()
    running_vms = db.query(VM).filter(VM.status == "running").count()
    nats_count = db.query(NatMapping).count()
    active_invites = (
        db.query(InviteCode)
        .filter(InviteCode.is_revoked.is_(False), InviteCode.used_count < InviteCode.max_uses)
        .count()
    )
    oa_clients = db.query(OaApiClient).filter(OaApiClient.is_active.is_(True)).count()
    db_instances_all = db.query(DbInstance).all()
    db_instances_count = len(db_instances_all)
    running_db_instances = sum(1 for d in db_instances_all if d.status == "running")
    db_allocated_mb = sum(d.quota_mb for d in db_instances_all)
    try:
        openwrt_rules = await asyncio.to_thread(openwrt_client.list_all_redirects)
    except Exception:
        openwrt_rules = []
    return {
        "users_count": users_count,
        "vms_count": vms_count,
        "running_vms": running_vms,
        "nats_count": nats_count,
        "active_invites": active_invites,
        "oa_clients": oa_clients,
        "openwrt_redirects_count": len(openwrt_rules),
        "db_instances_count": db_instances_count,
        "running_db_instances": running_db_instances,
        "db_allocated_mb": db_allocated_mb,
    }


@router.get("/users", response_model=list[UserOut])
def admin_list_users(_admin: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    users = db.query(User).options(joinedload(User.vms), joinedload(User.db_instances)).order_by(User.id.desc()).all()
    return [serialize_user(u) for u in users]


@router.post("/users", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def admin_create_user(
    payload: OaUserCreateRequest,
    request: Request,
    admin: User = Depends(get_current_admin),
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
        actor_type="admin",
        actor_id=admin.username,
        action="admin.user.create",
        target_type="user",
        target_id=user.id,
        ip_address=client_ip_from_request(request),
    )
    return serialize_user(user, vm_count=0)


@router.patch("/users/{user_id}", response_model=UserOut)
def admin_update_user(
    user_id: int,
    payload: OaUserUpdateRequest,
    request: Request,
    admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    user = db.query(User).options(joinedload(User.vms), joinedload(User.db_instances)).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    if user.id == admin.id and payload.is_active is False:
        raise HTTPException(status_code=400, detail="不能禁用当前登录的管理员账号")
    changed_fields: dict[str, object] = {}
    if payload.employee_id is not None:
        clean_emp = payload.employee_id.strip() or None
        if clean_emp:
            dup = db.query(User).filter(User.employee_id == clean_emp, User.id != user.id).first()
            if dup:
                raise HTTPException(status_code=409, detail="工号已被其他用户使用")
        user.employee_id = clean_emp
        changed_fields["employee_id"] = clean_emp
    if payload.email is not None:
        user.email = payload.email
        changed_fields["email"] = payload.email
    if payload.display_name is not None:
        user.display_name = payload.display_name
        changed_fields["display_name"] = payload.display_name
    if payload.password is not None:
        user.password_hash = hash_password(payload.password)
        bump_token_version(user)
        changed_fields["password_changed"] = True
    if payload.role is not None:
        if user.id == admin.id and payload.role != "admin":
            raise HTTPException(status_code=400, detail="不能降权当前登录的管理员账号")
        if payload.role != user.role:
            user.role = payload.role
            bump_token_version(user)
            changed_fields["role"] = payload.role
    if payload.is_active is not None:
        user.is_active = payload.is_active
        if not payload.is_active:
            bump_token_version(user)
        changed_fields["is_active"] = payload.is_active
    if payload.max_vms is not None:
        user.max_vms = payload.max_vms
        changed_fields["max_vms"] = payload.max_vms
    if payload.db_quota_mb is not None:
        user.db_quota_mb = payload.db_quota_mb
        changed_fields["db_quota_mb"] = payload.db_quota_mb
    if payload.redis_quota_mb is not None:
        user.redis_quota_mb = payload.redis_quota_mb
        changed_fields["redis_quota_mb"] = payload.redis_quota_mb
    if payload.max_db_instances is not None:
        user.max_db_instances = payload.max_db_instances
        changed_fields["max_db_instances"] = payload.max_db_instances
    db.commit()
    db.refresh(user)
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="admin.user.update",
        target_type="user",
        target_id=user.id,
        detail=changed_fields or None,
        ip_address=client_ip_from_request(request),
    )
    return serialize_user(user)


@router.delete("/users/{user_id}")
async def admin_delete_user(
    user_id: int,
    request: Request,
    force: bool = Query(default=False),
    admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="不能删除当前管理员账号")
    user = (
        db.query(User)
        .options(joinedload(User.vms).joinedload(VM.nat_mappings), joinedload(User.db_instances))
        .filter(User.id == user_id)
        .first()
    )
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    if (user.vms or user.db_instances) and not force:
        raise HTTPException(status_code=409, detail="该用户仍有虚拟机或数据库实例，请先清理或开启强制删除")
    deleted_vms = 0
    for vm in list(user.vms):
        await delete_vm_and_cleanup(
            db, vm=vm, actor_type="admin", actor_id=admin.username, ip_address=client_ip_from_request(request)
        )
        deleted_vms += 1
    deleted_dbs = 0
    for inst in list(user.db_instances):
        await delete_db_instance(
            db, inst=inst, actor_type="admin", actor_id=admin.username, ip_address=client_ip_from_request(request)
        )
        deleted_dbs += 1
    username = user.username
    db.delete(user)
    db.commit()
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="admin.user.delete",
        target_type="user",
        target_id=user_id,
        detail={"username": username, "deleted_vms": deleted_vms, "deleted_dbs": deleted_dbs},
        ip_address=client_ip_from_request(request),
    )
    return {"status": "deleted", "user_id": user_id}


@router.get("/invites", response_model=list[InviteOut])
def admin_list_invites(_admin: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    return [InviteOut.model_validate(i) for i in db.query(InviteCode).order_by(InviteCode.id.desc()).limit(200).all()]


@router.post("/invites", response_model=InviteOut, status_code=status.HTTP_201_CREATED)
def admin_create_invite(
    payload: InviteCreateRequest,
    request: Request,
    admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    code = f"INV-{secrets.token_hex(8).upper()}"
    invite = InviteCode(
        code=code,
        employee_id=payload.employee_id,
        email=payload.email,
        display_name=payload.display_name,
        note=payload.note,
        max_uses=payload.max_uses,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=payload.expires_in_hours),
        created_by=f"admin:{admin.username}",
    )
    db.add(invite)
    db.commit()
    db.refresh(invite)
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="admin.invite.create",
        target_type="invite_code",
        target_id=invite.id,
        ip_address=client_ip_from_request(request),
    )
    return InviteOut.model_validate(invite)


@router.delete("/invites/{invite_id}")
def admin_revoke_invite(
    invite_id: int,
    request: Request,
    admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    invite = db.get(InviteCode, invite_id)
    if not invite:
        raise HTTPException(status_code=404, detail="邀请码不存在")
    invite.is_revoked = True
    db.commit()
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="admin.invite.revoke",
        target_type="invite_code",
        target_id=invite.id,
        detail={"code": invite.code, "employee_id": invite.employee_id},
        ip_address=client_ip_from_request(request),
    )
    return {"status": "revoked", "id": invite.id}


@router.get("/oa-clients", response_model=list[OaClientOut])
def admin_list_oa_clients(_admin: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    return [OaClientOut.model_validate(c) for c in db.query(OaApiClient).order_by(OaApiClient.id.desc()).all()]


@router.post("/oa-clients", response_model=OaClientCreatedOut, status_code=status.HTTP_201_CREATED)
def admin_create_oa_client(
    payload: OaClientCreateRequest,
    request: Request,
    admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    if db.query(OaApiClient).filter(OaApiClient.name == payload.name).first():
        raise HTTPException(status_code=409, detail="OA 客户端名称已存在")
    bearer_token = f"oa_{secrets.token_urlsafe(32)}"
    hmac_secret = secrets.token_hex(32)
    client = OaApiClient(
        name=payload.name,
        token_prefix=bearer_token[:12],
        token_hash=sha256_hex(bearer_token),
        hmac_secret=hmac_secret,
        scope=payload.scope,
        is_active=True,
    )
    db.add(client)
    db.commit()
    db.refresh(client)
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="admin.oa_client.create",
        target_type="oa_api_client",
        target_id=client.id,
        detail={"name": client.name, "scope": client.scope},
        ip_address=client_ip_from_request(request),
    )
    return OaClientCreatedOut(
        **OaClientOut.model_validate(client).model_dump(),
        bearer_token=bearer_token,
        hmac_secret=hmac_secret,
    )


@router.patch("/oa-clients/{client_id}", response_model=OaClientOut)
def admin_update_oa_client(
    client_id: int,
    payload: OaClientUpdateRequest,
    request: Request,
    admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    client = db.get(OaApiClient, client_id)
    if not client:
        raise HTTPException(status_code=404, detail="OA 客户端不存在")
    changes: dict[str, object] = {"name": client.name}
    if payload.scope is not None:
        client.scope = payload.scope
        changes["scope"] = payload.scope
    if payload.is_active is not None:
        client.is_active = payload.is_active
        changes["is_active"] = payload.is_active
    db.commit()
    db.refresh(client)
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="admin.oa_client.update",
        target_type="oa_api_client",
        target_id=client.id,
        detail=changes,
        ip_address=client_ip_from_request(request),
    )
    return OaClientOut.model_validate(client)


@router.post("/oa-clients/{client_id}/toggle", response_model=OaClientOut)
def admin_toggle_oa_client(
    client_id: int,
    request: Request,
    admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    client = db.get(OaApiClient, client_id)
    if not client:
        raise HTTPException(status_code=404, detail="OA 客户端不存在")
    client.is_active = not client.is_active
    db.commit()
    db.refresh(client)
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="admin.oa_client.toggle",
        target_type="oa_api_client",
        target_id=client.id,
        detail={"name": client.name, "is_active": client.is_active},
        ip_address=client_ip_from_request(request),
    )
    return OaClientOut.model_validate(client)


@router.delete("/oa-clients/{client_id}")
def admin_delete_oa_client(
    client_id: int,
    request: Request,
    admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    client = db.get(OaApiClient, client_id)
    if not client:
        raise HTTPException(status_code=404, detail="OA 客户端不存在")
    name = client.name
    db.delete(client)
    db.commit()
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="admin.oa_client.delete",
        target_type="oa_api_client",
        target_id=client_id,
        detail={"name": name},
        ip_address=client_ip_from_request(request),
    )
    return {"status": "deleted", "id": client_id}


@router.get("/vms", response_model=list[VmOut])
def admin_list_all_vms(_admin: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    vms = db.query(VM).options(joinedload(VM.nat_mappings), joinedload(VM.owner)).order_by(VM.id.desc()).all()
    return [serialize_vm(vm, include_password_meta=True) for vm in vms]


@router.post("/vms/{vm_id}/root-password", response_model=EncryptedSecretEnvelopeOut)
def admin_get_vm_root_password(
    vm_id: int,
    payload: EncryptedSecretRequest,
    request: Request,
    response: Response,
    admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    vm = db.get(VM, vm_id)
    if not vm:
        raise HTTPException(status_code=404, detail="虚拟机不存在")
    if not vm.root_password_enc:
        raise HTTPException(status_code=404, detail="该虚拟机暂无通过平台记录的 root 密码")
    try:
        plaintext = decrypt_managed_secret(vm.root_password_enc, aad=f"vm:{vm.id}")
        if not plaintext:
            raise HTTPException(status_code=404, detail="该虚拟机暂无通过平台记录的 root 密码")
        envelope = encrypt_secret_for_transit(
            plaintext,
            client_public_key_b64=payload.client_public_key,
            aad=f"vm:{vm.id}",
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="admin.vm.read_root_password",
        target_type="vm",
        target_id=vm.id,
        detail={"vmid": vm.vmid, "name": vm.name},
        ip_address=client_ip_from_request(request),
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return EncryptedSecretEnvelopeOut(**envelope)


@router.get("/nat-mappings", response_model=list[NatMappingOut])
def admin_list_all_nats(_admin: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    nats = db.query(NatMapping).options(joinedload(NatMapping.vm)).order_by(NatMapping.id.desc()).all()
    return [serialize_nat(m) for m in nats]


@router.get("/openwrt-redirects")
async def admin_list_openwrt_redirects(_admin: User = Depends(get_current_admin)):
    return await asyncio.to_thread(openwrt_client.list_all_redirects)


@router.get("/db-instances", response_model=list[DbInstanceOut])
async def admin_list_all_db_instances(_admin: User = Depends(get_current_admin), db: Session = Depends(get_db)):
    items = db.query(DbInstance).options(joinedload(DbInstance.owner)).order_by(DbInstance.id.desc()).all()
    live_map = await fetch_live_stats_map(items)
    return [serialize_db_instance(i, live=live_map.get(i.id), include_password_meta=True) for i in items]


@router.post("/db-instances/{inst_id}/password", response_model=EncryptedSecretEnvelopeOut)
def admin_get_db_instance_password(
    inst_id: int,
    payload: EncryptedSecretRequest,
    request: Request,
    response: Response,
    admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    inst = db.get(DbInstance, inst_id)
    if not inst:
        raise HTTPException(status_code=404, detail="数据库/缓存实例不存在")
    if not inst.password_enc:
        raise HTTPException(status_code=404, detail="该实例暂无通过平台记录的密码")
    try:
        plaintext = decrypt_managed_secret(inst.password_enc, aad=f"db:{inst.id}")
        if not plaintext:
            raise HTTPException(status_code=404, detail="该实例暂无通过平台记录的密码")
        envelope = encrypt_secret_for_transit(
            plaintext,
            client_public_key_b64=payload.client_public_key,
            aad=f"db:{inst.id}",
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="admin.db.read_password",
        target_type="db_instance",
        target_id=inst.id,
        detail={"engine": inst.engine, "name": inst.name},
        ip_address=client_ip_from_request(request),
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return EncryptedSecretEnvelopeOut(**envelope)


@router.delete("/db-instances/{inst_id}")
async def admin_delete_db_instance(
    inst_id: int,
    request: Request,
    admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    inst = db.get(DbInstance, inst_id)
    if not inst:
        raise HTTPException(status_code=404, detail="数据库/缓存实例不存在")
    try:
        return await delete_db_instance(
            db, inst=inst, actor_type="admin", actor_id=admin.username, ip_address=client_ip_from_request(request)
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/db-backups")
async def admin_get_db_backups(_admin: User = Depends(get_current_admin)):
    try:
        return await get_backup_status()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.post("/db-backups/run")
async def admin_trigger_db_backup(
    request: Request,
    admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    try:
        res = await trigger_backup_now()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    record_audit(
        db,
        actor_type="admin",
        actor_id=admin.username,
        action="admin.db_backup.run",
        target_type="dbaas_backup",
        target_id="manual",
        detail={"snapshot": (res.get("latest") or {}).get("snapshot")},
        ip_address=client_ip_from_request(request),
    )
    return res


@router.get("/audit-logs", response_model=list[AuditLogOut])
def admin_list_audit_logs(
    limit: int = Query(default=100, ge=1, le=500),
    _admin: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    logs = db.query(AuditLog).order_by(AuditLog.id.desc()).limit(limit).all()
    return [AuditLogOut.model_validate(a) for a in logs]
