---
name: pve-deploy
description: 用于 AI Agent Harness 客户端（Antigravity / Claude Code / Cursor / Codex 等）在获得目标 Proxmox VE（PVE）宿主机 root SSH 权限后，端到端一键部署本「PVE 自助云主机 + OpenWrt NAT + 部门 MySQL/Redis（DBaaS）」平台。遵循“宿主机零业务污染、全部组件独立建 VM 安装、先只读巡检确认再执行”的安全规范。当用户要求部署、安装、初始化、搭建 PVE 自助云平台，或提供 PVE root SSH 要求协助上线时激活本 Skill。
---

# PVE 自助云平台 · AI 一键部署 Skill（`pve-deploy`）

本 Skill 面向运维/管理员在 **AI Agent Harness 客户端**中使用：当用户提供目标 **Proxmox VE 8/9 宿主机的 `root` SSH 访问权限**与基础网络参数后，AI 严格按照「**只读预检 → 方案确认 → 独立建 VM 部署 → 自动验收 → 交付凭证**」流程完成全套平台上线。

---

## 1. 铁律：安全边界与“宿主机零业务污染”原则

执行任何命令前，必须严格遵守以下 6 条红线：

1. **宿主机零业务污染（VM-First 原则）**：
   - **严禁**在 PVE 宿主机操作系统上安装 FastAPI / Python venv / Node.js / Nginx / Docker / MySQL / Redis，也**严禁**将项目源码常驻解压在 PVE 宿主机 `/opt/` 目录。
   - **所有平台服务必须安装在新建的独立虚拟机中**：`VM 204`（OpenWrt NAT 网关）、`VM 9000`（Ubuntu 24.04 模板）、`VM 203`（Portal Web/API）、`VM 205`（部门 DBaaS，可选）。
   - PVE 宿主机仅用于执行最小化虚拟化编排操作（创建隔离网桥 `vmbr1`、启用集群防火墙、`pveum` 创建专用账号与 Token、`qm` 创建/克隆 VM），且**优先采用免宿主机 `apt install libguestfs-tools` 的纯净 VM 建模板流程**。
2. **绝不触碰存量网络与业务机**：
   - **严禁**修改、重启或中断现有上联公司内网网桥 `vmbr0` 的配置。
   - 预检发现的所有存量 VMID **必须**自动汇总写入 `PROTECTED_VMIDS`（防平台误删/误改任何已有虚拟机）。
3. **先只读巡检，获用户确认后再写操作**：
   - 拿到 SSH 后第一步仅运行只读巡检脚本 [scripts/preflight.sh](scripts/preflight.sh)，**不得在未经用户确认部署方案前创建或修改任何资源**。
4. **全程幂等，禁止破坏已有部署**：
   - 每个阶段开始前先检查目标网桥、VMID、PVE 用户、`/etc/pve-portal/.env` 是否已存在；若存在则复用或询问用户，绝不静默覆盖生产配置或数据库。
5. **强凭证与最小权限**：
   - 所有自动生成的密码须满足 `≥ 14` 位且包含大小写字母、数字、特殊符号；JWT Secret / OA HMAC Secret 至少 32 字节随机十六进制。
   - `pve-portal` 必须以非 root 系统用户 `pve-portal` + systemd 沙箱运行（[deploy/pve-portal.service](../../deploy/pve-portal.service)）；敏感文件严格 `chmod 600/640`。
   - **严禁**将任何真实 IP、密码、Token、私钥写入本地 Git 仓库跟踪文件中。
6. **部署结束清理宿主机临时文件**：
   - 清理 PVE 宿主机 `/tmp/pve-portal-deploy*` 等临时镜像与中转文件，不在宿主机遗留明文密钥碎片。

---

## 2. Phase 0：向用户确认前置条件与输入

开始巡检前，核对并收集以下信息（若用户尚未提供，一次性问清）：

| 类别 | 必填项 | 说明 |
| :--- | :--- | :--- |
| **PVE SSH 访问** | `PVE_HOST_IP`、SSH 端口（默认 `22`）、`root` 认证方式 | 推荐已配置本机免密 SSH 密钥；若为密码登录且环境无交互终端，请引导用户先执行 `ssh-copy-id root@<PVE_HOST_IP>` |
| **1 个空闲内网静态 IP** | `OPENWRT_WAN_IP`、掩码位数 `WAN_PREFIX`、网关 `WAN_GATEWAY`、DNS `WAN_DNS` | 分配给 OpenWrt（`VM 204`）作为平台唯一对外入口；其余组件与员工 VM 全部隐藏在内部网桥 `vmbr1` 后 |
| **可选自定义项** | 是否部署部门 DBaaS（默认 `true`）；是否需调整 VMID（默认 `204 / 9000 / 203 / 205`）与规格 | 存储池名称、宿主机节点名与存量 VMID 会在 Phase 1 自动探测，无需用户手抄 |

同时检查本地工作区是否位于本项目根目录（存在 `backend/`、`frontend/`、`deploy/`、`skills/`）。如果 `frontend/dist/index.html` 尚不存在且本机有 Node.js，可在本地执行 `cd frontend && npm ci && npm run build` 预编译前端（也可在部署 `VM 203` 时在 VM 内编译）。

---

## 3. Phase 1：只读环境预检（绝不修改任何状态）

将本 Skill 目录下的只读巡检脚本通过标准输入送到 PVE 执行（**零文件落地到宿主机**）：

- **Linux / macOS**：
  ```bash
  ssh root@<PVE_HOST_IP> "bash -s -- <OPENWRT_WAN_IP>" < skills/pve-deploy/scripts/preflight.sh
  ```
- **Windows PowerShell**：
  ```powershell
  Get-Content -Raw skills/pve-deploy/scripts/preflight.sh | ssh root@<PVE_HOST_IP> "bash -s -- <OPENWRT_WAN_IP>"
  ```

拿到巡检输出后，逐项核验：
1. **PVE 版本与权限**：确认 `UID=0` 且 `pveversion` 为 PVE 8.x / 9.x。
2. **硬件资源是否充足**：
   - 仅云主机平台（`ENABLE_DBAAS=false`）：宿主机空闲 `≥ 6 核 / 16G 内存 / 100G 磁盘`；
   - 含部门 DBaaS（`ENABLE_DBAAS=true`）：推荐宿主机空闲 `≥ 12 核 / 48G 内存 / 350G 磁盘`（资源较小时自动提议调低 `DBAAS_CORES=4~8`、`DBAAS_MEMORY_MB=16384~32768`）。
3. **存储池规划**：根据 `pvesm status` 自动推荐 `SYSTEM_STORAGE`（优先 SSD 池）、`VM_STORAGE` 与 `BACKUP_STORAGE`（若仅有 1 个 LVM/ZFS/Directory 池则填同一个）。
4. **VMID 冲突与存量保护**：检查 `9000 / 204 / 203 / 205` 是否与 `EXISTING_VMIDS` 冲突（冲突则自动避让改号），并将**所有存量 VMID** 加入 `EXTRA_PROTECTED_VMIDS`。
5. **IP 冲突检查**：若 `<OPENWRT_WAN_IP>` 存在 `CONFLICT`，**必须停止并要求用户更换未占用的静态 IP**。
6. **镜像可达性**：根据 HEAD 测速结果选择 HTTP `200/302` 的 Ubuntu 24.04 与 OpenWrt 镜像源。

---

## 4. Phase 2：向用户呈报部署方案并获取确认（必经闸门）

整理巡检结果，以简洁表格向用户展示即将创建的资源清单，**等待用户明确回复“确认/开始”后再执行 Phase 3**：

- **目标 PVE 宿主机**：`<PVE_HOST_IP>`（节点名 `<PVE_NODE>`，PVE 版本、当前空闲 CPU/内存）
- **网络规划**：上联既有 `<WAN_BRIDGE>`（只读不改）+ 新建内部隔离网桥 `<LAN_BRIDGE>`（`192.168.100.0/24`）；OpenWrt 入口 `<OPENWRT_WAN_IP>/<WAN_PREFIX>`（网关 `<WAN_GATEWAY>`）
- **存储规划**：`SYSTEM_STORAGE` / `VM_STORAGE` / `BACKUP_STORAGE`
- **即将新建的独立 VM（宿主机零业务安装）**：
  1. `VM <OPENWRT_VMID>`（`openwrt`）：`2C / 4G / 2G`，OpenWrt 24.10 NAT 网关（WAN 禁管、LAN `192.168.100.1`）
  2. `VM <TEMPLATE_VMID>`（`ubuntu-2404-cloudinit-tpl`）：Ubuntu 24.04 Cloud-Init 模板（在 VM 内部预装 QGA + OpenSSH + `pam_pwquality`）
  3. `VM <PORTAL_VMID>`（`pve-portal`）：`4C / 8G / 40G`，`192.168.100.2`，运行 FastAPI + React + Nginx（非 root 沙箱）
  4. `VM <DBAAS_VMID>`（`dept-dbaas`，若启用）：`<DBAAS_CORES>C / <DBAAS_MEMORY_MB>MB`，`192.168.100.3`，Docker + XFS `prjquota` 数据盘 + 独立备份盘
- **自动保护的存量 VMID**：`<EXISTING_VMIDS>`（绝不触碰）
- **部署模式**：默认采用 **Phase 3 纯净 VM-First 编排**（不在 PVE 宿主机安装 `libguestfs-tools` 等重型包，也不在宿主机常驻项目代码）。

---

## 5. Phase 3：纯净 VM-First 端到端部署（推荐默认路径）

> 所有业务安装均在新建 VM 内执行；仅当用户明确要求使用 `deploy/scripts/quickstart-pve.sh` 时，才改用脚本路径（见第 7 节说明）。

### Stage 1：创建隔离网桥 `vmbr1` 与集群防火墙（幂等，不动 `vmbr0`）

在 PVE 宿主机执行：
1. 若 `/etc/network/interfaces` 中尚无 `iface vmbr1`，追加内部孤立网桥（`bridge-ports none`、`bridge-stp off`、`bridge-fd 0`）并执行 `ifreload -a || ifup vmbr1`。
2. 若 `/etc/pve/firewall/cluster.fw` 不存在，创建基础集群防火墙（`enable: 1`、`policy_in: ACCEPT`、`policy_out: ACCEPT`），使后续员工 VM 的网卡级 IP/MAC 防欺骗生效且不影响任何存量 VM。
3. 确认本机或 PVE 宿主机有临时 SSH 公钥用于在部署阶段免密连接新 VM（部署完成后可按需清理）。

### Stage 2：先建 OpenWrt NAT 网关虚拟机（`VM 204`）——让 `vmbr1` 立即可上网

先部署 `VM 204` 的关键优势：**后续新建的模板机 `VM 9000`、`VM 203`、`VM 205` 全部挂载在隔离网桥 `vmbr1` 下即可自动通过 OpenWrt 访问外网安装依赖，全程无需将任何新 VM 暴露在 `vmbr0`，也无需在 PVE 宿主机安装 `libguestfs-tools`！**

1. 在 PVE 宿主机 `/tmp/pve-portal-deploy/` 下载 OpenWrt 24.10.0 x86/64 ext4 镜像并解压，使用内置 `qemu-img resize` 扩容至 `2G`。
2. 使用 PVE 内置 `losetup -Pf --show` + `mount` 挂载分区 2，写入 `/etc/uci-defaults/99-pve-portal-init`（参考 [deploy/scripts/quickstart-pve.sh](../../deploy/scripts/quickstart-pve.sh) 第 208~283 行）：
   - WAN（`eth0`）：静态 IP `<OPENWRT_WAN_IP>/<WAN_PREFIX>`、网关 `<WAN_GATEWAY>`、DNS `<WAN_DNS>`
   - LAN（`eth1`）：静态 IP `192.168.100.1/24`，DHCP 地址池 `100..249`（保留 `.10~.99` 供平台分配员工 VM 静态 IP），`dnsmasq` 仅绑定 `lan`
   - **锁死全部 WAN 入站管理口**：`firewall.@zone[1].input='DROP'`、禁用所有 `src='wan'` 规则、`dropbear` 与 `uhttpd` 严格仅监听 `lan`
   - 添加 2 条平台 DNAT（启用 `reflection='1'`）：`:80 -> 192.168.100.2:80`（Portal Web）、`:2222 -> 192.168.100.2:22`（Portal SSH）
   - 写入随机生成的 14 位强 `OPENWRT_PASSWORD`（不要打印到明文日志，妥善保存在内存或临时 `chmod 600` 文件）
3. `umount` 并 `losetup -d` 卸载回环设备，通过 `qm create 204` + `qm importdisk` + `qm set --onboot 1 --startup "order=1"` 启动 `VM 204`。
4. 等待约 15 秒，确认 `ping -c 2 <OPENWRT_WAN_IP>` 恢复连通（若启用了防 ping 策略则后续通过 `:2222` / `:80` 验证）。

### Stage 3：在新建 VM 内部制作 Ubuntu 24.04 Cloud-Init 模板（`VM 9000`，宿主机零装包）

1. 在 PVE `/tmp/pve-portal-deploy/` 下载 Ubuntu 24.04 Official Cloud Image（`noble-server-cloudimg-amd64.img`）。
2. 创建 `VM 9000` 并导入磁盘（`scsi0` 扩容至 `32G`，挂载 `ide2` cloudinit，网卡 `net0=virtio,bridge=vmbr1`，`--agent enabled=1 --vga std --serial0 socket`）。
3. **在 `VM 9000` 内部完成模板加固（零宿主机装包，无需 `libguestfs-tools`）**：
   - 临时设置 `qm set 9000 --ipconfig0 ip=192.168.100.9/24,gw=192.168.100.1 --nameserver "<WAN_DNS>" --ciuser ubuntu --sshkeys <临时公钥文件>` 并 `qm start 9000`（Ubuntu Cloud Image 原生内置 `cloud-init` 与 `openssh-server`）；
   - 通过 OpenWrt（或在 `VM 204` 临时放行一条 `:2229 -> 192.168.100.9:22` DNAT 规则，完成后立即删除）SSH 登录 `ubuntu@<OPENWRT_WAN_IP> -p 2229`，在 `VM 9000` 内部执行：
     - `sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq qemu-guest-agent libpam-pwquality`
     - 配置 `/etc/ssh/sshd_config.d/99-pve-portal.conf`（`PermitRootLogin yes`、`PasswordAuthentication yes`）与 `/etc/cloud/cloud.cfg.d/99-pve-portal.cfg`（`disable_root: false`、`ssh_pwauth: true`），删除 `/etc/ssh/sshd_config.d/60-cloudimg-settings.conf`
     - 写入 `/etc/security/pwquality.conf`（`minlen = 8`、`minclass = 3`、`enforce_for_root`、`retry = 3`）并给 `/etc/pam.d/common-password` 的 `pam_pwquality.so` 追加 `enforce_for_root`
     - `sudo systemctl enable qemu-guest-agent ssh`
     - 清理临时密钥、`sudo rm -f /home/ubuntu/.ssh/authorized_keys`、`sudo cloud-init clean --logs`、`sudo truncate -s 0 /etc/machine-id`，然后 `sudo poweroff`
   - 等待 `qm status 9000` 变为 `stopped` 后，删除临时 `:2229` DNAT 规则，执行 `qm set 9000 --delete ipconfig0 --delete sshkeys --delete nameserver --ciuser root --ciupgrade 0`，最后 `qm template 9000`。

### Stage 4：创建 PVE API 凭证并部署 Portal 虚拟机（`VM 203`）

1. 在 PVE 使用内置 `pveum` 创建专用服务账号 `pve-portal@pve`（`Administrator` 角色）与无权限分离的 API Token `pve-portal@pve!portal`（`--privsep 0`）。
2. 生成随机强密钥：`JWT_SECRET`（32 字节 hex）、`SECRET_ENCRYPTION_KEY`（32 字节 hex，用于 SQLite 托管密码静态加密）、`ADMIN_INIT_PWD`（14 位强密）、`OA_TOKEN`（`oa_` + 24 字节 hex）、`OA_HMAC_SECRET`（32 字节 hex）、`PORTAL_ROOT_PWD`（14 位强密）。
3. 从 `VM 9000` 克隆 `VM 203`（`pve-portal`，`4C / 8G / 40G`，`vmbr1`，静态 IP `192.168.100.2/24`，网关 `192.168.100.1`，`--onboot 1 --startup "order=2,up=10"`）并开机等待 `qm agent 203 ping` 成功。
4. 通过 `qm guest exec 203` 注入部署 SSH 公钥，并在 `VM 203` 内生成 `VM 203 -> VM 205` 专用 SSH 密钥 `/etc/pve-portal/dbaas_id_ed25519`。
5. **直接从本机将项目代码打包上传至 `VM 203`**（`scp -P 2222 ... root@<OPENWRT_WAN_IP>:/tmp/portal_bundle.tar.gz`，**不经由 PVE 宿主机 `/opt/`**），在 **`VM 203` 内部**完成：
   - 安装 `python3-venv python3-pip nginx sqlite3 curl`
   - 解压至 `/opt/pve-portal`，创建 `/opt/pve-portal/venv` 并 `pip install -r /opt/pve-portal/backend/requirements.txt`（若未预编译前端则在 `VM 203` 内安装 Node.js 编译 `frontend/dist`）
   - 写入 `/etc/pve-portal/.env`（注意 `PROTECTED_VMIDS` 必须包含 `203,204,205,9000` 以及 Phase 1 探测到的全部存量 VMID；`OPENWRT_WAN_IP=auto` 且 `PORTAL_PUBLIC_URL` 留空即可自动经 OpenWrt LAN 探测实时 WAN IP 并派生门户地址，无需重复写死 IP）
   - 安装 `/opt/pve-portal/deploy/nginx.conf` 与 `/opt/pve-portal/deploy/pve-portal.service`
   - 创建非 root 系统用户 `pve-portal`，按最小权限设置目录属主与权限（`/opt/pve-portal` 属 `root:root`；`/var/lib/pve-portal` 属 `pve-portal:pve-portal` `750`；`/etc/pve-portal/.env` 属 `root:pve-portal` `640`；`/etc/pve-portal/dbaas_id_ed25519` 属 `pve-portal:pve-portal` `600`）
   - `nginx -t && systemctl daemon-reload && systemctl enable --now pve-portal nginx`

### Stage 5（当 `ENABLE_DBAAS=true`）：部署部门 DBaaS 虚拟机（`VM 205`）

1. 从 `VM 9000` 克隆 `VM 205`（`dept-dbaas`，`vmbr1`，静态 IP `192.168.100.3/24`，网关 `192.168.100.1`，`--onboot 1 --startup "order=3,up=10"`），附加两块独立数据盘：
   - `scsi1`：`<SYSTEM_STORAGE>:<DBAAS_DATA_GB>,discard=on,ssd=1`（XFS 硬配额数据盘）
   - `scsi2`：`<BACKUP_STORAGE>:<DBAAS_BACKUP_GB>`（逻辑备份盘，建议与数据盘物理跨盘）
2. 开机等待 `qm agent 205 ping` 成功，通过 `qm guest exec 205` 将 `VM 203` 的 `/etc/pve-portal/dbaas_id_ed25519.pub` 写入 `VM 205` 的 `/root/.ssh/authorized_keys`。
3. 经由 `VM 203` SSH 登录到 **`VM 205` 内部**完成配置（参考 [deploy/scripts/quickstart-pve.sh](../../deploy/scripts/quickstart-pve.sh) 第 511~588 行）：
   - 安装 `docker.io xfsprogs mysql-client redis-tools rsync rclone libpam-pwquality jq curl`
   - 格式化并持久化挂载 `/dev/sdb` → `/data/dbaas`（`xfs, defaults,noatime,prjquota`）与 `/dev/sdc` → `/backup/dbaas`（`ext4, defaults,noatime`）
   - 配置 `/etc/docker/daemon.json`（含国内可用镜像加速源与日志滚动）并拉取 `redis:7-alpine` 与 `mysql:8.0`
   - 部署 `/usr/local/bin/dbaas-agent.py`、`/usr/local/bin/dbaas-backup.sh`、`/etc/dbaas-backup/remote.env`、`/backup/dbaas/RESTORE_README.md` 与每日 `03:00 / 15:00` 定时任务 `dbaas-backup.timer`，并执行一次备份自检。

---

## 6. Phase 4 & 5：端到端验收、清理与交付

执行以下全部验证项，确保全部 PASS 后再向用户交付：

1. **宿主机零残留清理**：删除 PVE 宿主机上的 `/tmp/pve-portal-deploy*` 临时镜像目录；确认未在 PVE 宿主机安装任何业务服务。
2. **Portal 健康检查**：`curl -fsS http://<OPENWRT_WAN_IP>/api/health` 返回 `{"status":"ok",...}`。
3. **非 root 沙箱运行验证**（在 `VM 203`）：确认 `systemctl is-active pve-portal nginx` 均为 `active`，且 `uvicorn` 进程运行用户为 `pve-portal` 而非 `root`。
4. **OpenWrt WAN 锁死验证**：确认 `<OPENWRT_WAN_IP>:22` 不可连接，而 `:80`（Web）和 `:2222`（Portal SSH）正常。
5. **DBaaS 自检**（若启用）：通过 `VM 203` 以 `pve-portal` 身份测试 SSH 到 `VM 205` 执行 `/usr/local/bin/dbaas-agent.py health`（确认 Docker 正常、`/data/dbaas` XFS `prjquota` 生效、`/backup/dbaas` 可读写、`latest_status.json` 生成成功）。
6. **交付汇总**：清晰向用户输出以下信息（并提醒立即保存至密码管理器、首次登录后修改 `admin` 初始密码）：
   - Portal Web 控制台地址：`http://<OPENWRT_WAN_IP>/`
   - Swagger API 文档：`http://<OPENWRT_WAN_IP>/docs`（需登录访问）
   - 管理员初始账号：`admin` / `<ADMIN_INIT_PWD>`
   - OA 服务号初始凭证：`company-oa`（`scope=bot_only`）、`OA Bearer Token`、`OA HMAC Secret`
   - Portal VM（`VM 203`）SSH 入口：`ssh -p 2222 root@<OPENWRT_WAN_IP>` 及 root 密码
   - OpenWrt（`VM 204`）LAN 管理 IP：`192.168.100.1` 及 root 密码（WAN 已锁死，仅可从 `VM 203` 跳转管理）
   - 若启用 DBaaS：`VM 205`（`192.168.100.3`）root 密码与默认每日 `03:00 / 15:00` 备份状态
   - 员工自助接入提示：引导员工在 Web 顶部「个人 API」生成密钥并下载 `pve-cloud-skill.zip`（见 [docs/EMPLOYEE_API.md](../../docs/EMPLOYEE_API.md)）。

---

## 7. 备选路径、常见故障与安全回滚

### 备选路径：用户授权使用 `quickstart-pve.sh`
仅当用户明确表示“同意在 PVE 宿主机安装 `libguestfs-tools` 并直接运行一键脚本”时，可使用 [deploy/scripts/quickstart-pve.sh](../../deploy/scripts/quickstart-pve.sh)（执行后务必提醒用户宿主机 `/root/.pve-portal-secrets/credentials.txt` 的位置，并清理宿主机 `/opt/pve-portal-src` 临时源码包）。

### 常见故障速查
- **镜像下载超时**：切换 `preflight.sh` 探测中返回 `200/302` 的备用镜像站（南大/中科大或官方源），或在本地下载后 `scp` 上传。
- **Docker 拉取 `mysql:8.0` / `redis:7-alpine` 失败**：在 `VM 205` 调整 `/etc/docker/daemon.json` 镜像源，或先在本机 `docker save` 后传至 `VM 205` 执行 `docker load`。
- **OpenWrt WAN 不通外网**：检查 `<WAN_GATEWAY>` 与 `<WAN_PREFIX>` 是否与 `vmbr0` 所在公司网段一致，确认 `vmbr0` 上联交换机无 MAC 绑定限制。

### 安全回滚（仅清理本次新建资源）
若部署中途失败且用户决定放弃，**仅清理本次新建的 4 台 VM 与专属账号，绝对禁止操作存量 VM 和 `vmbr0`**：
```bash
# 务必二次核对 VMID 均为本次新建，绝非存量业务机！
for id in <PORTAL_VMID> <DBAAS_VMID> <OPENWRT_VMID> <TEMPLATE_VMID>; do
  qm stop "$id" --skiplock 1 2>/dev/null || true
  qm destroy "$id" --purge 1 2>/dev/null || true
done
pveum user delete pve-portal@pve 2>/dev/null || true
rm -rf /tmp/pve-portal-deploy
```
