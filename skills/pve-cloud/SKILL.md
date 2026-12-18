---
name: pve-cloud
description: 通过个人 API Key 自助管理企业内网 PVE 云主机、OpenWrt NAT 端口映射、部门 MySQL 8.0 / Redis 7 数据库（含办公网外网开关、在线扩容、改密）与查询个人密钥列表。当用户提到查看/创建/重装/启停/删除自己的 PVE 虚拟机、配置 NAT 端口转发、申请或管理 MySQL/Redis、开关数据库外网访问、重置密码时使用本 Skill。
---

# PVE 企业云主机 & 部门 MySQL/Redis 自助管理 Skill

本 Skill 允许 AI 助手代表员工调用企业内网 PVE 自助平台的**个人 API（`Authorization: Bearer pve_ak_...`）**，覆盖 OA 服务号机器人与 Web 控制台的全部个人自助能力，且严格隔离在本人名下资源内。

## 1. 首次使用配置检查

执行任何操作前，脚本 `scripts/pve_cli.py`（位于本 Skill 目录下，仅依赖 Python 3 标准库，无需安装任何第三方包）会自动按顺序读取配置：
1. 环境变量：`PVE_PORTAL_URL`（例如 `http://<PORTAL_HOST>`）与 `PVE_PORTAL_API_KEY`（`pve_ak_...`）
2. 本地配置文件：`~/.pve-cloud.env`

如果运行 `pve_cli.py` 提示未配置 `PVE_PORTAL_API_KEY`，引导员工通过以下任一方式获取密钥并写入 `~/.pve-cloud.env` 或环境变量：
- **OA 服务号快捷生成**：私聊服务号发送 `pve api 创建 my-ai`
- **Web 控制台生成**：打开平台 → 顶部「个人 API」→ 点击「创建个人 API Key」

`~/.pve-cloud.env` 示例（建议设置权限 `chmod 600 ~/.pve-cloud.env`）：
```dotenv
PVE_PORTAL_URL=http://<PORTAL_HOST>
PVE_PORTAL_API_KEY=pve_ak_请替换为你的个人密钥
```

## 2. 必须遵守的安全与资源规范

1. **高危破坏操作前必须二次确认**：执行 `vm delete`、`vm reinstall`、`db delete` 前，必须向用户明确列出目标 ID/名称及后果，获得用户明确确认后再执行。
2. **个人 API Key 权限边界**：出于安全隔离，个人 API Key **不允许**签发 Web 免密 SSO 链接，**不允许**创建/启停/删除 API Key，也**不允许**访问管理员接口；如需打开 Web 控制台或管理密钥，请引导员工通过 OA 服务号（`pve 登录` / `pve api`）或直接访问 Web 端操作。
3. **强密码合规要求**：自定义密码必须 **≥ 8 位且包含大写字母、小写字母、数字、特殊符号中的至少 3 种（不含空格或中文）**。若用户未指定密码，**省略 `--password` 参数**由服务端自动生成 14 位含全 4 类字符的强密码，并在回复中清晰展示给用户保存。
4. **合理选型，避免无脑顶上限**：
   - **虚拟机**：默认每人软上限 **5 台**（管理员可按人调额），推荐默认规格 `2核 / 4G / 60G`（单台上限 `8核 / 16G / 200G`，最低 `32G`，系统 Ubuntu 24.04）。
   - **MySQL 8.0**（最小 `1G`，`512M` 步进，总池默认 `5G`）：`1G` ≈ 15~30 万行千字文本 / 200~400 万行常规业务表（推荐起步），支持在线秒级扩容。
   - **Redis 7**（最小 `256M`，`128M` 步进，单人上限 `2G`）：`256M` ≈ 6 万行千字文本 / 80 万条缓存（推荐起步）；满载策略默认 `noeviction`（写满报错不丢数据），纯缓存场景可用 `--policy allkeys-lru`。
5. **数据库外网访问安全默认**：新创建的 MySQL / Redis **默认关闭办公网外部访问**（`allow_external=false`，仅平台内部虚拟机可通过统一地址连接）。只有当用户明确需要从办公电脑（如 Navicat / DBeaver / 本机代码）直连时，再执行 `db external <id> on`；用完后建议提醒用户可执行 `db external <id> off` 关回（连接地址不变）。

## 3. 常用命令速查（使用本 Skill 目录下的 `scripts/pve_cli.py`）

将 `<CLI>` 替换为本 Skill 目录下 `scripts/pve_cli.py` 的实际路径：

### 账号与限额
```bash
python <CLI> me                         # 查看本人信息、VM 上限与 DB 配额
python <CLI> limits                     # 查看平台资源上限
python <CLI> templates                  # 查看可用系统模板
```

### 虚拟机管理（全生命周期）
```bash
python <CLI> vm list                    # 查看全部虚拟机（含实时 CPU%、内存、磁盘占用、SSH 入口、NAT 数）
python <CLI> vm info <vm_id>            # 查看单台详情与全部 NAT 规则
python <CLI> vm create <name> --cores 2 --memory-gb 4 --disk-gb 60 --wait   # 建机并等待完成（密码留空自动生成）
python <CLI> vm job <job_id>            # 查询建机/重装异步任务进度
python <CLI> vm power <vm_id> <start|stop|shutdown|reboot>
python <CLI> vm reset-pwd <vm_id> [--password <强密码>]   # 在线通过 QGA 重置 root 密码
python <CLI> vm reinstall <vm_id> [--password <强密码>] --wait   # 重装（保留 IP 与全部 NAT）
python <CLI> vm delete <vm_id>          # 销毁虚拟机并自动清理全部 OpenWrt NAT（需先向用户确认）
```

### OpenWrt NAT 端口映射（10000~60000）
```bash
python <CLI> nat list <vm_id>
python <CLI> nat add <vm_id> <规则名> <内网端口> [--wan-port <外网端口>] [--proto tcp|udp|both]
python <CLI> nat update <vm_id> <mapping_id> [--wan-port <端口>] [--lan-port <端口>] [--proto tcp|udp|both] [--name <名称>]
python <CLI> nat delete <vm_id> <mapping_id>
```

### 部门 MySQL 8.0 / Redis 7 自助管理
```bash
python <CLI> db summary                 # 查看配额进度与全部 MySQL/Redis 实例实时用量
python <CLI> db info <inst_id>          # 查看单实例详情与连接命令
python <CLI> db create mysql 1G --name order-dev                   # 申请 1G MySQL（默认仅内网，密码自动生成）
python <CLI> db create redis 256M --name cache --policy allkeys-lru # 申请 256M Redis（纯缓存策略）
python <CLI> db external <inst_id> on   # 开启办公网外部访问（允许本机直连同一地址）
python <CLI> db external <inst_id> off  # 关闭办公网外部访问（仅保留平台内虚拟机访问，地址不变）
python <CLI> db expand <inst_id> 2G     # 在线秒级扩容（无需重启）
python <CLI> db reset-pwd <inst_id> [--password <强密码>]
python <CLI> db power <inst_id> <start|stop|restart>
python <CLI> db delete <inst_id>        # 删除实例、清理端口并释放配额（需先向用户确认）
```

### 个人 API Key 查询（只读）
```bash
python <CLI> keys list                  # 查看本人全部个人 API Key（创建/启停/删除请通过 Web 端或 OA 服务号 `pve api`）
```

## 4. 回复呈现建议
- 展示虚拟机列表时，清晰列出 `ID`、`名称`、`状态`、**实时 CPU / 内存 / 磁盘占用**、`规格`、`SSH 命令` 和 `NAT 数量`。
- 展示新建/改密结果时，明确给出连接地址、账号、新强密码及一键可复制的命令行。
- 若 API 返回错误（如端口冲突、配额不足、密码强度不够），直接将具体原因告知用户并给出可行建议（例如换端口、在线扩容、改用自动生成强密码）。
