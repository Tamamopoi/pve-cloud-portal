import asyncio
import json
import logging
import re
import threading
from typing import Any

import paramiko
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.config import get_settings
from app.models import DbInstance, NatMapping, User
from app.schemas import DbInstanceOut, DbQuotaSummaryOut
from app.security import encrypt_managed_secret, generate_readable_password, validate_strong_password
from app.services.openwrt_client import OpenWrtError, get_effective_wan_ip, openwrt_client
from app.services.vm_manager import _alloc_lock as _port_alloc_lock

logger = logging.getLogger("pve_portal.dbaas")
settings = get_settings()

_db_alloc_lock = asyncio.Lock()

CAPACITY_GUIDE = {
    "mysql": (
        "MySQL 8.0（最小 1G，512M 步进，支持在线扩容）："
        "1G ≈ 15~30万行千字文本 或 200~400万行常规业务表（内部系统开发测试首选 1G 起步）；"
        "5G ≈ 百万级千字文本 或 千万级常规业务表。"
    ),
    "redis": (
        "Redis 7（最小 256M，128M 步进，单人累计上限 2G，支持在线扩容）："
        "256M ≈ 6万行千字文本 或 80万条常规缓存/Session（日常开发缓存首选 256M~512M）；"
        "1G ≈ 25万行千字文本 或 300万条缓存；2G ≈ 50万行千字文本 或 600万条缓存。"
    ),
    "redis_policy": (
        "Redis 满载策略：默认 noeviction（写满报错，绝不静默丢数据，适合队列/登录态/重要数据）；"
        "可选 allkeys-lru（写满自动淘汰最久未用 Key，纯缓存零报错）。"
    ),
    "tip": "建议按需从小规格起步（MySQL 1G / Redis 256M），不够时随时在线秒级扩容，避免无脑顶满额度。",
}


class DbaasError(RuntimeError):
    pass


class DbaasHostClient:
    """Thread-safe Paramiko SSH client talking JSON over stdin/stdout to /usr/local/bin/dbaas-agent.py on VM 205."""

    def __init__(self):
        self._lock = threading.Lock()

    def call(self, action: str, payload: dict[str, Any] | None = None, timeout: float = 120.0) -> dict[str, Any]:
        if not re.match(r"^[a-z_]+$", action):
            raise DbaasError(f"Invalid agent action: {action}")
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname=settings.dbaas_host,
                port=settings.dbaas_ssh_port,
                username=settings.dbaas_ssh_user,
                key_filename=settings.dbaas_ssh_key_path,
                timeout=15.0,
                look_for_keys=False,
                allow_agent=False,
            )
            stdin, stdout, stderr = client.exec_command(
                f"python3 /usr/local/bin/dbaas-agent.py {action}",
                timeout=timeout,
            )
            stdin.write(json.dumps(payload or {}, ensure_ascii=False))
            stdin.flush()
            stdin.channel.shutdown_write()

            out_raw = stdout.read().decode("utf-8", errors="replace").strip()
            err_raw = stderr.read().decode("utf-8", errors="replace").strip()
            exit_status = stdout.channel.recv_exit_status()

            if out_raw:
                try:
                    parsed = json.loads(out_raw.splitlines()[-1])
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, dict):
                    if parsed.get("ok"):
                        return parsed.get("data") or {}
                    raise DbaasError(parsed.get("error") or err_raw or f"Agent failed ({exit_status})")

            if exit_status != 0:
                raise DbaasError(f"DB 宿主机执行失败 ({exit_status}): {err_raw or out_raw}")
            return {}
        except DbaasError:
            raise
        except Exception as exc:
            raise DbaasError(f"连接 DB 宿主机（{settings.dbaas_host}）失败: {exc}") from exc
        finally:
            client.close()


dbaas_host_client = DbaasHostClient()


def format_size_mb(mb: int) -> str:
    if mb >= 1024 and mb % 1024 == 0:
        return f"{mb // 1024}G"
    if mb >= 1024:
        return f"{mb / 1024:.2f}".rstrip("0").rstrip(".") + "G"
    return f"{mb}M"


def get_user_quota_summary(db: Session, user: User | None) -> DbQuotaSummaryOut:
    total_quota = (user.db_quota_mb if user and user.db_quota_mb else settings.dbaas_default_total_quota_mb)
    redis_quota = (user.redis_quota_mb if user and user.redis_quota_mb else settings.dbaas_default_redis_quota_mb)
    max_insts = (user.max_db_instances if user and user.max_db_instances else settings.dbaas_default_max_instances)

    instances = db.query(DbInstance).filter(DbInstance.user_id == user.id).all() if user else []
    mysql_alloc = sum(i.quota_mb for i in instances if i.engine == "mysql")
    redis_alloc = sum(i.quota_mb for i in instances if i.engine == "redis")
    total_alloc = mysql_alloc + redis_alloc
    total_rem = max(0, total_quota - total_alloc)
    redis_rem = max(0, min(redis_quota - redis_alloc, total_rem))

    return DbQuotaSummaryOut(
        total_quota_mb=total_quota,
        total_allocated_mb=total_alloc,
        total_remaining_mb=total_rem,
        redis_quota_mb=redis_quota,
        redis_allocated_mb=redis_alloc,
        redis_remaining_mb=redis_rem,
        mysql_allocated_mb=mysql_alloc,
        instance_count=len(instances),
        max_instances=max_insts,
        mysql_min_mb=settings.dbaas_mysql_min_mb,
        mysql_step_mb=settings.dbaas_mysql_step_mb,
        redis_min_mb=settings.dbaas_redis_min_mb,
        redis_step_mb=settings.dbaas_redis_step_mb,
    )


def serialize_db_instance(
    inst: DbInstance,
    live: dict[str, Any] | None = None,
    owner_username: str | None = None,
    owner_employee_id: str | None = None,
    include_password_meta: bool = False,
) -> DbInstanceOut:
    wan_ip = get_effective_wan_ip()
    status = inst.status
    used_bytes = 0
    disk_used_bytes = 0
    mem_used_bytes = None
    policy = inst.redis_policy

    if live:
        if live.get("status") in {"running", "stopped", "error"}:
            status = live["status"]
        used_bytes = int(live.get("used_bytes") or 0)
        disk_used_bytes = int(live.get("disk_used_bytes") or 0)
        if "memory_used_bytes" in live:
            mem_used_bytes = int(live["memory_used_bytes"])
        if live.get("redis_policy"):
            policy = live["redis_policy"]

    if inst.engine == "mysql":
        connect_cmd = f"mysql -h {wan_ip} -P {inst.wan_port} -u {inst.username} -p"
        lan_cmd = f"mysql -h {inst.lan_ip} -P {inst.lan_port} -u {inst.username} -p"
    else:
        connect_cmd = f"redis-cli -h {wan_ip} -p {inst.wan_port} -a '<密码>'"
        lan_cmd = f"redis-cli -h {inst.lan_ip} -p {inst.lan_port} -a '<密码>'"

    return DbInstanceOut(
        id=inst.id,
        user_id=inst.user_id,
        owner_username=owner_username or (inst.owner.username if inst.owner else None),
        owner_employee_id=owner_employee_id or (inst.owner.employee_id if inst.owner else None),
        engine=inst.engine,
        name=inst.name,
        version=inst.version,
        quota_mb=inst.quota_mb,
        redis_policy=policy,
        wan_ip=wan_ip,
        wan_port=inst.wan_port,
        lan_ip=inst.lan_ip,
        lan_port=inst.lan_port,
        uci_section=inst.uci_section,
        container_name=inst.container_name,
        username=inst.username,
        has_password=bool(inst.password_enc) if include_password_meta else False,
        allow_external=bool(inst.allow_external),
        status=status,
        last_error=inst.last_error,
        used_bytes=used_bytes,
        disk_used_bytes=disk_used_bytes,
        memory_used_bytes=mem_used_bytes,
        connect_command=connect_cmd,
        lan_connect_command=lan_cmd,
        created_at=inst.created_at,
        updated_at=inst.updated_at,
    )


def build_connect_command_with_password(inst: DbInstance, password: str) -> str:
    wan_ip = get_effective_wan_ip()
    if inst.engine == "mysql":
        return f"mysql -h {wan_ip} -P {inst.wan_port} -u {inst.username} -p'{password}'"
    return f"redis-cli -h {wan_ip} -p {inst.wan_port} -a '{password}'"


async def fetch_live_stats_map(instances: list[DbInstance]) -> dict[int, dict[str, Any]]:
    if not instances:
        return {}
    ids = [i.id for i in instances]
    try:
        res = await asyncio.to_thread(dbaas_host_client.call, "stats", {"ids": ids}, 20.0)
        raw_map = res.get("instances") or {}
        return {int(k): v for k, v in raw_map.items()}
    except Exception as exc:
        logger.warning("Failed to fetch live DBaaS stats: %s", exc)
        return {}


async def _allocate_db_port(db: Session, engine: str) -> int:
    if engine == "mysql":
        pmin, pmax = settings.dbaas_mysql_port_min, settings.dbaas_mysql_port_max
    else:
        pmin, pmax = settings.dbaas_redis_port_min, settings.dbaas_redis_port_max

    nat_ports = {r[0] for r in db.query(NatMapping.wan_port).all()}
    db_ports = {r[0] for r in db.query(DbInstance.wan_port).all()}
    openwrt_ports = await asyncio.to_thread(openwrt_client.list_used_wan_ports)
    used = nat_ports | db_ports | openwrt_ports

    for port in range(pmin, pmax + 1):
        if port not in used:
            return port
    raise RuntimeError(f"没有可用的 {engine.upper()} OpenWrt 端口（{pmin}~{pmax}）")


def _validate_size_rules(engine: str, quota_mb: int) -> None:
    if engine == "mysql":
        if quota_mb < settings.dbaas_mysql_min_mb:
            raise ValueError(f"MySQL 单实例最小容量为 {format_size_mb(settings.dbaas_mysql_min_mb)}（{settings.dbaas_mysql_min_mb}MB）")
        if quota_mb % settings.dbaas_mysql_step_mb != 0:
            raise ValueError(f"MySQL 容量需按 {settings.dbaas_mysql_step_mb}MB（0.5G）步进，例如 1G、1.5G、2G")
    elif engine == "redis":
        if quota_mb < settings.dbaas_redis_min_mb:
            raise ValueError(f"Redis 单实例最小容量为 {settings.dbaas_redis_min_mb}MB")
        if quota_mb % settings.dbaas_redis_step_mb != 0:
            raise ValueError(f"Redis 容量需按 {settings.dbaas_redis_step_mb}MB 步进，例如 256M、512M、1G")
    else:
        raise ValueError("仅支持 mysql 或 redis")


def _generate_default_name(db: Session, user_id: int, engine: str) -> str:
    existing = {r[0].lower() for r in db.query(DbInstance.name).filter(DbInstance.user_id == user_id).all()}
    for idx in range(1, 100):
        cand = f"{engine}-{idx:02d}"
        if cand not in existing:
            return cand
    return f"{engine}-{int(asyncio.get_event_loop().time())}"


async def create_db_instance(
    db: Session,
    *,
    owner: User,
    engine: str,
    name: str | None,
    quota_mb: int,
    password: str | None,
    redis_policy: str = "noeviction",
    allow_external: bool = False,
    actor_type: str,
    actor_id: str,
    ip_address: str | None = None,
) -> tuple[DbInstance, str]:
    engine = engine.lower().strip()
    _validate_size_rules(engine, quota_mb)
    if engine == "redis" and redis_policy not in {"noeviction", "allkeys-lru"}:
        raise ValueError("Redis 满载策略仅支持 noeviction 或 allkeys-lru")

    final_password = validate_strong_password(password) if password else generate_readable_password(14)

    async with _db_alloc_lock:
        quota = get_user_quota_summary(db, owner)
        if quota.instance_count >= quota.max_instances:
            raise ValueError(f"已达最大实例数量上限（{quota.instance_count}/{quota.max_instances}），请先删除闲置实例或联系管理员提额")
        if quota_mb > quota.total_remaining_mb:
            raise ValueError(
                f"剩余总空间不足：当前已分配 {format_size_mb(quota.total_allocated_mb)} / {format_size_mb(quota.total_quota_mb)}，"
                f"剩余 {format_size_mb(quota.total_remaining_mb)}，无法再申请 {format_size_mb(quota_mb)}"
            )
        if engine == "redis" and (quota.redis_allocated_mb + quota_mb) > quota.redis_quota_mb:
            raise ValueError(
                f"超出 Redis 专属上限：当前 Redis 已分配 {format_size_mb(quota.redis_allocated_mb)} / {format_size_mb(quota.redis_quota_mb)}，"
                f"Redis 剩余可分配 {format_size_mb(quota.redis_remaining_mb)}"
            )

        inst_name = name.strip() if name and name.strip() else _generate_default_name(db, owner.id, engine)
        dup = (
            db.query(DbInstance)
            .filter(DbInstance.user_id == owner.id, DbInstance.name == inst_name)
            .first()
        )
        if dup:
            raise ValueError(f"您名下已存在同名实例 \"{inst_name}\"，请更换名称")

        async with _port_alloc_lock:
            port = await _allocate_db_port(db, engine)
            inst = DbInstance(
                user_id=owner.id,
                engine=engine,
                name=inst_name,
                version="8.0" if engine == "mysql" else "7",
                quota_mb=quota_mb,
                redis_policy=redis_policy if engine == "redis" else None,
                lan_ip=settings.dbaas_host,
                lan_port=port,
                wan_port=port,
                uci_section=f"pve_db_tmp_{owner.id}_{port}",
                container_name=f"dbaas-inst-tmp-{owner.id}-{port}",
                username="root" if engine == "mysql" else "",
                allow_external=bool(allow_external),
                status="creating",
            )
            db.add(inst)
            db.flush()
            inst.uci_section = f"pve_db_{inst.id}"
            inst.container_name = f"dbaas-inst-{inst.id}"
            db.commit()
            db.refresh(inst)

    nat_created = False
    container_created = False
    try:
        # 1. Provision Docker container + XFS project quota on VM 205
        await asyncio.to_thread(
            dbaas_host_client.call,
            "create",
            {
                "id": inst.id,
                "engine": inst.engine,
                "name": inst.name,
                "owner": owner.employee_id or owner.username,
                "port": inst.lan_port,
                "quota_mb": inst.quota_mb,
                "password": final_password,
                "redis_policy": inst.redis_policy or "noeviction",
            },
            150.0,
        )
        container_created = True

        # 2. Configure OpenWrt DNAT redirect (<OPENWRT_WAN_IP>:<port> -> 192.168.100.3:<port>, reflection=1)
        # When allow_external=False, src_ip=127.0.0.1 blocks vmbr0 while reflection keeps vmbr1 working on <OPENWRT_WAN_IP>:<port>
        await asyncio.to_thread(
            openwrt_client.upsert_redirect,
            uci_section=inst.uci_section,
            name=f"DB{inst.id}-{inst.engine}-{inst.name}",
            protocol="tcp",
            wan_port=inst.wan_port,
            lan_ip=inst.lan_ip,
            lan_port=inst.lan_port,
            allow_external=bool(allow_external),
        )
        nat_created = True

        inst.status = "running"
        inst.password_enc = encrypt_managed_secret(final_password, aad=f"db:{inst.id}")
        inst.last_error = None
        db.commit()
        db.refresh(inst)
    except Exception as exc:
        logger.exception("Failed to create DB instance %s (%s)", inst.id, inst.engine)
        if nat_created:
            try:
                await asyncio.to_thread(openwrt_client.delete_redirects, [inst.uci_section])
            except Exception:
                pass
        if container_created:
            try:
                await asyncio.to_thread(dbaas_host_client.call, "delete", {"id": inst.id}, 60.0)
            except Exception:
                pass
        db.delete(inst)
        db.commit()
        raise RuntimeError(f"创建 {engine.upper()} 实例失败: {exc}") from exc

    record_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="db.create",
        target_type="db_instance",
        target_id=inst.id,
        detail={
            "engine": inst.engine,
            "name": inst.name,
            "quota_mb": inst.quota_mb,
            "redis_policy": inst.redis_policy,
            "wan_port": inst.wan_port,
            "uci_section": inst.uci_section,
            "allow_external": inst.allow_external,
        },
        ip_address=ip_address,
    )
    return inst, final_password


async def expand_db_instance(
    db: Session,
    *,
    inst: DbInstance,
    owner: User,
    new_quota_mb: int,
    actor_type: str,
    actor_id: str,
    ip_address: str | None = None,
) -> DbInstance:
    _validate_size_rules(inst.engine, new_quota_mb)
    if new_quota_mb <= inst.quota_mb:
        raise ValueError(f"目标容量必须大于当前容量（当前 {format_size_mb(inst.quota_mb)}），仅支持在线扩容")

    delta = new_quota_mb - inst.quota_mb
    async with _db_alloc_lock:
        quota = get_user_quota_summary(db, owner)
        if delta > quota.total_remaining_mb:
            raise ValueError(
                f"剩余总空间不足：需要额外 {format_size_mb(delta)}，当前剩余仅 {format_size_mb(quota.total_remaining_mb)}"
            )
        if inst.engine == "redis" and (quota.redis_allocated_mb + delta) > quota.redis_quota_mb:
            raise ValueError(
                f"超出 Redis 专属上限：Redis 当前已分配 {format_size_mb(quota.redis_allocated_mb)} / {format_size_mb(quota.redis_quota_mb)}，"
                f"最多再扩 {format_size_mb(quota.redis_remaining_mb)}"
            )

        await asyncio.to_thread(
            dbaas_host_client.call,
            "expand",
            {"id": inst.id, "engine": inst.engine, "quota_mb": new_quota_mb},
            60.0,
        )
        old_quota = inst.quota_mb
        inst.quota_mb = new_quota_mb
        db.commit()
        db.refresh(inst)

    record_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="db.expand",
        target_type="db_instance",
        target_id=inst.id,
        detail={"engine": inst.engine, "old_quota_mb": old_quota, "new_quota_mb": new_quota_mb},
        ip_address=ip_address,
    )
    return inst


async def reset_db_password(
    db: Session,
    *,
    inst: DbInstance,
    new_password: str | None,
    actor_type: str,
    actor_id: str,
    ip_address: str | None = None,
) -> str:
    final_pwd = validate_strong_password(new_password) if new_password else generate_readable_password(14)
    await asyncio.to_thread(
        dbaas_host_client.call,
        "reset_password",
        {"id": inst.id, "engine": inst.engine, "password": final_pwd},
        60.0,
    )
    inst.password_enc = encrypt_managed_secret(final_pwd, aad=f"db:{inst.id}")
    db.commit()
    record_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="db.reset_password",
        target_type="db_instance",
        target_id=inst.id,
        detail={"engine": inst.engine, "name": inst.name},
        ip_address=ip_address,
    )
    return final_pwd


async def set_db_external_access(
    db: Session,
    *,
    inst: DbInstance,
    allow_external: bool,
    actor_type: str,
    actor_id: str,
    ip_address: str | None = None,
) -> DbInstance:
    await asyncio.to_thread(
        openwrt_client.upsert_redirect,
        uci_section=inst.uci_section,
        name=f"DB{inst.id}-{inst.engine}-{inst.name}",
        protocol="tcp",
        wan_port=inst.wan_port,
        lan_ip=inst.lan_ip,
        lan_port=inst.lan_port,
        allow_external=bool(allow_external),
    )
    inst.allow_external = bool(allow_external)
    db.commit()
    db.refresh(inst)
    record_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="db.external_access",
        target_type="db_instance",
        target_id=inst.id,
        detail={"engine": inst.engine, "name": inst.name, "wan_port": inst.wan_port, "allow_external": inst.allow_external},
        ip_address=ip_address,
    )
    return inst


async def power_db_instance(
    db: Session,
    *,
    inst: DbInstance,
    action: str,
    actor_type: str,
    actor_id: str,
    ip_address: str | None = None,
) -> DbInstance:
    res = await asyncio.to_thread(
        dbaas_host_client.call,
        "power",
        {"id": inst.id, "action": action},
        60.0,
    )
    inst.status = res.get("status") or ("stopped" if action == "stop" else "running")
    db.commit()
    db.refresh(inst)
    record_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action=f"db.power.{action}",
        target_type="db_instance",
        target_id=inst.id,
        detail={"engine": inst.engine, "name": inst.name, "status": inst.status},
        ip_address=ip_address,
    )
    return inst


async def delete_db_instance(
    db: Session,
    *,
    inst: DbInstance,
    actor_type: str,
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    inst_id = inst.id
    engine = inst.engine
    name = inst.name
    wan_port = inst.wan_port
    uci_section = inst.uci_section
    quota_mb = inst.quota_mb

    # 1. Remove OpenWrt NAT first
    try:
        await asyncio.to_thread(openwrt_client.delete_redirects, [uci_section])
    except OpenWrtError as exc:
        raise RuntimeError(f"清理 OpenWrt NAT 规则失败: {exc}") from exc

    # 2. Remove container, data directory, and XFS project quota on VM 205
    await asyncio.to_thread(dbaas_host_client.call, "delete", {"id": inst_id}, 60.0)

    # 3. Delete DB record
    db.delete(inst)
    db.commit()

    record_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="db.delete",
        target_type="db_instance",
        target_id=inst_id,
        detail={
            "engine": engine,
            "name": name,
            "quota_mb": quota_mb,
            "wan_port": wan_port,
            "uci_section": uci_section,
        },
        ip_address=ip_address,
    )
    return {
        "status": "deleted",
        "id": inst_id,
        "engine": engine,
        "name": name,
        "released_quota_mb": quota_mb,
        "removed_wan_port": wan_port,
    }


async def get_backup_status() -> dict[str, Any]:
    return await asyncio.to_thread(dbaas_host_client.call, "backup_status", {}, 20.0)


async def trigger_backup_now() -> dict[str, Any]:
    return await asyncio.to_thread(dbaas_host_client.call, "backup_run", {}, 600.0)
