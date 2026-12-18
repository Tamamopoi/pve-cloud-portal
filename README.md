# PVE 企业内网自助云平台（虚拟机 + OpenWrt NAT + 部门 MySQL/Redis）

基于 **FastAPI + SQLite (WAL) + React/TypeScript/Tailwind (noVNC + xterm.js) + Nginx + OpenWrt + Docker/XFS** 构建的 Proxmox VE 内网自助云平台。

只需提供**一台 Proxmox VE 宿主机权限**与 **1 个公司内网静态 IP**，即可在 15 分钟内一键拉起全套隔离网络、云主机自助管理、OpenWrt NAT 统一映射与部门级 MySQL / Redis 自助服务。

---

## 核心特性

### 1. 员工自助云服务器（Proxmox VE）
- **自助全生命周期**：基于 Ubuntu 24.04 Cloud-Init 模板一键创建、开关机/重启、重装（保留内网 IP 与全部 NAT 映射）、删除（自动清理全部 OpenWrt NAT 规则）。
- **内置 Web 控制台**：无需额外客户端，浏览器内置 **noVNC 图形控制台** + **xterm.js 串口终端**（后端签发一次性短时票据代理 PVE WebSocket）。
- **实时资源监控**：通过 PVE API 与 QEMU Guest Agent 实时采集 CPU、内存与系统根分区 `/` 实际磁盘占用率。
- **在线重置 root 密码**：运行中通过 QEMU Guest Agent 实时改密，同步持久化至 Cloud-Init。
- **资源边界管控**：单机上限可配（默认 `8核 / 16G / 200G`，最低 `32G`），强制落盘指定存储池与隔离网桥 `vmbr1`。

### 2. OpenWrt 统一 NAT 与网络安全隔离
- **双网段彻底隔离**：所有平台组件、员工虚拟机与数据库均运行在内部隔离网桥 `vmbr1`（`192.168.100.0/24`），仅由 OpenWrt 对外占用 1 个公司内网 IP。
- **OpenWrt WAN 管理口锁死**：自动关闭 OpenWrt WAN 侧全部入站管理端口（SSH/HTTP/DNS 仅监听 LAN）。
- **自动化 NAT 与入口 IP 自适应**：新建 VM 自动映射 SSH；员工可自助增删改 TCP/UDP 端口映射；数据库端口段与 VM 端口段自动避让无冲突；Portal 默认经 `vmbr1` 自动探测 OpenWrt 实时 WAN IP 并派生 `PORTAL_PUBLIC_URL` 与动态 CORS 白名单（免重复配置，换网段/换 IP 自动生效）。

### 3. 部门 MySQL 8.0 / Redis 7 自助服务（DBaaS）
- **独立容器硬隔离**：每实例独立 Docker 容器 + **XFS Project Quota (`prjquota`) 内核级磁盘硬配额** + Redis `--maxmemory` 硬限，杜绝单人误写打爆影响全员。
- **弹性额度池与在线扩容**：默认每人累计 `5 GB`（MySQL 最小 `1G` / `512M` 步进；Redis 最小 `256M` / `128M` 步进、单人上限 `2G`；最多 `6` 实例），支持拆分为多个实例、在线秒级扩容与删库释放额度；管理员可在后台按人单独调额。
- **统一地址 + 一键办公网开关**：员工全程只需使用统一地址 `<OpenWrt_IP>:<端口>`；**新实例默认关闭办公网（`vmbr0`）外部访问**（仅平台内虚拟机可连），需要本机客户端直连时一键开启、用完即关，连接地址保持不变。
- **每日两次物理跨盘逻辑备份**：每天 `03:00` 与 `15:00` 自动执行不锁表 `mysqldump`（`.sql.gz`）和 Redis `BGSAVE`（`.rdb.gz`），存入独立备份盘保留 7 天，内置 `rsync/SSH`、`SMB/NFS`、`rclone/S3` 异机推送模板。

### 4. 企业级强密码合规 & OA 签名集成 API
- **全链路强密码校验**：至少 8 位且包含大写字母、小写字母、数字、特殊符号中的至少 3 种；Web、API、随机密码生成器与 **Ubuntu 系统层 `libpam-pwquality` (`enforce_for_root`)** 同步强制执行。
- **受管密码双层加密查看**：经平台创建/重装/重置的 VM root 密码与 DB 实例密码在 SQLite 内通过 **AES-256-GCM + 行级 AAD** 静态加密存储；员工本人（在「我的云服务器」/「数据库」页）与管理员（在后台）查看/复制时均按次生成 **X25519 + HKDF-SHA256 + ChaCha20-Poly1305** 临时端到端密文传输（纯 TS 实现，兼容纯内网 HTTP、禁止个人 API Key 调取、禁止缓存并写审计日志）。
- **个人 API Key & AI Skill 自助接入**：每位员工可自助生成个人 API Key（`pve_ak_...`，仅限操作本人名下资源，严格禁止越权与访问后台），配套标准 AI Skill（[skills/pve-cloud/](skills/pve-cloud/)，内置零依赖 CLI），可直接接入 Antigravity / Claude Code / Cursor 等 AI 助手完成全部自助运维。
- **非公开注册 + OA 签名 API**：全面支持 **Bearer Token + HMAC-SHA256 + Timestamp + Nonce** 路径签名接口（`/api/oa/v1/employees/{employee_id}/*` 及 `full_admin` 全局管理接口），支持工号自动注册、一次性免密 SSO 登录、虚拟机/NAT/MySQL/Redis/个人 API Key 全功能对接与严格跨员工 `403` 隔离。

---

## 系统架构

```text
                       公司办公网 (vmbr0: 10.0.0.0/24)
                                       │
                        1 个静态入口 IP (如 10.0.0.20)
                                       ▼
                ┌──────────────────────────────────────────────┐
                │   VM 204: OpenWrt NAT 网关 (WAN禁管/LAN管控)  │
                │   :80 -> Portal Web   :2222 -> Portal SSH    │
                │   :10000-29999 -> VM NAT                     │
                │   :33000-36999 -> MySQL/Redis (默认仅vmbr1)  │
                └──────────────────────┬───────────────────────┘
                                       │ 内部隔离网桥 vmbr1 (192.168.100.0/24)
         ┌─────────────────────────────┼─────────────────────────────┐
         ▼                             ▼                             ▼
┌─────────────────────┐    ┌───────────────────────┐    ┌────────────────────────┐
│ VM 203: pve-portal  │───▶│ VM 205: dept-dbaas    │    │ VM 300+: 员工虚拟机     │
│ 192.168.100.2       │SSH │ 192.168.100.3         │    │ 192.168.100.10 ~ .99   │
│ FastAPI + React     │    │ Docker + XFS pquota   │    │ Ubuntu 24.04 LTS       │
│ Nginx + SQLite WAL  │    │ /data/dbaas (SSD)     │    │ QGA + pam_pwquality    │
│ 管理 PVE & OpenWrt  │    │ /backup/dbaas (跨盘)   │    │                        │
└─────────────────────┘    └───────────────────────┘    └────────────────────────┘
```

---

## 快速上手（推荐优先用 AI 协助，全量独立 VM 隔离部署）

> **核心原则**：所有平台服务均部署在**主动新建的独立虚拟机**（`VM 204` OpenWrt、`VM 9000` 模板、`VM 203` Portal、`VM 205` DBaaS）中，**绝不在 PVE 宿主机直接安装业务组件或常驻项目源码**。详细前置条件与手动建 VM 步骤见 [docs/QUICKSTART.md](docs/QUICKSTART.md)。

### 方式一（推荐）：使用 AI Agent Harness + 部署 Skill 一键部署
如果你使用 **Antigravity / Claude Code / Cursor / Codex** 等 AI 客户端，且已具备目标 PVE 宿主机的 `root` SSH 访问权限：
1. 在 AI 客户端加载本仓库自带的部署 Skill：[skills/pve-deploy/](skills/pve-deploy/)（核心指引见 [skills/pve-deploy/SKILL.md](skills/pve-deploy/SKILL.md)）。
2. 向 AI 提供目标 PVE SSH 地址以及 **1 个空闲公司内网静态 IP（含掩码/网关/DNS）**。
3. AI 会自动执行只读预检（`preflight.sh`）→ 识别并保护所有存量 VM → 向你确认方案 → 分阶段新建隔离 VM 并在 VM 内部完成安装与验收 → 交付初始凭证。

### 方式二：手动新建独立 VM 安装（不动 PVE 宿主机系统层）
按 [docs/QUICKSTART.md](docs/QUICKSTART.md) 的 5 阶段步骤操作：
1. 在 **PVE Web UI** 创建内部隔离网桥 `vmbr1`、开启数据中心防火墙并创建 `pve-portal@pve` 专用 API Token；
2. 依次新建并配置 `VM 204`（OpenWrt NAT 网关）、`VM 9000`（Ubuntu 24.04 Cloud-Init 模板）、`VM 203`（Portal 平台机）与可选的 `VM 205`（部门 MySQL/Redis 宿主机）；
3. 在本地打包（`deploy/scripts/package.sh` 或 `package.ps1`）后直接上传至 **`VM 203`** 完成安装与验收。

---

## 目录结构

```text
pve/
├── README.md                          # 项目总览
├── .gitignore                         # Git 忽略清单（严格排除密钥、数据库、构建缓存）
├── backend/                           # FastAPI 后端
│   ├── requirements.txt
│   └── app/
│       ├── config.py                  # 全量环境变量配置
│       ├── database.py                # SQLite WAL 连接与会话
│       ├── models.py                  # User / VM / NatMapping / DbInstance / Job / AuditLog
│       ├── schemas.py                 # Pydantic 校验与强密码策略
│       ├── security.py                # JWT / OA HMAC-SHA256 / AES-256-GCM & X25519 密码加密 / 强密码 / SSO 票据
│       ├── services/
│       │   ├── pve_client.py          # Proxmox VE REST + QGA + 控制台 WebSocket 客户端
│       │   ├── openwrt_client.py      # OpenWrt LAN SSH UCI NAT 管理器与 WAN IP 自动探测
│       │   ├── vm_manager.py          # VM 编排、端口避让、Ubuntu PAM 强密码加固
│       │   └── dbaas_manager.py       # Docker + XFS 配额 DBaaS 编排与备份查询
│       └── routers/                   # auth / api_keys / vms / nat / db / console / oa / oa_bot / admin
├── frontend/                          # React 18 + TypeScript + Vite + Tailwind 前端
│   └── src/
│       ├── api/client.ts              # REST API 封装
│       ├── pages/                     # LoginPage / DashboardPage / DatabasePage / ApiKeysPage / AdminPage
│       ├── components/                # CreateVm / Console(noVNC+xterm) / Nat / Reinstall / ResetPwd / SecretPasswordCell
│       └── utils/                     # password.ts / clipboard.ts / secretCrypto.ts（纯 TS X25519+ChaCha20-Poly1305）
├── deploy/
│   ├── .env.example                   # Portal 服务环境变量模板
│   ├── quickstart.conf.example        # 一键部署参数模板
│   ├── nginx.conf                     # Nginx SPA + API + WebSocket 反向代理配置
│   ├── pve-portal.service             # Portal systemd 服务定义
│   ├── dbaas/                         # VM 205 DBaaS 宿主机代理、定时备份脚本与恢复手册
│   └── scripts/
│       ├── quickstart-pve.sh          # 备选：宿主机自动化编排脚本（供参考）
│       ├── upgrade-portal.sh          # 零停机热更新 Portal（直连 VM 203）
│       ├── package.sh                 # Linux/macOS 打包脚本
│       └── package.ps1                # Windows PowerShell 打包脚本
├── docs/
│   ├── QUICKSTART.md                  # 快速上手部署指南（优先引导 AI 部署 + 手动新建 VM 完整步骤）
│   ├── EMPLOYEE_API.md                # 员工个人 API 与 AI Skill 使用指南
│   ├── OA_API.md                      # OA 服务号签名 API 全量文档（VM + NAT + DB + API Key）
│   ├── oa_client_example.py           # 可直接运行的 Python OA 对接 SDK 示例
│   └── OPERATIONS.md                  # 日常运维、备份异机同步、手动恢复与安全加固手册
└── skills/
    ├── pve-deploy/                    # 管理员/运维 AI Agent 一键部署 Skill（SKILL.md + 只读 preflight.sh）
    └── pve-cloud/                     # 员工可安装的 AI Agent 自助运维 Skill（SKILL.md + 零依赖 CLI）
```

---

## 文档导航

- **快速上手与部署指南（推荐优先使用 AI 协助）**：[docs/QUICKSTART.md](docs/QUICKSTART.md)（部署 Skill：[skills/pve-deploy/SKILL.md](skills/pve-deploy/SKILL.md)）
- **员工个人 API & AI Skill 指南**：[docs/EMPLOYEE_API.md](docs/EMPLOYEE_API.md)（运维 Skill：[skills/pve-cloud/](skills/pve-cloud/)）
- **OA 服务号与签名 API 文档**：[docs/OA_API.md](docs/OA_API.md)（附 [docs/oa_client_example.py](docs/oa_client_example.py)）
- **日常运维与容灾恢复手册**：[docs/OPERATIONS.md](docs/OPERATIONS.md)
- **数据库手动恢复速查**：[deploy/dbaas/RESTORE_README.md](deploy/dbaas/RESTORE_README.md)
