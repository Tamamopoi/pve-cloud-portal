# 快速上手：部署指南（推荐优先使用 AI 助手协助安装）

> **优先推荐：使用 AI Agent 协助一键部署**
>
> 本项目内置了专用部署 Skill：**[skills/pve-deploy/](../skills/pve-deploy/)**。如果你正在使用 **Antigravity / Claude Code / Cursor / Codex** 等 AI Agent Harness 客户端，且已具备目标 Proxmox VE 宿主机的 `root` SSH 访问权限，**强烈建议直接交给 AI 协助完成部署**——AI 会先执行只读环境巡检、自动识别并保护所有存量 VM、向你确认方案后再分阶段创建隔离虚拟机并完成全链路验收，既省时又能避免误操作宿主机。

> **核心部署原则：主动新建独立 VM 安装，不直接动 PVE 宿主机业务层**
>
> 无论采用 AI 协助还是手动安装，都请遵循 **VM 隔离原则**：
> - **不要**在 Proxmox VE 宿主机操作系统上直接安装 Python venv、Node.js、Nginx、Docker、MySQL 或 Redis，也**不要**把平台源码常驻放在 PVE 宿主机上；
> - 本平台所有服务均运行在**主动新建的独立虚拟机**中（OpenWrt 网关 `VM 204`、Ubuntu 模板 `VM 9000`、Portal 平台机 `VM 203`、部门数据库机 `VM 205`），PVE 宿主机本身仅承载虚拟化与隔离网桥 `vmbr1`，保持绝对干净、可随时整机快照与回滚。

---

## 一、推荐方式：使用 AI 助手一键协助部署（`pve-deploy` Skill）

### 1. 安装或加载部署 Skill
在你的 AI Agent Harness 客户端中打开本仓库根目录（大多数客户端会自动识别仓库内的 `skills/pve-deploy/SKILL.md`），或手动将 [skills/pve-deploy/](../skills/pve-deploy/) 复制到客户端的 Skills 目录：
- **Antigravity**：`~/.gemini/antigravity/skills/pve-deploy/`（或项目内 `.agent/skills/pve-deploy/`）
- **Claude Code / Cursor / Codex**：对应工具的 `skills/pve-deploy/` 目录

### 2. 提前准备好两件事
1. **本机可直连 PVE 的 `root` SSH**（推荐先配置免密公钥 `ssh-copy-id root@<PVE_HOST_IP>`，确保本机终端执行 `ssh root@<PVE_HOST_IP> hostname` 可正常返回）。
2. **确认好 1 个空闲的公司内网静态 IP**（含掩码位数、网关与 DNS），以及是否需要一并部署部门 MySQL/Redis（DBaaS）。

### 3. 直接发给 AI 开始部署（示例指令）
```text
请使用 skills/pve-deploy/SKILL.md 帮我把当前 PVE 自助云平台部署到目标 Proxmox VE 宿主机：
- PVE SSH：root@10.0.0.10（端口 22）
- 分配给 OpenWrt 的空闲内网静态 IP：10.0.0.20/24，网关 10.0.0.1，DNS 223.5.5.5 119.29.29.29
- 是否部署部门 MySQL/Redis（DBaaS）：是
请严格遵守“宿主机零业务污染、全部新建独立 VM 安装”的原则，先执行只读预检并把探测到的存储池、存量 VM 保护清单和拟建 VM 方案发我确认后再开始执行。
```

AI 会自动完成：**只读预检（`preflight.sh`）→ 呈报方案等你确认 → 新建 `vmbr1` 与 4 台独立 VM → 在 VM 内部完成安装加固 → 自动验收并交付全部初始凭证**。

---

## 二、部署前准备清单（前置条件）

无论选择 AI 协助还是手动安装，开始前请先核对以下前置条件：

### 1. 宿主机硬件与系统要求
- **Proxmox VE 版本**：Proxmox VE 8.x / 9.x（已配置好上联公司内网的网桥，通常为 `vmbr0`）。
- **空闲硬件资源**：
  - **仅部署云主机平台（不含 DBaaS）**：宿主机空闲 `≥ 6 核 / 16 GiB 内存 / 100 GiB 磁盘`（`VM 204` OpenWrt `2C/4G/2G` + `VM 203` Portal `4C/8G/40G` + `VM 9000` 模板 `32G`）。
  - **完整部署（含部门 MySQL/Redis DBaaS）**：推荐宿主机空闲 `≥ 12 核 / 48 GiB 内存 / 350 GiB 磁盘`（10 人左右部门推荐给 `VM 205` 分配 `8~16 核 / 32~48 GiB 内存 / 100G 数据盘 + 200G 备份盘`；资源较紧时可降至 `4 核 / 16 GiB`）。
- **网络连通性**：目标环境需可访问 Ubuntu Cloud Image、OpenWrt 镜像、apt 源、PyPI 及 Docker 镜像源（或提前准备好对应的公司内网镜像源 / 离线包）。

### 2. 网络、存储与 VMID 参数规划

| 参数项 | 说明 | 示例值 |
| :--- | :--- | :--- |
| **PVE 管理地址与节点名** | PVE Web 8006 管理地址与节点名（在 PVE Web 左侧节点列表查看） | `https://10.0.0.10:8006` / `pve` |
| **上联公司网桥** | PVE 已有连接公司内网的网桥（**保持不变**） | `vmbr0` |
| **内部隔离网桥** | 新建的无物理口内部网桥，承载所有平台组件与员工 VM | `vmbr1`（`192.168.100.0/24`） |
| **1 个空闲公司内网静态 IP** | 分配给 OpenWrt（`VM 204`）WAN 口，作为平台唯一对外入口（含掩码、网关、DNS） | `10.0.0.20/24` · 网关 `10.0.0.1` · DNS `223.5.5.5` |
| **存储池名称** | 建议 1 个 SSD 池放模板/系统/DB数据 + 1 个大容量池放员工 VM 与 DB 备份（单存储池填同一个即可） | `local-lvm` / `local-lvm2` |
| **4 个空闲 VMID** | 供本平台新建 4 台独立 VM 使用，若与现有 VM 冲突可按需改号 | `204`（OpenWrt）、`9000`（模板）、`203`（Portal）、`205`（DBaaS） |
| **存量受保护 VMID 列表** | 宿主机上所有已有生产/业务 VM 的 VMID，必须填入 `.env` 的 `PROTECTED_VMIDS` 防止误操作 | 如已有 `100,101` 则填 `100,101,203,204,205,9000` |

### 3. 权限要求对比
- **AI 协助部署**：需要本机到目标 PVE 宿主机的 `root` SSH（用于只读预检及通过 `qm` / `pveum` 编排新建 VM）。
- **手动新建 VM 部署**：绝大部分编排可直接在 **PVE Web 管理界面**完成，全部应用安装操作均在**新建的 `VM 203` / `VM 205` 内部**执行，无需改动 PVE 宿主机系统软件包。

---

## 三、手动安装指南（主动新建独立 VM，不动 PVE 宿主机系统层）

如果你希望全程手动操作，请按以下 5 个阶段依次创建隔离 VM 并在 VM 内部完成安装。

### 阶段 1：在 PVE Web 控制台完成隔离基础准备

1. **创建内部隔离网桥 `vmbr1`**（不动既有 `vmbr0`）：
   - 进入 PVE Web UI → 目标节点 → **系统 → 网络 → 创建 → Linux Bridge**
   - 名称填 `vmbr1`，**桥接端口留空**（不绑定任何物理网卡），IPv4/网关留空，勾选「自动启动」，点击创建后点「应用配置」。
2. **启用数据中心防火墙（供员工 VM 开启 IP/MAC 防欺骗）**：
   - 进入 **数据中心 → 防火墙 → 选项**，开启防火墙，确认默认策略为 **输入 `ACCEPT`、输出 `ACCEPT`**（不影响任何存量业务 VM）。
3. **创建专用 PVE API 账号与 Token**：
   - **数据中心 → 权限 → 用户 → 添加**：用户名 `pve-portal`，领域 `Proxmox VE authentication server`（即 `pve-portal@pve`），设置强密码并记下（供 noVNC/串口控制台签发票据使用）。
   - **数据中心 → 权限 → 添加 → 用户权限**：路径 `/`、用户 `pve-portal@pve`、角色 `Administrator`。
   - **数据中心 → 权限 → API 令牌 → 添加**：用户 `pve-portal@pve`、令牌 ID `portal`、**取消勾选「权限分离（Privilege Separation）」**，记录生成的 `PVE_TOKEN_SECRET`（仅显示一次）。

---

### 阶段 2：主动新建 OpenWrt NAT 网关 VM（`VM 204`）

先建好 OpenWrt 网关，后续所有新建 VM 都直接挂在 `vmbr1` 后经它上网，全程不暴露在公司内网 `vmbr0` 上。

1. **下载 OpenWrt x86/64 镜像并创建 `VM 204`**：
   - 下载官方或中科大镜像站的 `openwrt-24.10.0-x86-64-generic-ext4-combined.img.gz` 并解压为 `.img`（建议扩容至 `2G`）。
   - 在 PVE Web UI 创建 `VM 204`（名称 `openwrt`，`2 核 / 4096 MiB`，开机自启，启动顺序 `1`），添加**两块 VirtIO 网卡**：
     - `net0` → 桥接 `vmbr0`（公司办公网 WAN）
     - `net1` → 桥接 `vmbr1`（内部隔离网 LAN）
   - 通过 PVE Web UI 导入磁盘（PVE 8.2+ 支持直接导入 `.img`）或执行一次 `qm importdisk 204 openwrt.img <SYSTEM_STORAGE>` 挂载为 `virtio0` 并设为首启动盘，然后启动 `VM 204`。
2. **在 `VM 204` 的 PVE 控制台内执行初始化配置**：
   打开 `VM 204` 的 Web 控制台（noVNC/串口），将以下参数中的 `<OPENWRT_WAN_IP>`、`<WAN_PREFIX>`、`<WAN_GATEWAY>`、`<WAN_DNS>` 替换为实际值后执行：
   ```sh
   # 1. 配置 WAN 静态 IP 与 LAN 隔离网段 192.168.100.1/24
   uci set network.wan=interface
   uci set network.wan.device='eth0'
   uci set network.wan.proto='static'
   uci set network.wan.ipaddr='<OPENWRT_WAN_IP>/<WAN_PREFIX>'
   uci set network.wan.gateway='<WAN_GATEWAY>'
   uci -q delete network.wan.dns || true
   uci add_list network.wan.dns='223.5.5.5'
   uci add_list network.wan.dns='119.29.29.29'
   uci -q delete network.wan6 || true

   uci -q delete network.@device[0].ports || true
   uci add_list network.@device[0].ports='eth1'
   uci set network.lan.ipaddr='192.168.100.1'
   uci set network.lan.netmask='255.255.255.0'
   uci commit network

   # 2. LAN DHCP 地址池 100..249（保留 .10~.99 给平台分配静态 IP）
   uci set dhcp.lan.start='100'
   uci set dhcp.lan.limit='150'
   uci set dhcp.wan.ignore='1'
   uci -q delete dhcp.@dnsmasq[0].interface || true
   uci add_list dhcp.@dnsmasq[0].interface='lan'
   uci set dhcp.@dnsmasq[0].localservice='1'
   uci commit dhcp

   # 3. 锁死全部 WAN 入站管理口，SSH/HTTP 仅监听 LAN
   uci set firewall.@zone[1].input='DROP'
   uci set firewall.@zone[1].forward='REJECT'
   uci set firewall.@zone[1].masq='1'
   i=0
   while uci -q get firewall.@rule[$i] >/dev/null 2>&1; do
     [ "$(uci -q get firewall.@rule[$i].src)" = "wan" ] && uci set firewall.@rule[$i].enabled='0'
     i=$((i+1))
   done
   uci set dropbear.@dropbear[0].Interface='lan' && uci commit dropbear
   uci -q delete uhttpd.main.listen_http || true
   uci -q delete uhttpd.main.listen_https || true
   uci add_list uhttpd.main.listen_http='192.168.100.1:80' && uci commit uhttpd

   # 4. 开放 Portal Web (:80) 与 Portal SSH (:2222) 到 VM 203 (192.168.100.2)
   uci set firewall.pve_portal_http=redirect
   uci set firewall.pve_portal_http.name='PVE-Portal-HTTP'
   uci set firewall.pve_portal_http.src='wan'
   uci set firewall.pve_portal_http.src_dport='80'
   uci set firewall.pve_portal_http.dest='lan'
   uci set firewall.pve_portal_http.dest_ip='192.168.100.2'
   uci set firewall.pve_portal_http.dest_port='80'
   uci set firewall.pve_portal_http.proto='tcp'
   uci set firewall.pve_portal_http.target='DNAT'
   uci set firewall.pve_portal_http.reflection='1'

   uci set firewall.pve_portal_ssh=redirect
   uci set firewall.pve_portal_ssh.name='PVE-Portal-SSH'
   uci set firewall.pve_portal_ssh.src='wan'
   uci set firewall.pve_portal_ssh.src_dport='2222'
   uci set firewall.pve_portal_ssh.dest='lan'
   uci set firewall.pve_portal_ssh.dest_ip='192.168.100.2'
   uci set firewall.pve_portal_ssh.dest_port='22'
   uci set firewall.pve_portal_ssh.proto='tcp'
   uci set firewall.pve_portal_ssh.target='DNAT'
   uci set firewall.pve_portal_ssh.reflection='1'
   uci commit firewall

   # 5. 设置 OpenWrt root 强密码并重启网络与防火墙
   passwd root
   /etc/init.d/network restart
   /etc/init.d/firewall restart
   /etc/init.d/dropbear restart
   /etc/init.d/uhttpd restart
   ```

---

### 阶段 3：主动新建 Ubuntu 24.04 Cloud-Init 模板 VM（`VM 9000`）

1. **在 PVE Web UI 新建 `VM 9000`**：
   - 名称 `ubuntu-2404-cloudinit-tpl`，`2 核 / 4096 MiB`，CPU 类型 `host`，磁盘 `scsi0` `32G`（位于 `<SYSTEM_STORAGE>`，勾选 Discard / SSD），SCSI 控制器 `VirtIO SCSI single`，网卡 `vmbr1`（VirtIO）。
   - 在硬件页添加 **CloudInit Drive（`ide2`）** 和 **Serial Port（`serial0`）**，并在选项页开启 **QEMU Guest Agent**。
   - **安装系统（二选一）**：
     - **方式 A（纯 Web UI ISO 安装）**：挂载 Ubuntu 24.04 LTS Server ISO 完成最小化安装（安装时勾选 OpenSSH Server，IP 临时使用 `vmbr1` DHCP 获取），安装后重启进入系统；
     - **方式 B（导入官方 Cloud Image）**：导入 `noble-server-cloudimg-amd64.img` 到 `VM 9000` 并扩容至 `32G`，临时在 Cloud-Init 页设置 IP `192.168.100.9/24`（网关 `192.168.100.1`）后开机。
2. **在 `VM 9000` 内部完成模板标准化加固**（打开 `VM 9000` 控制台以 root 执行）：
   ```bash
   export DEBIAN_FRONTEND=noninteractive
   apt-get update -qq
   apt-get install -y cloud-init qemu-guest-agent openssh-server libpam-pwquality

   # 允许 root 密码登录（由平台 Cloud-Init 注入强密码）
   sed -i 's/^#*PermitRootLogin.*/PermitRootLogin yes/' /etc/ssh/sshd_config
   sed -i 's/^#*PasswordAuthentication.*/PasswordAuthentication yes/' /etc/ssh/sshd_config
   rm -f /etc/ssh/sshd_config.d/60-cloudimg-settings.conf
   printf 'PermitRootLogin yes\nPasswordAuthentication yes\n' > /etc/ssh/sshd_config.d/99-pve-portal.conf
   printf 'disable_root: false\nssh_pwauth: true\n' > /etc/cloud/cloud.cfg.d/99-pve-portal.cfg

   # 启用系统层强密码 PAM 策略（>=8位且含3类字符，对 root 强制生效）
   printf 'minlen = 8\nminclass = 3\nenforce_for_root\nretry = 3\n' > /etc/security/pwquality.conf
   grep -q enforce_for_root /etc/pam.d/common-password || \
     sed -i 's/\(pam_pwquality\.so.*\)/\1 enforce_for_root/' /etc/pam.d/common-password

   systemctl enable qemu-guest-agent ssh
   cloud-init clean --logs
   truncate -s 0 /etc/machine-id
   rm -f /var/lib/dbus/machine-id
   poweroff
   ```
3. **转换为模板**：等待 `VM 9000` 关机后，在 PVE Web UI 的 `VM 9000 → Cloud-Init` 页清空临时 IP/密码（仅保留用户 `root`），然后右键 `VM 9000` → **转换为模板**。

---

### 阶段 4：主动新建 Portal 平台 VM（`VM 203`）并在 VM 内安装平台

1. **在本地开发机打包发布包**（自动编译前端，自动剔除 `.git`、`node_modules`、`.env`）：
   - **Windows (PowerShell)**：
     ```powershell
     powershell -ExecutionPolicy Bypass -File deploy\scripts\package.ps1
     ```
   - **Linux / macOS**：
     ```bash
     bash deploy/scripts/package.sh
     ```
2. **在 PVE Web UI 克隆并启动 `VM 203`**：
   - 右键模板 `VM 9000` → **克隆（完整克隆）**，VMID `203`，名称 `pve-portal`，目标存储 `<SYSTEM_STORAGE>`。
   - 调整配置：`4 核 / 8192 MiB`，磁盘扩容至 `40G`，网卡 `vmbr1`，开机自启（启动顺序 `2`）。
   - 在 **Cloud-Init** 页配置：用户 `root`、设置 root 强密码、IPv4 静态 `192.168.100.2/24`、网关 `192.168.100.1`、DNS `223.5.5.5 119.29.29.29`，点「重新生成镜像」后开机。
3. **直接将发布包上传至 `VM 203`（不经过 PVE 宿主机）**：
   ```bash
   scp -P 2222 pve-portal-release-*.tar.gz root@<OPENWRT_WAN_IP>:/tmp/portal_bundle.tar.gz
   ```
4. **登录 `VM 203` 完成安装与安全加固**：
   ```bash
   ssh -p 2222 root@<OPENWRT_WAN_IP>

   # 1) 安装运行时依赖
   timedatectl set-timezone Asia/Shanghai || true
   export DEBIAN_FRONTEND=noninteractive
   apt-get update -qq
   apt-get install -y python3-venv python3-pip nginx sqlite3 curl

   # 2) 解压代码并创建 Python 虚拟环境
   mkdir -p /opt/pve-portal /etc/pve-portal /var/lib/pve-portal
   tar -xzf /tmp/portal_bundle.tar.gz -C /opt/pve-portal
   rm -f /tmp/portal_bundle.tar.gz
   python3 -m venv /opt/pve-portal/venv
   /opt/pve-portal/venv/bin/pip install -q --upgrade pip
   /opt/pve-portal/venv/bin/pip install -q -r /opt/pve-portal/backend/requirements.txt

   # 3) 生成 VM 203 -> VM 205 专用 SSH 密钥（用于管理 DBaaS 宿主机）
   ssh-keygen -t ed25519 -N "" -f /etc/pve-portal/dbaas_id_ed25519

   # 4) 复制并填写环境配置（必填：随机 JWT_SECRET、SECRET_ENCRYPTION_KEY、PVE 地址与 Token、OpenWrt 密码、管理员初始密码、OA 密钥、PROTECTED_VMIDS；
   #    OPENWRT_WAN_IP=auto 与 PORTAL_PUBLIC_URL 留空即可自动从 OpenWrt 探测并派生，无需重复手填 IP）
   cp /opt/pve-portal/deploy/.env.example /etc/pve-portal/.env
   # 可用下面命令生成 32 字节随机十六进制密钥：
   python3 -c 'import secrets; print("JWT_SECRET=" + secrets.token_hex(32)); print("SECRET_ENCRYPTION_KEY=" + secrets.token_hex(32)); print("INITIAL_OA_TOKEN=oa_" + secrets.token_hex(24)); print("INITIAL_OA_HMAC_SECRET=" + secrets.token_hex(32))'
   vim /etc/pve-portal/.env

   # 5) 安装 Nginx 反向代理与非 root 沙箱 systemd 服务
   install -m 644 /opt/pve-portal/deploy/nginx.conf /etc/nginx/sites-available/pve-portal
   ln -sf /etc/nginx/sites-available/pve-portal /etc/nginx/sites-enabled/pve-portal
   rm -f /etc/nginx/sites-enabled/default
   install -m 644 /opt/pve-portal/deploy/pve-portal.service /etc/systemd/system/pve-portal.service

   id -u pve-portal >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin -d /opt/pve-portal pve-portal
   chown -R root:root /opt/pve-portal
   chown -R pve-portal:pve-portal /var/lib/pve-portal
   chmod 750 /var/lib/pve-portal
   chown root:pve-portal /etc/pve-portal /etc/pve-portal/.env
   chmod 750 /etc/pve-portal
   chmod 640 /etc/pve-portal/.env
   chown pve-portal:pve-portal /etc/pve-portal/dbaas_id_ed25519
   chmod 600 /etc/pve-portal/dbaas_id_ed25519

   nginx -t && systemctl daemon-reload
   systemctl enable --now pve-portal nginx
   curl -fsS http://127.0.0.1:8000/api/health && echo ""
   ```

---

### 阶段 5（可选）：主动新建部门 DBaaS VM（`VM 205`）并在 VM 内安装 MySQL/Redis 服务

如果不需要部门级 MySQL/Redis 自助服务，可跳过本阶段。

1. **在 PVE Web UI 克隆并启动 `VM 205`**：
   - 从模板 `VM 9000` 完整克隆出 `VM 205`（名称 `dept-dbaas`，网卡 `vmbr1`，开机自启顺序 `3`），按需配置 CPU/内存（推荐 `8~16 核 / 32~48 GiB`，轻量环境可 `4 核 / 16 GiB`）。
   - 在硬件页**额外添加 2 块独立磁盘**：
     - `scsi1`：`<SYSTEM_STORAGE>`，`100G`（勾选 Discard / SSD，作 XFS `prjquota` 数据库数据盘）
     - `scsi2`：`<BACKUP_STORAGE>`，`200G`（建议选物理跨盘存储，作逻辑备份盘）
   - 在 **Cloud-Init** 页配置：用户 `root`、root 强密码、IPv4 静态 `192.168.100.3/24`、网关 `192.168.100.1`、DNS `223.5.5.5 119.29.29.29`，并将 `VM 203` 上 `/etc/pve-portal/dbaas_id_ed25519.pub` 的公钥内容填入「SSH 公钥」栏，重新生成镜像后开机。
2. **从 `VM 203` 推送 DBaaS 脚本并在 `VM 205` 内部完成初始化**：
   在 `VM 203` 上执行：
   ```bash
   scp -i /etc/pve-portal/dbaas_id_ed25519 -r /opt/pve-portal/deploy/dbaas root@192.168.100.3:/tmp/dbaas_stage
   ssh -i /etc/pve-portal/dbaas_id_ed25519 root@192.168.100.3 bash -s <<'EOF'
   set -euo pipefail
   timedatectl set-timezone Asia/Shanghai || true
   export DEBIAN_FRONTEND=noninteractive
   apt-get update -qq
   apt-get install -y docker.io xfsprogs mysql-client redis-tools rsync rclone libpam-pwquality jq curl

   mkdir -p /data/dbaas /backup/dbaas/snapshots /etc/dbaas/instances /etc/dbaas-backup
   chmod 700 /etc/dbaas /etc/dbaas/instances /backup/dbaas /backup/dbaas/snapshots

   # 挂载 XFS prjquota 数据盘 (/dev/sdb) 与跨盘备份盘 (/dev/sdc)
   blkid /dev/sdb | grep -q 'TYPE="xfs"' || mkfs.xfs -f /dev/sdb
   U1=$(blkid -s UUID -o value /dev/sdb)
   grep -q "$U1" /etc/fstab || echo "UUID=${U1} /data/dbaas xfs defaults,noatime,prjquota 0 2" >> /etc/fstab
   mountpoint -q /data/dbaas || mount /data/dbaas

   blkid /dev/sdc | grep -q 'TYPE="ext4"' || mkfs.ext4 -F /dev/sdc
   U2=$(blkid -s UUID -o value /dev/sdc)
   grep -q "$U2" /etc/fstab || echo "UUID=${U2} /backup/dbaas ext4 defaults,noatime 0 2" >> /etc/fstab
   mountpoint -q /backup/dbaas || mount /backup/dbaas
   mkdir -p /backup/dbaas/snapshots && chmod 700 /backup/dbaas /backup/dbaas/snapshots
   touch /etc/projects /etc/projid

   # 配置 Docker 镜像源与日志上限并预拉官方镜像
   mkdir -p /etc/docker
   cat >/etc/docker/daemon.json <<'DJ'
   {
     "registry-mirrors": [
       "https://docker.1ms.run",
       "https://docker.m.daocloud.io",
       "https://docker.xuanyuan.me"
     ],
     "log-driver": "json-file",
     "log-opts": { "max-size": "20m", "max-file": "3" }
   }
   DJ
   systemctl enable --now docker && systemctl restart docker
   docker pull redis:7-alpine
   docker pull mysql:8.0

   # 安装 DBaaS 代理、定时备份脚本与每日 03:00 / 15:00 定时器
   install -m 755 /tmp/dbaas_stage/dbaas-agent.py /usr/local/bin/dbaas-agent.py
   install -m 755 /tmp/dbaas_stage/dbaas-backup.sh /usr/local/bin/dbaas-backup.sh
   [[ -f /etc/dbaas-backup/remote.env ]] || install -m 600 /tmp/dbaas_stage/remote.env.example /etc/dbaas-backup/remote.env
   install -m 644 /tmp/dbaas_stage/RESTORE_README.md /backup/dbaas/RESTORE_README.md

   cat >/etc/systemd/system/dbaas-backup.service <<'SVC'
   [Unit]
   Description=Department DBaaS Logical Backup (MySQL & Redis)
   After=docker.service
   Requires=docker.service
   [Service]
   Type=oneshot
   ExecStart=/usr/local/bin/dbaas-backup.sh
   SVC

   cat >/etc/systemd/system/dbaas-backup.timer <<'TMR'
   [Unit]
   Description=Run Department DBaaS Backup twice daily (03:00 & 15:00)
   [Timer]
   OnCalendar=*-*-* 03:00:00
   OnCalendar=*-*-* 15:00:00
   Persistent=true
   [Install]
   WantedBy=timers.target
   TMR

   systemctl daemon-reload
   systemctl enable --now dbaas-backup.timer
   /usr/local/bin/dbaas-backup.sh
   rm -rf /tmp/dbaas_stage
   EOF
   ```

---

## 四、备选参考：自动化编排脚本（`quickstart-pve.sh`）

仓库内另保留了一份自动化编排脚本 [deploy/scripts/quickstart-pve.sh](../deploy/scripts/quickstart-pve.sh)（搭配 [deploy/quickstart.conf.example](../deploy/quickstart.conf.example)）供资深运维参考：
- 它同样会把 Portal 与 DBaaS 安装到新建的 `VM 203` 与 `VM 205` 中（而非宿主机），但在制作模板阶段会在 PVE 宿主机安装 `libguestfs-tools` / `parted` / `jq` 并暂存发布包；
- **建议优先采用上文「一、AI 助手（`pve-deploy` Skill）」或「三、手动新建隔离 VM 安装」**，可做到 PVE 宿主机零额外业务/重型软件包安装。

---

## 五、部署后验收清单（2 分钟）

1. **接口探活**：`curl -fsS http://<OPENWRT_WAN_IP>/api/health` 返回 `{"status":"ok",...}`。
2. **登录 Web 控制台**：浏览器打开 `http://<OPENWRT_WAN_IP>/`，使用 `admin` 与初始密码登录（建议立即点击右上角「改密」更换个人强密码）。
3. **验证核心功能**：
   - 在「我的服务器」尝试新建一台 `2C / 4G / 40G` 测试机，确认可通过浏览器 noVNC、xterm.js 和 SSH 连接，验证后删除并核对 OpenWrt NAT 已自动清除；
   - 在「MySQL / Redis」尝试申请一个 `256M` Redis 实例，确认默认仅平台内部虚拟机可连，打开「允许办公网外部访问」开关后本机可直连，验证后删除；
   - 在「管理后台 → 数据库 & 备份」查看备份盘余量并点击「立即手动备份」；
   - 在「个人 API」点击「下载 AI Skill 包 (.zip)」，确认解压后的 `pve-cloud` Skill 已自动带入当前平台地址。
4. **接入公司 OA 服务号**：在「管理后台 → OA API 密钥」创建或直接使用初始 `company-oa`（`bot_only` 权限）的 `Bearer Token` 与 `HMAC Secret`，参考 [OA_API.md](OA_API.md) 对接。

---

## 六、后续日常升级（零停机热更新，直连 `VM 203`）

后续代码更新**无需接触 PVE 宿主机**，在本地开发机执行一行即可直接热更新 `VM 203`（保留 `/etc/pve-portal/.env` 与全部 SQLite 数据）：

```bash
bash deploy/scripts/upgrade-portal.sh <OPENWRT_WAN_IP> 2222
```

---

## 七、常见问题排查

| 现象 | 排查与处理 |
| :--- | :--- |
| 下载 Ubuntu / OpenWrt 镜像超时 | 改用国内镜像站（南大 `mirror.nju.edu.cn` / 中科大 `mirrors.ustc.edu.cn`）或在本地下载后再上传 |
| Docker 拉取 `mysql:8.0` / `redis:7-alpine` 失败 | 登录 `VM 205` 检查 `/etc/docker/daemon.json` 中的国内镜像源是否可用，或手动 `docker load` 离线镜像包 |
| OpenWrt 上游无法上网 | 核对 `WAN_GATEWAY` 是否为公司内网真实网关、网桥是否连对 `vmbr0`，在 `VM 204` 控制台查看 `uci show network.wan` |
| Portal API 返回 401 `X-Timestamp expired` | 检查调用方 OA 服务器与 `VM 203` 的系统时钟偏差是否在 ±300 秒以内 |
| 新建员工 VM 后未立即显示磁盘占用 | `qemu-guest-agent` 首次开机需约 15~30 秒启动完成，稍后刷新页面或再次查询即可显示实时磁盘占比 |
