"""Orchestration: scan feeds, then run any radar defined in the Radar Profile."""

from __future__ import annotations

import json
import logging
import os
import re

import requests
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from collections import Counter
from typing import Callable, Optional

from .config import AppSettings, load_feeds, load_filters
from .fetcher import fetch_all_sources
from .filters import check_article_exemptions, check_spotify_match_exemptions
from .lastfm import tags_for_artists
from .models import Article, RankedRelease, SpotifyMatch
from .musicbrainz import fetch_indie_alt_friday_albums
from .parser import parse_article_metadata
from .profile import radar_settings
from .scorer import normalize_token, rank_weekly_releases
from .spotify import SpotifyClient, match_from_track
from .storage import StateStore

logger = logging.getLogger(__name__)


@dataclass
class Pick:
    """A resolved Spotify track with its score and the reasons it is there."""

    match: SpotifyMatch
    score: float
    source_ids: list[str] = field(default_factory=list)
    why: list[str] = field(default_factory=list)
    bucket: str = "core"  # core | anchor | wildcard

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
            "bucket": self.bucket,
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

    http = (profile or {}).get("http", {})
    raw_articles = fetch_all_sources(
        feeds, timeout=http.get("timeout", 15), max_workers=http.get("max_workers", 6), user_agent=http.get("user_agent") or None
    )
    kept: list[Article] = []
    exempt: list[Article] = []

    for art in raw_articles:
        parse_article_metadata(art)
        is_ex, reason = check_article_exemptions(art, filter_cfg)
        art.is_exempt = is_ex
        art.exempt_reason = reason
        (exempt if is_ex else kept).append(art)

    store.upsert_articles(raw_articles)
    counts = Counter(a.source_id for a in raw_articles)
    store.record_source_health({f.id: counts.get(f.id, 0) for f in feeds})
    store.prune_old_articles(keep_days=(profile or {}).get("storage", {}).get("keep_article_days", 60))
    logger.info("Scan complete: %d total, %d kept, %d exempt", len(raw_articles), len(kept), len(exempt))
    return kept, exempt


# ---- self-improvement -------------------------------------------------


def learned_source_multipliers(feedback: dict[str, tuple], learning: dict) -> dict[str, float]:
    """Nudge each source's weight by how its picks fare in your playlists vs. the average source.

    feedback: source_id -> (kept, rejected[, loved]). Kept-vs-removed moves the weight relative to the
    average source; each liked track adds a further bonus.
    """
    if not learning.get("enabled"):
        return {}
    rows = {sid: (v + (0,))[:3] for sid, v in feedback.items()}
    totals = [v for v in rows.values() if v[0] + v[1] >= learning["min_samples"]]
    if not totals:
        return {}
    global_rate = sum(k for k, _, _ in totals) / sum(k + r for k, r, _ in totals)
    out: dict[str, float] = {}
    for sid, (kept, rej, loved) in rows.items():
        n = kept + rej
        if n < learning["min_samples"]:
            continue
        m = 1 + learning["rate"] * ((kept / n - global_rate) * 2 + learning.get("like_bonus", 1.0) * loved / n)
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


def _resolve_playlists(spotify: SpotifyClient, radar: dict, profile: dict) -> list[Pick]:
    """Tracks from seed playlists (friends', editorial, your own). Each extra playlist holding a track adds weight."""
    picks: dict[str, Pick] = {}
    for seed in radar.get("seed_playlists", []):
        pid, label, weight = seed["id"], seed.get("label", seed["id"]), float(seed.get("weight", 1.0))
        try:
            tracks = spotify.get_playlist_tracks(pid)
        except requests.RequestException as exc:
            logger.warning("Seed playlist %s unreadable: %s", label, exc)
            continue
        for t in tracks:
            p = picks.get(t["id"])
            if p is None:
                picks[t["id"]] = Pick(match_from_track(t), weight, [f"playlist:{pid}"], [f"in {label}"])
            elif f"playlist:{pid}" not in p.source_ids:
                p.score += weight
                p.source_ids.append(f"playlist:{pid}")
                p.why[0] += f", {label}"
    return list(picks.values())


def affinity_artists(spotify: SpotifyClient, profile: dict) -> dict[str, str]:
    """Artist (normalized) -> label of the first affinity playlist they appear in."""
    out: dict[str, str] = {}
    for seed in profile.get("affinity", {}).get("playlists", []):
        try:
            for t in spotify.get_playlist_tracks(seed["id"]):
                for a in t.get("artists", []):
                    out.setdefault(_norm(a.get("name", "")), seed.get("label", seed["id"]))
        except requests.RequestException as exc:
            logger.warning("Affinity playlist %s unreadable: %s", seed.get("label", seed["id"]), exc)
    out.pop("", None)
    return out


# ---- selection: filters, memory, variety ------------------------------


def select_picks(
    picks: list[Pick],
    radar: dict,
    profile: dict,
    *,
    seen_ids: set[str] = frozenset(),
    rejected_ids: set[str] = frozenset(),
    avoid_ids: set[str] = frozenset(),
    recent_ids: set[str] = frozenset(),
    recent_artists: set[str] = frozenset(),
    rejected_artists: set[str] = frozenset(),
    loved_artists: set[str] = frozenset(),
    known_artists: set[str] = frozenset(),
    affinity: Optional[dict[str, str]] = None,
    artist_tags: Optional[dict[str, set[str]]] = None,
    bans: Optional[dict[str, set[str]]] = None,
) -> tuple[list[Pick], list[dict]]:
    """Filters, memory, taste signals, then slot-aware capped selection. Returns (selected, skipped)."""
    norm = _norm
    bans = bans or {}
    affinity = affinity or {}
    tags_by_artist = {norm(a): t for a, t in (artist_tags or {}).items()}
    excl = profile["exclude"]
    banned_artists = {norm(a) for a in bans.get("artist", set())} | {norm(a) for a in excl["artists"]}
    banned_tracks = bans.get("track", set())
    title_res = [re.compile(p, re.IGNORECASE) for p in excl["title_patterns"]]
    recent_a, rejected_a = {norm(a) for a in recent_artists}, {norm(a) for a in rejected_artists}
    loved_a, known_a = {norm(a) for a in loved_artists}, {norm(a) for a in known_artists}
    mem, fam, aff = profile["memory"], profile.get("familiarity", {}), profile.get("affinity", {})
    genres = profile.get("genres", {})
    g_boost = {k.lower(): v for k, v in genres.get("boost", {}).items()}
    g_block = {g.lower() for g in genres.get("block", [])}

    skipped: list[dict] = []
    kept: list[Pick] = []
    for p in picks:
        m = p.match
        names = [norm(a) for a in m.artist_names]
        artists, primary = set(names), (names[0] if names else "")
        tags = tags_by_artist.get(primary, set())
        reason = ""
        is_ex, ex_reason = check_spotify_match_exemptions(m, max_release_age_days=radar["max_release_age_days"])
        if is_ex:
            reason = ex_reason
        elif artists & banned_artists or m.track_id in banned_tracks:
            reason = "banned"
        elif any(r.search(f"{m.track_name} {m.album_name}") for r in title_res):
            reason = "excluded_title"
        elif excl["explicit"] and m.explicit:
            reason = "explicit"
        elif tags & g_block:
            reason = f"blocked_genre:{sorted(tags & g_block)[0]}"
        elif m.track_id in seen_ids:
            reason = "already_added"
        elif m.track_id in rejected_ids:
            reason = "you_removed_it"
        elif m.track_id in avoid_ids:
            reason = "in_another_radar"
        if reason:
            skipped.append({"artist": p.artist, "track": m.track_name, "reason": reason})
            continue

        def adjust(delta: float, note: str) -> None:
            p.score += delta
            p.why.append(f"{note} ({delta:+g})")

        if not radar.get("skip_seen"):
            if m.track_id in recent_ids:
                adjust(-mem["repeat_track_penalty"], "repeat from a recent drop")
            elif artists & recent_a:
                adjust(-mem["repeat_artist_penalty"], "artist in a recent drop")
        if artists & rejected_a:
            adjust(-mem["rejected_artist_penalty"], "you removed this artist recently")
        if artists & loved_a and mem.get("loved_artist_bonus"):
            adjust(mem["loved_artist_bonus"], "you liked a track by them")
        for tag in sorted(tags & set(g_boost)):
            adjust(g_boost[tag], tag)
        is_anchor = False
        if primary in affinity:
            adjust(aff.get("weight", 1.5), f"matches playlist {affinity[primary]}")
            is_anchor = True
        else:
            collab = next((a for a, n in zip(m.artist_names[1:], names[1:]) if n in affinity or n in known_a), None)
            if collab and aff.get("collaborator_weight"):
                adjust(aff["collaborator_weight"], f"via collaborator {collab}")
        if known_a and fam.get("enabled"):
            if artists & known_a:
                adjust(fam["known_artist_weight"], "familiar artist")
                is_anchor = True
            elif fam["known_artist_weight"] < 0:
                p.why.append("new to you")
        p.bucket = "anchor" if is_anchor else ("wildcard" if len(p.source_ids) <= 1 else "core")
        kept.append(p)

    kept.sort(key=lambda p: p.score, reverse=True)
    limit = radar["max_tracks"]
    slots = radar.get("slots") or {}
    selected: list[Pick] = []
    per_artist: Counter = Counter()
    per_album: Counter = Counter()
    taken: set[str] = set()
    capped: set[str] = set()

    def take(pool: list[Pick], quota: int) -> None:
        got = 0
        for p in pool:
            if got >= quota or len(selected) >= limit:
                return
            a, al, tid = norm(p.artist), p.match.album_id, p.match.track_id
            if tid in taken:
                continue
            if per_artist[a] >= radar["max_per_artist"] or (al and per_album[al] >= radar["max_per_album"]):
                capped.add(tid)
                continue
            taken.add(tid)
            per_artist[a] += 1
            if al:
                per_album[al] += 1
            selected.append(p)
            got += 1

    # Reserve slots first (anchors keep the vibe, wildcards widen it), then fill by score.
    for bucket in ("anchor", "wildcard"):
        take([p for p in kept if p.bucket == bucket], round(float(slots.get(bucket + "s", 0)) * limit))
    take(kept, limit)
    for p in kept:
        if p.match.track_id in capped and p.match.track_id not in taken:
            skipped.append({"artist": p.artist, "track": p.match.track_name, "reason": "variety_cap"})
    selected.sort(key=lambda p: p.score, reverse=True)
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


def resolve_playlist_id(radar: dict, name: str, store: StateStore) -> str:
    """Profile id, then the radar's env var, then the RADAR_PLAYLIST_IDS JSON map, then the id we created earlier."""
    try:
        id_map = json.loads(os.getenv("RADAR_PLAYLIST_IDS", "") or "{}")
    except ValueError:
        logger.warning("RADAR_PLAYLIST_IDS is not valid JSON; ignoring it")
        id_map = {}
    return (
        radar.get("playlist_id")
        or os.getenv(radar.get("playlist_env", ""), "").strip()
        or str(id_map.get(name, "")).strip()
        or store.get_playlist_id(name)
    )


def _sync_likes(spotify: SpotifyClient, store: StateStore, days: int) -> int:
    """Mark ledger tracks you saved to Liked Songs: the strongest positive signal there is."""
    rows = [r for r in store.recent_ledger(days) if not r["loved"]]
    if not rows:
        return 0
    try:
        liked = spotify.library_contains([r["track_uri"] for r in rows])
    except requests.RequestException as exc:
        logger.warning("Can't read Liked Songs (re-auth for user-library-read?): %s", exc)
        return 0
    ids = {r["track_id"] for r in rows if r["track_uri"] in liked}
    store.mark_loved(ids)
    return len(ids)


def run_radar(
    settings: AppSettings,
    profile: dict,
    name: str,
    dry_run: bool = False,
    refresh_feeds: bool = True,
    decide: Optional[Callable[[list[Pick], SpotifyClient, StateStore], list[Pick]]] = None,
) -> dict:
    """Run one radar. `decide` (used by 'cli triage') can drop or reorder picks before anything is written."""
    radar = radar_settings(profile, name)
    is_press = radar["type"] in ("press", "albums")
    if refresh_feeds and is_press:
        scan_and_store(settings, profile)

    feeds = load_feeds(settings.feeds_path)
    store = StateStore(settings.db_path)
    learning, mem = profile["learning"], profile["memory"]
    spotify = _build_spotify_client(settings)
    newly_liked = 0
    if spotify is not None and not dry_run and learning.get("learn_from_likes"):
        newly_liked = _sync_likes(spotify, store, learning["window_days"])
    learned = learned_source_multipliers(store.source_feedback(learning["window_days"]), learning)
    weights = {f.id: f.weight * learned.get(f.id, 1.0) for f in feeds}

    ranked: list[RankedRelease] = []
    articles: list[Article] = []
    if is_press:
        hours = radar.get("lookback_hours") or radar["lookback_days"] * 24
        since = datetime.now(timezone.utc) - timedelta(hours=hours)
        articles = [a for a in store.get_articles_since(since) if a.release_kind in radar["release_kinds"]]
        ranked = rank_weekly_releases(
            articles, source_weights=weights, top_n=radar["candidate_pool"], scoring=profile["scoring"]
        )
    base = {"radar": name, "type": radar["type"], "articles_considered": len(articles), "learned_source_weights": learned}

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

    if radar["type"] == "press":
        picks = _resolve_press(spotify, ranked)
    elif radar["type"] == "albums":
        picks = _resolve_albums(spotify, ranked, radar, profile)
    else:
        picks = _resolve_playlists(spotify, radar, profile)

    known_id = store.get_playlist_id(name)
    playlist_id = resolve_playlist_id(radar, name, store)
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

    fam, genres = profile.get("familiarity", {}), profile.get("genres", {})
    lastfm_key = os.getenv("LASTFM_API_KEY", "").strip()
    artist_tags: dict[str, set[str]] = {}
    if lastfm_key and (genres.get("boost") or genres.get("block")):
        artist_tags = tags_for_artists(
            [p.artist for p in picks], lastfm_key, store,
            cache_days=genres.get("cache_days", 30), min_count=genres.get("min_tag_count", 10),
        )
    avoid_ids: set[str] = set()
    for other in radar.get("avoid_radars", []):
        avoid_ids |= store.recent(other, radar.get("avoid_days", 7))[0]
    recent_ids, recent_artists = store.recent(name, mem["repeat_window_days"])
    selected, skipped = select_picks(
        picks,
        radar,
        profile,
        seen_ids=store.ever_added_ids(name) if radar.get("skip_seen") else set(),
        rejected_ids=store.rejected_track_ids(mem["rejected_window_days"]) | gone,
        avoid_ids=avoid_ids,
        recent_ids=recent_ids,
        recent_artists=recent_artists,
        rejected_artists=store.user_rejected_artists(mem["rejected_window_days"]),
        loved_artists=store.loved_artists(learning["window_days"]),
        known_artists=spotify.get_known_artists(fam["time_ranges"]) if fam.get("enabled") else set(),
        affinity=affinity_artists(spotify, profile) if profile.get("affinity", {}).get("playlists") else {},
        artist_tags=artist_tags,
        bans=store.active_bans(),
    )
    if decide is not None:
        selected = decide(selected, spotify, store)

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
        "newly_liked": newly_liked,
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
    if plan["write"] and radar.get("update_description"):
        desc = radar.get("description") or _default_description([f.name for f in feeds], radar)
        try:
            spotify.update_playlist_details(playlist_id, f"{desc} Updated {datetime.now(timezone.utc):%Y-%m-%d}.")
        except requests.RequestException as exc:
            logger.warning("Couldn't update playlist description: %s", exc)
    store.record_run(name, len(plan["add"]), len(plan["remove"]), len(gone))
    return result


def summary_markdown(result: dict) -> str:
    """Short markdown report of one run (for GITHUB_STEP_SUMMARY or a terminal)."""
    lines = [f"### Radar `{result['radar']}` ({result['mode']})", ""]
    if result["mode"] == "offline_preview":
        lines += [f"- {c['artist']} - {c['title']}: {c['why']}" for c in result.get("candidates", [])]
        return "\n".join(lines) + "\n"
    d = result["diff"]
    lines.append(
        f"{len(d['add'])} added, {d['remove_count']} removed, {d['pinned_user_tracks']} of your own tracks kept, "
        f"{result['user_removed_since_last_run']} removed by you since last run, {result.get('newly_liked', 0)} newly liked."
    )
    lines.append("")
    lines += [f"- **{a['artist']}** - {a['track']}: {a['why']}" for a in d["add"]]
    return "\n".join(lines) + "\n"
