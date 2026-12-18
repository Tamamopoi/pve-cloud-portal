import ipaddress
import json
import logging
import re
import shlex
import threading
import time
from typing import Any

import paramiko

from app.config import get_settings

logger = logging.getLogger("pve_portal.openwrt")


class OpenWrtError(RuntimeError):
    pass


MANAGED_SECTION_RE = re.compile(r"^pve_(?:nat|db)_[0-9]+$")


class OpenWrtClient:
    """Thread-safe Paramiko SSH client managing named UCI DNAT redirect rules on OpenWrt LAN."""

    def __init__(self):
        self.settings = get_settings()
        self._lock = threading.Lock()
        self._wan_ip_lock = threading.Lock()
        self._cached_wan_ip: str = ""
        self._cached_wan_ip_at: float = 0.0
        self._last_probe_fail_at: float = 0.0
        self._wan_refreshing: bool = False

    def _run_ssh(self, cmd: str, timeout: float = 15.0) -> str:
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname=self.settings.openwrt_host,
                port=self.settings.openwrt_port,
                username=self.settings.openwrt_user,
                password=self.settings.openwrt_password,
                timeout=timeout,
                look_for_keys=False,
                allow_agent=False,
            )
            _stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
            exit_status = stdout.channel.recv_exit_status()
            out = stdout.read().decode("utf-8", errors="replace")
            err = stderr.read().decode("utf-8", errors="replace")
            if exit_status != 0:
                raise OpenWrtError(f"OpenWrt command failed ({exit_status}): {err or out}")
            return out
        except OpenWrtError:
            raise
        except Exception as exc:
            raise OpenWrtError(f"OpenWrt SSH error: {exc}") from exc
        finally:
            client.close()

    @staticmethod
    def _parse_port_spec(val: str) -> set[int]:
        ports: set[int] = set()
        for token in re.split(r"[\s,]+", val.strip()):
            if not token:
                continue
            if "-" in token:
                parts = token.split("-", 1)
                if parts[0].isdigit() and parts[1].isdigit():
                    start, end = int(parts[0]), int(parts[1])
                    if 1 <= start <= end <= 65535 and (end - start) <= 10000:
                        ports.update(range(start, end + 1))
            elif token.isdigit():
                ports.add(int(token))
        return ports

    def list_all_redirects(self) -> list[dict[str, Any]]:
        with self._lock:
            out = self._run_ssh("uci show firewall")
        sections: dict[str, dict[str, Any]] = {}
        redirect_keys: set[str] = set()
        for line in out.splitlines():
            line = line.strip()
            if not line or "=" not in line:
                continue
            lhs, rhs = line.split("=", 1)
            rhs = rhs.strip().strip("'\"")
            parts = lhs.split(".")
            if len(parts) == 2 and parts[0] == "firewall" and rhs == "redirect":
                redirect_keys.add(parts[1])
                sections.setdefault(parts[1], {"section": parts[1]})
            elif len(parts) == 3 and parts[0] == "firewall":
                sec, opt = parts[1], parts[2]
                sections.setdefault(sec, {"section": sec})[opt] = rhs
        return [sections[k] for k in sorted(redirect_keys) if k in sections]

    def list_used_wan_ports(self, exclude_section: str | None = None) -> set[int]:
        used: set[int] = {22, 53, 80, 443, 2222}
        for redir in self.list_all_redirects():
            if exclude_section and redir.get("section") == exclude_section:
                continue
            if redir.get("enabled") == "0":
                continue
            if redir.get("src") == "wan" and "src_dport" in redir:
                used.update(self._parse_port_spec(str(redir["src_dport"])))
        return used

    def upsert_redirect(
        self,
        *,
        uci_section: str,
        name: str,
        protocol: str,
        wan_port: int,
        lan_ip: str,
        lan_port: int,
        allow_external: bool = True,
    ) -> None:
        if not MANAGED_SECTION_RE.match(uci_section):
            raise OpenWrtError(f"Refusing to modify non-managed UCI section: {uci_section}")
        if not (self.settings.nat_port_min <= wan_port <= self.settings.nat_port_max):
            raise OpenWrtError(f"WAN port {wan_port} out of allowed range")
        if protocol not in {"tcp", "udp", "tcp udp"}:
            raise OpenWrtError(f"Invalid protocol: {protocol}")

        safe_name = re.sub(r"[^a-zA-Z0-9_\-. ]", "_", name)[:48]
        src_ip_cmd = (
            f"(uci -q delete firewall.{uci_section}.src_ip || true)"
            if allow_external
            else f"uci set firewall.{uci_section}.src_ip='127.0.0.1'"
        )
        cmds = [
            f"uci set firewall.{uci_section}=redirect",
            f"uci set firewall.{uci_section}.name={shlex.quote(safe_name)}",
            f"uci set firewall.{uci_section}.src='wan'",
            src_ip_cmd,
            f"uci set firewall.{uci_section}.src_dport='{wan_port}'",
            f"uci set firewall.{uci_section}.dest='lan'",
            f"uci set firewall.{uci_section}.dest_ip={shlex.quote(lan_ip)}",
            f"uci set firewall.{uci_section}.dest_port='{lan_port}'",
            f"uci set firewall.{uci_section}.proto={shlex.quote(protocol)}",
            f"uci set firewall.{uci_section}.target='DNAT'",
            f"uci set firewall.{uci_section}.reflection='1'",
            "uci commit firewall",
            "/etc/init.d/firewall reload",
        ]
        with self._lock:
            self._run_ssh(" && ".join(cmds))

    def delete_redirects(self, uci_sections: list[str]) -> None:
        valid = [s for s in uci_sections if s and MANAGED_SECTION_RE.match(s)]
        if not valid:
            return
        cmds = [f"uci -q delete firewall.{s} || true" for s in valid]
        cmds.append("uci commit firewall && /etc/init.d/firewall reload")
        with self._lock:
            self._run_ssh("; ".join(cmds))


    @staticmethod
    def _parse_valid_ipv4(raw: str) -> str | None:
        token = raw.strip().strip("'\"").split()[0] if raw and raw.strip() else ""
        if not token:
            return None
        if "/" in token:
            token = token.split("/", 1)[0]
        try:
            addr = ipaddress.IPv4Address(token)
        except ValueError:
            return None
        if addr.is_loopback or addr.is_unspecified:
            return None
        return str(addr)

    def detect_wan_ip(self, timeout: float = 5.0) -> str | None:
        """Query live WAN IPv4 from OpenWrt over LAN SSH (works for both static and DHCP WAN)."""
        if not self.settings.openwrt_password:
            return None
        cmd = (
            "ubus call network.interface.wan status 2>/dev/null || true; "
            "printf '\\n===UCI===\\n'; "
            "uci -q get network.wan.ipaddr 2>/dev/null || true"
        )
        out = self._run_ssh(cmd, timeout=timeout)
        ubus_part, _, uci_part = out.partition("===UCI===")
        ubus_text = ubus_part.strip()
        if ubus_text:
            try:
                data = json.loads(ubus_text)
                for item in data.get("ipv4-address") or []:
                    addr = self._parse_valid_ipv4(str(item.get("address", "")))
                    if addr:
                        return addr
            except Exception:
                pass
        for line in uci_part.splitlines():
            addr = self._parse_valid_ipv4(line)
            if addr:
                return addr
        return None

    def _refresh_wan_ip_sync(self, timeout: float = 5.0) -> str:
        detected: str | None = None
        err: Exception | None = None
        try:
            detected = self.detect_wan_ip(timeout=timeout)
        except Exception as exc:
            err = exc

        now = time.monotonic()
        with self._wan_ip_lock:
            try:
                if detected:
                    if detected != self._cached_wan_ip:
                        logger.info(
                            "Auto-detected OpenWrt WAN IP: %s (previous: %s)",
                            detected,
                            self._cached_wan_ip or "none",
                        )
                    self._cached_wan_ip = detected
                    self._cached_wan_ip_at = now
                    self._last_probe_fail_at = 0.0
                else:
                    self._last_probe_fail_at = now
                    if err:
                        logger.warning("Failed to auto-detect OpenWrt WAN IP: %s", err)
                    elif self.settings.openwrt_password:
                        logger.warning("OpenWrt WAN interface returned no valid IPv4 address")
                return self._cached_wan_ip
            finally:
                self._wan_refreshing = False

    def get_effective_wan_ip(self, force_refresh: bool = False) -> str:
        """Return configured OPENWRT_WAN_IP or auto-detect live WAN IP from OpenWrt with TTL caching."""
        configured = self.settings.openwrt_wan_ip.strip()
        if configured and configured.lower() != "auto":
            return configured

        ttl = max(5, int(self.settings.openwrt_wan_ip_cache_ttl or 60))
        now = time.monotonic()
        run_sync = False
        spawn_bg = False

        with self._wan_ip_lock:
            if force_refresh:
                if not self._wan_refreshing:
                    self._wan_refreshing = True
                    run_sync = True
                else:
                    return self._cached_wan_ip
            elif self._cached_wan_ip:
                if (now - self._cached_wan_ip_at) < ttl:
                    return self._cached_wan_ip
                if not self._wan_refreshing and (now - self._last_probe_fail_at) >= 10.0:
                    self._wan_refreshing = True
                    spawn_bg = True
                cached_snapshot = self._cached_wan_ip
            else:
                if self._wan_refreshing or (now - self._last_probe_fail_at) < 10.0:
                    return ""
                self._wan_refreshing = True
                run_sync = True

        if spawn_bg:
            threading.Thread(target=self._refresh_wan_ip_sync, daemon=True, name="openwrt-wan-refresh").start()
            return cached_snapshot
        if run_sync:
            return self._refresh_wan_ip_sync(timeout=4.0)
        return self._cached_wan_ip

    def get_effective_portal_url(self) -> str:
        """Return configured PORTAL_PUBLIC_URL or auto-derive http://<effective_wan_ip>."""
        configured = self.settings.portal_public_url.strip()
        if configured and configured.lower() != "auto":
            return configured.rstrip("/")
        wan_ip = self.get_effective_wan_ip()
        return f"http://{wan_ip}" if wan_ip else ""

    def get_effective_cors_origins(self) -> list[str]:
        explicit = self.settings.explicit_cors_origins()
        if explicit:
            return explicit
        portal_url = self.get_effective_portal_url()
        return [portal_url] if portal_url else []


openwrt_client = OpenWrtClient()


def get_effective_wan_ip(force_refresh: bool = False) -> str:
    return openwrt_client.get_effective_wan_ip(force_refresh=force_refresh)


def get_effective_portal_url() -> str:
    return openwrt_client.get_effective_portal_url()


def get_effective_cors_origins() -> list[str]:
    return openwrt_client.get_effective_cors_origins()
