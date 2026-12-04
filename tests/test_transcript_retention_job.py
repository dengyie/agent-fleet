import json
import sqlite3
import threading
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from flask import Flask
import pytest

from hub.bootstrap import create_app, start_background_jobs
from hub.config import FleetConfig
from hub.infrastructure.transcript_repository import TranscriptRepository


def _retention_callback(monkeypatch, transcript):
    import hub.application.reconciliation_service as reconciliation

    callbacks = []
    monkeypatch.setattr(reconciliation, "start_reconciliation", lambda *a, **k: threading.Event())
    monkeypatch.setattr(reconciliation, "start_lease_reconciler", lambda *a, **k: threading.Event())

    def record(callback, **kwargs):
        callbacks.append(callback)
        return threading.Event()

    monkeypatch.setattr(reconciliation, "start_transcript_retention", record)
    app = Flask(__name__)
    app.extensions["fleet"] = {
        "config": SimpleNamespace(session_repositories_enabled=True),
        "repositories": {"transcript": transcript},
        "services": {"reconciliation": SimpleNamespace(
            reconcile_observation=lambda: None, reconcile_leases=lambda: None)},
    }
    start_background_jobs(app)
    return callbacks[0]


def test_pressure_retention_uses_existing_two_day_raw_window(monkeypatch):
    transcript = RecordingTranscriptRepository()
    transcript.storage_metrics = lambda: {"free_bytes": 1024 ** 3, "reusable_bytes": 0}
    callback = _retention_callback(monkeypatch, transcript)
    before = datetime.now(timezone.utc).timestamp()
    assert callback() == 0
    horizon = datetime.fromisoformat(transcript.calls[0].replace("Z", "+00:00")).timestamp()
    assert 12 * 86400 <= horizon - before <= 12 * 86400 + 5


def test_pressure_retention_yields_after_bounded_full_batches(monkeypatch):
    transcript = RecordingTranscriptRepository()
    transcript.storage_metrics = lambda: {"free_bytes": 1024 ** 3, "reusable_bytes": 0}
    sizes = []

    def purge(*, now, limit):
        sizes.append(limit)
        return [None] * limit

    transcript.purge_expired_raw = purge
    assert _retention_callback(monkeypatch, transcript)() == 200_000
    assert sizes == [1000] * 200


def test_pressure_retention_surfaces_failed_purge_for_retry(monkeypatch):
    transcript = RecordingTranscriptRepository()

    def purge(**kwargs):
        raise RuntimeError("store_unavailable")

    transcript.purge_expired_raw = purge
    with pytest.raises(RuntimeError, match="store_unavailable"):
        _retention_callback(monkeypatch, transcript)()


def test_pressure_retention_retries_sqlite_locked_errors(monkeypatch):
    transcript = RecordingTranscriptRepository()
    attempts = []
    sleeps = []

    def purge(**kwargs):
        attempts.append(kwargs)
        if len(attempts) < 4:
            try:
                raise sqlite3.OperationalError("database is locked")
            except sqlite3.OperationalError as exc:
                raise RuntimeError("store_unavailable") from exc
        return []

    transcript.purge_expired_raw = purge
    monkeypatch.setattr("hub.bootstrap.time.sleep", sleeps.append)
    assert _retention_callback(monkeypatch, transcript)() == 0
    assert len(attempts) == 4
    assert sleeps == [0.5, 1.0, 2.0]


def test_pressure_retention_does_not_retry_non_lock_sqlite_errors(monkeypatch):
    transcript = RecordingTranscriptRepository()
    attempts = []
    sleeps = []

    def purge(**kwargs):
        attempts.append(kwargs)
        try:
            raise sqlite3.OperationalError("disk I/O error")
        except sqlite3.OperationalError as exc:
            raise RuntimeError("store_unavailable") from exc

    transcript.purge_expired_raw = purge
    monkeypatch.setattr("hub.bootstrap.time.sleep", sleeps.append)
    with pytest.raises(RuntimeError, match="store_unavailable"):
        _retention_callback(monkeypatch, transcript)()
    assert len(attempts) == 1
    assert sleeps == []


def test_pressure_retention_bounds_retries_when_sqlite_stays_locked(monkeypatch):
    transcript = RecordingTranscriptRepository()
    attempts = []
    sleeps = []

    def purge(**kwargs):
        attempts.append(kwargs)
        try:
            raise sqlite3.OperationalError("database is locked")
        except sqlite3.OperationalError as exc:
            raise RuntimeError("store_unavailable") from exc

    transcript.purge_expired_raw = purge
    monkeypatch.setattr("hub.bootstrap.time.sleep", sleeps.append)
    with pytest.raises(RuntimeError, match="store_unavailable"):
        _retention_callback(monkeypatch, transcript)()
    assert len(attempts) == 4
    assert sleeps == [0.5, 1.0, 2.0]


@pytest.mark.parametrize("metrics,remaining", [
    ({"free_bytes": 10 * 1024 ** 3, "reusable_bytes": 1024 ** 3}, {1, 2}),
    ({"free_bytes": 1024 ** 3, "reusable_bytes": 1024 ** 3}, {1}),
    ({"free_bytes": 10 * 1024 ** 3, "reusable_bytes": 0}, {1}),
])
def test_retention_callback_preserves_recent_raw_and_all_redacted_sqlite_events(
        tmp_path, monkeypatch, metrics, remaining):
    transcript = TranscriptRepository(tmp_path / "transcripts.db", key=b"k" * 32)
    transcript.init()
    now = datetime.now(timezone.utc)
    for sequence, age_days in enumerate((1, 3, 20), start=1):
        event = {
            "schema_version": 1, "event_id": f"evt_retention_{sequence}",
            "session_id": "sess_retention", "machine_id": "mac-retention",
            "stream_id": "stream_retention", "sequence": sequence,
            "kind": "assistant_message", "capture_quality": "structured",
            "emitted_at": "2026-01-01T00:00:00Z",
            "payload": {"text": f"retained conversation {sequence}", "is_complete": True},
        }
        assert transcript.ingest(event).raw_written
        expiry = (now + timedelta(days=14 - age_days)).isoformat().replace("+00:00", "Z")
        with sqlite3.connect(transcript.db_path) as connection:
            connection.execute("UPDATE raw_events SET retention_until=? WHERE sequence=?",
                               (expiry, sequence))
    identities = [(row["event_id"], row["cursor"])
                  for row in transcript.read_redacted("sess_retention")]
    monkeypatch.setattr(transcript, "storage_metrics", lambda: metrics)
    assert _retention_callback(monkeypatch, transcript)() == 3 - len(remaining)
    assert [(row["event_id"], row["cursor"])
            for row in transcript.read_redacted("sess_retention")] == identities
    with sqlite3.connect(transcript.db_path) as connection:
        assert {row[0] for row in connection.execute("SELECT sequence FROM raw_events")} == remaining
        actual_bytes = connection.execute(
            "SELECT COALESCE(SUM(length(nonce_ciphertext)),0) FROM raw_events").fetchone()[0]
        assert connection.execute("SELECT total FROM raw_bytes WHERE session_id=?",
                                  ("sess_retention",)).fetchone()[0] == actual_bytes
        assert connection.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    audits = [row for row in transcript.read_audit() if row["action"] == "raw_purge"]
    assert len(audits) == 1 and audits[0]["removed"] == 3 - len(remaining)
    assert "retained conversation" not in json.dumps(audits)
    assert "evt_retention" not in json.dumps(audits)


def test_missing_storage_telemetry_uses_normal_retention(monkeypatch):
    transcript = RecordingTranscriptRepository()

    def unavailable():
        raise OSError("fixture telemetry unavailable")

    transcript.storage_metrics = unavailable
    before = datetime.now(timezone.utc).timestamp()
    assert _retention_callback(monkeypatch, transcript)() == 0
    horizon = datetime.fromisoformat(transcript.calls[0].replace("Z", "+00:00")).timestamp()
    assert 0 <= horizon - before <= 5


def test_pressure_never_extends_shorter_configured_retention(monkeypatch):
    transcript = RecordingTranscriptRepository()
    transcript.raw_retention_days = 1
    transcript.storage_metrics = lambda: {"free_bytes": 0}
    before = datetime.now(timezone.utc).timestamp()
    assert _retention_callback(monkeypatch, transcript)() == 0
    horizon = datetime.fromisoformat(transcript.calls[0].replace("Z", "+00:00")).timestamp()
    assert 0 <= horizon - before <= 5


class RecordingTranscriptRepository:
    raw_retention_days = 14

    def __init__(self):
        self.called = threading.Event()
        self.calls = []

    def storage_metrics(self):
        return {"free_bytes": 10 * 1024 ** 3, "reusable_bytes": 1024 ** 3}

    def purge_expired_raw(self, *, now, limit):
        self.calls.append(now)
        self.called.set()
        return []


class TranscriptRetentionJobTests(unittest.TestCase):
    def test_enabled_transcript_store_starts_a_stoppable_retention_job(self):
        transcript = RecordingTranscriptRepository()
        config = FleetConfig.from_root(
            self._root(),
            session_repositories_enabled=True,
            session_encryption_raw=b"k" * 32,
        )
        app = create_app(config, repositories={"transcript": transcript})

        jobs = start_background_jobs(
            app, reconcile_interval_s=3600, lease_reconciler_interval_s=3600)
        try:
            self.assertIn("transcript_retention", jobs)
            self.assertTrue(transcript.called.wait(timeout=2))
            self.assertEqual(len(transcript.calls), 1)
            self.assertTrue(transcript.calls[0].endswith("Z"))
        finally:
            for stop in jobs.values():
                stop.set()

    def test_disabled_transcript_store_does_not_start_retention(self):
        transcript = RecordingTranscriptRepository()
        app = create_app(
            FleetConfig.from_root(self._root()),
            repositories={"transcript": transcript},
        )
        jobs = start_background_jobs(
            app, reconcile_interval_s=3600, lease_reconciler_interval_s=3600)
        try:
            self.assertNotIn("transcript_retention", jobs)
            self.assertFalse(transcript.called.wait(timeout=0.1))
        finally:
            for stop in jobs.values():
                stop.set()

    def _root(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        return Path(root.name)


if __name__ == "__main__":
    unittest.main()
