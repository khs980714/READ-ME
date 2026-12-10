#!/usr/bin/env bash
set -euo pipefail
BACKUP_DIR=/srv/backups/media
mkdir -p "$BACKUP_DIR"
TS=$(date +%Y%m%d)
docker run --rm -v readme_media_vol:/data:ro -v "$BACKUP_DIR":/backup alpine \
  tar czf "/backup/media_$TS.tar.gz" -C /data .
find "$BACKUP_DIR" -name 'media_*.tar.gz' -mtime +14 -delete
if command -v rclone >/dev/null && rclone listremotes | grep -q '^gdrive:'; then
  rclone copy "$BACKUP_DIR" gdrive:readme-backups/media --max-age 2d
fi