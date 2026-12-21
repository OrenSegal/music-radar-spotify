"""Command-line interface for Music Radar Spotify."""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone

from .config import load_settings
from .digest import build_digest, digest_markdown
from .doctor import run_doctor
from .pipeline import Pick, learned_source_multipliers, run_radar, scan_and_store, summary_markdown
from .profile import load_profile, radar_settings
from .notify import notify
from .schedule import due_radars, last_occurrence
from .spotify import build_auth_url, exchange_code_for_tokens
from .storage import StateStore

LEGACY_COMMANDS = ("daily", "weekly", "anticipated")
HEARTBEAT = "__run_due__"  # radar_runs row written when a whole run-due finishes cleanly


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def _triage_decider(ban_days: int):
    def decide(picks: list[Pick], spotify, store) -> list[Pick]:
        if not sys.stdin.isatty():
            raise SystemExit("triage needs an interactive terminal")
        print("Enter=keep  s=skip (never suggest again)  b=ban artist  l=like + keep  o=show link  q=keep the rest")
        kept: list[Pick] = []
        liked: list[str] = []
        for i, p in enumerate(picks):
            while True:
                ans = input(f"[{i + 1}/{len(picks)}] {p.artist} - {p.match.track_name}  ({'; '.join(p.why)}) > ").strip().lower()
                if ans != "o":
                    break
                print("   ", p.match.external_url or "(no link)")
            if ans == "q":
                kept += picks[i:]
                break
            if ans == "s":
                store.add_ban("track", p.match.track_id, days=None, reason="triage skip")
            elif ans == "b":
                store.add_ban("artist", p.artist, days=ban_days, reason="triage")
            else:
                if ans == "l":
                    liked.append(p.match.track_uri)
                kept.append(p)
        if liked:
            try:
                spotify.save_to_library(liked)
            except Exception as exc:  # missing user-library-modify scope shouldn't lose the triage
                print(f"Couldn't save likes ({exc}); re-run auth-url to grant user-library-modify.", file=sys.stderr)
        return kept

    return decide


def _append_summary_text(path: str | None, text: str) -> None:
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")


def _append_summary(path: str | None, result: dict) -> None:
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(summary_markdown(result) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Automated Spotify playlists from indie music publications.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("scan", help="Fetch all feeds, apply exemption filters, and store in SQLite")

    def add_run_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument("--dry-run", action="store_true", help="Show the playlist diff without writing anything")
        p.add_argument("--no-fetch", action="store_true", help="Use cached SQLite articles without re-fetching")
        p.add_argument("--summary", default=None, help="Append a markdown summary to this file (e.g. $GITHUB_STEP_SUMMARY)")

    p_run = sub.add_parser("run", help="Run any radar defined in the profile")
    p_run.add_argument("radar", help="Radar name (see 'radars')")
    shortcuts = [sub.add_parser(name, help=f"Shortcut for 'run {name}'") for name in LEGACY_COMMANDS]
    for p in [p_run, *shortcuts]:
        add_run_flags(p)
        p.add_argument("--adopt", action="store_true", help="Hand every track on the playlist to the radar, yours included, so it may replace them")

    p_due = sub.add_parser("run-due", help="Run every radar whose schedule slot is due (used by the hourly workflow)")
    add_run_flags(p_due)
    p_tri = sub.add_parser("triage", help="Review a radar's picks one by one before anything is written")
    p_tri.add_argument("radar")
    p_tri.add_argument("--no-fetch", action="store_true")
    p_dig = sub.add_parser("digest", help="Taste report: what the radars added, what you kept, liked and removed")
    p_dig.add_argument("--days", type=int, default=30)
    p_dig.add_argument("--json", action="store_true")
    p_dig.add_argument("--notify", action="store_true", help="Also send it to NTFY_TOPIC / NOTIFY_WEBHOOK_URL")
    p_doc = sub.add_parser("doctor", help="Check profile, feeds, Spotify auth and scopes, playlists, schedule")
    p_doc.add_argument("--offline", action="store_true", help="Skip network checks")
    sub.add_parser("radars", help="List radars in the merged profile")
    sub.add_parser("profile", help="Print the merged Radar Profile (save it as a preset)")
    sub.add_parser("insights", help="Show learned source weights, bans and recent rejections")

    p_cov = sub.add_parser("covers", help="Redraw the covers of playlists the radar owns")
    p_cov.add_argument("radars", nargs="*")
    p_cov.add_argument("--queue", action="store_true", help="Do it on the next scheduled run (after any Spotify cooldown)")
    p_pick = sub.add_parser("pick", help="Preview each radar that has no playlist yet and choose which ones to create")
    p_pick.add_argument("--show", type=int, default=8, help="Tracks to show per preview")
    p_appr = sub.add_parser("approve", help="Let radars create their Spotify playlists")
    p_appr.add_argument("radars", nargs="+")
    p_appr.add_argument("--undo", action="store_true", help="Withdraw approval")
    p_ban = sub.add_parser("ban", help="Keep an artist or track out of every radar")
    p_ban.add_argument("kind", choices=["artist", "track"])
    p_ban.add_argument("value", help="Artist name or Spotify track id")
    p_ban.add_argument("--days", type=int, default=None, help="Expire after N days (default: forever)")
    p_unban = sub.add_parser("unban", help="Lift a ban")
    p_unban.add_argument("kind", choices=["artist", "track"])
    p_unban.add_argument("value")

    p_exp = sub.add_parser("export", help="Export the radar ledger (every track added, why, and its fate)")
    p_exp.add_argument("--format", choices=["json", "csv"], default="json")
    p_exp.add_argument("--radar", default=None)

    p_setup = sub.add_parser("setup", help="Guided setup: Spotify login, .env, optional GitHub secrets")
    p_setup.add_argument("--github", action="store_true", help="Also store the credentials as GitHub Actions secrets (gh)")
    p_setup.add_argument("--secrets-only", action="store_true", help="Upload saved credentials to GitHub without logging in again")
    p_setup.add_argument("--share", action="store_true", help="Also turn on the public site and list it in other radars' galleries")
    p_new = sub.add_parser("new", help="Add a radar, e.g. new techno --path electronic --kind radio")
    p_new.add_argument("name")
    p_new.add_argument("--path", help="scene bundle from the profile's paths")
    p_new.add_argument("--kind", default="scene", choices=["scene", "press", "radio", "fresh"])
    p_new.add_argument("--title", default="")
    p_new.add_argument("--day", default="fri")
    p_new.add_argument("--hour", type=int, default=9)
    p_new.add_argument("--tz", default="UTC")
    sub.add_parser("paths", help="List scene bundles")
    sub.add_parser("mcp", help="Run the MCP server (stdio) so assistants can steer your radars")
    p_ui = sub.add_parser("ui", help="Open the three-slider settings page (local only)")
    p_ui.add_argument("--port", type=int, default=8765)
    p_ui.add_argument("--no-browser", action="store_true")
    sub.add_parser("health", help="Last run per radar; exits 1 if run-due hasn't finished in 3 hours")
    p_note = sub.add_parser("notify", help="Send a message through NTFY_TOPIC / NOTIFY_WEBHOOK_URL (used by the server alert)")
    p_note.add_argument("title")
    p_note.add_argument("body", nargs="?", default="")
    p_site = sub.add_parser("site", help="Build the public site for radars with publish: true")
    p_site.add_argument("--out", default="_site")
    sub.add_parser("auth-url", help="Print the Spotify OAuth authorization URL")
    p_ex = sub.add_parser("exchange-code", help="Exchange Spotify OAuth code for a refresh token")
    p_ex.add_argument("code", help="Authorization code from the redirect URL")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    settings = load_settings()

    if args.command == "notify":  # before the profile and DB load, so it works when those are what broke
        return 0 if notify(args.title, args.body or args.title) else 1

    if args.command in ("new", "paths"):
        from .control import Radar

        ctl = Radar(settings)
        if args.command == "paths":
            for k, v in ctl.paths().items():
                print(f"{k:13} {v['title']}: lanes {', '.join(v.get('lanes') or ['all'])}; stations {', '.join(v.get('stations', []))}")
            return 0
        out = ctl.create_radar(args.name, args.title, path=args.path, kind=args.kind, weekday=args.day, hour=args.hour, tz=args.tz)
        print(json.dumps(out, indent=2))
        return 0

    if args.command == "mcp":
        try:
            from .mcp_server import main as mcp_main
        except ImportError:
            print("Install the MCP extra: pip install 'music-radar[mcp]'", file=sys.stderr)
            return 1
        mcp_main()
        return 0

    if args.command == "ui":
        from .ui import serve

        serve(args.port, not args.no_browser)
        return 0

    if args.command == "setup":
        from .config import ROOT_DIR
        from .setup_wizard import push_secrets, run_setup

        if args.secrets_only:
            return push_secrets(settings)

        return run_setup(ROOT_DIR / ".env", settings.spotify_client_id, settings.spotify_client_secret,
                         settings.spotify_redirect_uri, args.github or args.share, args.share,
                         load_profile(settings.profile_path, settings.profile_override_path).get("site", {}).get("topic", "music-radar-spotify"))

    if args.command in ("auth-url", "exchange-code"):
        if not settings.spotify_client_id or (args.command == "exchange-code" and not settings.spotify_client_secret):
            print("Error: set SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET in .env first.", file=sys.stderr)
            return 1
        if args.command == "auth-url":
            print(build_auth_url(settings.spotify_client_id, settings.spotify_redirect_uri))
        else:
            tokens = exchange_code_for_tokens(
                settings.spotify_client_id, settings.spotify_client_secret, args.code, settings.spotify_redirect_uri
            )
            _print({"refresh_token": tokens.get("refresh_token"), "scope": tokens.get("scope")})
        return 0

    profile = load_profile(settings.profile_path, settings.profile_override_path)
    store = StateStore(settings.db_path)

    if args.command == "scan":
        kept, exempt = scan_and_store(settings, profile)
        _print(
            {
                "kept": len(kept),
                "exempt": len(exempt),
                "sample_kept": [
                    {"source": a.source_name, "artist": a.artist, "release": a.release_title, "kind": a.release_kind,
                     "tags": a.notable_tags, "title": a.title}
                    for a in kept[:15]
                ],
                "sample_exempt": [{"source": a.source_name, "reason": a.exempt_reason, "title": a.title} for a in exempt[:15]],
            }
        )
        return 0

    if args.command == "run" or args.command in LEGACY_COMMANDS:
        name = args.radar if args.command == "run" else args.command
        if name not in profile["radars"]:
            print(f"Error: unknown radar {name!r}; known: {', '.join(profile['radars'])}", file=sys.stderr)
            return 1
        from .spotify import SpotifyRateLimited

        try:
            result = run_radar(settings, profile, name, dry_run=args.dry_run, refresh_feeds=not args.no_fetch,
                               adopt=args.adopt)
        except SpotifyRateLimited as exc:
            until = store.set_cooldown(exc.retry_after or 600)
            print(f"Spotify rate limit: {exc}. Playlist left as it was; scheduled runs resume after {until}.", file=sys.stderr)
            return 75  # EX_TEMPFAIL: the workflow stops the rest of the batch on this
        _append_summary(args.summary, result)
        _print(result)
        return 0

    if args.command == "run-due":
        import fcntl

        from .schedule import effective_due

        lock = open(settings.db_path.with_suffix(".lock"), "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # released when the process exits
        except BlockingIOError:
            print("Another run-due is still running; skipping this tick.", file=sys.stderr)
            return 0
        due = effective_due(profile, store)
        print(f"Due: {', '.join(due) or 'nothing'}", file=sys.stderr)
        failed = False
        fetched = args.no_fetch
        for name in due:
            try:
                result = run_radar(settings, profile, name, dry_run=args.dry_run, refresh_feeds=not fetched)
                # one feed scan serves every press radar in this run; playlists radars don't scan
                fetched = fetched or radar_settings(profile, name)["type"] in ("press", "albums", "seed", "radio", "fresh", "scene")
                _append_summary(args.summary, result)
                _print(result)
            except Exception as exc:  # one broken radar must not block the others
                logging.exception("Radar %s failed", name)
                notify(f"Radar {name} failed", f"{type(exc).__name__}: {exc}")
                failed = True
                from .spotify import SpotifyRateLimited

                if isinstance(exc, SpotifyRateLimited):
                    store.set_cooldown(exc.retry_after or 600)
                    break  # the rest would hit the same limit; their slots stay due for the next tick
        pending = store.cached_tags("covers:pending", 30)
        if pending and not failed and not args.dry_run and not store.cooldown_until():
            from .pipeline import refresh_covers

            try:
                done = refresh_covers(settings, profile, None if "*" in pending else pending)
                print(f"Covers redrawn: {done}", file=sys.stderr)
                store.cache_tags("covers:pending", [])
            except Exception as exc:  # e.g. rate limited again: stays queued
                logging.warning("Cover refresh failed, will retry: %s", exc)
        from .pipeline import poll_radio, radio_poll_due

        if radio_poll_due(profile, store.last_runs()) and not args.dry_run:
            try:
                poll_radio(store, profile)
            except Exception as exc:  # radio is a bonus signal; never fail the run over it
                logging.warning("Radio poll failed: %s", exc)
        dig = profile.get("digest", {})
        occ = last_occurrence(dig.get("schedule") or {}, datetime.now(timezone.utc))
        last = store.last_runs().get("__digest__")
        if occ and (last is None or last < occ) and not args.dry_run:
            text = digest_markdown(build_digest(store, profile, dig.get("days", 7)))
            notify(f"Radar digest, last {dig.get('days', 7)} days", text)
            store.record_run("__digest__", 0, 0, 0)  # also with no channel set up, or it would be due every hour
            _append_summary_text(args.summary, text)
        if not failed and not args.dry_run:
            store.record_run(HEARTBEAT, 0, 0, 0)
            url = os.getenv("HEALTHCHECK_URL", "").strip()
            if url:
                try:
                    import requests

                    requests.get(url, timeout=2)
                except Exception:  # a monitoring hiccup must not fail the run
                    pass
        return 1 if failed else 0

    if args.command == "health":
        last = store.last_runs()
        for name in profile["radars"]:
            print(f"{name:24} {last[name]:%Y-%m-%d %H:%M} UTC" if name in last else f"{name:24} never")
        tick = last.get(HEARTBEAT)
        stale = tick is None or datetime.now(timezone.utc) - tick > timedelta(hours=3)
        print(f"run-due last finished: {f'{tick:%Y-%m-%d %H:%M} UTC' if tick else 'never'}" + (" (STALE)" if stale else ""))
        return 1 if stale else 0

    if args.command == "triage":
        if args.radar not in profile["radars"]:
            print(f"Error: unknown radar {args.radar!r}", file=sys.stderr)
            return 1
        decide = _triage_decider(profile["memory"].get("triage_ban_days", 30))
        _print(run_radar(settings, profile, args.radar, refresh_feeds=not args.no_fetch, decide=decide))
        return 0

    if args.command == "site":
        from pathlib import Path

        from .pipeline import resolve_playlist_id
        from .site import build_site

        ids = {n: resolve_playlist_id(radar_settings(profile, n), n, store) for n in profile["radars"]}
        names = build_site(store, profile, Path(args.out), ids)
        print(f"Built {args.out} with {len(names)} published radar(s): {', '.join(names) or 'none (set publish: true)'}")
        return 0

    if args.command == "digest":
        d = build_digest(store, profile, args.days)
        if args.json:
            _print(d)
        else:
            print(digest_markdown(d))
        if args.notify and not notify(f"Radar digest, last {args.days} days", digest_markdown(d)):
            print("No NTFY_TOPIC or NOTIFY_WEBHOOK_URL set (or sending failed).", file=sys.stderr)
            return 1
        return 0

    if args.command == "doctor":
        checks = run_doctor(settings, profile, store, offline=args.offline)
        for c in checks:
            print(f"[{c['status']:5}] {c['check']}: {c['detail']}")
        return 1 if any(c["status"] == "error" for c in checks) else 0

    if args.command == "radars":
        _print(
            {
                n: {k: radar_settings(profile, n).get(k) for k in ("type", "name", "mode", "max_tracks", "playlist_env")}
                for n in profile["radars"]
            }
        )
        return 0

    if args.command == "profile":
        _print(profile)
        return 0

    if args.command == "insights":
        learning = profile["learning"]
        feedback = store.source_feedback(learning["window_days"])
        _print(
            {
                "source_feedback_kept_rejected": feedback,
                "learned_source_weights": learned_source_multipliers(feedback, learning),
                "recently_rejected_artists": sorted(store.user_rejected_artists(profile["memory"]["rejected_window_days"])),
                "bans": store.list_bans(),
            }
        )
        return 0

    if args.command == "covers":
        from .pipeline import refresh_covers

        if args.queue or store.cooldown_until():
            store.cache_tags("covers:pending", args.radars or ["*"])
            print("Queued: covers are redrawn on the next scheduled run" + (" after the Spotify cooldown" if store.cooldown_until() else "")
                  + ". Commit data/ if your state lives in the repo.")
            return 0
        _print(refresh_covers(settings, profile, args.radars or None))
        return 0

    if args.command in ("pick", "approve"):
        from .control import Radar as Control

        ctl = Control()
        if args.command == "approve":
            for r in args.radars:
                print(ctl.approve(r, not args.undo))
            return 0
        waiting = [n for n, r in ctl.radars().items() if r["awaiting_approval"]]
        if not waiting:
            print("Every radar already has its playlist (or approval).")
            return 0
        fetched = False
        for n in waiting:
            print(f"\n== {ctl.profile['radars'][n].get('name', n)} ({n}) ==")
            try:
                prev = run_radar(settings, profile, n, dry_run=True, refresh_feeds=not fetched)
                fetched = True
            except Exception as exc:
                print(f"  preview failed: {exc}")
                continue
            adds = prev.get("diff", {}).get("add", [])
            for a in adds[: args.show]:
                print(f"  {a['artist']} - {a['track']}  ({a.get('why', '')})")
            print(f"  {len(adds)} tracks in all")
            if input("Create this playlist? [y/N] ").strip().lower().startswith("y"):
                print(" ", ctl.approve(n))
        return 0

    if args.command == "ban":
        store.add_ban(args.kind, args.value, args.days)
        print(f"Banned {args.kind} {args.value!r}" + (f" for {args.days} days" if args.days else ""))
        return 0

    if args.command == "unban":
        print("Removed" if store.remove_ban(args.kind, args.value) else "No such ban")
        return 0

    if args.command == "export":
        rows = store.export_rows(args.radar)
        if args.format == "json":
            _print(rows)
        elif rows:
            w = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
