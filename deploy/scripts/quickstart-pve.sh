#!/usr/bin/env bash
# =============================================================================
# PVE 自助云主机 + 部门 MySQL/Redis 平台 · 一键从零部署脚本（在 PVE 宿主机以 root 运行）
#
# 前提：仅需一台 Proxmox VE 8/9 宿主机的 root 权限，并将本仓库（含已构建的 frontend/dist
# 或可联网构建）解压至 PVE 宿主机任意目录。
#
# 用法：
#   cp deploy/quickstart.conf.example deploy/quickstart.conf
#   vim deploy/quickstart.conf
#   bash deploy/scripts/quickstart-pve.sh deploy/quickstart.conf
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
CONF_FILE="${1:-${PROJECT_ROOT}/deploy/quickstart.conf}"

if [[ ! -f "$CONF_FILE" ]]; then
  echo "ERROR: 找不到配置文件: ${CONF_FILE}" >&2
  echo "请先执行: cp deploy/quickstart.conf.example deploy/quickstart.conf && vim deploy/quickstart.conf" >&2
  exit 1
fi

# shellcheck disable=SC1090
source "$CONF_FILE"

PVE_NODE="${PVE_NODE:-$(hostname -s)}"
SECRETS_DIR="/root/.pve-portal-secrets"
WORK_DIR="/tmp/pve-portal-quickstart"
mkdir -p "$SECRETS_DIR" "$WORK_DIR"
chmod 700 "$SECRETS_DIR"

log()  { echo -e "\n\033[1;36m[$(date +%H:%M:%S)] === $* ===\033[0m"; }
warn() { echo -e "\033[1;33m[WARN] $*\033[0m"; }
die()  { echo -e "\033[1;31m[ERROR] $*\033[0m" >&2; exit 1; }

gen_strong_pwd() {
  local len="${1:-14}"
  python3 - "$len" <<'PY'
import secrets, sys
n = max(int(sys.argv[1]), 12)
up, lo, dg, sp = "ABCDEFGHJKLMNPQRSTUVWXYZ", "abcdefghijkmnopqrstuvwxyz", "23456789", "!#%^&*-_=+"
all_c = up + lo + dg + sp
chars = [secrets.choice(up), secrets.choice(lo), secrets.choice(dg), secrets.choice(sp)]
chars += [secrets.choice(all_c) for _ in range(n - 4)]
secrets.SystemRandom().shuffle(chars)
print("".join(chars))
PY
}

gen_hex() {
  python3 -c "import secrets; print(secrets.token_hex($1))"
}

# =============================================================================
# Stage 0: 环境预检
# =============================================================================
log "Stage 0/6: 检查 Proxmox VE 环境与依赖"
[[ "$(id -u)" == "0" ]] || die "请使用 root 身份在 Proxmox VE 宿主机运行本脚本"
command -v qm >/dev/null 2>&1 || die "未检测到 qm 命令，请在 Proxmox VE 宿主机上运行"
command -v pvesm >/dev/null 2>&1 || die "未检测到 pvesm 命令"
command -v pveum >/dev/null 2>&1 || die "未检测到 pveum 命令"

pvesm status | awk '{print $1}' | grep -qx "$SYSTEM_STORAGE" || die "存储池 SYSTEM_STORAGE=${SYSTEM_STORAGE} 不存在（请用 pvesm status 核对）"
pvesm status | awk '{print $1}' | grep -qx "$VM_STORAGE" || die "存储池 VM_STORAGE=${VM_STORAGE} 不存在"
if [[ "${ENABLE_DBAAS}" == "true" ]]; then
  pvesm status | awk '{print $1}' | grep -qx "$BACKUP_STORAGE" || die "存储池 BACKUP_STORAGE=${BACKUP_STORAGE} 不存在"
fi

# Install helper tools on PVE host if missing
NEED_PKGS=()
for cmd_pkg in "virt-customize:libguestfs-tools" "curl:curl" "python3:python3" "parted:parted" "jq:jq"; do
  c="${cmd_pkg%%:*}"; p="${cmd_pkg##*:}"
  command -v "$c" >/dev/null 2>&1 || NEED_PKGS+=("$p")
done
if [[ "${#NEED_PKGS[@]}" -gt 0 ]]; then
  log "安装 PVE 宿主机辅助工具: ${NEED_PKGS[*]}"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq "${NEED_PKGS[@]}"
fi

# Ensure PVE host has an SSH key for managing internal VMs cleanly
if [[ ! -f /root/.ssh/id_ed25519 ]]; then
  ssh-keygen -t ed25519 -N "" -f /root/.ssh/id_ed25519 >/dev/null
fi
PVE_HOST_PUBKEY="$(cat /root/.ssh/id_ed25519.pub)"

# =============================================================================
# Stage 1: 创建隔离内网网桥 vmbr1（幂等，不中断 vmbr0）
# =============================================================================
log "Stage 1/6: 检查并创建隔离网桥 ${LAN_BRIDGE}"
if ! grep -qE "^iface ${LAN_BRIDGE} " /etc/network/interfaces; then
  cat >> /etc/network/interfaces <<EOF

auto ${LAN_BRIDGE}
iface ${LAN_BRIDGE} inet manual
	bridge-ports none
	bridge-stp off
	bridge-fd 0
	# Managed by PVE Portal Quickstart (Internal NAT LAN)
EOF
  if command -v ifreload >/dev/null 2>&1; then
    ifreload -a
  else
    ifup "${LAN_BRIDGE}"
  fi
  echo "已创建并启用网桥 ${LAN_BRIDGE}"
else
  ip link show "${LAN_BRIDGE}" >/dev/null 2>&1 || ifup "${LAN_BRIDGE}" || true
  echo "网桥 ${LAN_BRIDGE} 已存在，跳过创建"
fi

# Enable PVE Cluster Firewall (policy ACCEPT) so employee VMs enforce NIC-level IP/MAC anti-spoofing
mkdir -p /etc/pve/firewall
if [[ ! -f /etc/pve/firewall/cluster.fw ]]; then
  cat > /etc/pve/firewall/cluster.fw <<'FWEOF'
[OPTIONS]
enable: 1
policy_in: ACCEPT
policy_out: ACCEPT
FWEOF
  echo "已启用 PVE Cluster Firewall（默认全放行，仅对开启 firewall=1 的员工 VM 强制 IP/MAC 防欺骗）"
fi

# =============================================================================
# Stage 2: 制作 Ubuntu 24.04 LTS Cloud-Init 模板 (TEMPLATE_VMID)
# =============================================================================
log "Stage 2/6: 准备 Ubuntu 24.04 Cloud-Init 模板 (VM ${TEMPLATE_VMID})"
if qm status "${TEMPLATE_VMID}" >/dev/null 2>&1; then
  echo "VM ${TEMPLATE_VMID} 已存在，跳过模板制作（如需重建请先手动清理）"
else
  UBU_IMG="${WORK_DIR}/ubuntu-24.04-cloudimg.img"
  if [[ ! -f "$UBU_IMG" ]]; then
    echo "下载 Ubuntu 24.04 Cloud Image..."
    curl -fL --retry 3 "$UBUNTU_IMG_URL" -o "$UBU_IMG" || curl -fL --retry 3 "$UBUNTU_IMG_FALLBACK_URL" -o "$UBU_IMG"
  fi

  cp -f "$UBU_IMG" "${WORK_DIR}/ubuntu-patched.img"
  echo "通过 virt-customize 注入 qemu-guest-agent、OpenSSH root 登录与强密码 PAM 策略..."
  virt-customize -a "${WORK_DIR}/ubuntu-patched.img" \
    --install qemu-guest-agent,openssh-server,libpam-pwquality \
    --run-command 'sed -i "s/^#*PermitRootLogin.*/PermitRootLogin yes/" /etc/ssh/sshd_config' \
    --run-command 'sed -i "s/^#*PasswordAuthentication.*/PasswordAuthentication yes/" /etc/ssh/sshd_config' \
    --run-command 'rm -f /etc/ssh/sshd_config.d/60-cloudimg-settings.conf' \
    --run-command 'printf "PermitRootLogin yes\nPasswordAuthentication yes\n" > /etc/ssh/sshd_config.d/99-pve-portal.conf' \
    --run-command 'printf "disable_root: false\nssh_pwauth: true\n" > /etc/cloud/cloud.cfg.d/99-pve-portal.cfg' \
    --run-command 'printf "minlen = 8\nminclass = 3\nenforce_for_root\nretry = 3\n" > /etc/security/pwquality.conf' \
    --run-command 'grep -q enforce_for_root /etc/pam.d/common-password || sed -i "s/\(pam_pwquality\.so.*\)/\1 enforce_for_root/" /etc/pam.d/common-password' \
    --run-command 'systemctl enable qemu-guest-agent ssh' \
    --run-command 'truncate -s 0 /etc/machine-id'

  qm create "${TEMPLATE_VMID}" --name ubuntu-2404-cloudinit-tpl \
    --memory 4096 --cores 2 --cpu host \
    --net0 "virtio,bridge=${LAN_BRIDGE}" \
    --scsihw virtio-scsi-single \
    --ostype l26 --agent enabled=1 --vga std --serial0 socket

  qm importdisk "${TEMPLATE_VMID}" "${WORK_DIR}/ubuntu-patched.img" "${SYSTEM_STORAGE}" >/dev/null
  qm set "${TEMPLATE_VMID}" \
    --scsi0 "${SYSTEM_STORAGE}:vm-${TEMPLATE_VMID}-disk-0,discard=on,ssd=1" \
    --ide2 "${SYSTEM_STORAGE}:cloudinit" \
    --boot order=scsi0 \
    --ciuser root --ciupgrade 0
  qm resize "${TEMPLATE_VMID}" scsi0 32G
  qm template "${TEMPLATE_VMID}"
  rm -f "${WORK_DIR}/ubuntu-patched.img"
  echo "Ubuntu 24.04 Cloud-Init 模板 VM ${TEMPLATE_VMID} 创建完成"
fi

# =============================================================================
# Stage 3: 部署 OpenWrt NAT 网关 (OPENWRT_VMID) 并锁死 WAN 管理口
# =============================================================================
log "Stage 3/6: 部署 OpenWrt NAT 网关 (VM ${OPENWRT_VMID}, WAN=${OPENWRT_WAN_IP})"
OPENWRT_PWD_FILE="${SECRETS_DIR}/openwrt_root_password.txt"
if [[ -f "$OPENWRT_PWD_FILE" ]]; then
  OPENWRT_PASSWORD="$(cat "$OPENWRT_PWD_FILE")"
else
  OPENWRT_PASSWORD="$(gen_strong_pwd 14)"
  printf '%s\n' "$OPENWRT_PASSWORD" > "$OPENWRT_PWD_FILE"
  chmod 600 "$OPENWRT_PWD_FILE"
fi

if qm status "${OPENWRT_VMID}" >/dev/null 2>&1; then
  echo "VM ${OPENWRT_VMID} 已存在，跳过 OpenWrt 创建"
else
  OW_GZ="${WORK_DIR}/openwrt.img.gz"
  OW_IMG="${WORK_DIR}/openwrt.img"
  if [[ ! -f "$OW_IMG" ]]; then
    echo "下载 OpenWrt ${OPENWRT_VERSION} x86/64 ext4 镜像..."
    curl -fL --retry 3 "$OPENWRT_IMG_URL" -o "$OW_GZ" || curl -fL --retry 3 "$OPENWRT_IMG_FALLBACK_URL" -o "$OW_GZ"
    gunzip -fc "$OW_GZ" > "$OW_IMG"
  fi
  qemu-img resize -f raw "$OW_IMG" 2G

  # Pre-configure OpenWrt UCI inside rootfs before first boot (WAN static + LAN 192.168.100.1 + WAN lockdown + Portal DNAT)
  LOOP_DEV=$(losetup -Pf --show "$OW_IMG")
  parted -s "$LOOP_DEV" resizepart 2 100% || true
  partprobe "$LOOP_DEV" || true
  e2fsck -fy "${LOOP_DEV}p2" || true
  resize2fs "${LOOP_DEV}p2" || true

  OW_MNT="${WORK_DIR}/ow_mnt"
  mkdir -p "$OW_MNT"
  mount "${LOOP_DEV}p2" "$OW_MNT"

  cat > "${OW_MNT}/etc/uci-defaults/99-pve-portal-init" <<EOF
#!/bin/sh
# 1. Network: WAN on eth0 (${OPENWRT_WAN_IP}/${WAN_PREFIX}), LAN on eth1 (${LAN_SUBNET_PREFIX}.1/24)
uci set network.wan=interface
uci set network.wan.device='eth0'
uci set network.wan.proto='static'
uci set network.wan.ipaddr='${OPENWRT_WAN_IP}/${WAN_PREFIX}'
uci set network.wan.gateway='${WAN_GATEWAY}'
uci -q delete network.wan.dns || true
for d in ${WAN_DNS}; do uci add_list network.wan.dns="\$d"; done
uci -q delete network.wan6 || true

uci -q delete network.@device[0].ports || true
uci add_list network.@device[0].ports='eth1'
uci set network.lan.ipaddr='${LAN_SUBNET_PREFIX}.1'
uci set network.lan.netmask='255.255.255.0'
uci commit network

# 2. DHCP on LAN only (100..249); static pool .10~.99 reserved for VMs
uci set dhcp.lan.start='100'
uci set dhcp.lan.limit='150'
uci set dhcp.lan.leasetime='12h'
uci set dhcp.wan.ignore='1'
uci -q delete dhcp.@dnsmasq[0].interface || true
uci add_list dhcp.@dnsmasq[0].interface='lan'
uci set dhcp.@dnsmasq[0].localservice='1'
uci commit dhcp

# 3. Lock down ALL WAN inbound access (LAN-only management)
uci set firewall.@zone[1].input='DROP'
uci set firewall.@zone[1].forward='REJECT'
uci set firewall.@zone[1].masq='1'
i=0
while uci -q get firewall.@rule[\$i] >/dev/null 2>&1; do
  if [ "\$(uci -q get firewall.@rule[\$i].src)" = "wan" ]; then
    uci set firewall.@rule[\$i].enabled='0'
  fi
  i=\$((i+1))
done

# 4. Bind Dropbear SSH & uHTTPd strictly to LAN
uci set dropbear.@dropbear[0].Interface='lan'
uci commit dropbear
uci -q delete uhttpd.main.listen_http || true
uci -q delete uhttpd.main.listen_https || true
uci add_list uhttpd.main.listen_http='${LAN_SUBNET_PREFIX}.1:80'
uci commit uhttpd

# 5. Platform DNAT for Portal Web (:80) & Portal SSH (:2222)
uci set firewall.pve_portal_http=redirect
uci set firewall.pve_portal_http.name='PVE-Portal-HTTP'
uci set firewall.pve_portal_http.src='wan'
uci set firewall.pve_portal_http.src_dport='80'
uci set firewall.pve_portal_http.dest='lan'
uci set firewall.pve_portal_http.dest_ip='${LAN_SUBNET_PREFIX}.2'
uci set firewall.pve_portal_http.dest_port='80'
uci set firewall.pve_portal_http.proto='tcp'
uci set firewall.pve_portal_http.target='DNAT'
uci set firewall.pve_portal_http.reflection='1'

uci set firewall.pve_portal_ssh=redirect
uci set firewall.pve_portal_ssh.name='PVE-Portal-SSH'
uci set firewall.pve_portal_ssh.src='wan'
uci set firewall.pve_portal_ssh.src_dport='2222'
uci set firewall.pve_portal_ssh.dest='lan'
uci set firewall.pve_portal_ssh.dest_ip='${LAN_SUBNET_PREFIX}.2'
uci set firewall.pve_portal_ssh.dest_port='22'
uci set firewall.pve_portal_ssh.proto='tcp'
uci set firewall.pve_portal_ssh.target='DNAT'
uci set firewall.pve_portal_ssh.reflection='1'
uci commit firewall

# 6. Set root password
printf '%s\n%s\n' '${OPENWRT_PASSWORD}' '${OPENWRT_PASSWORD}' | passwd root >/dev/null 2>&1 || true
exit 0
EOF
  chmod +x "${OW_MNT}/etc/uci-defaults/99-pve-portal-init"
  umount "$OW_MNT"
  losetup -d "$LOOP_DEV"

  qm create "${OPENWRT_VMID}" --name openwrt \
    --cores "${OPENWRT_CORES}" --cpu host --memory "${OPENWRT_MEMORY_MB}" \
    --net0 "virtio,bridge=${WAN_BRIDGE}" \
    --net1 "virtio,bridge=${LAN_BRIDGE}" \
    --ostype l26 --agent enabled=1 --onboot 1 --startup "order=1"
  qm importdisk "${OPENWRT_VMID}" "$OW_IMG" "${SYSTEM_STORAGE}" >/dev/null
  qm set "${OPENWRT_VMID}" --virtio0 "${SYSTEM_STORAGE}:vm-${OPENWRT_VMID}-disk-0" --boot order=virtio0
  qm start "${OPENWRT_VMID}"
  echo "OpenWrt VM ${OPENWRT_VMID} 已启动，等待网络就绪..."
  sleep 15
fi

# =============================================================================
# Stage 4: 创建 PVE 专用账号/Token + 部署 Portal (PORTAL_VMID)
# =============================================================================
log "Stage 4/6: 配置 PVE API 专用凭证并部署 Portal (VM ${PORTAL_VMID})"
PVE_API_PWD_FILE="${SECRETS_DIR}/pve_api_password.txt"
PVE_TOK_FILE="${SECRETS_DIR}/pve_token_secret.txt"

if ! pveum user list | grep -q "pve-portal@pve"; then
  PVE_API_PASSWORD="$(gen_strong_pwd 16)"
  printf '%s\n' "$PVE_API_PASSWORD" > "$PVE_API_PWD_FILE"
  chmod 600 "$PVE_API_PWD_FILE"
  pveum user add pve-portal@pve --password "$PVE_API_PASSWORD" --comment "PVE Portal Service Account"
  pveum acl modify / --users pve-portal@pve --roles Administrator
else
  PVE_API_PASSWORD="$(cat "$PVE_API_PWD_FILE" 2>/dev/null || echo '')"
fi

if [[ ! -f "$PVE_TOK_FILE" ]]; then
  pveum user token remove pve-portal@pve portal >/dev/null 2>&1 || true
  PVE_TOKEN_SECRET="$(pveum user token add pve-portal@pve portal --privsep 0 --output-format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["value"])')"
  printf '%s\n' "$PVE_TOKEN_SECRET" > "$PVE_TOK_FILE"
  chmod 600 "$PVE_TOK_FILE"
else
  PVE_TOKEN_SECRET="$(cat "$PVE_TOK_FILE")"
fi

PORTAL_ROOT_PWD="$(gen_strong_pwd 14)"
ADMIN_INIT_PWD="$(gen_strong_pwd 14)"
JWT_SECRET="$(gen_hex 32)"
SECRET_ENCRYPTION_KEY="$(gen_hex 32)"
OA_TOKEN="oa_$(gen_hex 24)"
OA_HMAC_SECRET="$(gen_hex 32)"

if ! qm status "${PORTAL_VMID}" >/dev/null 2>&1; then
  printf '%s\n' "$PORTAL_ROOT_PWD" > "${SECRETS_DIR}/vm${PORTAL_VMID}_root_password.txt"
  chmod 600 "${SECRETS_DIR}/vm${PORTAL_VMID}_root_password.txt"

  qm clone "${TEMPLATE_VMID}" "${PORTAL_VMID}" --name pve-portal --full 1 --storage "${SYSTEM_STORAGE}"
  qm set "${PORTAL_VMID}" \
    --sockets 1 --cores "${PORTAL_CORES}" --cpu host --memory "${PORTAL_MEMORY_MB}" \
    --net0 "virtio,bridge=${LAN_BRIDGE}" \
    --ipconfig0 "ip=${LAN_SUBNET_PREFIX}.2/24,gw=${LAN_SUBNET_PREFIX}.1" \
    --nameserver "${WAN_DNS}" \
    --ciuser root --cipassword "${PORTAL_ROOT_PWD}" \
    --onboot 1 --startup "order=2,up=10" --agent enabled=1
  if (( PORTAL_DISK_GB > 32 )); then
    qm resize "${PORTAL_VMID}" scsi0 "${PORTAL_DISK_GB}G"
  fi
  qm start "${PORTAL_VMID}"
  for i in $(seq 1 60); do
    qm agent "${PORTAL_VMID}" ping >/dev/null 2>&1 && break
    sleep 2
  done
fi

# Authorize PVE host SSH key on Portal VM & create VM 203 -> VM 205 keypair
PORTAL_DBAAS_PUB=$(qm guest exec "${PORTAL_VMID}" -- bash -c "
  mkdir -p /root/.ssh /etc/pve-portal /opt/pve-portal /var/lib/pve-portal
  chmod 700 /root/.ssh /etc/pve-portal
  grep -qxF '${PVE_HOST_PUBKEY}' /root/.ssh/authorized_keys 2>/dev/null || echo '${PVE_HOST_PUBKEY}' >> /root/.ssh/authorized_keys
  chmod 600 /root/.ssh/authorized_keys
  if [ ! -f /etc/pve-portal/dbaas_id_ed25519 ]; then
    ssh-keygen -t ed25519 -N '' -f /etc/pve-portal/dbaas_id_ed25519 >/dev/null
  fi
  chmod 600 /etc/pve-portal/dbaas_id_ed25519
  cat /etc/pve-portal/dbaas_id_ed25519.pub
" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d.get("exitcode")==0, d; print(d["out-data"].strip())')

PROTECTED_LIST="${PORTAL_VMID},${OPENWRT_VMID},${TEMPLATE_VMID}"
[[ "${ENABLE_DBAAS}" == "true" ]] && PROTECTED_LIST="${PROTECTED_LIST},${DBAAS_VMID}"
[[ -n "${EXTRA_PROTECTED_VMIDS}" ]] && PROTECTED_LIST="${PROTECTED_LIST},${EXTRA_PROTECTED_VMIDS}"

# Pack application code (exclude node_modules & .git)
BUNDLE_TGZ="${WORK_DIR}/portal_bundle.tar.gz"
tar --exclude='node_modules' --exclude='__pycache__' --exclude='.git' --exclude='*.pyc' \
  -czf "$BUNDLE_TGZ" -C "$PROJECT_ROOT" backend frontend deploy skills

scp -P 2222 -o StrictHostKeyChecking=no "$BUNDLE_TGZ" "root@${OPENWRT_WAN_IP}:/tmp/portal_bundle.tar.gz"

cat > "${WORK_DIR}/portal.env" <<EOF
APP_NAME=PVE Cloud Self-Service Portal
APP_ENV=production
DATABASE_URL=sqlite:////var/lib/pve-portal/portal.db
JWT_SECRET=${JWT_SECRET}
JWT_EXPIRE_HOURS=24
SECRET_ENCRYPTION_KEY=${SECRET_ENCRYPTION_KEY}
PVE_HOST=https://${PVE_HOST_IP}:${PVE_API_PORT}
PVE_NODE=${PVE_NODE}
PVE_VERIFY_SSL=false
PVE_API_USER=pve-portal@pve
PVE_API_PASSWORD=${PVE_API_PASSWORD}
PVE_TOKEN_ID=pve-portal@pve!portal
PVE_TOKEN_SECRET=${PVE_TOKEN_SECRET}
OPENWRT_HOST=${LAN_SUBNET_PREFIX}.1
OPENWRT_PORT=22
OPENWRT_USER=root
OPENWRT_PASSWORD=${OPENWRT_PASSWORD}
OPENWRT_WAN_IP=${OPENWRT_WAN_IP}
PORTAL_PUBLIC_URL=http://${OPENWRT_WAN_IP}
VM_STORAGE=${VM_STORAGE}
VM_BRIDGE=${LAN_BRIDGE}
VM_GATEWAY=${LAN_SUBNET_PREFIX}.1
VM_DNS=${LAN_SUBNET_PREFIX}.1
VM_MAX_CORES=${VM_MAX_CORES}
VM_MAX_MEMORY_MB=${VM_MAX_MEMORY_MB}
VM_MIN_DISK_GB=${VM_MIN_DISK_GB}
VM_MAX_DISK_GB=${VM_MAX_DISK_GB}
VM_DEFAULT_MAX_PER_USER=5
PVE_VM_FIREWALL_ENABLED=true
VM_LAN_PREFIX=${LAN_SUBNET_PREFIX}.
PROTECTED_VMIDS=${PROTECTED_LIST}
DBAAS_HOST=${LAN_SUBNET_PREFIX}.3
DBAAS_SSH_KEY_PATH=/etc/pve-portal/dbaas_id_ed25519
DBAAS_DEFAULT_TOTAL_QUOTA_MB=${DBAAS_DEFAULT_TOTAL_QUOTA_MB}
DBAAS_DEFAULT_REDIS_QUOTA_MB=${DBAAS_DEFAULT_REDIS_QUOTA_MB}
DBAAS_DEFAULT_MAX_INSTANCES=${DBAAS_DEFAULT_MAX_INSTANCES}
INITIAL_ADMIN_USERNAME=admin
INITIAL_ADMIN_PASSWORD=${ADMIN_INIT_PWD}
INITIAL_OA_CLIENT_NAME=company-oa
INITIAL_OA_CLIENT_SCOPE=bot_only
INITIAL_OA_TOKEN=${OA_TOKEN}
INITIAL_OA_HMAC_SECRET=${OA_HMAC_SECRET}
EOF
chmod 600 "${WORK_DIR}/portal.env"

# Only overwrite .env on Portal if not already present (idempotent!)
ssh -n -p 2222 -o StrictHostKeyChecking=no "root@${OPENWRT_WAN_IP}" "test -f /etc/pve-portal/.env" || \
  scp -P 2222 -o StrictHostKeyChecking=no "${WORK_DIR}/portal.env" "root@${OPENWRT_WAN_IP}:/etc/pve-portal/.env"

ssh -p 2222 -o StrictHostKeyChecking=no "root@${OPENWRT_WAN_IP}" bash -s <<INNER
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
timedatectl set-timezone '${TIMEZONE}' || true
chmod 600 /etc/pve-portal/.env
apt-get update -qq
apt-get install -y -qq python3-venv python3-pip nginx sqlite3 curl

tar -xzf /tmp/portal_bundle.tar.gz -C /opt/pve-portal
rm -f /tmp/portal_bundle.tar.gz

if [[ ! -d /opt/pve-portal/venv ]]; then
  python3 -m venv /opt/pve-portal/venv
fi
/opt/pve-portal/venv/bin/pip install -q --upgrade pip
/opt/pve-portal/venv/bin/pip install -q -r /opt/pve-portal/backend/requirements.txt

# Build frontend only if dist/ was not pre-packaged
if [[ ! -f /opt/pve-portal/frontend/dist/index.html ]]; then
  if ! command -v npm >/dev/null 2>&1; then
    apt-get install -y -qq nodejs npm
  fi
  (cd /opt/pve-portal/frontend && npm ci && npm run build)
fi

install -m 644 /opt/pve-portal/deploy/nginx.conf /etc/nginx/sites-available/pve-portal
ln -sf /etc/nginx/sites-available/pve-portal /etc/nginx/sites-enabled/pve-portal
rm -f /etc/nginx/sites-enabled/default
nginx -t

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
systemctl daemon-reload
systemctl enable --now pve-portal nginx
systemctl restart pve-portal nginx
INNER

# =============================================================================
# Stage 5: 部署部门 MySQL / Redis 自助宿主机 (DBAAS_VMID)
# =============================================================================
if [[ "${ENABLE_DBAAS}" == "true" ]]; then
  log "Stage 5/6: 部署部门 MySQL / Redis 宿主机 (VM ${DBAAS_VMID})"
  if ! qm status "${DBAAS_VMID}" >/dev/null 2>&1; then
    DBAAS_ROOT_PWD="$(gen_strong_pwd 14)"
    printf '%s\n' "$DBAAS_ROOT_PWD" > "${SECRETS_DIR}/vm${DBAAS_VMID}_root_password.txt"
    chmod 600 "${SECRETS_DIR}/vm${DBAAS_VMID}_root_password.txt"

    qm clone "${TEMPLATE_VMID}" "${DBAAS_VMID}" --name dept-dbaas --full 1 --storage "${SYSTEM_STORAGE}"
    qm set "${DBAAS_VMID}" \
      --sockets 1 --cores "${DBAAS_CORES}" --cpu host --numa 1 --memory "${DBAAS_MEMORY_MB}" \
      --net0 "virtio,bridge=${LAN_BRIDGE}" \
      --ipconfig0 "ip=${LAN_SUBNET_PREFIX}.3/24,gw=${LAN_SUBNET_PREFIX}.1" \
      --nameserver "${WAN_DNS}" \
      --ciuser root --cipassword "${DBAAS_ROOT_PWD}" \
      --onboot 1 --startup "order=3,up=10" --agent enabled=1 \
      --scsi1 "${SYSTEM_STORAGE}:${DBAAS_DATA_GB},discard=on,ssd=1" \
      --scsi2 "${BACKUP_STORAGE}:${DBAAS_BACKUP_GB}"
    qm start "${DBAAS_VMID}"
    for i in $(seq 1 60); do
      qm agent "${DBAAS_VMID}" ping >/dev/null 2>&1 && break
      sleep 2
    done
  fi

  # Authorize Portal's SSH key on DBaaS VM
  qm guest exec "${DBAAS_VMID}" -- bash -c "
    mkdir -p /root/.ssh && chmod 700 /root/.ssh
    grep -qxF '${PORTAL_DBAAS_PUB}' /root/.ssh/authorized_keys 2>/dev/null || echo '${PORTAL_DBAAS_PUB}' >> /root/.ssh/authorized_keys
    chmod 600 /root/.ssh/authorized_keys
  " >/dev/null

  # Configure DBaaS VM via Portal SSH hop
  ssh -p 2222 -o StrictHostKeyChecking=no "root@${OPENWRT_WAN_IP}" bash -s <<INNER
set -euo pipefail
scp -i /etc/pve-portal/dbaas_id_ed25519 -o StrictHostKeyChecking=no -r /opt/pve-portal/deploy/dbaas "root@${LAN_SUBNET_PREFIX}.3:/tmp/dbaas_stage"
ssh -i /etc/pve-portal/dbaas_id_ed25519 -o StrictHostKeyChecking=no "root@${LAN_SUBNET_PREFIX}.3" "TZ_VAL='${TIMEZONE}' bash -s" <<'DBAAS_EOF'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
timedatectl set-timezone "\${TZ_VAL:-Asia/Shanghai}" || true
apt-get update -qq
apt-get install -y -qq docker.io xfsprogs mysql-client redis-tools rsync rclone libpam-pwquality jq curl

mkdir -p /data/dbaas /backup/dbaas/snapshots /etc/dbaas/instances /etc/dbaas-backup
chmod 700 /etc/dbaas /etc/dbaas/instances /backup/dbaas /backup/dbaas/snapshots

# Mount scsi1 (/dev/sdb) as XFS with prjquota and scsi2 (/dev/sdc) as ext4 backup disk
if [[ -b /dev/sdb ]] && ! mountpoint -q /data/dbaas; then
  blkid /dev/sdb | grep -q 'TYPE="xfs"' || mkfs.xfs -f /dev/sdb
  U1=\$(blkid -s UUID -o value /dev/sdb)
  grep -q "\$U1" /etc/fstab || echo "UUID=\${U1} /data/dbaas xfs defaults,noatime,prjquota 0 2" >> /etc/fstab
  mount /data/dbaas
fi
if [[ -b /dev/sdc ]] && ! mountpoint -q /backup/dbaas; then
  blkid /dev/sdc | grep -q 'TYPE="ext4"' || mkfs.ext4 -F /dev/sdc
  U2=\$(blkid -s UUID -o value /dev/sdc)
  grep -q "\$U2" /etc/fstab || echo "UUID=\${U2} /backup/dbaas ext4 defaults,noatime 0 2" >> /etc/fstab
  mount /backup/dbaas
  mkdir -p /backup/dbaas/snapshots
  chmod 700 /backup/dbaas /backup/dbaas/snapshots
fi
touch /etc/projects /etc/projid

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
systemctl enable --now docker
systemctl restart docker

for img in "redis:7-alpine" "mysql:8.0"; do
  docker image inspect "\$img" >/dev/null 2>&1 || docker pull "\$img"
done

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
DBAAS_EOF
INNER
else
  log "Stage 5/6: ENABLE_DBAAS=false，跳过 DBaaS 宿主机部署"
fi

# =============================================================================
# Stage 6: 健康检查与凭证汇总
# =============================================================================
log "Stage 6/6: 健康检查与凭证输出"
curl -fsS "http://${OPENWRT_WAN_IP}/api/health" && echo ""

cat > "${SECRETS_DIR}/credentials.txt" <<EOF
# PVE 自助云主机平台 · 初始化凭证（请妥善保管，勿上传至 Git）
Portal Web URL   : http://${OPENWRT_WAN_IP}/
Swagger API Docs : http://${OPENWRT_WAN_IP}/docs
Portal SSH       : ssh -p 2222 root@${OPENWRT_WAN_IP}

Admin Username   : admin
Admin Password   : ${ADMIN_INIT_PWD}

OA Client Name   : company-oa
OA Bearer Token  : ${OA_TOKEN}
OA HMAC Secret   : ${OA_HMAC_SECRET}

OpenWrt LAN IP   : ${LAN_SUBNET_PREFIX}.1 (WAN 已完全禁管)
OpenWrt Root Pwd : ${OPENWRT_PASSWORD}
EOF
chmod 600 "${SECRETS_DIR}/credentials.txt"
rm -rf "$WORK_DIR"

echo "=================================================================="
echo " 部署完成！完整凭证已保存至: ${SECRETS_DIR}/credentials.txt"
echo " Web 控制台 : http://${OPENWRT_WAN_IP}/"
echo " Swagger    : http://${OPENWRT_WAN_IP}/docs"
echo " 管理员账号 : admin / ${ADMIN_INIT_PWD}"
echo "=================================================================="
