"""Tests for compilation, old-release, and non-release exemption rules."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from music_radar.filters import (
    FilterConfig,
    check_article_exemptions,
    check_spotify_match_exemptions,
)
from music_radar.models import Article, SpotifyMatch

FILTERS_PATH = Path(__file__).resolve().parents[1] / "config" / "filters.json"


def _load_cfg() -> FilterConfig:
    return FilterConfig.from_dict(json.loads(FILTERS_PATH.read_text(encoding="utf-8")))


def _art(title: str, url: str = "https://example.com/post", summary: str = "", categories: list[str] | None = None) -> Article:
    return Article(
        source_id="test",
        source_name="Test",
        title=title,
        url=url,
        published_at=None,
        summary=summary,
        categories=categories or [],
    )


def test_exempts_compilations():
    cfg = _load_cfg()
    for title in [
        "Various Artists: Soul Jazz Anthology Vol. 4",
        "New Benefit Compilation Features Big Thief and Waxahatchee",
        "The Best Greatest Hits Box Set of the Season",
        "Original Motion Picture Soundtrack Review",
    ]:
        exempt, reason = check_article_exemptions(_art(title), cfg, reference_year=2026)
        assert exempt, f"Expected compilation exemption for: {title}"
        assert reason.startswith("compilation")


def test_exempts_old_releases_and_reissues():
    cfg = _load_cfg()
    for title in [
        "Radiohead Announce 30th Anniversary Deluxe Reissue of OK Computer",
        "Sunday Review: Looking Back at Portishead's Dummy",
        "Classic Album: My Bloody Valentine's Loveless Turns 35",
        "Best New Reissue: Arthur Russell Archival Recordings",
        "Revisiting 1998 Debut Album That Changed Indie Rock",
    ]:
        exempt, reason = check_article_exemptions(_art(title), cfg, reference_year=2026)
        assert exempt, f"Expected old-release exemption for: {title}"
        assert "old_" in reason or "retrospective" in reason


def test_keeps_legitimate_new_releases():
    cfg = _load_cfg()
    for title in [
        'Mitski Shares New Single "Starlight Drift"',
        "Fontaines D.C.: Romance Album Review",
        'Album of the Day: Nubya Garcia, "Odyssey"',
        'Japanese Breakfast Unveils New Song "Honey in Winter"',
    ]:
        exempt, reason = check_article_exemptions(_art(title), cfg, reference_year=2026)
        assert not exempt, f"Did not expect exemption for {title}, got {reason}"


def test_exempts_spotify_compilation_and_old_date():
    comp = SpotifyMatch(
        track_id="1",
        track_uri="spotify:track:1",
        track_name="Song",
        artist_names=["Various Artists"],
        album_id="a1",
        album_name="Indie Mix",
        album_type="compilation",
        release_date="2026-12-10",
        release_date_precision="day",
    )
    exempt, reason = check_spotify_match_exemptions(comp, max_release_age_days=45, today=date(2026, 12, 19))
    assert exempt and reason == "spotify_album_type:compilation"

    old = SpotifyMatch(
        track_id="2",
        track_uri="spotify:track:2",
        track_name="Classic Song",
        artist_names=["The Cure"],
        album_id="a2",
        album_name="Disintegration",
        album_type="album",
        release_date="1989-05-02",
        release_date_precision="day",
    )
    exempt, reason = check_spotify_match_exemptions(old, max_release_age_days=45, today=date(2026, 12, 19))
    assert exempt and reason.startswith("spotify_release_too_old")

    fresh = SpotifyMatch(
        track_id="3",
        track_uri="spotify:track:3",
        track_name="Fresh Song",
        artist_names=["New Artist"],
        album_id="a3",
        album_name="New Album",
        album_type="album",
        release_date="2026-12-12",
        release_date_precision="day",
    )
    exempt, _ = check_spotify_match_exemptions(fresh, max_release_age_days=45, today=date(2026, 12, 19))
    assert not exempt
