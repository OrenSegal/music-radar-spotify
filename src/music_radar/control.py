"""Operations shared by the MCP server and the slider page. Each returns plain JSON-able data."""

from __future__ import annotations

import subprocess
from datetime import datetime, timedelta, timezone
from typing import Optional

from .config import ROOT_DIR, AppSettings, load_feeds, load_settings
from .dials import DIALS, dial_overrides, remove_ban, save_ban, save_dials, save_radar, save_approval
from .digest import build_digest, digest_markdown
from .pipeline import resolve_playlist_id, run_radar, needs_approval
from .profile import load_profile, radar_settings, validate_profile
from .storage import StateStore


class Radar:
    def __init__(self, settings: Optional[AppSettings] = None):
        self.settings = settings or load_settings()

    @property
    def profile(self) -> dict:  # re-read every call so edits from any surface show up at once
        return load_profile(self.settings.profile_path, self.settings.profile_override_path)

    @property
    def store(self) -> StateStore:
        return StateStore(self.settings.db_path)

    @property
    def override_path(self):
        return self.settings.profile_override_path

    def radars(self) -> dict:
        prof, store = self.profile, self.store
        last = store.last_runs()
        out = {}
        for n in prof["radars"]:
            r = radar_settings(prof, n)
            pid = resolve_playlist_id(r, n, store)
            out[n] = {
                "name": r["name"], "type": r["type"], "mode": r["mode"], "max_tracks": r["max_tracks"],
                "dials": {k: (r.get("dials") or {}).get(k, 50) for k in DIALS},
                "lanes": r.get("source_groups") or "all",
                "playlist": f"https://open.spotify.com/playlist/{pid}" if pid else None,
                "last_run": last[n].isoformat() if n in last else None,
                "awaiting_approval": needs_approval(prof, r, n, store),
                "approved": bool(r.get("approved")),
            }
        return out

    def lanes(self) -> list[str]:
        return sorted({f.group for f in load_feeds(self.settings.feeds_path)})

    def set_dials(self, radar: str, **values) -> dict:
        if radar not in self.profile["radars"]:
            raise KeyError(f"unknown radar {radar!r}")
        dials = save_dials(self.override_path, radar, values)
        return {"radar": radar, "dials": dials, "means": dial_overrides(dials), "saved_to": str(self.override_path)}

    def paths(self) -> dict:
        return {k: v for k, v in self.profile.get("paths", {}).items() if not k.startswith("_")}

    def create_radar(self, name: str, title: str = "", lanes: Optional[list[str]] = None, seed_artists: Optional[list[str]] = None,
                     seed_playlists: Optional[list[str]] = None, max_tracks: int = 20, weekday: str = "fri", hour: int = 9,
                     tz: str = "UTC", path: Optional[str] = None, kind: str = "scene") -> dict:
        """kind with a path: scene (all its signals blended), press (outlets in its lanes), radio (its stations) or fresh (its tags)."""
        if path:
            p = self.paths().get(path)
            if not p:
                raise ValueError(f"unknown path {path!r}; available: {sorted(self.paths())}")
            if kind not in ("press", "radio", "fresh", "scene"):
                raise ValueError("kind must be scene, press, radio or fresh")
            lanes = lanes or p.get("lanes") or None
            title = title or (p["title"] if kind in ("press", "scene") else f"{p['title']} ({kind})")
        title = title or name.replace("_", " ").title()
        if not name.replace("_", "").isalnum():
            raise ValueError("name must be letters, digits and underscores")
        if name in self.profile["radars"]:
            raise ValueError(f"radar {name!r} already exists; pick another name or change its dials")
        unknown = set(lanes or []) - set(self.lanes())
        if unknown:
            raise ValueError(f"unknown lanes {sorted(unknown)}; available: {self.lanes()}")
        cfg: dict = {"name": title, "max_tracks": max_tracks, "schedule": {"tz": tz, "days": [weekday], "hour": hour}}
        if seed_playlists:
            cfg |= {"type": "playlists", "seed_playlists": [{"id": p, "label": p} for p in seed_playlists]}
        elif seed_artists:
            cfg |= {"type": "seed", "seed_artists": seed_artists, "lookback_days": 14}
        elif path and kind == "radio":
            cfg |= {"type": "radio", "lookback_days": 7, "max_release_age_days": 120}
        elif path and kind == "scene":
            cfg |= {"type": "scene", "lookback_days": 7, "max_release_age_days": 90, "tags": self.paths()[path]["tags"]}
        elif path and kind == "fresh":
            cfg |= {"type": "fresh", "lookback_days": 7, "tags": self.paths()[path]["tags"]}
        else:
            cfg |= {"type": "press", "lookback_days": 7}
        if lanes and cfg["type"] in ("press", "scene"):
            cfg["source_groups"] = lanes
        if path:
            cfg["stations"] = self.paths()[path].get("stations", [])  # polled on scans; on-air bonus everywhere
        trial = self.profile
        trial["radars"][name] = cfg
        validate_profile(trial)  # refuse to save something the scheduler would choke on
        save_radar(self.override_path, name, cfg)
        return {"created": name, "config": cfg, "saved_to": str(self.override_path)}

    def preview(self, radar: str, limit: int = 15, refresh: bool = True) -> dict:
        res = run_radar(self.settings, self.profile, radar, dry_run=True, refresh_feeds=refresh)
        key = "selected" if "selected" in res else "candidates"
        return {"radar": radar, "mode": res["mode"], "tracks": res.get(key, [])[:limit],
                "would_add": len(res.get("diff", {}).get("add", [])), "would_remove": res.get("diff", {}).get("remove_count", 0)}

    def run(self, radar: str) -> dict:
        if self.profile.get("control", {}).get("run_via") == "github":
            # One writer: the scheduled workflow owns the ledger and playlist ids, so ask it to run instead.
            subprocess.run(["gh", "workflow", "run", "radar.yml", "-f", f"radar={radar}"], check=True, cwd=ROOT_DIR,
                           capture_output=True, text=True, timeout=60)
            return {"radar": radar, "mode": "dispatched", "note": "GitHub Actions is updating the playlist; it takes a minute or two."}
        res = run_radar(self.settings, self.profile, radar)
        return {"radar": radar, "mode": res["mode"], "playlist_id": res.get("playlist_id"),
                "added": [f"{a['artist']} - {a['track']}" for a in res.get("diff", {}).get("add", [])],
                "removed": res.get("diff", {}).get("remove_count", 0)}

    def why(self, query: str, limit: int = 10) -> list[dict]:
        q = query.lower().strip()
        rows = [r for r in self.store.export_rows() if q in (r["artist"] or "").lower() or q in (r["track_name"] or "").lower()]
        return [{"radar": r["radar"], "artist": r["artist"], "track": r["track_name"], "why": r["why"], "added": r["added_at"][:10],
                 "status": "liked" if r["loved"] else (f"removed by {r['removed_by']}" if r["removed_by"] else "on playlist")}
                for r in rows[:limit]]

    def approve(self, radar: str, approved: bool = True) -> str:
        """Let a radar create its Spotify playlist on its next run (or stop a not-yet-created one from being made)."""
        if radar not in self.profile["radars"]:
            raise KeyError(f"unknown radar {radar!r}")
        save_approval(self.override_path, radar, approved)
        self.profile["radars"][radar]["approved"] = approved
        verb = "approved" if approved else "unapproved"
        return f"{verb} {radar}; commit config/my-profile.json for scheduled runs"

    def ban(self, kind: str, value: str, days: Optional[int] = None) -> str:
        # Kept in my-profile.json, not the local DB, so scheduled runs see it once the file is committed.
        until = (datetime.now(timezone.utc) + timedelta(days=days)).date().isoformat() if days else None
        save_ban(self.override_path, kind, value, until)
        return f"banned {kind} {value}" + (f" until {until}" if until else "") + "; commit config/my-profile.json for scheduled runs"

    def unban(self, kind: str, value: str) -> bool:
        return remove_ban(self.override_path, kind, value) or self.store.remove_ban(kind, value)

    def taste_profile(self, days: int = 90) -> dict:
        """What the ledger says about taste: for an assistant to reason over and suggest dial or path changes."""
        from collections import Counter

        import json
        from datetime import datetime, timedelta, timezone

        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        rows = [r for r in self.store.export_rows() if (r.get("added_at") or "") >= cutoff]
        liked = Counter(r["artist"] for r in rows if r.get("loved"))
        removed = Counter(r["artist"] for r in rows if r.get("removed_by") == "user")
        by_source = Counter()
        for r in rows:
            for s in json.loads(r.get("source_ids_json") or "[]"):
                if s:
                    by_source[(s, "liked" if r.get("loved") else "removed" if r.get("removed_by") == "user" else "kept")] += 1
        prof = self.profile
        return {
            "days": days, "tracks_added": len(rows),
            "liked_artists": liked.most_common(15), "removed_artists": removed.most_common(15),
            "outcomes_by_source": [{"source": s, "outcome": o, "n": n} for (s, o), n in by_source.most_common(30)],
            "radars": self.radars(), "paths": sorted(self.paths()),
            "signals": prof.get("signals", {}), "stations": prof.get("radio", {}).get("stations", []),
        }

    def digest(self, days: int = 7) -> str:
        return digest_markdown(build_digest(self.store, self.profile, days))
