"""Tests for top anticipated albums selection and most-listened track picking."""

from __future__ import annotations

from datetime import datetime, timezone

from music_radar.models import Article
from music_radar.pipeline import _rank_anticipated_album_candidates
from music_radar.spotify import SpotifyClient


def test_get_most_popular_track_on_album_picks_highest_popularity():
    client = SpotifyClient("id", "secret", "refresh")

    def fake_request(method, path, **kwargs):
        if path == "/tracks":
            assert kwargs["params"]["ids"] == "t1,t2,t3"
            return {
                "tracks": [
                    {
                        "id": "t1",
                        "uri": "spotify:track:t1",
                        "name": "Intro",
                        "track_number": 1,
                        "popularity": 35,
                        "artists": [{"name": "Band"}],
                        "external_urls": {"spotify": "https://open.spotify.com/track/t1"},
                    },
                    {
                        "id": "t2",
                        "uri": "spotify:track:t2",
                        "name": "Hit Single",
                        "track_number": 2,
                        "popularity": 82,
                        "artists": [{"name": "Band"}],
                        "external_urls": {"spotify": "https://open.spotify.com/track/t2"},
                    },
                    {
                        "id": "t3",
                        "uri": "spotify:track:t3",
                        "name": "Outro",
                        "track_number": 3,
                        "popularity": 40,
                        "artists": [{"name": "Band"}],
                        "external_urls": {"spotify": "https://open.spotify.com/track/t3"},
                    },
                ]
            }
        if path.endswith("/tracks"):
            return {
                "items": [
                    {"id": "t1", "uri": "spotify:track:t1", "name": "Intro", "artists": [{"name": "Band"}]},
                    {"id": "t2", "uri": "spotify:track:t2", "name": "Hit Single", "artists": [{"name": "Band"}]},
                    {"id": "t3", "uri": "spotify:track:t3", "name": "Outro", "artists": [{"name": "Band"}]},
                ]
            }
        raise AssertionError(f"Unexpected request: {method} {path}")

    client._request = fake_request  # type: ignore[method-assign]
    album = {
        "id": "alb1",
        "name": "Big Album",
        "album_type": "album",
        "release_date": "2026-12-18",
        "release_date_precision": "day",
    }
    match = client.get_most_popular_track_on_album(album)
    assert match is not None
    assert match.track_id == "t2"
    assert match.track_name == "Hit Single"
    assert match.popularity == 82


def test_rank_anticipated_album_candidates_excludes_singles_and_exempt():
    now = datetime.now(timezone.utc)
    articles = [
        Article(
            source_id="pitchfork_albums",
            source_name="Pitchfork",
            title="Artist One: Huge LP",
            url="https://pitchfork.com/1",
            published_at=now,
            artist="Artist One",
            release_title="Huge LP",
            release_kind="album",
            notable_tags=["Best New Album"],
        ),
        Article(
            source_id="stereogum",
            source_name="Stereogum",
            title="Artist Two: Lead Single",
            url="https://stereogum.com/2",
            published_at=now,
            artist="Artist Two",
            release_title="Lead Single",
            release_kind="single",
        ),
        Article(
            source_id="consequence",
            source_name="Consequence",
            title="Various Artists: Comp",
            url="https://consequence.net/3",
            published_at=now,
            artist="Various Artists",
            release_title="Comp",
            release_kind="album",
            is_exempt=True,
            exempt_reason="compilation",
        ),
    ]
    ranked = _rank_anticipated_album_candidates(articles, {"pitchfork_albums": 1.2})
    assert len(ranked) == 1
    assert ranked[0].artist == "Artist One"
    assert ranked[0].release_title == "Huge LP"
