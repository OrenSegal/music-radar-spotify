"""Radar Profile: every tunable knob, loaded from JSON instead of hardcoded."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

# Old env vars still override the built-in radars so existing .env files keep working.
LEGACY_ENV = {
    "daily": {"lookback_hours": "DAILY_LOOKBACK_HOURS", "max_tracks": "MAX_DAILY_ADDITIONS", "name": "DAILY_PLAYLIST_NAME"},
    "weekly": {"lookback_days": "WEEKLY_LOOKBACK_DAYS", "max_tracks": "WEEKLY_TOP_N", "name": "WEEKLY_PLAYLIST_NAME"},
    "anticipated": {
        "lookback_days": "ANTICIPATED_LOOKBACK_DAYS",
        "max_tracks": "ANTICIPATED_TOP_N",
        "name": "ANTICIPATED_PLAYLIST_NAME",
    },
}
RADAR_TYPES = ("press", "albums", "playlists", "seed", "best_of", "radio", "fresh", "scene", "network")


def deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_profile(defaults_path: Path, override_path: Optional[Path] = None) -> dict[str, Any]:
    profile = json.loads(defaults_path.read_text(encoding="utf-8"))
    if override_path and override_path.exists():
        profile = deep_merge(profile, json.loads(override_path.read_text(encoding="utf-8")))
    for radar, mapping in LEGACY_ENV.items():
        if radar not in profile.get("radars", {}):
            continue
        for key, env in mapping.items():
            raw = os.getenv(env, "").strip()
            if raw:
                current = profile["radars"][radar].get(key)
                profile["radars"][radar][key] = int(raw) if isinstance(current, int) else raw
    validate_profile(profile)
    return profile


def validate_profile(profile: dict) -> None:
    radars = profile.get("radars") or {}
    if not radars:
        raise ValueError("profile has no radars")
    for name, r in radars.items():
        if r.get("type") not in RADAR_TYPES:
            raise ValueError(f"radar {name!r}: type must be one of {RADAR_TYPES}")
        mode = r.get("mode", profile.get("radar_defaults", {}).get("mode"))
        if mode not in ("append", "replace", "rolling"):
            raise ValueError(f"radar {name!r}: mode must be append, replace or rolling")
        if mode == "rolling" and not r.get("max_size"):
            raise ValueError(f"radar {name!r}: rolling mode needs max_size")
        from .dials import validate_dials

        validate_dials(name, r.get("dials") or {})
        merged = {**profile.get("radar_defaults", {}), **r}
        for key in ("max_tracks", "max_per_artist", "max_per_album", "candidate_pool", "max_release_age_days"):
            if not isinstance(merged.get(key), int) or merged[key] < 1:
                raise ValueError(f"radar {name!r}: {key} must be a positive integer")
        validate_schedule(name, r.get("schedule"))
        if r.get("removal_means", "reject") not in ("reject", "done"):
            raise ValueError(f"radar {name!r}: removal_means must be 'reject' or 'done'")
        if r["type"] == "playlists":
            if not r.get("seed_playlists"):
                raise ValueError(f"radar {name!r}: playlists radars need seed_playlists")
        elif r["type"] == "seed":
            if not r.get("seed_artists"):
                raise ValueError(f"radar {name!r}: seed radars need seed_artists")
        elif r["type"] == "best_of":
            pass
        elif not (r.get("lookback_hours") or r.get("lookback_days")):
            raise ValueError(f"radar {name!r}: set lookback_hours or lookback_days")


def validate_schedule(name: str, sched: Optional[dict]) -> None:
    """Fail at load time: a bad schedule would otherwise silently stop a radar from ever running."""
    if not sched or sched.get("enabled") is False:
        return
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZoneInfo(sched.get("tz", "UTC"))
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"radar {name!r}: unknown schedule tz {sched.get('tz')!r}") from None
    days = sched.get("days", "daily")
    valid = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    if days != "daily" and (not isinstance(days, list) or not days or any(str(d).lower()[:3] not in valid for d in days)):
        raise ValueError(f"radar {name!r}: schedule days must be 'daily' or a list like ['mon', 'fri']")
    if not (isinstance(sched.get("hour", 0), int) and 0 <= sched.get("hour", 0) <= 23):
        raise ValueError(f"radar {name!r}: schedule hour must be 0-23")
    if not (isinstance(sched.get("minute", 0), int) and 0 <= sched.get("minute", 0) <= 59):
        raise ValueError(f"radar {name!r}: schedule minute must be 0-59")


def radar_settings(profile: dict, name: str) -> dict:
    """Defaults, then what the radar's dials imply, then the radar's explicit keys."""
    from .dials import dial_overrides

    if name not in profile["radars"]:
        raise KeyError(f"unknown radar {name!r}; known: {', '.join(profile['radars'])}")
    defaults = profile.get("radar_defaults", {})
    radar = profile["radars"][name]
    from_dials = dial_overrides(radar.get("dials") or {})
    merged = {**defaults, **from_dials, **radar}
    merged["slots"] = {**defaults.get("slots", {}), **from_dials.get("slots", {}), **radar.get("slots", {})}
    return merged
