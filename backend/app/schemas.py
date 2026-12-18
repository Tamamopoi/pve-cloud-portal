from datetime import datetime
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator
import re

from app.security import validate_strong_password


VM_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9\-]{1,40}$")
DB_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_\-]{1,40}$")
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.\-]{3,40}$")


# ---------- Auth & Users ----------

class UserRegisterRequest(BaseModel):
    invite_code: str = Field(..., min_length=6, max_length=64, description="OA 签发的一次性注册邀请码")
    username: str = Field(..., min_length=3, max_length=40)
    password: str = Field(..., min_length=8, max_length=128)
    email: str | None = Field(default=None, max_length=128)
    display_name: str | None = Field(default=None, max_length=128)

    @field_validator("username")
    @classmethod
    def check_username(cls, v: str) -> str:
        if not USERNAME_RE.match(v):
            raise ValueError("用户名需为 3~40 位字母、数字、下划线、点或连字符")
        return v

    @field_validator("password")
    @classmethod
    def check_password(cls, v: str) -> str:
        return validate_strong_password(v)


class UserLoginRequest(BaseModel):
    username: str
    password: str


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str = Field(..., min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def check_new_password(cls, v: str) -> str:
        return validate_strong_password(v)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    employee_id: str | None = None
    email: str | None = None
    display_name: str | None = None
    role: str
    is_active: bool
    vm_count: int = 0
    max_vms: int = 5
    db_count: int = 0
    db_quota_mb: int = 5120
    redis_quota_mb: int = 2048
    max_db_instances: int = 6
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class SsoExchangeRequest(BaseModel):
    sso_ticket: str = Field(..., min_length=16, max_length=256)


# ---------- OA Service Account (Bot) Auto-Register & SSO ----------

class OaEmployeeAutoRegisterRequest(BaseModel):
    employee_id: str | None = Field(default=None, min_length=2, max_length=64, description="员工工号（路径版 /employees/{employee_id}/register 可省略）")
    display_name: str | None = Field(default=None, max_length=128)
    email: str | None = Field(default=None, max_length=128)
    reset_if_exists: bool = Field(default=False, description="工号已存在时是否顺便重置并返回新的随机登录密码")


class OaEmployeeAutoRegisterOut(BaseModel):
    created: bool
    password_reset: bool = False
    user: UserOut
    initial_password: str | None = None
    portal_url: str
    message: str


class OaEmployeeResetPortalPasswordOut(BaseModel):
    user: UserOut
    new_password: str
    portal_url: str
    message: str


class OaEmployeeSsoRequest(BaseModel):
    auto_register: bool = Field(default=True, description="若该工号尚未注册，是否自动注册并签发免密链接")
    display_name: str | None = Field(default=None, max_length=128)
    email: str | None = Field(default=None, max_length=128)
    ttl_seconds: int = Field(default=120, ge=30, le=600)


class OaEmployeeSsoOut(BaseModel):
    sso_ticket: str
    login_url: str
    expires_in: int
    user: UserOut
    auto_registered: bool = False
    initial_password: str | None = None


# ---------- Invite Codes ----------

class InviteCreateRequest(BaseModel):
    employee_id: str | None = Field(default=None, max_length=64)
    email: str | None = Field(default=None, max_length=128)
    display_name: str | None = Field(default=None, max_length=128)
    note: str | None = Field(default=None, max_length=256)
    max_uses: int = Field(default=1, ge=1, le=100)
    expires_in_hours: int = Field(default=72, ge=1, le=8760)


class InviteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    employee_id: str | None = None
    email: str | None = None
    display_name: str | None = None
    note: str | None = None
    max_uses: int
    used_count: int
    is_revoked: bool
    expires_at: datetime | None = None
    used_by_user_id: int | None = None
    used_at: datetime | None = None
    created_by: str
    created_at: datetime


# ---------- OA User CRUD ----------

class OaUserCreateRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=40)
    password: str = Field(..., min_length=8, max_length=128)
    employee_id: str | None = Field(default=None, max_length=64)
    email: str | None = Field(default=None, max_length=128)
    display_name: str | None = Field(default=None, max_length=128)
    role: Literal["user", "admin"] = "user"

    @field_validator("username")
    @classmethod
    def check_username(cls, v: str) -> str:
        if not USERNAME_RE.match(v):
            raise ValueError("用户名需为 3~40 位字母、数字、下划线、点或连字符")
        return v

    @field_validator("password")
    @classmethod
    def check_password(cls, v: str) -> str:
        return validate_strong_password(v)


class OaUserUpdateRequest(BaseModel):
    employee_id: str | None = Field(default=None, max_length=64)
    email: str | None = Field(default=None, max_length=128)
    display_name: str | None = Field(default=None, max_length=128)
    password: str | None = Field(default=None, min_length=8, max_length=128)
    role: Literal["user", "admin"] | None = None
    is_active: bool | None = None
    max_vms: int | None = Field(default=None, ge=1, le=50)
    db_quota_mb: int | None = Field(default=None, ge=512, le=51200)
    redis_quota_mb: int | None = Field(default=None, ge=256, le=20480)
    max_db_instances: int | None = Field(default=None, ge=1, le=30)

    @field_validator("password")
    @classmethod
    def check_password(cls, v: str | None) -> str | None:
        if v is not None:
            return validate_strong_password(v)
        return v


# ---------- OA API Clients ----------

class OaClientCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=64)
    scope: Literal["bot_only", "full_admin"] = Field(
        default="bot_only",
        description="权限范围：bot_only（仅限员工自助路径接口）或 full_admin（含全平台管理接口）",
    )


class OaClientUpdateRequest(BaseModel):
    scope: Literal["bot_only", "full_admin"] | None = None
    is_active: bool | None = None


class OaClientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    token_prefix: str
    scope: str = "bot_only"
    is_active: bool
    created_at: datetime
    last_used_at: datetime | None = None


class OaClientCreatedOut(OaClientOut):
    bearer_token: str
    hmac_secret: str


# ---------- OS Templates ----------

class OsTemplateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    pve_vmid: int
    default_user: str
    min_disk_gb: int
    description: str | None = None
    is_active: bool


# ---------- NAT Mappings ----------

class NatMappingCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=48, description="映射名称，如 web / api / mysql")
    protocol: Literal["tcp", "udp", "tcp udp"] = "tcp"
    wan_port: int | None = Field(default=None, ge=10000, le=60000, description="外网端口（10000~60000），留空自动分配")
    lan_port: int = Field(..., ge=1, le=65535, description="虚拟机内网端口")


class OaNatMappingCreateRequest(NatMappingCreateRequest):
    vm_id: int


class NatMappingUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=48)
    protocol: Literal["tcp", "udp", "tcp udp"] | None = None
    wan_port: int | None = Field(default=None, ge=10000, le=60000)
    lan_port: int | None = Field(default=None, ge=1, le=65535)


class NatMappingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    vm_id: int
    user_id: int
    name: str
    protocol: str
    wan_port: int
    lan_port: int
    wan_ip: str = ""
    lan_ip: str = ""
    is_ssh: bool
    uci_section: str
    created_at: datetime


# ---------- VMs ----------

class VmCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=40, description="主机名（字母/数字/连字符）")
    os_template_code: str = Field(default="ubuntu-24.04")
    cores: int = Field(default=2, ge=1, le=8, description="CPU 核数（1~8）")
    memory_gb: int = Field(default=4, ge=1, le=16, description="内存 GB（1~16）")
    disk_gb: int = Field(default=40, ge=32, le=200, description="系统盘 GB（32~200，存放于 local-lvm2）")
    root_password: str | None = Field(default=None, min_length=8, max_length=128, description="初始 root 强密码（留空则自动生成强密码并返回）")

    @field_validator("name")
    @classmethod
    def check_name(cls, v: str) -> str:
        if not VM_NAME_RE.match(v):
            raise ValueError("名称需为 2~40 位，以字母或数字开头，仅允许字母、数字和连字符")
        return v

    @field_validator("root_password")
    @classmethod
    def check_root_password(cls, v: str | None) -> str | None:
        if v is not None and v != "":
            return validate_strong_password(v)
        return None


class OaVmCreateRequest(VmCreateRequest):
    user_id: int


class VmReinstallRequest(BaseModel):
    os_template_code: str | None = Field(default=None, description="可选切换系统模板")
    root_password: str | None = Field(default=None, min_length=8, max_length=128, description="重装后的 root 强密码（留空自动生成）")

    @field_validator("root_password")
    @classmethod
    def check_root_password(cls, v: str | None) -> str | None:
        if v is not None and v != "":
            return validate_strong_password(v)
        return None


class VmResetPasswordRequest(BaseModel):
    new_password: str | None = Field(default=None, min_length=8, max_length=128, description="新 root 强密码（留空自动生成）")

    @field_validator("new_password")
    @classmethod
    def check_new_password(cls, v: str | None) -> str | None:
        if v is not None and v != "":
            return validate_strong_password(v)
        return None


class VmPowerRequest(BaseModel):
    action: Literal["start", "stop", "shutdown", "reboot"]


class VmRuntimeStats(BaseModel):
    pve_status: str = "unknown"
    cpu_usage: float = 0.0
    mem_used_bytes: int = 0
    mem_max_bytes: int = 0
    disk_used_bytes: int | None = None
    disk_total_bytes: int | None = None
    uptime_seconds: int = 0
    netin_bytes: int = 0
    netout_bytes: int = 0


class VmOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    vmid: int
    user_id: int
    owner_username: str | None = None
    name: str
    os_template_code: str
    cores: int
    memory_mb: int
    disk_gb: int
    storage: str
    bridge: str
    lan_ip: str
    mac_address: str | None = None
    wan_ip: str = ""
    ssh_wan_port: int | None = None
    ssh_command: str | None = None
    has_root_password: bool = False
    status: str
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime
    runtime: VmRuntimeStats | None = None
    nat_mappings: list[NatMappingOut] = []


# ---------- Jobs & Console & Audit ----------

class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    vm_id: int | None = None
    user_id: int | None = None
    action: str
    status: str
    progress: int
    message: str | None = None
    created_at: datetime
    finished_at: datetime | None = None


class VmActionAccepted(BaseModel):
    vm: VmOut
    job: JobOut
    root_password: str | None = None


class OaBotVmCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=40, description="主机名（字母/数字/连字符）")
    os_template_code: str = Field(default="ubuntu-24.04")
    cores: int = Field(default=2, ge=1, le=8)
    memory_gb: int = Field(default=4, ge=1, le=16)
    disk_gb: int = Field(default=40, ge=32, le=200)
    root_password: str | None = Field(default=None, min_length=8, max_length=128, description="留空则自动生成随机 root 密码并在响应中返回")
    auto_register: bool = Field(default=True, description="员工工号未注册时是否自动注册")
    display_name: str | None = Field(default=None, max_length=128)
    email: str | None = Field(default=None, max_length=128)

    @field_validator("name")
    @classmethod
    def check_name(cls, v: str) -> str:
        if not VM_NAME_RE.match(v):
            raise ValueError("名称需为 2~40 位，以字母或数字开头，仅允许字母、数字和连字符")
        return v

    @field_validator("root_password")
    @classmethod
    def check_root_password(cls, v: str | None) -> str | None:
        if v is not None:
            return validate_strong_password(v)
        return v


class OaBotVmCreateAccepted(BaseModel):
    vm: VmOut
    job: JobOut
    root_password: str
    auto_registered: bool = False
    initial_portal_password: str | None = None


class OaBotVmReinstallRequest(BaseModel):
    os_template_code: str | None = Field(default=None)
    root_password: str | None = Field(default=None, min_length=8, max_length=128, description="留空则自动生成随机 root 密码并返回")

    @field_validator("root_password")
    @classmethod
    def check_root_password(cls, v: str | None) -> str | None:
        if v is not None:
            return validate_strong_password(v)
        return v


class OaBotVmReinstallAccepted(BaseModel):
    vm: VmOut
    job: JobOut
    root_password: str


class OaBotResetPasswordRequest(BaseModel):
    new_password: str | None = Field(default=None, min_length=8, max_length=128, description="留空则自动生成随机 root 密码并返回")

    @field_validator("new_password")
    @classmethod
    def check_new_password(cls, v: str | None) -> str | None:
        if v is not None:
            return validate_strong_password(v)
        return v


# ---------- Department DBaaS (MySQL / Redis) ----------

class DbInstanceCreateRequest(BaseModel):
    engine: Literal["mysql", "redis"]
    name: str | None = Field(default=None, min_length=2, max_length=40, description="实例名称（留空自动生成）")
    quota_mb: int = Field(..., ge=256, le=51200, description="申请容量（MB）：MySQL 最小 1024MB(512M步进)，Redis 最小 256MB(128M步进)")
    password: str | None = Field(default=None, min_length=8, max_length=128, description="留空自动生成强密码")
    redis_policy: Literal["noeviction", "allkeys-lru"] = Field(
        default="noeviction",
        description="仅 Redis 有效：noeviction（满载报错防丢数据，默认）或 allkeys-lru（满载淘汰旧缓存）",
    )
    allow_external: bool = Field(
        default=False,
        description="是否允许办公网（vmbr0）外部访问，默认 false（仅平台内部虚拟机可连，随时可开关）",
    )

    @field_validator("name")
    @classmethod
    def check_name(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        if not DB_NAME_RE.match(v):
            raise ValueError("实例名称需为 2~40 位，以字母或数字开头，仅允许字母、数字、下划线和连字符")
        return v

    @field_validator("password")
    @classmethod
    def check_password(cls, v: str | None) -> str | None:
        if v is not None and v != "":
            return validate_strong_password(v)
        return None


class OaBotDbCreateRequest(DbInstanceCreateRequest):
    auto_register: bool = Field(default=True, description="员工工号未注册时自动静默建档")
    display_name: str | None = Field(default=None, max_length=128)
    email: str | None = Field(default=None, max_length=128)


class DbInstanceExpandRequest(BaseModel):
    quota_mb: int = Field(..., ge=256, le=51200, description="扩容后的目标容量（MB）")


class DbInstanceResetPasswordRequest(BaseModel):
    new_password: str | None = Field(default=None, min_length=8, max_length=128, description="留空则自动生成强密码")

    @field_validator("new_password")
    @classmethod
    def check_new_password(cls, v: str | None) -> str | None:
        if v is not None and v != "":
            return validate_strong_password(v)
        return None


class DbInstancePowerRequest(BaseModel):
    action: Literal["start", "stop", "restart"]


class DbInstanceExternalAccessRequest(BaseModel):
    allow_external: bool


class DbInstanceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    owner_username: str | None = None
    owner_employee_id: str | None = None
    engine: str
    name: str
    version: str
    quota_mb: int
    redis_policy: str | None = None
    wan_ip: str = ""
    wan_port: int
    lan_ip: str
    lan_port: int
    uci_section: str
    container_name: str
    username: str
    has_password: bool = False
    allow_external: bool = False
    status: str
    last_error: str | None = None
    used_bytes: int = 0
    disk_used_bytes: int = 0
    memory_used_bytes: int | None = None
    connect_command: str = ""
    lan_connect_command: str = ""
    created_at: datetime
    updated_at: datetime


class DbInstanceCreatedOut(BaseModel):
    instance: DbInstanceOut
    password: str
    connect_command_with_password: str
    auto_registered: bool = False
    initial_portal_password: str | None = None


class DbQuotaSummaryOut(BaseModel):
    total_quota_mb: int
    total_allocated_mb: int
    total_remaining_mb: int
    redis_quota_mb: int
    redis_allocated_mb: int
    redis_remaining_mb: int
    mysql_allocated_mb: int
    instance_count: int
    max_instances: int
    mysql_min_mb: int = 1024
    mysql_step_mb: int = 512
    redis_min_mb: int = 256
    redis_step_mb: int = 128


class DbSummaryResponse(BaseModel):
    quota: DbQuotaSummaryOut
    instances: list[DbInstanceOut]
    capacity_guide: dict[str, str]


# ---------- Employee Personal API Keys (PAT) & Self SSO ----------

API_KEY_NAME_RE = re.compile(r"^[a-zA-Z0-9_\-\u4e00-\u9fa5]{1,48}$")


class UserApiKeyCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=48, description="密钥备注名称，如 my-ai / laptop")
    expires_in_days: int | None = Field(default=None, ge=1, le=3650, description="有效天数（留空表示永不过期）")

    @field_validator("name")
    @classmethod
    def check_name(cls, v: str) -> str:
        v = v.strip()
        if not API_KEY_NAME_RE.match(v):
            raise ValueError("密钥名称需为 1~48 位中英文、数字、下划线或连字符")
        return v


class OaBotApiKeyCreateRequest(UserApiKeyCreateRequest):
    auto_register: bool = Field(default=True, description="工号未注册时是否自动静默建档")


class UserApiKeyToggleRequest(BaseModel):
    is_active: bool | None = Field(default=None, description="留空表示取反切换")


class UserApiKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    name: str
    key_prefix: str
    is_active: bool
    expires_at: datetime | None = None
    last_used_at: datetime | None = None
    last_used_ip: str | None = None
    created_at: datetime


class UserApiKeyCreatedOut(BaseModel):
    key: UserApiKeyOut
    api_key: str
    portal_url: str
    auto_registered: bool = False
    initial_portal_password: str | None = None


class SelfSsoLinkOut(BaseModel):
    sso_ticket: str
    login_url: str
    expires_in: int


class ConsoleTicketOut(BaseModel):
    ws_ticket: str
    console_type: Literal["vnc", "term"]
    ws_path: str
    vnc_password: str | None = None
    expires_in: int = 60


class AuditLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    actor_type: str
    actor_id: str
    action: str
    target_type: str | None = None
    target_id: str | None = None
    detail: str | None = None
    ip_address: str | None = None
    created_at: datetime


class EncryptedSecretRequest(BaseModel):
    client_public_key: str = Field(..., min_length=40, max_length=64, description="Base64 编码的 32 字节临时 X25519 公钥")


class EncryptedSecretEnvelopeOut(BaseModel):
    alg: str
    server_public_key: str
    nonce: str
    ciphertext: str


class PlatformLimitsOut(BaseModel):
    max_cores: int
    max_memory_gb: int
    min_disk_gb: int
    max_disk_gb: int
    default_max_vms_per_user: int = 5
    storage: str
    bridge: str
    wan_ip: str
    nat_port_min: int
    nat_port_max: int
