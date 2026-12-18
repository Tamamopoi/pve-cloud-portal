#!/usr/bin/env bash
# =============================================================================
# 热更新已部署的 Portal 后端与前端（零数据丢失，保留 /etc/pve-portal/.env 与 SQLite DB）
# 用法（在开发机或 PVE 宿主机执行）：
#   bash deploy/scripts/upgrade-portal.sh <OPENWRT_WAN_IP> [SSH_PORT=2222]
# 示例：
#   bash deploy/scripts/upgrade-portal.sh 10.0.0.20 2222
# =============================================================================
set -euo pipefail

PORTAL_HOST="${1:?请提供 Portal 地址，例: bash deploy/scripts/upgrade-portal.sh 10.0.0.20 2222}"
SSH_PORT="${2:-2222}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

if [[ ! -f "${PROJECT_ROOT}/frontend/dist/index.html" ]]; then
  echo "[1/4] 构建前端静态产物..."
  (cd "${PROJECT_ROOT}/frontend" && npm ci && npm run build)
fi

echo "[2/4] 打包后端与前端产物..."
TMP_TGZ="/tmp/pve-portal-upgrade-$$.tar.gz"
trap 'rm -f "$TMP_TGZ"' EXIT
tar --exclude='node_modules' --exclude='__pycache__' --exclude='*.pyc' \
  -czf "$TMP_TGZ" -C "$PROJECT_ROOT" backend/app backend/requirements.txt frontend/dist deploy skills

echo "[3/4] 上传并热重启 pve-portal 服务 (${PORTAL_HOST}:${SSH_PORT})..."
scp -q -P "$SSH_PORT" "$TMP_TGZ" "root@${PORTAL_HOST}:/tmp/portal_upgrade.tar.gz"
ssh -n -p "$SSH_PORT" "root@${PORTAL_HOST}" '
  set -euo pipefail
  rm -rf /opt/pve-portal/backend/app /opt/pve-portal/frontend/dist /opt/pve-portal/deploy /opt/pve-portal/skills
  tar -xzf /tmp/portal_upgrade.tar.gz -C /opt/pve-portal
  rm -f /tmp/portal_upgrade.tar.gz
  /opt/pve-portal/venv/bin/pip install -q -r /opt/pve-portal/backend/requirements.txt
  install -m 644 /opt/pve-portal/deploy/nginx.conf /etc/nginx/sites-available/pve-portal
  install -m 644 /opt/pve-portal/deploy/pve-portal.service /etc/systemd/system/pve-portal.service
  id -u pve-portal >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin -d /opt/pve-portal pve-portal
  chown -R root:root /opt/pve-portal
  chown -R pve-portal:pve-portal /var/lib/pve-portal
  chmod 750 /var/lib/pve-portal
  chown root:pve-portal /etc/pve-portal /etc/pve-portal/.env
  chmod 750 /etc/pve-portal
  chmod 640 /etc/pve-portal/.env
  if [[ -f /etc/pve-portal/dbaas_id_ed25519 ]]; then
    chown pve-portal:pve-portal /etc/pve-portal/dbaas_id_ed25519
    chmod 600 /etc/pve-portal/dbaas_id_ed25519
  fi
  nginx -t && systemctl reload nginx
  systemctl daemon-reload
  systemctl restart pve-portal
  sleep 2
  systemctl is-active pve-portal nginx
'

echo "[4/4] 健康检查..."
curl -fsS "http://${PORTAL_HOST}/api/health" && echo ""
echo "热更新完成！"
