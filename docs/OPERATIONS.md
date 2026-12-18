# 日常运维、备份容灾与安全手册

## 1. 服务拓扑与关键路径

| 组件 | 宿主机 / IP | 关键路径与服务 |
| :--- | :--- | :--- |
| **OpenWrt NAT 网关** | `VM 204` (`192.168.100.1`) | `/etc/config/network`、`/etc/config/firewall`（仅 LAN SSH 可管理） |
| **Portal Web & API** | `VM 203` (`192.168.100.2`) | 代码 `/opt/pve-portal`、配置 `/etc/pve-portal/.env`、数据库 `/var/lib/pve-portal/portal.db`、服务 `pve-portal.service` + `nginx.service` |
| **部门 DBaaS 宿主机** | `VM 205` (`192.168.100.3`) | 数据盘 `/data/dbaas`（XFS `prjquota`）、备份盘 `/backup/dbaas`（物理跨盘）、脚本 `/usr/local/bin/dbaas-agent.py` & `/usr/local/bin/dbaas-backup.sh`、定时任务 `dbaas-backup.timer` |
| **Portal 配置与凭证** | `VM 203` (`192.168.100.2`) | `/etc/pve-portal/.env`（`chmod 640`，仅 `root`/`pve-portal` 可读；若曾使用备选 `quickstart-pve.sh` 部署则宿主机另存 `/root/.pve-portal-secrets/`） |

---

## 2. 数据库自动备份与异机同步配置

### 默认行为
- `VM 205` 上由 `dbaas-backup.timer` 在每天 **03:00** 与 **15:00**（`Asia/Shanghai`）自动执行：
  - MySQL：`mysqldump --all-databases --single-transaction --routines --triggers --events --quick | gzip`
  - Redis：`BGSAVE` 后打包 `dump.rdb.gz`
- 归档至独立物理盘 `/backup/dbaas/snapshots/<YYYYMMDD_HHMMSS>/<工号>/`，自动保留 **7 天**。
- 管理员可在 Web「管理后台 → 数据库 & 备份」实时查看最近备份状态、磁盘水位，或点击「立即手动备份」。

### 启用异机备份（推送到其他服务器）
当目标备份服务器就位后，在 `VM 205` 上编辑 `/etc/dbaas-backup/remote.env`（参考 [deploy/dbaas/remote.env.example](../deploy/dbaas/remote.env.example)）：

1. **推送到其他 Linux 服务器（`rsync_ssh`，推荐）**：
   ```bash
   ssh-keygen -t ed25519 -N "" -f /etc/dbaas-backup/backup_id_ed25519
   # 将 /etc/dbaas-backup/backup_id_ed25519.pub 追加到目标备份机 ~/.ssh/authorized_keys
   # 修改 /etc/dbaas-backup/remote.env:
   #   REMOTE_MODE="rsync_ssh"
   #   REMOTE_SSH_KEY="/etc/dbaas-backup/backup_id_ed25519"
   #   REMOTE_RSYNC_TARGET="backup@<目标IP>:/data/pve-dbaas-backup"
   ```
2. **推送到 NAS / SMB / NFS 共享目录（`mount`）**：挂载后设置 `REMOTE_MODE="mount"` 与 `REMOTE_MOUNT_DIR`。
3. **推送到 MinIO / S3（`rclone`）**：配置 `rclone config` 后设置 `REMOTE_MODE="rclone"` 与 `REMOTE_RCLONE_TARGET`。

手动测试同步：`systemctl start dbaas-backup.service`（或后台点「立即手动备份」）。
手动恢复步骤详见 [deploy/dbaas/RESTORE_README.md](../deploy/dbaas/RESTORE_README.md)。

---

## 3. OpenWrt 外部访问隔离机制说明

- **OpenWrt WAN IP 自动探测与入口地址自适应**：
  - 当 `/etc/pve-portal/.env` 中 `OPENWRT_WAN_IP` 设为 `auto`（或留空）时，Portal 后端会经由 `vmbr1`（`192.168.100.1`）自动查询 OpenWrt `wan` 接口的实时 IPv4（兼容静态 IP 与 DHCP，默认缓存 60 秒并在后台无感刷新）；
  - `PORTAL_PUBLIC_URL` 留空时自动派生为 `http://<当前生效的 WAN IP>`，CORS 白名单同步动态跟随，因此后续迁移或变更 OpenWrt WAN IP 时无需修改 Portal `.env` 或重启服务；
  - 若需使用公司域名、HTTPS 反向代理或自定义外网 VIP，可在 `/etc/pve-portal/.env` 中显式填写 `OPENWRT_WAN_IP` / `PORTAL_PUBLIC_URL` / `CORS_ALLOWED_ORIGINS` 覆盖默认行为。
- **管理口隔离**：OpenWrt WAN 侧 `input=DROP`，所有 `src=wan` 管理放行规则禁用，`uhttpd`/`dropbear`/`dnsmasq` 仅绑定 LAN（`192.168.100.1`）。
- **数据库默认「仅内网可连」实现原理**：
  - 每条数据库 OpenWrt 规则（`firewall.pve_db_<id>`）均启用 `reflection='1'`，使 `vmbr1` 内的员工虚拟机可以通过统一地址 `<OpenWrt_WAN_IP>:<端口>` 经 `dstnat_lan` + `srcnat_lan` 回环直达 `192.168.100.3:<端口>`；
  - 当外部访问开关处于**关闭（默认）**时，平台自动在规则写入 `src_ip='127.0.0.1'`——该限制仅作用于 `dstnat_wan`（拦截全部 `vmbr0` 外部流量与安全扫描），不影响 `dstnat_lan` 内部回环；
  - 当员工打开「允许办公网外部访问」时，平台移除 `src_ip` 限制，办公网客户端即刻可连，地址与端口全程不变。

---

## 4. 强密码安全策略与受管密码加密

- **平台规则**：长度 `≥ 8` 位，包含大写字母、小写字母、数字、特殊符号中的至少 `3` 种，不含空格/中文。
- **受管密码落盘与传输加密**：
  - 平台创建/重装/重置的 VM root 密码与 DB 实例密码均通过 `SECRET_ENCRYPTION_KEY` 派生密钥经 AES-256-GCM 加密写入 SQLite；员工本人与管理员在 Web 端按需查看时再通过一次性 X25519 + ChaCha20-Poly1305 端到端加密传输（禁止个人 API Key 读取）并记录审计日志。
  - **备份提示**：备份 `/var/lib/pve-portal/portal.db` 时务必同步妥善备份 `/etc/pve-portal/.env` 中的 `SECRET_ENCRYPTION_KEY`；若更换该密钥，此前加密保存的存量密码将无法解密（需重新重置密码覆盖）。
- **Ubuntu 系统层加固**：
  - 模板与所有新创建/重装的 Ubuntu 虚拟机均自动配置 `libpam-pwquality`（`/etc/security/pwquality.conf`：`minlen=8`、`minclass=3`、`enforce_for_root`、`retry=3`），通过 `passwd` 修改弱密码会被 PAM 直接拒绝。
  - 若需为部署前已存在的老 Ubuntu 虚拟机补装该策略，可在对应虚拟机执行：
    ```bash
    apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y libpam-pwquality
    printf "minlen = 8\nminclass = 3\nenforce_for_root\nretry = 3\n" > /etc/security/pwquality.conf
    grep -q enforce_for_root /etc/pam.d/common-password || sed -i 's/\(pam_pwquality\.so.*\)/\1 enforce_for_root/' /etc/pam.d/common-password
    ```

---

## 5. 常用排障命令

```bash
# 查看 Portal API 实时日志（在 VM 203）
journalctl -u pve-portal -f

# 查看数据库容器与 XFS 硬配额实时占用（在 VM 205）
docker ps --filter "label=dbaas.managed=true"
xfs_quota -x -c "report -pbh" /data/dbaas

# 查看定时备份触发计划与最近一次结果（在 VM 205）
systemctl list-timers dbaas-backup.timer
cat /backup/dbaas/latest_status.json

# 查看 OpenWrt 实时防火墙 DNAT 规则（在 VM 203 上通过内部隔离网桥直连 OpenWrt，无需登录 PVE 宿主机）
ssh root@192.168.100.1 "nft list ruleset" | grep -E 'dstnat_|srcnat_' -A 15
```
