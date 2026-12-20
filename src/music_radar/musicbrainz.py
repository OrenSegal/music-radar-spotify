"""Optional MusicBrainz official API source for New Music Friday indie/alternative albums."""

from __future__ import annotations

import logging
import time
import urllib.parse
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

import requests

logger = logging.getLogger(__name__)

MB_RELEASE_GROUP_URL = "https://musicbrainz.org/ws/2/release-group/"
MB_USER_AGENT = "MusicRadarSpotify/0.2"  # add contact details via profile musicbrainz.user_agent

INDIE_ALT_TAGS = (
    "indie",
    "alternative",
    "indie rock",
    "indie pop",
    "alternative rock",
    "post-punk",
    "shoegaze",
    "dream pop",
    "art pop",
)

EXCLUDED_SECONDARY_TYPES = {
    "compilation",
    "live",
    "soundtrack",
    "remix",
    "dj-mix",
    "mixtape/street",
    "spokenword",
    "demo",
    "interview",
    "audiobook",
}


@dataclass(frozen=True)
class MusicBrainzAlbum:
    """An official studio album discovered from MusicBrainz."""

    mbid: str
    artist: str
    title: str
    release_date: str
    tags: list[str]
    score: int = 0


def current_new_music_friday(today: Optional[date] = None) -> date:
    """Return the most recent Friday (including today if today is Friday)."""
    ref = today or date.today()
    # Monday=0 ... Friday=4 ... Sunday=6
    days_since_friday = (ref.weekday() - 4) % 7
    return ref - timedelta(days=days_since_friday)


def _is_clean_studio_album(rg: dict) -> bool:
    if (rg.get("primary-type") or "").lower() != "album":
        return False
    secondary = {(s or "").lower() for s in (rg.get("secondary-types") or [])}
    return not (secondary & EXCLUDED_SECONDARY_TYPES)


def fetch_indie_alt_friday_albums(
    target_friday: Optional[date] = None,
    window_days: int = 2,
    limit: int = 25,
    tags: tuple[str, ...] = INDIE_ALT_TAGS,
    session: Optional[requests.Session] = None,
    retries: int = 2,
    user_agent: Optional[str] = None,
) -> list[MusicBrainzAlbum]:
    """Query MusicBrainz for official studio albums tagged indie/alternative near New Music Friday.

    Returns an empty list gracefully if MusicBrainz rate-limits (503) or times out.
    """
    friday = target_friday or current_new_music_friday()
    start_date = (friday - timedelta(days=window_days)).isoformat()
    end_date = (friday + timedelta(days=1)).isoformat()

    tag_expr = " OR ".join(f'tag:"{t}"' for t in (tags or INDIE_ALT_TAGS))
    query = (
        f"primarytype:album AND status:official "
        f"AND firstreleasedate:[{start_date} TO {end_date}] "
        f"AND ({tag_expr})"
    )
    url = f"{MB_RELEASE_GROUP_URL}?query={urllib.parse.quote(query)}&fmt=json&limit={limit}"

    own_session = session is None
    sess = session or requests.Session()
    headers = {"User-Agent": user_agent or MB_USER_AGENT, "Accept": "application/json"}

    try:
        for attempt in range(retries + 1):
            try:
                resp = sess.get(url, headers=headers, timeout=12)
                if resp.status_code == 503 and attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                if resp.status_code != 200:
                    logger.info("MusicBrainz returned HTTP %s; skipping enrichment.", resp.status_code)
                    return []
                payload = resp.json()
                break
            except requests.RequestException as exc:
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                logger.info("MusicBrainz request failed (%s); skipping enrichment.", exc)
                return []
        else:
            return []

        results: list[MusicBrainzAlbum] = []
        seen: set[tuple[str, str]] = set()
        for rg in payload.get("release-groups", []):
            if not _is_clean_studio_album(rg):
                continue
            title = (rg.get("title") or "").strip()
            artist_credit = rg.get("artist-credit") or []
            artist = " ".join(
                (ac.get("name") or "") + (ac.get("joinphrase") or "") for ac in artist_credit
            ).strip()
            if not artist or not title:
                continue
            key = (artist.lower(), title.lower())
            if key in seen:
                continue
            seen.add(key)

            rg_tags = [
                (t.get("name") or "").strip().lower()
                for t in (rg.get("tags") or [])
                if t.get("name")
            ]
            results.append(
                MusicBrainzAlbum(
                    mbid=rg.get("id", ""),
                    artist=artist,
                    title=title,
                    release_date=rg.get("first-release-date", ""),
                    tags=rg_tags[:8],
                    score=int(rg.get("score", 0)),
                )
            )
        return results
    finally:
        if own_session:
            sess.close()
