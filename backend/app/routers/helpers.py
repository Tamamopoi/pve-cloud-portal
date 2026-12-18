from app.models import NatMapping, User, VM
from app.schemas import NatMappingOut, UserOut, VmOut, VmRuntimeStats
from app.security import extract_client_ip
from app.services.openwrt_client import get_effective_wan_ip
from app.services.pve_client import pve_client


def _pick_root_fs_usage(fsinfo: list[dict]) -> tuple[int | None, int | None]:
    if not fsinfo:
        return None, None
    # Prefer root mountpoint "/"
    for entry in fsinfo:
        if entry.get("mountpoint") == "/" and entry.get("total-bytes"):
            return int(entry.get("used-bytes") or 0), int(entry["total-bytes"])
    # Fallback: largest non-boot, non-pseudo filesystem with total-bytes
    candidates = [
        e for e in fsinfo
        if e.get("total-bytes") and str(e.get("type", "")).lower() not in {"tmpfs", "devtmpfs", "squashfs", "overlay", "vfat"}
        and not str(e.get("mountpoint", "")).startswith("/boot")
    ]
    if candidates:
        best = max(candidates, key=lambda e: int(e.get("total-bytes") or 0))
        return int(best.get("used-bytes") or 0), int(best["total-bytes"])
    return None, None


async def fetch_vm_runtime(vm: VM) -> VmRuntimeStats | None:
    if vm.status in {"creating", "reinstalling", "deleting"}:
        return None
    try:
        st = await pve_client.get_vm_status(vm.vmid)
        pve_status = st.get("status", "unknown")
        disk_used: int | None = None
        disk_total: int | None = None
        if pve_status == "running":
            try:
                fsinfo = await pve_client.get_guest_fsinfo(vm.vmid)
                disk_used, disk_total = _pick_root_fs_usage(fsinfo)
            except Exception:
                pass
        return VmRuntimeStats(
            pve_status=pve_status,
            cpu_usage=float(st.get("cpu", 0.0)),
            mem_used_bytes=int(st.get("mem", 0)),
            mem_max_bytes=int(st.get("maxmem", vm.memory_mb * 1024 * 1024)),
            disk_used_bytes=disk_used,
            disk_total_bytes=disk_total,
            uptime_seconds=int(st.get("uptime", 0)),
            netin_bytes=int(st.get("netin", 0)),
            netout_bytes=int(st.get("netout", 0)),
        )
    except Exception:
        return None


def serialize_user(user: User, vm_count: int | None = None, db_count: int | None = None) -> UserOut:
    count = vm_count if vm_count is not None else len(user.vms)
    d_count = db_count if db_count is not None else len(user.db_instances)
    return UserOut(
        id=user.id,
        username=user.username,
        employee_id=user.employee_id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        is_active=user.is_active,
        vm_count=count,
        max_vms=user.max_vms,
        db_count=d_count,
        db_quota_mb=user.db_quota_mb,
        redis_quota_mb=user.redis_quota_mb,
        max_db_instances=user.max_db_instances,
        created_at=user.created_at,
    )


def serialize_nat(mapping: NatMapping, lan_ip: str | None = None, wan_ip: str | None = None) -> NatMappingOut:
    resolved_lan_ip = lan_ip or (mapping.vm.lan_ip if mapping.vm else "")
    resolved_wan_ip = wan_ip if wan_ip is not None else get_effective_wan_ip()
    return NatMappingOut(
        id=mapping.id,
        vm_id=mapping.vm_id,
        user_id=mapping.user_id,
        name=mapping.name,
        protocol=mapping.protocol,
        wan_port=mapping.wan_port,
        lan_port=mapping.lan_port,
        wan_ip=resolved_wan_ip,
        lan_ip=resolved_lan_ip,
        is_ssh=mapping.is_ssh,
        uci_section=mapping.uci_section,
        created_at=mapping.created_at,
    )


def serialize_vm(
    vm: VM,
    runtime: VmRuntimeStats | None = None,
    owner_username: str | None = None,
    include_password_meta: bool = False,
) -> VmOut:
    wan_ip = get_effective_wan_ip()
    nats = [
        serialize_nat(m, lan_ip=vm.lan_ip, wan_ip=wan_ip)
        for m in sorted(vm.nat_mappings, key=lambda x: (not x.is_ssh, x.id))
    ]
    ssh_port = vm.ssh_wan_port
    if ssh_port is None:
        ssh_rule = next((m for m in nats if m.is_ssh or m.lan_port == 22), None)
        ssh_port = ssh_rule.wan_port if ssh_rule else None
    ssh_cmd = f"ssh -p {ssh_port} root@{wan_ip}" if ssh_port and wan_ip else None

    effective_status = vm.status
    if runtime and vm.status not in {"creating", "reinstalling", "deleting"}:
        if runtime.pve_status in {"running", "stopped"}:
            effective_status = runtime.pve_status

    return VmOut(
        id=vm.id,
        vmid=vm.vmid,
        user_id=vm.user_id,
        owner_username=owner_username or (vm.owner.username if vm.owner else None),
        name=vm.name,
        os_template_code=vm.os_template_code,
        cores=vm.cores,
        memory_mb=vm.memory_mb,
        disk_gb=vm.disk_gb,
        storage=vm.storage,
        bridge=vm.bridge,
        lan_ip=vm.lan_ip,
        mac_address=vm.mac_address,
        wan_ip=wan_ip,
        ssh_wan_port=ssh_port,
        ssh_command=ssh_cmd,
        has_root_password=bool(vm.root_password_enc) if include_password_meta else False,
        status=effective_status,
        last_error=vm.last_error,
        created_at=vm.created_at,
        updated_at=vm.updated_at,
        runtime=runtime,
        nat_mappings=nats,
    )


def client_ip_from_request(request) -> str | None:
    return extract_client_ip(request)
