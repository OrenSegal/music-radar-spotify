"""Radio plays, ListenBrainz fresh releases, similar artists, scene paths, radio polling cadence."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from music_radar import signals
from music_radar.pipeline import _fresh_pool, _radio_pool, run_radar, select_picks
from music_radar.profile import radar_settings
from music_radar.storage import StateStore

from test_assistant import ctl  # noqa: F401
from test_features import Pick, _match
from test_radar import profile  # noqa: F401
from test_run_radar import env  # noqa: F401

NOW = datetime.now(timezone.utc)


def test_station_adapters_parse_their_feeds(monkeypatch):
    samples = {
        "kexp": {"results": [{"play_type": "trackplay", "artist": "A", "song": "S", "album": "L",
                              "airdate": NOW.isoformat(), "release_date": "2026-12-01"},
                             {"play_type": "airbreak", "airdate": NOW.isoformat()}], "next": None},
        "kcrw": [{"artist": "B", "title": "T", "album": "", "datetime": NOW.isoformat()},
                 {"artist": "[BREAK]", "title": "x", "datetime": NOW.isoformat()}],
        "somafm": {"songs": [{"artist": "C", "title": "U", "album": "", "date": str(int(NOW.timestamp()))}]},
        "bbc": {"data": [{"segment_type": "music", "titles": {"primary": "D", "secondary": "V"}}]},
        "radiofrance": {"steps": {"x": {"embedType": "song", "authors": "E", "title": "W", "start": int(NOW.timestamp())}}},
    }
    monkeypatch.setattr(signals, "_get", lambda s, url, **k: next(v for key, v in samples.items() if key in url))
    since = NOW - timedelta(hours=1)
    got = {st: [(p.artist, p.title) for p in signals.fetch_plays(st, None, since)]
           for st in ("kexp", "kcrw", "somafm:lush", "bbc6", "fip")}
    assert got == {"kexp": [("A", "S")], "kcrw": [("B", "T")], "somafm:lush": [("C", "U")], "bbc6": [("D", "V")], "fip": [("E", "W")]}
    monkeypatch.setattr(signals, "_get", lambda *a, **k: {"songs": [{"oops": 1}]})
    assert signals.fetch_plays("somafm:lush", None, since) == []  # schema change: logged, not raised


def test_failed_lookups_are_not_cached(tmp_path, monkeypatch, profile):  # noqa: F811
    from music_radar.pipeline import similar_to_liked

    store = StateStore(tmp_path / "s.db")
    store.record_added("weekly", [{"track_id": "t", "track_uri": "u:t", "artist": "Burial", "track_name": "x"}])
    store.mark_loved({"t"})
    similar_to_liked(store, profile, 90)  # network stubbed: every lookup fails
    assert store.cached_tags("mbid:burial", 365) is None
    monkeypatch.setattr(signals, "artist_mbid", lambda s, n: "mb1")
    monkeypatch.setattr(signals, "similar_artists", lambda s, m: ["Kode9", "Burial"])
    assert similar_to_liked(store, profile, 90) == {"kode9": "Burial"}
    assert store.cached_tags("similar:mb1", 30) == ["Kode9", "Burial"]


def test_nts_genre_filter(monkeypatch):
    ep = lambda path, gid: {"local_date": NOW.strftime("%d %b %Y"), "article": {"path": path},
                            "genres": [{"id": gid, "name": gid.split("-")[-1].title()}]}
    data = {"search": {"results": [ep("/shows/a/episodes/1", "electronic-techno"), ep("/shows/b/episodes/2", "rock-classicrock")]},
            "/shows/a/episodes/1/tracklist": {"results": [{"artist": "DJ", "title": "Cut"}]},
            "/shows/b/episodes/2/tracklist": {"results": [{"artist": "Band", "title": "Song"}]}}
    monkeypatch.setattr(signals, "_get", lambda s, url, **k: next(v for key, v in data.items() if key in url))
    assert [(p.artist, p.station) for p in signals.fetch_plays("nts:techno", None, NOW - timedelta(days=2))] == [("DJ", "nts:techno")]


def test_taste_profile_counts_outcomes(ctl):  # noqa: F811
    ctl.store.record_added("weekly", [{"track_id": "a", "track_uri": "u:a", "artist": "Liked", "track_name": "x", "source_ids": ["pitchfork_albums"]},
                                      {"track_id": "b", "track_uri": "u:b", "artist": "Gone", "track_name": "y", "source_ids": ["nme"]}])
    ctl.store.mark_loved({"a"})
    ctl.store.mark_removed("weekly", {"b"}, by="user")
    tp = ctl.taste_profile()
    assert tp["liked_artists"] == [("Liked", 1)] and tp["removed_artists"] == [("Gone", 1)]
    assert {"source": "nme", "outcome": "removed", "n": 1} in tp["outcomes_by_source"]


def test_radio_pool_rewards_more_stations(tmp_path, profile):  # noqa: F811
    store = StateStore(tmp_path / "s.db")
    P = signals.Play
    store.record_plays([P("kexp", "A", "Hit", "", NOW), P("kcrw", "A", "Hit", "", NOW - timedelta(hours=2)),
                        P("kexp", "B", "Spin", "", NOW), P("kexp", "B", "Spin", "", NOW - timedelta(hours=3)),
                        P("kexp", "Old", "Gone", "", NOW - timedelta(days=30))])
    radar = radar_settings(profile, "radio")
    pool = _radio_pool(store, radar)
    assert [c["artist"] for c in pool] == ["A", "B"] and pool[0]["why"] == ["played 2x on KCRW, KEXP"]
    assert [c["artist"] for c in _radio_pool(store, radar | {"stations": ["kcrw"]})] == ["A"]


def test_fresh_pool_filters_by_tags_and_kinds(monkeypatch, profile):  # noqa: F811
    rel = lambda a, kind, tags: {"artist_credit_name": a, "release_name": a + " LP", "release_group_primary_type": kind,
                                 "release_tags": tags, "listen_count": 0}
    monkeypatch.setattr(signals, "fresh_releases", lambda s, d: [
        rel("Techno Act", "Single", ["techno", "electronic"]), rel("Folk Act", "Album", ["folk"]),
        rel("Comp", "Compilation", ["electronic"])])
    radar = radar_settings(profile, "fresh") | {"tags": ["electronic", "techno"]}
    pool = _fresh_pool(radar, [])
    assert [c["artist"] for c in pool] == ["Techno Act"] and "techno" in pool[0]["why"][0]


def test_rotation_and_similar_bonuses(profile):  # noqa: F811
    radar = radar_settings(profile, "weekly") | {"max_tracks": 3}
    picks = [Pick(_match("a", "OnAir", "a1"), 1.0, ["x"]), Pick(_match("b", "Alike", "a2"), 1.0, ["y"]),
             Pick(_match("c", "Plain", "a3"), 1.5, ["z"])]
    sel, _ = select_picks(picks, radar, profile, rotation={"onair": {"kexp", "bbc6"}}, similar={"alike": "Burial"})
    assert [p.match.track_id for p in sel][:2] == ["a", "b"]
    assert any("on the radio: BBC 6 Music, KEXP" in w for w in sel[0].why)
    assert any("similar to Burial" in w for w in sel[1].why)


def test_create_radar_from_path(ctl):  # noqa: F811
    ctl.create_radar("techno", path="electronic", kind="radio")
    ctl.create_radar("jazz_new", path="jazz", kind="fresh")
    ctl.create_radar("indie_press", path="indie")
    radars = ctl.profile["radars"]
    assert radars["techno"]["type"] == "radio" and "somafm:beatblender" in radars["techno"]["stations"]
    assert radars["jazz_new"]["tags"][0] == "jazz" and radars["indie_press"]["source_groups"] == ["indie", "rock"]
    with pytest.raises(ValueError):
        ctl.create_radar("x", path="nope")


def test_radio_poll_cadence(tmp_path, profile):  # noqa: F811
    from music_radar.pipeline import poll_radio, radio_poll_due

    store = StateStore(tmp_path / "s.db")
    assert not radio_poll_due(profile, {})  # off by default
    profile["radio"]["poll_every_hours"] = 1
    assert radio_poll_due(profile, {})
    poll_radio(store, profile)  # network stubbed: records the run, no plays
    assert not radio_poll_due(profile, store.last_runs())


def test_live_radio_radar_uses_plays(env):  # noqa: F811
    settings, prof, fake = env
    from music_radar.storage import StateStore as S

    S(settings.db_path).record_plays([signals.Play("kexp", "Fresh Artist", "fresh", "", NOW)])
    fake.search_release_track = lambda artist, title, prefer_kind="unknown": _match("fr", "Fresh Artist", "afr")
    res = run_radar(settings, prof, "radio", refresh_feeds=False)
    assert [a["track"] for a in res["diff"]["add"]] and "played 1x on KEXP" in res["diff"]["add"][0]["why"]
