# Music Radar: what this fork adds

This is a write-up of the changes in a fork of `nimrodgold/music-radar-spotify`. The original repo has since been deleted from GitHub. The idea is the same: Spotify playlists built from what music outlets are covering. The fork grew into a small system you can steer from Spotify, from an assistant, or from one page with three sliders.

The goal of this document is to suggest merging the changes back. It is a pitch first and a reference second.

## In short

- It reads 35 press feeds, plus radio playlists and new-release data, and builds playlists from them.
- Every track has a reason, so you can see why it is there.
- It learns from what you like, keep and remove.
- It is safe by default: dry runs, hand-added tracks survive, rate limits are respected.
- It runs on the GitHub free tier. No server.
- It is a superset of the original. Old environment settings still work.

## Sources and variety

- 35 feeds in `config/feeds.json`. Each has a weight and a genre lane. `"enabled": false` turns one off.
- Headlines are parsed into artist and title. A Spotify match only counts if it is by the artist the outlet named.
- Compilations, reissues, anniversary editions, roundups and non-release stories are filtered out. So are live versions and soundtracks, by title pattern.
- Variety is enforced, not hoped for:
  - No single outlet fills more than a third of a drop by default (`max_source_share`).
  - A genre lane can be capped too (`max_group_share`).
  - Caps per artist and per album.
  - Reserved slots for familiar artists, lone-outlet finds and deep cuts.
  - No repeats from recent drops.
- The caps are soft. A release several outlets agree on always gets in. The caps relax if the week is too thin to fill the drop.
- Outside the press feeds: MusicBrainz New Music Friday releases, ListenBrainz new releases, and optional Last.fm genre boosts and blocks.

## Radar types

A radar is one playlist with its own schedule and settings. The `type` key picks how it finds tracks.

| Type | What it does |
| --- | --- |
| `press` | New releases covered by outlets in the lookback window. Can be limited to genre lanes. |
| `albums` | One track from each of the most covered new albums. This is the "anticipated" radar. |
| `scene` | One scene, three signals: press in its lanes, what its radio stations play, new releases with its tags. A track in more than one signal gets the scores added. |
| `radio` | Tracks that stations played this week. KEXP, BBC 6 Music, KCRW, FIP, SomaFM and NTS show tracklists. More stations count for more. |
| `fresh` | New releases from ListenBrainz with your tags. Press coverage counts extra. Long-tail by nature. |
| `seed` | Start from artists you name and follow who they worked with. |
| `best_of` | Everything you liked across your other radars. |
| `playlists` | New releases from friends' or editorial playlists. |
| `network` | The radar of radars. See below. |

### Scene paths

A path bundles outlets, radio stations and genre tags for one scene. The profile ships with indie, electronic, hiphop, jazz, experimental, folk, metal and global. You can add your own under `paths`.

```bash
music-radar paths
music-radar new techno --path electronic --kind radio
```

### Radar of radars

The `network` radar reads the `radars.json` that every public radar site publishes. It finds those sites through the `music-radar-spotify` GitHub topic. It picks the tracks the most radars agree on. `min_radars` sets how many must agree. `include_own` decides whether your own radars count.

There is no central server. The more people publish radars, the better it gets.

### Bonuses on any radar

- Artists on the radio lately get a bonus (`signals.rotation_weight`).
- Artists similar to ones you liked get a bonus, from ListenBrainz (`signals.similar_weight`).
- Set either to 0 to turn it off.

## Control

Everything lives in one profile. `config/profile.json` has the defaults. Your changes go in `config/my-profile.json`, which is merged on top. `music-radar profile` prints the result.

### Three dials

Each radar has three dials, 0 to 100:

- Discovery: artists you already play, or names you do not know.
- Variety: the picks most outlets agree on, or a spread across outlets and genres.
- Freshness: deep cuts from the back catalog, or only what just came out.

Every dial starts at 50, which means "the defaults". Only the dials you move are saved. They stand in for about a dozen settings. Anything you set by hand in the profile still wins.

### Slider page

`music-radar ui` opens a local page with the three sliders per radar. Save, preview, done. It only listens on your machine.

### MCP server

`music-radar mcp` runs an MCP server over stdio. Any MCP client can use it. Tools: `list_radars`, `list_paths`, `set_dials`, `preview_radar`, `run_radar`, `why_track`, `ban`, `unban`, `create_radar`, `taste_profile`, `taste_digest`. There is also a `tune_my_radars` prompt. It has the assistant read your taste profile and suggest up to three changes.

Examples you can say: "why is this track on my weekly?", "make the weekly more adventurous", "ban this artist for a month", "make me a jazz radar".

If the radars run on GitHub Actions, set `"control": {"run_via": "github"}`. Then "run my weekly now" asks the workflow to run, through the `gh` CLI. That keeps one history and one set of playlist ids.

### CLI

```bash
music-radar setup --github      # Spotify login in the browser, saves .env, optional GitHub secrets
music-radar doctor              # checks feeds, login, scopes, playlists, schedules
music-radar run weekly --dry-run
music-radar triage weekly       # go through picks one by one before they are written
music-radar new, paths, radars, profile, insights, ban, unban, export, digest, site
```

### Approval before a playlist is created

New playlists wait for the owner's approval before they are created.

- `music-radar pick` and `music-radar approve` on the command line.
- An MCP tool for the same.
- A checkbox on the slider page.

### Setup without copying a token by hand

`music-radar setup` opens the Spotify login in the browser, catches the callback, and saves the credentials to `.env`. With `--github` it also stores them as GitHub Actions secrets through `gh`. You still need your own Spotify developer app (client id and secret). You do not have to run the token exchange yourself.

## Learning and memory

Everything is kept in a small SQLite database.

- Likes, removals and bans are recorded per track and per artist.
- A removed track does not come back. The artist gets a penalty for a window of time (`rejected_artist_penalty`).
- A liked artist gets a bonus (`loved_artist_bonus`).
- Outlets and seed playlists whose picks you keep gain weight over time. The others lose it. The multiplier stays between 0.5 and 1.5 by default.
- Liked then removed is not counted as a rejection.
- Clearing a whole playlist is treated as a reset, not as a rejection of every artist (`mass_removal_ratio`).
- Taste signals: your Spotify top artists, saved tracks, artists on playlists you trust, and their collaborators.
- Every track carries a reason, for example `3 outlets: DIY, Pitchfork, Stereogum; Best New Track; via collaborator Kode9 (+1)`. The assistant can read these back.
- `music-radar digest` reports what the radars added, and what you kept, liked and removed. It can go to ntfy or a Slack or Discord webhook.
- `music-radar export` writes the full ledger as JSON or CSV.

## Safety

- `--dry-run` and assistant previews write nothing.
- Your own tracks survive refreshes (`preserve_user_tracks`).
- A run that finds nothing leaves the playlist alone. It never empties a playlist, and it never creates an empty one.
- If you edit a playlist while a run is working, that run backs off and the next one retries.
- Spotify rate limits are respected. Requests are paced and back off 5 to 60 seconds. When Spotify sends a longer limit, the batch stops cleanly and a cooldown is stored. The scheduler skips radars until the cooldown ends. Radars left empty by a failed run are refilled.
- One broken feed or radar does not stop the rest.
- `music-radar doctor` checks the profile, feeds, login, scopes, playlists and schedules and says what is missing.
- Failures are sent to ntfy or a webhook.

## Sharing

- A radar's playlist can be public (`"public": true`). It is then searchable in Spotify by name and description. The description names the outlets.
- A static site per radar, with a Spotify embed, a reason per track, an RSS feed, a preview image and a share button. `music-radar setup --share` sets it up on GitHub Pages. Only radars with `"publish": true` appear.
- A gallery: every public site lists the other public radars. They are found through the GitHub topic, so there is no central server.
- A **Make your own radar, free** button on each page starts a copy of the template.
- Generated covers: the cover is built from the album art of the radar's picks, with the radar's name. A playlist the radar creates gets one. Covers on playlists you made are left alone unless you set `"cover": true`. This needs the `ugc-image-upload` scope.

## Deployment

- One workflow ticks hourly and runs each radar whose time has come.
- Schedules are per radar, with a time zone.
- It sends a weekly digest and failure alerts.
- Secrets: `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REFRESH_TOKEN`. Others are optional.
- State backend: `commit` (default) commits the database to the repo. `cache` keeps your history out of git.
- Free on a public repo. On a private repo it fits the free minutes.
- Pages hosts the site.
- A separate workflow runs the tests. A check confirms the profile and schedule load with only the standard library.

## How to adopt it

The fork is a superset.

- The old environment variables (`WEEKLY_TOP_N` and the rest) still work.
- The original three playlists exist as the `daily`, `weekly` and `anticipated` radars.
- New things are off or opt-in: public playlists, the site, covers, assistant control.
- A merge can go in steps:
  1. The profile and the radar types.
  2. Learning, memory and safety.
  3. Dials, slider page and MCP server.
  4. Sharing and the site.
- Run `music-radar doctor` after each step.

## Limits

- Spotify requires Premium for the owner of a developer app.
- On the Personal tier, some API parts were removed. Track popularity is not available, so "most played track on the album" falls back to the first track. The new-releases feed is not available either.
- On that tier an app serves the owner and up to five added users, for personal, non-commercial use.
- There is no hosted multi-user login. Serving the public from one app needs Spotify's Business tier.
- No Resident Advisor feed is used. There is no public feed, and its robots.txt disallows its API. The electronic path leans on NTS tracklists, other radio and tagged new releases.
- KEXP and KCRW keep a history. SomaFM, BBC 6 Music and FIP only show what is playing now, so they need hourly sampling (`radio.poll_every_hours`).
- With the cache state backend, GitHub may switch off the schedule after 60 days without other activity in the repo.
- `why_track` and `taste_digest` read the local database. They only see scheduled runs after a `git pull`.
