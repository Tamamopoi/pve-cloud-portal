#!/usr/bin/env bash
# Read-only preflight inspection for Proxmox VE host (safe to pipe via: ssh root@<PVE_IP> 'bash -s' < preflight.sh [OPENWRT_WAN_IP])
set -u

TARGET_WAN_IP="${1:-}"

echo "=== 1. PVE VERSION & HOST ==="
pveversion 2>/dev/null || echo "WARN: pveversion not found (not a PVE host?)"
echo "HOSTNAME=$(hostname -s 2>/dev/null || hostname)"
echo "KERNEL=$(uname -r)"
echo "UID=$(id -u)"

echo ""
echo "=== 2. CPU & MEMORY ==="
echo "CPU_CORES=$(nproc 2>/dev/null || echo unknown)"
free -m 2>/dev/null || true

echo ""
echo "=== 3. STORAGE POOLS (pvesm status) ==="
pvesm status 2>/dev/null || echo "WARN: pvesm not available"

echo ""
echo "=== 4. NETWORK INTERFACES & ROUTES ==="
ip -br addr 2>/dev/null || true
echo "--- Default route ---"
ip route show default 2>/dev/null || true
echo "--- Bridges in /etc/network/interfaces ---"
grep -E '^(auto|iface)\s+vmbr' /etc/network/interfaces 2>/dev/null || echo "(none found)"

echo ""
echo "=== 5. EXISTING VMS & LXCS (MUST BE PROTECTED) ==="
echo "--- QEMU VMs (qm list) ---"
qm list 2>/dev/null || echo "(none)"
echo "--- LXC Containers (pct list) ---"
pct list 2>/dev/null || echo "(none)"
EXISTING_VMIDS=$(qm list 2>/dev/null | awk 'NR>1 {print $1}' | paste -sd, -)
echo "EXISTING_VMIDS=${EXISTING_VMIDS}"

echo ""
echo "=== 6. PVE CLUSTER FIREWALL ==="
if [ -f /etc/pve/firewall/cluster.fw ]; then
  cat /etc/pve/firewall/cluster.fw
else
  echo "(not configured yet)"
fi

echo ""
echo "=== 7. EXISTING PVE PORTAL SERVICE ACCOUNT ==="
pveum user list 2>/dev/null | grep -E 'pve-portal@pve' || echo "(not created yet)"

echo ""
echo "=== 8. BUILT-IN TOOLS CHECK ==="
for cmd in qm pvesm pveum qemu-img losetup mount curl gunzip python3 ssh scp tar; do
  if command -v "$cmd" >/dev/null 2>&1; then
    printf "  [OK] %s\n" "$cmd"
  else
    printf "  [MISSING] %s\n" "$cmd"
  fi
done

if [ -n "$TARGET_WAN_IP" ]; then
  echo ""
  echo "=== 9. TARGET OPENWRT WAN IP CONFLICT CHECK (${TARGET_WAN_IP}) ==="
  if ping -c 2 -W 1 "$TARGET_WAN_IP" >/dev/null 2>&1; then
    echo "CONFLICT: ${TARGET_WAN_IP} responded to ping! Choose another unused IP."
  else
    echo "OK: ${TARGET_WAN_IP} did not respond to ping (please also verify no static IP reservation conflicts)."
  fi
fi

echo ""
echo "=== 10. IMAGE MIRROR CONNECTIVITY (HEAD CHECK) ==="
for url in \
  "https://mirror.nju.edu.cn/ubuntu-cloud-images/noble/current/noble-server-cloudimg-amd64.img" \
  "https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img" \
  "https://mirrors.ustc.edu.cn/openwrt/releases/24.10.0/targets/x86/64/openwrt-24.10.0-x86-64-generic-ext4-combined.img.gz" \
  "https://downloads.openwrt.org/releases/24.10.0/targets/x86/64/openwrt-24.10.0-x86-64-generic-ext4-combined.img.gz"; do
  code=$(curl -sIL --max-time 6 -o /dev/null -w '%{http_code}' "$url" 2>/dev/null || echo "000")
  printf "  [%s] %s\n" "$code" "$url"
done
