"""Scene radars (blended signals) and the radar of radars."""

from __future__ import annotations

import pytest

import json
from datetime import datetime, timezone
from pathlib import Path

from music_radar import signals
from music_radar.pipeline import Pick, _merge_picks, run_radar
from music_radar.site import build_site
from music_radar.storage import StateStore

from test_assistant import ctl  # noqa: F401
from test_features import _match
from test_radar import profile  # noqa: F401
from test_run_radar import env  # noqa: F401

ID = "4uLU6hMCjMI75M1A2tKUQC"  # 22-char Spotify-style id


def test_merge_adds_scores_for_agreement():
    a = Pick(_match("t", "A", "a1"), 2.0, ["pitchfork"], ["1 outlet: Pitchfork"])
    b = Pick(_match("t", "A", "a1"), 3.0, ["radio:kexp"], ["played 3x on KEXP"])
    c = Pick(_match("u", "B", "b1"), 4.0, ["x"], ["other"])
    merged = {p.match.track_id: p for p in _merge_picks([a, b, c])}
    assert merged["t"].score == 5.0 and merged["t"].source_ids == ["pitchfork", "radio:kexp"]
    assert merged["t"].why == ["1 outlet: Pitchfork", "played 3x on KEXP"]


def test_network_tracks_counts_radars_and_rejects_junk(monkeypatch):
    sites = {"https://a.example/radars.json": {"weekly": {"name": "A Weekly", "tracks": [{"id": ID, "artist": "X", "title": "Y"}]}},
             "https://b.example/radars.json": {"jazz": {"name": "B Jazz", "tracks": [{"id": ID}, {"id": "javascript:alert(1)"}]},
                                               "self": {"name": "Me", "tracks": [{"id": ID}]}}}
    monkeypatch.setattr(signals, "_get", lambda s, url, **k: sites.get(url))
    got = signals.network_tracks(None, ["https://a.example", "https://b.example"], skip={"b.example/self"})
    assert list(got) == [ID] and got[ID]["radars"] == {"a.example/weekly", "b.example/jazz"}


def test_network_radar_run(env, monkeypatch):  # noqa: F811
    settings, prof, fake = env
    monkeypatch.setattr(signals, "network_sites", lambda s, topic, token="": ["https://a.example"])
    monkeypatch.setattr(signals, "network_tracks", lambda s, sites, skip: {
        ID: {"artist": "Net", "title": "Song", "radars": {"a.example/w", "b.example/j"}, "names": {"A Weekly", "B Jazz"}}})
    fake.get_track = lambda tid: _match(tid, "Net", "anet", days_old=400)  # old is fine: other radars vouch for it
    prof["radars"]["net"] = {"type": "network", "name": "Radar of Radars", "mode": "replace", "max_tracks": 10}
    res = run_radar(settings, prof, "net", refresh_feeds=False)
    assert res["diff"]["add"][0]["why"].startswith("on 2 radars: A Weekly, B Jazz")


def test_radars_json_publishes_current_tracks(tmp_path: Path, profile):  # noqa: F811
    store = StateStore(tmp_path / "s.db")
    store.record_added("weekly", [{"track_id": ID, "track_uri": "u", "artist": "X", "track_name": "Y"}])
    profile["radars"]["weekly"]["publish"] = True
    build_site(store, profile, tmp_path / "site", {"weekly": "PL"})
    data = json.loads((tmp_path / "site" / "radars.json").read_text())
    assert data["weekly"]["tracks"] == [{"id": ID, "artist": "X", "title": "Y"}]


def test_nts_genre_filters_dont_double_count(tmp_path, profile):  # noqa: F811
    from music_radar.pipeline import _radio_pool, radar_settings

    store = StateStore(tmp_path / "s.db")
    t = datetime.now(timezone.utc)
    store.record_plays([signals.Play("nts:house", "A", "Cut", "", t), signals.Play("nts:techno", "A", "Cut", "", t)])
    pool = _radio_pool(store, radar_settings(profile, "radio"))
    assert pool[0]["why"] == ["played 1x on NTS"]


def test_no_empty_playlist_when_nothing_found(env):  # noqa: F811
    settings, prof, fake = env
    created = []
    fake.ensure_playlist = lambda *a, **k: created.append(1) or "new"
    prof["radars"]["empty"] = {"type": "radio", "name": "Empty", "mode": "replace", "lookback_days": 7, "max_tracks": 5,
                               "stations": ["kexp"]}
    run_radar(settings, prof, "empty", refresh_feeds=False)
    assert created == []


def test_cooldown_and_refill(tmp_path, profile):  # noqa: F811
    from datetime import timedelta

    from music_radar.schedule import effective_due

    store = StateStore(tmp_path / "s.db")
    profile["radars"] = {"empty": {"type": "radio", "name": "E", "schedule": {"tz": "UTC", "days": ["mon"], "hour": 0}}}
    with store._connect() as conn:  # last ran 13 h ago and left nothing on the playlist
        conn.execute("INSERT INTO radar_runs (radar, ran_at, added, removed, user_removed) VALUES (?, ?, 0, 0, 0)",
                     ("empty", (datetime.now(timezone.utc) - timedelta(hours=13)).isoformat()))
    assert "empty" in effective_due(profile, store)
    store.set_cooldown(3600)
    assert effective_due(profile, store) == []


@pytest.mark.approval
def test_new_playlist_waits_for_approval(env, tmp_path):  # noqa: F811
    from music_radar.schedule import effective_due

    settings, prof, fake = env
    created = []
    fake.ensure_playlist = lambda *a, **k: created.append(1) or "new"
    res = run_radar(settings, prof, "weekly", refresh_feeds=False)
    assert res["awaiting_approval"] and res["mode"] == "dry_run" and created == []
    store = StateStore(settings.db_path)
    prof["radars"]["weekly"]["schedule"] = {"tz": "UTC", "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                                           "hour": datetime.now(timezone.utc).hour}
    assert "weekly" not in effective_due(prof, store)
    prof["radars"]["weekly"]["approved"] = True
    assert "weekly" in effective_due(prof, store)
    run_radar(settings, prof, "weekly", refresh_feeds=False)
    assert created == [1]


def test_cover_with_and_without_art():
    from io import BytesIO

    from PIL import Image

    from music_radar.site import cover_jpeg

    def tile(c):
        b = BytesIO()
        Image.new("RGB", (300, 300), c).save(b, "JPEG")
        return b.getvalue()

    for art in ([tile((200, 0, 0)), tile((0, 200, 0)), tile((0, 0, 200)), b"not an image", tile((9, 9, 9))], [], None):
        j = cover_jpeg("Music Radar: Folk & Americana", "example.github.io/radar", art)
        assert j[:2] == b"\xff\xd8" and len(j) < 256_000
        assert Image.open(BytesIO(j)).size == (640, 640)


def test_refresh_covers_only_owned_playlists(env, monkeypatch):  # noqa: F811
    from music_radar import pipeline

    settings, prof, fake = env
    store = StateStore(settings.db_path)
    store.set_playlist_id("weekly", "pl1")
    calls = []
    monkeypatch.setattr(pipeline, "refresh_cover", lambda sp, pr, r, pid: calls.append(pid) or True)
    assert pipeline.refresh_covers(settings, prof) == {"weekly": True} and calls == ["pl1"]


def test_scene_radar_from_path(ctl):  # noqa: F811
    ctl.create_radar("electronic", path="electronic")
    r = ctl.profile["radars"]["electronic"]
    assert r["type"] == "scene" and r["source_groups"] == ["electronic"] and r["stations"] and "techno" in r["tags"]


def test_scene_radar_blends_press_and_radio(env):  # noqa: F811
    settings, prof, fake = env
    StateStore(settings.db_path).record_plays([signals.Play("kexp", "Radio Act", "Hit", "", datetime.now(timezone.utc))])
    orig = fake.search_release_track

    def search(artist, title, prefer_kind="unknown"):
        return _match("radio1", "Radio Act", "ar1") if artist == "Radio Act" else orig(artist, title, prefer_kind)

    fake.search_release_track = search
    prof["radars"]["sc"] = {"type": "scene", "name": "Scene", "mode": "replace", "lookback_days": 7, "max_tracks": 10,
                            "stations": ["kexp"]}
    res = run_radar(settings, prof, "sc", refresh_feeds=False)
    whys = [a["why"] for a in res["diff"]["add"]]
    assert any("played 1x on KEXP" in w for w in whys) and any("outlet" in w for w in whys)
