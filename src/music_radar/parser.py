"""Extract structured artist, release title, score, and notable tags from articles."""

from __future__ import annotations

import html
import re
from typing import Optional

from .models import Article

# Quotes commonly used around track or album titles
_QUOTED_TITLE_RE = re.compile(r'["“‘]([^"”’]{2,80})["”’]')

# Leading "Source: " or "Review: " prefixes to strip before parsing
_PREFIX_STRIP_RE = re.compile(
    r"^(?:"
    r"album\s+of\s+the\s+(?:day|week)|"
    r"song\s+of\s+the\s+(?:day|week)|"
    r"track\s+review|album\s+review|review|"
    r"new\s+music\s+friday|listen\s+to|watch|stream|"
    r"premature\s+evaluation|bandcamp\s+daily|"
    r"best\s+new\s+(?:track|album)|"
    r"breaking\s+music|"
    r"(?:album|track|song|video|ep|exclusive)\s+premiere|premiere|exclusive|first\s+listen|video|hear"
    r")\s*[:\-–—|]\s*",
    re.IGNORECASE,
)

# Common action verbs separating artist from new release
_RELEASE_ACTION_RE = re.compile(
    r"^(?P<artist>[A-Za-z0-9&'.\-\s/+$,!]+?)\s+"
    r"(?:share[sd]?|release[sd]?|drop[sd]?|unveil[sd]?|premiere[sd]?|"
    r"debut[sd]?|return[sd]?\s+with|team[sd]?\s+up\s+on|"
    r"announce[sd]?\s+(?:new\s+)?(?:album|lp|ep|single|track|song)\s+with|"
    r"preview[sd]?\s+(?:new\s+)?(?:album|lp|ep)\s+with|"
    r"review[s]?\s+of|put[s]?\s+out)"
    r"\s+(?:(?:the|a|his|her|their|new|latest|surprise|lead)\s+)*"
    r"(?:(?:single|track|song|album|lp|ep|video|cut|anthem)\s+)?"
    r'["“‘](?P<title>[^"”’]{2,90})["”’]',
    re.IGNORECASE,
)

# Standard "Artist – Title" or "Artist: Title" patterns (common in Pitchfork, KEXP, Bandcamp)
_SEPARATOR_RE = re.compile(
    r'^(?P<artist>[^:–—]{2,55}?)\s*(?:[:–—]|\s+-\s+)\s*["“‘]?(?P<title>[^"”’|]{2,90})["”’]?$'
)

# Numeric review scores e.g. "8.4/10", "4.5/5", "85/100"
_SCORE_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*/\s*(10|5|100)\b")

_NOTABLE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Best New Album", re.compile(r"\bbest new album\b", re.IGNORECASE)),
    ("Best New Track", re.compile(r"\bbest new track\b", re.IGNORECASE)),
    ("Best New Music", re.compile(r"\bbest new music\b", re.IGNORECASE)),
    ("Album of the Week", re.compile(r"\balbum of the week\b", re.IGNORECASE)),
    ("Album of the Day", re.compile(r"\balbum of the day\b", re.IGNORECASE)),
    ("Song of the Day", re.compile(r"\bsong of the day\b", re.IGNORECASE)),
    ("Essential", re.compile(r"\bessential\b|\bmust-hear\b|\bmust hear\b", re.IGNORECASE)),
    ("Premature Evaluation", re.compile(r"\bpremature evaluation\b", re.IGNORECASE)),
]

_SINGLE_HINT_RE = re.compile(r"\b(?:single|track|song|video|listen to|shares?|drops?|premiere)\b", re.IGNORECASE)
_EP_HINT_RE = re.compile(r"\b(?:ep|mini-album|mini album)\b", re.IGNORECASE)
_ALBUM_HINT_RE = re.compile(r"\b(?:album|lp|album review|album of the week|album of the day)\b", re.IGNORECASE)


# Headline verbs and lead-ins that end up glued to the artist ("Drake Reveals", "Watch FLO Bring")
_ARTIST_LEAD_RE = re.compile(r"^(?:watch|listen\s+to|hear|stream|premiere:?)\s+", re.IGNORECASE)
_ARTIST_TRAIL_RE = re.compile(
    r"\s+(?:reveals?|hides?|teases?|confirms?|announces?|shares?|covers?|brings?|returns?|drops?|unveils?|"
    r"releases?|premieres?|debuts?|is\s+back\s+with|are\s+back\s+with|links?\s+up\s+(?:with\s+)?)$",
    re.IGNORECASE,
)


def clean_artist(raw: str) -> str:
    artist = re.sub(r"\s+", " ", html.unescape(raw)).strip(" -–—:•|,\"“”")
    artist = _ARTIST_LEAD_RE.sub("", artist)
    artist = _ARTIST_TRAIL_RE.sub("", artist).strip(" -–—:•|,")
    # Strip trailing possessive if present ("Mitski's" -> "Mitski")
    artist = re.sub(r"[’']s$", "", artist)
    return artist


def clean_title(raw: str) -> str:
    title = re.sub(r"\s+", " ", html.unescape(raw)).strip(" -–—:•|,")
    # Remove trailing "Review" or "(Review)" or "| Site Name"
    title = re.sub(r"\s*\|\s*[^|]+$", "", title)
    title = re.sub(r"\s*\(?(?:album|track|song)?\s*review\)?\s*$", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\s+(?:album|lp|ep)\s*$", "", title, flags=re.IGNORECASE)
    return title.strip(" \"“”‘’")


def detect_release_kind(text: str) -> str:
    if _EP_HINT_RE.search(text):
        return "ep"
    if _ALBUM_HINT_RE.search(text) and not _SINGLE_HINT_RE.search(text):
        return "album"
    if _SINGLE_HINT_RE.search(text):
        return "single"
    return "unknown"


def extract_review_score(text: str) -> Optional[float]:
    match = _SCORE_RE.search(text)
    if not match:
        return None
    val = float(match.group(1))
    scale = float(match.group(2))
    if scale == 5:
        return round(val * 2.0, 2)
    if scale == 100:
        return round(val / 10.0, 2)
    return round(val, 2)


def extract_notable_tags(text: str, categories: list[str]) -> list[str]:
    combined = f"{text} {' '.join(categories)}"
    tags: list[str] = []
    for label, pattern in _NOTABLE_PATTERNS:
        if pattern.search(combined):
            tags.append(label)
    return tags


_PITCHFORK_REVIEW_SLUG_RE = re.compile(r"pitchfork\.com/reviews/(?:albums|tracks)/([^/?#]+)/?", re.IGNORECASE)


def _slugify_simple(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _extract_pitchfork_from_url(article: Article) -> bool:
    m = _PITCHFORK_REVIEW_SLUG_RE.search(article.url)
    if not m:
        return False
    slug = m.group(1).strip("-").lower()
    # Strip trailing parentheticals from title before matching slug
    raw_title = re.sub(r"\s*\([^)]*\)\s*", " ", article.title).strip()
    title_slug = _slugify_simple(raw_title)
    if title_slug and slug.endswith("-" + title_slug):
        artist_slug = slug[: -(len(title_slug) + 1)].strip("-")
    elif title_slug and slug.endswith(title_slug) and len(slug) > len(title_slug):
        artist_slug = slug[: -len(title_slug)].strip("-")
    else:
        return False
    if not artist_slug:
        return False
    article.artist = " ".join(w.capitalize() for w in artist_slug.split("-"))
    article.release_title = clean_title(article.title)
    return True


def parse_article_metadata(article: Article) -> Article:
    """Populate artist, release_title, release_kind, review_score, and notable_tags."""
    title = re.sub(r"\s+", " ", article.title).strip()
    combined = f"{title} {article.summary}"

    article.notable_tags = extract_notable_tags(combined, article.categories)
    article.review_score = extract_review_score(combined)
    article.release_kind = detect_release_kind(f"{title} {' '.join(article.categories)}")

    # Pitchfork album/track RSS titles contain only the release name; artist is in the URL slug
    if article.source_id.startswith("pitchfork") and _extract_pitchfork_from_url(article):
        return article

    # Strip editorial prefixes like "Album of the Day: " or "Review: "
    cleaned = _PREFIX_STRIP_RE.sub("", title).strip()

    # 1. Try action-verb headline: `Artist Shares New Song "Title"`
    m = _RELEASE_ACTION_RE.match(cleaned)
    if m:
        article.artist = clean_artist(m.group("artist"))
        article.release_title = clean_title(m.group("title"))
        return article

    # 2. Try separator headline: `Artist: Album Title` or `Artist – Song Title`
    m = _SEPARATOR_RE.match(cleaned)
    if m:
        left = clean_artist(m.group("artist"))
        right = clean_title(m.group("title"))
        # Guard against generic labels on the left like "Watch", "Listen", "Review"
        if left and right and len(left.split()) <= 6:
            article.artist = left
            article.release_title = right
            return article

    # 3. Fallback: quoted title + possessive or leading words
    q = _QUOTED_TITLE_RE.search(cleaned)
    if q:
        before = cleaned[: q.start()].strip()
        # Look for "Artist's ... 'Title'" or "Artist - 'Title'"
        poss = re.search(r"([A-Z][A-Za-z0-9&'.\-\s/+]+?)[’']s\b", before)
        if poss:
            article.artist = clean_artist(poss.group(1))
            article.release_title = clean_title(q.group(1))
            return article
        # Otherwise use up to 4 words before the quote if short
        before_clean = re.sub(
            r"\b(?:new|single|song|track|album|ep|lp|shares?|drops?|releases?|unveils?|listen|to|with|the|a|an)\b",
            "",
            before,
            flags=re.IGNORECASE,
        )
        before_clean = clean_artist(before_clean)
        if 1 <= len(before_clean.split()) <= 5:
            article.artist = before_clean
            article.release_title = clean_title(q.group(1))
            return article

    return article
