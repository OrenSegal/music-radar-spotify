#!/usr/bin/env bash
# Daily copy of the state database into backups/, keeping 14 days. Run by music-radar-backup.timer.
set -euo pipefail

DB="${STATE_DB_PATH:-/var/lib/music-radar/music_radar.db}"
DIR="$(dirname "$DB")/backups"
if [ ! -f "$DB" ]; then
  echo "No database at $DB yet; nothing to back up."
  exit 0
fi
mkdir -p "$DIR"
# .backup is safe while a run is writing, unlike cp.
sqlite3 "$DB" ".backup '$DIR/music_radar-$(date -u +%Y%m%d).db'"
find "$DIR" -name 'music_radar-*.db' -mtime +14 -delete
