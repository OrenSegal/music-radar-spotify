# Music Radar Spotify

Automatically builds and maintains **three Spotify playlists** from indie/alternative music publications, MusicBrainz, and Spotify:

1. **Daily New Releases Radar** — Scans 9 publications every day and adds new singles/tracks/albums while **exempting compilations, reissues, and articles about old releases**.
2. **Friday Midnight: Top Anticipated Albums** — Runs every **Friday at 00:00 (midnight) Tel Aviv time (`Asia/Jerusalem`)** and selects the **top 15 anticipated new studio albums** (combining press buzz, MusicBrainz New Music Friday indie/alternative studio albums, and Spotify New Releases). Adds **1 track per album**: the **most-listened (highest Spotify popularity) track** via a batched `GET /tracks?ids=...` lookup.
3. **Weekly Best & Most Mentioned** — Runs every **Monday at 09:00 AM New York time (`America/New_York`)** so music press has the weekend to publish coverage of Friday releases. Ranks the past 7 days of non-exempt releases by **cross-site mention count + editorial acclaim** (*Best New Album/Track*, *Album of the Week/Day*, *Song of the Day*, review scores), and updates the playlist with the top picks (default 25).

## Sources

### Music Publications (9 unique)

- Pitchfork (Album Reviews, Track Reviews, Best New Albums, Best New Tracks)
- Stereogum (Main Feed + Album of the Week)
- Consequence (Music + Album Reviews)
- NPR Music (*All Songs Considered* / *New Music Friday*)
- Gorilla vs. Bear
- Bandcamp Daily (*Album of the Day* — see note below)
- Paste Magazine (Music)
- The Line of Best Fit
- KEXP (`/read/` HTML parser)

### Additional Release Sources (for Friday Midnight Top Anticipated Albums)

- **MusicBrainz Official API** (optional enrichment, no API key required) — Targets official studio albums releasing around New Music Friday tagged with `indie`, `alternative`, `indie rock`, `indie pop`, `alternative rock`, `post-punk`, `shoegaze`, `dream pop`, or `art pop`. Excludes compilations, live albums, soundtracks, remixes, DJ-mixes, mixtapes, spoken word, demos, interviews, and audiobooks. Gracefully skips if MusicBrainz rate-limits (`HTTP 503`).
- **Spotify New Releases API** (`GET /browse/new-releases`) — Albums only, filtered against compilations and old reissues.

### Source Notes

- **Bandcamp Daily**: `daily.bandcamp.com` serves a client-rendered stub to simple automated HTTP requests, so it currently returns 0 items unless you plug in an RSS bridge URL in `config/feeds.json`.
- **NPR Music**: Uses the live `https://feeds.npr.org/510019/podcast.xml` (*All Songs Considered* / *New Music Friday*) feed because the legacy `feeds.npr.org/1039/rss.xml` returns `HTTP 403` from cloud IPs.
- **Album of the Year (`albumoftheyear.org`)**: Blocks automated HTTP requests with `HTTP 403 Forbidden` and has no public API, so it is not included directly.

## Exemption Rules

Configured in `config/filters.json` and double-checked against Spotify's API metadata:

- **Compilations**: `Various Artists`, `compilation`, `anthology`, `greatest hits`, `box set`, `soundtrack`, `OST`, `tribute album`, `b-sides & rarities`, plus Spotify `album_type == "compilation"`.
- **Old Releases / Reissues**: `reissue`, `remaster`, `anniversary`, `deluxe reissue`, `archival`, `from the vault`, `previously unreleased`, `retrospective`, `throwback`, `Sunday Review`, `turns 10/20/25/...`, old-year references, plus Spotify `release_date` older than `max_release_age_days` (default 45 days for daily, 60 days for weekly, 14 days for Friday midnight anticipated albums).
- **Non-Release Articles**: tour announcements, festival lineups, tickets, podcasts, interviews, live/concert reviews, obituaries, lawsuits, gift guides, merch.

## Setup

### 1. Install locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

### 2. Test with a dry run (no Spotify account needed)

```bash
PYTHONPATH=src .venv/bin/python -m music_radar.cli scan
PYTHONPATH=src .venv/bin/python -m music_radar.cli daily --dry-run
PYTHONPATH=src .venv/bin/python -m music_radar.cli weekly --dry-run --no-fetch
PYTHONPATH=src .venv/bin/python -m music_radar.cli anticipated --dry-run --no-fetch
```

### 3. Connect Spotify

1. Create an app in the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard).
2. Add `http://127.0.0.1:8888/callback` as a Redirect URI.
3. Put `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET` in `.env`.
4. Generate a refresh token:
   ```bash
   PYTHONPATH=src .venv/bin/python -m music_radar.cli auth-url
   # Open the printed URL, approve, copy the ?code=... value from the redirect URL:
   PYTHONPATH=src .venv/bin/python -m music_radar.cli exchange-code "<CODE>"
   ```
5. Paste the returned `refresh_token` into `SPOTIFY_REFRESH_TOKEN` in `.env`.
6. Run live:
   ```bash
   PYTHONPATH=src .venv/bin/python -m music_radar.cli daily
   PYTHONPATH=src .venv/bin/python -m music_radar.cli weekly
   PYTHONPATH=src .venv/bin/python -m music_radar.cli anticipated
   ```
   If `SPOTIFY_DAILY_PLAYLIST_ID`, `SPOTIFY_WEEKLY_PLAYLIST_ID`, or `SPOTIFY_ANTICIPATED_PLAYLIST_ID` are blank, the script automatically creates those playlists and prints their IDs so you can save them in `.env` or GitHub Secrets.

### 4. Automation (Free on GitHub Actions)

Add these **Actions secrets** in **Settings → Secrets and variables → Actions**:
- `SPOTIFY_CLIENT_ID`
- `SPOTIFY_CLIENT_SECRET`
- `SPOTIFY_REFRESH_TOKEN`
- `SPOTIFY_DAILY_PLAYLIST_ID` *(optional on first run)*
- `SPOTIFY_WEEKLY_PLAYLIST_ID` *(optional on first run)*
- `SPOTIFY_ANTICIPATED_PLAYLIST_ID` *(optional on first run)*

All three workflows run inside **GitHub Actions' free tier** (~20–25 minutes/month out of 2,000 free minutes/month on private repos), with pip caching, shallow checkouts (`fetch-depth: 1`), `timeout-minutes: 5`, concurrent feed fetching (6 workers), and a shared `concurrency` group so state commits never collide:

| Workflow | Schedule | Local Target Time |
| --- | --- | --- |
| `.github/workflows/daily_playlist.yml` | Daily `14:00 UTC` | 16:00 IST / 17:00 IDT (09:00 EST / 10:00 EDT) |
| `.github/workflows/friday_anticipated.yml` | Thu `21:00` & `22:00 UTC` (DST-gated) | **Friday 00:00 (midnight) Tel Aviv** (`Asia/Jerusalem`) |
| `.github/workflows/weekly_best.yml` | Mon `13:00` & `14:00 UTC` (DST-gated) | **Monday 09:00 AM New York** (`America/New_York`) |

## Configuration

All tunable settings live in `.env` (see `.env.example`):

- `DAILY_LOOKBACK_HOURS` (default `36`)
- `MAX_DAILY_ADDITIONS` (default `40`)
- `WEEKLY_LOOKBACK_DAYS` (default `7`)
- `WEEKLY_TOP_N` (default `25`)
- `ANTICIPATED_TOP_N` (default `15`)
- `ANTICIPATED_LOOKBACK_DAYS` (default `10`)

## Run Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
PYTHONPATH=src .venv/bin/pytest -v
```
