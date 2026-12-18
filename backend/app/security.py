import base64
import hashlib
import hmac
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM, ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import OaApiClient, OaNonce, User, UserApiKey

settings = get_settings()
bearer_scheme = HTTPBearer(auto_error=False)
USER_API_KEY_PREFIX = "pve_ak_"
DOCS_SESSION_COOKIE = "pve_docs_session"


def extract_client_ip(request: Request) -> str | None:
    """Prefer X-Real-IP set unconditionally by local Nginx ($remote_addr) to prevent XFF spoofing."""
    real_ip = (request.headers.get("X-Real-IP") or "").strip()
    if real_ip:
        return real_ip
    xff = (request.headers.get("X-Forwarded-For") or "").strip()
    if xff:
        return xff.split(",")[-1].strip()
    if request.client:
        return request.client.host
    return None


def bump_token_version(user: User) -> None:
    """Increment user's token_version so all previously issued JWTs are immediately revoked."""
    user.token_version = int(user.token_version or 1) + 1


def generate_user_api_key() -> tuple[str, str, str]:
    """Generate a personal API key: returns (raw_key, key_prefix, sha256_hash)."""
    raw = f"{USER_API_KEY_PREFIX}{secrets.token_hex(24)}"
    return raw, raw[:15], sha256_hex(raw)


def is_personal_api_key_auth(user: User) -> bool:
    return bool(getattr(user, "_auth_via_api_key", False))


# ---------- Password Hashing ----------

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except Exception:
        return False


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


# ---------- Managed Secret Encryption (At-Rest AES-256-GCM & In-Transit X25519+ChaCha20-Poly1305) ----------

SECRET_AT_REST_PREFIX = "enc:v1:"
SECRET_TRANSIT_ALG = "X25519-HKDF-SHA256-CHACHA20POLY1305"


def _derive_at_rest_key() -> bytes:
    """Derive 32-byte AES-256-GCM key from dedicated SECRET_ENCRYPTION_KEY (or fallback HKDF from JWT_SECRET)."""
    raw_secret = settings.secret_encryption_key.strip()
    if raw_secret:
        ikm = raw_secret.encode("utf-8")
        info = b"pve-portal-secret-at-rest-key-v1"
    else:
        ikm = settings.jwt_secret.encode("utf-8")
        info = b"pve-portal-secret-at-rest-jwt-fallback-v1"
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"pve-portal-secret-at-rest-salt-v1",
        info=info,
    ).derive(ikm)


def encrypt_managed_secret(plaintext: str, *, aad: str) -> str:
    """Encrypt a managed VM/DB password for SQLite storage using AES-256-GCM with random nonce & row-bound AAD."""
    key = _derive_at_rest_key()
    nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
    token = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
    return f"{SECRET_AT_REST_PREFIX}{token}"


def decrypt_managed_secret(ciphertext_token: str | None, *, aad: str) -> str | None:
    """Decrypt a managed VM/DB password from SQLite storage. Rejects unencrypted or tampered payloads."""
    if not ciphertext_token:
        return None
    if not ciphertext_token.startswith(SECRET_AT_REST_PREFIX):
        raise ValueError("密码密文格式无效")
    try:
        raw = base64.urlsafe_b64decode(ciphertext_token[len(SECRET_AT_REST_PREFIX) :].encode("ascii"))
        if len(raw) < 28:
            raise ValueError("ciphertext too short")
        nonce, ct = raw[:12], raw[12:]
        key = _derive_at_rest_key()
        pt = AESGCM(key).decrypt(nonce, ct, aad.encode("utf-8"))
        return pt.decode("utf-8")
    except Exception as exc:
        raise ValueError("密码解密失败（加密密钥不匹配或密文已损坏）") from exc


def encrypt_secret_for_transit(plaintext: str, *, client_public_key_b64: str, aad: str) -> dict[str, str]:
    """Encrypt a secret for one-time admin display using ephemeral X25519 + HKDF-SHA256 + ChaCha20-Poly1305."""
    try:
        client_pub_bytes = base64.b64decode(client_public_key_b64.strip(), validate=True)
    except Exception as exc:
        raise ValueError("无效的客户端临时公钥编码") from exc
    if len(client_pub_bytes) != 32:
        raise ValueError("客户端临时公钥长度必须为 32 字节")

    try:
        client_pub = X25519PublicKey.from_public_bytes(client_pub_bytes)
        server_priv = X25519PrivateKey.generate()
        server_pub_bytes = server_priv.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        shared_secret = server_priv.exchange(client_pub)
    except Exception as exc:
        raise ValueError("无效的 X25519 客户端公钥") from exc

    if not any(shared_secret):
        raise ValueError("拒绝弱公钥（全零共享密钥）")

    transit_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=server_pub_bytes + client_pub_bytes,
        info=b"pve-portal-secret-transit-v1",
    ).derive(shared_secret)
    nonce = secrets.token_bytes(12)
    ct = ChaCha20Poly1305(transit_key).encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
    return {
        "alg": SECRET_TRANSIT_ALG,
        "server_public_key": base64.b64encode(server_pub_bytes).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ct).decode("ascii"),
    }


# ---------- JWT Auth for Web Users & Admins ----------

def create_access_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "username": user.username,
        "role": user.role,
        "tv": int(user.token_version or 1),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=settings.jwt_expire_hours)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def decode_access_token(token: str) -> dict[str, Any]:
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录已过期，请重新登录")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="无效的身份令牌")


def _authenticate_raw_token(raw_token: str, request: Request, db: Session, *, update_pat_usage: bool = True) -> User:
    # Personal API Key authentication (pve_ak_...)
    if raw_token.startswith(USER_API_KEY_PREFIX):
        key_hash = sha256_hex(raw_token)
        api_key = db.query(UserApiKey).filter(UserApiKey.key_hash == key_hash).first()
        if not api_key:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="无效的个人 API Key")
        if not api_key.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="该个人 API Key 已被禁用")
        now_dt = datetime.now(timezone.utc)
        if api_key.expires_at:
            exp = api_key.expires_at if api_key.expires_at.tzinfo else api_key.expires_at.replace(tzinfo=timezone.utc)
            if exp < now_dt:
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="该个人 API Key 已过期")
        user = db.get(User, api_key.user_id)
        if not user or not user.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="账号不存在或已被禁用")

        if update_pat_usage:
            # Update last_used_at throttled to once per 60s to avoid SQLite write contention
            prev = api_key.last_used_at
            if prev and not prev.tzinfo:
                prev = prev.replace(tzinfo=timezone.utc)
            if prev is None or (now_dt - prev).total_seconds() >= 60:
                api_key.last_used_at = now_dt
                api_key.last_used_ip = extract_client_ip(request)
                db.commit()

        setattr(user, "_auth_via_api_key", True)
        setattr(user, "_api_key_id", api_key.id)
        setattr(user, "_api_key_name", api_key.name)
        return user

    # Standard Web JWT authentication
    payload = decode_access_token(raw_token)
    try:
        user_id = int(payload["sub"])
    except (KeyError, ValueError, TypeError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="无效的身份令牌")
    user = db.get(User, user_id)
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="账号不存在或已被禁用")
    token_tv = payload.get("tv")
    if token_tv is None or int(token_tv) != int(user.token_version or 1):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录状态已失效，请重新登录")
    setattr(user, "_auth_via_api_key", False)
    return user


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    raw_token: str | None = None
    if credentials and credentials.scheme.lower() == "bearer":
        raw_token = credentials.credentials.strip()
    else:
        hdr_key = (request.headers.get("X-API-Key") or "").strip()
        if hdr_key:
            raw_token = hdr_key

    if not raw_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="请先登录或提供个人 API Key")

    return _authenticate_raw_token(raw_token, request, db, update_pat_usage=True)


def resolve_docs_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None,
    db: Session,
) -> User | None:
    """Authenticate OpenAPI/Swagger viewer via Bearer/X-API-Key header or HttpOnly docs session cookie."""
    raw_token: str | None = None
    if credentials and credentials.scheme.lower() == "bearer":
        raw_token = credentials.credentials.strip()
    elif (request.headers.get("X-API-Key") or "").strip():
        raw_token = (request.headers.get("X-API-Key") or "").strip()
    else:
        cookie_tok = (request.cookies.get(DOCS_SESSION_COOKIE) or "").strip()
        if cookie_tok and not cookie_tok.startswith(USER_API_KEY_PREFIX):
            raw_token = cookie_tok

    if not raw_token:
        return None
    try:
        return _authenticate_raw_token(raw_token, request, db, update_pat_usage=False)
    except HTTPException:
        return None


def get_docs_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    user = resolve_docs_user(request, credentials, db)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="查看 OpenAPI 文档需先登录平台或提供有效凭证",
        )
    return user


def get_current_admin(user: User = Depends(get_current_user)) -> User:
    if is_personal_api_key_auth(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="个人 API Key 仅限管理本人名下资源，不允许访问管理员后台接口",
        )
    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="需要管理员权限")
    return user


# ---------- OA API Auth: Bearer Token + HMAC-SHA256 + Timestamp + Nonce ----------

def build_oa_canonical_string(method: str, path_with_query: str, timestamp: str, nonce: str, body: bytes) -> str:
    body_hash = sha256_hex(body)
    return f"{method.upper()}\n{path_with_query}\n{timestamp}\n{nonce}\n{body_hash}"


def sign_oa_request(hmac_secret: str, method: str, path_with_query: str, timestamp: str, nonce: str, body: bytes) -> str:
    canonical = build_oa_canonical_string(method, path_with_query, timestamp, nonce, body)
    return hmac.new(hmac_secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()


async def verify_oa_client(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> OaApiClient:
    if not credentials or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing Authorization Bearer token")

    token = credentials.credentials.strip()
    token_hash = sha256_hex(token)
    client = db.query(OaApiClient).filter(OaApiClient.token_hash == token_hash, OaApiClient.is_active.is_(True)).first()
    if not client:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or disabled OA API token")

    ts_str = request.headers.get("X-Timestamp", "").strip()
    nonce = request.headers.get("X-Nonce", "").strip()
    signature = request.headers.get("X-Signature", "").strip().lower()

    if not ts_str or not nonce or not signature:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing required HMAC headers: X-Timestamp, X-Nonce, X-Signature",
        )

    try:
        ts_int = int(ts_str)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid X-Timestamp format (Unix seconds)")

    now_ts = int(time.time())
    if abs(now_ts - ts_int) > settings.oa_timestamp_tolerance_sec:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="X-Timestamp expired or out of window")

    if len(nonce) < 8 or len(nonce) > 128:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="X-Nonce length must be 8..128 chars")

    body = await request.body()
    path_with_query = request.url.path
    if request.url.query:
        path_with_query = f"{path_with_query}?{request.url.query}"

    expected = sign_oa_request(client.hmac_secret, request.method, path_with_query, ts_str, nonce, body)
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid X-Signature")

    # Anti-replay nonce check & cleanup
    now_dt = datetime.now(timezone.utc)
    db.query(OaNonce).filter(OaNonce.expires_at < now_dt).delete()
    existing_nonce = db.get(OaNonce, nonce)
    if existing_nonce is not None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Replay detected: duplicate X-Nonce")

    db.add(OaNonce(nonce=nonce, expires_at=now_dt + timedelta(seconds=settings.oa_timestamp_tolerance_sec * 2)))
    client.last_used_at = now_dt
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Replay detected: duplicate X-Nonce")
    return client


def verify_oa_admin_client(client: OaApiClient = Depends(verify_oa_client)) -> OaApiClient:
    """Require full_admin scope for platform-wide OA management endpoints (isolating bot_only clients)."""
    if (client.scope or "bot_only") != "full_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="该 OA API 凭证权限为 bot_only，仅允许访问员工自助路径接口 /api/oa/v1/employees/{employee_id}/*",
        )
    return client


# ---------- Short-lived One-Time Console WebSocket Tickets ----------

class ConsoleTicketStore:
    MAX_PER_USER = 5
    MAX_TOTAL = 1000

    def __init__(self):
        self._tickets: dict[str, dict[str, Any]] = {}

    def issue(self, vm_id: int, vmid: int, user_id: int, console_type: str, pve_data: dict[str, Any], ttl: int = 60) -> str:
        self._cleanup()
        # Evict excess tickets for the same user
        user_keys = [k for k, v in self._tickets.items() if v["user_id"] == user_id]
        while len(user_keys) >= self.MAX_PER_USER:
            oldest = user_keys.pop(0)
            self._tickets.pop(oldest, None)
        # Evict oldest overall if global cap reached
        while len(self._tickets) >= self.MAX_TOTAL:
            self._tickets.pop(next(iter(self._tickets)), None)

        ticket = secrets.token_urlsafe(32)
        self._tickets[ticket] = {
            "vm_id": vm_id,
            "vmid": vmid,
            "user_id": user_id,
            "console_type": console_type,
            "pve_data": pve_data,
            "expires_at": time.time() + ttl,
        }
        return ticket

    def consume(self, ticket: str, vm_id: int, console_type: str) -> dict[str, Any] | None:
        self._cleanup()
        entry = self._tickets.pop(ticket, None)
        if not entry:
            return None
        if entry["vm_id"] != vm_id or entry["console_type"] != console_type:
            return None
        if entry["expires_at"] < time.time():
            return None
        return entry

    def _cleanup(self):
        now = time.time()
        expired = [k for k, v in self._tickets.items() if v["expires_at"] < now]
        for k in expired:
            self._tickets.pop(k, None)


console_ticket_store = ConsoleTicketStore()


# ---------- Strong Password Policy & Readable Random Password ----------

PASSWORD_POLICY_HINT = "密码至少 8 位，且需包含大写字母、小写字母、数字、特殊符号中的至少 3 种（不能含空格或中文）"
_PWD_UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_PWD_LOWER = "abcdefghijkmnopqrstuvwxyz"
_PWD_DIGITS = "23456789"
_PWD_SPECIAL = "!#%^&*-_=+"
_PWD_ALPHABET = _PWD_UPPER + _PWD_LOWER + _PWD_DIGITS + _PWD_SPECIAL


def validate_strong_password(password: str) -> str:
    """Enforce company security scanner strong password policy: >=8 chars, >=3 of 4 ASCII classes."""
    if not isinstance(password, str) or len(password) < 8 or len(password) > 128:
        raise ValueError(PASSWORD_POLICY_HINT)
    if any(ch.isspace() or ord(ch) < 33 or ord(ch) > 126 for ch in password):
        raise ValueError("密码仅允许可见英文、数字与常用符号，不能包含空格、换行或中文字符")
    classes = 0
    if any("A" <= ch <= "Z" for ch in password):
        classes += 1
    if any("a" <= ch <= "z" for ch in password):
        classes += 1
    if any("0" <= ch <= "9" for ch in password):
        classes += 1
    if any(not ch.isalnum() for ch in password):
        classes += 1
    if classes < 3:
        raise ValueError(PASSWORD_POLICY_HINT)
    return password


def generate_readable_password(length: int = 14) -> str:
    """Generate a strong, unambiguous random password containing all 4 character classes."""
    length = max(length, 10)
    chars = [
        secrets.choice(_PWD_UPPER),
        secrets.choice(_PWD_LOWER),
        secrets.choice(_PWD_DIGITS),
        secrets.choice(_PWD_SPECIAL),
        *[secrets.choice(_PWD_ALPHABET) for _ in range(length - 4)],
    ]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


class SsoTicketStore:
    MAX_PER_USER = 5
    MAX_TOTAL = 1000

    def __init__(self):
        self._tickets: dict[str, dict[str, Any]] = {}

    def issue(self, user_id: int, employee_id: str, actor: str, ttl: int = 60) -> str:
        self._cleanup()
        user_keys = [k for k, v in self._tickets.items() if v["user_id"] == user_id]
        while len(user_keys) >= self.MAX_PER_USER:
            oldest = user_keys.pop(0)
            self._tickets.pop(oldest, None)
        while len(self._tickets) >= self.MAX_TOTAL:
            self._tickets.pop(next(iter(self._tickets)), None)

        ticket = secrets.token_urlsafe(32)
        self._tickets[ticket] = {
            "user_id": user_id,
            "employee_id": employee_id,
            "actor": actor,
            "expires_at": time.time() + ttl,
        }
        return ticket

    def consume(self, ticket: str) -> dict[str, Any] | None:
        self._cleanup()
        entry = self._tickets.pop(ticket, None)
        if not entry or entry["expires_at"] < time.time():
            return None
        return entry

    def _cleanup(self):
        now = time.time()
        expired = [k for k, v in self._tickets.items() if v["expires_at"] < now]
        for k in expired:
            self._tickets.pop(k, None)


sso_ticket_store = SsoTicketStore()
