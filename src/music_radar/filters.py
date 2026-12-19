"""Filtering rules to exempt compilations, old releases/reissues, and non-release articles."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Optional

from .models import Article, SpotifyMatch


@dataclass
class FilterConfig:
    compilation_patterns: list[re.Pattern[str]] = field(default_factory=list)
    old_release_patterns: list[re.Pattern[str]] = field(default_factory=list)
    non_release_patterns: list[re.Pattern[str]] = field(default_factory=list)
    excluded_url_substrings: list[str] = field(default_factory=list)
    max_release_age_days: int = 45
    min_year_mention_gap: int = 2  # mentions of year <= current_year - 2 in headline trigger old-release check

    @classmethod
    def from_dict(cls, data: dict) -> "FilterConfig":
        def compile_list(items: list[str]) -> list[re.Pattern[str]]:
            return [re.compile(p, re.IGNORECASE) for p in items]

        return cls(
            compilation_patterns=compile_list(data.get("compilation_patterns", [])),
            old_release_patterns=compile_list(data.get("old_release_patterns", [])),
            non_release_patterns=compile_list(data.get("non_release_patterns", [])),
            excluded_url_substrings=[s.lower() for s in data.get("excluded_url_substrings", [])],
            max_release_age_days=int(data.get("max_release_age_days", 45)),
            min_year_mention_gap=int(data.get("min_year_mention_gap", 2)),
        )


_YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-2]\d)\b")
_OLD_YEAR_CONTEXT_RE = re.compile(
    r"\b(?:from|in|of|classic|debut|album|lp|single|ep|anniversary|released|turns|turning|revisit(?:s|ing)?)\s+(19[5-9]\d|20[0-2]\d)\b",
    re.IGNORECASE,
)


def check_article_exemptions(
    article: Article,
    cfg: FilterConfig,
    reference_year: Optional[int] = None,
) -> tuple[bool, str]:
    """Return (is_exempt, reason) for an article based on text, categories, and URL."""
    year = reference_year or datetime.now(timezone.utc).year
    url_lower = article.url.lower()
    for sub in cfg.excluded_url_substrings:
        if sub in url_lower:
            return True, f"excluded_url:{sub}"

    title_and_cats = f"{article.title} | {' '.join(article.categories)}"
    # Use title + categories first, plus a short summary window for compilation/reissue signals
    full_text = f"{title_and_cats} | {article.summary[:500]}"

    for pat in cfg.compilation_patterns:
        if pat.search(title_and_cats):
            return True, f"compilation:{pat.pattern}"
        # Only check summary for strong compilation phrases (avoid false positives from casual prose)
        if pat.search(article.summary[:240]) and any(
            k in pat.pattern.lower() for k in ("various artists", "compilation", "box set", "greatest hits", "anthology")
        ):
            return True, f"compilation_summary:{pat.pattern}"

    for pat in cfg.old_release_patterns:
        if pat.search(title_and_cats):
            return True, f"old_release:{pat.pattern}"
        if pat.search(article.summary[:240]) and any(
            k in pat.pattern.lower() for k in ("reissue", "remaster", "anniversary", "archival", "previously unreleased")
        ):
            return True, f"old_release_summary:{pat.pattern}"

    # Check explicit old-year references in headline (e.g., "Looking Back at Radiohead's 1997 Classic")
    for m in _OLD_YEAR_CONTEXT_RE.finditer(article.title):
        mentioned_year = int(m.group(1))
        if mentioned_year <= year - cfg.min_year_mention_gap:
            return True, f"old_year_context:{mentioned_year}"

    # Check if headline mentions an old year in a non-current context (e.g., "The Best Albums of 2016")
    if re.search(r"\b(?:best|greatest|top|essential|ranking|ranked|favorite)\b", article.title, re.IGNORECASE):
        for m in _YEAR_RE.finditer(article.title):
            mentioned_year = int(m.group(1))
            if mentioned_year <= year - cfg.min_year_mention_gap:
                return True, f"retrospective_list:{mentioned_year}"

    for pat in cfg.non_release_patterns:
        if pat.search(article.title):
            return True, f"non_release:{pat.pattern}"

    return False, ""


def parse_spotify_release_date(release_date: str, precision: str) -> Optional[date]:
    """Parse Spotify's release_date string (YYYY, YYYY-MM, or YYYY-MM-DD)."""
    if not release_date:
        return None
    try:
        if precision == "day" and len(release_date) >= 10:
            return date.fromisoformat(release_date[:10])
        if precision == "month" and len(release_date) >= 7:
            return date.fromisoformat(f"{release_date[:7]}-15")
        if precision == "year" and len(release_date) >= 4:
            return date.fromisoformat(f"{release_date[:4]}-07-01")
    except ValueError:
        return None
    return None


def check_spotify_match_exemptions(
    match: SpotifyMatch,
    max_release_age_days: int = 45,
    today: Optional[date] = None,
) -> tuple[bool, str]:
    """Double-check on Spotify metadata that a match is not a compilation or old release."""
    ref_today = today or datetime.now(timezone.utc).date()

    if match.album_type.lower() == "compilation":
        return True, "spotify_album_type:compilation"

    if any(a.lower() == "various artists" for a in match.artist_names):
        return True, "spotify_artist:various_artists"

    # Guard against remasters/deluxe/anniversary editions sneaking past headline filters
    if re.search(
        r"\b(?:remaster(?:ed)?|anniversary\s+edition|box\s+set|greatest\s+hits|anthology|compilation|reissue)\b",
        f"{match.album_name} {match.track_name}",
        re.IGNORECASE,
    ):
        return True, "spotify_edition:reissue_or_compilation"

    rel_date = parse_spotify_release_date(match.release_date, match.release_date_precision)
    if rel_date is not None:
        age_days = (ref_today - rel_date).days
        if age_days > max_release_age_days:
            return True, f"spotify_release_too_old:{match.release_date} ({age_days}d)"

    return False, ""
