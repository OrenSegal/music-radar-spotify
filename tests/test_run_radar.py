"""End-to-end run_radar with a fake Spotify client: adoption, user removals, pins, created-playlist reuse."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from music_radar import pipeline
from music_radar.config import ROOT_DIR, AppSettings
from music_radar.models import Article, SpotifyMatch
from music_radar.profile import load_profile
from music_radar.storage import StateStore


class FakeSpotify:
    def __init__(self):
        self.playlist: list[tuple[str, str]] = [("old", "u:old")]  # last week's drop, made before the ledger existed
        self.created = 0
        self.liked: set[str] = set()
        self.seeds: dict[str, list[dict]] = {}

    def search_release_track(self, artist, title, prefer_kind="unknown"):
        tid = artist.lower()
        return SpotifyMatch(tid, f"u:{tid}", title, [artist], f"al-{tid}", title, "album",
                            date.today().isoformat(), "day")

    def get_snapshot_id(self, playlist_id):
        return ",".join(i for i, _ in self.playlist) or "empty"  # changes whenever the playlist does

    def library_contains(self, uris):
        return {u for u in uris if u in self.liked}

    def get_playlist_tracks(self, playlist_id):
        return self.seeds.get(playlist_id, [])

    def get_known_artists(self, time_ranges):
        return set()

    def ensure_playlist(self, playlist_id, name, description, public=False):
        self.created += 1
        self.playlist = []  # a new playlist starts empty
        return "pl1"

    def get_playlist_items(self, playlist_id):
        return list(self.playlist)

    def add_tracks(self, playlist_id, uris):
        self.playlist += [(u.split(":")[1], u) for u in uris]

    def replace_tracks(self, playlist_id, uris):
        self.playlist = [(u.split(":")[1], u) for u in uris]


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    for v in ("SPOTIFY_WEEKLY_PLAYLIST_ID", "WEEKLY_TOP_N"):
        monkeypatch.delenv(v, raising=False)
    settings = AppSettings("id", "secret", "refresh", "", tmp_path / "s.db", ROOT_DIR / "config" / "feeds.json",
                           ROOT_DIR / "config" / "filters.json", ROOT_DIR / "config" / "profile.json", None)
    now = datetime.now(timezone.utc)
    StateStore(settings.db_path).upsert_articles([
        Article(src, src, f"{artist} - Record", f"https://x/{src}/{artist}", now, artist=artist,
                release_title="Record", release_kind="album")
        for artist, srcs in {"Alpha": ["pitchfork_albums", "stereogum"], "Beta": ["stereogum"], "Gamma": ["kexp_read"]}.items()
        for src in srcs
    ])
    fake = FakeSpotify()
    monkeypatch.setattr(pipeline, "_build_spotify_client", lambda s: fake)
    return settings, load_profile(settings.profile_path), fake


def test_run_radar_creates_then_learns_from_removals_and_keeps_pins(env):
    settings, profile, fake = env

    dry = pipeline.run_radar(settings, profile, "weekly", dry_run=True, refresh_feeds=False)
    assert fake.created == 0 and fake.playlist == [("old", "u:old")]  # dry run writes nothing
    assert dry["selected"][0]["artist"] == "Alpha" and "2 outlets" in dry["selected"][0]["why"]

    first = pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False)
    assert fake.created == 1 and first["playlist_id"] == "pl1"
    assert [i for i, _ in fake.playlist] == ["alpha", "beta", "gamma"]

    # User deletes Beta and adds their own track.
    fake.playlist = [("alpha", "u:alpha"), ("gamma", "u:gamma"), ("mine", "u:mine")]
    second = pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False)
    assert fake.created == 1  # created playlist id was remembered
    assert second["user_removed_since_last_run"] == 1
    ids = [i for i, _ in fake.playlist]
    assert "mine" in ids and "beta" not in ids
    assert any(s["reason"] == "you_removed_it" for s in second["skipped"])
    assert StateStore(settings.db_path).user_rejected_artists(30) == {"beta"}


def _add_article(settings, artist):
    StateStore(settings.db_path).upsert_articles([
        Article("stereogum", "stereogum", f"{artist} - Record", f"https://x/{artist}", datetime.now(timezone.utc),
                artist=artist, release_title="Record", release_kind="album")
    ])


def test_existing_playlist_keeps_its_tracks_through_every_refresh(env, monkeypatch):
    settings, profile, fake = env
    monkeypatch.setenv("SPOTIFY_WEEKLY_PLAYLIST_ID", "theirs")
    theirs = [(f"t{i}", f"u:t{i}") for i in range(3)]
    fake.playlist = list(theirs)
    fake.replace_tracks = lambda *a: pytest.fail("nothing to remove, so the first run must only add")

    dry = pipeline.run_radar(settings, profile, "weekly", dry_run=True, refresh_feeds=False)
    assert dry["diff"]["remove_count"] == 0 and dry["diff"]["pinned_user_tracks"] == 3
    pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False)
    assert fake.playlist == theirs + [("alpha", "u:alpha"), ("beta", "u:beta"), ("gamma", "u:gamma")]

    # The next drop replaces the radar's own picks only.
    del fake.replace_tracks
    _add_article(settings, "Delta")
    profile["exclude"]["artists"] = ["Beta"]
    pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False)
    ids = [i for i, _ in fake.playlist]
    assert ids[:3] == ["t0", "t1", "t2"] and set(ids[3:]) == {"alpha", "gamma", "delta"}


def test_switching_to_another_playlist_keeps_its_tracks(env, monkeypatch):
    settings, profile, fake = env
    fake.playlist = []
    pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False)
    monkeypatch.setenv("SPOTIFY_WEEKLY_PLAYLIST_ID", "theirs")
    fake.playlist = [("t0", "u:t0"), ("beta", "u:beta")]  # beta is also in the old playlist's ledger
    profile["exclude"]["artists"] = ["Beta"]

    dry = pipeline.run_radar(settings, profile, "weekly", dry_run=True, refresh_feeds=False)
    assert dry["diff"]["remove_count"] == 0
    for _ in range(2):
        pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False)
        assert [i for i, _ in fake.playlist][:2] == ["t0", "beta"]


def test_rolling_radar_never_drops_existing_tracks_to_fit(env, monkeypatch):
    settings, profile, fake = env
    monkeypatch.setenv("SPOTIFY_WEEKLY_PLAYLIST_ID", "theirs")
    profile["radars"]["weekly"] |= {"mode": "rolling", "max_size": 4}
    fake.playlist = [(f"t{i}", f"u:t{i}") for i in range(3)]
    for artist in ("Delta", "Echo"):
        pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False)
        ids = [i for i, _ in fake.playlist]
        assert ids[:3] == ["t0", "t1", "t2"] and len(ids) == 4
        _add_article(settings, artist)


def test_adopt_replaces_what_was_there_before(env, monkeypatch):
    settings, profile, fake = env
    monkeypatch.setenv("SPOTIFY_WEEKLY_PLAYLIST_ID", "theirs")
    pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False)
    assert [i for i, _ in fake.playlist] == ["old", "alpha", "beta", "gamma"]
    pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False, adopt=True)  # also works after a first run
    assert {i for i, _ in fake.playlist} == {"alpha", "beta", "gamma"}
    rows = {r["track_id"]: r["why"] for r in StateStore(settings.db_path).export_rows("weekly")}
    assert "adopted" not in " ".join(rows.values())  # its own picks keep the reason they were added for


def test_adopt_flag_reaches_the_run(tmp_path: Path, monkeypatch):
    from music_radar import cli

    monkeypatch.setenv("STATE_DB_PATH", str(tmp_path / "s.db"))
    seen = []
    monkeypatch.setattr(cli, "run_radar", lambda *a, **k: seen.append(k["adopt"]) or {})
    assert cli.main(["run", "weekly"]) == 0 and cli.main(["run", "weekly", "--adopt"]) == 0
    assert seen == [False, True]


def test_clearing_the_playlist_is_not_a_rejection(env):
    settings, profile, fake = env
    pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False)
    store = StateStore(settings.db_path)
    store.record_added("weekly", [{"track_id": f"x{i}", "artist": f"X{i}"} for i in range(5)])
    fake.playlist = []
    pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False)
    assert store.user_rejected_artists(30) == set()
