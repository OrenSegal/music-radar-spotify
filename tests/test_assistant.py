"""Dials, the control layer, the MCP server and the slider page."""

from __future__ import annotations

import asyncio
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from music_radar.config import ROOT_DIR, AppSettings
from music_radar.control import Radar
from music_radar.dials import dial_overrides
from music_radar.profile import load_profile, radar_settings


@pytest.fixture
def ctl(tmp_path: Path, monkeypatch):
    for v in ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REFRESH_TOKEN", "WEEKLY_TOP_N"):
        monkeypatch.delenv(v, raising=False)
    s = AppSettings("", "", "", "", tmp_path / "s.db", ROOT_DIR / "config" / "feeds.json", ROOT_DIR / "config" / "filters.json",
                    ROOT_DIR / "config" / "profile.json", tmp_path / "my-profile.json")
    return Radar(s)


def test_dials_map_to_knobs_and_explicit_keys_win():
    wide = dial_overrides({"discovery": 100, "variety": 100, "freshness": 0})
    assert wide["known_artist_weight"] == -3.0 and wide["max_source_share"] == 0.2
    assert wide["slots"]["deep_cuts"] == 0.3 and wide["freshness"]["prefer"] == "old"
    assert dial_overrides({"freshness": 100})["freshness"] == {"prefer": "new", "weight": 3.0}
    prof = load_profile(ROOT_DIR / "config" / "profile.json")
    prof["radars"]["weekly"]["dials"] = {"variety": 100}
    prof["radars"]["weekly"]["max_per_artist"] = 3
    r = radar_settings(prof, "weekly")
    assert r["max_source_share"] == 0.2 and r["max_per_artist"] == 3 and r["slots"]["wildcards"] == 0.3


def test_control_set_dials_and_create_radar(ctl):
    out = ctl.set_dials("weekly", discovery=80)
    assert out["dials"] == {"discovery": 80}
    assert ctl.radars()["weekly"]["dials"] == {"discovery": 80, "variety": 50, "freshness": 50}
    with pytest.raises(ValueError):
        ctl.set_dials("weekly", variety=150)
    with pytest.raises(ValueError):
        ctl.create_radar("jazz", "Jazz", lanes=["not-a-lane"])
    ctl.create_radar("jazz_now", "Jazz Now", lanes=["jazz"], weekday="sat")
    saved = json.loads(ctl.override_path.read_text())
    assert saved["radars"]["jazz_now"]["source_groups"] == ["jazz"] and saved["radars"]["weekly"]["dials"]["discovery"] == 80
    assert "jazz_now" in ctl.radars()


def test_control_why_and_offline_preview(ctl):
    ctl.store.record_added("weekly", [{"track_id": "t", "track_uri": "u:t", "artist": "Burial", "track_name": "Shy", "why": "2 outlets"}])
    assert ctl.why("burial")[0]["why"] == "2 outlets"
    assert ctl.preview("weekly", refresh=False)["mode"] == "offline_preview"


def test_dials_at_fifty_are_the_defaults():
    prof = load_profile(ROOT_DIR / "config" / "profile.json")
    base = radar_settings(prof, "weekly")
    prof["radars"]["weekly"]["dials"] = {"discovery": 50, "variety": 50, "freshness": 50}
    mid = radar_settings(prof, "weekly")
    for k in ("max_source_share", "max_group_share", "max_per_artist", "use_familiarity"):
        assert mid.get(k) == base.get(k), k
    assert not any(mid["slots"].get(s) for s in ("anchors", "wildcards", "deep_cuts"))


def test_existing_radar_names_are_refused_and_bans_sync_via_profile(ctl):
    from music_radar.pipeline import _merged_bans

    with pytest.raises(ValueError):
        ctl.create_radar("weekly", "Clobber")
    ctl.ban("artist", "Some Band", days=30)
    prof = ctl.profile
    assert "Some Band" in _merged_bans({}, prof)["artist"]
    assert ctl.unban("artist", "some band") and not _merged_bans({}, ctl.profile)


def test_mcp_server_exposes_and_runs_tools(ctl):
    from music_radar.mcp_server import build_server

    server = build_server(ctl)
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert {"list_radars", "set_dials", "preview_radar", "run_radar", "why_track", "ban", "create_radar", "taste_digest"} <= names
    asyncio.run(server.call_tool("set_dials", {"radar": "weekly", "freshness": 90}))
    assert json.loads(ctl.override_path.read_text())["radars"]["weekly"]["dials"] == {"freshness": 90}


def test_slider_page_saves_and_rejects_cross_site(ctl):
    from music_radar.ui import make_handler

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(ctl))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        page = urllib.request.urlopen(base + "/").read().decode()
        assert 'id="discovery"' in page and "Weekly Best" in page

        def post(headers):
            req = urllib.request.Request(base + "/dials", data=json.dumps({"radar": "weekly", "variety": 10}).encode(),
                                         headers={"Content-Type": "application/json", **headers}, method="POST")
            return urllib.request.urlopen(req)

        with pytest.raises(urllib.error.HTTPError) as err:
            post({})
        assert err.value.code == 403
        assert json.loads(post({"X-Radar": "1"}).read())["dials"]["variety"] == 10
        with pytest.raises(urllib.error.HTTPError) as err:
            post({"X-Radar": "1", "Host": "evil.example"})  # DNS rebinding
        assert err.value.code == 403
    finally:
        httpd.shutdown()


def test_cover_is_a_small_jpeg():
    from music_radar.site import cover_jpeg

    jpeg = cover_jpeg("Weekly Best & Most Mentioned", "Updated Dec 19")
    assert jpeg[:2] == b"\xff\xd8" and len(jpeg) < 256_000
