"""Signals beyond press RSS: radio plays, ListenBrainz fresh releases and similar artists.

All free and public. Each fetcher returns plain data and never raises on a bad source; it logs and returns [].
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import requests

logger = logging.getLogger(__name__)

UA = "MusicRadarSpotify/0.3 (self-hosted personal playlist tool)"  # generic: no user or repo identity


@dataclass
class Play:
    station: str
    artist: str
    title: str
    album: str
    played_at: datetime
    release_date: str = ""


STATION_NAMES = {"kexp": "KEXP", "kcrw": "KCRW", "fip": "FIP", "bbc6": "BBC 6 Music", "nts": "NTS"}


def station_label(station: str) -> str:
    if station.startswith("somafm:"):
        return f"SomaFM {station.split(':', 1)[1]}"
    if station.startswith("nts:"):
        return f"NTS ({station.split(':', 1)[1]})"
    return STATION_NAMES.get(station, station)


def _get(session: requests.Session, url: str, **params) -> Optional[object]:
    for attempt in range(3):  # these free APIs blip (503s, HTML error pages); two quick retries cover most of it
        try:
            r = session.get(url, params=params or None, timeout=20, headers={"User-Agent": UA})
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as exc:
            if attempt == 2:
                logger.warning("Source %s failed: %s", url, exc)
                return None
            time.sleep(2 * (attempt + 1))
    return None


def _ts(v) -> datetime:
    if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
        return datetime.fromtimestamp(int(v), timezone.utc)
    return datetime.fromisoformat(str(v).replace("Z", "+00:00")).astimezone(timezone.utc)


def fetch_plays(station: str, session: requests.Session, since: datetime) -> list[Play]:
    """Recent plays. KEXP and KCRW return history; SomaFM, BBC and FIP only what's on now, so frequent scans help."""
    out: list[Play] = []
    try:
        if station == "kexp":
            url, params = "https://api.kexp.org/v2/plays/", {"format": "json", "limit": 200, "ordering": "-airdate",
                                                             "airdate_after": since.isoformat()}
            for _ in range(10):  # shortcut: 2,000 plays max per scan (about 4 days of KEXP); enough for weekly radars
                data = _get(session, url, **params) or {}
                for p in data.get("results", []):
                    if p.get("play_type") == "trackplay" and p.get("artist") and p.get("song"):
                        out.append(Play(station, p["artist"], p["song"], p.get("album") or "", _ts(p["airdate"]),
                                        p.get("release_date") or ""))
                url, params = data.get("next"), {}
                if not url:
                    break
        elif station == "kcrw":
            for p in _get(session, "https://tracklist-api.kcrw.com/Simulcast/all/1") or []:
                if p.get("artist") and p.get("title") and p.get("artist") != "[BREAK]":
                    out.append(Play(station, p["artist"], p["title"], p.get("album") or "", _ts(p["datetime"])))
        elif station.startswith("somafm:"):
            ch = station.split(":", 1)[1]
            for p in (_get(session, f"https://somafm.com/songs/{ch}.json") or {}).get("songs", []):
                out.append(Play(station, p["artist"], p["title"], p.get("album") or "", _ts(p["date"])))
        elif station == "nts" or station.startswith("nts:"):
            # Latest episodes' tracklists; "nts:<genre>" keeps episodes whose genres contain that word.
            genre = station.split(":", 1)[1].lower() if ":" in station else ""
            eps = (_get(session, "https://www.nts.live/api/v2/search/episodes", offset=0, limit=60) or {}).get("results", [])
            taken = 0
            for ep in eps:
                genres = " ".join(f"{g.get('id', '')} {g.get('name', '')}" if isinstance(g, dict) else str(g)
                                 for g in ep.get("genres") or []).lower()  # e.g. {"id": "electronic-techno", "name": "Techno"}
                if genre and genre not in genres:
                    continue
                aired = datetime.strptime(ep["local_date"], "%d %b %Y").replace(tzinfo=timezone.utc)
                if aired < since - timedelta(days=1):
                    continue
                for t in (_get(session, f"https://www.nts.live/api/v2{ep['article']['path']}/tracklist") or {}).get("results", []):
                    if t.get("artist") and t.get("title"):
                        out.append(Play(station, t["artist"], t["title"], "", aired + timedelta(hours=12)))
                taken += 1
                if taken >= 15:  # shortcut: 15 episodes per scan keeps it to ~16 requests; raise for wider sampling
                    break
        elif station == "bbc6":
            data = _get(session, "https://rms.api.bbc.co.uk/v2/services/bbc_6music/segments/latest") or {}
            now = datetime.now(timezone.utc)
            for p in data.get("data", []):
                t = p.get("titles") or {}
                if p.get("segment_type") == "music" and t.get("primary") and t.get("secondary"):
                    out.append(Play(station, t["primary"], t["secondary"], "", now))
        elif station == "fip":
            for p in ((_get(session, "https://api.radiofrance.fr/livemeta/pull/7") or {}).get("steps") or {}).values():
                if p.get("embedType") == "song" and p.get("authors") and p.get("title"):
                    out.append(Play(station, p["authors"], p["title"], p.get("titreAlbum") or "", _ts(p["start"]),
                                    str(p.get("anneeEditionMusique") or "")))
        else:
            logger.warning("Unknown station %r", station)
    except (KeyError, TypeError, ValueError) as exc:  # a changed schema shouldn't sink the scan
        logger.warning("Station %s returned something unexpected: %s", station, exc)
    return [p for p in out if p.played_at >= since]


def fresh_releases(session: requests.Session, days: int) -> list[dict]:
    """ListenBrainz's site-wide new releases (MusicBrainz data) for the last N days, with tags."""
    data = _get(session, "https://api.listenbrainz.org/1/explore/fresh-releases/", days=min(days, 90),
                sort="release_date", future="false") or {}
    return (data.get("payload") or {}).get("releases", [])


def artist_mbid(session: requests.Session, name: str) -> Optional[str]:
    """Best MusicBrainz match: its id, "" when there's no good match, None when the lookup failed (don't cache)."""
    time.sleep(1.1)  # MusicBrainz allows one request a second
    data = _get(session, "https://musicbrainz.org/ws/2/artist/", query=f'artist:"{name}"', limit=1, fmt="json")
    if data is None:
        return None
    hits = data.get("artists") or []
    return hits[0]["id"] if hits and hits[0].get("score", 0) >= 90 else ""


SIMILAR_ALGO = "session_based_days_7500_session_300_contribution_5_threshold_10_limit_100_filter_True_skip_30"


def similar_artists(session: requests.Session, mbid: str, limit: int = 25) -> Optional[list[str]]:
    """Similar artist names, or None when the lookup failed (don't cache)."""
    data = _get(session, "https://labs.api.listenbrainz.org/similar-artists/json", artist_mbids=mbid, algorithm=SIMILAR_ALGO)
    return None if data is None else [a["name"] for a in data[:limit] if a.get("name")]



def network_sites(session: requests.Session, topic: str, token: str = "") -> list[str]:
    """Homepages of public radars, found through the GitHub topic (forks included). https only."""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": UA}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        r = session.get("https://api.github.com/search/repositories", timeout=20, headers=headers,
                        params={"q": f"topic:{topic} fork:true", "sort": "updated", "per_page": 50})
        r.raise_for_status()
        items = r.json().get("items", [])
    except (requests.RequestException, ValueError) as exc:
        logger.warning("GitHub topic search failed: %s", exc)
        return []
    return [i["homepage"].rstrip("/") for i in items if (i.get("homepage") or "").startswith("https://")]


def network_tracks(session: requests.Session, sites: list[str], skip: set[str]) -> dict[str, dict]:
    """track id -> {artist, title, radars: {"site/radar", ...}} across every public radar's radars.json."""
    out: dict[str, dict] = {}
    for site in dict.fromkeys(sites):
        data = _get(session, f"{site}/radars.json")
        if not isinstance(data, dict):
            continue
        for key, r in data.items():
            label = f"{site.split('//')[-1]}/{key}"
            if label in skip or not isinstance(r, dict):
                continue
            for t in r.get("tracks", [])[:100]:
                tid = str(t.get("id", ""))
                if tid.isalnum() and len(tid) == 22:  # Spotify ids only; ignore anything else a stranger publishes
                    e = out.setdefault(tid, {"artist": str(t.get("artist", ""))[:200], "title": str(t.get("title", ""))[:200],
                                             "radars": set(), "names": set()})
                    e["radars"].add(label)
                    e["names"].add(str(r.get("name", key))[:80])
    return out


def window_start(days: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)
