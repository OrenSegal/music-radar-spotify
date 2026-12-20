"""Three dials (0-100) that stand in for a dozen profile knobs.

discovery: 0 = artists you already play, 100 = names you don't know
variety:   0 = focused on the top consensus picks, 100 = spread across outlets and genres
freshness: 0 = older cuts and back catalog, 50 = neutral, 100 = only what just came out

Explicit keys in a radar's config still win over what a dial implies, so power users lose nothing.
"""

from __future__ import annotations

import json
from pathlib import Path

DIALS = ("discovery", "variety", "freshness")


def _lerp(a: float, b: float, t: float) -> float:
    return round(a + (b - a) * t, 2)


def dial_overrides(d: dict) -> dict:
    out: dict = {}
    slots: dict = {}
    if d.get("discovery") is not None:
        t = d["discovery"] / 100
        out["use_familiarity"] = True
        out["known_artist_weight"] = _lerp(2.0, -3.0, t)
        slots["anchors"] = _lerp(0.3, 0.0, t)
    if d.get("variety") is not None:
        t = d["variety"] / 100
        out["max_source_share"] = _lerp(0.6, 0.2, t)
        out["max_group_share"] = _lerp(1.0, 0.35, t)
        out["max_per_artist"] = 2 if t < 0.5 else 1
        slots["wildcards"] = _lerp(0.0, 0.3, t)
    if d.get("freshness") is not None:
        t = d["freshness"] / 100
        if t >= 0.5:
            out["freshness"] = {"prefer": "new", "weight": _lerp(0.0, 3.0, (t - 0.5) * 2)}
            slots["deep_cuts"] = 0.0
        else:
            out["freshness"] = {"prefer": "old", "weight": _lerp(0.0, 2.0, (0.5 - t) * 2)}
            slots["deep_cuts"] = _lerp(0.0, 0.3, (0.5 - t) * 2)
    if slots:
        out["slots"] = slots
    return out


def validate_dials(name: str, d: dict) -> None:
    for k, v in d.items():
        if k not in DIALS:
            raise ValueError(f"radar {name!r}: unknown dial {k!r}; dials are {', '.join(DIALS)}")
        if not isinstance(v, (int, float)) or not 0 <= v <= 100:
            raise ValueError(f"radar {name!r}: dial {k} must be 0-100")


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def save_dials(path: Path, radar: str, values: dict) -> dict:
    """Write dials for one radar into the user's override file, keeping everything else in it."""
    values = {k: int(round(v)) for k, v in values.items() if v is not None}
    validate_dials(radar, values)
    data = _load(path)
    entry = data.setdefault("radars", {}).setdefault(radar, {})
    entry["dials"] = {**entry.get("dials", {}), **values}
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return entry["dials"]


def save_radar(path: Path, name: str, config: dict) -> None:
    """Add or replace a radar definition in the override file."""
    data = _load(path)
    data.setdefault("radars", {})[name] = config
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
