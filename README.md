# Music Radar Spotify

Automatically builds and maintains **two Spotify playlists** from indie music publications:

1. **Daily New Releases Radar** — Scans 9 publications every day and adds new singles/tracks/albums while **exempting compilations, reissues, and articles about old releases**.
2. **Weekly Best & Most Mentioned** — Runs once a week, ranks the past 7 days of non-exempt releases by **cross-site mention count + editorial acclaim** (Best New Album/Track, Album of the Week/Day, Song of the Day, review scores), and updates the playlist with the top picks.

## Monitored Publications (9 unique)

- Pitchfork (Album Reviews, Track Reviews, Best New Albums, Best New Tracks)
- Stereogum (Main Feed + Album of the Week)
- Consequence (Music + Album Reviews)
- NPR Music (*All Songs Considered* / *New Music Friday*)
- Gorilla vs. Bear
- Bandcamp Daily (*Album of the Day* HTML parser)
- Paste Magazine (Music)
- The Line of Best Fit
- KEXP (`/read/` HTML parser)

*(Note: Bandcamp Daily appeared twice in your original list and is deduplicated once in `config/feeds.json`.)*

## Exemption Rules

Configured in `config/filters.json` and double-checked against Spotify's API metadata:

- **Compilations**: `Various Artists`, `compilation`, `anthology`, `greatest hits`, `box set`, `soundtrack`, `OST`, `tribute album`, `b-sides & rarities`, plus Spotify `album_type == "compilation"`.
- **Old Releases / Reissues**: `reissue`, `remaster`, `anniversary`, `deluxe reissue`, `archival`, `from the vault`, `previously unreleased`, `retrospective`, `throwback`, `Sunday Review`, `turns 10/20/25/...`, old-year references, plus Spotify `release_date` older than `max_release_age_days` (default 45 days for daily, 60 days for weekly).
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
   ```
   If `SPOTIFY_DAILY_PLAYLIST_ID` / `SPOTIFY_WEEKLY_PLAYLIST_ID` are blank, the script automatically creates both playlists and prints their IDs so you can save them in `.env` or GitHub Secrets.

### 4. Automate for free with GitHub Actions

Push this folder to a private GitHub repository and add these **Actions secrets**:
- `SPOTIFY_CLIENT_ID`
- `SPOTIFY_CLIENT_SECRET`
- `SPOTIFY_REFRESH_TOKEN`
- `SPOTIFY_DAILY_PLAYLIST_ID`
- `SPOTIFY_WEEKLY_PLAYLIST_ID`
- `SPOTIFY_ANTICIPATED_PLAYLIST_ID`

The included workflows run automatically on **GitHub Actions' free tier** (~20–25 minutes/month out of 2,000 free minutes/month on private repos), with pip caching, shallow checkouts, concurrent feed fetching (6 workers), and a `concurrency` guard so state commits never collide:
- `.github/workflows/daily_playlist.yml` — daily at 14:00 UTC (16:00 IST / 17:00 IDT)
- `.github/workflows/friday_anticipated.yml` — every **Friday at 00:00 (midnight) Tel Aviv time (`Asia/Jerusalem`)**, DST-aware year-round: top 15 anticipated new albums (1 track each: the **most-listened / highest popularity track** on the album via batched Spotify `/tracks?ids=...` lookup). Combines press buzz, **MusicBrainz indie/alternative studio albums** releasing on New Music Friday (with graceful fallback on rate limits), and Spotify New Releases.
- `.github/workflows/weekly_best.yml` — every **Friday at 07:00 AM Tel Aviv time (`Asia/Jerusalem`)**, DST-aware year-round (triggers at 04:00 UTC / 05:00 UTC and gates on `TZ=Asia/Jerusalem date +%H == 07`).

## Run Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
PYTHONPATH=src .venv/bin/pytest -v
```
