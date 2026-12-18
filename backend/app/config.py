from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "PVE Cloud Self-Service Portal"
    app_env: str = "production"
    database_url: str = "sqlite:////var/lib/pve-portal/portal.db"
    jwt_secret: str = "change-me-in-production"
    jwt_expire_hours: int = 24
    secret_encryption_key: str = ""
    cors_allowed_origins: str = ""

    # Proxmox VE
    pve_host: str = "https://10.0.0.10:8006"
    pve_node: str = "pve"
    pve_verify_ssl: bool = False
    pve_api_user: str = "pve-portal@pve"
    pve_api_password: str = ""
    pve_token_id: str = "pve-portal@pve!portal"
    pve_token_secret: str = ""

    # OpenWrt LAN management
    openwrt_host: str = "192.168.100.1"
    openwrt_port: int = 22
    openwrt_user: str = "root"
    openwrt_password: str = ""
    # Leave empty or set to "auto" to auto-detect live WAN IP from OpenWrt over LAN
    openwrt_wan_ip: str = ""
    openwrt_wan_ip_cache_ttl: int = 60
    # Leave empty or set to "auto" to auto-derive http://<OPENWRT_WAN_IP>
    portal_public_url: str = ""

    # Resource policies (locked to user requirements)
    vm_storage: str = "local-lvm2"
    vm_bridge: str = "vmbr1"
    vm_gateway: str = "192.168.100.1"
    vm_dns: str = "192.168.100.1"
    vm_max_cores: int = 8
    vm_max_memory_mb: int = 16384
    vm_max_disk_gb: int = 200
    vm_min_disk_gb: int = 32
    vm_default_max_per_user: int = 5
    pve_vm_firewall_enabled: bool = True
    vm_id_start: int = 300
    vm_id_end: int = 899
    vm_lan_prefix: str = "192.168.100."
    vm_lan_ip_start: int = 10
    vm_lan_ip_end: int = 99
    nat_port_min: int = 10000
    nat_port_max: int = 60000
    protected_vmids: str = "203,204,205,9000"

    # Department DBaaS host (VM 205 on vmbr1, exposed via OpenWrt NAT)
    dbaas_host: str = "192.168.100.3"
    dbaas_ssh_port: int = 22
    dbaas_ssh_user: str = "root"
    dbaas_ssh_key_path: str = "/etc/pve-portal/dbaas_id_ed25519"
    dbaas_mysql_port_min: int = 33000
    dbaas_mysql_port_max: int = 33999
    dbaas_redis_port_min: int = 36000
    dbaas_redis_port_max: int = 36999
    dbaas_default_total_quota_mb: int = 5120
    dbaas_default_redis_quota_mb: int = 2048
    dbaas_default_max_instances: int = 6
    dbaas_mysql_min_mb: int = 1024
    dbaas_mysql_step_mb: int = 512
    dbaas_redis_min_mb: int = 256
    dbaas_redis_step_mb: int = 128

    # Initial bootstrap (only created if DB has no admin / OA client)
    initial_admin_username: str = "admin"
    initial_admin_password: str = ""
    initial_oa_client_name: str = "company-oa"
    initial_oa_client_scope: str = "bot_only"
    initial_oa_token: str = ""
    initial_oa_hmac_secret: str = ""

    # OA API replay protection window (seconds)
    oa_timestamp_tolerance_sec: int = 300

    def protected_vmid_set(self) -> set[int]:
        return {int(x.strip()) for x in self.protected_vmids.split(",") if x.strip().isdigit()}

    def explicit_cors_origins(self) -> list[str]:
        if self.cors_allowed_origins.strip():
            return [o.strip().rstrip("/") for o in self.cors_allowed_origins.split(",") if o.strip()]
        return []

    def cors_origins_list(self) -> list[str]:
        explicit = self.explicit_cors_origins()
        if explicit:
            return explicit
        raw_url = self.portal_public_url.strip()
        if raw_url and raw_url.lower() != "auto":
            return [raw_url.rstrip("/")]
        raw_ip = self.openwrt_wan_ip.strip()
        if raw_ip and raw_ip.lower() != "auto":
            return [f"http://{raw_ip}"]
        return []


@lru_cache
def get_settings() -> Settings:
    return Settings()
