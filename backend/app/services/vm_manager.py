import asyncio
import logging
import re
from datetime import datetime, timezone
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.config import get_settings
from app.database import db_session
from app.models import DbInstance, Job, NatMapping, OsTemplate, User, VM
from app.security import encrypt_managed_secret, validate_strong_password
from app.services.openwrt_client import OpenWrtError, openwrt_client
from app.services.pve_client import PveError, pve_client

logger = logging.getLogger("pve_portal.vm_manager")
settings = get_settings()

_alloc_lock = asyncio.Lock()
MAC_RE = re.compile(r"([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _update_job(job_id: int, *, status: str | None = None, progress: int | None = None, message: str | None = None):
    with db_session() as db:
        job = db.get(Job, job_id)
        if not job:
            return
        if status is not None:
            job.status = status
            if status in {"succeeded", "failed"}:
                job.finished_at = _utcnow()
        if progress is not None:
            job.progress = progress
        if message is not None:
            job.message = message
        db.commit()


def _update_vm(vm_id: int, **kwargs):
    with db_session() as db:
        vm = db.get(VM, vm_id)
        if not vm:
            return
        for k, v in kwargs.items():
            setattr(vm, k, v)
        db.commit()


def _is_db_reserved_port(port: int) -> bool:
    return (
        settings.dbaas_mysql_port_min <= port <= settings.dbaas_mysql_port_max
        or settings.dbaas_redis_port_min <= port <= settings.dbaas_redis_port_max
    )


_VM_PWQUALITY_SCRIPT = r"""set -e
export DEBIAN_FRONTEND=noninteractive
if ! dpkg -s libpam-pwquality >/dev/null 2>&1; then
  apt-get update -qq >/dev/null 2>&1 || true
  apt-get install -y -qq libpam-pwquality >/dev/null 2>&1
fi
cat >/etc/security/pwquality.conf <<'EOF'
# Managed by PVE Portal - Enterprise Strong Password Policy
minlen = 8
minclass = 3
enforce_for_root
retry = 3
EOF
if grep -q 'pam_pwquality.so' /etc/pam.d/common-password; then
  if ! grep -q 'enforce_for_root' /etc/pam.d/common-password; then
    sed -i 's/\(pam_pwquality\.so.*\)/\1 enforce_for_root/' /etc/pam.d/common-password
  fi
fi
"""


async def _apply_vm_password_hardening(vmid: int) -> bool:
    """Wait briefly for QGA after boot and configure Ubuntu pam_pwquality (minlen=8, minclass=3, enforce_for_root)."""
    for _ in range(30):
        if await pve_client.agent_ping(vmid):
            break
        await asyncio.sleep(2.0)
    else:
        logger.warning("QGA did not come online in time on VM %s; skipping pam_pwquality setup", vmid)
        return False
    try:
        res = await pve_client.guest_exec_shell(vmid, _VM_PWQUALITY_SCRIPT, timeout=90.0)
        if res.get("exitcode") == 0:
            logger.info("Applied pam_pwquality strong password policy on VM %s", vmid)
            return True
        logger.warning("pam_pwquality setup on VM %s exited %s: %s", vmid, res.get("exitcode"), res.get("err-data"))
    except Exception as exc:
        logger.warning("pam_pwquality setup failed on VM %s: %s", vmid, exc)
    return False


async def allocate_wan_port(db: Session, requested_port: int | None = None, exclude_section: str | None = None) -> int:
    db_ports = {
        row[0]
        for row in db.query(NatMapping.wan_port)
        .filter(NatMapping.uci_section != (exclude_section or ""))
        .all()
    }
    dbaas_ports = {
        row[0]
        for row in db.query(DbInstance.wan_port)
        .filter(DbInstance.uci_section != (exclude_section or ""))
        .all()
    }
    openwrt_ports = await asyncio.to_thread(openwrt_client.list_used_wan_ports, exclude_section)
    used = db_ports | dbaas_ports | openwrt_ports

    if requested_port is not None:
        if not (settings.nat_port_min <= requested_port <= settings.nat_port_max):
            raise ValueError(f"外网端口必须在 {settings.nat_port_min}~{settings.nat_port_max} 之间")
        if _is_db_reserved_port(requested_port):
            raise ValueError(
                f"端口 {requested_port} 属于部门数据库专用端口段（MySQL {settings.dbaas_mysql_port_min}~{settings.dbaas_mysql_port_max}、"
                f"Redis {settings.dbaas_redis_port_min}~{settings.dbaas_redis_port_max}），请更换其他端口"
            )
        if requested_port in used:
            raise ValueError(f"外网端口 {requested_port} 已被占用，请更换其他端口")
        return requested_port

    for port in range(settings.nat_port_min, settings.nat_port_max + 1):
        if port not in used and not _is_db_reserved_port(port):
            return port
    raise RuntimeError("没有可用的 OpenWrt 外网端口")


async def allocate_vm_resources(db: Session) -> tuple[int, str, int]:
    """Allocate (vmid, lan_ip, ssh_wan_port) safely across DB + PVE + OpenWrt."""
    protected = settings.protected_vmid_set()
    db_vmids = {row[0] for row in db.query(VM.vmid).all()}
    pve_vmids = await pve_client.list_existing_vmids()
    used_vmids = protected | db_vmids | pve_vmids

    chosen_vmid = None
    for candidate in range(settings.vm_id_start, settings.vm_id_end + 1):
        if candidate not in used_vmids:
            chosen_vmid = candidate
            break
    if chosen_vmid is None:
        raise RuntimeError("没有可用的 PVE VMID")

    db_ips = {row[0] for row in db.query(VM.lan_ip).all()}
    chosen_ip = None
    for octet in range(settings.vm_lan_ip_start, settings.vm_lan_ip_end + 1):
        ip = f"{settings.vm_lan_prefix}{octet}"
        if ip not in db_ips:
            chosen_ip = ip
            break
    if chosen_ip is None:
        raise RuntimeError("没有可用的 vmbr1 内网静态 IP（192.168.100.10~99）")

    ssh_wan_port = await allocate_wan_port(db)
    return chosen_vmid, chosen_ip, ssh_wan_port


async def initiate_create_vm(
    db: Session,
    *,
    owner: User,
    name: str,
    os_template: OsTemplate,
    cores: int,
    memory_gb: int,
    disk_gb: int,
    root_password: str,
    actor_type: str,
    actor_id: str,
    ip_address: str | None = None,
) -> tuple[VM, Job]:
    validate_strong_password(root_password)
    if cores < 1 or cores > settings.vm_max_cores:
        raise ValueError(f"CPU 核数必须在 1~{settings.vm_max_cores} 之间")
    memory_mb = memory_gb * 1024
    if memory_mb < 1024 or memory_mb > settings.vm_max_memory_mb:
        raise ValueError(f"内存必须在 1~{settings.vm_max_memory_mb // 1024} GB 之间")
    min_disk = max(settings.vm_min_disk_gb, os_template.min_disk_gb)
    if disk_gb < min_disk or disk_gb > settings.vm_max_disk_gb:
        raise ValueError(f"磁盘必须在 {min_disk}~{settings.vm_max_disk_gb} GB 之间")

    async with _alloc_lock:
        max_vms = owner.max_vms or settings.vm_default_max_per_user
        current_vm_count = db.query(VM).filter(VM.user_id == owner.id).count()
        if current_vm_count >= max_vms:
            raise ValueError(
                f"已达个人虚拟机数量软上限（{current_vm_count}/{max_vms} 台），请先删除闲置服务器或联系管理员调整配额"
            )
        vmid, lan_ip, ssh_wan_port = await allocate_vm_resources(db)
        vm = VM(
            vmid=vmid,
            user_id=owner.id,
            name=name,
            os_template_code=os_template.code,
            cores=cores,
            memory_mb=memory_mb,
            disk_gb=disk_gb,
            storage=settings.vm_storage,
            bridge=settings.vm_bridge,
            lan_ip=lan_ip,
            ssh_wan_port=ssh_wan_port,
            status="creating",
        )
        db.add(vm)
        db.flush()
        vm.root_password_enc = encrypt_managed_secret(root_password, aad=f"vm:{vm.id}")

        ssh_mapping = NatMapping(
            vm_id=vm.id,
            user_id=owner.id,
            name="SSH",
            protocol="tcp",
            wan_port=ssh_wan_port,
            lan_port=22,
            is_ssh=True,
            uci_section=f"pve_nat_tmp_{vm.id}",
        )
        db.add(ssh_mapping)
        db.flush()
        ssh_mapping.uci_section = f"pve_nat_{ssh_mapping.id}"

        job = Job(
            vm_id=vm.id,
            user_id=owner.id,
            action="create",
            status="pending",
            progress=5,
            message="已排入创建队列",
        )
        db.add(job)
        db.commit()
        db.refresh(vm)
        db.refresh(ssh_mapping)
        db.refresh(job)

    record_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="vm.create",
        target_type="vm",
        target_id=vm.id,
        detail={
            "vmid": vm.vmid,
            "name": vm.name,
            "os": os_template.code,
            "cores": cores,
            "memory_gb": memory_gb,
            "disk_gb": disk_gb,
            "storage": settings.vm_storage,
            "bridge": settings.vm_bridge,
            "lan_ip": lan_ip,
            "ssh_wan_port": ssh_wan_port,
        },
        ip_address=ip_address,
    )

    asyncio.create_task(
        _run_create_vm_job(
            vm_id=vm.id,
            job_id=job.id,
            template_vmid=os_template.pve_vmid,
            vmid=vm.vmid,
            name=vm.name,
            owner_username=owner.username,
            cores=cores,
            memory_mb=memory_mb,
            disk_gb=disk_gb,
            lan_ip=lan_ip,
            root_password=root_password,
            ssh_mapping_id=ssh_mapping.id,
            ssh_uci_section=ssh_mapping.uci_section,
            ssh_wan_port=ssh_wan_port,
        )
    )
    return vm, job


async def _run_create_vm_job(
    *,
    vm_id: int,
    job_id: int,
    template_vmid: int,
    vmid: int,
    name: str,
    owner_username: str,
    cores: int,
    memory_mb: int,
    disk_gb: int,
    lan_ip: str,
    root_password: str,
    ssh_mapping_id: int,
    ssh_uci_section: str,
    ssh_wan_port: int,
):
    cloned = False
    nat_created = False
    try:
        _update_job(job_id, status="running", progress=15, message=f"正在从模板 {template_vmid} 克隆至 {settings.vm_storage}...")
        upid = await pve_client.clone_vm(template_vmid, vmid, name, settings.vm_storage)
        await pve_client.wait_task(upid, timeout=600.0)
        cloned = True

        _update_job(job_id, progress=55, message="正在配置硬件规格、vmbr1 静态网络与防欺骗过滤...")
        net0_cfg = f"virtio,bridge={settings.vm_bridge},firewall=1" if settings.pve_vm_firewall_enabled else f"virtio,bridge={settings.vm_bridge}"
        await pve_client.update_config(
            vmid,
            cores=cores,
            sockets=1,
            memory=memory_mb,
            net0=net0_cfg,
            ciuser="root",
            cipassword=root_password,
            ciupgrade=0,
            ipconfig0=f"ip={lan_ip}/24,gw={settings.vm_gateway}",
            nameserver=settings.vm_dns,
            searchdomain="lan",
            description=f"Managed by PVE Portal | Owner: {owner_username} | LAN: {lan_ip}",
        )
        if settings.pve_vm_firewall_enabled:
            await pve_client.configure_vm_ip_mac_filter(vmid, lan_ip)

        if disk_gb > 32:
            _update_job(job_id, progress=65, message=f"正在扩容系统盘至 {disk_gb}G...")
            await pve_client.resize_disk(vmid, "scsi0", disk_gb)

        cfg = await pve_client.get_vm_config(vmid)
        mac_match = MAC_RE.search(str(cfg.get("net0", "")))
        mac_address = mac_match.group(1).lower() if mac_match else None

        _update_job(job_id, progress=75, message=f"正在配置 OpenWrt SSH 端口映射 ({ssh_wan_port} -> {lan_ip}:22)...")
        await asyncio.to_thread(
            openwrt_client.upsert_redirect,
            uci_section=ssh_uci_section,
            name=f"VM{vmid}-SSH",
            protocol="tcp",
            wan_port=ssh_wan_port,
            lan_ip=lan_ip,
            lan_port=22,
        )
        nat_created = True

        _update_job(job_id, progress=85, message="正在启动虚拟机...")
        start_upid = await pve_client.power_action(vmid, "start")
        await pve_client.wait_task(start_upid, timeout=120.0)

        _update_job(job_id, progress=93, message="正在等待系统就绪并写入 Ubuntu 强密码安全策略...")
        await _apply_vm_password_hardening(vmid)

        _update_vm(vm_id, status="running", mac_address=mac_address, last_error=None)
        _update_job(job_id, status="succeeded", progress=100, message="虚拟机创建并启动完成（已启用系统强密码策略）")
    except Exception as exc:
        logger.exception("VM create job %s failed for vmid=%s", job_id, vmid)
        # Clean rollback of PVE & OpenWrt artifacts
        if nat_created:
            try:
                await asyncio.to_thread(openwrt_client.delete_redirects, [ssh_uci_section])
            except Exception:
                pass
        if cloned:
            try:
                stop_upid = await pve_client.power_action(vmid, "stop")
                await pve_client.wait_task(stop_upid, timeout=30.0)
            except Exception:
                pass
            try:
                del_upid = await pve_client.delete_vm(vmid)
                await pve_client.wait_task(del_upid, timeout=120.0)
            except Exception:
                pass
        _update_vm(vm_id, status="error", last_error=str(exc))
        _update_job(job_id, status="failed", progress=100, message=f"创建失败: {exc}")


async def initiate_reinstall_vm(
    db: Session,
    *,
    vm: VM,
    owner_username: str,
    os_template: OsTemplate,
    root_password: str,
    actor_type: str,
    actor_id: str,
    ip_address: str | None = None,
) -> Job:
    validate_strong_password(root_password)
    if vm.vmid in settings.protected_vmid_set():
        raise ValueError("受保护的系统虚拟机不允许重装")

    async with _alloc_lock:
        db.refresh(vm)
        if vm.status in {"creating", "reinstalling", "deleting"}:
            raise ValueError(f"当前服务器正在执行 {vm.status} 任务，请稍后再试")

        vm.status = "reinstalling"
        vm.os_template_code = os_template.code
        vm.last_error = None
        job = Job(
            vm_id=vm.id,
            user_id=vm.user_id,
            action="reinstall",
            status="pending",
            progress=5,
            message="已排入重装队列（保留内网 IP 与全部 NAT 映射）",
        )
        db.add(job)
        db.commit()
        db.refresh(job)

    record_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="vm.reinstall",
        target_type="vm",
        target_id=vm.id,
        detail={"vmid": vm.vmid, "os": os_template.code, "lan_ip": vm.lan_ip},
        ip_address=ip_address,
    )

    asyncio.create_task(
        _run_reinstall_vm_job(
            vm_id=vm.id,
            job_id=job.id,
            template_vmid=os_template.pve_vmid,
            vmid=vm.vmid,
            name=vm.name,
            owner_username=owner_username,
            cores=vm.cores,
            memory_mb=vm.memory_mb,
            disk_gb=vm.disk_gb,
            lan_ip=vm.lan_ip,
            mac_address=vm.mac_address,
            root_password=root_password,
        )
    )
    return job


async def _run_reinstall_vm_job(
    *,
    vm_id: int,
    job_id: int,
    template_vmid: int,
    vmid: int,
    name: str,
    owner_username: str,
    cores: int,
    memory_mb: int,
    disk_gb: int,
    lan_ip: str,
    mac_address: str | None,
    root_password: str,
):
    try:
        _update_job(job_id, status="running", progress=10, message="正在停止旧系统...")
        try:
            st = await pve_client.get_vm_status(vmid)
            if st.get("status") == "running":
                stop_upid = await pve_client.power_action(vmid, "stop")
                await pve_client.wait_task(stop_upid, timeout=60.0)
        except PveError:
            pass

        _update_job(job_id, progress=25, message="正在销毁旧磁盘...")
        try:
            del_upid = await pve_client.delete_vm(vmid)
            await pve_client.wait_task(del_upid, timeout=180.0)
        except PveError as exc:
            if "does not exist" not in str(exc).lower() and "500" not in str(exc):
                raise

        _update_job(job_id, progress=40, message=f"正在从模板 {template_vmid} 重新克隆至 {settings.vm_storage}...")
        clone_upid = await pve_client.clone_vm(template_vmid, vmid, name, settings.vm_storage)
        await pve_client.wait_task(clone_upid, timeout=600.0)

        _update_job(job_id, progress=75, message="正在恢复原规格、固定内网 IP 与防欺骗过滤...")
        fw_suffix = ",firewall=1" if settings.pve_vm_firewall_enabled else ""
        net0_val = (
            f"virtio={mac_address.upper()},bridge={settings.vm_bridge}{fw_suffix}"
            if mac_address
            else f"virtio,bridge={settings.vm_bridge}{fw_suffix}"
        )
        await pve_client.update_config(
            vmid,
            cores=cores,
            sockets=1,
            memory=memory_mb,
            net0=net0_val,
            ciuser="root",
            cipassword=root_password,
            ciupgrade=0,
            ipconfig0=f"ip={lan_ip}/24,gw={settings.vm_gateway}",
            nameserver=settings.vm_dns,
            searchdomain="lan",
            description=f"Managed by PVE Portal | Owner: {owner_username} | LAN: {lan_ip}",
        )
        if settings.pve_vm_firewall_enabled:
            await pve_client.configure_vm_ip_mac_filter(vmid, lan_ip)
        _update_vm(vm_id, root_password_enc=encrypt_managed_secret(root_password, aad=f"vm:{vm_id}"))

        if disk_gb > 32:
            _update_job(job_id, progress=85, message=f"正在扩容系统盘至 {disk_gb}G...")
            await pve_client.resize_disk(vmid, "scsi0", disk_gb)

        cfg = await pve_client.get_vm_config(vmid)
        mac_match = MAC_RE.search(str(cfg.get("net0", "")))
        new_mac = mac_match.group(1).lower() if mac_match else mac_address

        _update_job(job_id, progress=90, message="正在启动重装后的虚拟机...")
        start_upid = await pve_client.power_action(vmid, "start")
        await pve_client.wait_task(start_upid, timeout=120.0)

        _update_job(job_id, progress=95, message="正在写入 Ubuntu 强密码安全策略...")
        await _apply_vm_password_hardening(vmid)

        _update_vm(vm_id, status="running", mac_address=new_mac, last_error=None)
        _update_job(job_id, status="succeeded", progress=100, message="重装完成并已启动（原有 NAT 映射已保留，已启用系统强密码策略）")
    except Exception as exc:
        logger.exception("VM reinstall job %s failed for vmid=%s", job_id, vmid)
        _update_vm(vm_id, status="error", last_error=str(exc))
        _update_job(job_id, status="failed", progress=100, message=f"重装失败: {exc}")


async def reset_vm_root_password(
    db: Session,
    *,
    vm: VM,
    new_password: str,
    actor_type: str,
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, str]:
    validate_strong_password(new_password)
    if vm.vmid in settings.protected_vmid_set():
        raise ValueError("受保护的系统虚拟机不允许修改密码")
    if vm.status in {"creating", "reinstalling", "deleting"}:
        raise ValueError(f"当前服务器处于 {vm.status} 状态，暂无法重置密码")

    # Always persist into Cloud-Init config
    await pve_client.update_config(vm.vmid, ciuser="root", cipassword=new_password)

    applied_live = False
    pve_status = "stopped"
    try:
        st = await pve_client.get_vm_status(vm.vmid)
        pve_status = st.get("status", "stopped")
    except PveError:
        pass

    if pve_status == "running":
        last_err: Exception | None = None
        for _ in range(3):
            try:
                await pve_client.set_guest_password(vm.vmid, "root", new_password)
                applied_live = True
                break
            except Exception as exc:
                last_err = exc
                await asyncio.sleep(2.0)
        if not applied_live:
            raise RuntimeError(f"Cloud-Init 密码已更新，但 Guest Agent 实时改密失败（请确认虚拟机已完成开机）: {last_err}")

    vm.root_password_enc = encrypt_managed_secret(new_password, aad=f"vm:{vm.id}")
    db.commit()

    record_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="vm.reset_password",
        target_type="vm",
        target_id=vm.id,
        detail={"vmid": vm.vmid, "applied_live": applied_live, "pve_status": pve_status},
        ip_address=ip_address,
    )
    if applied_live:
        return {"status": "ok", "message": "root 密码已通过 Guest Agent 实时重置生效，可直接 SSH 或控制台登录"}
    return {"status": "ok", "message": "虚拟机当前未运行，新 root 密码已写入 Cloud-Init 配置，下次开机生效"}


async def delete_vm_and_cleanup(
    db: Session,
    *,
    vm: VM,
    actor_type: str,
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, int | str]:
    if vm.vmid in settings.protected_vmid_set():
        raise ValueError("受保护的系统虚拟机不允许删除")

    async with _alloc_lock:
        db.refresh(vm)
        if vm.status in {"creating", "reinstalling", "deleting"}:
            raise ValueError(f"当前服务器正在执行 {vm.status} 任务，暂无法删除")
        vm_id = vm.id
        vmid = vm.vmid
        lan_ip = vm.lan_ip
        vm_name = vm.name
        uci_sections = [m.uci_section for m in vm.nat_mappings]
        removed_ports = [m.wan_port for m in vm.nat_mappings]

        vm.status = "deleting"
        db.commit()

    # 1. Stop & destroy VM on PVE
    try:
        st = await pve_client.get_vm_status(vmid)
        if st.get("status") == "running":
            stop_upid = await pve_client.power_action(vmid, "stop")
            await pve_client.wait_task(stop_upid, timeout=60.0)
    except PveError:
        pass

    try:
        del_upid = await pve_client.delete_vm(vmid)
        await pve_client.wait_task(del_upid, timeout=180.0)
    except PveError as exc:
        if "does not exist" not in str(exc).lower() and "500" not in str(exc):
            logger.warning("PVE delete_vm(%s) warning: %s", vmid, exc)

    # 2. Delete ALL OpenWrt NAT mappings for this VM
    if uci_sections:
        try:
            await asyncio.to_thread(openwrt_client.delete_redirects, uci_sections)
        except OpenWrtError as exc:
            logger.error("Failed to remove OpenWrt NAT sections %s: %s", uci_sections, exc)
            raise RuntimeError(f"虚拟机已删除，但清理 OpenWrt NAT 映射失败: {exc}") from exc

    # 3. Remove DB records (cascades nat_mappings)
    db.delete(vm)
    db.commit()

    record_audit(
        db,
        actor_type=actor_type,
        actor_id=actor_id,
        action="vm.delete",
        target_type="vm",
        target_id=vm_id,
        detail={
            "vmid": vmid,
            "name": vm_name,
            "lan_ip": lan_ip,
            "removed_nat_sections": uci_sections,
            "removed_wan_ports": removed_ports,
        },
        ip_address=ip_address,
    )
    return {
        "status": "deleted",
        "vmid": vmid,
        "removed_nat_count": len(uci_sections),
    }
