import asyncio
import time
import urllib.parse
from typing import Any, Callable

import httpx

from app.config import get_settings


class PveError(RuntimeError):
    pass


class PveClient:
    def __init__(self):
        self.settings = get_settings()
        self._ticket: str | None = None
        self._csrf: str | None = None
        self._ticket_expires_at: float = 0.0
        self._ticket_lock = asyncio.Lock()

    @property
    def base_url(self) -> str:
        return f"{self.settings.pve_host.rstrip('/')}/api2/json"

    @property
    def ws_base_url(self) -> str:
        host = self.settings.pve_host.rstrip("/")
        if host.startswith("https://"):
            return "wss://" + host[len("https://"):] + "/api2/json"
        if host.startswith("http://"):
            return "ws://" + host[len("http://"):] + "/api2/json"
        return f"wss://{host}/api2/json"

    @property
    def node(self) -> str:
        return self.settings.pve_node

    def _token_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"PVEAPIToken={self.settings.pve_token_id}={self.settings.pve_token_secret}"
        }

    def _client(self, timeout: float = 30.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(verify=self.settings.pve_verify_ssl, timeout=timeout)

    async def get_auth_ticket(self) -> tuple[str, str]:
        """Obtain and cache a PVEAuthCookie + CSRFPreventionToken for console WebSocket auth."""
        async with self._ticket_lock:
            if self._ticket and self._csrf and time.time() < self._ticket_expires_at:
                return self._ticket, self._csrf
            async with self._client() as client:
                resp = await client.post(
                    f"{self.base_url}/access/ticket",
                    data={
                        "username": self.settings.pve_api_user,
                        "password": self.settings.pve_api_password,
                    },
                )
                if resp.status_code >= 400:
                    raise PveError(f"PVE ticket auth failed ({resp.status_code}): {resp.text}")
                data = resp.json()["data"]
                self._ticket = data["ticket"]
                self._csrf = data["CSRFPreventionToken"]
                # PVE tickets are valid for 2 hours; refresh after 90 minutes
                self._ticket_expires_at = time.time() + 5400
                return self._ticket, self._csrf

    async def request(
        self,
        method: str,
        path: str,
        *,
        data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        use_ticket: bool = False,
        timeout: float = 30.0,
    ) -> Any:
        url = f"{self.base_url}{path}"
        headers: dict[str, str] = {}
        if use_ticket:
            ticket, csrf = await self.get_auth_ticket()
            headers["Cookie"] = f"PVEAuthCookie={ticket}"
            if method.upper() != "GET":
                headers["CSRFPreventionToken"] = csrf
        else:
            headers.update(self._token_headers())

        async with self._client(timeout=timeout) as client:
            resp = await client.request(method, url, data=data, params=params, headers=headers)
            if resp.status_code >= 400:
                raise PveError(f"PVE API {method} {path} failed ({resp.status_code}): {resp.text}")
            payload = resp.json()
            return payload.get("data")

    async def wait_task(
        self,
        upid: str,
        *,
        timeout: float = 600.0,
        poll_interval: float = 1.5,
        on_poll: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        encoded = urllib.parse.quote(upid, safe="")
        deadline = time.time() + timeout
        while time.time() < deadline:
            status = await self.request("GET", f"/nodes/{self.node}/tasks/{encoded}/status")
            if on_poll:
                on_poll()
            if status.get("status") == "stopped":
                exitstatus = status.get("exitstatus")
                if exitstatus != "OK":
                    raise PveError(f"PVE task {upid} failed: {exitstatus}")
                return status
            await asyncio.sleep(poll_interval)
        raise PveError(f"PVE task {upid} timed out after {timeout}s")

    async def list_existing_vmids(self) -> set[int]:
        resources = await self.request("GET", "/cluster/resources", params={"type": "vm"})
        return {int(r["vmid"]) for r in (resources or []) if "vmid" in r}

    async def clone_vm(self, template_vmid: int, newid: int, name: str, storage: str) -> str:
        upid = await self.request(
            "POST",
            f"/nodes/{self.node}/qemu/{template_vmid}/clone",
            data={
                "newid": newid,
                "name": name,
                "full": 1,
                "storage": storage,
            },
            timeout=60.0,
        )
        return str(upid)

    async def update_config(self, vmid: int, **kwargs: Any) -> None:
        clean = {k: v for k, v in kwargs.items() if v is not None}
        await self.request("PUT", f"/nodes/{self.node}/qemu/{vmid}/config", data=clean, timeout=60.0)

    async def resize_disk(self, vmid: int, disk: str, size_gb: int) -> None:
        await self.request(
            "PUT",
            f"/nodes/{self.node}/qemu/{vmid}/resize",
            data={"disk": disk, "size": f"{size_gb}G"},
            timeout=60.0,
        )

    async def get_vm_config(self, vmid: int) -> dict[str, Any]:
        return await self.request("GET", f"/nodes/{self.node}/qemu/{vmid}/config") or {}

    async def get_vm_status(self, vmid: int) -> dict[str, Any]:
        return await self.request("GET", f"/nodes/{self.node}/qemu/{vmid}/status/current") or {}

    async def configure_vm_ip_mac_filter(self, vmid: int, lan_ip: str) -> None:
        """Enable PVE NIC-level IP/MAC anti-spoofing filter (policy ACCEPT + macfilter + ipfilter + ipfilter-net0)."""
        await self.request(
            "PUT",
            f"/nodes/{self.node}/qemu/{vmid}/firewall/options",
            data={
                "enable": 1,
                "macfilter": 1,
                "ipfilter": 1,
                "policy_in": "ACCEPT",
                "policy_out": "ACCEPT",
            },
            timeout=20.0,
        )
        ipsets = await self.request("GET", f"/nodes/{self.node}/qemu/{vmid}/firewall/ipset", timeout=15.0) or []
        names = {item.get("name") for item in ipsets if isinstance(item, dict)}
        if "ipfilter-net0" not in names:
            await self.request(
                "POST",
                f"/nodes/{self.node}/qemu/{vmid}/firewall/ipset",
                data={"name": "ipfilter-net0", "comment": "Managed by PVE Portal anti-spoofing"},
                timeout=15.0,
            )
        entries = (
            await self.request("GET", f"/nodes/{self.node}/qemu/{vmid}/firewall/ipset/ipfilter-net0", timeout=15.0)
            or []
        )
        existing_cidrs = {e.get("cidr") for e in entries if isinstance(e, dict) and e.get("cidr")}
        for old_cidr in existing_cidrs:
            if old_cidr != lan_ip:
                encoded_cidr = urllib.parse.quote(old_cidr, safe="")
                await self.request(
                    "DELETE",
                    f"/nodes/{self.node}/qemu/{vmid}/firewall/ipset/ipfilter-net0/{encoded_cidr}",
                    timeout=15.0,
                )
        if lan_ip not in existing_cidrs:
            await self.request(
                "POST",
                f"/nodes/{self.node}/qemu/{vmid}/firewall/ipset/ipfilter-net0",
                data={"cidr": lan_ip, "comment": "Assigned static LAN IP"},
                timeout=15.0,
            )

    async def power_action(self, vmid: int, action: str) -> str:
        if action not in {"start", "stop", "shutdown", "reboot"}:
            raise PveError(f"Unsupported power action: {action}")
        upid = await self.request("POST", f"/nodes/{self.node}/qemu/{vmid}/status/{action}", timeout=60.0)
        return str(upid)

    async def delete_vm(self, vmid: int) -> str:
        upid = await self.request(
            "DELETE",
            f"/nodes/{self.node}/qemu/{vmid}",
            params={"purge": 1, "destroy-unreferenced-disks": 1},
            timeout=60.0,
        )
        return str(upid)

    async def agent_ping(self, vmid: int) -> bool:
        try:
            await self.request("POST", f"/nodes/{self.node}/qemu/{vmid}/agent/ping", timeout=6.0)
            return True
        except Exception:
            return False

    async def get_guest_fsinfo(self, vmid: int) -> list[dict[str, Any]]:
        data = await self.request("GET", f"/nodes/{self.node}/qemu/{vmid}/agent/get-fsinfo", timeout=4.0)
        if isinstance(data, dict):
            return data.get("result") or []
        return []

    async def set_guest_password(self, vmid: int, username: str, password: str) -> None:
        await self.request(
            "POST",
            f"/nodes/{self.node}/qemu/{vmid}/agent/set-user-password",
            data={"username": username, "password": password},
            timeout=15.0,
        )

    async def guest_exec_shell(self, vmid: int, script: str, timeout: float = 60.0) -> dict[str, Any]:
        """Execute a bash script inside a running VM via QEMU Guest Agent."""
        resp = await self.request(
            "POST",
            f"/nodes/{self.node}/qemu/{vmid}/agent/exec",
            data={"command": "/bin/bash", "input-data": script},
            timeout=15.0,
        )
        pid = int(resp["pid"])
        deadline = time.time() + timeout
        while time.time() < deadline:
            st = await self.request(
                "GET",
                f"/nodes/{self.node}/qemu/{vmid}/agent/exec-status",
                params={"pid": pid},
                timeout=10.0,
            )
            if st and st.get("exited"):
                return st
            await asyncio.sleep(1.0)
        raise PveError(f"QGA exec timed out on VM {vmid} (pid={pid})")

    async def create_vnc_proxy(self, vmid: int) -> dict[str, Any]:
        data = await self.request(
            "POST",
            f"/nodes/{self.node}/qemu/{vmid}/vncproxy",
            data={"websocket": 1},
            use_ticket=True,
        )
        pve_ticket, _ = await self.get_auth_ticket()
        data["_pve_auth_cookie"] = pve_ticket
        return data

    async def create_term_proxy(self, vmid: int) -> dict[str, Any]:
        data = await self.request(
            "POST",
            f"/nodes/{self.node}/qemu/{vmid}/termproxy",
            data={"serial": "serial0"},
            use_ticket=True,
        )
        pve_ticket, _ = await self.get_auth_ticket()
        data["_pve_auth_cookie"] = pve_ticket
        return data

    def build_vnc_ws_url(self, vmid: int, port: int | str, vnc_ticket: str) -> str:
        encoded = urllib.parse.quote(vnc_ticket, safe="")
        return f"{self.ws_base_url}/nodes/{self.node}/qemu/{vmid}/vncwebsocket?port={port}&vncticket={encoded}"


pve_client = PveClient()
