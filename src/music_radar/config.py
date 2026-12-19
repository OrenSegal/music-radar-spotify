"""Configuration loader for feeds, filters, and environment variables."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

from .filters import FilterConfig
from .models import FeedSource

ROOT_DIR = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class AppSettings:
    spotify_client_id: str
    spotify_client_secret: str
    spotify_refresh_token: str
    spotify_redirect_uri: str
    daily_playlist_id: str
    weekly_playlist_id: str
    anticipated_playlist_id: str
    daily_playlist_name: str
    weekly_playlist_name: str
    anticipated_playlist_name: str
    db_path: Path
    feeds_path: Path
    filters_path: Path
    daily_lookback_hours: int
    weekly_lookback_days: int
    weekly_top_n: int
    anticipated_top_n: int
    anticipated_lookback_days: int
    max_daily_additions: int


def load_settings(env_file: Optional[Path] = None) -> AppSettings:
    if env_file and env_file.exists():
        load_dotenv(env_file)
    else:
        load_dotenv(ROOT_DIR / ".env")

    return AppSettings(
        spotify_client_id=os.getenv("SPOTIFY_CLIENT_ID", "").strip(),
        spotify_client_secret=os.getenv("SPOTIFY_CLIENT_SECRET", "").strip(),
        spotify_refresh_token=os.getenv("SPOTIFY_REFRESH_TOKEN", "").strip(),
        spotify_redirect_uri=os.getenv("SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8888/callback").strip(),
        daily_playlist_id=os.getenv("SPOTIFY_DAILY_PLAYLIST_ID", "").strip(),
        weekly_playlist_id=os.getenv("SPOTIFY_WEEKLY_PLAYLIST_ID", "").strip(),
        anticipated_playlist_id=os.getenv("SPOTIFY_ANTICIPATED_PLAYLIST_ID", "").strip(),
        daily_playlist_name=os.getenv("DAILY_PLAYLIST_NAME", "Daily New Releases Radar").strip(),
        weekly_playlist_name=os.getenv("WEEKLY_PLAYLIST_NAME", "Weekly Best & Most Mentioned").strip(),
        anticipated_playlist_name=os.getenv(
            "ANTICIPATED_PLAYLIST_NAME", "Friday Midnight: Top Anticipated Albums"
        ).strip(),
        db_path=Path(os.getenv("STATE_DB_PATH", str(ROOT_DIR / "data" / "music_radar.db"))),
        feeds_path=Path(os.getenv("FEEDS_CONFIG_PATH", str(ROOT_DIR / "config" / "feeds.json"))),
        filters_path=Path(os.getenv("FILTERS_CONFIG_PATH", str(ROOT_DIR / "config" / "filters.json"))),
        daily_lookback_hours=int(os.getenv("DAILY_LOOKBACK_HOURS", "36")),
        weekly_lookback_days=int(os.getenv("WEEKLY_LOOKBACK_DAYS", "7")),
        weekly_top_n=int(os.getenv("WEEKLY_TOP_N", "25")),
        anticipated_top_n=int(os.getenv("ANTICIPATED_TOP_N", "15")),
        anticipated_lookback_days=int(os.getenv("ANTICIPATED_LOOKBACK_DAYS", "10")),
        max_daily_additions=int(os.getenv("MAX_DAILY_ADDITIONS", "40")),
    )


def load_feeds(path: Path) -> list[FeedSource]:
    data = json.loads(path.read_text(encoding="utf-8"))
    sources: list[FeedSource] = []
    for item in data.get("sources", []):
        sources.append(
            FeedSource(
                id=item["id"],
                name=item["name"],
                url=item["url"],
                kind=item.get("kind", "rss"),
                default_category=item.get("default_category", ""),
                weight=float(item.get("weight", 1.0)),
                max_items=int(item.get("max_items", 50)),
            )
        )
    return sources


def load_filters(path: Path) -> FilterConfig:
    data = json.loads(path.read_text(encoding="utf-8"))
    return FilterConfig.from_dict(data)
