"""Tests for article metadata parsing."""

from __future__ import annotations

from music_radar.models import Article
from music_radar.parser import parse_article_metadata


def test_parses_action_headline():
    art = Article(
        source_id="stereogum",
        source_name="Stereogum",
        title='Waxahatchee Shares New Single "Right Back to It"',
        url="https://stereogum.com/1",
        published_at=None,
    )
    parse_article_metadata(art)
    assert art.artist == "Waxahatchee"
    assert art.release_title == "Right Back to It"
    assert art.release_kind == "single"


def test_parses_separator_and_score_and_notable_tag():
    art = Article(
        source_id="pitchfork_albums",
        source_name="Pitchfork",
        title="MJ Lenderman: Manning Fireworks Album Review",
        url="https://pitchfork.com/1",
        published_at=None,
        summary="Best New Music. We gave it 8.8/10.",
        categories=["Best New Album"],
    )
    parse_article_metadata(art)
    assert art.artist == "MJ Lenderman"
    assert art.release_title == "Manning Fireworks"
    assert art.release_kind == "album"
    assert art.review_score == 8.8
    assert "Best New Album" in art.notable_tags
    assert "Best New Music" in art.notable_tags


def test_parses_pitchfork_slug_artist():
    art = Article(
        source_id="pitchfork_albums",
        source_name="Pitchfork",
        title="Wildflower",
        url="https://pitchfork.com/reviews/albums/joanne-robertson-wildflower/",
        published_at=None,
        categories=["Reviews / Albums"],
    )
    parse_article_metadata(art)
    assert art.artist == "Joanne Robertson"
    assert art.release_title == "Wildflower"

