"""Tests for MusicBrainz indie/alternative New Music Friday album fetcher."""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock

from music_radar.musicbrainz import current_new_music_friday, fetch_indie_alt_friday_albums


def test_current_new_music_friday():
    # Saturday 2026-12-19 -> Friday 2026-12-18
    assert current_new_music_friday(date(2026, 12, 19)) == date(2026, 12, 18)
    # Friday 2026-12-18 -> Friday 2026-12-18
    assert current_new_music_friday(date(2026, 12, 18)) == date(2026, 12, 18)
    # Thursday 2026-12-17 -> Friday 2026-12-11
    assert current_new_music_friday(date(2026, 12, 17)) == date(2026, 12, 11)


def test_fetch_indie_alt_friday_albums_filters_secondary_types():
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "release-groups": [
            {
                "id": "mb1",
                "title": "Echoes in Rain",
                "primary-type": "Album",
                "secondary-types": [],
                "first-release-date": "2026-12-18",
                "artist-credit": [{"name": "Indie Band", "joinphrase": ""}],
                "tags": [{"name": "indie rock"}, {"name": "shoegaze"}],
                "score": 98,
            },
            {
                "id": "mb2",
                "title": "Holiday Compilation",
                "primary-type": "Album",
                "secondary-types": ["Compilation"],
                "first-release-date": "2026-12-18",
                "artist-credit": [{"name": "Various Artists", "joinphrase": ""}],
                "tags": [{"name": "indie"}],
                "score": 95,
            },
            {
                "id": "mb3",
                "title": "Live in Tokyo",
                "primary-type": "Album",
                "secondary-types": ["Live"],
                "first-release-date": "2026-12-18",
                "artist-credit": [{"name": "Alt Act", "joinphrase": ""}],
                "tags": [{"name": "alternative"}],
                "score": 90,
            },
        ]
    }
    fake_session = MagicMock()
    fake_session.get.return_value = fake_resp

    albums = fetch_indie_alt_friday_albums(target_friday=date(2026, 12, 18), session=fake_session, retries=0)
    assert len(albums) == 1
    assert albums[0].artist == "Indie Band"
    assert albums[0].title == "Echoes in Rain"
    assert "indie rock" in albums[0].tags


def test_fetch_indie_alt_friday_albums_handles_503_gracefully():
    fake_resp = MagicMock()
    fake_resp.status_code = 503
    fake_session = MagicMock()
    fake_session.get.return_value = fake_resp

    albums = fetch_indie_alt_friday_albums(target_friday=date(2026, 12, 18), session=fake_session, retries=0)
    assert albums == []
