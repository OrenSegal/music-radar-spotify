"""Aggregate and score releases across publications for the weekly best playlist."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from datetime import datetime
from typing import Optional

from .models import Article, RankedRelease

# Bonus points for editorial accolades
NOTABLE_BONUS: dict[str, float] = {
    "Best New Album": 3.0,
    "Best New Track": 3.0,
    "Best New Music": 2.5,
    "Album of the Week": 2.5,
    "Album of the Day": 2.0,
    "Song of the Day": 1.5,
    "Essential": 1.5,
    "Premature Evaluation": 1.0,
}


def normalize_token(text: str) -> str:
    """Lowercase, strip accents and punctuation for cross-site deduplication."""
    nfkd = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    ascii_text = ascii_text.lower()
    # Normalize "feat." / "ft." and "&"
    ascii_text = re.sub(r"\b(?:feat|ft)\.?\s+[^()]+", "", ascii_text)
    ascii_text = ascii_text.replace("&", "and")
    ascii_text = re.sub(r"[^a-z0-9\s]", " ", ascii_text)
    ascii_text = re.sub(r"\s+", " ", ascii_text).strip()
    return ascii_text


def make_canonical_key(artist: str, release_title: str) -> str:
    norm_artist = normalize_token(artist)
    norm_title = normalize_token(release_title)
    if not norm_artist or not norm_title:
        return ""
    return f"{norm_artist}::{norm_title}"


def rank_weekly_releases(
    articles: list[Article],
    source_weights: Optional[dict[str, float]] = None,
    top_n: int = 25,
    min_score: float = 0.0,
) -> list[RankedRelease]:
    """Group non-exempt articles by canonical (artist, title) and rank by mentions & acclaim."""
    weights = source_weights or {}
    groups: dict[str, list[Article]] = defaultdict(list)

    for art in articles:
        if art.is_exempt:
            continue
        key = make_canonical_key(art.artist, art.release_title)
        if not key:
            continue
        groups[key].append(art)

    ranked: list[RankedRelease] = []
    for key, items in groups.items():
        unique_sources = sorted({a.source_name for a in items})
        unique_source_ids = {a.source_id for a in items}

        # Core mention score: strong reward for unique publications covering the same release
        unique_weight = sum(weights.get(sid, 1.0) for sid in unique_source_ids)
        extra_mentions = max(0, len(items) - len(unique_source_ids))

        # Notable editorial tag bonus (count each distinct tag once across items)
        distinct_tags = sorted({t for a in items for t in a.notable_tags})
        tag_bonus = sum(NOTABLE_BONUS.get(t, 1.0) for t in distinct_tags)

        # High review score bonus (if numeric score >= 7.5 on 0..10 scale)
        scores = [a.review_score for a in items if a.review_score is not None]
        max_score = max(scores) if scores else None
        review_bonus = 0.0
        if max_score is not None and max_score >= 7.5:
            review_bonus = (max_score - 7.0) * 1.0

        total_score = round(unique_weight * 3.0 + extra_mentions * 0.75 + tag_bonus + review_bonus, 2)
        if total_score < min_score:
            continue

        # Pick the most common/cleanest display casing
        artist = max((a.artist for a in items if a.artist), key=len, default="")
        title = max((a.release_title for a in items if a.release_title), key=len, default="")
        kind = next((a.release_kind for a in items if a.release_kind != "unknown"), "unknown")

        pub_dates = [a.published_at for a in items if a.published_at is not None]
        latest_pub: Optional[datetime] = max(pub_dates) if pub_dates else None

        ranked.append(
            RankedRelease(
                canonical_key=key,
                artist=artist,
                release_title=title,
                release_kind=kind,
                mention_count=len(items),
                unique_sources=unique_sources,
                notable_tags=distinct_tags,
                max_review_score=max_score,
                score=total_score,
                sample_articles=[a.url for a in items[:5]],
                latest_published_at=latest_pub,
            )
        )

    # Sort by score desc, then unique source count desc, then mention count desc, then recency desc
    ranked.sort(
        key=lambda r: (
            r.score,
            len(r.unique_sources),
            r.mention_count,
            r.latest_published_at.timestamp() if r.latest_published_at else 0.0,
        ),
        reverse=True,
    )
    return ranked[:top_n]
