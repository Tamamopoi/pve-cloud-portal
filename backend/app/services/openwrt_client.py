import re
import shlex
import threading
from typing import Any

import paramiko

from app.config import get_settings


class OpenWrtError(RuntimeError):
    pass


MANAGED_SECTION_RE = re.compile(r"^pve_(?:nat|db)_[0-9]+$")


class OpenWrtClient:
    """Thread-safe Paramiko SSH client managing named UCI DNAT redirect rules on OpenWrt LAN."""

    def __init__(self):
        self.settings = get_settings()
        self._lock = threading.Lock()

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


openwrt_client = OpenWrtClient()
