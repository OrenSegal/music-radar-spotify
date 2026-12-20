# Music Radar Spotify

Builds Spotify playlists from what indie and alternative music outlets are covering, shaped by what you actually keep, like and delete. Each playlist is a "radar" defined in one JSON profile: tune it, run several side by side, and it learns from you.

Forked from [nimrodgold/music-radar-spotify](https://github.com/nimrodgold/music-radar-spotify). This fork moves every tuning value into a profile, adds memory, taste signals and variety rules, schedules radars from the profile, and updates the Spotify calls for the February 2026 Web API changes.

## Built-in radars

| Radar | What it does | Schedule (in the profile) |
| --- | --- | --- |
| `daily` | Appends new singles, EPs and albums covered in the last 36 hours. Never adds the same track twice. | Daily 14:00 UTC |
| `weekly` | Replaces the playlist with the 25 releases most covered in the past 7 days, weighted by editorial picks and review scores. | Monday 09:00 New York |
| `anticipated` | One track from each of the 15 most covered new albums, plus MusicBrainz New Music Friday indie and alternative releases. | Friday 00:00 Tel Aviv |

Compilations, reissues, anniversary editions and non-release articles (tours, interviews, obituaries) are filtered out twice: once on the headline (`config/filters.json`) and once on Spotify metadata.

## Sources

Pitchfork, Stereogum, Consequence, NPR Music, Gorilla vs. Bear, Bandcamp Daily, Paste, The Line of Best Fit and KEXP, set in `config/feeds.json`. Each source has a `weight`, and `"enabled": false` turns one off. Every scan records how many items each feed returned, and `doctor` and `digest` flag feeds that came back empty three times in a row.

Radars can also read playlists: your own, a friend's public mix, or an editorial list (see [Seed-playlist radars](#seed-playlist-radars)).

## The Radar Profile

`config/profile.json` holds every value the code used to hardcode: scoring weights, editorial bonuses, MusicBrainz tags, age limits, caps, schedules and playlist names. Leave it as the defaults and put your changes in a second file:

```bash
echo '{"radars": {"weekly": {"max_tracks": 30}}, "exclude": {"artists": ["Some Band"]}}' > config/me.json
export RADAR_PROFILE_PATH=config/me.json
PYTHONPATH=src .venv/bin/python -m music_radar.cli profile   # the merged profile; save it as a preset
```

The override is deep-merged, so you only write what changes. Presets are just these files: keep a few and switch `RADAR_PROFILE_PATH`.

### Per-radar settings

| Key | Meaning |
| --- | --- |
| `type` | `press` (a track per covered release), `albums` (one track per album, with MusicBrainz) or `playlists` (tracks from seed playlists) |
| `schedule` | `{"tz": "Europe/London", "days": ["sat"], "hour": 8}`, `"days": "daily"`, or `{"enabled": false}` |
| `lookback_hours` / `lookback_days` | How far back to read coverage |
| `max_tracks` | Tracks per drop |
| `mode` | `append`, `replace`, or `rolling` (append, then drop the oldest past `max_size`) |
| `preserve_user_tracks` | Tracks you added by hand stay through a `replace` |
| `max_per_artist`, `max_per_album` | Variety caps, so one prolific artist or deluxe edition can't take over a drop |
| `slots` | `{"anchors": 0.2, "wildcards": 0.2}` reserves that share of the drop for familiar artists and for releases only one outlet picked up |
| `avoid_radars`, `avoid_days` | Skip tracks another radar added recently (for example `weekly` avoiding `daily`) |
| `max_release_age_days` | Older releases on Spotify are skipped |
| `release_kinds` | Any of `single`, `album`, `ep`, `unknown` |
| `skip_seen` | Never re-add a track this radar added before (`daily` uses it) |
| `seed_playlists` | For `playlists` radars: `[{"id": "...", "label": "Dana", "weight": 1.0}]` |
| `playlist_env` / `playlist_id` | Where the playlist id comes from (see [Playlist ids](#playlist-ids)) |
| `public`, `name`, `description`, `update_description` | Playlist details; `update_description` stamps the last update date |

### Taste settings

- **`exclude`**: blocked artists, title regexes (for example `"\\(live\\)"` or `"remix"`), and an explicit-content switch.
- **`memory`**: score penalties for tracks and artists from recent drops and for artists you removed, plus a bonus for artists whose tracks you liked.
- **`learning`**: how much a source's weight shifts with how its picks fare. `learn_from_likes` checks which radar tracks you saved to Liked Songs.
- **`familiarity`**: the comfort-vs-discovery dial. Artists you already play (your Spotify top artists and saved tracks) get `known_artist_weight` added: negative favours new names, positive keeps the drop anchored. They also count as anchors for `slots`.
- **`affinity`**: playlists whose artists you trust. Those artists get a boost and a "matches playlist Dana's mix" reason, and a track featuring one of them (or one of your known artists) as a collaborator gets "via collaborator X".
- **`http`**: feed timeout, parallel workers and User-Agent. Requests use a generic client name unless you set one; MusicBrainz asks for contact details, which go in `musicbrainz.user_agent`.
- **`genres`**: boost or block by Last.fm artist tag, for example `{"boost": {"shoegaze": 1.5}, "block": ["christmas"]}`. Needs `LASTFM_API_KEY`; tags are cached for 30 days.

## How it learns

Every track a radar writes goes into a ledger (`radar_tracks` in SQLite) with its sources and the reason it was picked. Each run then reads three signals:

1. **Removed by you**: a radar track missing from its playlist. The track never comes back and its artist gets a penalty for `memory.rejected_window_days`.
2. **Liked**: a radar track you saved to Liked Songs. Its artist gets a bonus.
3. **Per source**: outlets whose picks you keep and like more than average gain weight, and the others lose it, within `learning.min_multiplier` and `max_multiplier`.

Clearing or swapping a whole playlist (80% or more gone at once) is logged as a reset, not as rejections.

## Seed-playlist radars

A `playlists` radar pulls recent releases straight from other playlists. Tracks on more than one of them rank higher, and the usual age filter, caps, memory and bans all apply:

```json
{"radars": {"friends": {"type": "playlists", "name": "Friends' New Finds", "mode": "replace", "max_tracks": 20,
  "max_release_age_days": 60, "seed_playlists": [{"id": "PLAYLIST_ID_1", "label": "Dana"}, {"id": "PLAYLIST_ID_2", "label": "Sam"}],
  "schedule": {"tz": "UTC", "days": ["sun"], "hour": 10}}}}
```

## Why each track is there

Every track comes with a `why` line, such as `3 outlets: Pitchfork, Stereogum, KEXP; Best New Track; review 8.6/10; via collaborator X (+1)`, plus its slot (`core`, `anchor` or `wildcard`) and a Spotify link.

## Commands

```bash
PYTHONPATH=src .venv/bin/python -m music_radar.cli run weekly --dry-run    # diff only, writes nothing
PYTHONPATH=src .venv/bin/python -m music_radar.cli run weekly               # live
PYTHONPATH=src .venv/bin/python -m music_radar.cli triage weekly            # review picks one by one, then write
PYTHONPATH=src .venv/bin/python -m music_radar.cli run-due                  # every radar whose slot is due
PYTHONPATH=src .venv/bin/python -m music_radar.cli doctor                   # profile, feeds, auth, scopes, playlists, schedule
PYTHONPATH=src .venv/bin/python -m music_radar.cli digest --days 30         # taste report in markdown (or --json)
PYTHONPATH=src .venv/bin/python -m music_radar.cli insights                 # learned weights, rejections, bans
PYTHONPATH=src .venv/bin/python -m music_radar.cli ban artist "Some Band" --days 30
PYTHONPATH=src .venv/bin/python -m music_radar.cli unban artist "Some Band"
PYTHONPATH=src .venv/bin/python -m music_radar.cli export --format csv > radar-history.csv
PYTHONPATH=src .venv/bin/python -m music_radar.cli radars
```

In `triage`: Enter keeps a track, `s` skips it for good, `b` bans the artist for 30 days, `l` likes it (saves to Liked Songs) and keeps it, `o` prints the link, `q` keeps the rest. Add `--summary FILE` to `run` or `run-due` for a markdown summary. `daily`, `weekly` and `anticipated` still work as shortcuts for `run <name>`. Without Spotify credentials, `run` prints the press ranking only.

## Sync safety

- `--dry-run` reads the playlist and prints what would be added, how many tracks would go, and how many of your own tracks are kept. It writes nothing to Spotify or the ledger.
- A run that finds nothing leaves the playlist alone instead of emptying it.
- On a radar's first run, its existing playlist is adopted, so last week's tracks are not mistaken for your pins.
- The ledger is written only after Spotify accepts the change, so a failed write is retried on the next run.
- A playlist the radar creates is remembered, so a missing secret doesn't create a new one every run.
- Spotify calls retry on 429 (honouring `Retry-After`; a daily quota error stops at once), on 5xx for reads, and refresh an expired token mid-run. One failed lookup skips that release, and one failed radar doesn't stop the others.

## Spotify API notes (Personal tier, formerly Development Mode)

Checked against Spotify's current OpenAPI spec: playlist tracks moved from `/tracks` to `/items` (the track sits under `item`), playlists are created with `POST /me/playlists`, and likes are read and saved through `/me/library`. Two removals still affect results on a Personal-tier app:

- `popularity` is gone, so the `anticipated` radar can't pick an album's most-played track. It falls back to the first track.
- `/browse/new-releases` is gone, so `use_spotify_new_releases` returns nothing there.

## Setup

1. Install:
   ```bash
   uv venv .venv && uv pip install -r requirements-dev.txt
   ```
2. Create an app in the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) with redirect URI `http://127.0.0.1:8888/callback`. Put `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET` in `.env`.
3. Get a refresh token. The URL asks for playlist, top-artists and library scopes; the last two power familiarity, likes and triage.
   ```bash
   PYTHONPATH=src .venv/bin/python -m music_radar.cli auth-url
   # open the URL, approve, copy the ?code= value from the redirect
   PYTHONPATH=src .venv/bin/python -m music_radar.cli exchange-code "<CODE>"
   ```
   Put the `refresh_token` in `.env` as `SPOTIFY_REFRESH_TOKEN`.
4. Run `doctor`, then `run daily --dry-run`, then `run daily`.

### Environment variables

| Variable | Purpose |
| --- | --- |
| `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REFRESH_TOKEN` | Spotify access (required) |
| `SPOTIFY_REDIRECT_URI` | Defaults to `http://127.0.0.1:8888/callback` |
| `SPOTIFY_DAILY_PLAYLIST_ID`, `SPOTIFY_WEEKLY_PLAYLIST_ID`, `SPOTIFY_ANTICIPATED_PLAYLIST_ID` | Existing playlists for the built-in radars |
| `RADAR_PLAYLIST_IDS` | JSON map for any radar: `{"friends": "PLAYLIST_ID"}` |
| `RADAR_PROFILE_PATH` | Your profile overrides |
| `LASTFM_API_KEY` | Optional genre tags |
| `STATE_DB_PATH`, `FEEDS_CONFIG_PATH`, `FILTERS_CONFIG_PATH`, `PROFILE_DEFAULTS_PATH` | Optional file locations |
| `DAILY_LOOKBACK_HOURS`, `MAX_DAILY_ADDITIONS`, `WEEKLY_LOOKBACK_DAYS`, `WEEKLY_TOP_N`, `ANTICIPATED_LOOKBACK_DAYS`, `ANTICIPATED_TOP_N` | Legacy overrides for the built-in radars |

### Playlist ids

A radar looks for its playlist in this order: `playlist_id` in the profile, its `playlist_env` variable, `RADAR_PLAYLIST_IDS`, then the playlist it created on an earlier run. With none of these, the first live run creates a playlist and remembers it, so a new radar needs no secret at all.

## Automation on GitHub Actions

One workflow, `.github/workflows/radar.yml`, ticks hourly. It checks which radars are due using only the standard library (no install on the ticks with nothing to do), then runs them. A slot is due once its time has passed and stays due for `scheduler.grace_hours` (default 12), which covers GitHub's late cron starts and retries a failed run. You can also start it by hand for one radar, with an optional dry run. A separate `tests.yml` runs the test suite on pushes and pull requests.

- **Secrets:** `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REFRESH_TOKEN`, optionally the `SPOTIFY_*_PLAYLIST_ID` values, `RADAR_PLAYLIST_IDS` and `LASTFM_API_KEY`.
- **Variables:**
  - `RADAR_PROFILE_PATH` (commit that file)
  - `STATE_BACKEND`: `commit` by default, or `cache`
  - `RUN_SUMMARY=true` for a per-run summary
- **State:** with `commit`, `data/music_radar.db` is committed after each run. It holds your ledger, likes and bans, so on a public repo anyone can read it. With `cache`, the database lives in the Actions cache and never enters git. The hourly restore keeps the cache from expiring, but if the cache is ever lost, learning starts over. Run summaries list track names and show in run logs, which are public on a public repo.
- **Fresh fork:** scheduled workflows stay off until you enable them under the **Actions** tab.
- **Cost and upkeep:** each hourly tick is billed as at least one minute, so about 720 minutes a month plus the real runs. That's free on a public repo and fits in the 2,000 free minutes of a private one. GitHub turns off scheduled workflows on a public repo after 60 days without repository activity. The `commit` backend counts as activity; with `cache` on a public repo you may need to re-enable the workflow every couple of months.

## Tests

```bash
.venv/bin/pytest -q
```
