"""Runnable Python SDK example for Company OA Service Account (服务号) integration."""

import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.parse
import urllib.request


class PvePortalOaBotClient:
    """OA 服务号客户端：统一使用路径签名接口 /api/oa/v1/employees/{employee_id}/*（工号参与 HMAC 签名）。"""

    def __init__(self, base_url: str, bearer_token: str, hmac_secret: str):
        self.base_url = base_url.rstrip("/")
        self.bearer_token = bearer_token
        self.hmac_secret = hmac_secret

    @staticmethod
    def _emp_prefix(employee_id: str) -> str:
        return f"/api/oa/v1/employees/{urllib.parse.quote(employee_id.strip(), safe='')}"

    def request(self, method: str, path: str, body: dict | None = None) -> dict | list:
        raw_body = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8") if body is not None else b""
        ts = str(int(time.time()))
        nonce = secrets.token_hex(12)
        body_hash = hashlib.sha256(raw_body).hexdigest()
        canonical = f"{method.upper()}\n{path}\n{ts}\n{nonce}\n{body_hash}"
        sig = hmac.new(self.hmac_secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()

        headers = {
            "Authorization": f"Bearer {self.bearer_token}",
            "X-Timestamp": ts,
            "X-Nonce": nonce,
            "X-Signature": sig,
            "Content-Type": "application/json",
        }

        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=raw_body if body is not None else None,
            headers=headers,
            method=method.upper(),
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))

    # --- 服务号高频动作（均基于路径签名工号 employee_id） ---

    def auto_register(self, employee_id: str, display_name: str = "", email: str = "", reset_if_exists: bool = False) -> dict:
        """用员工工号自动注册账号，并返回随机初始密码（幂等）。"""
        return self.request(
            "POST",
            f"{self._emp_prefix(employee_id)}/register",
            {
                "display_name": display_name or None,
                "email": email or None,
                "reset_if_exists": reset_if_exists,
            },
        )

    def create_sso_login_url(self, employee_id: str, display_name: str = "", auto_register: bool = True) -> dict:
        """签发一次性免密 Web 控制台跳转链接（支持未注册时自动注册）。"""
        return self.request(
            "POST",
            f"{self._emp_prefix(employee_id)}/sso-login",
            {"auto_register": auto_register, "display_name": display_name or None},
        )

    def list_my_vms(self, employee_id: str) -> list:
        """查询该员工名下的全部虚拟机及实时状态、SSH 入口与 NAT 映射。"""
        return self.request("GET", f"{self._emp_prefix(employee_id)}/vms")

    def create_my_vm(
        self,
        employee_id: str,
        name: str,
        cores: int = 2,
        memory_gb: int = 4,
        disk_gb: int = 60,
        root_password: str | None = None,
    ) -> dict:
        """为该员工新建 Ubuntu 24.04 虚拟机（不传 root_password 时自动生成随机密码并返回）。"""
        payload = {
            "name": name,
            "os_template_code": "ubuntu-24.04",
            "cores": cores,
            "memory_gb": memory_gb,
            "disk_gb": disk_gb,
        }
        if root_password:
            payload["root_password"] = root_password
        return self.request("POST", f"{self._emp_prefix(employee_id)}/vms", payload)

    def reset_my_vm_root_password(self, employee_id: str, vm_id: int, new_password: str | None = None) -> dict:
        """重置该员工名下虚拟机的 root 密码（不传 new_password 时自动生成随机密码并返回）。"""
        body = {"new_password": new_password} if new_password else {}
        return self.request("POST", f"{self._emp_prefix(employee_id)}/vms/{vm_id}/reset-password", body)

    def add_my_nat_mapping(self, employee_id: str, vm_id: int, name: str, lan_port: int, wan_port: int | None = None, protocol: str = "tcp") -> dict:
        """为该员工虚拟机新增 OpenWrt NAT 端口映射。"""
        return self.request(
            "POST",
            f"{self._emp_prefix(employee_id)}/vms/{vm_id}/nat-mappings",
            {"name": name, "protocol": protocol, "wan_port": wan_port, "lan_port": lan_port},
        )

    def delete_my_vm(self, employee_id: str, vm_id: int) -> dict:
        """删除该员工虚拟机并自动清理 OpenWrt 关联的全部 NAT 映射。"""
        return self.request("DELETE", f"{self._emp_prefix(employee_id)}/vms/{vm_id}")

    # --- 部门 MySQL / Redis 自助接口 ---

    def get_my_db_summary(self, employee_id: str) -> dict:
        """查询该员工的数据库配额汇总与全部 MySQL/Redis 实例。"""
        return self.request("GET", f"{self._emp_prefix(employee_id)}/db/summary")

    def create_my_db(
        self,
        employee_id: str,
        engine: str,
        quota_mb: int,
        name: str | None = None,
        redis_policy: str = "noeviction",
        allow_external: bool = False,
        password: str | None = None,
    ) -> dict:
        """创建 MySQL 8.0 或 Redis 7 实例（默认仅平台内虚拟机可连，密码留空自动生成强密码）。"""
        payload: dict = {
            "engine": engine,
            "quota_mb": quota_mb,
            "allow_external": allow_external,
            "auto_register": True,
        }
        if name:
            payload["name"] = name
        if engine == "redis":
            payload["redis_policy"] = redis_policy
        if password:
            payload["password"] = password
        return self.request("POST", f"{self._emp_prefix(employee_id)}/db/instances", payload)

    def set_my_db_external_access(self, employee_id: str, inst_id: int, allow_external: bool) -> dict:
        """一键开启或关闭数据库实例的办公网外部访问（连接地址不变）。"""
        return self.request(
            "POST",
            f"{self._emp_prefix(employee_id)}/db/instances/{inst_id}/external-access",
            {"allow_external": allow_external},
        )

    def expand_my_db(self, employee_id: str, inst_id: int, quota_mb: int) -> dict:
        """在线秒级扩容 MySQL 磁盘配额或 Redis 内存上限。"""
        return self.request(
            "POST",
            f"{self._emp_prefix(employee_id)}/db/instances/{inst_id}/expand",
            {"quota_mb": quota_mb},
        )

    def delete_my_db(self, employee_id: str, inst_id: int) -> dict:
        """删除数据库实例、清理 OpenWrt 规则并立即释放空间配额。"""
        return self.request("DELETE", f"{self._emp_prefix(employee_id)}/db/instances/{inst_id}")


if __name__ == "__main__":
    bot = PvePortalOaBotClient(
        base_url=os.environ.get("PORTAL_URL", "http://10.0.0.20"),
        bearer_token=os.environ["OA_BEARER_TOKEN"],
        hmac_secret=os.environ["OA_HMAC_SECRET"],
    )
    print("Employee VMs:", bot.list_my_vms(os.environ.get("TEST_EMP_ID", "EMP001")))
