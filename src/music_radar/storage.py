"""SQLite persistence for articles, mentions, and synced Spotify tracks."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from .models import Article


class StateStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS articles (
                    url TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT DEFAULT '',
                    categories_json TEXT DEFAULT '[]',
                    published_at TEXT,
                    artist TEXT DEFAULT '',
                    release_title TEXT DEFAULT '',
                    release_kind TEXT DEFAULT 'unknown',
                    review_score REAL,
                    notable_tags_json TEXT DEFAULT '[]',
                    is_exempt INTEGER DEFAULT 0,
                    exempt_reason TEXT DEFAULT '',
                    fetched_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS playlist_syncs (
                    playlist_kind TEXT NOT NULL,
                    track_id TEXT NOT NULL,
                    artist TEXT DEFAULT '',
                    release_title TEXT DEFAULT '',
                    synced_at TEXT NOT NULL,
                    PRIMARY KEY (playlist_kind, track_id)
                );

                CREATE INDEX IF NOT EXISTS idx_articles_published
                    ON articles(published_at);
                """
            )

    def upsert_articles(self, articles: list[Article]) -> int:
        now = datetime.now(timezone.utc).isoformat()
        rows = [
            (
                a.url,
                a.source_id,
                a.source_name,
                a.title,
                a.summary,
                json.dumps(a.categories),
                a.published_at.isoformat() if a.published_at else None,
                a.artist,
                a.release_title,
                a.release_kind,
                a.review_score,
                json.dumps(a.notable_tags),
                1 if a.is_exempt else 0,
                a.exempt_reason,
                now,
            )
            for a in articles
            if a.url
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO articles (
                    url, source_id, source_name, title, summary, categories_json,
                    published_at, artist, release_title, release_kind, review_score,
                    notable_tags_json, is_exempt, exempt_reason, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    artist = excluded.artist,
                    release_title = excluded.release_title,
                    release_kind = excluded.release_kind,
                    review_score = excluded.review_score,
                    notable_tags_json = excluded.notable_tags_json,
                    is_exempt = excluded.is_exempt,
                    exempt_reason = excluded.exempt_reason,
                    fetched_at = excluded.fetched_at
                """,
                rows,
            )
        return len(rows)

    def get_articles_since(self, since: datetime, include_exempt: bool = False) -> list[Article]:
        since_iso = since.astimezone(timezone.utc).isoformat()
        query = """
            SELECT * FROM articles
            WHERE COALESCE(published_at, fetched_at) >= ?
        """
        if not include_exempt:
            query += " AND is_exempt = 0"
        query += " ORDER BY COALESCE(published_at, fetched_at) DESC"

        with self._connect() as conn:
            rows = conn.execute(query, (since_iso,)).fetchall()

        results: list[Article] = []
        for r in rows:
            pub: Optional[datetime] = None
            if r["published_at"]:
                try:
                    pub = datetime.fromisoformat(r["published_at"])
                    if pub.tzinfo is None:
                        pub = pub.replace(tzinfo=timezone.utc)
                except ValueError:
                    pub = None
            results.append(
                Article(
                    source_id=r["source_id"],
                    source_name=r["source_name"],
                    title=r["title"],
                    url=r["url"],
                    published_at=pub,
                    summary=r["summary"] or "",
                    categories=json.loads(r["categories_json"] or "[]"),
                    artist=r["artist"] or "",
                    release_title=r["release_title"] or "",
                    release_kind=r["release_kind"] or "unknown",
                    review_score=r["review_score"],
                    notable_tags=json.loads(r["notable_tags_json"] or "[]"),
                    is_exempt=bool(r["is_exempt"]),
                    exempt_reason=r["exempt_reason"] or "",
                )
            )
        return results

    def is_track_synced(self, playlist_kind: str, track_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM playlist_syncs WHERE playlist_kind = ? AND track_id = ?",
                (playlist_kind, track_id),
            ).fetchone()
        return row is not None

    def record_synced_track(self, playlist_kind: str, track_id: str, artist: str, release_title: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO playlist_syncs (playlist_kind, track_id, artist, release_title, synced_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (playlist_kind, track_id, artist, release_title, now),
            )

    def prune_old_articles(self, keep_days: int = 60) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).isoformat()
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM articles WHERE fetched_at < ?", (cutoff,))
        return cur.rowcount
