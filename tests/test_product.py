"""Public site, setup wizard helpers, notifications, seed radars, digest scheduling."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

from music_radar.pipeline import run_radar
from music_radar.setup_wizard import code_from_callback, update_env_file
from music_radar.site import build_site
from music_radar.storage import StateStore

from test_radar import profile  # noqa: F401
from test_run_radar import env  # noqa: F401


def test_site_publishes_only_opted_in_radars_and_escapes(tmp_path: Path, profile):  # noqa: F811
    store = StateStore(tmp_path / "s.db")
    store.record_added("weekly", [{"track_id": "t1", "track_uri": "u:t1", "track_name": "<script>x</script>",
                                   "artist": "A & B", "why": "2 outlets: \"Pitchfork\""}])
    store.record_added("daily", [{"track_id": "secret", "track_uri": "u:s", "track_name": "Private", "artist": "P"}])
    profile["radars"]["weekly"]["publish"] = True
    profile["site"]["url"] = "https://example.github.io/radar"
    out = tmp_path / "site"
    assert build_site(store, profile, out, {"weekly": "PL1"}) == ["weekly"]
    page = (out / "weekly" / "index.html").read_text()
    assert "<script>x" not in page and "&lt;script&gt;" in page and "A &amp; B" in page
    assert "open.spotify.com/playlist/PL1" in page and "open.spotify.com/track/t1" in page
    assert "from <a href=\"https://www.spotify.com\">Spotify</a>" in page  # attribution
    assert 'og:image" content="https://example.github.io/radar/weekly/card.png' in page
    assert (out / "weekly" / "card.png").stat().st_size > 1000
    assert 'id="gallery"' in page and 'data-topic="music-radar-spotify"' in page and "shareRadar" in page
    assert not (out / "daily").exists() and "Private" not in (out / "index.html").read_text()
    channel = ET.fromstring((out / "weekly" / "feed.xml").read_text()).find("channel")
    assert channel.find("item/title").text == "A & B - <script>x</script>"  # escaped in XML, intact once parsed


def test_env_file_update_keeps_other_lines(tmp_path: Path):
    f = tmp_path / ".env"
    f.write_text("# comment\nSPOTIFY_CLIENT_ID=old\nOTHER=1\n")
    update_env_file(f, {"SPOTIFY_CLIENT_ID": "new", "SPOTIFY_REFRESH_TOKEN": "tok"})
    assert f.read_text() == "# comment\nSPOTIFY_CLIENT_ID=new\nOTHER=1\nSPOTIFY_REFRESH_TOKEN=tok\n"
    assert f.stat().st_mode & 0o077 == 0


def test_callback_parsing():
    assert code_from_callback("/callback?code=abc&state=x") == ("abc", None)
    assert code_from_callback("/callback?error=access_denied") == (None, "access_denied")


def test_notify_sends_to_ntfy_and_webhook(monkeypatch):
    from music_radar import notify as n

    sent = []

    class Ok:
        def raise_for_status(self):
            pass

    monkeypatch.setattr(n.requests, "post", lambda url, **kw: sent.append((url, kw)) or Ok())
    monkeypatch.setenv("NTFY_TOPIC", "my-radar")
    monkeypatch.setenv("NOTIFY_WEBHOOK_URL", "https://hooks.example/x")
    assert n.notify("Digest", "body")
    assert sent[0][0] == "https://ntfy.sh/my-radar" and sent[1][1]["json"]["text"].startswith("**Digest**")
    monkeypatch.delenv("NTFY_TOPIC")
    monkeypatch.delenv("NOTIFY_WEBHOOK_URL")
    assert not n.notify("x", "y")


def test_seed_radar_follows_collaborators(env):  # noqa: F811
    settings, prof, fake = env
    today = date.today().isoformat()

    def t(tid, artists, rd=today):
        return {"id": tid, "uri": f"u:{tid}", "name": tid, "artists": [{"name": a, "id": a.lower()} for a in artists],
                "album": {"id": f"al{tid}", "name": tid, "album_type": "single", "release_date": rd}}

    catalog = {
        "Seed": [t("s1", ["Seed", "Alpha"]), t("s2", ["Seed", "Newfriend"])],
        "Alpha": [t("a_old", ["Alpha"], "2020-01-01"), t("a_new", ["Alpha"])],
        "Newfriend": [t("n1", ["Newfriend"])],
    }
    fake.search_artist_tracks = lambda artist, limit=10: catalog.get(artist, [])
    prof["radars"]["seeded"] = {"type": "seed", "name": "Seeded", "mode": "replace", "lookback_days": 7,
                                "seed_artists": ["Seed"]}
    fake.playlist = []
    result = run_radar(settings, prof, "seeded", refresh_feeds=False)
    by_artist = {s["artist"]: s for s in result["selected"]}
    assert by_artist["Alpha"]["track"] == "a_new"  # newest, not the 2020 track
    assert "covered by" in by_artist["Alpha"]["why"]  # Alpha has press articles in the fixture
    assert by_artist["Newfriend"]["why"].startswith("worked with Seed")


def test_cover_only_on_playlists_the_radar_made(env):  # noqa: F811
    settings, prof, fake = env
    uploads = []
    fake.granted_scopes = {"ugc-image-upload"}
    fake.upload_cover = lambda pid, jpeg: uploads.append(pid)
    run_radar(settings, prof, "weekly", refresh_feeds=False)  # creates the playlist, so it gets a cover
    assert uploads == ["pl1"]
    fake.playlist = []  # give the next run something to write
    run_radar(settings, prof, "weekly", refresh_feeds=False)  # existing playlist, cover not opted in
    assert uploads == ["pl1"]



def test_cover_failure_never_fails_the_run(env):  # noqa: F811
    settings, prof, fake = env
    fake.granted_scopes = {"ugc-image-upload"}

    def boom(pid, jpeg):
        raise RuntimeError("bad image")

    fake.upload_cover = boom
    assert run_radar(settings, prof, "weekly", refresh_feeds=False)["diff"]["add"]


def test_scheduler_reports_digest(tmp_path: Path, capsys):
    import json

    from music_radar.config import ROOT_DIR
    from music_radar.schedule import main

    override = tmp_path / "o.json"
    override.write_text(json.dumps({"digest": {"schedule": {"tz": "UTC", "days": "daily", "hour": 0}},
                                    "scheduler": {"grace_hours": 24}}))
    main(["--profile", str(ROOT_DIR / "config" / "profile.json"), "--override", str(override), "--db", str(tmp_path / "d.db")])
    assert "__digest__" in capsys.readouterr().out.split()
