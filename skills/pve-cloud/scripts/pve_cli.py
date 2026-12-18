#!/usr/bin/env python3
"""
Zero-dependency Python 3 CLI for the PVE Self-Service Cloud Portal (Employee Personal API).
Covers 100% of Bot & Web self-service operations:
  - Account info & read-only Personal API key listing
  - Virtual Machines (list w/ live CPU/RAM/Disk, info, create, job, power, reset-pwd, reinstall, delete)
  - OpenWrt NAT Port Mappings (list, add, update, delete)
  - Department MySQL 8.0 / Redis 7 DBaaS (summary, info, create, external on/off, expand, reset-pwd, power, delete)

Security boundary:
  Personal API Keys (pve_ak_...) are strictly scoped to your own VM/NAT/DB resources.
  SSO link minting and API key creation/toggle/deletion are disabled for PATs (manage via Web UI or OA Bot).

Configuration (priority order):
  1. CLI flags: --url / --api-key
  2. Environment variables: PVE_PORTAL_URL, PVE_PORTAL_API_KEY
  3. Local config file: ~/.pve-cloud.env  (KEY=VALUE lines)
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def load_dotenv_file() -> dict[str, str]:
    cfg: dict[str, str] = {}
    env_file = Path.home() / ".pve-cloud.env"
    if env_file.is_file():
        for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip().strip("'\"")
    return cfg


DEFAULT_PORTAL_URL = ""


def resolve_config(args: argparse.Namespace) -> tuple[str, str]:
    dot = load_dotenv_file()
    url = (args.url or os.environ.get("PVE_PORTAL_URL") or dot.get("PVE_PORTAL_URL") or DEFAULT_PORTAL_URL).strip().rstrip("/")
    api_key = (args.api_key or os.environ.get("PVE_PORTAL_API_KEY") or dot.get("PVE_PORTAL_API_KEY") or "").strip()
    if not url or not api_key:
        missing = "、".join([name for name, val in (("PVE_PORTAL_URL", url), ("PVE_PORTAL_API_KEY", api_key)) if not val])
        sys.stderr.write(
            f"ERROR: 未配置 {missing}。\n"
            "请先在 OA 服务号发送 `pve api 创建 my-ai` 或在 Web「个人 API」页生成个人 API Key，然后：\n"
            "  方式1：设置环境变量 PVE_PORTAL_URL=http://<PORTAL_HOST> 和 PVE_PORTAL_API_KEY=pve_ak_xxx\n"
            "  方式2：写入 ~/.pve-cloud.env 文件\n"
        )
        raise SystemExit(2)
    return url, api_key


def api_request(base_url: str, api_key: str, method: str, path: str, body: dict[str, Any] | None = None, timeout: int = 150) -> Any:
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
    }
    if raw is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(f"{base_url}{path}", data=raw, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", errors="replace")
            return json.loads(text) if text.strip() else {"status": "ok"}
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", errors="replace")
        try:
            err_obj = json.loads(text)
            detail = err_obj.get("detail", text)
            if isinstance(detail, list):
                detail = "; ".join(item.get("msg", str(item)) for item in detail if isinstance(item, dict))
        except Exception:
            detail = text
        sys.stderr.write(f"API ERROR ({e.code}): {detail}\n")
        raise SystemExit(1)
    except Exception as exc:
        sys.stderr.write(f"NETWORK ERROR: {exc}\n")
        raise SystemExit(1)


def parse_size_mb(raw: str, engine: str = "auto") -> int:
    s = raw.strip().upper()
    if s.endswith("GB"):
        return int(round(float(s[:-2]) * 1024))
    if s.endswith("G"):
        return int(round(float(s[:-1]) * 1024))
    if s.endswith("MB"):
        return int(round(float(s[:-2])))
    if s.endswith("M"):
        return int(round(float(s[:-1])))
    val = float(s)
    if engine == "mysql":
        return int(round(val)) if val >= 128 else int(round(val * 1024))
    if engine == "redis":
        return int(round(val * 1024)) if val <= 16 else int(round(val))
    return int(round(val * 1024)) if val <= 50 else int(round(val))


def norm_proto(raw: str) -> str:
    p = raw.strip().lower()
    if p in {"both", "all", "tcp+udp", "tcp/udp", "tcp udp"}:
        return "tcp udp"
    if p in {"tcp", "udp"}:
        return p
    raise SystemExit(f"Unsupported protocol: {raw} (use tcp, udp, or both)")


def norm_redis_policy(raw: str) -> str:
    p = raw.strip().lower()
    if p in {"lru", "allkeys-lru", "cache"}:
        return "allkeys-lru"
    if p in {"noeviction", "strict"}:
        return "noeviction"
    raise SystemExit(f"Unsupported Redis policy: {raw} (use noeviction or allkeys-lru)")


def out_json(data: Any) -> None:
    sys.stdout.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def wait_job(base_url: str, api_key: str, job_id: int) -> dict[str, Any]:
    while True:
        j = api_request(base_url, api_key, "GET", f"/api/v1/jobs/{job_id}")
        sys.stderr.write(f"[job #{job_id}] {j.get('status')} ({j.get('progress')}%) - {j.get('message')}\n")
        if j.get("status") in {"succeeded", "failed"}:
            return j
        time.sleep(3)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pve_cli.py", description="PVE Self-Service Cloud Portal Personal CLI")
    p.add_argument("--url", help="Portal base URL (or PVE_PORTAL_URL)")
    p.add_argument("--api-key", help="Personal API key pve_ak_... (or PVE_PORTAL_API_KEY)")

    sub = p.add_subparsers(dest="group", required=True)

    # Top-level simple commands
    sub.add_parser("me", help="Show my account profile, VM limit, and DB quotas")
    sub.add_parser("limits", help="Show platform VM/NAT/storage limits")
    sub.add_parser("templates", help="List available OS templates")

    # API Keys (read-only via Personal API Key)
    pk = sub.add_parser("keys", help="View my personal API keys (read-only; manage via Web UI or OA Bot)")
    ks = pk.add_subparsers(dest="action", required=True)
    ks.add_parser("list", help="List my personal API keys")

    # VM management
    pv = sub.add_parser("vm", help="Manage my virtual machines")
    vs = pv.add_subparsers(dest="action", required=True)
    vs.add_parser("list", help="List my VMs with live CPU/RAM/Disk usage & SSH entry")
    vi = vs.add_parser("info", help="Get VM detail and NAT mappings")
    vi.add_argument("vm_id", type=int)
    vc = vs.add_parser("create", help="Create a new Ubuntu 24.04 VM")
    vc.add_argument("name", help="Hostname (2-40 chars, alphanumeric + hyphen)")
    vc.add_argument("--cores", type=int, default=2, help="CPU cores 1..8 (default 2)")
    vc.add_argument("--memory-gb", type=int, default=4, help="Memory GB 1..16 (default 4)")
    vc.add_argument("--disk-gb", type=int, default=60, help="Disk GB 32..200 (default 60)")
    vc.add_argument("--os", default="ubuntu-24.04", help="OS template code (default ubuntu-24.04)")
    vc.add_argument("--password", default=None, help="Strong root password (omit to auto-generate)")
    vc.add_argument("--wait", action="store_true", help="Wait for async clone/boot job to finish")
    vj = vs.add_parser("job", help="Check async create/reinstall job status")
    vj.add_argument("job_id", type=int)
    vp = vs.add_parser("power", help="Power control: start|stop|shutdown|reboot")
    vp.add_argument("vm_id", type=int)
    vp.add_argument("power_action", choices=["start", "stop", "shutdown", "reboot"])
    vrp = vs.add_parser("reset-pwd", help="Reset VM root password live via Guest Agent")
    vrp.add_argument("vm_id", type=int)
    vrp.add_argument("--password", default=None, help="New strong password (omit to auto-generate)")
    vri = vs.add_parser("reinstall", help="Reinstall OS (preserves LAN IP & all NAT mappings)")
    vri.add_argument("vm_id", type=int)
    vri.add_argument("--os", default=None, help="Target OS template code")
    vri.add_argument("--password", default=None, help="New strong root password (omit to auto-generate)")
    vri.add_argument("--wait", action="store_true", help="Wait for reinstall job to finish")
    vdel = vs.add_parser("delete", help="Delete VM and clean all its OpenWrt NAT rules")
    vdel.add_argument("vm_id", type=int)

    # OpenWrt NAT mappings
    pn = sub.add_parser("nat", help="Manage OpenWrt NAT port mappings for my VMs")
    ns = pn.add_subparsers(dest="action", required=True)
    nl = ns.add_parser("list", help="List NAT mappings of a VM")
    nl.add_argument("vm_id", type=int)
    na = ns.add_parser("add", help="Add a NAT port mapping")
    na.add_argument("vm_id", type=int)
    na.add_argument("name", help="Rule name (e.g. web, api)")
    na.add_argument("lan_port", type=int, help="VM internal port 1..65535")
    na.add_argument("--wan-port", type=int, default=None, help="External WAN port 10000..60000 (omit to auto-allocate)")
    na.add_argument("--proto", default="tcp", help="Protocol: tcp|udp|both (default tcp)")
    nu = ns.add_parser("update", help="Update an existing NAT mapping")
    nu.add_argument("vm_id", type=int)
    nu.add_argument("mapping_id", type=int)
    nu.add_argument("--name", default=None)
    nu.add_argument("--lan-port", type=int, default=None)
    nu.add_argument("--wan-port", type=int, default=None)
    nu.add_argument("--proto", default=None, help="tcp|udp|both")
    nd = ns.add_parser("delete", help="Delete a NAT mapping")
    nd.add_argument("vm_id", type=int)
    nd.add_argument("mapping_id", type=int)

    # Department MySQL / Redis DBaaS
    pd = sub.add_parser("db", help="Manage my MySQL 8.0 / Redis 7 instances")
    ds = pd.add_subparsers(dest="action", required=True)
    ds.add_parser("summary", help="Show quota summary and all my MySQL/Redis instances")
    di = ds.add_parser("info", help="Get DB instance detail & live usage")
    di.add_argument("inst_id", type=int)
    dc = ds.add_parser("create", help="Create a MySQL 8.0 or Redis 7 instance")
    dc.add_argument("engine", choices=["mysql", "redis"])
    dc.add_argument("size", help="Quota size, e.g. 1G, 1.5G (MySQL >=1G) or 256M, 512M (Redis >=256M)")
    dc.add_argument("--name", default=None, help="Optional instance name")
    dc.add_argument("--policy", default="noeviction", help="Redis only: noeviction (default) or allkeys-lru")
    dc.add_argument("--external", action="store_true", help="Allow office-LAN external access immediately (default off)")
    dc.add_argument("--password", default=None, help="Strong password (omit to auto-generate)")
    dext = ds.add_parser("external", help="Toggle office-LAN external access on/off (same host:port)")
    dext.add_argument("inst_id", type=int)
    dext.add_argument("state", choices=["on", "off"])
    dexp = ds.add_parser("expand", help="Expand instance storage/memory online without restart")
    dexp.add_argument("inst_id", type=int)
    dexp.add_argument("size", help="New target quota, e.g. 2G or 512M")
    drp = ds.add_parser("reset-pwd", help="Reset MySQL/Redis password live")
    drp.add_argument("inst_id", type=int)
    drp.add_argument("--password", default=None, help="New strong password (omit to auto-generate)")
    dpw = ds.add_parser("power", help="Container power: start|stop|restart")
    dpw.add_argument("inst_id", type=int)
    dpw.add_argument("power_action", choices=["start", "stop", "restart"])
    ddel = ds.add_parser("delete", help="Delete DB instance, clean NAT & release quota")
    ddel.add_argument("inst_id", type=int)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    url, key = resolve_config(args)

    g = args.group
    if g == "me":
        out_json(api_request(url, key, "GET", "/api/v1/auth/me"))
    elif g == "limits":
        out_json(api_request(url, key, "GET", "/api/v1/limits"))
    elif g == "templates":
        out_json(api_request(url, key, "GET", "/api/v1/os-templates"))

    elif g == "keys":
        if args.action == "list":
            out_json(api_request(url, key, "GET", "/api/v1/api-keys"))

    elif g == "vm":
        a = args.action
        if a == "list":
            out_json(api_request(url, key, "GET", "/api/v1/vms"))
        elif a == "info":
            out_json(api_request(url, key, "GET", f"/api/v1/vms/{args.vm_id}"))
        elif a == "create":
            body = {
                "name": args.name,
                "os_template_code": args.os,
                "cores": args.cores,
                "memory_gb": args.memory_gb,
                "disk_gb": args.disk_gb,
            }
            if args.password:
                body["root_password"] = args.password
            res = api_request(url, key, "POST", "/api/v1/vms", body)
            if args.wait and res.get("job", {}).get("id"):
                res["final_job"] = wait_job(url, key, int(res["job"]["id"]))
            out_json(res)
        elif a == "job":
            out_json(api_request(url, key, "GET", f"/api/v1/jobs/{args.job_id}"))
        elif a == "power":
            out_json(api_request(url, key, "POST", f"/api/v1/vms/{args.vm_id}/power", {"action": args.power_action}))
        elif a == "reset-pwd":
            body = {"new_password": args.password} if args.password else {}
            out_json(api_request(url, key, "POST", f"/api/v1/vms/{args.vm_id}/reset-password", body))
        elif a == "reinstall":
            body = {}
            if args.os:
                body["os_template_code"] = args.os
            if args.password:
                body["root_password"] = args.password
            res = api_request(url, key, "POST", f"/api/v1/vms/{args.vm_id}/reinstall", body)
            if args.wait and res.get("job", {}).get("id"):
                res["final_job"] = wait_job(url, key, int(res["job"]["id"]))
            out_json(res)
        elif a == "delete":
            out_json(api_request(url, key, "DELETE", f"/api/v1/vms/{args.vm_id}"))

    elif g == "nat":
        a = args.action
        if a == "list":
            out_json(api_request(url, key, "GET", f"/api/v1/vms/{args.vm_id}/nat-mappings"))
        elif a == "add":
            body = {"name": args.name, "protocol": norm_proto(args.proto), "lan_port": args.lan_port}
            if args.wan_port is not None:
                body["wan_port"] = args.wan_port
            out_json(api_request(url, key, "POST", f"/api/v1/vms/{args.vm_id}/nat-mappings", body))
        elif a == "update":
            body = {}
            if args.name is not None:
                body["name"] = args.name
            if args.lan_port is not None:
                body["lan_port"] = args.lan_port
            if args.wan_port is not None:
                body["wan_port"] = args.wan_port
            if args.proto is not None:
                body["protocol"] = norm_proto(args.proto)
            if not body:
                raise SystemExit("Please provide at least one field to update (--name/--lan-port/--wan-port/--proto).")
            out_json(api_request(url, key, "PATCH", f"/api/v1/vms/{args.vm_id}/nat-mappings/{args.mapping_id}", body))
        elif a == "delete":
            out_json(api_request(url, key, "DELETE", f"/api/v1/vms/{args.vm_id}/nat-mappings/{args.mapping_id}"))

    elif g == "db":
        a = args.action
        if a == "summary":
            out_json(api_request(url, key, "GET", "/api/v1/db/summary"))
        elif a == "info":
            out_json(api_request(url, key, "GET", f"/api/v1/db/instances/{args.inst_id}"))
        elif a == "create":
            qmb = parse_size_mb(args.size, args.engine)
            body = {"engine": args.engine, "quota_mb": qmb, "allow_external": bool(args.external)}
            if args.name:
                body["name"] = args.name
            if args.engine == "redis":
                body["redis_policy"] = norm_redis_policy(args.policy)
            if args.password:
                body["password"] = args.password
            out_json(api_request(url, key, "POST", "/api/v1/db/instances", body))
        elif a == "external":
            out_json(api_request(url, key, "POST", f"/api/v1/db/instances/{args.inst_id}/external-access", {"allow_external": args.state == "on"}))
        elif a == "expand":
            qmb = parse_size_mb(args.size, "auto")
            out_json(api_request(url, key, "POST", f"/api/v1/db/instances/{args.inst_id}/expand", {"quota_mb": qmb}))
        elif a == "reset-pwd":
            body = {"new_password": args.password} if args.password else {}
            out_json(api_request(url, key, "POST", f"/api/v1/db/instances/{args.inst_id}/reset-password", body))
        elif a == "power":
            out_json(api_request(url, key, "POST", f"/api/v1/db/instances/{args.inst_id}/power", {"action": args.power_action}))
        elif a == "delete":
            out_json(api_request(url, key, "DELETE", f"/api/v1/db/instances/{args.inst_id}"))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
