# Music Radar Spotify

Builds Spotify playlists from what indie and alternative music outlets are covering this week. Each playlist is a "radar" defined in one JSON profile. You can tune it, run several side by side, and it learns from the tracks you delete.

Forked from [nimrodgold/music-radar-spotify](https://github.com/nimrodgold/music-radar-spotify). This fork moves every tuning value into a profile, adds memory and variety rules, and updates the Spotify calls for the February 2026 Web API changes.

## Built-in radars

| Radar | What it does | Default schedule |
| --- | --- | --- |
| `daily` | Appends new singles, EPs and albums covered in the last 36 hours. Never adds the same track twice. | Daily 14:00 UTC |
| `weekly` | Replaces the playlist with the 25 releases most covered across outlets in the past 7 days, weighted by editorial picks and review scores. | Monday 09:00 New York |
| `anticipated` | One track from each of the 15 most covered new albums, plus MusicBrainz New Music Friday indie and alternative releases. | Friday 00:00 Tel Aviv |

Compilations, reissues, anniversary editions and non-release articles (tours, interviews, obituaries) are filtered out twice: once on the headline (`config/filters.json`) and once on Spotify metadata.

## Sources

Pitchfork, Stereogum, Consequence, NPR Music, Gorilla vs. Bear, Bandcamp Daily, Paste, The Line of Best Fit and KEXP, set in `config/feeds.json`. Each source has a `weight`, and `"enabled": false` turns one off. Bandcamp Daily serves a client-rendered page, so it returns nothing unless you point it at an RSS bridge.

## The Radar Profile

`config/profile.json` holds every value the code used to hardcode: scoring weights, editorial bonuses, MusicBrainz tags, age limits, caps and playlist names. Leave it as the defaults and put your changes in a second file:

```bash
echo '{"radars": {"weekly": {"max_tracks": 30}}, "exclude": {"artists": ["Some Band"]}}' > config/me.json
export RADAR_PROFILE_PATH=config/me.json
PYTHONPATH=src .venv/bin/python -m music_radar.cli profile   # prints the merged profile; save it as a preset
```

The override is deep-merged, so you only write what changes. Old env vars (`WEEKLY_TOP_N`, `DAILY_LOOKBACK_HOURS` and the rest) still override the built-in radars.

### Per-radar settings

| Key | Meaning |
| --- | --- |
| `type` | `press` (track per covered release) or `albums` (one track per album, with MusicBrainz) |
| `lookback_hours` / `lookback_days` | How far back to read coverage |
| `max_tracks` | Tracks per drop |
| `mode` | `append`, `replace`, or `rolling` (append, then drop the oldest past `max_size`) |
| `preserve_user_tracks` | Tracks you added by hand stay through a `replace` |
| `max_per_artist`, `max_per_album` | Variety caps, so one prolific artist can't take over a drop |
| `max_release_age_days` | Older releases on Spotify are skipped |
| `release_kinds` | Any of `single`, `album`, `ep`, `unknown` |
| `skip_seen` | Never re-add a track this radar added before (`daily` uses it) |
| `playlist_env` / `playlist_id` | Where the playlist id comes from |
| `public`, `name`, `description` | Playlist details when the radar creates its playlist |

### Adding a radar

Any new entry under `radars` is a radar of its own, with its own playlist:

```json
{"radars": {"albums_only": {"type": "press", "name": "Album Radar", "lookback_days": 14,
  "max_tracks": 20, "release_kinds": ["album"], "playlist_env": "SPOTIFY_ALBUMS_PLAYLIST_ID"}}}
```

Run it with `cli run albums_only`, or from the **Run Any Radar** workflow. Copy that workflow and add a `schedule:` to give it a cadence.

### Global settings

- `exclude`: blocked artists, title regexes (for example `"\\(live\\)"` or `"remix"`), and an explicit-content switch.
- `memory`: score penalties for tracks and artists from recent drops, and for artists you removed. This keeps the weekly radar from repeating itself.
- `learning`: how much a source's weight shifts with how often its picks survive in your playlists.
- `familiarity`: the comfort-vs-discovery dial. When enabled, artists you already play (your Spotify top artists and saved tracks) get `known_artist_weight` added. Negative favours new names, positive keeps the drop anchored. It needs a refresh token that includes the `user-top-read` and `user-library-read` scopes, which `auth-url` now requests.

## How it learns

Every track a radar writes goes into a ledger (`radar_tracks` in SQLite) with its sources and the reason it was picked. On the next run, any of those tracks missing from the playlist count as removed by you. That has two effects:

1. The artist gets a penalty for `memory.rejected_window_days`.
2. Sources whose picks you remove more often than average lose weight, within `learning.min_multiplier` and `max_multiplier`. Sources you keep gain it.

`cli insights` shows the learned weights, recent rejections and bans.

## Why each track is there

Every selected track comes with a `why` line, such as `3 outlets: Pitchfork, Stereogum, KEXP; Best New Track; review 8.6/10` or `artist in a recent drop (-1.5)`, and a Spotify link.

## Commands

```bash
PYTHONPATH=src .venv/bin/python -m music_radar.cli run weekly --dry-run      # diff only, writes nothing
PYTHONPATH=src .venv/bin/python -m music_radar.cli run weekly                 # live
PYTHONPATH=src .venv/bin/python -m music_radar.cli radars                     # list radars
PYTHONPATH=src .venv/bin/python -m music_radar.cli ban artist "Some Band" --days 30
PYTHONPATH=src .venv/bin/python -m music_radar.cli unban artist "Some Band"
PYTHONPATH=src .venv/bin/python -m music_radar.cli export --format csv > radar-history.csv
PYTHONPATH=src .venv/bin/python -m music_radar.cli scan                       # fetch and filter only
```

`daily`, `weekly` and `anticipated` still work as shortcuts for `run <name>`. Without Spotify credentials, `run` prints the press ranking only.

## Sync safety

- `--dry-run` reads the playlist and prints what would be added, how many tracks would go, and how many of your own tracks are kept. It writes nothing to Spotify or the ledger.
- A run that finds nothing leaves the playlist alone instead of emptying it.
- On a radar's first run, its existing playlist is adopted, so last week's tracks are not mistaken for your pins.
- Clearing or swapping a playlist (80% or more of the radar's tracks gone at once) is logged as a reset, not as rejections.
- A playlist the radar creates is remembered in the database, so a missing secret doesn't create a new one every run.
- The ledger is written only after Spotify accepts the change, so a failed write is retried on the next run.
- Spotify calls retry on 429 (honouring `Retry-After`) and on 5xx for reads, and refresh an expired token mid-run.

## Spotify API notes (Personal tier, formerly Development Mode)

Spotify's February 2026 changes are handled: playlist tracks moved from `/tracks` to `/items`, and playlists are created with `POST /me/playlists`. Two removals still affect results on a Personal-tier app:

- `popularity` is gone, so the `anticipated` radar can't pick an album's most-played track. It falls back to the first track.
- `/browse/new-releases` is gone, so `use_spotify_new_releases` returns nothing there.

## Setup

1. Install:
   ```bash
   uv venv .venv && uv pip install -r requirements-dev.txt
   cp .env.example .env
   ```
2. Create an app in the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) with redirect URI `http://127.0.0.1:8888/callback`. Put `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET` in `.env`.
3. Get a refresh token:
   ```bash
   PYTHONPATH=src .venv/bin/python -m music_radar.cli auth-url
   # open the URL, approve, copy the ?code= value from the redirect
   PYTHONPATH=src .venv/bin/python -m music_radar.cli exchange-code "<CODE>"
   ```
   Put the `refresh_token` in `.env` as `SPOTIFY_REFRESH_TOKEN`.
4. Run `run daily --dry-run`, then `run daily`. A radar with no playlist id creates its playlist and logs the id. Save it as the radar's `playlist_env` variable.

## Automation on GitHub Actions

Add these repository secrets: `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REFRESH_TOKEN`, and the `SPOTIFY_*_PLAYLIST_ID` values. To use a profile override, set the repository variable `RADAR_PROFILE_PATH` (for example `config/me.json`) and commit that file.

Scheduled workflows are off on a fresh fork until you enable them under the **Actions** tab. The Friday and Monday time gates (Tel Aviv, New York) are still written into those two workflow files; edit them there. Each workflow commits `data/music_radar.db` back to the repo. That database now holds your bans and the tracks you removed, so keep the repo private if you don't want that public.

## Tests

```bash
PYTHONPATH=src .venv/bin/pytest -q
```
