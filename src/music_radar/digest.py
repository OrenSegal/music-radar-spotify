"""Taste digest: a portable summary of what the radars did and how you reacted."""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta, timezone

from .pipeline import learned_source_multipliers
from .storage import StateStore


def build_digest(store: StateStore, profile: dict, days: int = 30) -> dict:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows = [r for r in store.export_rows() if r["added_at"] >= cutoff and r["why"] != "adopted from existing playlist"]
    per_radar: dict[str, Counter] = {}
    for r in rows:
        c = per_radar.setdefault(r["radar"], Counter())
        c["added"] += 1
        c["removed_by_you"] += r["removed_by"] == "user"
        c["liked"] += bool(r["loved"])
    sources = Counter(s for r in rows for s in json.loads(r["source_ids_json"] or "[]"))
    learning = profile["learning"]
    return {
        "days": days,
        "runs": len([r for r in store.runs_since(days) if not r["radar"].startswith("__")]),
        "per_radar": {k: dict(v) for k, v in per_radar.items()},
        "top_artists": Counter(r["artist"] for r in rows if r["artist"]).most_common(10),
        "top_sources": sources.most_common(10),
        "liked": [f"{r['artist']} - {r['track_name']}" for r in rows if r["loved"]][:25],
        "removed_by_you": [f"{r['artist']} - {r['track_name']}" for r in rows if r["removed_by"] == "user"][:25],
        "learned_source_weights": learned_source_multipliers(store.source_feedback(learning["window_days"]), learning),
        "dead_sources": store.dead_sources(),
    }


def digest_markdown(d: dict) -> str:
    out = [f"# Radar digest, last {d['days']} days", "", f"{d['runs']} runs.", ""]
    for radar, c in d["per_radar"].items():
        added = c.get("added", 0)
        kept = added - c.get("removed_by_you", 0)
        out.append(f"- **{radar}**: {added} added, {kept} kept, {c.get('liked', 0)} liked")
    for title, key in (("Top artists", "top_artists"), ("Top sources", "top_sources")):
        if d[key]:
            out += ["", f"## {title}", ""] + [f"- {name} ({n})" for name, n in d[key]]
    for title, key in (("You liked", "liked"), ("You removed", "removed_by_you")):
        if d[key]:
            out += ["", f"## {title}", ""] + [f"- {x}" for x in d[key]]
    if d["learned_source_weights"]:
        out += ["", "## Learned source weights", ""] + [f"- {k}: x{v}" for k, v in sorted(d["learned_source_weights"].items())]
    if d["dead_sources"]:
        out += ["", "## Feeds returning nothing", ""] + [f"- {s}" for s in d["dead_sources"]]
    return "\n".join(out) + "\n"
