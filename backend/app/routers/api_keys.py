import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
import zipfile

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.database import get_db
from app.models import User, UserApiKey
from app.routers.helpers import client_ip_from_request
from app.schemas import (
    UserApiKeyCreatedOut,
    UserApiKeyCreateRequest,
    UserApiKeyOut,
    UserApiKeyToggleRequest,
)
from app.security import generate_user_api_key, get_current_user, is_personal_api_key_auth
from app.services.openwrt_client import get_effective_portal_url

router = APIRouter(prefix="/api/v1/api-keys", tags=["Employee Personal API Keys"])

MAX_KEYS_PER_USER = 10
_api_key_lock = threading.Lock()


def _forbid_pat_key_mutation(user: User) -> None:
    if is_personal_api_key_auth(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="个人 API Key 仅支持只读查询，不允许创建、启停或删除密钥，请通过 Web 控制台或 OA 服务号管理",
        )


def _locate_skill_dir() -> Path | None:
    # Works both on VM 203 (/opt/pve-portal/skills/pve-cloud) and local dev (<repo>/skills/pve-cloud)
    here = Path(__file__).resolve()
    candidates = [
        here.parents[3] / "skills" / "pve-cloud",
        Path("/opt/pve-portal/skills/pve-cloud"),
    ]
    for p in candidates:
        if p.is_dir() and (p / "SKILL.md").is_file():
            return p
    return None


def create_user_api_key_record(
    db: Session,
    *,
    owner: User,
    name: str,
    expires_in_days: int | None,
    actor_type: str,
    actor_id: str,
    ip_address: str | None = None,
) -> tuple[UserApiKey, str]:
    clean_name = name.strip()
    with _api_key_lock:
        count = db.query(UserApiKey).filter(UserApiKey.user_id == owner.id).count()
        if count >= MAX_KEYS_PER_USER:
            raise ValueError(f"每人最多创建 {MAX_KEYS_PER_USER} 个个人 API Key，请先删除闲置密钥")

        dup = (
            db.query(UserApiKey)
            .filter(UserApiKey.user_id == owner.id, UserApiKey.name == clean_name)
            .first()
        )
        if dup:
            raise ValueError(f"您名下已存在同名密钥 \"{clean_name}\"，请更换名称")

        raw_key, prefix, key_hash = generate_user_api_key()
        expires_at = (
            datetime.now(timezone.utc) + timedelta(days=expires_in_days)
            if expires_in_days is not None
            else None
        )
        record = UserApiKey(
            user_id=owner.id,
            name=clean_name,
            key_prefix=prefix,
            key_hash=key_hash,
            is_active=True,
            expires_at=expires_at,
        )
        db.add(record)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise ValueError(f"您名下已存在同名密钥 \"{clean_name}\"，请更换名称")
        db.refresh(record)

    record_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="api_key.create",
        target_type="user_api_key",
        target_id=record.id,
        detail={"name": record.name, "prefix": record.key_prefix, "expires_in_days": expires_in_days},
        ip_address=ip_address,
    )
    return record, raw_key


@router.get("", response_model=list[UserApiKeyOut])
def list_my_api_keys(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    keys = (
        db.query(UserApiKey)
        .filter(UserApiKey.user_id == user.id)
        .order_by(UserApiKey.id.desc())
        .all()
    )
    return [UserApiKeyOut.model_validate(k) for k in keys]


@router.post("", response_model=UserApiKeyCreatedOut, status_code=status.HTTP_201_CREATED)
def create_my_api_key(
    payload: UserApiKeyCreateRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _forbid_pat_key_mutation(user)
    try:
        record, raw_key = create_user_api_key_record(
            db,
            owner=user,
            name=payload.name,
            expires_in_days=payload.expires_in_days,
            actor_type="admin" if user.role == "admin" else "user",
            actor_id=user.username,
            ip_address=client_ip_from_request(request),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return UserApiKeyCreatedOut(
        key=UserApiKeyOut.model_validate(record),
        api_key=raw_key,
        portal_url=get_effective_portal_url(),
    )


@router.post("/{key_id}/toggle", response_model=UserApiKeyOut)
def toggle_my_api_key(
    key_id: int,
    request: Request,
    payload: UserApiKeyToggleRequest | None = Body(default=None),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _forbid_pat_key_mutation(user)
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
        actor_type="admin" if user.role == "admin" else "user",
        actor_id=user.username,
        action="api_key.toggle",
        target_type="user_api_key",
        target_id=key.id,
        detail={"name": key.name, "is_active": key.is_active},
        ip_address=client_ip_from_request(request),
    )
    return UserApiKeyOut.model_validate(key)


@router.delete("/{key_id}")
def delete_my_api_key(
    key_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _forbid_pat_key_mutation(user)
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
        actor_type="admin" if user.role == "admin" else "user",
        actor_id=user.username,
        action="api_key.delete",
        target_type="user_api_key",
        target_id=key_id,
        detail={"name": name, "prefix": prefix},
        ip_address=client_ip_from_request(request),
    )
    return {"status": "deleted", "id": key_id, "name": name}


@router.get("/skill-bundle")
def download_skill_bundle(_user: User = Depends(get_current_user)):
    """Download ready-to-install pve-cloud AI Skill bundle (.zip) containing SKILL.md and scripts/pve_cli.py."""
    skill_dir = _locate_skill_dir()
    if not skill_dir:
        raise HTTPException(status_code=404, detail="Skill 目录未部署在服务端")

    portal_url = get_effective_portal_url()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(skill_dir.rglob("*")):
            if f.is_file() and "__pycache__" not in f.parts and not f.name.endswith(".pyc"):
                rel = f.relative_to(skill_dir).as_posix()
                arc = f"pve-cloud/{rel}"
                zi = zipfile.ZipInfo.from_file(f, arcname=arc, strict_timestamps=False)
                zi.compress_type = zipfile.ZIP_DEFLATED
                if portal_url and rel in {"SKILL.md", "scripts/pve_cli.py"}:
                    text = f.read_text(encoding="utf-8").replace("\r\n", "\n")
                    if rel == "scripts/pve_cli.py":
                        text = text.replace(
                            'DEFAULT_PORTAL_URL = ""',
                            f"DEFAULT_PORTAL_URL = {json.dumps(portal_url)}",
                            1,
                        )
                    text = text.replace("http://<PORTAL_HOST>", portal_url)
                    zf.writestr(zi, text.encode("utf-8"))
                else:
                    zf.writestr(zi, f.read_bytes())
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="pve-cloud-skill.zip"'},
    )
