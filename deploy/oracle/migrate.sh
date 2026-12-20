#!/usr/bin/env bash
# Move the state database the GitHub workflow kept onto this server, then start the hourly timer.
# First set the repo variable SCHEDULER=oracle and let any running workflow finish.
# Usage: sudo bash migrate.sh [path/to/music_radar.db]   (default: the copy committed in the repo)
set -euo pipefail

APP=/opt/music-radar
DATA=/var/lib/music-radar
DEST="$DATA/music_radar.db"

if [ "$(id -u)" -ne 0 ]; then
  echo "Run with sudo: sudo bash $0" >&2
  exit 1
fi
if [ $# -eq 0 ]; then
  sudo -u radar -H git -C "$APP" pull --ff-only -q  # the workflow's last commit holds the newest copy
fi
SRC="${1:-$APP/data/music_radar.db}"
[ -f "$SRC" ] || { echo "No database at $SRC" >&2; exit 1; }
if [ -f "$DEST" ] && [ "${FORCE:-}" != 1 ]; then
  echo "$DEST already exists. Run again with FORCE=1 to replace it (the old one is backed up first)." >&2
  exit 1
fi

systemctl stop music-radar.timer music-radar.service 2>/dev/null || true
if [ -f "$DEST" ]; then
  sudo -u radar sqlite3 "$DEST" ".backup '$DATA/backups/before-migrate-$(date -u +%Y%m%d%H%M).db'"
fi
install -o radar -g radar -m 600 "$SRC" "$DATA/incoming.db"
sudo -u radar sqlite3 "$DATA/incoming.db" ".backup '$DEST'"
rm -f "$DATA/incoming.db"
check="$(sudo -u radar sqlite3 "$DEST" 'PRAGMA integrity_check')"
[ "$check" = "ok" ] || { echo "Integrity check failed: $check" >&2; exit 1; }

systemctl enable --now music-radar.timer >/dev/null
echo "State moved to $DEST and the hourly timer is on."
echo "If you have not yet: gh variable set SCHEDULER --body oracle --repo <owner>/music-radar-spotify"
