#!/usr/bin/env bash
# Install or update Music Radar on an Ubuntu 24.04 server (Oracle Cloud Always Free works).
# Run from a clone or a downloaded copy: sudo bash install.sh. Safe to run again; it pulls and reinstalls.
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/OrenSegal/music-radar-spotify.git}"
APP=/opt/music-radar
DATA=/var/lib/music-radar
CONF=/etc/music-radar

if [ "$(id -u)" -ne 0 ]; then
  echo "Run with sudo: sudo bash $0" >&2
  exit 1
fi
cd /  # the radar user can't read the caller's home, and uv and git look for config from the cwd

apt-get update -qq
apt-get install -y -qq python3 git sqlite3 curl ca-certificates >/dev/null
if ! command -v uv >/dev/null; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
fi

id radar >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin radar
install -d -o radar -g radar -m 750 "$DATA" "$DATA/backups"
install -d -o radar -g radar -m 700 "$DATA/.ssh"
install -d -o radar -g radar -m 755 "$APP"

as_radar() { sudo -u radar -H "$@"; }
if [ -d "$APP/.git" ]; then
  as_radar git -C "$APP" pull --ff-only -q
else
  as_radar git clone -q "$REPO_URL" "$APP"
fi

# Editable install: the package finds config/ relative to its source folder.
[ -x "$APP/.venv/bin/python" ] || as_radar uv venv -q --python /usr/bin/python3 "$APP/.venv"
as_radar uv pip install -q --python "$APP/.venv/bin/python" -e "$APP"

install -d -o root -g radar -m 750 "$CONF"
new_env=0
if [ ! -f "$CONF/env" ]; then
  install -o radar -g radar -m 600 "$APP/deploy/oracle/env.example" "$CONF/env"
  new_env=1
fi

install -m 644 "$APP"/deploy/oracle/*.service "$APP"/deploy/oracle/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now music-radar-backup.timer >/dev/null

if [ "$new_env" = 1 ]; then
  echo "Created $CONF/env. Fill in SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET and SPOTIFY_REFRESH_TOKEN:"
  echo "  sudo nano $CONF/env"
fi
if [ -f "$DATA/music_radar.db" ]; then
  systemctl enable --now music-radar.timer >/dev/null
  echo "Hourly timer is on. Run now: sudo systemctl start music-radar; logs: journalctl -u music-radar"
else
  echo "Timer not started: no state database yet. Move your history over with"
  echo "  sudo bash $APP/deploy/oracle/migrate.sh"
  echo "or start fresh with: sudo systemctl enable --now music-radar.timer"
fi
