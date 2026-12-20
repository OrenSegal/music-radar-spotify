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


def _seg(lo: float, mid: float, hi: float, v: float) -> float:
    """0 -> lo, 50 -> mid, 100 -> hi, linear on each half, so 50 always means 'the defaults'."""
    t = v / 100
    return _lerp(lo, mid, t * 2) if t <= 0.5 else _lerp(mid, hi, (t - 0.5) * 2)


def dial_overrides(d: dict) -> dict:
    out: dict = {}
    slots: dict = {}
    if d.get("discovery") is not None:
        w = _seg(2.0, 0.0, -3.0, d["discovery"])
        if w:
            out["use_familiarity"] = True  # only off-center: at 50 we skip the top-artists lookup
            out["known_artist_weight"] = w
        slots["anchors"] = _seg(0.3, 0.0, 0.0, d["discovery"])
    if d.get("variety") is not None:
        out["max_source_share"] = _seg(0.6, 0.34, 0.2, d["variety"])
        out["max_group_share"] = _seg(1.0, 1.0, 0.35, d["variety"])
        out["max_per_artist"] = 2 if d["variety"] < 25 else 1
        slots["wildcards"] = _seg(0.0, 0.0, 0.3, d["variety"])
    if d.get("freshness") is not None:
        v = d["freshness"]
        if v > 50:
            out["freshness"] = {"prefer": "new", "weight": _seg(0, 0, 3.0, v)}
        elif v < 50:
            out["freshness"] = {"prefer": "old", "weight": _seg(2.0, 0, 0, v)}
        slots["deep_cuts"] = _seg(0.3, 0.0, 0.0, v)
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


def save_ban(path: Path, kind: str, value: str, until: str | None) -> None:
    data = _load(path)
    bans = [b for b in data.get("bans", []) if not (b["kind"] == kind and b["value"].lower() == value.lower())]
    data["bans"] = bans + [{"kind": kind, "value": value, "until": until}]
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def save_approval(path: Path, radar: str, approved: bool) -> None:
    data = _load(path)
    data.setdefault("radars", {}).setdefault(radar, {})["approved"] = approved
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def remove_ban(path: Path, kind: str, value: str) -> bool:
    data = _load(path)
    before = data.get("bans", [])
    data["bans"] = [b for b in before if not (b["kind"] == kind and b["value"].lower() == value.lower())]
    if len(data["bans"]) == len(before):
        return False
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return True


def profile_bans(profile: dict) -> dict[str, set[str]]:
    """Active bans kept in the profile (from the assistant), as {kind: values}."""
    from datetime import date

    out: dict[str, set[str]] = {}
    for b in profile.get("bans", []):
        if not b.get("until") or b["until"] > date.today().isoformat():
            out.setdefault(b["kind"], set()).add(b["value"])
    return out


def save_radar(path: Path, name: str, config: dict) -> None:
    """Add or replace a radar definition in the override file."""
    data = _load(path)
    data.setdefault("radars", {})[name] = config
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
