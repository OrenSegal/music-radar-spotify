"""Command-line interface for Music Radar Spotify."""

from __future__ import annotations

import argparse
import json
import logging
import sys

from .config import load_settings
from .pipeline import run_anticipated_albums, run_daily, run_weekly, scan_and_store
from .spotify import build_auth_url, exchange_code_for_tokens


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Automated Spotify playlists from indie music publications.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("scan", help="Fetch all feeds, apply exemption filters, and store in SQLite")

    p_daily = sub.add_parser("daily", help="Run daily new-releases playlist sync")
    p_daily.add_argument("--dry-run", action="store_true", help="Preview candidates without touching Spotify")

    p_weekly = sub.add_parser("weekly", help="Run weekly best & most-mentioned playlist sync")
    p_weekly.add_argument("--dry-run", action="store_true", help="Preview ranked list without touching Spotify")
    p_weekly.add_argument("--no-fetch", action="store_true", help="Use cached SQLite articles without re-fetching")

    p_ant = sub.add_parser("anticipated", help="Run weekly top anticipated albums (most-listened track each)")
    p_ant.add_argument("--dry-run", action="store_true", help="Preview candidates without touching Spotify")
    p_ant.add_argument("--no-fetch", action="store_true", help="Use cached SQLite articles without re-fetching")

    sub.add_parser("auth-url", help="Print the Spotify OAuth authorization URL")

    p_ex = sub.add_parser("exchange-code", help="Exchange Spotify OAuth code for a refresh token")
    p_ex.add_argument("code", help="Authorization code from the redirect URL")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    settings = load_settings()

    if args.command == "scan":
        kept, exempt = scan_and_store(settings)
        summary = {
            "kept": len(kept),
            "exempt": len(exempt),
            "sample_kept": [
                {
                    "source": a.source_name,
                    "artist": a.artist,
                    "release": a.release_title,
                    "kind": a.release_kind,
                    "tags": a.notable_tags,
                    "title": a.title,
                }
                for a in kept[:15]
            ],
            "sample_exempt": [
                {"source": a.source_name, "reason": a.exempt_reason, "title": a.title}
                for a in exempt[:15]
            ],
        }
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    if args.command == "daily":
        result = run_daily(settings, dry_run=args.dry_run)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if args.command == "weekly":
        result = run_weekly(settings, dry_run=args.dry_run, refresh_feeds=not args.no_fetch)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if args.command == "anticipated":
        result = run_anticipated_albums(settings, dry_run=args.dry_run, refresh_feeds=not args.no_fetch)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if args.command == "auth-url":
        if not settings.spotify_client_id:
            print("Error: set SPOTIFY_CLIENT_ID in .env first.", file=sys.stderr)
            return 1
        print(build_auth_url(settings.spotify_client_id, settings.spotify_redirect_uri))
        return 0

    if args.command == "exchange-code":
        if not settings.spotify_client_id or not settings.spotify_client_secret:
            print("Error: set SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET in .env first.", file=sys.stderr)
            return 1
        tokens = exchange_code_for_tokens(
            settings.spotify_client_id,
            settings.spotify_client_secret,
            args.code,
            settings.spotify_redirect_uri,
        )
        print(json.dumps({"refresh_token": tokens.get("refresh_token"), "scope": tokens.get("scope")}, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
