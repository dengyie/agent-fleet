import concurrent.futures
import json
import sqlite3
import threading

import pytest

from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.infrastructure.transcript_repository import TranscriptRepository
from tests.test_transcript_repository import _event, _key


def test_composed_hub_disables_duplicate_raw_by_default(tmp_path):
    app = create_app(FleetConfig.from_root(
        tmp_path, session_repositories_enabled=True, session_encryption_raw=_key()))
    repo = app.extensions['fleet']['repositories']['transcript']
    result = repo.ingest(_event(text='recent context'))
    assert result.accepted and not result.raw_written
    assert repo.read_redacted('sess_t5_tr1')[0]['cursor'] > 0
    assert repo.contiguous_sequence('sess_t5_tr1') == 1


def test_composed_hub_explicit_diagnostic_opt_in(tmp_path):
    app = create_app(FleetConfig.from_root(
        tmp_path, session_repositories_enabled=True, session_encryption_raw=_key(),
        session_raw_capture_enabled=True))
    repo = app.extensions['fleet']['repositories']['transcript']
    assert repo.ingest(_event(text='diagnostic')).raw_written


def test_disabled_writes_keep_existing_restricted_raw_readable(tmp_path, monkeypatch):
    path = tmp_path / 'transcripts'
    old = TranscriptRepository(path, key=_key())
    old.init()
    assert old.ingest(_event(text='previous')).raw_written
    repo = TranscriptRepository(path, key=_key(), raw_capture_enabled=False)
    repo.init()
    monkeypatch.setattr(repo, '_encrypt_raw', lambda *args: pytest.fail('encryption was unnecessary'))
    assert not repo.ingest(_event(seq=2, text='current')).raw_written
    assert repo.read_raw('sess_t5_tr1', 'evt_001', actor='operator')['payload']['text'] == 'previous'
    assert repo.contiguous_sequence('sess_t5_tr1') == 2


def test_database_raw_quota_is_atomic_across_sessions(tmp_path):
    path = tmp_path / 'transcripts'
    probe = TranscriptRepository(tmp_path / 'measure', key=_key())
    probe.init()
    events = [_event(session_id=f'sess_{i}', text='shared budget') for i in range(2)]
    assert probe.ingest(events[0]).raw_written
    with sqlite3.connect(probe.db_path) as conn:
        size = conn.execute('SELECT length(nonce_ciphertext) FROM raw_events').fetchone()[0]
    repo = TranscriptRepository(path, key=_key(), max_total_raw_bytes=size)
    repo.init()
    barrier = threading.Barrier(2)

    def ingest(event):
        writer = TranscriptRepository(path, key=_key(), max_total_raw_bytes=size)
        barrier.wait(timeout=5)
        return writer.ingest(event)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(ingest, events))
    assert all(result.accepted for result in results)
    assert sum(result.raw_written for result in results) == 1
    assert [r.reason for r in results].count('raw_quota_exceeded') == 1
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT SUM(total) FROM raw_bytes').fetchone()[0] <= size
        assert conn.execute('SELECT COUNT(*) FROM redacted_events').fetchone()[0] == 2
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_failed_optional_total_accounting_does_not_reject_public_event(tmp_path, monkeypatch):
    repo = TranscriptRepository(tmp_path / 'transcripts', key=_key())
    repo.init()
    original = repo._raw_store_bytes

    def accounting(conn, session_id=None):
        if session_id is None:
            raise sqlite3.OperationalError('fixture total unavailable')
        return original(conn, session_id)

    monkeypatch.setattr(repo, '_raw_store_bytes', accounting)
    result = repo.ingest(_event(text='public context survives'))
    assert result.accepted and not result.raw_written
    assert result.reason == 'raw_write_failed'
    assert repo.contiguous_sequence('sess_t5_tr1') == 1


def test_utf8_storage_preserves_event_and_legacy_duplicate_identity(tmp_path):
    repo = TranscriptRepository(tmp_path / 'transcripts', key=_key())
    repo.init()
    event = _event(kind='source_record', text='中文🙂' * 100)
    assert repo.ingest(event).accepted
    with sqlite3.connect(repo.db_path) as conn:
        stored = conn.execute('SELECT redacted_json FROM redacted_events').fetchone()[0]
        decoded = json.loads(stored)
        legacy = json.dumps(decoded, ensure_ascii=True, separators=(',', ':'))
        assert len(stored.encode()) < len(legacy.encode())
        conn.execute('UPDATE redacted_events SET redacted_json=?', (legacy,))
    before = repo.read_redacted('sess_t5_tr1')[0]['cursor']
    assert repo.ingest(dict(event, sequence=2)).status == 'duplicate'
    assert repo.read_redacted('sess_t5_tr1')[0]['cursor'] == before
    assert repo.read_raw('sess_t5_tr1', 'evt_001', actor='operator')['payload']['text'] == event['payload']['text']


def test_storage_keeps_legacy_lone_surrogate_json_readable(tmp_path):
    repo = TranscriptRepository(tmp_path / 'transcripts', key=_key())
    repo.init()
    event = _event(kind='source_record', text='中文\ud800end')
    assert repo.ingest(event).accepted
    assert repo.read_redacted('sess_t5_tr1')[0]['payload']['text'] == event['payload']['text']


def test_expired_session_retention_removes_its_raw_copy_atomically(tmp_path):
    from hub.infrastructure.platform_retention import PlatformRetention, RetentionPolicy
    repo = TranscriptRepository(tmp_path / 'transcripts', key=_key())
    repo.init()
    repo.ingest(_event(text='old imported context', event_id='evt_old'))
    repo.ingest(_event(text='current context', session_id='sess_recent', event_id='evt_new'))
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("UPDATE redacted_events SET emitted_at='2099-01-01T00:00:00Z' WHERE session_id='sess_recent'")
    retention = PlatformRetention(None, transcript_db=repo.db_path,
        policy=RetentionPolicy(batch_size=1, max_batches=1))
    retention.run(now=2_000_000_000)
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT event_id FROM raw_events').fetchall() == [('evt_new',)]
        assert conn.execute("SELECT total FROM raw_bytes WHERE session_id='sess_t5_tr1'").fetchone()[0] == 0
        assert conn.execute('SELECT event_id FROM redacted_event_order').fetchall() == [('evt_new',)]
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_failed_retention_rolls_back_raw_content_and_byte_counter(tmp_path):
    from hub.infrastructure.platform_retention import PlatformRetention
    repo = TranscriptRepository(tmp_path / 'transcripts', key=_key())
    repo.init()
    repo.ingest(_event(text='retained on failure'))
    with sqlite3.connect(repo.db_path) as conn:
        before = conn.execute('SELECT total FROM raw_bytes').fetchone()[0]
        conn.execute("CREATE TRIGGER reject_prune BEFORE DELETE ON redacted_events "
                     "BEGIN SELECT RAISE(ABORT,'fixture'); END")
    with pytest.raises(sqlite3.IntegrityError):
        PlatformRetention(None, transcript_db=repo.db_path).run(now=2_000_000_000)
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT total FROM raw_bytes').fetchone()[0] == before
        assert conn.execute('SELECT COUNT(*) FROM raw_events').fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM redacted_events').fetchone()[0] == 1


@pytest.mark.parametrize('configured,explicit,expected', [
    ('1', None, True), ('0', None, False), ('1', False, False),
])
def test_production_raw_gate_uses_existing_precedence(tmp_path, monkeypatch, configured, explicit, expected):
    from hub import web
    monkeypatch.setattr(web, 'FLEET_HOME', tmp_path)
    monkeypatch.setenv('AGENT_FLEET_SESSION_RAW_CAPTURE_ENABLED', configured)
    app = web.make_app(
        require_token=False, session_repositories_enabled=True,
        session_encryption_raw=_key(), session_raw_capture_enabled=explicit,
    )
    repo = app.extensions['fleet']['repositories']['transcript']
    assert repo.ingest(_event(text='gate fixture')).raw_written is expected
