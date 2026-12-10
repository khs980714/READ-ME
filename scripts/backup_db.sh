#!/usr/bin/env bash
set -euo pipefail
cd /srv/read-me

BACKUP_DIR=/srv/backups/db
KEEP_DAYS=7
mkdir -p "$BACKUP_DIR"
TS=$(date +%Y%m%d_%H%M%S)

docker compose -f docker-compose.prod.yml exec -T db \
  sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' \
  > "$BACKUP_DIR/readme_$TS.dump"

find "$BACKUP_DIR" -name 'readme_*.dump' -mtime +$KEEP_DAYS -delete
echo "[backup] $BACKUP_DIR/readme_$TS.dump"

# 구글 드라이브로 복사 (rclone 설정 후 동작)
if command -v rclone >/dev/null && rclone listremotes | grep -q '^gdrive:'; then
  rclone copy "$BACKUP_DIR" gdrive:readme-backups/db --max-age 2d
fi