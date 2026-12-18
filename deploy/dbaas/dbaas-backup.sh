#!/usr/bin/env bash
# Department DBaaS Logical Backup Script (MySQL mysqldump + Redis BGSAVE)
# Runs twice daily (03:00 & 15:00) via systemd timer; keeps 7 days on local-lvm2 (/backup/dbaas)
# and optionally syncs to an external backup server configured in /etc/dbaas-backup/remote.env.
set -euo pipefail
umask 077

LOCK_FILE="/run/dbaas-backup.lock"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "Another backup job is already running." >&2
  exit 1
fi

BACKUP_ROOT="/backup/dbaas"
SNAP_ROOT="${BACKUP_ROOT}/snapshots"
META_ROOT="/etc/dbaas/instances"
DATA_ROOT="/data/dbaas"
REMOTE_ENV="/etc/dbaas-backup/remote.env"
RETENTION_DAYS=7

REMOTE_MODE="none"
if [[ -f "$REMOTE_ENV" ]]; then
  # shellcheck disable=SC1090
  source "$REMOTE_ENV"
fi

mkdir -p "$SNAP_ROOT"
chmod 700 "$BACKUP_ROOT" "$SNAP_ROOT"

START_TS=$(date +%s)
START_ISO=$(date -Iseconds)
SNAP_NAME=$(date +%Y%m%d_%H%M%S)
SNAP_DIR="${SNAP_ROOT}/${SNAP_NAME}"
mkdir -p "$SNAP_DIR"

TOTAL_COUNT=0
OK_COUNT=0
FAIL_COUNT=0
ITEMS_JSON="[]"

add_item_json() {
  local inst_id="$1" engine="$2" owner="$3" name="$4" status="$5" file_rel="$6" size_bytes="$7" err_msg="$8"
  ITEMS_JSON=$(python3 -c '
import json, sys
arr = json.loads(sys.argv[1])
arr.append({
    "id": int(sys.argv[2]),
    "engine": sys.argv[3],
    "owner": sys.argv[4],
    "name": sys.argv[5],
    "status": sys.argv[6],
    "file": sys.argv[7],
    "size_bytes": int(sys.argv[8]),
    "error": sys.argv[9],
})
print(json.dumps(arr, ensure_ascii=False))
' "$ITEMS_JSON" "$inst_id" "$engine" "$owner" "$name" "$status" "$file_rel" "$size_bytes" "$err_msg")
}

while IFS= read -r cname; do
  [[ -z "$cname" ]] && continue
  inst_id=$(docker inspect -f '{{index .Config.Labels "dbaas.id"}}' "$cname")
  engine=$(docker inspect -f '{{index .Config.Labels "dbaas.engine"}}' "$cname")
  owner=$(docker inspect -f '{{index .Config.Labels "dbaas.owner"}}' "$cname")
  name=$(docker inspect -f '{{index .Config.Labels "dbaas.name"}}' "$cname")
  state=$(docker inspect -f '{{.State.Running}}' "$cname")

  TOTAL_COUNT=$((TOTAL_COUNT + 1))
  safe_owner=$(echo "${owner:-unknown}" | tr -cd 'A-Za-z0-9_.-')
  safe_name=$(echo "${name:-db}" | tr -cd 'A-Za-z0-9_.-')
  out_dir="${SNAP_DIR}/${safe_owner}"
  mkdir -p "$out_dir"

  meta_file="${META_ROOT}/dbaas_${inst_id}/meta.json"
  if [[ ! -f "$meta_file" ]]; then
    FAIL_COUNT=$((FAIL_COUNT + 1))
    add_item_json "$inst_id" "$engine" "$owner" "$name" "failed" "" "0" "meta.json missing"
    continue
  fi
  pwd_val=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["password"])' "$meta_file")

  if [[ "$engine" == "mysql" ]]; then
    if [[ "$state" != "true" ]]; then
      FAIL_COUNT=$((FAIL_COUNT + 1))
      add_item_json "$inst_id" "$engine" "$owner" "$name" "skipped_stopped" "" "0" "container not running"
      continue
    fi
    bk_user=$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("backup_user","dbaas_backup") if d.get("backup_password") else "root")' "$meta_file")
    bk_pwd=$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("backup_password") or d["password"])' "$meta_file")
    out_file="${out_dir}/${inst_id}_${safe_name}_mysql.sql.gz"
    rel_file="${safe_owner}/${inst_id}_${safe_name}_mysql.sql.gz"
    if printf '%s\n' "$bk_pwd" | docker exec -i "$cname" sh -c 'IFS= read -r P; MYSQL_PWD="$P" mysqldump -u"'"$bk_user"'" -h127.0.0.1 --all-databases --single-transaction --routines --triggers --events --quick' 2>"${out_file}.err" | gzip -c > "$out_file"; then
      rm -f "${out_file}.err"
      sz=$(stat -c%s "$out_file" 2>/dev/null || echo 0)
      OK_COUNT=$((OK_COUNT + 1))
      add_item_json "$inst_id" "$engine" "$owner" "$name" "ok" "$rel_file" "$sz" ""
    else
      err_txt=$(head -c 300 "${out_file}.err" 2>/dev/null || echo "mysqldump failed")
      rm -f "$out_file" "${out_file}.err"
      FAIL_COUNT=$((FAIL_COUNT + 1))
      add_item_json "$inst_id" "$engine" "$owner" "$name" "failed" "" "0" "$err_txt"
    fi
  elif [[ "$engine" == "redis" ]]; then
    out_file="${out_dir}/${inst_id}_${safe_name}_redis.rdb.gz"
    rel_file="${safe_owner}/${inst_id}_${safe_name}_redis.rdb.gz"
    rdb_src="${DATA_ROOT}/dbaas_${inst_id}/dump.rdb"
    if [[ "$state" == "true" ]]; then
      prev_save=$(printf '%s\n' "$pwd_val" | docker exec -i "$cname" sh -c 'IFS= read -r P; REDISCLI_AUTH="$P" redis-cli --no-auth-warning LASTSAVE' 2>/dev/null | tr -d '\r\n' || echo "0")
      printf '%s\n' "$pwd_val" | docker exec -i "$cname" sh -c 'IFS= read -r P; REDISCLI_AUTH="$P" redis-cli --no-auth-warning BGSAVE >/dev/null' 2>/dev/null || true
      for _ in $(seq 1 30); do
        cur_save=$(printf '%s\n' "$pwd_val" | docker exec -i "$cname" sh -c 'IFS= read -r P; REDISCLI_AUTH="$P" redis-cli --no-auth-warning LASTSAVE' 2>/dev/null | tr -d '\r\n' || echo "0")
        if [[ "$cur_save" != "$prev_save" && "$cur_save" != "0" ]]; then
          break
        fi
        sleep 0.5
      done
    fi
    if [[ -f "$rdb_src" ]]; then
      gzip -c "$rdb_src" > "$out_file"
      sz=$(stat -c%s "$out_file" 2>/dev/null || echo 0)
      OK_COUNT=$((OK_COUNT + 1))
      add_item_json "$inst_id" "$engine" "$owner" "$name" "ok" "$rel_file" "$sz" ""
    else
      FAIL_COUNT=$((FAIL_COUNT + 1))
      add_item_json "$inst_id" "$engine" "$owner" "$name" "failed" "" "0" "dump.rdb not found"
    fi
  fi
done < <(docker ps -a --filter "label=dbaas.managed=true" --format "{{.Names}}" | sort)

# Retention cleanup (keep last RETENTION_DAYS days)
find "$SNAP_ROOT" -mindepth 1 -maxdepth 1 -type d -mtime +"$RETENTION_DAYS" -exec rm -rf {} + 2>/dev/null || true

# Optional remote backup server sync
REMOTE_STATUS="disabled"
REMOTE_MSG="未配置异机同步（仅本地跨物理盘 local-lvm2 备份；配置 /etc/dbaas-backup/remote.env 后自动启用）"
if [[ "${REMOTE_MODE:-none}" == "rsync_ssh" ]]; then
  if [[ -n "${REMOTE_RSYNC_TARGET:-}" ]]; then
    RSYNC_SSH_OPTS="${REMOTE_RSYNC_SSH_OPTS:--o StrictHostKeyChecking=no -o ConnectTimeout=15}"
    if [[ -n "${REMOTE_SSH_KEY:-}" ]]; then
      RSYNC_SSH_OPTS="-i ${REMOTE_SSH_KEY} ${RSYNC_SSH_OPTS}"
    fi
    if rsync -az --delete -e "ssh ${RSYNC_SSH_OPTS}" "${SNAP_ROOT}/" "${REMOTE_RSYNC_TARGET%/}/"; then
      REMOTE_STATUS="ok"
      REMOTE_MSG="已通过 rsync/SSH 同步至 ${REMOTE_RSYNC_TARGET}"
    else
      REMOTE_STATUS="failed"
      REMOTE_MSG="rsync/SSH 同步失败，请检查网络与免密公钥配置"
    fi
  else
    REMOTE_STATUS="failed"
    REMOTE_MSG="REMOTE_MODE=rsync_ssh 但未设置 REMOTE_RSYNC_TARGET"
  fi
elif [[ "${REMOTE_MODE:-none}" == "mount" ]]; then
  if [[ -n "${REMOTE_MOUNT_DIR:-}" && -d "${REMOTE_MOUNT_DIR}" ]]; then
    if rsync -a --delete "${SNAP_ROOT}/" "${REMOTE_MOUNT_DIR%/}/"; then
      REMOTE_STATUS="ok"
      REMOTE_MSG="已同步至挂载目录 ${REMOTE_MOUNT_DIR}"
    else
      REMOTE_STATUS="failed"
      REMOTE_MSG="同步至挂载目录 ${REMOTE_MOUNT_DIR} 失败"
    fi
  else
    REMOTE_STATUS="failed"
    REMOTE_MSG="REMOTE_MOUNT_DIR 目录不存在或未挂载"
  fi
elif [[ "${REMOTE_MODE:-none}" == "rclone" ]]; then
  if [[ -n "${REMOTE_RCLONE_TARGET:-}" ]]; then
    if rclone sync "${SNAP_ROOT}" "${REMOTE_RCLONE_TARGET}"; then
      REMOTE_STATUS="ok"
      REMOTE_MSG="已通过 rclone 同步至 ${REMOTE_RCLONE_TARGET}"
    else
      REMOTE_STATUS="failed"
      REMOTE_MSG="rclone 同步失败"
    fi
  else
    REMOTE_STATUS="failed"
    REMOTE_MSG="REMOTE_MODE=rclone 但未设置 REMOTE_RCLONE_TARGET"
  fi
fi

END_TS=$(date +%s)
DURATION=$((END_TS - START_TS))
SNAP_BYTES=$(du -sb "$SNAP_DIR" | awk '{print $1}')
OVERALL_STATUS="ok"
if [[ "$FAIL_COUNT" -gt 0 ]]; then
  OVERALL_STATUS="partial_failed"
fi

python3 -c '
import json, sys
snap_dir = sys.argv[1]
manifest = {
    "snapshot": sys.argv[2],
    "started_at": sys.argv[3],
    "finished_at": sys.argv[4],
    "duration_sec": int(sys.argv[5]),
    "status": sys.argv[6],
    "instance_count": int(sys.argv[7]),
    "ok_count": int(sys.argv[8]),
    "failed_count": int(sys.argv[9]),
    "total_bytes": int(sys.argv[10]),
    "remote_mode": sys.argv[11],
    "remote_status": sys.argv[12],
    "remote_message": sys.argv[13],
    "items": json.loads(sys.argv[14]),
}
with open(f"{snap_dir}/manifest.json", "w", encoding="utf-8") as f:
    json.dump(manifest, f, ensure_ascii=False, indent=2)
with open("/backup/dbaas/latest_status.json", "w", encoding="utf-8") as f:
    json.dump(manifest, f, ensure_ascii=False, indent=2)
print(json.dumps(manifest, ensure_ascii=False))
' "$SNAP_DIR" "$SNAP_NAME" "$START_ISO" "$(date -Iseconds)" "$DURATION" "$OVERALL_STATUS" "$TOTAL_COUNT" "$OK_COUNT" "$FAIL_COUNT" "$SNAP_BYTES" "$REMOTE_MODE" "$REMOTE_STATUS" "$REMOTE_MSG" "$ITEMS_JSON"
