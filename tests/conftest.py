import pytest


@pytest.fixture(autouse=True)
def no_signal_network(monkeypatch):
    """Radio, ListenBrainz and MusicBrainz lookups return nothing in tests unless a test patches them."""
    monkeypatch.setattr("music_radar.signals._get", lambda *a, **k: None)
    monkeypatch.setattr("music_radar.signals.time.sleep", lambda s: None)


@pytest.fixture(autouse=True)
def approve_new_playlists(request, monkeypatch):
    """Most tests create playlists freely; tests marked @pytest.mark.approval exercise the real approval gate."""
    if request.node.get_closest_marker("approval"):
        return
    from music_radar import pipeline, storage

    monkeypatch.setattr(pipeline, "needs_approval", lambda *a, **k: False)
    monkeypatch.setattr(storage, "needs_approval", lambda *a, **k: False)


def pytest_configure(config):
    config.addinivalue_line("markers", "approval: use the real new-playlist approval gate")
