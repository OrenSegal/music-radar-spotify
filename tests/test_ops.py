"""Server operation: the run-due lock and the health check."""

import fcntl
import sqlite3
from datetime import datetime, timedelta, timezone

from music_radar.cli import HEARTBEAT, main
from music_radar.storage import StateStore


def test_second_run_due_skips_while_locked(tmp_path, monkeypatch, capsys):
    db = tmp_path / "radar.db"
    monkeypatch.setenv("STATE_DB_PATH", str(db))
    with open(db.with_suffix(".lock"), "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert main(["run-due"]) == 0
    assert "still running" in capsys.readouterr().err
    assert HEARTBEAT not in StateStore(db).last_runs()


def test_health_fails_when_run_due_is_stale(tmp_path, monkeypatch, capsys):
    db = tmp_path / "radar.db"
    monkeypatch.setenv("STATE_DB_PATH", str(db))
    store = StateStore(db)
    assert main(["health"]) == 1  # never ran
    old = (datetime.now(timezone.utc) - timedelta(hours=4)).isoformat()
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO radar_runs (radar, ran_at, added, removed, user_removed) VALUES (?, ?, 0, 0, 0)", (HEARTBEAT, old))
    assert main(["health"]) == 1
    store.record_run(HEARTBEAT, 0, 0, 0)
    assert main(["health"]) == 0
    assert "STALE" not in capsys.readouterr().out.splitlines()[-1]
