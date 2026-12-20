"""Configuration loader for feeds, filters, the Radar Profile, and environment variables."""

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
    """Secrets and file locations only. Every tuning knob lives in the Radar Profile (config/profile.json)."""

    spotify_client_id: str
    spotify_client_secret: str
    spotify_refresh_token: str
    spotify_redirect_uri: str
    db_path: Path
    feeds_path: Path
    filters_path: Path
    profile_path: Path
    profile_override_path: Optional[Path]


def load_settings(env_file: Optional[Path] = None) -> AppSettings:
    if env_file and env_file.exists():
        load_dotenv(env_file)
    else:
        load_dotenv(ROOT_DIR / ".env")

    override = os.getenv("RADAR_PROFILE_PATH", "").strip()
    return AppSettings(
        spotify_client_id=os.getenv("SPOTIFY_CLIENT_ID", "").strip(),
        spotify_client_secret=os.getenv("SPOTIFY_CLIENT_SECRET", "").strip(),
        spotify_refresh_token=os.getenv("SPOTIFY_REFRESH_TOKEN", "").strip(),
        spotify_redirect_uri=os.getenv("SPOTIFY_REDIRECT_URI", "http://127.0.0.1:8888/callback").strip(),
        db_path=Path(os.getenv("STATE_DB_PATH", str(ROOT_DIR / "data" / "music_radar.db"))),
        feeds_path=Path(os.getenv("FEEDS_CONFIG_PATH", str(ROOT_DIR / "config" / "feeds.json"))),
        filters_path=Path(os.getenv("FILTERS_CONFIG_PATH", str(ROOT_DIR / "config" / "filters.json"))),
        profile_path=Path(os.getenv("PROFILE_DEFAULTS_PATH", str(ROOT_DIR / "config" / "profile.json"))),
        # No RADAR_PROFILE_PATH: use config/my-profile.json when it exists (where the dials and assistant save).
        profile_override_path=Path(override) if override else ROOT_DIR / "config" / "my-profile.json",
    )


def load_feeds(path: Path) -> list[FeedSource]:
    data = json.loads(path.read_text(encoding="utf-8"))
    sources: list[FeedSource] = []
    for item in data.get("sources", []):
        if item.get("enabled", True) is False:
            continue
        sources.append(
            FeedSource(
                id=item["id"],
                name=item["name"],
                url=item["url"],
                kind=item.get("kind", "rss"),
                default_category=item.get("default_category", ""),
                weight=float(item.get("weight", 1.0)),
                max_items=int(item.get("max_items", 50)),
                group=item.get("group", "indie"),
            )
        )
    return sources


def load_filters(path: Path) -> FilterConfig:
    data = json.loads(path.read_text(encoding="utf-8"))
    return FilterConfig.from_dict(data)
