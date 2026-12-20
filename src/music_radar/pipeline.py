"""Orchestration: scan feeds, then run any radar defined in the Radar Profile."""

from __future__ import annotations

import logging
import os
import re

import requests
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from .config import AppSettings, load_feeds, load_filters
from .fetcher import fetch_all_sources
from .filters import check_article_exemptions, check_spotify_match_exemptions
from .models import Article, RankedRelease, SpotifyMatch
from .musicbrainz import fetch_indie_alt_friday_albums
from .parser import parse_article_metadata
from .profile import radar_settings
from .scorer import normalize_token, rank_weekly_releases
from .spotify import SpotifyClient
from .storage import StateStore

logger = logging.getLogger(__name__)


@dataclass
class Pick:
    """A resolved Spotify track with its score and the reasons it is there."""

    match: SpotifyMatch
    score: float
    source_ids: list[str] = field(default_factory=list)
    why: list[str] = field(default_factory=list)

    @property
    def artist(self) -> str:
        return self.match.artist_names[0] if self.match.artist_names else ""

    def as_dict(self) -> dict:
        return {
            "artist": ", ".join(self.match.artist_names),
            "track": self.match.track_name,
            "album": self.match.album_name,
            "release_date": self.match.release_date,
            "score": round(self.score, 2),
            "why": "; ".join(self.why),
            "url": self.match.external_url,
        }


def _build_spotify_client(settings: AppSettings) -> Optional[SpotifyClient]:
    if settings.spotify_client_id and settings.spotify_client_secret and settings.spotify_refresh_token:
        return SpotifyClient(
            settings.spotify_client_id,
            settings.spotify_client_secret,
            settings.spotify_refresh_token,
        )
    return None


def scan_and_store(settings: AppSettings, profile: Optional[dict] = None) -> tuple[list[Article], list[Article]]:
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
        (exempt if is_ex else kept).append(art)

    store.upsert_articles(raw_articles)
    store.prune_old_articles(keep_days=(profile or {}).get("storage", {}).get("keep_article_days", 60))
    logger.info("Scan complete: %d total, %d kept, %d exempt", len(raw_articles), len(kept), len(exempt))
    return kept, exempt


# ---- self-improvement -------------------------------------------------


def learned_source_multipliers(feedback: dict[str, tuple[int, int]], learning: dict) -> dict[str, float]:
    """Nudge each source's weight by how often its picks survive in your playlists vs. the average source."""
    if not learning.get("enabled"):
        return {}
    totals = [kr for kr in feedback.values() if sum(kr) >= learning["min_samples"]]
    if not totals:
        return {}
    global_rate = sum(k for k, _ in totals) / sum(k + r for k, r in totals)
    out: dict[str, float] = {}
    for sid, (kept, rej) in feedback.items():
        n = kept + rej
        if n < learning["min_samples"]:
            continue
        m = 1 + learning["rate"] * (kept / n - global_rate) * 2
        out[sid] = round(min(learning["max_multiplier"], max(learning["min_multiplier"], m)), 3)
    return out


# ---- candidate resolution --------------------------------------------


def _norm(name: str) -> str:
    # normalize_token strips non-Latin names like "!!!" to "", which would merge them into one bucket
    return normalize_token(name) or name.strip().lower()


def _why(rel: RankedRelease) -> list[str]:
    n = len(rel.unique_sources)
    parts = [f"{n} outlet{'s' if n != 1 else ''}: {', '.join(rel.unique_sources)}"]
    if rel.notable_tags:
        parts.append(", ".join(rel.notable_tags))
    if rel.max_review_score is not None:
        parts.append(f"review {rel.max_review_score:g}/10")
    return parts


def _rank_anticipated_album_candidates(
    articles: list[Article], source_weights: dict[str, float], scoring: Optional[dict] = None, top_n: int = 40
) -> list[RankedRelease]:
    """Select non-exempt album/EP candidates from recent press coverage."""
    album_articles = [a for a in articles if a.release_kind in ("album", "ep", "unknown")]
    return rank_weekly_releases(album_articles, source_weights=source_weights, top_n=top_n, scoring=scoring)


def _resolve_press(spotify: SpotifyClient, ranked: list[RankedRelease]) -> list[Pick]:
    picks: list[Pick] = []
    for rel in ranked:
        try:
            match = spotify.search_release_track(rel.artist, rel.release_title, prefer_kind=rel.release_kind)
        except requests.RequestException as exc:
            logger.warning("Spotify lookup failed for %s - %s: %s", rel.artist, rel.release_title, exc)
            continue
        if match:
            picks.append(Pick(match, rel.score, rel.source_ids, _why(rel)))
    return picks


def _resolve_albums(spotify: SpotifyClient, ranked: list[RankedRelease], radar: dict, profile: dict) -> list[Pick]:
    """One track per album from press buzz, optional MusicBrainz and Spotify New Releases."""
    s = profile["scoring"]
    albums: dict[str, tuple[dict, float, list[str], list[str]]] = {}  # id -> (album, press, source_ids, why)

    def safe(fn, *args):
        try:
            return fn(*args)
        except requests.RequestException as exc:
            logger.warning("Spotify lookup failed (%s): %s", args, exc)
            return None

    for rel in ranked:
        album = safe(spotify.search_album, rel.artist, rel.release_title)
        if not album or album.get("album_type") == "compilation" or not album.get("id"):
            continue
        prev = albums.get(album["id"])
        if prev is None or rel.score > prev[1]:
            albums[album["id"]] = (album, rel.score, rel.source_ids, _why(rel))

    if radar.get("use_musicbrainz"):
        mb = profile.get("musicbrainz", {})
        mb_albums = fetch_indie_alt_friday_albums(
            limit=mb.get("limit", 25),
            window_days=mb.get("window_days", 2),
            tags=tuple(mb.get("tags") or ()),
            user_agent=mb.get("user_agent"),
        )
        for m in mb_albums:
            album = safe(spotify.search_album, m.artist, m.title)
            if not album or album.get("album_type") != "album" or not album.get("id"):
                continue
            tag_note = f"MusicBrainz release ({', '.join(m.tags[:3]) or 'tagged'})"
            prev = albums.get(album["id"])
            if prev is None:
                albums[album["id"]] = (album, s["musicbrainz_boost"], ["musicbrainz"], [tag_note])
            elif "musicbrainz" not in prev[2]:
                albums[album["id"]] = (prev[0], prev[1] + s["musicbrainz_boost"], prev[2] + ["musicbrainz"], prev[3] + [tag_note])

    if radar.get("use_spotify_new_releases"):
        # Removed for Personal-tier apps in Feb 2026; the client returns [] then.
        for album in spotify.get_new_release_albums(limit=50):
            if album.get("album_type") == "album" and album.get("id") and album["id"] not in albums:
                albums[album["id"]] = (album, 0.0, ["spotify_new_releases"], ["Spotify New Releases"])

    picks: list[Pick] = []
    for album, press, sids, why in albums.values():
        match = safe(spotify.get_most_popular_track_on_album, album)
        if match:
            score = press * s["press_score_multiplier"] + match.popularity * s["popularity_weight"]
            picks.append(Pick(match, score, sids, list(why)))
    return picks


# ---- selection: filters, memory, variety ------------------------------


def select_picks(
    picks: list[Pick],
    radar: dict,
    profile: dict,
    *,
    seen_ids: set[str] = frozenset(),
    rejected_ids: set[str] = frozenset(),
    recent_ids: set[str] = frozenset(),
    recent_artists: set[str] = frozenset(),
    rejected_artists: set[str] = frozenset(),
    known_artists: set[str] = frozenset(),
    bans: Optional[dict[str, set[str]]] = None,
) -> tuple[list[Pick], list[dict]]:
    """Apply exclusions, anti-repetition penalties, familiarity, caps. Returns (selected, skipped)."""
    norm = _norm
    bans = bans or {}
    banned_artists = {norm(a) for a in bans.get("artist", set())} | {norm(a) for a in profile["exclude"]["artists"]}
    banned_tracks = bans.get("track", set())
    title_res = [re.compile(p, re.IGNORECASE) for p in profile["exclude"]["title_patterns"]]
    recent_a = {norm(a) for a in recent_artists}
    rejected_a = {norm(a) for a in rejected_artists}
    known_a = {norm(a) for a in known_artists}
    mem, fam = profile["memory"], profile.get("familiarity", {})

    skipped: list[dict] = []
    kept: list[Pick] = []
    for p in picks:
        m = p.match
        artists = {norm(a) for a in m.artist_names}
        reason = ""
        is_ex, ex_reason = check_spotify_match_exemptions(m, max_release_age_days=radar["max_release_age_days"])
        if is_ex:
            reason = ex_reason
        elif artists & banned_artists or m.track_id in banned_tracks:
            reason = "banned"
        elif any(r.search(f"{m.track_name} {m.album_name}") for r in title_res):
            reason = "excluded_title"
        elif profile["exclude"]["explicit"] and m.explicit:
            reason = "explicit"
        elif m.track_id in seen_ids:
            reason = "already_added"
        elif m.track_id in rejected_ids:
            reason = "you_removed_it"
        if reason:
            skipped.append({"artist": p.artist, "track": m.track_name, "reason": reason})
            continue

        if not radar.get("skip_seen"):
            if m.track_id in recent_ids:
                p.score -= mem["repeat_track_penalty"]
                p.why.append(f"repeat from a recent drop (-{mem['repeat_track_penalty']:g})")
            elif artists & recent_a:
                p.score -= mem["repeat_artist_penalty"]
                p.why.append(f"artist in a recent drop (-{mem['repeat_artist_penalty']:g})")
        if artists & rejected_a:
            p.score -= mem["rejected_artist_penalty"]
            p.why.append(f"you removed this artist recently (-{mem['rejected_artist_penalty']:g})")
        if known_a and fam.get("enabled"):
            w = fam["known_artist_weight"]
            if artists & known_a:
                p.score += w
                p.why.append(f"familiar artist ({w:+g})")
            elif w < 0:
                p.why.append("new to you")
        kept.append(p)

    kept.sort(key=lambda p: p.score, reverse=True)
    selected: list[Pick] = []
    per_artist: dict[str, int] = {}
    per_album: dict[str, int] = {}
    ids: set[str] = set()
    for p in kept:
        if len(selected) >= radar["max_tracks"]:
            break
        a, al = norm(p.artist), p.match.album_id
        if p.match.track_id in ids:
            continue
        if per_artist.get(a, 0) >= radar["max_per_artist"] or (al and per_album.get(al, 0) >= radar["max_per_album"]):
            skipped.append({"artist": p.artist, "track": p.match.track_name, "reason": "variety_cap"})
            continue
        ids.add(p.match.track_id)
        per_artist[a] = per_artist.get(a, 0) + 1
        if al:
            per_album[al] = per_album.get(al, 0) + 1
        selected.append(p)
    return selected, skipped


# ---- playlist planning (pure, so dry-run shows exactly what would happen) ----


def plan_playlist(
    mode: str,
    current: list[tuple[str, str]],
    ours: set[str],
    selected: list[tuple[str, str]],
    preserve_user_tracks: bool = True,
    adopt: bool = False,
    max_size: Optional[int] = None,
) -> dict:
    """Return {"write": None|"add"|"replace", "uris", "add", "remove", "pinned"}.

    adopt=True (first run, no ledger yet) treats every existing track as ours, so the previous
    drop is not mistaken for user pins.
    """
    current_ids = [i for i, _ in current]
    current_set = set(current_ids)
    is_ours = (lambda i: True) if adopt else (lambda i: i in ours)
    pinned = [(i, u) for i, u in current if preserve_user_tracks and not is_ours(i)]
    new = [(i, u) for i, u in selected if i not in current_set]
    none = {"write": None, "uris": [], "add": [], "remove": [], "pinned": [i for i, _ in pinned]}
    if not selected:
        return none  # never wipe a playlist because a run found nothing

    if mode == "append":
        if not new:
            return none
        return {**none, "write": "add", "uris": [u for _, u in new], "add": [i for i, _ in new]}

    if mode == "replace":
        pinned_ids = {i for i, _ in pinned}
        target = pinned + [(i, u) for i, u in selected if i not in pinned_ids]
    elif mode == "rolling":
        target = list(current) + new
        protected = {i for i, _ in pinned}
        while max_size and len(target) > max_size:
            idx = next((k for k, (i, _) in enumerate(target) if i not in protected), None)
            if idx is None:
                break
            target.pop(idx)
    else:
        raise ValueError(f"unknown mode {mode!r}")

    target_ids = [i for i, _ in target]
    if target_ids == current_ids:
        return none
    target_set = set(target_ids)
    return {
        **none,
        "write": "replace",
        "uris": [u for _, u in target],
        "add": [i for i in target_ids if i not in current_set],
        "remove": [i for i in current_ids if i not in target_set],
    }


def _default_description(feeds_names: list[str], radar: dict) -> str:
    names = ", ".join(dict.fromkeys(feeds_names))
    return f"{radar['name']}: new releases picked from {names}. Compilations & old releases excluded."[:300]


def run_radar(
    settings: AppSettings, profile: dict, name: str, dry_run: bool = False, refresh_feeds: bool = True
) -> dict:
    radar = radar_settings(profile, name)
    if refresh_feeds:
        scan_and_store(settings, profile)

    feeds = load_feeds(settings.feeds_path)
    store = StateStore(settings.db_path)
    learned = learned_source_multipliers(store.source_feedback(profile["learning"]["window_days"]), profile["learning"])
    weights = {f.id: f.weight * learned.get(f.id, 1.0) for f in feeds}

    hours = radar.get("lookback_hours") or radar["lookback_days"] * 24
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    articles = [a for a in store.get_articles_since(since) if a.release_kind in radar["release_kinds"]]
    ranked = rank_weekly_releases(
        articles, source_weights=weights, top_n=radar["candidate_pool"], scoring=profile["scoring"]
    )
    base = {"radar": name, "type": radar["type"], "articles_considered": len(articles), "learned_source_weights": learned}

    spotify = _build_spotify_client(settings)
    if spotify is None:
        return {
            **base,
            "mode": "offline_preview",
            "note": "No Spotify credentials: press ranking only, before Spotify filters, caps and memory.",
            "candidates": [
                {"artist": r.artist, "title": r.release_title, "score": r.score, "why": "; ".join(_why(r))}
                for r in ranked[: radar["max_tracks"]]
            ],
        }

    picks = _resolve_press(spotify, ranked) if radar["type"] == "press" else _resolve_albums(spotify, ranked, radar, profile)
    known_id = store.get_playlist_id(name)
    playlist_id = radar.get("playlist_id") or os.getenv(radar.get("playlist_env", ""), "").strip() or known_id
    if not playlist_id and not dry_run:
        playlist_id = spotify.ensure_playlist(
            "",
            radar["name"],
            radar.get("description") or _default_description([f.name for f in feeds], radar),
            public=radar["public"],
        )
        logger.warning("Created playlist %s for radar %r; save it as %s", playlist_id, name, radar.get("playlist_env"))
    current = spotify.get_playlist_items(playlist_id) if playlist_id else []
    current_ids = {i for i, _ in current}
    # A different playlist than last time: the ledger describes the old one, so start over.
    switched = bool(known_id) and known_id != playlist_id
    adopt = switched or not store.has_history(name)
    # Read what the user removed before selecting, so a just-deleted track can't come straight back.
    mem = profile["memory"]
    active = store.active_track_ids(name)
    gone = set() if adopt or not playlist_id else active - current_ids
    if len(active) >= 5 and len(gone) / len(active) >= mem.get("mass_removal_ratio", 0.8):
        gone = set()  # playlist was cleared or swapped: not a taste signal
    if not dry_run:
        if switched:
            store.mark_removed(name, active, by="reset")
        elif not adopt:
            store.reconcile(name, current_ids, mem.get("mass_removal_ratio", 0.8))
        store.set_playlist_id(name, playlist_id)
    mem, fam = profile["memory"], profile.get("familiarity", {})
    recent_ids, recent_artists = store.recent(name, mem["repeat_window_days"])
    selected, skipped = select_picks(
        picks,
        radar,
        profile,
        seen_ids=store.ever_added_ids(name) if radar.get("skip_seen") else set(),
        rejected_ids=store.rejected_track_ids(mem["rejected_window_days"]) | gone,
        recent_ids=recent_ids,
        recent_artists=recent_artists,
        rejected_artists=store.user_rejected_artists(mem["rejected_window_days"]),
        known_artists=spotify.get_known_artists(fam["time_ranges"]) if fam.get("enabled") else set(),
        bans=store.active_bans(),
    )

    plan = plan_playlist(
        radar["mode"],
        current,
        store.active_track_ids(name),
        [(p.match.track_id, p.match.track_uri) for p in selected],
        preserve_user_tracks=radar["preserve_user_tracks"],
        adopt=adopt,
        max_size=radar.get("max_size"),
    )
    by_id = {p.match.track_id: p for p in selected}
    result = {
        **base,
        "mode": "dry_run" if dry_run else "live",
        "playlist_id": playlist_id,
        "playlist_mode": radar["mode"],
        "user_removed_since_last_run": len(gone),
        "diff": {
            "add": [by_id[i].as_dict() for i in plan["add"] if i in by_id],
            "remove_count": len(plan["remove"]),
            "pinned_user_tracks": len(plan["pinned"]),
        },
        "selected": [p.as_dict() for p in selected],
        "skipped": skipped[:30],
    }
    if dry_run:
        return result

    if plan["write"] == "add":
        spotify.add_tracks(playlist_id, plan["uris"])
    elif plan["write"] == "replace":
        spotify.replace_tracks(playlist_id, plan["uris"])
    # Ledger is written only after Spotify accepted the change, so a failed write is retried next run.
    store.record_added(
        name,
        [
            {
                "track_id": i,
                "track_uri": by_id[i].match.track_uri,
                "track_name": by_id[i].match.track_name,
                "artist": by_id[i].artist,
                "album_id": by_id[i].match.album_id,
                "source_ids": by_id[i].source_ids,
                "why": "; ".join(by_id[i].why),
                "score": by_id[i].score,
            }
            for i in plan["add"]
            if i in by_id
        ],
    )
    if adopt:
        kept_existing = [i for i in current_ids if i not in plan["remove"]]
        uri_of = dict(current)
        store.record_added(name, [{"track_id": i, "track_uri": uri_of[i], "why": "adopted from existing playlist"} for i in kept_existing])
    store.mark_removed(name, set(plan["remove"]), by="radar")
    return result
