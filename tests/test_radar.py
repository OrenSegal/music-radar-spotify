"""Tests for the Radar Profile, selection (memory, bans, caps), playlist planning, ledger learning and API resilience."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from music_radar.config import ROOT_DIR
from music_radar.models import SpotifyMatch
from music_radar.pipeline import Pick, learned_source_multipliers, plan_playlist, select_picks
from music_radar.profile import load_profile, radar_settings
from music_radar.spotify import SpotifyClient
from music_radar.storage import StateStore

DEFAULTS = ROOT_DIR / "config" / "profile.json"


@pytest.fixture
def profile(monkeypatch):
    for env in ("DAILY_LOOKBACK_HOURS", "MAX_DAILY_ADDITIONS", "WEEKLY_TOP_N", "ANTICIPATED_TOP_N"):
        monkeypatch.delenv(env, raising=False)
    return load_profile(DEFAULTS)


def _match(tid, artist="A", album="al", name=None, explicit=False, days_old=1):
    return SpotifyMatch(
        track_id=tid, track_uri=f"spotify:track:{tid}", track_name=name or f"Song {tid}", artist_names=[artist],
        album_id=album, album_name="Album", album_type="album",
        release_date=(date.today() - timedelta(days=days_old)).isoformat(), release_date_precision="day",
        explicit=explicit,
    )


def test_profile_override_merge_and_legacy_env(tmp_path: Path, monkeypatch):
    override = tmp_path / "me.json"
    override.write_text(json.dumps({
        "radars": {"weekly": {"max_tracks": 10}, "late_night": {"type": "press", "name": "Late", "lookback_days": 3}},
        "exclude": {"artists": ["Burned Out Band"]},
    }))
    monkeypatch.setenv("MAX_DAILY_ADDITIONS", "12")
    p = load_profile(DEFAULTS, override)
    assert p["radars"]["weekly"]["max_tracks"] == 10
    assert p["radars"]["weekly"]["lookback_days"] == 7  # untouched default survives the merge
    assert p["radars"]["daily"]["max_tracks"] == 12  # legacy env var, cast to int
    assert radar_settings(p, "late_night")["mode"] == "replace"  # radar_defaults fill gaps
    assert p["exclude"]["artists"] == ["Burned Out Band"]


def test_profile_rejects_bad_mode(tmp_path: Path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"radars": {"weekly": {"mode": "shuffle"}}}))
    with pytest.raises(ValueError):
        load_profile(DEFAULTS, bad)


def test_select_applies_bans_exclusions_caps_and_memory(profile):
    profile["exclude"]["title_patterns"] = [r"\(live\)"]
    profile["exclude"]["explicit"] = True
    radar = radar_settings(profile, "weekly") | {"max_tracks": 10}
    picks = [
        Pick(_match("t1", "Alpha", "a1"), 10.0),
        Pick(_match("t2", "Alpha", "a2"), 9.0),        # second Alpha track: artist cap 1
        Pick(_match("t3", "Banned"), 8.0),
        Pick(_match("t4", "Gamma", name="Song (Live)"), 7.0),
        Pick(_match("t5", "Delta", explicit=True), 6.0),
        Pick(_match("t6", "Echo", "e1", days_old=400), 5.0),  # too old
        Pick(_match("t7", "Repeat", "r1"), 9.5),        # was in last drop -> penalised below Foxtrot
        Pick(_match("t8", "Foxtrot", "f1"), 7.0),
    ]
    selected, skipped = select_picks(
        picks, radar, profile, recent_ids={"t7"}, bans={"artist": {"banned"}}
    )
    ids = [p.match.track_id for p in selected]
    assert ids == ["t1", "t8", "t7"]
    reasons = {s["track"]: s["reason"] for s in skipped}
    assert reasons["Song t2"] == "variety_cap"
    assert reasons["Song t3"] == "banned"
    assert reasons["Song (Live)"] == "excluded_title"
    assert reasons["Song t5"] == "explicit"
    assert reasons["Song t6"].startswith("spotify_release_too_old")
    assert any("repeat" in w for w in selected[2].why)


def test_select_familiarity_dial(profile):
    profile["familiarity"]["enabled"] = True
    radar = radar_settings(profile, "weekly")
    picks = [Pick(_match("k", "Known", "ak"), 5.0), Pick(_match("n", "Newcomer", "an"), 4.0)]
    selected, _ = select_picks(picks, radar, profile, known_artists={"Known"})
    assert [p.match.track_id for p in selected] == ["n", "k"]  # default weight -2 favours discovery
    assert "new to you" in selected[0].why


def test_plan_replace_keeps_user_pins_and_adopts_on_first_run():
    current = [("old1", "u:old1"), ("pin", "u:pin")]
    sel = [("new1", "u:new1")]
    plan = plan_playlist("replace", current, ours={"old1"}, selected=sel)
    assert plan["uris"] == ["u:pin", "u:new1"] and plan["remove"] == ["old1"]
    adopted = plan_playlist("replace", current, ours=set(), selected=sel, adopt=True)
    assert adopted["uris"] == ["u:new1"]  # first run: previous drop is not mistaken for pins


def test_plan_append_rolling_and_empty():
    current = [("a", "u:a"), ("b", "u:b")]
    assert plan_playlist("append", current, {"a", "b"}, [("b", "u:b"), ("c", "u:c")])["uris"] == ["u:c"]
    rolling = plan_playlist("rolling", current, {"a", "b"}, [("c", "u:c")], max_size=2)
    assert rolling["uris"] == ["u:b", "u:c"] and rolling["remove"] == ["a"]
    assert plan_playlist("replace", current, {"a", "b"}, [])["write"] is None  # never wipe on an empty run


def test_ledger_reconcile_learning_and_bans(tmp_path: Path):
    store = StateStore(tmp_path / "s.db")
    rows = [{"track_id": f"g{i}", "artist": "Good", "source_ids": ["good_src"]} for i in range(6)]
    rows += [{"track_id": f"b{i}", "artist": "Meh", "source_ids": ["bad_src"]} for i in range(6)]
    store.record_added("weekly", rows)
    removed = store.reconcile("weekly", current_ids={r["track_id"] for r in rows if not r["track_id"].startswith("b")})
    assert len(removed) == 6
    assert store.user_rejected_artists(30) == {"meh"}
    fb = store.source_feedback(30)
    assert fb == {"good_src": (6, 0, 0), "bad_src": (0, 6, 0)}
    learned = learned_source_multipliers(fb, {"enabled": True, "min_samples": 5, "rate": 0.5, "min_multiplier": 0.5, "max_multiplier": 1.5})
    assert learned["good_src"] > 1.0 > learned["bad_src"]
    store.add_ban("artist", "Some Band", days=30)
    store.add_ban("artist", "Expired", days=-1)
    assert store.active_bans() == {"artist": {"some band"}}


def test_request_retries_429_then_succeeds(monkeypatch):
    client = SpotifyClient("id", "secret", "refresh")
    client._access_token = "tok"
    monkeypatch.setattr("music_radar.spotify.time.sleep", lambda s: None)

    class R:
        def __init__(self, code, body=b"{}", headers=None):
            self.status_code, self.content, self.headers = code, body, headers or {}

        def json(self):
            return json.loads(self.content)

        def raise_for_status(self):
            if self.status_code >= 400:
                raise AssertionError("should have retried")

    responses = [R(429, headers={"Retry-After": "1"}), R(200, b'{"ok": true}')]
    monkeypatch.setattr(client._session, "request", lambda *a, **k: responses.pop(0))
    assert client._request("POST", "/playlists/x/items", json={"uris": []}) == {"ok": True}


def test_persistent_429_stops_the_run_and_cache_saves_lookups(monkeypatch, tmp_path):
    import pytest

    from music_radar.spotify import SpotifyRateLimited
    from music_radar.storage import StateStore

    client = SpotifyClient("id", "secret", "refresh")
    client._access_token = "tok"
    waits = []
    monkeypatch.setattr("music_radar.spotify.time.sleep", waits.append)

    class R429:
        status_code, content, headers, text = 429, b"", {}, ""

    monkeypatch.setattr(client._session, "request", lambda *a, **k: R429())
    with pytest.raises(SpotifyRateLimited):  # not a RequestException, so per-track handlers can't swallow it
        client._request("GET", "/search")
    assert [w for w in waits if w >= 5] == [5, 15, 30, 60]

    client.cache = StateStore(tmp_path / "s.db")
    calls = []
    monkeypatch.setattr(client, "_search_release_track", lambda a, t, k: calls.append(a) or None)
    assert client.search_release_track("Nobody", "Nothing") is None
    assert client.search_release_track("nobody", "nothing") is None
    assert calls == ["Nobody"]  # the miss was cached


def test_playlist_items_reads_new_and_old_field_names():
    client = SpotifyClient("id", "secret", "refresh")
    client._request = lambda m, p, **k: {  # type: ignore[method-assign]
        "items": [{"item": {"id": "n", "uri": "u:n"}}, {"track": {"id": "o", "uri": "u:o"}}, {"item": None}],
        "next": None,
    }
    assert client.get_playlist_items("pl") == [("n", "u:n"), ("o", "u:o")]
