"""Command-line interface for Music Radar Spotify."""

from __future__ import annotations

import argparse
import csv
import json
import logging
import sys

from .config import load_settings
from .pipeline import learned_source_multipliers, run_radar, scan_and_store
from .profile import load_profile, radar_settings
from .spotify import build_auth_url, exchange_code_for_tokens
from .storage import StateStore

LEGACY_COMMANDS = ("daily", "weekly", "anticipated")


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Automated Spotify playlists from indie music publications.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("scan", help="Fetch all feeds, apply exemption filters, and store in SQLite")

    def add_run_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument("--dry-run", action="store_true", help="Show the playlist diff without writing anything")
        p.add_argument("--no-fetch", action="store_true", help="Use cached SQLite articles without re-fetching")

    p_run = sub.add_parser("run", help="Run any radar defined in the profile")
    p_run.add_argument("radar", help="Radar name (see 'radars')")
    add_run_flags(p_run)
    for name in LEGACY_COMMANDS:
        add_run_flags(sub.add_parser(name, help=f"Shortcut for 'run {name}'"))

    sub.add_parser("radars", help="List radars in the merged profile")
    sub.add_parser("profile", help="Print the merged Radar Profile (save it as a preset)")
    sub.add_parser("insights", help="Show learned source weights, bans and recent rejections")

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

    sub.add_parser("auth-url", help="Print the Spotify OAuth authorization URL")
    p_ex = sub.add_parser("exchange-code", help="Exchange Spotify OAuth code for a refresh token")
    p_ex.add_argument("code", help="Authorization code from the redirect URL")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    settings = load_settings()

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
        _print(run_radar(settings, profile, name, dry_run=args.dry_run, refresh_feeds=not args.no_fetch))
        return 0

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
