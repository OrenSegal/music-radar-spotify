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
        return ",".join(i for i, _ in self.playlist)  # changes whenever the playlist does

    def library_contains(self, uris):
        return {u for u in uris if u in self.liked}

    def get_playlist_tracks(self, playlist_id):
        return self.seeds.get(playlist_id, [])

    def get_known_artists(self, time_ranges):
        return set()

    def ensure_playlist(self, playlist_id, name, description, public=False):
        self.created += 1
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


def test_run_radar_adopts_then_learns_from_removals_and_keeps_pins(env):
    settings, profile, fake = env

    dry = pipeline.run_radar(settings, profile, "weekly", dry_run=True, refresh_feeds=False)
    assert fake.created == 0 and fake.playlist == [("old", "u:old")]  # dry run writes nothing
    assert dry["selected"][0]["artist"] == "Alpha" and "2 outlets" in dry["selected"][0]["why"]

    first = pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False)
    assert fake.created == 1 and first["playlist_id"] == "pl1"
    assert [i for i, _ in fake.playlist] == ["alpha", "beta", "gamma"]  # adopted: old drop replaced, not pinned

    # User deletes Beta and adds their own track.
    fake.playlist = [("alpha", "u:alpha"), ("gamma", "u:gamma"), ("mine", "u:mine")]
    second = pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False)
    assert fake.created == 1  # created playlist id was remembered
    assert second["user_removed_since_last_run"] == 1
    ids = [i for i, _ in fake.playlist]
    assert "mine" in ids and "beta" not in ids
    assert any(s["reason"] == "you_removed_it" for s in second["skipped"])
    assert StateStore(settings.db_path).user_rejected_artists(30) == {"beta"}


def test_clearing_the_playlist_is_not_a_rejection(env):
    settings, profile, fake = env
    pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False)
    store = StateStore(settings.db_path)
    store.record_added("weekly", [{"track_id": f"x{i}", "artist": f"X{i}"} for i in range(5)])
    fake.playlist = []
    pipeline.run_radar(settings, profile, "weekly", refresh_feeds=False)
    assert store.user_rejected_artists(30) == set()
