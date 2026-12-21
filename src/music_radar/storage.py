"""SQLite persistence for articles, mentions, and synced Spotify tracks."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Optional

from .models import Article


def _ban_key(kind: str, value: str) -> str:
    return value.strip().lower() if kind == "artist" else value.strip()  # Spotify ids are case-sensitive


logger = logging.getLogger(__name__)

# (name, GitHub repository id) for databases written before they recorded an owner: only this repository's
# file was ever handed out, through the template. The id still matches after a rename.
UNSTAMPED_OWNER = ("OrenSegal/music-radar-spotify", "1503850990")


@lru_cache(maxsize=1)
def origin_repo() -> str:
    """owner/name of this checkout's origin remote. gh's own default can point at an upstream (even a deleted one)."""
    try:
        url = subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True, text=True,
                             cwd=Path(__file__).resolve().parents[2]).stdout.strip()
    except OSError:  # git isn't installed
        return ""
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", url)
    return m.group(1) if m else ""


def current_owner() -> tuple[str, str]:
    """(owner/name, repository id) this checkout belongs to. GitHub Actions sets both; elsewhere the id is unknown."""
    repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    return (repo, os.getenv("GITHUB_REPOSITORY_ID", "").strip()) if repo else (origin_repo(), "")


def resolve_playlist_id(radar: dict, name: str, store: StateStore) -> str:
    """Profile id, then the radar's env var, then the RADAR_PLAYLIST_IDS JSON map, then the id we created earlier."""
    try:
        id_map = json.loads(os.getenv("RADAR_PLAYLIST_IDS", "") or "{}")
    except ValueError:
        logger.warning("RADAR_PLAYLIST_IDS is not valid JSON; ignoring it")
        id_map = {}
    return (
        radar.get("playlist_id")
        or os.getenv(radar.get("playlist_env", ""), "").strip()
        or str(id_map.get(name, "")).strip()
        or store.get_playlist_id(name)
    )


def needs_approval(profile: dict, radar: dict, name: str, store: "StateStore") -> bool:
    """A radar with no playlist yet creates one only once approved (profile approval.new_playlists, default on)."""
    if not (profile.get("approval") or {}).get("new_playlists", True) or radar.get("approved"):
        return False
    return not resolve_playlist_id(radar, name, store)


class StateStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._set_aside_foreign_state()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)  # waits for a lock instead of failing at once
        conn.row_factory = sqlite3.Row
        return conn

    def _tables(self, conn: sqlite3.Connection) -> set[str]:
        return {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}

    def _set_aside_foreign_state(self) -> None:
        """A template copy starts with the original's database. Its playlist ids, history and bans aren't ours to use,
        so move the file out of the way and start fresh."""
        if not self.db_path.exists():
            return
        with closing(self._connect()) as conn:
            tables = self._tables(conn)
            if not tables:
                return
            repo, repo_id = conn.execute("SELECT repo, repo_id FROM state_owner").fetchone() if "state_owner" in tables else UNSTAMPED_OWNER
        name, current_id = current_owner()
        if not repo or repo.lower() == name.lower() or (repo_id and repo_id == current_id):
            return
        if not name:  # can't tell whose checkout this is: stop rather than guess
            raise RuntimeError(f"{self.db_path} was written by {repo}, and this checkout has no GitHub remote to compare it with. "
                               "Set GITHUB_REPOSITORY=owner/name, or delete the file to start fresh.")
        aside = self.db_path.with_name(f"{self.db_path.stem}.{repo.replace('/', '-')}{self.db_path.suffix}")
        self.db_path.replace(aside)
        logger.warning("State in %s was written by %s, not %s; moved it to %s and starting fresh",
                       self.db_path, repo, name, aside.name)

    def _init_db(self) -> None:
        with self._connect() as conn:
            if not self._tables(conn):  # only a new file is stamped, so opening existing state never changes it
                conn.execute("CREATE TABLE IF NOT EXISTS state_owner AS SELECT ? AS repo, ? AS repo_id", current_owner())
            # WAL lets readers (doctor, ui, backups) work during a run. Opt-in (the server sets it): it rewrites the
            # file header, which would dirty the copy git tracks for the Actions fallback.
            if os.getenv("SQLITE_WAL") == "1":
                conn.execute("PRAGMA journal_mode=WAL")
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

                -- Ledger of every track a radar wrote, and who took it out again.
                -- removed_by = 'user' is the implicit rejection signal used for learning.
                CREATE TABLE IF NOT EXISTS radar_tracks (
                    radar TEXT NOT NULL,
                    track_id TEXT NOT NULL,
                    track_uri TEXT DEFAULT '',
                    track_name TEXT DEFAULT '',
                    artist TEXT DEFAULT '',
                    album_id TEXT DEFAULT '',
                    source_ids_json TEXT DEFAULT '[]',
                    why TEXT DEFAULT '',
                    score REAL,
                    added_at TEXT NOT NULL,
                    removed_at TEXT,
                    removed_by TEXT,
                    loved INTEGER DEFAULT 0,
                    PRIMARY KEY (radar, track_id)
                );

                CREATE TABLE IF NOT EXISTS radar_runs (
                    radar TEXT NOT NULL,
                    ran_at TEXT NOT NULL,
                    added INTEGER DEFAULT 0,
                    removed INTEGER DEFAULT 0,
                    user_removed INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS artist_tags (
                    artist TEXT PRIMARY KEY,
                    tags_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS source_health (
                    source_id TEXT NOT NULL,
                    ran_at TEXT NOT NULL,
                    items INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS radar_playlists (
                    radar TEXT PRIMARY KEY,
                    playlist_id TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS radio_plays (
                    station TEXT NOT NULL,
                    artist TEXT NOT NULL,
                    title TEXT NOT NULL,
                    album TEXT DEFAULT '',
                    release_date TEXT DEFAULT '',
                    played_at TEXT NOT NULL,
                    PRIMARY KEY (station, artist, title, played_at)
                );

                CREATE TABLE IF NOT EXISTS bans (
                    kind TEXT NOT NULL,
                    value TEXT NOT NULL,
                    until TEXT,
                    reason TEXT DEFAULT '',
                    PRIMARY KEY (kind, value)
                );
                """
            )
            # Forward-only migrations for databases created by older versions.
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(radar_tracks)")}
            if "loved" not in cols:
                conn.execute("ALTER TABLE radar_tracks ADD COLUMN loved INTEGER DEFAULT 0")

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

    # ---- radar ledger -------------------------------------------------

    def has_history(self, radar: str) -> bool:
        with self._connect() as conn:
            return conn.execute("SELECT 1 FROM radar_tracks WHERE radar = ? LIMIT 1", (radar,)).fetchone() is not None

    def active_track_ids(self, radar: str) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT track_id FROM radar_tracks WHERE radar = ? AND removed_at IS NULL", (radar,)
            ).fetchall()
        return {r["track_id"] for r in rows}

    def ever_added_ids(self, radar: str) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT track_id FROM radar_tracks WHERE radar = ?", (radar,)).fetchall()
            legacy = conn.execute("SELECT track_id FROM playlist_syncs WHERE playlist_kind = ?", (radar,)).fetchall()
        return {r["track_id"] for r in rows} | {r["track_id"] for r in legacy}

    def record_added(self, radar: str, rows: list[dict]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO radar_tracks (radar, track_id, track_uri, track_name, artist, album_id,
                                          source_ids_json, why, score, added_at, removed_at, removed_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)
                ON CONFLICT(radar, track_id) DO UPDATE SET
                    track_uri = excluded.track_uri, track_name = excluded.track_name, artist = excluded.artist,
                    album_id = excluded.album_id, source_ids_json = excluded.source_ids_json, why = excluded.why,
                    score = excluded.score, added_at = excluded.added_at, removed_at = NULL, removed_by = NULL
                """,
                [
                    (
                        radar, r["track_id"], r.get("track_uri", ""), r.get("track_name", ""), r.get("artist", ""),
                        r.get("album_id", ""), json.dumps(r.get("source_ids", [])), r.get("why", ""),
                        r.get("score"), now,
                    )
                    for r in rows
                ],
            )

    def mark_removed(self, radar: str, track_ids: set[str], by: str) -> None:
        if not track_ids:
            return
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.executemany(
                "UPDATE radar_tracks SET removed_at = ?, removed_by = ? WHERE radar = ? AND track_id = ? AND removed_at IS NULL",
                [(now, by, radar, tid) for tid in track_ids],
            )

    def reconcile(self, radar: str, current_ids: set[str], mass_removal_ratio: float = 0.8, by: str = "user") -> set[str]:
        """Tracks we added that are gone from the playlist were removed by the user.

        If nearly everything is gone the playlist was cleared or swapped, which says nothing about
        taste, so those are logged as 'reset' and don't count as rejections.
        """
        active = self.active_track_ids(radar)
        gone = active - current_ids
        mass = len(active) >= 5 and len(gone) / len(active) >= mass_removal_ratio
        self.mark_removed(radar, gone, by="reset" if mass else by)
        return set() if mass or by != "user" else gone

    def rejected_track_ids(self, days: int) -> set[str]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT track_id FROM radar_tracks WHERE removed_by = 'user' AND loved = 0 AND removed_at >= ?", (cutoff,)
            ).fetchall()
        return {r["track_id"] for r in rows}

    def get_playlist_id(self, radar: str) -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT playlist_id FROM radar_playlists WHERE radar = ?", (radar,)).fetchone()
        return row["playlist_id"] if row else ""

    def set_playlist_id(self, radar: str, playlist_id: str) -> None:
        with self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO radar_playlists (radar, playlist_id) VALUES (?, ?)", (radar, playlist_id))

    def recent(self, radar: str, days: int) -> tuple[set[str], set[str]]:
        """(track_ids, artists) this radar added within the window."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT track_id, artist FROM radar_tracks WHERE radar = ? AND added_at >= ?", (radar, cutoff)
            ).fetchall()
        return {r["track_id"] for r in rows}, {r["artist"].lower() for r in rows if r["artist"]}

    def user_rejected_artists(self, days: int) -> set[str]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT artist FROM radar_tracks WHERE removed_by = 'user' AND loved = 0 AND removed_at >= ?", (cutoff,)
            ).fetchall()
        return {r["artist"].lower() for r in rows if r["artist"]}

    def source_feedback(self, days: int) -> dict[str, tuple[int, int, int]]:
        """source_id -> (kept, rejected, loved) over tracks added within the window. Resets don't count."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT source_ids_json, removed_by, loved FROM radar_tracks "
                "WHERE added_at >= ? AND COALESCE(removed_by, '') != 'reset'",
                (cutoff,),
            ).fetchall()
        out: dict[str, list[int]] = {}
        for r in rows:
            for sid in json.loads(r["source_ids_json"] or "[]"):
                c = out.setdefault(sid, [0, 0, 0])
                # Liked then removed = done listening, not a rejection.
                c[1 if r["removed_by"] == "user" and not r["loved"] else 0] += 1
                c[2] += 1 if r["loved"] else 0
        return {k: (v[0], v[1], v[2]) for k, v in out.items()}

    def recent_ledger(self, days: int) -> list[dict]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT radar, track_id, track_uri, loved FROM radar_tracks WHERE added_at >= ? AND track_uri != ''",
                (cutoff,),
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_loved(self, track_ids: set[str]) -> None:
        if not track_ids:
            return
        with self._connect() as conn:
            conn.executemany("UPDATE radar_tracks SET loved = 1 WHERE track_id = ?", [(t,) for t in track_ids])

    def loved_rows(self, days: int, radars: Optional[list[str]] = None) -> list[dict]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM radar_tracks WHERE loved = 1 AND added_at >= ? AND track_uri != ''", (cutoff,)
            ).fetchall()]
        return [r for r in rows if not radars or r["radar"] in radars]

    def loved_artists(self, days: int) -> set[str]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT artist FROM radar_tracks WHERE loved = 1 AND added_at >= ?", (cutoff,)
            ).fetchall()
        return {r["artist"].lower() for r in rows if r["artist"]}

    # ---- runs, tags, feed health -------------------------------------

    def record_run(self, radar: str, added: int, removed: int, user_removed: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO radar_runs (radar, ran_at, added, removed, user_removed) VALUES (?, ?, ?, ?, ?)",
                (radar, datetime.now(timezone.utc).isoformat(), added, removed, user_removed),
            )

    def last_runs(self) -> dict[str, datetime]:
        with self._connect() as conn:
            rows = conn.execute("SELECT radar, MAX(ran_at) AS last FROM radar_runs GROUP BY radar").fetchall()
        return {r["radar"]: datetime.fromisoformat(r["last"]) for r in rows}

    def runs_since(self, days: int) -> list[dict]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM radar_runs WHERE ran_at >= ? ORDER BY ran_at", (cutoff,)
            ).fetchall()]

    # artist_tags doubles as a small key -> list cache ("mbid:<name>", "similar:<mbid>") for other lookups.
    def cached_tags(self, artist: str, max_age_days: int) -> Optional[list[str]]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT tags_json FROM artist_tags WHERE artist = ? AND fetched_at >= ?", (artist, cutoff)
            ).fetchone()
        return json.loads(row["tags_json"]) if row else None

    def cache_tags(self, artist: str, tags: list[str]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO artist_tags (artist, tags_json, fetched_at) VALUES (?, ?, ?)",
                (artist, json.dumps(tags), datetime.now(timezone.utc).isoformat()),
            )

    # ---- Spotify cooldown after a rate limit ----------------------------------

    def set_cooldown(self, seconds: float) -> str:
        until = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()
        self.cache_tags("spotify:cooldown", [until])
        return until

    def cooldown_until(self) -> Optional[datetime]:
        hit = self.cached_tags("spotify:cooldown", 3)
        until = datetime.fromisoformat(hit[0]) if hit else None
        return until if until and until > datetime.now(timezone.utc) else None

    # ---- radio plays -------------------------------------------------------

    def record_plays(self, plays: list) -> int:
        with self._connect() as conn:
            before = conn.total_changes
            conn.executemany(
                "INSERT OR IGNORE INTO radio_plays (station, artist, title, album, release_date, played_at) VALUES (?, ?, ?, ?, ?, ?)",
                [(p.station, p.artist, p.title, p.album, p.release_date, p.played_at.isoformat()) for p in plays],
            )
            return conn.total_changes - before

    def plays_since(self, days: float, stations: Optional[list[str]] = None) -> list[dict]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM radio_plays WHERE played_at >= ?", (cutoff,)).fetchall()]
        return [r for r in rows if not stations or r["station"] in stations]

    def prune_plays(self, keep_days: int = 60) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).isoformat()
        with self._connect() as conn:
            conn.execute("DELETE FROM radio_plays WHERE played_at < ?", (cutoff,))

    def record_source_health(self, counts: dict[str, int]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.executemany(
                "INSERT INTO source_health (source_id, ran_at, items) VALUES (?, ?, ?)",
                [(sid, now, n) for sid, n in counts.items()],
            )
            conn.execute("DELETE FROM source_health WHERE ran_at < ?", ((datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),))

    def dead_sources(self, last_n: int = 3) -> list[str]:
        """Sources that returned zero items in each of their last N scans."""
        with self._connect() as conn:
            rows = conn.execute("SELECT source_id, items FROM source_health ORDER BY ran_at DESC").fetchall()
        recent: dict[str, list[int]] = {}
        for r in rows:
            lst = recent.setdefault(r["source_id"], [])
            if len(lst) < last_n:
                lst.append(r["items"])
        return sorted(s for s, v in recent.items() if len(v) == last_n and not any(v))

    def export_rows(self, radar: Optional[str] = None) -> list[dict]:
        q, args = "SELECT * FROM radar_tracks", ()
        if radar:
            q, args = q + " WHERE radar = ?", (radar,)
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(q + " ORDER BY added_at DESC", args).fetchall()]

    # ---- bans ---------------------------------------------------------

    def add_ban(self, kind: str, value: str, days: Optional[int], reason: str = "") -> None:
        until = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat() if days else None
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO bans (kind, value, until, reason) VALUES (?, ?, ?, ?)",
                (kind, _ban_key(kind, value), until, reason),
            )

    def remove_ban(self, kind: str, value: str) -> bool:
        with self._connect() as conn:
            return conn.execute("DELETE FROM bans WHERE kind = ? AND value = ?", (kind, _ban_key(kind, value))).rowcount > 0

    def active_bans(self) -> dict[str, set[str]]:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            rows = conn.execute("SELECT kind, value FROM bans WHERE until IS NULL OR until > ?", (now,)).fetchall()
        out: dict[str, set[str]] = {}
        for r in rows:
            out.setdefault(r["kind"], set()).add(r["value"])
        return out

    def list_bans(self) -> list[dict]:
        with self._connect() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM bans ORDER BY kind, value").fetchall()]
