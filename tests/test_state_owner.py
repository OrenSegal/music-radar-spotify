"""State belongs to the repository that wrote it: copies made from the template start their own."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from music_radar import storage
from music_radar.config import ROOT_DIR
from music_radar.profile import load_profile, radar_settings
from music_radar.storage import StateStore, needs_approval, resolve_playlist_id


@pytest.fixture
def as_repo(monkeypatch):
    for v in ("SPOTIFY_WEEKLY_PLAYLIST_ID", "RADAR_PLAYLIST_IDS"):
        monkeypatch.delenv(v, raising=False)

    def switch(name, repo_id=""):
        monkeypatch.setenv("GITHUB_REPOSITORY", name)
        monkeypatch.setenv("GITHUB_REPOSITORY_ID", repo_id)

    return switch


def _used_state(db: Path, stamped: bool) -> None:
    store = StateStore(db)
    store.set_playlist_id("weekly", "PL-first")
    store.record_added("weekly", [{"track_id": "t1", "artist": "A"}])
    store.record_run("weekly", 1, 0, 0)
    store.add_ban("artist", "Some Band", days=None)
    if not stamped:  # as written before state recorded its owner
        with sqlite3.connect(db) as conn:
            conn.execute("DROP TABLE IF EXISTS state_owner")


@pytest.mark.approval
@pytest.mark.parametrize("stamped", [True, False])
def test_copied_state_is_not_used(tmp_path, as_repo, stamped):
    db = tmp_path / "music_radar.db"
    as_repo("OrenSegal/music-radar-spotify", "1503850990")
    _used_state(db, stamped)

    as_repo("someone/my-radar", "42")
    store = StateStore(db)
    profile = load_profile(ROOT_DIR / "config" / "profile.json")
    weekly = radar_settings(profile, "weekly")
    assert resolve_playlist_id(weekly, "weekly", store) == "" and needs_approval(profile, weekly, "weekly", store)
    assert not store.has_history("weekly") and store.last_runs() == {} and store.active_bans() == {}
    aside = tmp_path / "music_radar.OrenSegal-music-radar-spotify.db"
    with sqlite3.connect(aside) as conn:  # kept, so a wrong guess loses nothing
        assert conn.execute("SELECT playlist_id FROM radar_playlists").fetchone() == ("PL-first",)

    store.set_playlist_id("weekly", "PL-copy")
    assert StateStore(db).get_playlist_id("weekly") == "PL-copy"  # its own state stays


@pytest.mark.parametrize("name, repo_id", [
    ("OrenSegal/music-radar-spotify", "1503850990"),
    ("orensegal/Music-Radar-Spotify", ""),  # GitHub names ignore case; a laptop has no id
    ("OrenSegal/renamed", "1503850990"),
])
@pytest.mark.parametrize("stamped", [True, False])
def test_owner_keeps_its_state(tmp_path, as_repo, stamped, name, repo_id):
    db = tmp_path / "music_radar.db"
    as_repo("OrenSegal/music-radar-spotify", "1503850990")
    _used_state(db, stamped)
    before = db.read_bytes()
    as_repo(name, repo_id)
    assert StateStore(db).get_playlist_id("weekly") == "PL-first"
    assert db.read_bytes() == before and [p.name for p in tmp_path.iterdir()] == ["music_radar.db"]


def test_checkout_without_a_github_remote(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    monkeypatch.setattr(storage, "origin_repo", lambda: "")
    db = tmp_path / "music_radar.db"
    _used_state(db, stamped=True)
    assert StateStore(db).get_playlist_id("weekly") == "PL-first"  # written here, with no owner to record
    monkeypatch.setattr(storage, "origin_repo", lambda: "someone/my-radar")  # pushed to GitHub later
    assert StateStore(db).get_playlist_id("weekly") == "PL-first"

    monkeypatch.setattr(storage, "origin_repo", lambda: "")
    copied = tmp_path / "copied.db"
    _used_state(copied, stamped=False)
    with pytest.raises(RuntimeError, match="GITHUB_REPOSITORY"):  # e.g. a downloaded zip: ask instead of guessing
        StateStore(copied)
    assert copied.exists()
