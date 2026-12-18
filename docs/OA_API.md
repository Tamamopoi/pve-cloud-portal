# OA 服务号与 API 对接文档（Bearer Token + HMAC-SHA256）

所有 OA 对接接口均位于 `/api/oa/v1/*`，支持企业内网 HTTP 直接调用，通过 **Bearer Token + HMAC-SHA256 请求签名 + 时间戳 + Nonce 防重放** 保障来源可信（只有 OA 服务端持有密钥，员工无法伪造工号）。

交互式 OpenAPI/Swagger 文档：`http://<OPENWRT_WAN_IP>/docs`（需先登录 Web 控制台或携带有效 Bearer 凭证）

> **全局强密码合规规范**：所有用户自定义的密码参数（平台登录密码、虚拟机 root 密码、MySQL/Redis 密码）均强制要求 **至少 8 位且包含大写字母、小写字母、数字、特殊符号中的至少 3 种（不含空格或中文）**；留空时由后端自动生成 14 位含全 4 类字符的随机强密码并在响应中返回。

---

## 1. 推荐接入流程：OA 聊天工具（服务号）路径签名模式

为防止内网 HTTP 篡改员工工号，**全部员工自助接口统一采用路径签名模式 `/api/oa/v1/employees/{employee_id}/*`**（工号位于 URL 路径中，受 HMAC-SHA256 强制签名保护）。

> **安全边界**：
> - **权限隔离 (`scope`)**：每个 OA 凭证分为 `bot_only`（默认，仅可调用 `/api/oa/v1/employees/{employee_id}/*`）与 `full_admin`（可调用第 3 节全平台管理接口）。服务号机器人应始终使用 `bot_only` 凭证；
> - **严格禁管保护**：所有 `/employees/{employee_id}/*` 接口硬性拒绝命中 `role == "admin"` 的系统管理员账号（直接返回 `403`）；
> - **严格越权隔离**：若传入非本工号名下的 `vm_id`、`mapping_id`、`inst_id` 或 `key_id`，后端直接返回 **`403 Forbidden`**。

### 1.1 工号一键自动注册 & 免密 SSO 登录
- `POST /api/oa/v1/employees/{employee_id}/register`（幂等；可传 `reset_if_exists: true` 重置登录密码；同时兼容请求体签名的 `POST /api/oa/v1/employees/auto-register`）
- `POST /api/oa/v1/employees/{employee_id}/reset-portal-password`（重置并返回新的随机平台登录强密码，同时自动吊销旧 JWT）
- `POST /api/oa/v1/employees/{employee_id}/sso-login`（签发一次性免密跳转 URL：`http://<OPENWRT_WAN_IP>/?sso_ticket=...`，默认 120 秒有效，支持未注册时自动注册）

### 1.2 员工虚拟机与 OpenWrt NAT 接口

| 接口 | 说明 |
| :--- | :--- |
| `GET /api/oa/v1/employees/{employee_id}/vms` | 查看该工号名下全部虚拟机（含实时状态、CPU/内存、QGA 磁盘占用 `disk_used_bytes`/`disk_total_bytes`、LAN IP、SSH 入口、NAT 规则） |
| `POST /api/oa/v1/employees/{employee_id}/vms` | 新建 Ubuntu 24.04 虚拟机（单台上限 `8C/16G/200G`，每人默认软上限 **5 台**，自动开启 PVE IP/MAC Filter 防欺骗与 Ubuntu `pam_pwquality` 强密码策略） |
| `GET /api/oa/v1/employees/{employee_id}/vms/{vm_id}` | 查看单台虚拟机实时详情 |
| `POST /api/oa/v1/employees/{employee_id}/vms/{vm_id}/power` | 开关机 / 重启（`start` / `stop` / `shutdown` / `reboot`） |
| `POST /api/oa/v1/employees/{employee_id}/vms/{vm_id}/reinstall` | 重装系统（保留 IP、防欺骗过滤与全部 NAT 映射；`root_password` 留空自动生成强密码并返回） |
| `POST /api/oa/v1/employees/{employee_id}/vms/{vm_id}/reset-password` | 重置虚拟机 root 密码（`new_password` 留空自动生成强密码并返回，运行中通过 Guest Agent 实时生效） |
| `DELETE /api/oa/v1/employees/{employee_id}/vms/{vm_id}` | 删除虚拟机并自动清理该机在 OpenWrt 上的全部 NAT 映射 |
| `GET / POST /api/oa/v1/employees/{employee_id}/vms/{vm_id}/nat-mappings` | 查看 / 新增 NAT 端口映射（`wan_port` 范围 `10000~60000`，自动避让数据库专用端口段） |
| `PATCH / DELETE /api/oa/v1/employees/{employee_id}/vms/{vm_id}/nat-mappings/{mapping_id}` | 修改 / 删除 NAT 端口映射 |
| `GET /api/oa/v1/employees/{employee_id}/jobs/{job_id}` | 查询异步建机/重装进度 |

### 1.3 部门 MySQL 8.0 / Redis 7 自助接口（DBaaS）

默认配额：每人累计空间 **`5120 MB (5G)`**、Redis 累计上限 **`2048 MB (2G)`**、最多 **`6`** 个实例（管理员可在后台按员工单独调整）。

| 接口 | 说明 |
| :--- | :--- |
| `GET /api/oa/v1/employees/{employee_id}/db/summary` | 查询该工号的配额汇总（总配额/Redis配额/实例数）、全部实例实时用量及容量体量参考 |
| `POST /api/oa/v1/employees/{employee_id}/db/instances` | 创建 MySQL 8.0（`>=1024MB`，512M 步进）或 Redis 7（`>=256MB`，128M 步进）；`redis_policy` 默认 `noeviction` 可选 `allkeys-lru`；`allow_external` 默认 `false`（仅平台内虚拟机可连统一地址）；`password` 留空自动生成 14 位强密码；支持 `auto_register: true` 首次免注册直接建库 |
| `GET /api/oa/v1/employees/{employee_id}/db/instances/{inst_id}` | 查询单实例详情、实时磁盘/内存占用、外部访问开关状态与连接命令 |
| `POST /api/oa/v1/employees/{employee_id}/db/instances/{inst_id}/external-access` | 一键开关办公网外部访问（Body: `{"allow_external": true\|false}`），关闭后 `vmbr0` 外部拦截，`vmbr1` 内部虚拟机仍用同一地址 `wan_ip:wan_port` 访问 |
| `POST /api/oa/v1/employees/{employee_id}/db/instances/{inst_id}/expand` | 在线秒级扩容（Body: `{"quota_mb": 2048}`），无需重启，实时更新 XFS `pquota` 与 Redis `maxmemory` |
| `POST /api/oa/v1/employees/{employee_id}/db/instances/{inst_id}/reset-password` | 实时重置 MySQL root / Redis 密码（Body 可空自动生成强密码） |
| `POST /api/oa/v1/employees/{employee_id}/db/instances/{inst_id}/power` | 启停/重启容器（Body: `{"action": "start"\|"stop"\|"restart"}`） |
| `DELETE /api/oa/v1/employees/{employee_id}/db/instances/{inst_id}` | 销毁容器与数据目录、移除 OpenWrt 规则并立即释放空间配额 |

### 1.4 员工个人 API Key 管理接口（`pve api`）

| 接口 | 说明 |
| :--- | :--- |
| `GET /api/oa/v1/employees/{employee_id}/api-keys` | 查看该工号名下全部个人 API Key（名称、前缀、状态、过期时间、最近使用时间） |
| `POST /api/oa/v1/employees/{employee_id}/api-keys` | 新建个人 API Key（`name` 必填、`expires_in_days` 可选、`auto_register` 默认 `true`），返回明文 `api_key`（仅展示一次） |
| `POST /api/oa/v1/employees/{employee_id}/api-keys/{key_id}/toggle` | 启用或禁用指定 API Key（Body 可传 `{"is_active": true\|false}`，留空则取反） |
| `DELETE /api/oa/v1/employees/{employee_id}/api-keys/{key_id}` | 永久吊销删除指定 API Key |

---

## 2. 签名鉴权算法

每个请求携带以下 Header：

| Header | 说明 |
| :--- | :--- |
| `Authorization` | `Bearer <OA_BEARER_TOKEN>` |
| `X-Timestamp` | 当前 Unix 秒级时间戳（允许 ±300 秒误差） |
| `X-Nonce` | 8~128 位唯一随机字符串（防重放不可复用） |
| `X-Signature` | 小写十六进制 `HMAC-SHA256(OA_HMAC_SECRET, canonical_string)` |

待签名原文 `canonical_string`（`\n` 拼接 5 行，路径中的 `{employee_id}` 自动参与签名）：
```text
{HTTP_METHOD_UPPER}
{PATH_AND_QUERY}
{X-Timestamp}
{X-Nonce}
{SHA256_HEX(RAW_REQUEST_BODY)}
```

---

## 3. 全局 OA 管理接口（需 `full_admin` 权限范围凭证）

仅当 OA 客户端在管理后台被授予 `scope = full_admin` 时可调用以下平台级接口（`bot_only` 凭证调用直接返回 `403`）：

- `GET / POST / PATCH / DELETE /api/oa/v1/users`：
  - `PATCH` 支持调整单人 VM/DB 配额（`max_vms`、`db_quota_mb`、`redis_quota_mb`、`max_db_instances`）；修改密码/角色或禁用账号时会自动自增 `token_version` 吊销旧 JWT；
  - 员工离职调用 `DELETE /api/oa/v1/users/{id}?force=true` 可一键级联清理其名下全部虚拟机、MySQL/Redis 实例与 OpenWrt NAT 规则。
- `GET / POST / DELETE /api/oa/v1/vms`、`GET / POST / PATCH / DELETE /api/oa/v1/nat-mappings`、`GET /api/oa/v1/audit-logs`。

完整可运行 Python SDK 示例见 [oa_client_example.py](oa_client_example.py)。
