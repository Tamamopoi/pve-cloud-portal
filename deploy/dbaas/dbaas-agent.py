#!/usr/bin/env python3
"""
DBaaS host agent running on VM 205 (dept-dbaas).
Invoked over SSH by pve-portal (VM 203):
    python3 /usr/local/bin/dbaas-agent.py <action>
Reads JSON payload from stdin (zero shell-quoting issues for special-char passwords)
and prints JSON result to stdout.
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

DATA_ROOT = Path("/data/dbaas")
META_ROOT = Path("/etc/dbaas/instances")
BACKUP_ROOT = Path("/backup/dbaas")
PROJECTS_FILE = Path("/etc/projects")
PROJID_FILE = Path("/etc/projid")

MYSQL_IMAGE = "mysql:8.0"
REDIS_IMAGE = "redis:7-alpine"


def run_cmd(
    args: list[str],
    *,
    input_text: str | None = None,
    check: bool = True,
    timeout: int = 120,
) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        args,
        input=input_text,
        text=True,
        capture_output=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Command failed ({' '.join(args[:4])}): {err}")
    return proc


def inst_slug(inst_id: int) -> str:
    return f"dbaas_{inst_id}"


def container_name(inst_id: int) -> str:
    return f"dbaas-inst-{inst_id}"


def proj_id(inst_id: int) -> int:
    return 10000 + int(inst_id)


def proj_name(inst_id: int) -> str:
    return f"dbaas_p{inst_id}"


def data_dir(inst_id: int) -> Path:
    return DATA_ROOT / inst_slug(inst_id)


def meta_dir(inst_id: int) -> Path:
    return META_ROOT / inst_slug(inst_id)


def _rewrite_kv_file(path: Path, key_prefix: str, new_line: str | None) -> None:
    lines: list[str] = []
    if path.exists():
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if raw.strip() and not raw.startswith(key_prefix):
                lines.append(raw)
    if new_line is not None:
        lines.append(new_line)
    path.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8")


def apply_xfs_quota(inst_id: int, quota_mb: int) -> None:
    d = data_dir(inst_id)
    d.mkdir(parents=True, exist_ok=True)
    pid = proj_id(inst_id)
    pname = proj_name(inst_id)

    _rewrite_kv_file(PROJECTS_FILE, f"{pid}:", f"{pid}:{d}")
    _rewrite_kv_file(PROJID_FILE, f"{pname}:", f"{pname}:{pid}")

    run_cmd(["xfs_quota", "-x", "-c", f"project -s {pname}", str(DATA_ROOT)])
    run_cmd(["xfs_quota", "-x", "-c", f"limit -p bsoft={quota_mb}m bhard={quota_mb}m {pname}", str(DATA_ROOT)])


def remove_xfs_quota(inst_id: int) -> None:
    pid = proj_id(inst_id)
    pname = proj_name(inst_id)
    try:
        run_cmd(["xfs_quota", "-x", "-c", f"limit -p bsoft=0 bhard=0 {pname}", str(DATA_ROOT)], check=False)
    except Exception:
        pass
    _rewrite_kv_file(PROJECTS_FILE, f"{pid}:", None)
    _rewrite_kv_file(PROJID_FILE, f"{pname}:", None)


def get_xfs_usage_map() -> dict[str, tuple[int, int]]:
    """Return {project_name: (used_bytes, hard_limit_bytes)}."""
    res: dict[str, tuple[int, int]] = {}
    proc = run_cmd(["xfs_quota", "-x", "-c", "report -pb", str(DATA_ROOT)], check=False)
    if proc.returncode != 0:
        return res
    # Format: Project ID   Used   Soft   Hard Warn/Grace (in 1K blocks)
    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[0].startswith("dbaas_p"):
            try:
                used_kb = int(parts[1])
                hard_kb = int(parts[3])
                res[parts[0]] = (used_kb * 1024, hard_kb * 1024)
            except ValueError:
                pass
    return res


def _write_mysql_conf(mdir: Path, quota_mb: int) -> Path:
    # Tuned for low idle footprint (~180-220MB) while staying snappy for dev/test
    buf_pool = "128M" if quota_mb <= 2048 else "256M"
    conf = f"""[mysqld]
character-set-server=utf8mb4
collation-server=utf8mb4_unicode_ci
default-time-zone=+08:00
skip-log-bin
performance_schema=OFF
innodb_buffer_pool_size={buf_pool}
innodb_redo_log_capacity=67108864
innodb_file_per_table=ON
max_connections=150
max_allowed_packet=64M
skip-name-resolve=ON
local_infile=OFF
"""
    cfg_path = mdir / "my.cnf"
    cfg_path.write_text(conf, encoding="utf-8")
    os.chmod(cfg_path, 0o644)
    return cfg_path


def _mysql_container_mem_mb(quota_mb: int) -> int:
    # Cap MySQL container RAM safely so 10 users cannot OOM the 48G host
    return 512 if quota_mb <= 2048 else 768


def _redis_container_mem_mb(quota_mb: int) -> int:
    # Reserve ~25% (at least 96M) headroom for RDB fork & client buffers
    return int(quota_mb + max(96, round(quota_mb * 0.25)))


def _redis_disk_quota_mb(quota_mb: int) -> int:
    # Disk holds RDB snapshot + temp RDB during BGSAVE; give generous 2x cap (min 512M)
    return max(512, quota_mb * 2)


def _redis_escape_conf(val: str) -> str:
    # Redis config double-quoted string escaping
    escaped = val.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _write_redis_conf(mdir: Path, quota_mb: int, password: str, policy: str) -> Path:
    conf = f"""bind 0.0.0.0
port 6379
protected-mode yes
requirepass {_redis_escape_conf(password)}
maxmemory {quota_mb}mb
maxmemory-policy {policy}
dir /data
dbfilename dump.rdb
save 900 1
save 300 10
save 60 10000
appendonly no
"""
    cfg_path = mdir / "redis.conf"
    cfg_path.write_text(conf, encoding="utf-8")
    os.chmod(cfg_path, 0o644)
    return cfg_path


def _save_meta(mdir: Path, data: dict[str, Any]) -> None:
    mdir.mkdir(parents=True, exist_ok=True)
    os.chmod(mdir, 0o700)
    env_path = mdir / "meta.json"
    env_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(env_path, 0o600)


def _load_meta(inst_id: int) -> dict[str, Any]:
    env_path = meta_dir(inst_id) / "meta.json"
    if not env_path.exists():
        return {}
    return json.loads(env_path.read_text(encoding="utf-8"))


def _sql_escape(val: str) -> str:
    return val.replace("\\", "\\\\").replace("'", "\\'")


def _gen_backup_password(length: int = 20) -> str:
    up = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    lo = "abcdefghijkmnopqrstuvwxyz"
    dg = "23456789"
    sp = "!#%^&*-_=+"
    all_c = up + lo + dg + sp
    chars = [secrets.choice(up), secrets.choice(lo), secrets.choice(dg), secrets.choice(sp)]
    chars += [secrets.choice(all_c) for _ in range(max(length, 16) - 4)]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _ensure_mysql_backup_user(cname: str, root_password: str, backup_password: str) -> None:
    """Create/update dedicated localhost-only read-only backup account ('dbaas_backup'@'127.0.0.1')."""
    esc_bk = _sql_escape(backup_password)
    sql = (
        f"CREATE USER IF NOT EXISTS 'dbaas_backup'@'127.0.0.1' IDENTIFIED BY '{esc_bk}';"
        f"ALTER USER 'dbaas_backup'@'127.0.0.1' IDENTIFIED BY '{esc_bk}';"
        "GRANT SELECT, SHOW DATABASES, LOCK TABLES, SHOW VIEW, TRIGGER, EVENT, PROCESS, RELOAD "
        "ON *.* TO 'dbaas_backup'@'127.0.0.1';"
        "FLUSH PRIVILEGES;\n"
    )
    p = subprocess.run(
        [
            "docker", "exec", "-i", cname,
            "sh", "-c",
            "IFS= read -r ROOT_P; MYSQL_PWD=\"$ROOT_P\" mysql -uroot -h127.0.0.1",
        ],
        input=root_password + "\n" + sql,
        text=True,
        capture_output=True,
        timeout=20,
    )
    if p.returncode != 0:
        raise RuntimeError(f"初始化 MySQL 只读备份账号失败: {(p.stderr or p.stdout).strip()}")


def action_create(payload: dict[str, Any]) -> dict[str, Any]:
    inst_id = int(payload["id"])
    engine = str(payload["engine"]).lower()
    name = str(payload["name"])
    owner = str(payload["owner"])
    port = int(payload["port"])
    quota_mb = int(payload["quota_mb"])
    password = str(payload["password"])
    redis_policy = str(payload.get("redis_policy") or "noeviction")

    cname = container_name(inst_id)
    ddir = data_dir(inst_id)
    mdir = meta_dir(inst_id)

    # Ensure clean slate if retrying
    run_cmd(["docker", "rm", "-f", cname], check=False)
    if ddir.exists():
        shutil.rmtree(ddir, ignore_errors=True)
    ddir.mkdir(parents=True, exist_ok=True)
    mdir.mkdir(parents=True, exist_ok=True)

    disk_quota_mb = quota_mb if engine == "mysql" else _redis_disk_quota_mb(quota_mb)
    apply_xfs_quota(inst_id, disk_quota_mb)

    try:
        if engine == "mysql":
            os.chown(ddir, 999, 999)
            cfg_path = _write_mysql_conf(mdir, quota_mb)
            mem_limit = f"{_mysql_container_mem_mb(quota_mb)}m"
            backup_password = _gen_backup_password(20)
            _save_meta(
                mdir,
                {
                    "id": inst_id,
                    "engine": "mysql",
                    "name": name,
                    "owner": owner,
                    "port": port,
                    "quota_mb": quota_mb,
                    "password": password,
                    "backup_user": "dbaas_backup",
                    "backup_password": backup_password,
                },
            )
            # Pass password via temporary env file so it never appears in ps/cmdline
            env_file = mdir / "init.env"
            env_file.write_text(f"MYSQL_ROOT_PASSWORD={password}\n", encoding="utf-8")
            os.chmod(env_file, 0o600)
            try:
                run_cmd(
                    [
                        "docker", "run", "-d",
                        "--name", cname,
                        "--restart", "unless-stopped",
                        "--security-opt", "no-new-privileges:true",
                        "--pids-limit", "256",
                        "--cpus", "2",
                        "--memory", mem_limit,
                        "--memory-swap", mem_limit,
                        "--env-file", str(env_file),
                        "-p", f"0.0.0.0:{port}:3306",
                        "-v", f"{ddir}:/var/lib/mysql",
                        "-v", f"{cfg_path}:/etc/mysql/conf.d/zz-dbaas.cnf:ro",
                        "--label", "dbaas.managed=true",
                        "--label", f"dbaas.id={inst_id}",
                        "--label", f"dbaas.engine=mysql",
                        "--label", f"dbaas.owner={owner}",
                        "--label", f"dbaas.name={name}",
                        "--label", f"dbaas.port={port}",
                        "--label", f"dbaas.quota_mb={quota_mb}",
                        MYSQL_IMAGE,
                    ]
                )
            finally:
                try:
                    env_file.unlink()
                except OSError:
                    pass

            # Wait for MySQL readiness (init takes ~8-20s on first boot)
            ready = False
            last_err = ""
            for _ in range(45):
                chk = run_cmd(["docker", "inspect", "-f", "{{.State.Running}}", cname], check=False)
                if chk.stdout.strip() != "true":
                    logs = run_cmd(["docker", "logs", "--tail", "30", cname], check=False)
                    raise RuntimeError(f"MySQL 容器启动异常退出: {(logs.stderr or logs.stdout).strip()}")
                ping_env = subprocess.run(
                    [
                        "docker", "exec", "-i", cname,
                        "sh", "-c",
                        "IFS= read -r P; MYSQL_PWD=\"$P\" mysql -uroot -h127.0.0.1 -e 'SELECT 1;' >/dev/null 2>&1",
                    ],
                    input=password + "\n",
                    text=True,
                    capture_output=True,
                    timeout=10,
                )
                if ping_env.returncode == 0:
                    ready = True
                    break
                last_err = (ping_env.stderr or "").strip()
                time.sleep(1.5)
            if not ready:
                logs = run_cmd(["docker", "logs", "--tail", "30", cname], check=False)
                raise RuntimeError(f"MySQL 启动超时: {last_err or logs.stderr or logs.stdout}")

            # Provision independent localhost-only read-only backup account
            _ensure_mysql_backup_user(cname, password, backup_password)

        elif engine == "redis":
            if redis_policy not in {"noeviction", "allkeys-lru"}:
                raise ValueError(f"Unsupported redis policy: {redis_policy}")
            cfg_path = _write_redis_conf(mdir, quota_mb, password, redis_policy)
            mem_limit = f"{_redis_container_mem_mb(quota_mb)}m"
            _save_meta(
                mdir,
                {
                    "id": inst_id,
                    "engine": "redis",
                    "name": name,
                    "owner": owner,
                    "port": port,
                    "quota_mb": quota_mb,
                    "redis_policy": redis_policy,
                    "password": password,
                },
            )
            run_cmd(
                [
                    "docker", "run", "-d",
                    "--name", cname,
                    "--restart", "unless-stopped",
                    "--security-opt", "no-new-privileges:true",
                    "--pids-limit", "256",
                    "--cpus", "2",
                    "--memory", mem_limit,
                    "--memory-swap", mem_limit,
                    "-p", f"0.0.0.0:{port}:6379",
                    "-v", f"{ddir}:/data",
                    "-v", f"{cfg_path}:/usr/local/etc/redis/redis.conf:ro",
                    "--label", "dbaas.managed=true",
                    "--label", f"dbaas.id={inst_id}",
                    "--label", f"dbaas.engine=redis",
                    "--label", f"dbaas.owner={owner}",
                    "--label", f"dbaas.name={name}",
                    "--label", f"dbaas.port={port}",
                    "--label", f"dbaas.quota_mb={quota_mb}",
                    REDIS_IMAGE,
                    "redis-server", "/usr/local/etc/redis/redis.conf",
                ]
            )
            ready = False
            for _ in range(20):
                p = subprocess.run(
                    [
                        "docker", "exec", "-i", cname,
                        "sh", "-c",
                        "IFS= read -r P; REDISCLI_AUTH=\"$P\" redis-cli --no-auth-warning PING",
                    ],
                    input=password + "\n",
                    text=True,
                    capture_output=True,
                    timeout=10,
                )
                if p.returncode == 0 and "PONG" in p.stdout:
                    ready = True
                    break
                time.sleep(0.5)
            if not ready:
                logs = run_cmd(["docker", "logs", "--tail", "30", cname], check=False)
                raise RuntimeError(f"Redis 启动超时: {(logs.stderr or logs.stdout).strip()}")
        else:
            raise ValueError(f"Unsupported engine: {engine}")

    except Exception:
        run_cmd(["docker", "rm", "-f", cname], check=False)
        shutil.rmtree(ddir, ignore_errors=True)
        shutil.rmtree(mdir, ignore_errors=True)
        remove_xfs_quota(inst_id)
        raise

    return {"status": "running", "container_name": cname}


def action_expand(payload: dict[str, Any]) -> dict[str, Any]:
    inst_id = int(payload["id"])
    engine = str(payload["engine"]).lower()
    new_quota_mb = int(payload["quota_mb"])
    cname = container_name(inst_id)
    mdir = meta_dir(inst_id)
    meta = _load_meta(inst_id)

    disk_quota_mb = new_quota_mb if engine == "mysql" else _redis_disk_quota_mb(new_quota_mb)
    apply_xfs_quota(inst_id, disk_quota_mb)

    if engine == "mysql":
        _write_mysql_conf(mdir, new_quota_mb)
        mem_limit = f"{_mysql_container_mem_mb(new_quota_mb)}m"
        run_cmd(["docker", "update", "--memory", mem_limit, "--memory-swap", mem_limit, cname], check=False)
        meta["quota_mb"] = new_quota_mb
        _save_meta(mdir, meta)
    elif engine == "redis":
        password = meta.get("password", "")
        policy = meta.get("redis_policy", "noeviction")
        _write_redis_conf(mdir, new_quota_mb, password, policy)
        mem_limit = f"{_redis_container_mem_mb(new_quota_mb)}m"
        run_cmd(["docker", "update", "--memory", mem_limit, "--memory-swap", mem_limit, cname])
        # Apply live without restart if container is running
        chk = run_cmd(["docker", "inspect", "-f", "{{.State.Running}}", cname], check=False)
        if chk.stdout.strip() == "true":
            p = subprocess.run(
                [
                    "docker", "exec", "-i", cname,
                    "sh", "-c",
                    f"IFS= read -r P; REDISCLI_AUTH=\"$P\" redis-cli --no-auth-warning CONFIG SET maxmemory {new_quota_mb * 1024 * 1024}",
                ],
                input=password + "\n",
                text=True,
                capture_output=True,
                timeout=15,
            )
            if p.returncode != 0 or "OK" not in p.stdout:
                raise RuntimeError(f"Redis 在线扩容 maxmemory 失败: {p.stderr or p.stdout}")
        meta["quota_mb"] = new_quota_mb
        _save_meta(mdir, meta)
    else:
        raise ValueError(f"Unsupported engine: {engine}")

    return {"status": "ok", "quota_mb": new_quota_mb}


def action_reset_password(payload: dict[str, Any]) -> dict[str, Any]:
    inst_id = int(payload["id"])
    engine = str(payload["engine"]).lower()
    new_password = str(payload["password"])
    cname = container_name(inst_id)
    mdir = meta_dir(inst_id)
    meta = _load_meta(inst_id)
    old_password = meta.get("password", "")

    chk = run_cmd(["docker", "inspect", "-f", "{{.State.Running}}", cname], check=False)
    is_running = chk.stdout.strip() == "true"
    if not is_running:
        raise RuntimeError("实例当前未运行，请先启动实例后再重置密码")

    if engine == "mysql":
        esc_new = _sql_escape(new_password)
        sql = (
            f"ALTER USER 'root'@'%' IDENTIFIED BY '{esc_new}';"
            f"ALTER USER 'root'@'localhost' IDENTIFIED BY '{esc_new}';"
            "FLUSH PRIVILEGES;\n"
        )
        # Pass old_password on first line and SQL on subsequent lines via python inside container or sh
        p = subprocess.run(
            [
                "docker", "exec", "-i", cname,
                "sh", "-c",
                "IFS= read -r OLD_P; MYSQL_PWD=\"$OLD_P\" mysql -uroot -h127.0.0.1",
            ],
            input=old_password + "\n" + sql,
            text=True,
            capture_output=True,
            timeout=20,
        )
        if p.returncode != 0:
            raise RuntimeError(f"MySQL 修改 root 密码失败: {(p.stderr or p.stdout).strip()}")
        meta["password"] = new_password
        _save_meta(mdir, meta)

    elif engine == "redis":
        policy = meta.get("redis_policy", "noeviction")
        quota_mb = int(meta.get("quota_mb", 256))
        # Update live via CONFIG SET requirepass
        p = subprocess.run(
            [
                "docker", "exec", "-i", cname,
                "sh", "-c",
                "IFS= read -r OLD_P; IFS= read -r NEW_P; REDISCLI_AUTH=\"$OLD_P\" redis-cli --no-auth-warning CONFIG SET requirepass \"$NEW_P\"",
            ],
            input=old_password + "\n" + new_password + "\n",
            text=True,
            capture_output=True,
            timeout=15,
        )
        if p.returncode != 0 or "OK" not in p.stdout:
            raise RuntimeError(f"Redis 修改密码失败: {(p.stderr or p.stdout).strip()}")
        _write_redis_conf(mdir, quota_mb, new_password, policy)
        meta["password"] = new_password
        _save_meta(mdir, meta)
    else:
        raise ValueError(f"Unsupported engine: {engine}")

    return {"status": "ok"}


def action_power(payload: dict[str, Any]) -> dict[str, Any]:
    inst_id = int(payload["id"])
    op = str(payload["action"]).lower()
    if op not in {"start", "stop", "restart"}:
        raise ValueError(f"Unsupported power action: {op}")
    cname = container_name(inst_id)
    run_cmd(["docker", op, cname], timeout=60)
    chk = run_cmd(["docker", "inspect", "-f", "{{.State.Status}}", cname], check=False)
    st = chk.stdout.strip()
    return {"status": "running" if st == "running" else "stopped", "docker_status": st}


def action_delete(payload: dict[str, Any]) -> dict[str, Any]:
    inst_id = int(payload["id"])
    cname = container_name(inst_id)
    ddir = data_dir(inst_id)
    mdir = meta_dir(inst_id)

    run_cmd(["docker", "rm", "-f", cname], check=False)
    if ddir.exists():
        shutil.rmtree(ddir, ignore_errors=True)
    if mdir.exists():
        shutil.rmtree(mdir, ignore_errors=True)
    remove_xfs_quota(inst_id)
    return {"status": "deleted", "id": inst_id}


def action_stats(payload: dict[str, Any]) -> dict[str, Any]:
    ids = [int(x) for x in payload.get("ids", [])]
    xfs_map = get_xfs_usage_map()

    # Batch inspect docker containers
    docker_states: dict[str, str] = {}
    ps = run_cmd(["docker", "ps", "-a", "--filter", "label=dbaas.managed=true", "--format", "{{.Names}}\t{{.State}}"], check=False)
    for line in ps.stdout.splitlines():
        if "\t" in line:
            cn, st = line.split("\t", 1)
            docker_states[cn.strip()] = st.strip()

    results: dict[str, Any] = {}
    for inst_id in ids:
        cname = container_name(inst_id)
        dstate = docker_states.get(cname, "missing")
        used_disk, limit_disk = xfs_map.get(proj_name(inst_id), (0, 0))
        meta = _load_meta(inst_id)
        engine = meta.get("engine", "")
        entry: dict[str, Any] = {
            "docker_status": dstate,
            "status": "running" if dstate == "running" else ("stopped" if dstate in {"exited", "created", "paused"} else "error"),
            "disk_used_bytes": used_disk,
            "disk_limit_bytes": limit_disk,
            "used_bytes": used_disk,
        }
        if engine == "redis" and dstate == "running":
            pwd = meta.get("password", "")
            p = subprocess.run(
                [
                    "docker", "exec", "-i", cname,
                    "sh", "-c",
                    "IFS= read -r P; REDISCLI_AUTH=\"$P\" redis-cli --no-auth-warning INFO memory",
                ],
                input=pwd + "\n",
                text=True,
                capture_output=True,
                timeout=6,
            )
            if p.returncode == 0:
                mem_used = 0
                maxmem = 0
                policy = meta.get("redis_policy", "noeviction")
                for line in p.stdout.splitlines():
                    if line.startswith("used_memory:"):
                        mem_used = int(line.split(":", 1)[1].strip())
                    elif line.startswith("maxmemory:"):
                        maxmem = int(line.split(":", 1)[1].strip())
                    elif line.startswith("maxmemory_policy:"):
                        policy = line.split(":", 1)[1].strip()
                entry["memory_used_bytes"] = mem_used
                entry["memory_limit_bytes"] = maxmem
                entry["used_bytes"] = mem_used
                entry["redis_policy"] = policy
        results[str(inst_id)] = entry

    return {"instances": results}


def action_backup_status(_payload: dict[str, Any]) -> dict[str, Any]:
    status_file = BACKUP_ROOT / "latest_status.json"
    info: dict[str, Any] = {}
    if status_file.exists():
        try:
            info = json.loads(status_file.read_text(encoding="utf-8"))
        except Exception:
            info = {}

    # Live disk stats on /backup/dbaas and /data/dbaas
    b_stat = shutil.disk_usage(str(BACKUP_ROOT)) if BACKUP_ROOT.exists() else None
    d_stat = shutil.disk_usage(str(DATA_ROOT)) if DATA_ROOT.exists() else None

    snap_root = BACKUP_ROOT / "snapshots"
    snaps: list[dict[str, Any]] = []
    if snap_root.exists():
        for entry in sorted(snap_root.iterdir(), reverse=True)[:20]:
            if entry.is_dir():
                mf = entry / "manifest.json"
                if mf.exists():
                    try:
                        snaps.append(json.loads(mf.read_text(encoding="utf-8")))
                        continue
                    except Exception:
                        pass
                total_sz = sum(f.stat().st_size for f in entry.rglob("*") if f.is_file())
                snaps.append({"snapshot": entry.name, "total_bytes": total_sz})

    # Read next timer run
    next_run = ""
    t = run_cmd(["systemctl", "show", "dbaas-backup.timer", "-p", "NextElapseUSecRealtime", "--value"], check=False)
    if t.returncode == 0:
        next_run = t.stdout.strip()

    remote_mode = "none"
    rem_env = Path("/etc/dbaas-backup/remote.env")
    if rem_env.exists():
        for line in rem_env.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("REMOTE_MODE="):
                remote_mode = line.split("=", 1)[1].strip().strip("'\"")

    return {
        "latest": info,
        "snapshots": snaps,
        "schedule": "每天 03:00、15:00（保留 7 天）",
        "next_run": next_run,
        "remote_mode": remote_mode,
        "backup_disk": {
            "total_bytes": b_stat.total if b_stat else 0,
            "used_bytes": b_stat.used if b_stat else 0,
            "free_bytes": b_stat.free if b_stat else 0,
        },
        "data_disk": {
            "total_bytes": d_stat.total if d_stat else 0,
            "used_bytes": d_stat.used if d_stat else 0,
            "free_bytes": d_stat.free if d_stat else 0,
        },
    }


def action_backup_run(_payload: dict[str, Any]) -> dict[str, Any]:
    proc = run_cmd(["/usr/local/bin/dbaas-backup.sh"], timeout=600)
    st = action_backup_status({})
    st["stdout"] = proc.stdout[-2000:]
    return st


def action_ensure_backup_user(payload: dict[str, Any]) -> dict[str, Any]:
    """Idempotently provision 'dbaas_backup'@'127.0.0.1' on existing running MySQL container(s)."""
    target_id = payload.get("id")
    if target_id is not None:
        ids = [int(target_id)]
    else:
        ids = []
        if META_ROOT.exists():
            for d in sorted(META_ROOT.iterdir()):
                if d.is_dir() and d.name.startswith("dbaas_"):
                    suffix = d.name[len("dbaas_"):]
                    if suffix.isdigit():
                        ids.append(int(suffix))

    updated: list[int] = []
    skipped: list[dict[str, Any]] = []
    for inst_id in ids:
        mdir = meta_dir(inst_id)
        meta = _load_meta(inst_id)
        if meta.get("engine") != "mysql":
            continue
        cname = container_name(inst_id)
        chk = run_cmd(["docker", "inspect", "-f", "{{.State.Running}}", cname], check=False)
        if chk.stdout.strip() != "true":
            skipped.append({"id": inst_id, "reason": "not running"})
            continue
        root_pwd = meta.get("password", "")
        bk_pwd = meta.get("backup_password") or _gen_backup_password(20)
        _ensure_mysql_backup_user(cname, root_pwd, bk_pwd)
        meta["backup_user"] = "dbaas_backup"
        meta["backup_password"] = bk_pwd
        _save_meta(mdir, meta)
        # Also ensure my.cnf includes local_infile=OFF for next container restart
        _write_mysql_conf(mdir, int(meta.get("quota_mb", 1024)))
        updated.append(inst_id)
    return {"updated": updated, "skipped": skipped}


ACTIONS = {
    "create": action_create,
    "expand": action_expand,
    "reset_password": action_reset_password,
    "power": action_power,
    "delete": action_delete,
    "stats": action_stats,
    "backup_status": action_backup_status,
    "backup_run": action_backup_run,
    "ensure_backup_user": action_ensure_backup_user,
}


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in ACTIONS:
        sys.stderr.write(f"Usage: {sys.argv[0]} <{'|'.join(ACTIONS)}>\n")
        return 2
    action = sys.argv[1]
    raw = sys.stdin.read().strip()
    payload = json.loads(raw) if raw else {}
    try:
        res = ACTIONS[action](payload)
        sys.stdout.write(json.dumps({"ok": True, "data": res}, ensure_ascii=False) + "\n")
        return 0
    except Exception as exc:
        sys.stdout.write(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False) + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
