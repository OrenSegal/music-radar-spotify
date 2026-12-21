"""Orchestration: scan feeds, then run any radar defined in the Radar Profile."""

from __future__ import annotations

import json
import logging
import math
import os
import re

import requests
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from collections import Counter
from typing import Callable, Optional

from .config import AppSettings, load_feeds, load_filters
from .fetcher import fetch_all_sources
from .filters import check_article_exemptions, check_spotify_match_exemptions, parse_spotify_release_date
from .lastfm import tags_for_artists
from .models import Article, RankedRelease, SpotifyMatch
from .musicbrainz import fetch_indie_alt_friday_albums
from .parser import parse_article_metadata
from .profile import radar_settings
from .scorer import normalize_token, rank_weekly_releases
from .spotify import SpotifyClient, match_from_track
from .storage import StateStore, needs_approval, resolve_playlist_id

logger = logging.getLogger(__name__)


@dataclass
class Pick:
    """A resolved Spotify track with its score and the reasons it is there."""

    match: SpotifyMatch
    score: float
    source_ids: list[str] = field(default_factory=list)
    why: list[str] = field(default_factory=list)
    bucket: str = "core"  # core | anchor | wildcard | deep_cut
    ignore_age: bool = False  # deep cuts and best-of picks are old on purpose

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


def all_stations(profile: dict) -> list[str]:
    """Stations to poll: the profile's radio list plus any a radar names."""
    out = list(profile.get("radio", {}).get("stations", []))
    for r in profile.get("radars", {}).values():
        out += [s for s in r.get("stations", []) if s not in out]
    return out


def poll_radio(store: StateStore, profile: dict) -> int:
    from .signals import fetch_plays, window_start

    since = window_start(profile.get("radio", {}).get("history_days", 7))
    session, total = requests.Session(), 0
    for st in all_stations(profile):
        n = store.record_plays(fetch_plays(st, session, since))
        logger.info("Radio %s: %d new plays", st, n)
        total += n
    store.prune_plays()
    store.record_run("__radio__", total, 0, 0)
    return total


def radio_poll_due(profile: dict, last_runs: dict) -> bool:
    hours = profile.get("radio", {}).get("poll_every_hours") or 0
    last = last_runs.get("__radio__")
    return bool(hours) and (last is None or (datetime.now(timezone.utc) - last).total_seconds() >= hours * 3600 - 300)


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
    poll_radio(store, profile or {})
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


def _artist_matches(press_artist: str, spotify_artists: list[str]) -> bool:
    """Guard against noisy headline parsing: the Spotify result must be by the artist the press named."""
    want = _norm(press_artist)
    if not want:
        return False
    for name in spotify_artists:
        got = _norm(name)
        if got and (got == want or (min(len(got), len(want)) >= 4 and (got in want or want in got))):
            return True
    return False


def _artist_buzz(ranked: list[RankedRelease], articles: list[Article], weight: float) -> None:
    """Outlets that covered the artist under another title (the single vs. the album) count as partial consensus."""
    if not weight:
        return
    by_artist: dict[str, set[str]] = {}
    for a in articles:
        if a.artist:
            by_artist.setdefault(_norm(a.artist), set()).add(a.source_name)
    for r in ranked:
        extra = sorted(by_artist.get(_norm(r.artist), set()) - set(r.unique_sources))
        if extra:
            r.score += weight * len(extra)
            r.notable_tags = [*r.notable_tags, f"artist also covered by {', '.join(extra)}"]
    ranked.sort(key=lambda r: r.score, reverse=True)


def _merged_bans(db_bans: dict[str, set[str]], profile: dict) -> dict[str, set[str]]:
    from .dials import profile_bans

    out = {k: set(v) for k, v in db_bans.items()}
    for k, v in profile_bans(profile).items():
        out.setdefault(k, set()).update(v)
    return out


def _share_capped(ranked: list[RankedRelease], n: int, share: float) -> list[RankedRelease]:
    """Top n with no outlet behind more than share of them; refills uncapped if the pool runs short."""
    cap, used, out = max(1, int(n * share)), {}, []
    for r in ranked:
        if len(out) == n:
            break
        if all(used.get(s, 0) < cap for s in r.unique_sources or ["?"]):
            out.append(r)
            for s in r.unique_sources or ["?"]:
                used[s] = used.get(s, 0) + 1
    out += [r for r in ranked if r not in out][: n - len(out)]
    return out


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
        if match and _artist_matches(rel.artist, match.artist_names):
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
        if not _artist_matches(rel.artist, [a.get("name", "") for a in album.get("artists", [])]):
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


def _resolve_playlists(
    spotify: SpotifyClient, radar: dict, profile: dict, learned: Optional[dict[str, float]] = None
) -> list[Pick]:
    """Tracks from seed playlists (friends', editorial, your own). Each extra playlist holding a track adds weight.

    Seed playlists learn like outlets: one whose tracks you keep and like gains weight.
    """
    picks: dict[str, Pick] = {}
    learned = learned or {}
    for seed in radar.get("seed_playlists", []):
        pid, label = seed["id"], seed.get("label", seed["id"])
        weight = float(seed.get("weight", 1.0)) * learned.get(f"playlist:{pid}", 1.0)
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


def _resolve_best_of(store: StateStore, radar: dict, name: str) -> list[Pick]:
    """Tracks you liked from any radar (or from_radars); liked in more radars ranks higher."""
    days = radar.get("lookback_days", 90)
    picks: dict[str, Pick] = {}
    for r in store.loved_rows(days, radar.get("from_radars")):
        if r["radar"] == name:
            continue
        p = picks.get(r["track_id"])
        if p is None:
            m = SpotifyMatch(r["track_id"], r["track_uri"], r["track_name"], [r["artist"]] if r["artist"] else [],
                             r["album_id"], "", "unknown", "", "day")
            picks[r["track_id"]] = Pick(m, 1.0, [f"radar:{r['radar']}"], [f"you liked it in {r['radar']}"], ignore_age=True)
        else:
            p.score += 1.0
            p.why[0] += f", {r['radar']}"
    return list(picks.values())


def _resolve_seed(spotify: SpotifyClient, radar: dict, articles: list[Article]) -> list[Pick]:
    """Start from seed artists, follow their credited collaborators, take each one's newest track.

    Collaborators the press covered in the lookback window get a bonus and the outlets in their why line.
    """
    covered: dict[str, set[str]] = {}
    for a in articles:
        covered.setdefault(_norm(a.artist), set()).add(a.source_name)
    collabs: dict[str, tuple[str, str]] = {}  # norm -> (display name, seed it came from)
    for seed in radar.get("seed_artists", []):
        try:
            for t in spotify.search_artist_tracks(seed, 10):
                names = [a.get("name", "") for a in t.get("artists", [])]
                if not _artist_matches(seed, names):
                    continue
                for n in names:
                    if _norm(n) != _norm(seed):
                        collabs.setdefault(_norm(n), (n, seed))
        except requests.RequestException as exc:
            logger.warning("Seed lookup failed for %s: %s", seed, exc)
    picks: list[Pick] = []
    for key, (display, seed) in list(collabs.items())[: radar.get("max_collaborators", 25)]:
        try:
            tracks = [t for t in spotify.search_artist_tracks(display, 10)
                      if _artist_matches(display, [a.get("name", "") for a in t.get("artists", [])])]
        except requests.RequestException:
            continue
        if not tracks:
            continue
        newest = max(tracks, key=lambda t: (t.get("album", {}) or {}).get("release_date", ""))
        outlets = covered.get(key, set())
        why = [f"worked with {seed}"] + ([f"covered by {', '.join(sorted(outlets))}"] if outlets else [])
        picks.append(Pick(match_from_track(newest), 1.0 + 2.0 * len(outlets), sorted(outlets), why))
    return picks


def _station_family(station: str) -> str:
    """nts:techno and nts:house are the same station for counting agreement."""
    return "nts" if station.startswith("nts") else station


def _lookback_days(radar: dict) -> float:
    return radar["lookback_hours"] / 24 if radar.get("lookback_hours") else float(radar.get("lookback_days", 7))


def _radio_pool(store: StateStore, radar: dict) -> list[dict]:
    """Tracks the radar's stations played in the lookback; more plays and more stations score higher."""
    from .signals import station_label

    groups: dict[tuple[str, str], dict] = {}
    cutoff = (date.today() - timedelta(days=radar["max_release_age_days"])).isoformat()
    seen_plays: set[tuple] = set()
    for p in store.plays_since(_lookback_days(radar), radar.get("stations") or None):
        fam = _station_family(p["station"])
        key = (_norm(p["artist"]), _norm(p["title"]))
        if (key, fam, p["played_at"]) in seen_plays:
            continue  # one NTS show matched by two genre filters is still one play
        seen_plays.add((key, fam, p["played_at"]))
        g = groups.setdefault(key, {"artist": p["artist"], "title": p["title"], "plays": 0, "stations": set(), "released": ""})
        g["plays"] += 1
        g["stations"].add(fam)
        g["released"] = max(g["released"], (p.get("release_date") or "")[:10])
    # A station-reported release date settles age early (KEXP, FIP year); undated plays wait for Spotify's date.
    groups = {k: g for k, g in groups.items() if not g["released"] or len(g["released"]) < 10 and g["released"] >= cutoff[:4]
              or g["released"] >= cutoff}
    for g in groups.values():
        g["score"] = 2.0 * len(g["stations"]) + 0.5 * g["plays"] + (2.0 if len(g["released"]) == 10 else 0.0)
    pool = sorted(groups.values(), key=lambda g: g["score"], reverse=True)[: radar["candidate_pool"]]
    return [{"artist": g["artist"], "title": g["title"], "kind": "single", "score": g["score"],
             "sources": [f"radio:{s}" for s in sorted(g["stations"])],
             "why": [f"played {g['plays']}x on {', '.join(station_label(s) for s in sorted(g['stations']))}"]} for g in pool]


def _resolve_pool(spotify: SpotifyClient, pool: list[dict]) -> list[Pick]:
    picks: list[Pick] = []
    for c in pool:
        try:
            match = spotify.search_release_track(c["artist"], c["title"], prefer_kind=c["kind"])
        except requests.RequestException:
            continue
        if match and _artist_matches(c["artist"], match.artist_names):
            picks.append(Pick(match, c["score"], c["sources"], list(c["why"])))
    return picks


_LB_KINDS = {"Single": "single", "EP": "ep", "Album": "album"}


def _fresh_pool(radar: dict, articles: list[Article]) -> list[dict]:
    """New releases from ListenBrainz (MusicBrainz data), filtered by the radar's tags; press coverage adds weight."""
    from .signals import fresh_releases

    want = [t.lower() for t in radar.get("tags", [])]
    covered: dict[str, set[str]] = {}
    for a in articles:
        covered.setdefault(_norm(a.artist), set()).add(a.source_name)
    pool = []
    for r in fresh_releases(requests.Session(), max(1, round(_lookback_days(radar)))):
        kind = _LB_KINDS.get(r.get("release_group_primary_type") or "", "")
        tags = [t.lower() for t in r.get("release_tags") or []]
        # Distinct wanted tags matched as whole words ("electro" doesn't match "electronic").
        hits = [w for w in want if any(re.search(rf"\b{re.escape(w)}\b", t) for t in tags)] if want else tags[:3]
        if kind not in radar["release_kinds"] or (want and not hits):
            continue
        outlets = covered.get(_norm(r["artist_credit_name"]), set())
        # Corroboration (press, listeners) ranks above tag fit; tag fit only breaks ties.
        score = 1.0 + 3.0 * len(outlets) + min(3.0, (r.get("listen_count") or 0) / 20) + 0.25 * min(len(hits), 2)
        pool.append((score, r, kind, hits, outlets))
    pool.sort(key=lambda x: x[0], reverse=True)
    return [{"artist": r["artist_credit_name"], "title": r["release_name"], "kind": kind, "score": score,
             "sources": ["listenbrainz", *sorted(outlets)],
             "why": [f"new release tagged {', '.join(hits[:3])}" if hits else "new release on MusicBrainz"]
             + ([f"covered by {', '.join(sorted(outlets))}"] if outlets else [])}
            for score, r, kind, hits, outlets in pool[: radar["candidate_pool"]]]


def similar_to_liked(store: StateStore, profile: dict, days: int) -> dict[str, str]:
    """Normalized artist -> the liked artist it resembles, via ListenBrainz similar artists. Cached for 30 days."""
    from .signals import artist_mbid, similar_artists

    cfg = profile.get("similar", {})
    if not cfg.get("enabled", True):
        return {}
    session, out = requests.Session(), {}
    display = sorted({r["artist"] for r in store.loved_rows(days) if r.get("artist")})  # keeps capitalization for why lines
    for liked in display[: cfg.get("max_seeds", 8)]:
        mbid = store.cached_tags(f"mbid:{_norm(liked)}", 365)
        if mbid is None:
            found = artist_mbid(session, liked)
            if found is None:
                continue  # lookup failed: try again next run instead of caching a miss
            mbid = [found] if found else []
            store.cache_tags(f"mbid:{_norm(liked)}", mbid)
        if not mbid:
            continue
        sims = store.cached_tags(f"similar:{mbid[0]}", 30)
        if sims is None:
            sims = similar_artists(session, mbid[0])
            if sims is None:
                continue
            store.cache_tags(f"similar:{mbid[0]}", sims)
        for s in sims:
            out.setdefault(_norm(s), liked)
    for liked in store.loved_artists(days):
        out.pop(_norm(liked), None)  # already rewarded as a liked artist
    return out


def radio_rotation(store: StateStore, profile: dict, days: float) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for p in store.plays_since(days):
        out.setdefault(_norm(p["artist"]), set()).add(_station_family(p["station"]))
    return out


def _merge_picks(picks: list[Pick]) -> list[Pick]:
    """Same track from several signals: one pick, scores added, reasons joined. Agreement between sources wins."""
    by_id: dict[str, Pick] = {}
    for p in picks:
        cur = by_id.get(p.match.track_id)
        if cur is None:
            by_id[p.match.track_id] = p
        else:
            cur.score += p.score
            cur.source_ids = sorted(set(cur.source_ids) | set(p.source_ids))
            cur.why += [w for w in p.why if w not in cur.why]
    return list(by_id.values())


def _resolve_scene(spotify: SpotifyClient, store: StateStore, radar: dict, ranked: list[RankedRelease],
                   articles: list[Article]) -> list[Pick]:
    """Press in the scene's lanes + what its stations play + new releases with its tags, merged."""
    picks = _resolve_press(spotify, ranked)
    if radar.get("stations"):
        picks += _resolve_pool(spotify, _radio_pool(store, radar))
    if radar.get("tags"):
        picks += _resolve_pool(spotify, _fresh_pool(radar, articles))
    return _merge_picks(picks)


def _resolve_network(spotify: SpotifyClient, radar: dict, profile: dict, name: str) -> list[Pick]:
    """Radar of radars: tracks that other public radars (and your own, optionally) are playing; more radars, higher."""
    from .signals import network_sites, network_tracks

    site = profile.get("site", {})
    own = (site.get("url") or os.getenv("SITE_URL", "")).rstrip("/")
    session = requests.Session()
    sites = network_sites(session, site.get("topic", "music-radar-spotify"), os.getenv("GITHUB_TOKEN", ""))
    if own and radar.get("include_own", True):
        sites.append(own)
    elif own:
        sites = [s for s in sites if s != own]
    skip = {f"{own.split('//')[-1]}/{name}"} if own else set()  # never feed on itself
    tracks = network_tracks(session, sites, skip)
    min_radars = int(radar.get("min_radars", 1))
    ranked_ids = sorted((t for t in tracks.items() if len(t[1]["radars"]) >= min_radars),
                        key=lambda t: len(t[1]["radars"]), reverse=True)[: radar["candidate_pool"]]
    picks: list[Pick] = []
    for tid, t in ranked_ids:
        try:
            match = spotify.get_track(tid)
        except requests.RequestException:
            continue
        n = len(t["radars"])
        names = ", ".join(sorted(t["names"])[:3])
        picks.append(Pick(match, 3.0 * n, sorted(f"radar:{r}" for r in t["radars"]),
                          [f"on {n} radar{'s' if n != 1 else ''}: {names}"], ignore_age=True))
    return picks


def _add_deep_cuts(spotify: SpotifyClient, picks: list[Pick], radar: dict) -> list[Pick]:
    """Pair the top artists of this drop with an older track from their catalog."""
    share = float((radar.get("slots") or {}).get("deep_cuts", 0))
    if not share:
        return []
    want = math.ceil(share * radar["max_tracks"]) * 2
    salt = f"{date.today().isocalendar()[0]}-W{date.today().isocalendar()[1]}"
    out: list[Pick] = []
    seen: set[str] = set()
    for p in sorted(picks, key=lambda p: p.score, reverse=True):
        aid = (p.match.artist_ids or [""])[0]
        if not aid or aid in seen or len(out) >= want:
            continue
        seen.add(aid)
        try:
            m = spotify.get_deep_cut(aid, radar.get("deep_cut_min_age_days", 365), salt)
        except requests.RequestException:
            continue
        if m and m.track_id != p.match.track_id:
            year = (m.release_date or "")[:4]
            out.append(Pick(m, p.score * 0.5, list(p.source_ids), [f"deep cut from {year}, {p.artist} is in this drop"],
                            bucket="deep_cut", ignore_age=True))
    return out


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
    source_groups: Optional[dict[str, str]] = None,
    source_outlets: Optional[dict[str, str]] = None,
    rotation: Optional[dict[str, set[str]]] = None,
    similar: Optional[dict[str, str]] = None,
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
        is_ex, ex_reason = check_spotify_match_exemptions(
            m, max_release_age_days=10**6 if p.ignore_age else radar["max_release_age_days"]
        )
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
        fresh = radar.get("freshness") or {}
        if fresh.get("weight") and not p.ignore_age:
            rd = parse_spotify_release_date(m.release_date, m.release_date_precision)
            if rd is not None:
                share = min(1.0, max(0.0, (date.today() - rd).days / radar["max_release_age_days"]))
                bonus = round(float(fresh["weight"]) * ((1 - share) if fresh.get("prefer", "new") == "new" else share), 2)
                if bonus:
                    adjust(bonus, "just out" if fresh.get("prefer", "new") == "new" else "older in the window")
        sig = profile.get("signals", {})
        on_air = (rotation or {}).get(primary, set())
        if on_air and sig.get("rotation_weight") and radar["type"] != "radio":
            from .signals import station_label

            adjust(sig["rotation_weight"] * min(len(on_air), 3), f"on the radio: {', '.join(station_label(s) for s in sorted(on_air))}")
        if primary in (similar or {}) and sig.get("similar_weight"):
            adjust(sig["similar_weight"], f"similar to {similar[primary]}, whom you liked")
        is_anchor = False
        if primary in affinity:
            adjust(aff.get("weight", 1.5), f"matches playlist {affinity[primary]}")
            is_anchor = True
        else:
            collab = next((a for a, n in zip(m.artist_names[1:], names[1:]) if n in affinity or n in known_a), None)
            if collab and aff.get("collaborator_weight"):
                adjust(aff["collaborator_weight"], f"via collaborator {collab}")
        known_w = radar.get("known_artist_weight", fam.get("known_artist_weight", 0))
        if known_a and (fam.get("enabled") or radar.get("use_familiarity")):
            if artists & known_a:
                if known_w:
                    adjust(known_w, "familiar artist")
                is_anchor = True
            elif known_w < 0:
                p.why.append("new to you")
        if p.bucket != "deep_cut":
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
    groups_of = source_groups or {}
    outlet_of = source_outlets or {}  # several feeds of one outlet share its cap
    per_source: Counter = Counter()
    per_group: Counter = Counter()
    src_cap = max(1, math.ceil(float(radar.get("max_source_share", 1.0)) * limit))
    grp_cap = max(1, math.ceil(float(radar.get("max_group_share", 1.0)) * limit))

    def take(pool: list[Pick], quota: int, soft_caps: bool = True) -> None:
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
            groups = {groups_of.get(s, "other") for s in p.source_ids}
            outlets = {outlet_of.get(s, s) for s in p.source_ids}
            # Soft caps: a pick passes if at least one of its sources (and genre lanes) still has room,
            # so cross-outlet consensus is never punished, only one outlet's monopoly.
            if soft_caps and p.source_ids and (
                all(per_source[o] >= src_cap for o in outlets) or all(per_group[g] >= grp_cap for g in groups)
            ):
                continue
            taken.add(tid)
            per_artist[a] += 1
            per_source.update(outlets)
            per_group.update(groups)
            if al:
                per_album[al] += 1
            selected.append(p)
            got += 1

    # Reserve slots first (anchors keep the vibe, wildcards widen it), then fill by score,
    # then top up past the source/genre caps if the pool was too narrow to fill the drop.
    for bucket in ("anchor", "wildcard", "deep_cut"):
        take([p for p in kept if p.bucket == bucket], round(float(slots.get(bucket + "s", 0)) * limit))
    rest = [p for p in kept if p.bucket != "deep_cut"]  # deep cuts only enter through their slot
    take(rest, limit)
    take(rest, limit, soft_caps=False)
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

    Tracks missing from `ours` were put there by someone else and stay. adopt=True (only when the user
    asks for it) treats every existing track as ours, so a drop made before the ledger can be replaced.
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
    if target_ids[: len(current_ids)] == current_ids:  # nothing leaves: append, so a failed call can't lose tracks
        added = target[len(current):]
        return {**none, "write": "add", "uris": [u for _, u in added], "add": [i for i, _ in added]}
    target_set = set(target_ids)
    return {
        **none,
        "write": "replace",
        "uris": [u for _, u in target],
        "add": [i for i in target_ids if i not in current_set],
        "remove": [i for i in current_ids if i not in target_set],
    }


def _default_description(feeds_names: list[str], radar: dict, site_url: str = "") -> str:
    """Searchable on Spotify: says what it is and where it comes from; links the public page when there is one."""
    names = ", ".join(list(dict.fromkeys(feeds_names))[:6])
    more = f" Why each track is here: {site_url}" if site_url else ""
    return f"{radar['name']}: new music picked from {names} and more.{more}"[:300]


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
    adopt: bool = False,
) -> dict:
    """Run one radar. `decide` (used by 'cli triage') can drop or reorder picks before anything is written.

    `adopt` hands every track already on the playlist to the radar, which may then replace it.
    """
    radar = radar_settings(profile, name)
    is_press = radar["type"] in ("press", "albums", "seed", "radio", "fresh", "scene")  # radio and fresh scan too: plays, coverage
    if refresh_feeds and is_press:
        scan_and_store(settings, profile)

    feeds = load_feeds(settings.feeds_path)
    store = StateStore(settings.db_path)
    learning, mem = profile["learning"], profile["memory"]
    spotify = _build_spotify_client(settings)
    if spotify is not None:
        spotify.cache = store  # shared Spotify search cache across radars and runs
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
        lanes = set(radar.get("source_groups") or [])
        lane_of = {f.id: f.group for f in feeds}
        articles = [
            a for a in store.get_articles_since(since)
            if a.release_kind in radar["release_kinds"] and (not lanes or lane_of.get(a.source_id) in lanes)
        ]
        ranked = rank_weekly_releases(
            articles, source_weights=weights, top_n=radar["candidate_pool"], scoring=profile["scoring"]
        ) if radar["type"] not in ("seed", "radio", "fresh", "network") else []
        _artist_buzz(ranked, articles, float(profile["scoring"].get("artist_buzz_weight", 1.5)))
    base = {"radar": name, "type": radar["type"], "articles_considered": len(articles), "learned_source_weights": learned}
    pool = _radio_pool(store, radar) if radar["type"] == "radio" else _fresh_pool(radar, articles) if radar["type"] == "fresh" else []

    if spotify is None and pool:
        return {**base, "mode": "offline_preview", "note": "No Spotify credentials: candidates before Spotify matching.",
                "candidates": [{"artist": c["artist"], "title": c["title"], "score": c["score"], "why": "; ".join(c["why"])}
                               for c in pool[: radar["max_tracks"]]]}
    if spotify is None:
        return {
            **base,
            "mode": "offline_preview",
            "note": "No Spotify credentials: press ranking only, before Spotify filters, caps and memory.",
            "candidates": [
                {"artist": r.artist, "title": r.release_title, "score": r.score, "why": "; ".join(_why(r))}
                for r in _share_capped(ranked, radar["max_tracks"], radar.get("max_source_share", 1.0))
            ],
        }

    if radar["type"] == "press":
        picks = _resolve_press(spotify, ranked)
    elif radar["type"] == "albums":
        picks = _resolve_albums(spotify, ranked, radar, profile)
    elif radar["type"] == "seed":
        picks = _resolve_seed(spotify, radar, articles)
    elif radar["type"] == "best_of":
        picks = _resolve_best_of(store, radar, name)
    elif radar["type"] in ("radio", "fresh"):
        picks = _resolve_pool(spotify, pool)
    elif radar["type"] == "scene":
        picks = _resolve_scene(spotify, store, radar, ranked, articles)
    elif radar["type"] == "network":
        picks = _resolve_network(spotify, radar, profile, name)
    else:
        picks = _resolve_playlists(spotify, radar, profile, learned)
    picks += _add_deep_cuts(spotify, picks, radar)

    known_id = store.get_playlist_id(name)
    playlist_id = resolve_playlist_id(radar, name, store)
    awaiting = not dry_run and needs_approval(profile, radar, name, store)
    if awaiting:
        dry_run = True  # preview only: a new playlist waits for "music-radar approve <radar>"
        logger.warning("Radar %r has no playlist yet and isn't approved; previewing only", name)
    created = False
    if not playlist_id and not dry_run and not picks:
        logger.warning("Radar %r found no candidates; not creating an empty playlist", name)
    elif not playlist_id and not dry_run:
        created = True
        playlist_id = spotify.ensure_playlist(
            "",
            radar["name"],
            radar.get("description") or _default_description([f.name for f in feeds], radar, profile.get("site", {}).get("url", "")),
            public=radar["public"],
        )
        logger.warning("Created playlist %s for radar %r; save it as %s", playlist_id, name,
                       radar.get("playlist_env") or f'RADAR_PLAYLIST_IDS {{"{name}": "{playlist_id}"}}')
    snapshot = spotify.get_snapshot_id(playlist_id) if playlist_id and not dry_run else ""
    current = spotify.get_playlist_items(playlist_id) if playlist_id else []
    current_ids = {i for i, _ in current}
    # A different playlist than last time: the ledger describes the old one, so start over.
    switched = bool(known_id) and known_id != playlist_id
    first_run = switched or not store.has_history(name)
    # Read what the user removed before selecting, so a just-deleted track can't come straight back.
    active = store.active_track_ids(name)
    gone = set() if first_run or not playlist_id else active - current_ids
    if radar.get("removal_means") == "done":
        gone = set()  # removing a track here means "heard it", not "not for me"
    if len(active) >= 5 and len(gone) / len(active) >= mem.get("mass_removal_ratio", 0.8):
        gone = set()  # playlist was cleared or swapped: not a taste signal
    if not dry_run:
        if switched:
            store.mark_removed(name, active, by="reset")
        elif not first_run:
            store.reconcile(
                name, current_ids, mem.get("mass_removal_ratio", 0.8),
                by="done" if radar.get("removal_means") == "done" else "user",
            )
        if playlist_id:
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
        known_artists=spotify.get_known_artists(fam.get("time_ranges", ["short_term", "medium_term", "long_term"]))
        if fam.get("enabled") or radar.get("use_familiarity") else set(),
        affinity=affinity_artists(spotify, profile) if profile.get("affinity", {}).get("playlists") else {},
        artist_tags=artist_tags,
        bans=_merged_bans(store.active_bans(), profile),
        source_groups={f.id: f.group for f in feeds},
        source_outlets={f.id: f.name for f in feeds},
        rotation=radio_rotation(store, profile, max(_lookback_days(radar), 7)) if profile.get("signals", {}).get("rotation_weight") else None,
        similar=similar_to_liked(store, profile, learning["window_days"]) if profile.get("signals", {}).get("similar_weight") else None,
    )
    if decide is not None:
        selected = decide(selected, spotify, store)

    ours = set() if first_run else store.active_track_ids(name)
    plan = plan_playlist(
        radar["mode"],
        current,
        ours,
        [(p.match.track_id, p.match.track_uri) for p in selected],
        preserve_user_tracks=radar["preserve_user_tracks"],
        adopt=adopt,
        max_size=radar.get("max_size"),
    )
    by_id = {p.match.track_id: p for p in selected}
    result = {
        "awaiting_approval": awaiting,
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

    # Someone edited the playlist while we were working: don't overwrite it; the next tick retries.
    if plan["write"] and snapshot and spotify.get_snapshot_id(playlist_id) != snapshot:
        logger.warning("Playlist %s changed during the run; skipping the write", playlist_id)
        return {**result, "mode": "skipped_concurrent_edit"}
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
        kept_existing = [i for i in current_ids - ours if i not in plan["remove"]]
        uri_of = dict(current)
        store.record_added(name, [{"track_id": i, "track_uri": uri_of[i], "why": "adopted from existing playlist"} for i in kept_existing])
    store.mark_removed(name, set(plan["remove"]), by="radar")
    if plan["write"] and radar.get("update_description"):
        desc = radar.get("description") or _default_description([f.name for f in feeds], radar, profile.get("site", {}).get("url", ""))
        try:
            spotify.update_playlist_details(playlist_id, f"{desc} Updated {datetime.now(timezone.utc):%Y-%m-%d}.")
        except requests.RequestException as exc:
            logger.warning("Couldn't update playlist description: %s", exc)
    store.record_run(name, len(plan["add"]), len(plan["remove"]), len(gone))
    # Cover: always on a playlist the radar just made; on others only with "cover": true, so we never replace yours.
    if plan["write"] and (created or radar.get("cover")):
        refresh_cover(spotify, profile, radar, playlist_id)
    return result


def refresh_cover(spotify, profile: dict, radar: dict, playlist_id: str) -> bool:
    """Upload a cover made from the playlist's current album art. Cosmetic: never raises."""
    if "ugc-image-upload" not in getattr(spotify, "granted_scopes", set()):
        return False
    try:
        from .site import album_art, cover_jpeg

        host = (profile.get("site", {}).get("url") or "").split("//")[-1].strip("/")
        art = album_art(spotify.get_playlist_tracks(playlist_id)) if radar.get("cover_art", True) else []
        jpeg = cover_jpeg(radar["name"], host or f"Updated {datetime.now(timezone.utc):%b %d}", art)
        if jpeg:
            spotify.upload_cover(playlist_id, jpeg)
            return True
    except Exception as exc:  # cosmetic; never fail or rerun a radar over it
        from .spotify import SpotifyRateLimited

        if isinstance(exc, SpotifyRateLimited):
            raise
        logger.warning("Couldn't set playlist cover: %s", exc)
    return False


def refresh_covers(settings, profile: dict, names: list[str] | None = None) -> dict:
    """Redraw covers on existing playlists the radar owns (made by it, or "cover": true). Returns {radar: done}."""
    store = StateStore(settings.db_path)
    spotify = _build_spotify_client(settings)
    out = {}
    for name in names or list(profile.get("radars", {})):
        radar = radar_settings(profile, name)
        pid = resolve_playlist_id(radar, name, store)
        if pid and (radar.get("cover") or store.get_playlist_id(name) == pid) and spotify is not None:
            out[name] = refresh_cover(spotify, profile, radar, pid)
    return out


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
