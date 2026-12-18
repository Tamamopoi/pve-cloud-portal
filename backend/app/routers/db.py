from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session, joinedload

from app.audit import record_audit
from app.database import get_db
from app.models import DbInstance, User
from app.routers.helpers import client_ip_from_request
from app.schemas import (
    DbInstanceCreatedOut,
    DbInstanceCreateRequest,
    DbInstanceExpandRequest,
    DbInstanceExternalAccessRequest,
    DbInstanceOut,
    DbInstancePowerRequest,
    DbInstanceResetPasswordRequest,
    DbSummaryResponse,
    EncryptedSecretEnvelopeOut,
    EncryptedSecretRequest,
)
from app.security import (
    decrypt_managed_secret,
    encrypt_secret_for_transit,
    get_current_user,
    is_personal_api_key_auth,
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

router = APIRouter(prefix="/api/v1/db", tags=["Department DBaaS (MySQL & Redis)"])


def _get_owned_db(db: Session, inst_id: int, user: User) -> DbInstance:
    inst = (
        db.query(DbInstance)
        .options(joinedload(DbInstance.owner))
        .filter(DbInstance.id == inst_id)
        .first()
    )
    if not inst:
        raise HTTPException(status_code=404, detail="数据库/缓存实例不存在")
    if inst.user_id != user.id and (user.role != "admin" or is_personal_api_key_auth(user)):
        raise HTTPException(status_code=403, detail="无权操作其他员工的实例")
    return inst


@router.get("/summary", response_model=DbSummaryResponse)
async def get_my_db_summary(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    instances = (
        db.query(DbInstance)
        .options(joinedload(DbInstance.owner))
        .filter(DbInstance.user_id == user.id)
        .order_by(DbInstance.id.desc())
        .all()
    )
    live_map = await fetch_live_stats_map(instances)
    include_pwd = not is_personal_api_key_auth(user)
    return DbSummaryResponse(
        quota=get_user_quota_summary(db, user),
        instances=[serialize_db_instance(i, live=live_map.get(i.id), include_password_meta=include_pwd) for i in instances],
        capacity_guide=CAPACITY_GUIDE,
    )


@router.get("/instances", response_model=list[DbInstanceOut])
async def list_my_db_instances(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    instances = (
        db.query(DbInstance)
        .options(joinedload(DbInstance.owner))
        .filter(DbInstance.user_id == user.id)
        .order_by(DbInstance.id.desc())
        .all()
    )
    live_map = await fetch_live_stats_map(instances)
    include_pwd = not is_personal_api_key_auth(user)
    return [serialize_db_instance(i, live=live_map.get(i.id), include_password_meta=include_pwd) for i in instances]


@router.post("/instances", response_model=DbInstanceCreatedOut, status_code=status.HTTP_201_CREATED)
async def create_my_db_instance(
    payload: DbInstanceCreateRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        inst, password = await create_db_instance(
            db,
            owner=user,
            engine=payload.engine,
            name=payload.name,
            quota_mb=payload.quota_mb,
            password=payload.password,
            redis_policy=payload.redis_policy,
            allow_external=payload.allow_external,
            actor_type="admin" if user.role == "admin" else "user",
            actor_id=user.username,
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    live_map = await fetch_live_stats_map([inst])
    return DbInstanceCreatedOut(
        instance=serialize_db_instance(
            inst,
            live=live_map.get(inst.id),
            owner_username=user.username,
            owner_employee_id=user.employee_id,
            include_password_meta=not is_personal_api_key_auth(user),
        ),
        password=password,
        connect_command_with_password=build_connect_command_with_password(inst, password),
    )


@router.get("/instances/{inst_id}", response_model=DbInstanceOut)
async def get_my_db_instance(inst_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    inst = _get_owned_db(db, inst_id, user)
    live_map = await fetch_live_stats_map([inst])
    return serialize_db_instance(inst, live=live_map.get(inst.id), include_password_meta=not is_personal_api_key_auth(user))


@router.post("/instances/{inst_id}/password", response_model=EncryptedSecretEnvelopeOut)
def get_my_db_instance_password(
    inst_id: int,
    payload: EncryptedSecretRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if is_personal_api_key_auth(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="个人 API Key 不允许读取托管密码，请在 Web 控制台查看",
        )
    inst = _get_owned_db(db, inst_id, user)
    if not inst.password_enc:
        raise HTTPException(status_code=404, detail="该实例暂无通过平台记录的密码，可点击「重置密码」后查看")
    try:
        plaintext = decrypt_managed_secret(inst.password_enc, aad=f"db:{inst.id}")
        if not plaintext:
            raise HTTPException(status_code=404, detail="该实例暂无通过平台记录的密码，可点击「重置密码」后查看")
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
        actor_type="admin" if user.role == "admin" else "user",
        actor_id=user.username,
        action="db.read_password",
        target_type="db_instance",
        target_id=inst.id,
        detail={"engine": inst.engine, "name": inst.name},
        ip_address=client_ip_from_request(request),
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return EncryptedSecretEnvelopeOut(**envelope)


@router.post("/instances/{inst_id}/expand", response_model=DbInstanceOut)
async def expand_my_db_instance(
    inst_id: int,
    payload: DbInstanceExpandRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    inst = _get_owned_db(db, inst_id, user)
    owner = inst.owner or user
    try:
        inst = await expand_db_instance(
            db,
            inst=inst,
            owner=owner,
            new_quota_mb=payload.quota_mb,
            actor_type="admin" if user.role == "admin" else "user",
            actor_id=user.username,
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    live_map = await fetch_live_stats_map([inst])
    return serialize_db_instance(inst, live=live_map.get(inst.id), include_password_meta=not is_personal_api_key_auth(user))


@router.post("/instances/{inst_id}/reset-password")
async def reset_my_db_password(
    inst_id: int,
    request: Request,
    payload: DbInstanceResetPasswordRequest | None = Body(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    inst = _get_owned_db(db, inst_id, user)
    req_body = payload or DbInstanceResetPasswordRequest()
    try:
        new_pwd = await reset_db_password(
            db,
            inst=inst,
            new_password=req_body.new_password,
            actor_type="admin" if user.role == "admin" else "user",
            actor_id=user.username,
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
        "new_password": new_pwd,
        "connect_command_with_password": build_connect_command_with_password(inst, new_pwd),
        "message": "密码已实时重置生效",
    }


@router.post("/instances/{inst_id}/external-access", response_model=DbInstanceOut)
async def toggle_my_db_external_access(
    inst_id: int,
    payload: DbInstanceExternalAccessRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    inst = _get_owned_db(db, inst_id, user)
    try:
        inst = await set_db_external_access(
            db,
            inst=inst,
            allow_external=payload.allow_external,
            actor_type="admin" if user.role == "admin" else "user",
            actor_id=user.username,
            ip_address=client_ip_from_request(request),
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    live_map = await fetch_live_stats_map([inst])
    return serialize_db_instance(inst, live=live_map.get(inst.id), include_password_meta=not is_personal_api_key_auth(user))


@router.post("/instances/{inst_id}/power", response_model=DbInstanceOut)
async def power_my_db_instance(
    inst_id: int,
    payload: DbInstancePowerRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    inst = _get_owned_db(db, inst_id, user)
    try:
        inst = await power_db_instance(
            db,
            inst=inst,
            action=payload.action,
            actor_type="admin" if user.role == "admin" else "user",
            actor_id=user.username,
            ip_address=client_ip_from_request(request),
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    live_map = await fetch_live_stats_map([inst])
    return serialize_db_instance(inst, live=live_map.get(inst.id), include_password_meta=not is_personal_api_key_auth(user))


@router.delete("/instances/{inst_id}")
async def delete_my_db_instance(
    inst_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    inst = _get_owned_db(db, inst_id, user)
    try:
        return await delete_db_instance(
            db,
            inst=inst,
            actor_type="admin" if user.role == "admin" else "user",
            actor_id=user.username,
            ip_address=client_ip_from_request(request),
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))
