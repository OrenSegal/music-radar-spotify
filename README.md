# Music Radar

Spotify playlists built from what music outlets are covering, shaped by what you keep, like and skip. You use it from Spotify itself, from your assistant, or from one small page with three sliders.

Based on `nimrodgold/music-radar-spotify` by nimrodgold, which isn't public now. Only the changes made here are MIT licensed; see [License](#license).

## Pick a path

Three ways to run it, at no cost beyond Spotify: Spotify requires the owner of a developer app to have Premium. Each ends with `music-radar doctor`, which checks every piece and says what's missing.

| | You get | You need | Steps |
| --- | --- | --- | --- |
| **1. Just me, hands off** | Playlists that refresh on schedule; you steer them in Spotify by liking and removing | A GitHub account and a Spotify app | Click **Use this template**, clone it, run `music-radar setup --github`, turn on Actions |
| **2. Me and my assistant** | Path 1, plus "make my weekly more adventurous" or "start a techno radar" in Claude or another MCP client | Path 1, plus this repo on your computer | `claude mcp add music-radar -- .venv/bin/music-radar mcp`, and set `"control": {"run_via": "github"}` |
| **3. Share it** | A public page per radar with the playlist, reasons, RSS and a share button, listed in everyone else's gallery | Path 1 | `music-radar setup --share`, then `"publish": true` on the radars you want public |

Everything else runs on GitHub's free tier: Actions runs the radars, Pages hosts the site and your repo holds the settings. There's no server to run or pay for. If you'd rather have one, a free Oracle Cloud server can take over the schedule (see Running on a schedule).

## How you use it

**In Spotify.** Each radar is a playlist that refreshes on its own schedule. The playlist is the interface:

- Like a track and the radar leans toward that artist and the outlet that found it.
- Remove a track and it never comes back; the artist gets a penalty for a while.
- Add your own tracks and they stay through every refresh.

**From your assistant.** Run `music-radar mcp` as an MCP server and ask Claude (or any MCP client) things like "why is this Burial track on my weekly?", "make the weekly more adventurous", "ban this artist for a month", or "make me a jazz radar for Saturday mornings". It can preview before it changes anything.

**With three sliders.** `music-radar ui` opens a local page with three sliders per radar:

| Slider | Low end | High end |
| --- | --- | --- |
| Discovery | artists you already play | names you don't know |
| Variety | the picks most outlets agree on | spread across outlets and genres |
| Freshness | deep cuts from the back catalog | only what just came out |

Save, preview, done. Every slider starts at 50, which means "the defaults", and only the sliders you move are saved. They stand in for a dozen settings underneath; anything you set by hand in the profile still wins.

## What's in a radar

| Radar | What it does | When |
| --- | --- | --- |
| `daily` | New singles, EPs and albums covered in the last 36 hours, appended. | Daily 14:00 UTC |
| `weekly` | The 25 releases most covered this week, weighted by editorial picks and review scores. | Monday 09:00 New York |
| `anticipated` | One track from each of the 15 most covered new albums, plus MusicBrainz New Music Friday releases. | Friday 00:00 Tel Aviv |

| `radio` | Tracks that KEXP, BBC 6 Music and KCRW played this week, new releases first; more stations count for more. | Wednesday 15:00 UTC |
| `fresh` | New releases from ListenBrainz (MusicBrainz data) with your tags, press coverage counting extra. Long-tail by nature. | Saturday 15:00 UTC |

### You pick which playlists get made

A radar that has no Spotify playlist yet only previews. Nothing is created until you approve it:

```bash
music-radar pick                 # previews each waiting radar and asks y/n
music-radar approve network      # or approve by name
```

Your assistant can do the same (`preview_radar`, then `approve_radar`), and the slider page shows a "Create this playlist" checkbox. Approval is saved in `config/my-profile.json`; commit it so scheduled runs see it. Unapproved radars don't run on the schedule at all. To go back to creating playlists right away, set `"approval": {"new_playlists": false}`.

Covers are made from the album art of the radar's first picks, with the radar's name and a colour of its own. Set `"cover_art": false` on a radar for a plain cover, or leave `"cover"` off to keep your own image.

See [docs/FEATURES.md](docs/FEATURES.md) for the full feature list ([Hebrew](docs/FEATURES.he.md)).

### Scene radars and the radar of radars

A **scene** radar blends three signals for one scene: press in its lanes, what its radio stations play, and new releases with its tags. A track that shows up in more than one signal gets all their scores added, so agreement rises to the top. Each reason line shows where a track came from, for example "1 outlet: DJ Mag; played 2x on NTS".

The **network** radar ("radar of radars") reads the `radars.json` that every public radar site publishes, finds them all through the `music-radar-spotify` GitHub topic, and picks the tracks the most radars agree on. It needs no server: the more people publish radars, the better it gets. `min_radars` sets how many radars must agree, and `include_own` decides whether your own radars count.

The example setup runs eight public scene playlists (Indie, Electronic, Hip-Hop, Jazz, Experimental, Folk & Americana, Heavy, Global) on different days, plus the radar of radars on Sundays.

### Scene paths

Start a radar for a scene in one line. Each path bundles outlets, radio stations and genre tags:

```bash
music-radar paths                                   # list them
music-radar new electronic --path electronic         # scene: press + radio + new releases
music-radar new techno --path electronic --kind radio
music-radar new jazz_new --path jazz --kind fresh
music-radar new indie --path indie --kind press     # press coverage, radio as a bonus
```

| Path | Outlets | Stations |
| --- | --- | --- |
| indie | Pitchfork, Stereogum, DIY, Clash and others | KEXP, BBC 6 Music |
| electronic | Mixmag, DJ Mag, Inverted Audio, Stamp the Wax, 5 Mag | NTS (electronic, techno, house shows), SomaFM Beat Blender and cliqhop, FIP |
| hiphop | HipHopDX, Uproxx | NTS hip hop shows, SomaFM Fluid, KCRW |
| jazz | London Jazz News | SomaFM Sonic Universe, FIP |
| experimental | The Quietus | NTS experimental and ambient shows, SomaFM Drone Zone |
| folk | Aquarium Drunkard, No Depression, Saving Country Music | SomaFM Folk Forward, Boot Liquor |
| metal | Decibel | SomaFM Metal Detector |
| global | all outlets | FIP, NTS afro and latin shows, SomaFM Suburbs of Goa |

For electronic music, I found no public Resident Advisor feed, and its robots.txt disallows its API. So that path leans on NTS show tracklists, other radio and tagged new releases. Mixmag and DJ Mag are in it too, but their feeds are mostly news, so few stories name a release. Add your own paths under `paths` in the profile.

Any radar also gets a bonus for artists on the radio lately, and for artists similar to ones you liked (from ListenBrainz). Set `signals.rotation_weight` and `signals.similar_weight` to 0 to turn those off.

You can add more radars (from your assistant, or in `config/my-profile.json`):

- **`press`** radars, optionally limited to genre lanes: `indie`, `rock`, `experimental`, `folk`, `americana`, `country`, `metal`, `hiphop`, `pop`, `electronic`, `jazz`.
- **`playlists`** radars that pull new releases from friends' or editorial playlists.
- **`seed`** radars that start from artists you name and follow who they've worked with.
- **`best_of`** radars that collect everything you liked across your other radars.

## Sources

35 feeds from 28 outlets, set in `config/feeds.json`: Pitchfork, Stereogum, Consequence, NPR Music, Gorilla vs. Bear, Bandcamp Daily, Paste, The Line of Best Fit, KEXP, The Quietus, DIY, Clash, BrooklynVegan, PopMatters, NME, SPIN, Aquarium Drunkard, No Depression, Saving Country Music, Decibel, HipHopDX, Uproxx, Inverted Audio, DJ Mag, Mixmag, Stamp the Wax, 5 Mag and London Jazz News. Each has a weight and a genre lane, and `"enabled": false` turns one off.

Headlines are parsed into artist and title, and a Spotify match only counts if it's by the artist the outlet named. Compilations, reissues, anniversary editions, roundups and non-release stories are filtered out.

**Variety between sources** is enforced, not hoped for. No single outlet (all of Pitchfork's feeds count as one) fills more than a third of a drop by default, and a genre lane can be capped too. An artist that other outlets covered under a different title, say the single in one and the album in another, gets partial credit for that consensus. These caps are soft: a release several outlets agree on always gets in, and the caps relax if the week is too thin to fill the drop.

## How it decides, and why each track is there

Every track carries a reason, for example `3 outlets: DIY, Pitchfork, Stereogum; Best New Track; via collaborator Kode9 (+1)`. Your assistant can read these back to you. What feeds the score:

- **Coverage:** how many outlets covered the release, weighted by outlet, plus editorial picks and review scores.
- **Your reactions:** likes, removals and bans. Outlets and seed playlists whose picks you keep gain weight over time, and the others lose it.
- **Your taste:** artists from your Spotify top artists and saved tracks, artists on playlists you trust, and their collaborators. Optional Last.fm genre boosts and blocks.
- **Variety rules:** caps per artist, album, outlet and genre; reserved slots for familiar artists, lone-outlet finds and deep cuts; and no repeats from recent drops.

## Sharing on Spotify

- Make a radar's playlist public (`"public": true`) and it's searchable in Spotify by its name and description. The description names the outlets it draws on.
- A playlist the radar creates gets a generated cover with its name and date. Set `"cover": true` to refresh the cover on every run; covers on playlists you made are left alone otherwise.
- Friends' public playlists can feed a `playlists` radar of yours.
- Optional: a static page per radar with a Spotify embed, a reason per track, an RSS feed, a preview image for links and a share button (`music-radar setup --share` sets it up on GitHub Pages). Only radars with `"publish": true` appear.
- Every public site lists the other public radars. `setup --share` tags your repo with the `music-radar-spotify` topic, and each site's gallery finds the others through GitHub search, so there's no central server. Each page also has a **Make your own radar, free** button that starts a copy of the template.
- Covers on radar-made playlists show your site's address, so a playlist found in Spotify leads back to the page and the template.

## Setup

```bash
uv venv .venv && uv pip install -e '.[mcp]'
music-radar setup --github      # Spotify login in the browser, saves .env, optionally sets GitHub secrets
music-radar doctor              # checks feeds, login, permissions, playlists, schedules
music-radar run daily --dry-run
```

You need a Spotify app from the [developer dashboard](https://developer.spotify.com/dashboard) with redirect URI `http://127.0.0.1:8888/callback`. On Spotify's free Personal tier an app serves you and up to five people you add, for personal, non-commercial use. That fits running this for yourself, which is what this repo is for.

### Connect your assistant

```bash
claude mcp add music-radar -- /path/to/music-radar-spotify/.venv/bin/music-radar mcp
```

Other MCP clients take the same command. The tools are `list_radars`, `list_paths`, `set_dials`, `preview_radar`, `run_radar`, `why_track`, `ban`, `unban`, `create_radar`, `taste_profile` and `taste_digest`. The `tune_my_radars` prompt has the assistant read your taste profile and suggest up to three changes.

Dials, new radars and bans from the assistant or the slider page land in `config/my-profile.json`. Commit it so the scheduled runs use them too.

If the radars run on GitHub Actions, set `"control": {"run_via": "github"}` in that file. Then "run my weekly now" asks the workflow to run, through the `gh` CLI, instead of writing to Spotify from your laptop. That keeps one history and one set of playlist ids. `why_track` and `taste_digest` read the local database, so they only see scheduled runs with the default `commit` state backend after a `git pull`.

### Radio history

KEXP and KCRW keep a history, so one scan a day sees the whole week. SomaFM, BBC 6 Music and FIP only show what's playing now. Set `"radio": {"poll_every_hours": 1}` to sample them every hour. That's about 720 short runs a month: free on a public repo, within the free 2,000 minutes on a private one. With the default `commit` state backend it also means a database commit every hour; use `cache` to avoid that. NTS (`nts` or `nts:<genre>`) reads the tracklists of recent shows, so it needs no hourly sampling.

## Running on a schedule

### Recommended: an Oracle Cloud Always Free server

A small server of your own runs the radars every hour, keeps the history out of git and backs it up nightly. Full guide: [deploy/oracle/README.md](deploy/oracle/README.md).

1. Create an Ubuntu 24.04 instance on Oracle Cloud's Always Free tier (Ampere A1 or the AMD micro) and `ssh` in.
2. `git clone` this repo and run `sudo bash deploy/oracle/install.sh`.
3. Fill in `/etc/music-radar/env` with your Spotify credentials and playlist ids.
4. Set the repo variable `SCHEDULER=oracle` so the workflow stops its hourly runs.
5. Run `sudo bash /opt/music-radar/deploy/oracle/migrate.sh` to move your history over and start the timer.
6. `sudo systemctl start music-radar` and check `journalctl -u music-radar`.

### Fallback: GitHub Actions

One workflow ticks hourly and runs each radar whose time has come. It also sends a weekly digest, and alerts you if a radar fails, through ntfy or a Slack/Discord webhook.

- **Secrets:** `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REFRESH_TOKEN`. Optional: playlist ids, `RADAR_PLAYLIST_IDS` (JSON), `LASTFM_API_KEY`, `NTFY_TOPIC`, `NOTIFY_WEBHOOK_URL`.
- **Variables:**
  - `STATE_BACKEND=cache` keeps your history out of git.
  - `RUN_SUMMARY=true` adds a summary to each run.
  - `PUBLISH_SITE=true` deploys the site to GitHub Pages.
- **State:** the default backend commits `data/music_radar.db` (your likes, removals and bans) to the repo. On a public repo, use `cache` or make the repo private. The cache backend makes no commits, so GitHub may switch off the schedule after 60 days without other activity in the repo. The database belongs to the repository that wrote it: a copy made from the template moves the file it came with aside and starts its own, so new playlists wait for your approval.
- **Cost:** about 720 billed minutes a month on a private repo, within the free 2,000. Free on public repos.
- **Fresh fork:** turn on workflows in the Actions tab.

## Commands

```bash
music-radar ui                         # three sliders per radar
music-radar mcp                        # assistant server (stdio)
music-radar run weekly [--dry-run]     # refresh one radar now
music-radar run weekly --adopt         # and let it replace every track on the playlist, yours too
music-radar triage weekly              # go through picks one by one before they're written
music-radar run-due                    # every radar that's due (the workflow uses this)
music-radar digest --days 30 [--notify]
music-radar ban artist "Some Band" --days 30
music-radar export --format csv > radar-history.csv
music-radar health                     # last run per radar; exits 1 if the hourly run stalled
music-radar doctor | insights | radars | profile | site | scan
```

## Safety

- `--dry-run` and assistant previews write nothing.
- A run that finds nothing leaves the playlist alone.
- If you edit the playlist while a run is working, that run backs off and the next one retries.
- Your own tracks survive refreshes, and so does everything that was on a playlist before the radar's first run there. If those tracks are the radar's own older picks (you lost its history, say), run `music-radar run <radar> --adopt` once. That hands it every track on the playlist, including ones you added.
- Clearing a playlist is treated as a reset, not as a rejection of every artist.
- Spotify rate limits are respected, and one broken feed or radar doesn't stop the rest.

## Limits on Spotify's Personal tier

- Track popularity isn't available, so "most played track on the album" falls back to the first track.
- Spotify's new-releases feed isn't available.
- Serving the public from one hosted app needs Spotify's Business tier: a registered business, verification and approval.

## Configuration reference

Everything tunable is in `config/profile.json`. Put your changes in `config/my-profile.json` (loaded automatically) or point `RADAR_PROFILE_PATH` at another file. `music-radar profile` prints the merged result. Old environment variables (`WEEKLY_TOP_N` and the rest) still work. Per-radar keys include:

- `type`, `schedule`, `lookback_days`, `max_tracks`, `dials`
- `mode` (`append`, `replace`, `rolling`), `removal_means` (`reject` or `done`)
- `source_groups`, `max_source_share`, `max_group_share`, `slots`, `freshness`
- `avoid_radars`, `public`, `publish`, `cover`

## License

The changes made in this repository are MIT licensed (see [LICENSE](LICENSE)). The code it started from has no license and stays under its author's copyright. Parts of it are still here, so the repository as a whole is not MIT licensed, even though GitHub labels it that way. [NOTICE.md](NOTICE.md) lists the files.

## Tests

```bash
uv pip install -e '.[dev]' && .venv/bin/pytest -q
```
