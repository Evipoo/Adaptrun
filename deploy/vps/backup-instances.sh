#!/usr/bin/env bash
set -euo pipefail

# WAL-safe online backup for all RunBug VPS instances.
# Optional env vars:
#   KEEP_DAYS=14                  Rolling local retention in days
#   BACKUP_ROOT=./backups         Local backup directory
#   RCLONE_REMOTE=r2:runbug     Optional rclone remote for encrypted off-box sync

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKUP_ROOT="${BACKUP_ROOT:-$SCRIPT_DIR/backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"
STAMP="$(date -u +%Y%m%d-%H%M%S)"

mkdir -p "$BACKUP_ROOT"
chmod 700 "$BACKUP_ROOT"

CONTAINERS="$(docker ps --format '{{.Names}}' | grep -E '^(runbug|adaptrun)-' | grep -vE '^(runbug|adaptrun)-caddy$' || true)"
if [[ -z "$CONTAINERS" ]]; then
  echo "No running runbug-* containers found."
  exit 0
fi

for cname in $CONTAINERS; do
  slug="${cname#runbug-}"
  slug="${slug#adaptrun-}"
  dest_dir="$BACKUP_ROOT/$slug"
  mkdir -p "$dest_dir"
  dest_file="$dest_dir/${slug}-${STAMP}.db"
  tmp_in_container="/tmp/runbug-snap-${STAMP}.db"

  echo "Backing up ${cname} -> ${dest_file}"
  docker exec "$cname" python -c "
import os, sqlite3
db_path = '/app/data/runbug.db' if os.path.exists('/app/data/runbug.db') else '/app/data/adaptrun.db'
src = sqlite3.connect(db_path, timeout=30.0)
dst = sqlite3.connect('${tmp_in_container}')
try:
    src.backup(dst)
finally:
    dst.close()
    src.close()
"
  docker cp "${cname}:${tmp_in_container}" "${dest_file}"
  docker exec "$cname" rm -f "${tmp_in_container}"
  chmod 600 "$dest_file"

  find "$dest_dir" -type f -name '*.db' -mtime "+${KEEP_DAYS}" -delete
done

if [[ -n "${RCLONE_REMOTE:-}" ]]; then
  echo "Syncing ${BACKUP_ROOT} to ${RCLONE_REMOTE}..."
  rclone sync "$BACKUP_ROOT" "$RCLONE_REMOTE"
fi

echo "Backup complete (${STAMP})."
