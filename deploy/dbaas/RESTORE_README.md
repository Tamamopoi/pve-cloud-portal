# 部门 MySQL / Redis 备份与手动恢复指南

## 1. 备份策略与目录结构
- **宿主机**：`VM 205 (dept-dbaas, 192.168.100.3)`
- **备份磁盘**：独立挂在 PVE 机械盘 `local-lvm2`（200 GiB，与 SSD `local-lvm` 数据盘物理隔离），挂载点 `/backup/dbaas`
- **定时计划**：每天 **03:00** 和 **15:00** 由 `dbaas-backup.timer` 自动执行，保留最近 **7 天**
- **目录结构**：
  ```text
  /backup/dbaas/snapshots/<YYYYMMDD_HHMMSS>/
  ├── manifest.json
  └── <员工工号>/
      ├── <实例ID>_<名称>_mysql.sql.gz
      └── <实例ID>_<名称>_redis.rdb.gz
  ```

## 2. 启用异机备份（推送到其他服务器）
编辑 `VM 205` 上的 `/etc/dbaas-backup/remote.env`：
1. **推送到其他 Linux 服务器（推荐 `rsync_ssh`）**：
   - 生成免密密钥：`ssh-keygen -t ed25519 -N "" -f /etc/dbaas-backup/backup_id_ed25519`
   - 将公钥 `/etc/dbaas-backup/backup_id_ed25519.pub` 追加到目标服务器 `~/.ssh/authorized_keys`
   - 在 `/etc/dbaas-backup/remote.env` 中设置 `REMOTE_MODE="rsync_ssh"` 和 `REMOTE_RSYNC_TARGET="user@目标IP:/备份目录"`
2. **推送到 NAS / Windows 共享（`mount`）**：挂载 SMB/NFS 后设置 `REMOTE_MODE="mount"` 与 `REMOTE_MOUNT_DIR`
3. **推送到 MinIO / S3（`rclone`）**：`rclone config` 后设置 `REMOTE_MODE="rclone"` 与 `REMOTE_RCLONE_TARGET`
4. 手动测试：`systemctl start dbaas-backup.service` 或在门户「管理后台 → 数据库与备份」点击「立即手动备份」。

## 3. 手动恢复步骤

### 恢复 MySQL 实例
1. 在门户或原实例中准备好目标 MySQL 实例（获取端口与 root 密码）。
2. 解压并导入备份 SQL（可恢复至原实例，也可导入至新建的 MySQL 实例）：
   ```bash
   gunzip -c /backup/dbaas/snapshots/<快照时间>/<工号>/<ID>_<名称>_mysql.sql.gz \
     | mysql -h <OPENWRT_WAN_IP> -P <端口> -u root -p
   ```

### 恢复 Redis 实例
1. 先在门户或 `VM 205` 上停止目标 Redis 容器：`docker stop dbaas-inst-<目标ID>`
2. 解压覆盖 `dump.rdb`：
   ```bash
   gunzip -c /backup/dbaas/snapshots/<快照时间>/<工号>/<ID>_<名称>_redis.rdb.gz \
     > /data/dbaas/dbaas_<目标ID>/dump.rdb
   ```
3. 重新启动容器：`docker start dbaas-inst-<目标ID>`
