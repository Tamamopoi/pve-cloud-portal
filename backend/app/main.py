import asyncio
from contextlib import asynccontextmanager
import logging
import secrets

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import Base, db_session, engine, get_db
from app.models import OaApiClient, OsTemplate, User
from app.routers import admin, api_keys, auth, console, db as db_router, nat, oa, oa_bot, vms
from app.security import bearer_scheme, get_docs_user, hash_password, resolve_docs_user, sha256_hex
from app.services.openwrt_client import get_effective_cors_origins, get_effective_portal_url, get_effective_wan_ip

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("pve_portal")
settings = get_settings()


def _migrate_sqlite_schema():
    """Idempotently add new columns to existing SQLite tables without losing data."""
    with engine.begin() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(users)")).fetchall()}
        if cols:
            if "db_quota_mb" not in cols:
                conn.execute(text("ALTER TABLE users ADD COLUMN db_quota_mb INTEGER NOT NULL DEFAULT 5120"))
                logger.info("Migrated users table: added db_quota_mb")
            if "redis_quota_mb" not in cols:
                conn.execute(text("ALTER TABLE users ADD COLUMN redis_quota_mb INTEGER NOT NULL DEFAULT 2048"))
                logger.info("Migrated users table: added redis_quota_mb")
            if "max_db_instances" not in cols:
                conn.execute(text("ALTER TABLE users ADD COLUMN max_db_instances INTEGER NOT NULL DEFAULT 6"))
                logger.info("Migrated users table: added max_db_instances")
            if "token_version" not in cols:
                conn.execute(text("ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 1"))
                logger.info("Migrated users table: added token_version")
            if "max_vms" not in cols:
                conn.execute(text("ALTER TABLE users ADD COLUMN max_vms INTEGER NOT NULL DEFAULT 5"))
                logger.info("Migrated users table: added max_vms")
        vm_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(vms)")).fetchall()}
        if vm_cols and "root_password_enc" not in vm_cols:
            conn.execute(text("ALTER TABLE vms ADD COLUMN root_password_enc TEXT"))
            logger.info("Migrated vms table: added root_password_enc")
        db_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(db_instances)")).fetchall()}
        if db_cols:
            if "allow_external" not in db_cols:
                conn.execute(text("ALTER TABLE db_instances ADD COLUMN allow_external BOOLEAN NOT NULL DEFAULT 0"))
                logger.info("Migrated db_instances table: added allow_external")
            if "password_enc" not in db_cols:
                conn.execute(text("ALTER TABLE db_instances ADD COLUMN password_enc TEXT"))
                logger.info("Migrated db_instances table: added password_enc")
        oa_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(oa_api_clients)")).fetchall()}
        if oa_cols and "scope" not in oa_cols:
            conn.execute(text("ALTER TABLE oa_api_clients ADD COLUMN scope VARCHAR(32) NOT NULL DEFAULT 'bot_only'"))
            logger.info("Migrated oa_api_clients table: added scope")


def _bootstrap_db():
    if settings.app_env == "production" and (
        settings.jwt_secret == "change-me-in-production" or len(settings.jwt_secret) < 16
    ):
        raise RuntimeError("Refusing to start in production with default or weak JWT_SECRET (< 16 chars)")
    Base.metadata.create_all(bind=engine)
    _migrate_sqlite_schema()
    with db_session() as db:
        # 1. Seed default OS template (Ubuntu 24.04 LTS -> PVE Template 9000)
        tpl = db.query(OsTemplate).filter(OsTemplate.code == "ubuntu-24.04").first()
        if not tpl:
            db.add(
                OsTemplate(
                    code="ubuntu-24.04",
                    name="Ubuntu 24.04 LTS",
                    pve_vmid=9000,
                    default_user="root",
                    min_disk_gb=32,
                    description="Ubuntu 24.04.5 LTS Cloud-Init（预装 qemu-guest-agent 与 OpenSSH，支持 root 密码登录与在线改密）",
                    is_active=True,
                )
            )
            db.commit()

        # 2. Seed initial admin account if none exists
        if db.query(User).filter(User.role == "admin").count() == 0:
            admin_pass = settings.initial_admin_password or secrets.token_urlsafe(12)
            db.add(
                User(
                    username=settings.initial_admin_username,
                    display_name="系统管理员",
                    password_hash=hash_password(admin_pass),
                    role="admin",
                    is_active=True,
                )
            )
            db.commit()
            logger.info("Seeded initial admin user '%s'", settings.initial_admin_username)

        # 3. Seed initial OA API client if configured and none exists
        if db.query(OaApiClient).count() == 0 and settings.initial_oa_token and settings.initial_oa_hmac_secret:
            init_scope = settings.initial_oa_client_scope if settings.initial_oa_client_scope in {"bot_only", "full_admin"} else "bot_only"
            db.add(
                OaApiClient(
                    name=settings.initial_oa_client_name,
                    token_prefix=settings.initial_oa_token[:12],
                    token_hash=sha256_hex(settings.initial_oa_token),
                    hmac_secret=settings.initial_oa_hmac_secret,
                    scope=init_scope,
                    is_active=True,
                )
            )
            db.commit()
            logger.info("Seeded initial OA API client '%s' (scope=%s)", settings.initial_oa_client_name, init_scope)


class DynamicCORSMiddleware(CORSMiddleware):
    """Evaluate allowed origins dynamically so auto-detected OpenWrt WAN IP changes apply without restart."""

    def is_allowed_origin(self, origin: str) -> bool:
        if self.allow_all_origins:
            return True
        return origin.rstrip("/") in get_effective_cors_origins()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _bootstrap_db()
    wan_ip = await asyncio.to_thread(get_effective_wan_ip, True)
    portal_url = get_effective_portal_url()
    logger.info(
        "Resolved OpenWrt WAN IP: %s | Portal public URL: %s",
        wan_ip or "(unresolved)",
        portal_url or "(unresolved)",
    )
    yield


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description=(
        "企业内网 Proxmox VE 自助云主机管理平台与 OA 对接 API。\n\n"
        "- **用户自助接口 (`/api/v1/*`)**：Web JWT 或个人 API Key（`pve_ak_...`）认证。\n"
        "- **OA 员工路径签名接口 (`/api/oa/v1/employees/{employee_id}/*`)**：Bearer Token + HMAC-SHA256 路径签名（`bot_only` 及以上）。\n"
        "- **OA 全局管理接口 (`/api/oa/v1/users|vms|...`)**：需 `full_admin` 权限范围的 OA 凭证。"
    ),
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)

app.add_middleware(
    DynamicCORSMiddleware,
    allow_origins=settings.explicit_cors_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Timestamp", "X-Nonce", "X-Signature"],
)

app.include_router(auth.router)
app.include_router(api_keys.router)
app.include_router(vms.router)
app.include_router(nat.router)
app.include_router(db_router.router)
app.include_router(console.router)
app.include_router(oa.router)
app.include_router(oa_bot.router)
app.include_router(admin.router)


_DOCS_UNAUTH_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>需要登录 - OpenAPI 文档</title>
<style>body{font-family:system-ui,sans-serif;background:#020617;color:#e2e8f0;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}
.box{background:#0f172a;border:1px solid #1e293b;border-radius:12px;padding:28px 32px;max-width:420px;text-align:center}
a{display:inline-block;margin-top:16px;padding:8px 18px;border-radius:8px;background:#4f46e5;color:#fff;text-decoration:none;font-size:14px}</style></head>
<body><div class="box"><h3>OpenAPI 文档需登录查看</h3><p style="color:#94a3b8;font-size:14px">请先在控制台完成登录（或在请求头携带 Authorization Bearer 凭证），再访问接口文档。</p><a href="/">前往登录控制台</a></div></body></html>"""


@app.get("/openapi.json", include_in_schema=False)
def protected_openapi(_user: User = Depends(get_docs_user)):
    return JSONResponse(app.openapi())


@app.get("/docs", include_in_schema=False)
def protected_swagger_ui(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
):
    if not resolve_docs_user(request, credentials, db):
        return HTMLResponse(_DOCS_UNAUTH_HTML, status_code=401)
    return get_swagger_ui_html(openapi_url="/openapi.json", title=f"{settings.app_name} - Swagger UI")


@app.get("/redoc", include_in_schema=False)
def protected_redoc(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
):
    if not resolve_docs_user(request, credentials, db):
        return HTMLResponse(_DOCS_UNAUTH_HTML, status_code=401)
    return get_redoc_html(openapi_url="/openapi.json", title=f"{settings.app_name} - ReDoc")


@app.get("/api/health", tags=["Health"])
def health():
    return {"status": "ok", "app": settings.app_name}
