"""Scheduler, taste signals (slots, affinity, collaborators, genres, likes), seed-playlist radars, digest, migration."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone

from music_radar import pipeline
from music_radar.digest import build_digest, digest_markdown
from music_radar.pipeline import Pick, learned_source_multipliers, run_radar, select_picks, summary_markdown
from music_radar.profile import radar_settings
from music_radar.schedule import due_radars, last_occurrence
from music_radar.storage import StateStore

from test_radar import _match, profile  # noqa: F401  (fixture)
from test_run_radar import env  # noqa: F401  (fixture)


def test_last_occurrence_respects_timezone_and_dst():
    weekly = {"tz": "America/New_York", "days": ["mon"], "hour": 9}
    winter = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)  # Monday, EST (UTC-5)
    assert last_occurrence(weekly, winter) == datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)
    summer = datetime(2026, 7, 6, 13, 30, tzinfo=timezone.utc)  # Monday, EDT (UTC-4)
    assert last_occurrence(weekly, summer) == datetime(2026, 7, 6, 13, 0, tzinfo=timezone.utc)
    assert last_occurrence({"enabled": False, "hour": 1}, winter) is None


def test_due_radars_runs_once_per_slot_within_grace():
    prof = {"scheduler": {"grace_hours": 6}, "radars": {
        "d": {"schedule": {"tz": "UTC", "days": "daily", "hour": 14}},
        "off": {},
    }}
    at = datetime(2026, 12, 19, 15, 17, tzinfo=timezone.utc)
    assert due_radars(prof, {}, at) == ["d"]
    assert due_radars(prof, {"d": datetime(2026, 12, 19, 14, 20, tzinfo=timezone.utc)}, at) == []  # already ran
    assert due_radars(prof, {}, datetime(2026, 12, 19, 23, 0, tzinfo=timezone.utc)) == []  # past grace


def test_slots_reserve_anchors_and_wildcards(profile):  # noqa: F811
    profile["familiarity"]["enabled"] = True
    profile["familiarity"]["known_artist_weight"] = -0.5
    radar = radar_settings(profile, "weekly") | {"max_tracks": 4, "slots": {"anchors": 0.25, "wildcards": 0.25}}
    multi = ["s1", "s2"]
    picks = [Pick(_match(f"c{i}", f"Core{i}", f"ac{i}"), 10.0 - i, multi) for i in range(5)]
    picks += [Pick(_match("anc", "Known", "ak"), 1.0, multi), Pick(_match("wild", "Lone", "aw"), 0.5, ["s1"])]
    selected, _ = select_picks(picks, radar, profile, known_artists={"Known"})
    ids = {p.match.track_id for p in selected}
    assert {"anc", "wild"} <= ids and len(ids) == 4
    assert {p.bucket for p in selected} == {"core", "anchor", "wildcard"}


def test_affinity_collaborator_and_genres(profile):  # noqa: F811
    profile["genres"] = {"boost": {"shoegaze": 2.0}, "block": ["christmas"]}
    radar = radar_settings(profile, "weekly")
    feat = _match("f", "Newbie", "af")
    feat.artist_names = ["Newbie", "Fave"]
    picks = [
        Pick(_match("a", "Fave", "aa"), 1.0),
        Pick(feat, 1.0),
        Pick(_match("g", "Gazer", "ag"), 1.0),
        Pick(_match("x", "Santa Band", "ax"), 9.0),
    ]
    selected, skipped = select_picks(
        picks, radar, profile,
        affinity={"fave": "Friend Mix"},
        artist_tags={"Gazer": {"shoegaze"}, "Santa Band": {"christmas"}},
    )
    why = {p.match.track_id: "; ".join(p.why) for p in selected}
    assert "matches playlist Friend Mix" in why["a"]
    assert "via collaborator Fave" in why["f"]
    assert "shoegaze (+2)" in why["g"]
    assert skipped[0]["reason"] == "blocked_genre:christmas"


def test_avoid_other_radars(profile):  # noqa: F811
    radar = radar_settings(profile, "weekly")
    _, skipped = select_picks([Pick(_match("d1"), 5.0)], radar, profile, avoid_ids={"d1"})
    assert skipped[0]["reason"] == "in_another_radar"


def test_likes_raise_source_weight():
    learning = {"enabled": True, "min_samples": 5, "rate": 0.5, "min_multiplier": 0.5, "max_multiplier": 1.5, "like_bonus": 1.0}
    m = learned_source_multipliers({"a": (10, 0, 5), "b": (10, 0, 0)}, learning)
    assert m["a"] > m["b"] == 1.0


def test_run_records_likes_and_boosts_artist_next_time(env):  # noqa: F811
    settings, prof, fake = env
    run_radar(settings, prof, "weekly", refresh_feeds=False)
    fake.liked = {"u:gamma"}
    result = run_radar(settings, prof, "weekly", refresh_feeds=False)
    assert result["newly_liked"] == 1
    store = StateStore(settings.db_path)
    assert store.loved_artists(30) == {"gamma"}
    gamma = next(s for s in result["selected"] if s["artist"] == "Gamma")
    assert "you liked a track by them" in gamma["why"]
    assert "added" in summary_markdown(result)
    d = build_digest(store, prof, 30)
    assert d["per_radar"]["weekly"]["liked"] == 1 and d["runs"] == 2
    assert "Gamma - Record" in digest_markdown(d)


def test_seed_playlist_radar_and_playlist_id_map(env, monkeypatch):  # noqa: F811
    settings, prof, fake = env
    today = date.today().isoformat()

    def track(tid, artist):
        return {"id": tid, "uri": f"u:{tid}", "name": tid, "artists": [{"name": artist}],
                "album": {"id": f"al{tid}", "name": "A", "album_type": "single", "release_date": today}}

    fake.seeds = {"p1": [track("s1", "One"), track("s2", "Two")], "p2": [track("s2", "Two")]}
    prof["radars"]["friends"] = {"type": "playlists", "name": "Friends", "mode": "replace",
                                 "seed_playlists": [{"id": "p1", "label": "Dana"}, {"id": "p2", "label": "Sam"}]}
    monkeypatch.setenv("RADAR_PLAYLIST_IDS", '{"friends": "plF"}')
    result = run_radar(settings, prof, "friends", refresh_feeds=False)
    assert result["playlist_id"] == "plF" and fake.created == 0
    assert result["selected"][0]["artist"] == "Two" and "in Dana, Sam" in result["selected"][0]["why"]


def test_old_database_gets_loved_column(tmp_path):
    db = tmp_path / "old.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE radar_tracks (radar TEXT, track_id TEXT, added_at TEXT, removed_by TEXT, PRIMARY KEY (radar, track_id))")
    StateStore(db)
    with sqlite3.connect(db) as conn:
        assert "loved" in {r[1] for r in conn.execute("PRAGMA table_info(radar_tracks)")}


def test_triage_skip_ban_like(env, monkeypatch):  # noqa: F811
    from music_radar import cli

    settings, prof, fake = env
    answers = iter(["s", "l", "b"])  # Alpha skipped forever, Beta liked + kept, Gamma's artist banned
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    saved = []
    fake.save_to_library = saved.extend
    run_radar(settings, prof, "weekly", refresh_feeds=False, decide=cli._triage_decider(30))
    assert [i for i, _ in fake.playlist] == ["beta"] and saved == ["u:beta"]
    bans = StateStore(settings.db_path).active_bans()
    assert bans == {"track": {"alpha"}, "artist": {"gamma"}}


def test_bad_schedule_fails_at_load(tmp_path):
    import json

    import pytest

    from music_radar.config import ROOT_DIR
    from music_radar.profile import load_profile

    for bad in ({"tz": "Mars/Base"}, {"days": ["someday"]}, {"hour": 24}):
        f = tmp_path / "bad.json"
        f.write_text(json.dumps({"radars": {"weekly": {"schedule": bad}}}))
        with pytest.raises(ValueError):
            load_profile(ROOT_DIR / "config" / "profile.json", f)


def test_liked_then_removed_is_not_a_rejection(tmp_path):
    store = StateStore(tmp_path / "s.db")
    store.record_added("weekly", [{"track_id": f"t{i}", "artist": f"A{i}", "source_ids": ["src"]} for i in range(5)])
    store.mark_loved({"t0"})
    store.reconcile("weekly", {"t1", "t2", "t3", "t4"})
    assert store.user_rejected_artists(30) == set()
    assert store.rejected_track_ids(30) == set()
    assert store.source_feedback(30) == {"src": (5, 0, 1)}
