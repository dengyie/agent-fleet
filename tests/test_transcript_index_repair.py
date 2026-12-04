import json
from unittest.mock import patch
import sqlite3
from contextlib import closing

import pytest

from hub.infrastructure.transcript_repository import TranscriptRepository
from tools.session.transcript_repair import repair_indexes
from test_transcript_repository import _event


def fixture(tmp_path):
    repo = TranscriptRepository(tmp_path / 'transcripts')
    repo.init()
    event = _event(1)
    repo.ingest(event)
    with closing(sqlite3.connect(repo.db_path)) as db:
        db.execute("INSERT INTO redacted_event_order(session_id,event_id) VALUES('orphan-session','missing')")
        db.execute("INSERT INTO delivery_receipts VALUES('orphan-session','node','stream',50,'missing')")
        db.commit()
        with closing(sqlite3.connect(tmp_path / 'snapshot')) as backup:
            db.backup(backup)
    return repo, event, tmp_path / 'snapshot', tmp_path / 'progress.json'


def test_repair_removes_only_backed_orphan_indexes_and_keeps_bodies_and_cursors(tmp_path):
    repo, event, backup, state = fixture(tmp_path)
    before = repo.read_redacted(event['session_id'])
    with sqlite3.connect(repo.db_path) as db:
        sequence = db.execute("SELECT seq FROM sqlite_sequence WHERE name='redacted_event_order'").fetchone()[0]
    result = repair_indexes(repo.db_path, backup, state, batch_size=1)
    assert result['complete']
    assert result['removed'] == {'redacted_event_order': 1, 'delivery_receipts': 1}
    assert result['transcript_bodies_deleted'] == result['original_cursors_renumbered'] == 0
    assert repo.read_redacted(event['session_id']) == before
    with sqlite3.connect(repo.db_path) as db:
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
        assert db.execute("SELECT seq FROM sqlite_sequence WHERE name='redacted_event_order'").fetchone()[0] == sequence
    assert repair_indexes(repo.db_path, backup, state)['removed'] == result['removed']
    with sqlite3.connect(backup) as db:
        assert len(db.execute('PRAGMA foreign_key_check').fetchall()) == 2


def test_unbacked_or_restored_parent_indexes_are_preserved(tmp_path):
    repo, event, backup, state = fixture(tmp_path)
    with sqlite3.connect(repo.db_path) as db:
        db.execute("INSERT INTO redacted_event_order(session_id,event_id) VALUES('new','no-snapshot')")
        db.execute("UPDATE redacted_event_order SET event_id='changed' WHERE session_id='orphan-session'")
    result = repair_indexes(repo.db_path, backup, state)
    assert result['removed']['redacted_event_order'] == 0
    assert repo.read_redacted(event['session_id'])


def test_failure_rolls_back_batch_and_can_resume_from_original_state(tmp_path):
    repo, event, backup, state = fixture(tmp_path)
    with sqlite3.connect(repo.db_path) as db:
        db.execute("CREATE TRIGGER fail_repair BEFORE DELETE ON redacted_event_order BEGIN SELECT RAISE(ABORT,'private failure'); END")
    with pytest.raises(sqlite3.IntegrityError):
        repair_indexes(repo.db_path, backup, state)
    assert not state.exists()
    with sqlite3.connect(repo.db_path) as db:
        assert db.execute('SELECT COUNT(*) FROM redacted_event_order').fetchone()[0] == 2
        db.execute('DROP TRIGGER fail_repair')
    assert repair_indexes(repo.db_path, backup, state)['removed']['redacted_event_order'] == 1


def test_repair_rejects_same_database_or_unrelated_progress(tmp_path):
    repo, event, backup, state = fixture(tmp_path)
    with pytest.raises(ValueError, match='invalid_repair_paths'):
        repair_indexes(repo.db_path, repo.db_path, state)
    state.write_text(json.dumps({'version': 1, 'database': 'different'}))
    with pytest.raises(ValueError, match='invalid_repair_state'):
        repair_indexes(repo.db_path, backup, state)


def test_parent_restored_after_snapshot_is_preserved(tmp_path):
    repo, event, backup, state = fixture(tmp_path)
    # Model restoration of a parent while its original order identity survives.
    with sqlite3.connect(repo.db_path) as db:
        db.execute('DROP TRIGGER trg_redacted_ingestion')
        db.execute("INSERT INTO redacted_events SELECT 'orphan-session','missing',stream_id,machine_id,"
                   "50,kind,capture_quality,emitted_at,redacted_json FROM redacted_events LIMIT 1")
    result = repair_indexes(repo.db_path, backup, state, batch_size=1)
    assert result['removed'] == {'redacted_event_order': 0, 'delivery_receipts': 0}
    with sqlite3.connect(repo.db_path) as db:
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []


def test_state_write_loss_can_restart_without_deleting_live_rows(tmp_path):
    repo, event, backup, state = fixture(tmp_path)
    before = repo.read_redacted(event['session_id'])
    with patch('tools.session.transcript_repair.atomic_private_json', side_effect=OSError('disk full')):
        with pytest.raises(OSError):
            repair_indexes(repo.db_path, backup, state)
    assert not state.exists()
    assert repair_indexes(repo.db_path, backup, state)['complete']
    assert repo.read_redacted(event['session_id']) == before
    with sqlite3.connect(repo.db_path) as db:
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []


def test_resume_stops_at_batch_and_rejects_mutated_snapshot_or_bad_position(tmp_path):
    repo, event, backup, state = fixture(tmp_path)
    from tools.runner_source import atomic_private_json
    def stop_after_commit(path, value):
        atomic_private_json(path, value)
        raise OSError('maintenance interrupted')
    with patch('tools.session.transcript_repair.atomic_private_json', side_effect=stop_after_commit):
        with pytest.raises(OSError):
            repair_indexes(repo.db_path, backup, state, batch_size=1)
    saved = json.loads(state.read_text())
    assert saved['scanned'] == 1 and not saved['order_done']
    invalid = {**saved, 'receipt_after': ['', 'invalid', '', '']}
    state.write_text(json.dumps(invalid), encoding='utf-8')
    with pytest.raises(ValueError, match='invalid_repair_state'):
        repair_indexes(repo.db_path, backup, state)
    state.write_text(json.dumps(saved), encoding='utf-8')
    assert repair_indexes(repo.db_path, backup, state, batch_size=1)['complete']
    with closing(sqlite3.connect(backup)) as db:
        db.execute("DELETE FROM delivery_receipts WHERE session_id='orphan-session'")
        db.commit()
    with pytest.raises(ValueError, match='invalid_repair_state'):
        repair_indexes(repo.db_path, backup, state)


def test_repair_rejects_snapshot_with_uncheckpointed_writes(tmp_path):
    repo, event, backup, state = fixture(tmp_path)
    with closing(sqlite3.connect(backup)) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute("DELETE FROM delivery_receipts WHERE session_id='orphan-session'")
        db.commit()
        with pytest.raises(ValueError, match='repair_snapshot_not_standalone'):
            repair_indexes(repo.db_path, backup, state)


def test_live_writer_lock_returns_resumable_result(tmp_path):
    repo, event, backup, state = fixture(tmp_path)
    with closing(sqlite3.connect(repo.db_path)) as db:
        db.execute('BEGIN IMMEDIATE')
        result = repair_indexes(repo.db_path, backup, state, budget_s=.01)
        assert not result['complete']
        assert result['removed'] == {'redacted_event_order': 0, 'delivery_receipts': 0}
    assert repair_indexes(repo.db_path, backup, state)['complete']


def test_repair_preserves_evicted_native_cache_and_original_event_identity(tmp_path):
    from test_native_history_cache import capture
    cfg, client, repo, sid, native = capture(tmp_path)
    repo.evict_native_payloads(now=10**10, keep_events=0)
    before = repo.read_redacted(sid)
    assert any(row.get('content_state') == 'on_node' for row in before)
    backup = tmp_path / 'snapshot'
    with closing(sqlite3.connect(repo.db_path)) as db:
        db.execute("INSERT INTO redacted_event_order(session_id,event_id) VALUES('orphan','missing')")
        db.commit()
        with closing(sqlite3.connect(backup)) as snapshot:
            db.backup(snapshot)
    result = repair_indexes(repo.db_path, backup, tmp_path / 'progress.json')
    assert result['removed']['redacted_event_order'] == 1
    assert repo.read_redacted(sid) == before
