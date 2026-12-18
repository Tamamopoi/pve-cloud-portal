#!/usr/bin/env bash
# 将本项目打包为可直接上传至 Portal 虚拟机 (VM 203) 的发布包（含预编译 frontend/dist，不含 node_modules / .env / .git）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
VERSION="${1:-$(date +%Y%m%d)}"
OUT_FILE="${PROJECT_ROOT}/pve-portal-release-${VERSION}.tar.gz"

echo "[1/2] 编译前端生产产物..."
(cd "${PROJECT_ROOT}/frontend" && npm run build)

echo "[2/2] 生成发布压缩包: ${OUT_FILE}"
tar \
  --exclude='.git' \
  --exclude='node_modules' \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='.env' \
  --exclude='deploy/quickstart.conf' \
  --exclude='pve-portal-release-*.tar.gz' \
  -czf "$OUT_FILE" \
  -C "$PROJECT_ROOT" \
  README.md backend frontend/dist frontend/package.json frontend/package-lock.json deploy docs skills

ls -lh "$OUT_FILE"
echo "打包完成！可将此压缩包直接上传至 Portal 虚拟机 (VM 203) 解压部署，详见 docs/QUICKSTART.md"
