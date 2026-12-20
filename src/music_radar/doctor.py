"""Health checks: profile, feeds, Spotify auth and scopes, playlists, Last.fm, schedule."""

from __future__ import annotations

import os
from collections import Counter
from datetime import datetime, timezone

import requests

from .config import AppSettings, load_feeds
from .fetcher import fetch_all_sources
from .pipeline import _build_spotify_client, resolve_playlist_id
from .profile import radar_settings
from .schedule import due_radars, last_occurrence
from .spotify import FEATURE_SCOPES
from .storage import StateStore


def run_doctor(settings: AppSettings, profile: dict, store: StateStore, offline: bool = False) -> list[dict]:
    checks: list[dict] = []

    def add(check: str, status: str, detail: str) -> None:
        checks.append({"check": check, "status": status, "detail": detail})

    add("profile", "ok", f"{len(profile['radars'])} radars: {', '.join(profile['radars'])}")
    feeds = load_feeds(settings.feeds_path)
    if not offline:
        counts = Counter(a.source_id for a in fetch_all_sources(feeds))
        empty = [f.id for f in feeds if not counts.get(f.id)]
        add("feeds", "warn" if empty else "ok", f"{len(feeds) - len(empty)}/{len(feeds)} returned items" + (f"; empty: {', '.join(empty)}" if empty else ""))
    if not offline:
        import requests

        from .pipeline import all_stations
        from .signals import fetch_plays, fresh_releases, window_start

        session, since = requests.Session(), window_start(1)
        quiet = [s for s in all_stations(profile) if not fetch_plays(s, session, since)]
        n = len(all_stations(profile))
        add("radio", "warn" if quiet else "ok", f"{n - len(quiet)}/{n} stations answered" + (f"; quiet: {', '.join(quiet)}" if quiet else ""))
        if any(r.get("type") == "fresh" for r in profile["radars"].values()):
            got = len(fresh_releases(session, 3))
            add("listenbrainz", "ok" if got else "warn", f"{got} fresh releases in the last 3 days" if got else "no answer; fresh radars will be empty this run")
    dead = store.dead_sources()
    if dead:
        add("feed history", "warn", f"empty in each of the last 3 scans: {', '.join(dead)}; fix the URL or set enabled: false")

    spotify = _build_spotify_client(settings)
    if spotify is None:
        add("spotify", "error", "SPOTIFY_CLIENT_ID / SECRET / REFRESH_TOKEN not all set")
    elif not offline:
        try:
            spotify._ensure_token()
            add("spotify auth", "ok", "refresh token works")
            wanted = {
                "familiarity": profile.get("familiarity", {}).get("enabled"),
                "learn_from_likes": profile["learning"].get("learn_from_likes"),
                "triage_like": True,
            }
            for feature, on in wanted.items():
                missing = FEATURE_SCOPES[feature] - spotify.granted_scopes
                if on and missing and spotify.granted_scopes:
                    level = "warn" if feature == "triage_like" else "error"
                    add(f"scope: {feature}", level, f"token lacks {', '.join(sorted(missing))}; re-run auth-url and exchange-code")
        except requests.RequestException as exc:
            add("spotify auth", "error", f"token refresh failed: {exc}")

    for name in profile["radars"]:
        r = radar_settings(profile, name)
        pid = resolve_playlist_id(r, name, store)
        if not pid:
            add(f"radar {name}", "warn", "no playlist yet; first live run creates one" + (f" (save it as {r['playlist_env']})" if r.get("playlist_env") else "; on GitHub Actions add its id to RADAR_PLAYLIST_IDS"))
        elif spotify is not None and not offline:
            try:
                n = len(spotify.get_playlist_items(pid))
                add(f"radar {name}", "ok", f"playlist {pid} readable, {n} tracks")
            except requests.RequestException as exc:
                add(f"radar {name}", "error", f"playlist {pid} unreadable: {exc}")
        occ = last_occurrence(r.get("schedule") or {}, datetime.now(timezone.utc))
        add(f"schedule {name}", "ok", f"last slot {occ:%Y-%m-%d %H:%M} UTC" if occ else "not scheduled")

    genres = profile.get("genres", {})
    if (genres.get("boost") or genres.get("block")) and not os.getenv("LASTFM_API_KEY"):
        add("genres", "warn", "genre rules set but LASTFM_API_KEY is missing, so they are ignored")
    add("due now", "ok", ", ".join(due_radars(profile, store.last_runs())) or "nothing")
    return checks
