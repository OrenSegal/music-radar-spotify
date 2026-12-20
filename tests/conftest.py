import pytest


@pytest.fixture(autouse=True)
def no_signal_network(monkeypatch):
    """Radio, ListenBrainz and MusicBrainz lookups return nothing in tests unless a test patches them."""
    monkeypatch.setattr("music_radar.signals._get", lambda *a, **k: None)
    monkeypatch.setattr("music_radar.signals.time.sleep", lambda s: None)
