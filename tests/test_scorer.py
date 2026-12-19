"""Tests for weekly cross-site mention scoring."""

from __future__ import annotations

from datetime import datetime, timezone

from music_radar.models import Article
from music_radar.scorer import rank_weekly_releases


def test_ranks_multi_site_and_notable_releases_higher():
    now = datetime.now(timezone.utc)
    articles = [
        Article(
            source_id="pitchfork_albums",
            source_name="Pitchfork",
            title="Artist A: Great Album",
            url="https://pitchfork.com/a",
            published_at=now,
            artist="Artist A",
            release_title="Great Album",
            release_kind="album",
            notable_tags=["Best New Album"],
            review_score=8.7,
        ),
        Article(
            source_id="stereogum",
            source_name="Stereogum",
            title="Artist A: Great Album",
            url="https://stereogum.com/a",
            published_at=now,
            artist="Artist A",
            release_title="Great Album",
            release_kind="album",
            notable_tags=["Album of the Week"],
        ),
        Article(
            source_id="kexp_read",
            source_name="KEXP",
            title="Artist A - Great Album",
            url="https://kexp.org/a",
            published_at=now,
            artist="Artist A",
            release_title="Great Album",
            release_kind="album",
        ),
        Article(
            source_id="paste_music",
            source_name="Paste Magazine",
            title="Artist B: Single Post",
            url="https://paste.com/b",
            published_at=now,
            artist="Artist B",
            release_title="Single Post",
            release_kind="single",
        ),
        Article(
            source_id="pitchfork_albums",
            source_name="Pitchfork",
            title="Old Band: Classic Reissue",
            url="https://pitchfork.com/old",
            published_at=now,
            artist="Old Band",
            release_title="Classic Reissue",
            is_exempt=True,
            exempt_reason="old_release",
        ),
    ]

    ranked = rank_weekly_releases(articles, top_n=10)
    assert len(ranked) == 2
    assert ranked[0].artist == "Artist A"
    assert len(ranked[0].unique_sources) == 3
    assert ranked[0].score > ranked[1].score
    assert all(r.artist != "Old Band" for r in ranked)
