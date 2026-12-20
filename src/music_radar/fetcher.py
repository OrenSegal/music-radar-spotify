"""Fetch articles from RSS/Atom feeds and HTML fallback sources."""

from __future__ import annotations

import logging
import html
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from time import mktime
from typing import Optional
from urllib.parse import urljoin

import feedparser
import requests
from bs4 import BeautifulSoup

from .models import Article, FeedSource

logger = logging.getLogger(__name__)

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; MusicRadarSpotify/0.2)"
    ),
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/html;q=0.9, */*;q=0.8",
}

_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(raw: str) -> str:
    if not raw:
        return ""
    text = html.unescape(_TAG_RE.sub(" ", raw))  # some feeds double-encode (&amp;amp;)
    return re.sub(r"\s+", " ", text).strip()


def _parse_struct_time(entry: dict) -> Optional[datetime]:
    for field in ("published_parsed", "updated_parsed", "created_parsed"):
        st = entry.get(field)
        if st:
            try:
                return datetime.fromtimestamp(mktime(st), tz=timezone.utc)
            except (OverflowError, ValueError, OSError):
                continue
    return None


def fetch_rss(source: FeedSource, session: requests.Session, timeout: int = 15) -> list[Article]:
    resp = session.get(source.url, timeout=timeout)
    resp.raise_for_status()
    parsed = feedparser.parse(resp.content)

    articles: list[Article] = []
    for entry in parsed.entries[: source.max_items]:
        title = _strip_html(entry.get("title", ""))
        link = (entry.get("link") or "").strip()
        if not title or not link:
            continue

        summary = _strip_html(entry.get("summary") or entry.get("description") or "")
        categories = [source.default_category] if source.default_category else []
        for tag in entry.get("tags", []) or []:
            term = tag.get("term") or ""
            if term:
                categories.append(term.strip())

        articles.append(
            Article(
                source_id=source.id,
                source_name=source.name,
                title=title,
                url=link,
                published_at=_parse_struct_time(entry),
                summary=summary[:1000],
                categories=categories,
            )
        )
    return articles


def fetch_bandcamp_daily(source: FeedSource, session: requests.Session, timeout: int = 15) -> list[Article]:
    """Parse Bandcamp Daily's Album of the Day HTML listing."""
    resp = session.get(source.url, timeout=timeout)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    articles: list[Article] = []
    seen_urls: set[str] = set()
    for a_tag in soup.select("a.title, .list-article a.title, article a"):
        href = (a_tag.get("href") or "").strip()
        title = _strip_html(a_tag.get_text(" ", strip=True))
        if not href or not title or len(title) < 6:
            continue
        full_url = urljoin(source.url, href)
        if "/album-of-the-day/" not in full_url or full_url in seen_urls:
            continue
        seen_urls.add(full_url)

        articles.append(
            Article(
                source_id=source.id,
                source_name=source.name,
                title=title,
                url=full_url,
                published_at=datetime.now(timezone.utc),
                summary="",
                categories=[source.default_category] if source.default_category else ["Album of the Day"],
            )
        )
        if len(articles) >= source.max_items:
            break
    return articles


def fetch_kexp_read(source: FeedSource, session: requests.Session, timeout: int = 15) -> list[Article]:
    """Parse KEXP's editorial /read/ page for new music articles and reviews."""
    resp = session.get(source.url, timeout=timeout)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    articles: list[Article] = []
    seen_urls: set[str] = set()
    for a_tag in soup.select("a[href*='/read/']"):
        href = (a_tag.get("href") or "").strip()
        title = _strip_html(a_tag.get_text(" ", strip=True))
        if not href or not title or len(title) < 10:
            continue
        full_url = urljoin(source.url, href)
        # Skip index/category links, keep actual article slugs (e.g. /read/2026/12/...)
        if full_url in seen_urls or not re.search(r"/read/\d{4}/", full_url):
            continue
        seen_urls.add(full_url)

        articles.append(
            Article(
                source_id=source.id,
                source_name=source.name,
                title=title,
                url=full_url,
                published_at=datetime.now(timezone.utc),
                summary="",
                categories=[source.default_category] if source.default_category else ["music"],
            )
        )
        if len(articles) >= source.max_items:
            break
    return articles


def fetch_source(
    source: FeedSource, session: Optional[requests.Session] = None, timeout: int = 15, user_agent: Optional[str] = None
) -> list[Article]:
    own_session = session is None
    sess = session or requests.Session()
    sess.headers.update(_DEFAULT_HEADERS)
    if user_agent:
        sess.headers["User-Agent"] = user_agent
    try:
        if source.kind == "rss":
            return fetch_rss(source, sess, timeout=timeout)
        if source.kind == "html_bandcamp":
            return fetch_bandcamp_daily(source, sess, timeout=timeout)
        if source.kind == "html_kexp":
            return fetch_kexp_read(source, sess, timeout=timeout)
        logger.warning("Unknown source kind %s for %s", source.kind, source.id)
        return []
    except Exception as exc:
        logger.warning("Failed to fetch %s (%s): %s", source.id, source.url, exc)
        return []
    finally:
        if own_session:
            sess.close()


def fetch_all_sources(
    sources: list[FeedSource],
    timeout: int = 15,
    max_workers: int = 6,
    user_agent: Optional[str] = None,
) -> list[Article]:
    """Fetch all configured feeds concurrently (each worker uses its own Session for thread safety)."""
    if not sources:
        return []
    workers = max(1, min(max_workers, len(sources)))
    all_articles: list[Article] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {pool.submit(fetch_source, src, None, timeout, user_agent): src for src in sources}
        for future in as_completed(future_map):
            src = future_map[future]
            try:
                items = future.result()
            except Exception as exc:
                logger.warning("Worker error for %s: %s", src.id, exc)
                items = []
            logger.info("Fetched %d items from %s (%s)", len(items), src.name, src.id)
            all_articles.extend(items)
    return all_articles
