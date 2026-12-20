"""Data models for Music Radar Spotify."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


@dataclass(frozen=True)
class FeedSource:
    """Configuration for a music publication feed."""

    id: str
    name: str
    url: str
    kind: str = "rss"  # "rss" or "html"
    default_category: str = ""
    weight: float = 1.0
    max_items: int = 50
    group: str = "indie"  # genre lane, for source_groups filters and diversity caps


@dataclass
class Article:
    """A single article or post fetched from a publication."""

    source_id: str
    source_name: str
    title: str
    url: str
    published_at: Optional[datetime]
    summary: str = ""
    categories: list[str] = field(default_factory=list)
    artist: str = ""
    release_title: str = ""
    release_kind: str = "unknown"  # "single", "album", "ep", "unknown"
    review_score: Optional[float] = None  # normalized 0..10 scale when detected
    notable_tags: list[str] = field(default_factory=list)
    is_exempt: bool = False
    exempt_reason: str = ""


@dataclass
class SpotifyMatch:
    """A resolved Spotify track or album representative track."""

    track_id: str
    track_uri: str
    track_name: str
    artist_names: list[str]
    album_id: str
    album_name: str
    album_type: str  # "album", "single", "compilation"
    release_date: str  # YYYY, YYYY-MM, or YYYY-MM-DD
    release_date_precision: str
    popularity: int = 0  # Spotify removed this field for Personal-tier apps (Feb 2026); 0 there
    external_url: str = ""
    explicit: bool = False
    artist_ids: list[str] = field(default_factory=list)


@dataclass
class RankedRelease:
    """A release aggregated across publications for the weekly playlist."""

    canonical_key: str
    artist: str
    release_title: str
    release_kind: str
    mention_count: int
    unique_sources: list[str]
    notable_tags: list[str]
    max_review_score: Optional[float]
    score: float
    sample_articles: list[str]
    latest_published_at: Optional[datetime]
    spotify_match: Optional[SpotifyMatch] = None
    source_ids: list[str] = field(default_factory=list)
