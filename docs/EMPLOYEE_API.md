# 员工个人 API 与 AI Skill 使用指南

平台向所有员工开放**个人 API Key（Personal Access Token，`pve_ak_...`）**，覆盖 OA 服务号机器人与 Web 控制台的全部自助功能，方便员工在 **AI 助手（Antigravity / Claude Code / Cursor / Codex 等）** 或个人脚本中直接管理自己的云主机、OpenWrt NAT 和部门 MySQL/Redis。

---

## 1. 安全边界

- **严格本人隔离**：个人 API Key 仅能查看与操作**密钥所属员工本人**名下的虚拟机、NAT 映射与 MySQL/Redis 实例；访问他人资源直接返回 `403`。
- **禁止提权与自我繁殖**：个人 API Key 禁止访问 `/api/v1/admin/*`、禁止调用 `POST /api/v1/auth/sso-link`（防换取管理员 Web JWT）、禁止调用 `POST /api/v1/auth/change-password`、且禁止对 `/api/v1/api-keys` 执行创建/启停/删除写操作（仅允许只读查询，密钥管理请走 Web 端或 OA 服务号）。
- **只展示一次**：新建密钥时明文仅返回一次，服务端仅保存 SHA-256 哈希；可随时通过 OA Bot 或 Web 端一键禁用或删除。
- **每人上限**：默认每人最多持有 `10` 个个人 API Key、默认虚拟机软上限 `5` 台（管理员可按人调整）。

---

## 2. 如何获取与管理个人 API Key

### 方式 A：通过公司 OA 服务号（推荐）
私聊服务号发送：
- `pve api` 或 `pve api 列表` —— 查看自己的全部个人 API Key
- `pve api 创建 my-ai` 或 `pve api 创建 my-ai 90` —— 新建密钥（可选有效天数）并获取明文 Key
- `pve api 禁用 <ID>` / `pve api 启用 <ID>` —— 临时停用或恢复某个密钥
- `pve api 删除 <ID> confirm` —— 永久吊销删除

### 方式 B：通过 Web 控制台
打开 `http://<OPENWRT_WAN_IP>/` → 顶部「**个人 API**」：
- 可视化查看密钥列表、最近调用时间/来源 IP、一键启停/删除；
- 支持一键点击 **「下载 AI Skill 包 (.zip)」**，解压即用。

---

## 3. 在 AI 助手中安装 `pve-cloud` Skill

将仓库中的 [skills/pve-cloud/](../skills/pve-cloud/) 目录（或在 Web「个人 API」页下载的 `pve-cloud-skill.zip` 解压后）放到你的 AI 工具 Skills 目录中：
- **Antigravity**：`~/.gemini/antigravity/skills/pve-cloud/`（或项目 `.agent/skills/pve-cloud/`）
- **Claude Code / Cursor / Codex**：对应用户的 `skills/pve-cloud/` 目录

然后配置环境变量（或写入 `~/.pve-cloud.env`）：
```dotenv
PVE_PORTAL_URL=http://<PORTAL_HOST>
PVE_PORTAL_API_KEY=pve_ak_你的个人密钥
```

配置完成后，即可直接用自然语言让 AI 帮你完成全部操作，例如：
- *“帮我看一下我现在的虚拟机负载和剩余数据库额度”*
- *“帮我给 dev-01 加一条 8080 端口的 NAT 映射”*
- *“申请一个 1G 的 MySQL 叫 order-dev，并帮我临时打开办公网外网访问方便我连 Navicat”*
- *“帮我生成一个 Web 控制台免密登录链接”*

---

## 4. 直接 HTTP 调用方式

支持以下两种等价鉴权 Header 任选其一：
- `Authorization: Bearer pve_ak_...`
- `X-API-Key: pve_ak_...`

| 模块 | 接口 | 说明 |
| :--- | :--- | :--- |
| **账号与密钥查询** | `GET /api/v1/auth/me` · `GET /api/v1/api-keys` | 查本人信息/VM与DB配额、只读查询个人 API Key 列表（新增/启停/删除密钥请通过 Web 或 OA 服务号） |
| **虚拟机** | `GET / POST /api/v1/vms` · `GET / DELETE /{id}` · `POST /{id}/power\|reset-password\|reinstall` · `GET /api/v1/jobs/{job_id}` | 全生命周期管理（默认软上限 5 台；密码留空自动生成 14 位强密码并返回） |
| **NAT 映射** | `GET / POST /api/v1/vms/{vm_id}/nat-mappings` · `PATCH / DELETE /{mapping_id}` | 增删改查 OpenWrt 端口映射 |
| **MySQL/Redis** | `GET /api/v1/db/summary` · `POST /api/v1/db/instances` · `POST /{id}/external-access\|expand\|reset-password\|power` · `DELETE /{id}` | 全功能管理部门数据库与办公网外网访问开关 |
