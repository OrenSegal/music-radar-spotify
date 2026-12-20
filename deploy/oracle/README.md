# Running Music Radar on an Oracle Cloud Always Free server

The hourly run moves off GitHub Actions onto a small Ubuntu server of your own. systemd runs it, the state database lives on the server and nothing is committed to git.

What you get:

- `music-radar.timer` runs `music-radar run-due` every hour at minute 17. A run that is still going when the next tick comes makes the new one skip.
- `music-radar-backup.timer` copies the database to `/var/lib/music-radar/backups` every night and keeps 14 days.
- A failed run or backup sends an alert through `NTFY_TOPIC` or `NOTIFY_WEBHOOK_URL`.
- `HEALTHCHECK_URL` (for example a free healthchecks.io check, hourly with a 3 hour grace) is pinged after each clean run, so you also hear about a server that has stopped.
- `music-radar health` lists each radar's last run and exits 1 when no clean run finished in the last 3 hours.

## 1. Create the server

1. In the Oracle Cloud console: Compute, Instances, Create instance.
2. Image: Canonical Ubuntu 24.04. Shape: `VM.Standard.A1.Flex` (Ampere; the smallest size is enough) or `VM.Standard.E2.1.Micro` (AMD). If Ampere is out of capacity, try another availability domain or the AMD shape.
3. Add your SSH public key. No inbound ports beyond SSH are needed.
4. Oracle may reclaim Always Free instances it considers idle, and this one is idle most of the hour. Check Oracle's current Always Free rules before you rely on it.

## 2. Install

```bash
ssh ubuntu@<server-ip>
git clone https://github.com/OrenSegal/music-radar-spotify.git && cd music-radar-spotify
sudo bash deploy/oracle/install.sh
sudo nano /etc/music-radar/env
```

Copy `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REFRESH_TOKEN` and your playlist ids from the `.env` that `music-radar setup` wrote on your computer. Set `REPO_URL=...` before `install.sh` to install from your own fork.

## 3. Move your history over

Do these in order, so the workflow and the server never both write:

1. `gh variable set SCHEDULER --body oracle` in your repo. The hourly workflow now does nothing; manual runs from the Actions tab still work.
2. Wait for any workflow run in progress to finish.
3. `sudo bash /opt/music-radar/deploy/oracle/migrate.sh` pulls the last committed `data/music_radar.db`, copies it to `/var/lib/music-radar/music_radar.db` and starts the timer. With `STATE_BACKEND=cache` there is no committed copy: `scp` your local database over and pass its path, or start fresh with `sudo systemctl enable --now music-radar.timer`.
4. `sudo systemctl start music-radar` and `journalctl -u music-radar -f` to watch the first run.

After the move, radars run on the server only. The Actions tab, `"control": {"run_via": "github"}` and runs from your laptop all read an old copy of the history (and of the ids of playlists the radars created), so they can make duplicate playlists or bring back tracks you removed. To run one now, use `radar run <name>` on the server (see below).

## Everyday commands

```bash
systemctl list-timers 'music-radar*'           # next runs
journalctl -u music-radar --since today          # logs
radar() { sudo -u radar bash -c 'set -a; . /etc/music-radar/env; exec /opt/music-radar/.venv/bin/music-radar "$@"' radar "$@"; }
radar health                                     # last run per radar
radar run weekly                                 # run one radar now
radar doctor
sudo bash /opt/music-radar/deploy/oracle/install.sh   # update: pull and reinstall
```

Config changes (dials, approvals, new radars) are files in `config/`. Make them on your computer, push, and run `install.sh` on the server to pull them.

## Public site without Actions

1. On the server, make a deploy key:
   ```bash
   sudo ssh-keygen -t ed25519 -N "" -C music-radar-server -f /etc/music-radar/deploy_key
   sudo chown radar:radar /etc/music-radar/deploy_key /etc/music-radar/deploy_key.pub
   sudo cat /etc/music-radar/deploy_key.pub
   ```
2. In the repo: Settings, Deploy keys, Add deploy key. Paste the key and tick "Allow write access". It can push to any branch of this one repo, so keep the private half on the server only.
3. In `/etc/music-radar/env`: `SITE_PUBLISH=git`, `SITE_REPO=git@github.com:<you>/music-radar-spotify.git` and `SITE_URL=https://<you>.github.io/music-radar-spotify`.
4. Settings, Pages: set the source to "Deploy from a branch", branch `gh-pages`, folder `/`.

After each clean run the site is rebuilt and, when it changed, force-pushed to `gh-pages`. A failed push is logged and never fails the run.
