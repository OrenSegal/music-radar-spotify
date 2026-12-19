"""Orchestration pipelines for scanning, daily updates, and weekly best-of updates."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from .config import AppSettings, load_feeds, load_filters
from .fetcher import fetch_all_sources
from .filters import check_article_exemptions, check_spotify_match_exemptions
from .models import Article, RankedRelease
from .parser import parse_article_metadata
from .scorer import rank_weekly_releases
from .spotify import SpotifyClient
from .storage import StateStore

logger = logging.getLogger(__name__)


def _build_spotify_client(settings: AppSettings) -> Optional[SpotifyClient]:
    if settings.spotify_client_id and settings.spotify_client_secret and settings.spotify_refresh_token:
        return SpotifyClient(
            settings.spotify_client_id,
            settings.spotify_client_secret,
            settings.spotify_refresh_token,
        )
    return None


def scan_and_store(settings: AppSettings) -> tuple[list[Article], list[Article]]:
    """Fetch all sources, parse metadata, apply exemption rules, and save to SQLite."""
    feeds = load_feeds(settings.feeds_path)
    filter_cfg = load_filters(settings.filters_path)
    store = StateStore(settings.db_path)

    raw_articles = fetch_all_sources(feeds)
    kept: list[Article] = []
    exempt: list[Article] = []

    for art in raw_articles:
        parse_article_metadata(art)
        is_ex, reason = check_article_exemptions(art, filter_cfg)
        art.is_exempt = is_ex
        art.exempt_reason = reason
        if is_ex:
            exempt.append(art)
        else:
            kept.append(art)

    store.upsert_articles(raw_articles)
    store.prune_old_articles(keep_days=60)
    logger.info("Scan complete: %d total, %d kept, %d exempt", len(raw_articles), len(kept), len(exempt))
    return kept, exempt


def run_daily(settings: AppSettings, dry_run: bool = False) -> dict:
    """Scan feeds and add eligible new releases from the last lookback window to the daily playlist."""
    kept, exempt = scan_and_store(settings)
    filter_cfg = load_filters(settings.filters_path)
    store = StateStore(settings.db_path)

    since = datetime.now(timezone.utc) - timedelta(hours=settings.daily_lookback_hours)
    recent = store.get_articles_since(since, include_exempt=False)

    candidates = [a for a in recent if a.artist and a.release_title]
    # Deduplicate candidates by normalized artist+title
    seen_keys: set[str] = set()
    unique_candidates: list[Article] = []
    for a in candidates:
        k = f"{a.artist.lower()}::{a.release_title.lower()}"
        if k not in seen_keys:
            seen_keys.add(k)
            unique_candidates.append(a)

    spotify = None if dry_run else _build_spotify_client(settings)
    added: list[dict] = []
    skipped_spotify_exempt: list[dict] = []

    if spotify is None:
        return {
            "mode": "dry_run" if dry_run else "no_spotify_credentials",
            "scanned_kept": len(kept),
            "scanned_exempt": len(exempt),
            "candidates": [
                {
                    "source": a.source_name,
                    "artist": a.artist,
                    "title": a.release_title,
                    "kind": a.release_kind,
                    "notable_tags": a.notable_tags,
                    "url": a.url,
                }
                for a in unique_candidates[: settings.max_daily_additions]
            ],
        }

    playlist_id = spotify.ensure_playlist(
        settings.daily_playlist_id,
        settings.daily_playlist_name,
        "Daily new releases from Pitchfork, Stereogum, Consequence, NPR Music, Gorilla vs. Bear, "
        "Bandcamp Daily, Paste, The Line of Best Fit, and KEXP. Compilations & old releases excluded.",
        public=False,
    )
    existing_ids = spotify.get_playlist_track_ids(playlist_id)
    uris_to_add: list[str] = []

    for art in unique_candidates:
        if len(uris_to_add) >= settings.max_daily_additions:
            break
        match = spotify.search_release_track(art.artist, art.release_title, prefer_kind=art.release_kind)
        if not match:
            continue
        is_ex, reason = check_spotify_match_exemptions(match, max_release_age_days=filter_cfg.max_release_age_days)
        if is_ex:
            skipped_spotify_exempt.append({"artist": art.artist, "title": art.release_title, "reason": reason})
            continue
        if match.track_id in existing_ids or store.is_track_synced("daily", match.track_id):
            continue

        existing_ids.add(match.track_id)
        uris_to_add.append(match.track_uri)
        store.record_synced_track("daily", match.track_id, art.artist, art.release_title)
        added.append(
            {
                "artist": ", ".join(match.artist_names),
                "track": match.track_name,
                "album": match.album_name,
                "release_date": match.release_date,
                "source": art.source_name,
            }
        )

    if uris_to_add:
        spotify.add_tracks(playlist_id, uris_to_add)

    return {
        "mode": "live",
        "playlist_id": playlist_id,
        "added_count": len(added),
        "added": added,
        "skipped_spotify_exempt": skipped_spotify_exempt,
    }


def run_weekly(settings: AppSettings, dry_run: bool = False, refresh_feeds: bool = True) -> dict:
    """Rank the past week's most-mentioned & notable releases and update the weekly playlist."""
    if refresh_feeds:
        scan_and_store(settings)

    feeds = load_feeds(settings.feeds_path)
    filter_cfg = load_filters(settings.filters_path)
    source_weights = {f.id: f.weight for f in feeds}
    store = StateStore(settings.db_path)

    since = datetime.now(timezone.utc) - timedelta(days=settings.weekly_lookback_days)
    week_articles = store.get_articles_since(since, include_exempt=False)

    ranked: list[RankedRelease] = rank_weekly_releases(
        week_articles,
        source_weights=source_weights,
        top_n=settings.weekly_top_n * 2,  # fetch extra in case some don't resolve or get filtered
    )

    spotify = None if dry_run else _build_spotify_client(settings)
    if spotify is None:
        return {
            "mode": "dry_run" if dry_run else "no_spotify_credentials",
            "articles_considered": len(week_articles),
            "ranked": [
                {
                    "artist": r.artist,
                    "title": r.release_title,
                    "score": r.score,
                    "mentions": r.mention_count,
                    "unique_sources": r.unique_sources,
                    "notable_tags": r.notable_tags,
                    "max_review_score": r.max_review_score,
                }
                for r in ranked[: settings.weekly_top_n]
            ],
        }

    playlist_id = spotify.ensure_playlist(
        settings.weekly_playlist_id,
        settings.weekly_playlist_name,
        "Weekly best & most-mentioned new releases across 9 indie music publications. "
        "Updated weekly; compilations & old releases excluded.",
        public=False,
    )

    uris: list[str] = []
    seen_track_ids: set[str] = set()
    selected: list[dict] = []

    for rel in ranked:
        if len(uris) >= settings.weekly_top_n:
            break
        match = spotify.search_release_track(rel.artist, rel.release_title, prefer_kind=rel.release_kind)
        if not match or match.track_id in seen_track_ids:
            continue
        is_ex, _ = check_spotify_match_exemptions(
            match, max_release_age_days=max(filter_cfg.max_release_age_days, 60)
        )
        if is_ex:
            continue
        seen_track_ids.add(match.track_id)
        uris.append(match.track_uri)
        selected.append(
            {
                "artist": ", ".join(match.artist_names),
                "track": match.track_name,
                "score": rel.score,
                "sources": rel.unique_sources,
                "mentions": rel.mention_count,
                "notable_tags": rel.notable_tags,
            }
        )

    if uris:
        spotify.replace_tracks(playlist_id, uris)

    return {
        "mode": "live",
        "playlist_id": playlist_id,
        "track_count": len(selected),
        "selected": selected,
    }
