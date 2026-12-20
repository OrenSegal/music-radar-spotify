"""Profile-driven schedule: decide which radars are due. Standard library only, so CI can run it
before installing dependencies:  PYTHONPATH=src python -m music_radar.schedule
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def last_occurrence(schedule: dict, now: datetime) -> Optional[datetime]:
    """Most recent scheduled moment at or before now (UTC), or None if the schedule is off."""
    if not schedule or schedule.get("enabled") is False:
        return None
    tz = ZoneInfo(schedule.get("tz", "UTC"))
    days = schedule.get("days", "daily")
    allowed = set(range(7)) if days == "daily" else {DAYS.index(d.lower()[:3]) for d in days}
    local_now = now.astimezone(tz)
    for back in range(8):
        day = (local_now - timedelta(days=back)).date()
        if day.weekday() not in allowed:
            continue
        at = datetime(day.year, day.month, day.day, int(schedule.get("hour", 0)), int(schedule.get("minute", 0)), tzinfo=tz)
        if at <= local_now:
            return at.astimezone(timezone.utc)
    return None


def due_radars(profile: dict, last_runs: dict[str, datetime], now: Optional[datetime] = None) -> list[str]:
    """A radar is due when its latest slot has passed, it hasn't run since, and the slot is within the grace window.

    The grace window absorbs GitHub's late cron starts and retries a failed run on the next hourly tick.
    """
    now = now or datetime.now(timezone.utc)
    grace = timedelta(hours=profile.get("scheduler", {}).get("grace_hours", 12))
    due = []
    for name, radar in profile["radars"].items():
        occ = last_occurrence(radar.get("schedule") or {}, now)
        if occ is None or now - occ > grace:
            continue
        last = last_runs.get(name)
        if last is None or last < occ:
            due.append(name)
    return due


def effective_due(profile: dict, store) -> list[str]:
    """Scheduled slots, plus radars left empty by a failed run, minus everything while Spotify has us on cooldown."""
    last_runs = store.last_runs()
    due = due_radars(profile, last_runs)
    now = datetime.now(timezone.utc)
    refill_after = timedelta(hours=(profile.get("scheduler") or {}).get("refill_empty_hours", 12))
    refills = [n for n in profile.get("radars", {})
               # Self-healing: a radar whose playlist ended up empty (failed or rate-limited run) retries before its slot.
               if n not in due and n in last_runs and now - last_runs[n] >= refill_after and not store.active_track_ids(n)]
    due = refills + due  # refills first, so a radar of radars due in the same tick sees them filled
    from .storage import needs_approval

    waiting = [n for n in due if n in profile.get("radars", {}) and needs_approval(profile, profile["radars"][n], n, store)]
    if waiting:  # unapproved new playlists don't run on a schedule: preview them with "music-radar pick"
        print(f"Waiting for approval: {' '.join(waiting)}", file=sys.stderr)
        due = [n for n in due if n not in waiting]
    cooldown = store.cooldown_until()
    if cooldown:
        print(f"Spotify cooldown until {cooldown.isoformat()}; skipping radars: {' '.join(due) or 'none'}", file=sys.stderr)
        return []
    return due


def main(argv: Optional[list[str]] = None) -> int:
    import os
    from pathlib import Path

    from .profile import load_profile
    from .storage import StateStore

    root = Path(__file__).resolve().parents[2]
    p = argparse.ArgumentParser(description="Print radars that are due now, space-separated.")
    p.add_argument("--profile", default=os.getenv("PROFILE_DEFAULTS_PATH", str(root / "config" / "profile.json")))
    p.add_argument("--override", default=os.getenv("RADAR_PROFILE_PATH", "") or str(root / "config" / "my-profile.json"))
    p.add_argument("--db", default=os.getenv("STATE_DB_PATH", str(root / "data" / "music_radar.db")))
    args = p.parse_args(argv)
    profile = load_profile(Path(args.profile), Path(args.override) if args.override else None)
    store = StateStore(Path(args.db))
    last_runs = store.last_runs()
    due = effective_due(profile, store)
    if store.cached_tags("covers:pending", 30) and not store.cooldown_until():
        due.append("__covers__")  # run-due redraws queued covers
    occ = last_occurrence((profile.get("digest") or {}).get("schedule") or {}, datetime.now(timezone.utc))
    if occ and (last_runs.get("__digest__") is None or last_runs["__digest__"] < occ):
        due.append("__digest__")  # run-due sends it
    hours = (profile.get("radio") or {}).get("poll_every_hours") or 0
    last = last_runs.get("__radio__")
    if hours and (last is None or (datetime.now(timezone.utc) - last).total_seconds() >= hours * 3600 - 300):
        due.append("__radio__")  # run-due polls the stations; keep in step with pipeline.radio_poll_due
    print(" ".join(due))
    return 0


if __name__ == "__main__":
    sys.exit(main())
