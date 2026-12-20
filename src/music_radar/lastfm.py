"""Optional Last.fm artist tags for genre boosts and blocks. Needs LASTFM_API_KEY; cached in SQLite."""

from __future__ import annotations

import logging
import time
from typing import Optional

import requests

from .storage import StateStore

logger = logging.getLogger(__name__)
API = "https://ws.audioscrobbler.com/2.0/"


def fetch_artist_tags(artist: str, api_key: str, session: requests.Session, min_count: int = 10) -> Optional[list[str]]:
    try:
        resp = session.get(
            API,
            params={"method": "artist.gettoptags", "artist": artist, "api_key": api_key, "format": "json", "autocorrect": 1},
            timeout=10,
        )
        if resp.status_code != 200:
            return None
        tags = resp.json().get("toptags", {}).get("tag", [])
    except (requests.RequestException, ValueError) as exc:
        logger.info("Last.fm lookup failed for %s: %s", artist, exc)
        return None
    return [t["name"].strip().lower() for t in tags if int(t.get("count", 0)) >= min_count][:15]


def tags_for_artists(
    artists: list[str], api_key: str, store: StateStore, cache_days: int = 30, min_count: int = 10, max_lookups: int = 80
) -> dict[str, set[str]]:
    """artist (as given) -> tag set. Uncached lookups are capped per run to stay polite."""
    out: dict[str, set[str]] = {}
    session = requests.Session()
    lookups = 0
    for artist in dict.fromkeys(artists):
        key = artist.strip().lower()
        cached = store.cached_tags(key, cache_days)
        if cached is None and lookups < max_lookups:
            lookups += 1
            cached = fetch_artist_tags(artist, api_key, session, min_count)
            if cached is not None:
                store.cache_tags(key, cached)
            time.sleep(0.2)  # Last.fm asks for at most ~5 requests/second
        if cached:
            out[artist] = set(cached)
    return out
