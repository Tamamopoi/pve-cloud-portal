from datetime import datetime, timezone
import threading
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.config import get_settings
from app.database import get_db
from app.models import InviteCode, User
from app.routers.helpers import client_ip_from_request, serialize_user
from app.schemas import (
    ChangePasswordRequest,
    PlatformLimitsOut,
    SelfSsoLinkOut,
    SsoExchangeRequest,
    TokenResponse,
    UserLoginRequest,
    UserOut,
    UserRegisterRequest,
)
from app.security import (
    DOCS_SESSION_COOKIE,
    bump_token_version,
    create_access_token,
    get_current_user,
    hash_password,
    is_personal_api_key_auth,
    sso_ticket_store,
    verify_password,
)
from app.services.openwrt_client import get_effective_portal_url, get_effective_wan_ip

router = APIRouter(prefix="/api/v1", tags=["Auth & Platform"])
settings = get_settings()
_register_lock = threading.Lock()


def _set_docs_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=DOCS_SESSION_COOKIE,
        value=token,
        httponly=True,
        samesite="lax",
        path="/",
        max_age=settings.jwt_expire_hours * 3600,
    )


@router.get("/limits", response_model=PlatformLimitsOut)
def get_platform_limits(user: User = Depends(get_current_user)):
    return PlatformLimitsOut(
        max_cores=settings.vm_max_cores,
        max_memory_gb=settings.vm_max_memory_mb // 1024,
        min_disk_gb=settings.vm_min_disk_gb,
        max_disk_gb=settings.vm_max_disk_gb,
        default_max_vms_per_user=user.max_vms or settings.vm_default_max_per_user,
        storage=settings.vm_storage,
        bridge=settings.vm_bridge,
        wan_ip=get_effective_wan_ip(),
        nat_port_min=settings.nat_port_min,
        nat_port_max=settings.nat_port_max,
    )


@router.post("/auth/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register_with_invite(
    payload: UserRegisterRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """非自由注册：仅允许凭 OA 签发的有效邀请码自助完成账号注册。"""
    with _register_lock:
        invite = db.query(InviteCode).filter(InviteCode.code == payload.invite_code.strip()).first()
        if not invite:
            raise HTTPException(status_code=400, detail="邀请码无效，请通过公司 OA 申请注册资格")
        if invite.is_revoked:
            raise HTTPException(status_code=400, detail="该邀请码已被撤销")
        if invite.used_count >= invite.max_uses:
            raise HTTPException(status_code=400, detail="该邀请码已使用完")
        if invite.expires_at:
            exp = invite.expires_at if invite.expires_at.tzinfo else invite.expires_at.replace(tzinfo=timezone.utc)
            if exp < datetime.now(timezone.utc):
                raise HTTPException(status_code=400, detail="该邀请码已过期")

        if db.query(User).filter(User.username == payload.username).first():
            raise HTTPException(status_code=409, detail="用户名已存在")

        employee_id = invite.employee_id
        if employee_id and db.query(User).filter(User.employee_id == employee_id).first():
            raise HTTPException(status_code=409, detail="该工号已绑定已有账号")

        user = User(
            username=payload.username,
            employee_id=employee_id,
            email=payload.email or invite.email,
            display_name=payload.display_name or invite.display_name or payload.username,
            password_hash=hash_password(payload.password),
            role="user",
            is_active=True,
        )
        db.add(user)
        try:
            db.flush()
            updated = (
                db.query(InviteCode)
                .filter(
                    InviteCode.id == invite.id,
                    InviteCode.is_revoked.is_(False),
                    InviteCode.used_count < InviteCode.max_uses,
                )
                .update(
                    {
                        InviteCode.used_count: InviteCode.used_count + 1,
                        InviteCode.used_by_user_id: user.id,
                        InviteCode.used_at: datetime.now(timezone.utc),
                    },
                    synchronize_session=False,
                )
            )
            if updated != 1:
                db.rollback()
                raise HTTPException(status_code=400, detail="该邀请码已使用完或已被撤销")
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(status_code=409, detail="用户名或工号已被占用")
        db.refresh(user)

    record_audit(
        db,
        actor_type="user",
        actor_id=user.username,
        action="auth.register",
        target_type="user",
        target_id=user.id,
        detail={"invite_id": invite.id, "employee_id": user.employee_id},
        ip_address=client_ip_from_request(request),
    )

    token = create_access_token(user)
    _set_docs_cookie(response, token)
    return TokenResponse(access_token=token, user=serialize_user(user, vm_count=0))


@router.post("/auth/login", response_model=TokenResponse)
def login(payload: UserLoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.username == payload.username).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="账号已被禁用，请联系管理员或 OA")

    record_audit(
        db,
        actor_type="admin" if user.role == "admin" else "user",
        actor_id=user.username,
        action="auth.login",
        target_type="user",
        target_id=user.id,
        ip_address=client_ip_from_request(request),
    )
    token = create_access_token(user)
    _set_docs_cookie(response, token)
    return TokenResponse(access_token=token, user=serialize_user(user))


@router.post("/auth/logout")
def logout(response: Response):
    """清除 OpenAPI 文档会话 Cookie。"""
    response.delete_cookie(key=DOCS_SESSION_COOKIE, path="/")
    return {"status": "ok"}


@router.post("/auth/sso-exchange", response_model=TokenResponse)
def exchange_sso_ticket(
    payload: SsoExchangeRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """将 OA 服务号签发的一次性免密 SSO 票据兑换为 Web 控制台 JWT 登录态。"""
    entry = sso_ticket_store.consume(payload.sso_ticket.strip())
    if not entry:
        raise HTTPException(status_code=401, detail="免密登录链接无效或已过期，请从 OA 服务号重新进入")
    user = db.get(User, entry["user_id"])
    if not user or not user.is_active:
        raise HTTPException(status_code=403, detail="账号不存在或已被禁用")

    record_audit(
        db,
        actor_type="admin" if user.role == "admin" else "user",
        actor_id=user.username,
        action="auth.sso_login",
        target_type="user",
        target_id=user.id,
        detail={"employee_id": user.employee_id, "issued_by": entry["actor"]},
        ip_address=client_ip_from_request(request),
    )
    token = create_access_token(user)
    _set_docs_cookie(response, token)
    return TokenResponse(access_token=token, user=serialize_user(user))


@router.get("/auth/me", response_model=UserOut)
def get_me(user: User = Depends(get_current_user)):
    return serialize_user(user)


@router.post("/auth/sso-link", response_model=SelfSsoLinkOut)
def issue_self_sso_link(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """签发一次性免密 Web 控制台登录链接（仅限已登录的 Web 会话，禁止个人 API Key 调用以防提权）。"""
    if is_personal_api_key_auth(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="个人 API Key 不允许签发免密 Web 登录链接，请通过 OA 服务号或账号密码登录控制台",
        )
    ttl = 120
    ticket = sso_ticket_store.issue(
        user_id=user.id,
        employee_id=user.employee_id or user.username,
        actor=f"self:{user.username}",
        ttl=ttl,
    )
    portal_url = get_effective_portal_url()
    record_audit(
        db,
        actor_type="admin" if user.role == "admin" else "user",
        actor_id=user.username,
        action="auth.self_sso_issue",
        target_type="user",
        target_id=user.id,
        ip_address=client_ip_from_request(request),
    )
    return SelfSsoLinkOut(
        sso_ticket=ticket,
        login_url=f"{portal_url}/?sso_ticket={ticket}",
        expires_in=ttl,
    )


@router.post("/auth/change-password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if is_personal_api_key_auth(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="个人 API Key 不允许修改平台登录密码，请在 Web 控制台操作",
        )
    if not verify_password(payload.old_password, user.password_hash):
        raise HTTPException(status_code=400, detail="原密码不正确")
    user.password_hash = hash_password(payload.new_password)
    bump_token_version(user)
    db.commit()
    db.refresh(user)
    record_audit(
        db,
        actor_type="admin" if user.role == "admin" else "user",
        actor_id=user.username,
        action="auth.change_password",
        target_type="user",
        target_id=user.id,
        ip_address=client_ip_from_request(request),
    )
    new_token = create_access_token(user)
    _set_docs_cookie(response, new_token)
    return {"status": "ok", "message": "密码修改成功（历史登录态已全部失效）", "access_token": new_token}
