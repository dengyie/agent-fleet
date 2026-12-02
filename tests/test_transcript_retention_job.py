import threading
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from flask import Flask
import pytest

from hub.bootstrap import create_app, start_background_jobs
from hub.config import FleetConfig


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
