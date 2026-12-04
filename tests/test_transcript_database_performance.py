"""Real SQLite work bounds for transcript startup and retention."""
from contextlib import closing
import sqlite3
from datetime import datetime, timezone

import pytest

from hub.infrastructure.transcript_repository import TranscriptRepository
from hub.infrastructure.platform_retention import PlatformRetention, RetentionPolicy

NOW = 1_800_000_000
OLD = '2020-01-01T00:00:00Z'
RECENT = datetime.fromtimestamp(NOW, timezone.utc).isoformat()


def repository(tmp_path):
    repo = TranscriptRepository(tmp_path / 'transcripts.db')
    repo.init()
    return repo


def seed(db, session, count, stamp=OLD, *, receipts=False):
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executemany(
            'INSERT INTO redacted_events(session_id,event_id,machine_id,stream_id,'
            'sequence,kind,capture_quality,emitted_at,redacted_json) '
            "VALUES(?,?,'node','stream',?,'assistant_message','structured',?,'{}')",
            ((session, f'event_{i:08}', i + 1, stamp) for i in range(count)))
        if receipts:
            conn.executemany(
                "INSERT INTO delivery_receipts VALUES(?,'node','stream',?,?)",
                ((session, i + 1, f'event_{i:08}') for i in range(count)))


def budget(conn, max_steps=50_000):
    steps = [0]

    def progress():
        steps[0] += 1000
        return int(steps[0] > max_steps)

    conn.set_progress_handler(progress, 1000)
    return steps


def test_warm_startup_does_not_group_all_existing_events(tmp_path, monkeypatch):
    repo = repository(tmp_path)
    seed(repo.db_path, 'large', 30_000)
    connect = repo._connect
    observed = []

    def bounded_connect():
        conn = connect()
        observed.append(budget(conn))
        return conn

    monkeypatch.setattr(repo, '_connect', bounded_connect)
    repo.init()
    assert sum(value[0] for value in observed) <= 50_000


@pytest.mark.parametrize('conflict', [False, True])
def test_missing_stream_index_upgrade_keeps_legacy_identity(tmp_path, conflict):
    repo = repository(tmp_path)
    seed(repo.db_path, 'legacy', 2)
    with closing(sqlite3.connect(repo.db_path)) as conn, conn:
        conn.execute('DROP INDEX uq_redacted_stream_sequence')
        if conflict:
            conn.execute('UPDATE redacted_events SET sequence=1')
        before = conn.execute('SELECT * FROM redacted_event_order ORDER BY cursor').fetchall()
    repo.init()
    with closing(sqlite3.connect(repo.db_path)) as conn:
        assert conn.execute('SELECT * FROM redacted_event_order ORDER BY cursor').fetchall() == before
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name='uq_redacted_stream_sequence'").fetchone()
        assert bool(exists) is not conflict
        assert conn.execute('SELECT COUNT(*) FROM redacted_events').fetchone()[0] == 2


def test_wrong_named_stream_index_is_not_trusted_or_overwritten(tmp_path):
    repo = repository(tmp_path)
    seed(repo.db_path, 'kept', 1)
    with closing(sqlite3.connect(repo.db_path)) as conn, conn:
        conn.execute('DROP INDEX uq_redacted_stream_sequence')
        conn.execute('CREATE INDEX uq_redacted_stream_sequence ON redacted_events(sequence)')
    with pytest.raises(ValueError, match='transcript_stream_index_schema'):
        repo.init()
    with closing(sqlite3.connect(repo.db_path)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM redacted_events').fetchone()[0] == 1
        assert conn.execute("PRAGMA index_info(uq_redacted_stream_sequence)").fetchall() == [(0, 4, 'sequence')]


@pytest.mark.parametrize('version', ['99', 'invalid'])
def test_unknown_transcript_version_is_not_downgraded_on_startup(tmp_path, version):
    repo = repository(tmp_path)
    seed(repo.db_path, 'preserved', 1)
    with closing(sqlite3.connect(repo.db_path)) as conn, conn:
        conn.execute("UPDATE meta SET value=? WHERE key='schema_version'", (version,))
        before = conn.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
    with pytest.raises(ValueError, match='transcript_schema_version'):
        repo.init()
    with closing(sqlite3.connect(repo.db_path)) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == version
        assert conn.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall() == before
        assert conn.execute('SELECT COUNT(*) FROM redacted_events').fetchone()[0] == 1


def test_concurrent_schema_upgrade_is_not_downgraded_between_initializers(tmp_path, monkeypatch):
    repo = repository(tmp_path)
    seed(repo.db_path, 'preserved', 1)
    initialize = repo._init_raw_bytes_counter

    def upgrade_between_initializers(conn):
        initialize(conn)
        with closing(sqlite3.connect(repo.db_path)) as writer, writer:
            writer.execute("UPDATE meta SET value='99' WHERE key='schema_version'")

    monkeypatch.setattr(repo, '_init_raw_bytes_counter', upgrade_between_initializers)
    with pytest.raises(ValueError, match='transcript_schema_version'):
        repo.init()
    with closing(sqlite3.connect(repo.db_path)) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == '99'
        assert conn.execute('SELECT COUNT(*) FROM redacted_events').fetchone()[0] == 1


def test_parent_batch_deletion_does_not_rescan_session_receipts(tmp_path):
    repo = repository(tmp_path)
    seed(repo.db_path, 'large', 30_000, receipts=True)
    with closing(repo._connect()) as conn:
        work = budget(conn)
        conn.execute('BEGIN IMMEDIATE')
        conn.executemany('DELETE FROM redacted_events WHERE session_id=? AND event_id=?',
                         [('large', f'event_{i:08}') for i in range(10)])
        conn.commit()
        assert work[0] <= 50_000
        conn.set_progress_handler(None, 0)
        assert conn.execute('SELECT COUNT(*) FROM delivery_receipts').fetchone()[0] == 29_990
        assert conn.execute('SELECT COUNT(*) FROM redacted_event_order').fetchone()[0] == 29_990
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_receipt_fk_index_upgrades_old_version_without_changing_receipts(tmp_path):
    repo = repository(tmp_path)
    seed(repo.db_path, 'legacy', 5, receipts=True)
    with closing(sqlite3.connect(repo.db_path)) as conn, conn:
        conn.execute('DROP INDEX idx_delivery_receipts_event')
        before = conn.execute('SELECT * FROM delivery_receipts ORDER BY sequence').fetchall()
    repo.init()
    with closing(sqlite3.connect(repo.db_path)) as conn:
        assert conn.execute('SELECT * FROM delivery_receipts ORDER BY sequence').fetchall() == before
        assert [row[2] for row in conn.execute('PRAGMA index_info(idx_delivery_receipts_event)')] == ['session_id', 'event_id']
        assert conn.execute("SELECT value FROM meta WHERE key='delivery_receipts_schema'").fetchone()[0] == '1'


def test_receipt_fk_index_installation_failure_rolls_back(tmp_path):
    repo = repository(tmp_path)
    seed(repo.db_path, 'legacy', 2, receipts=True)
    with closing(sqlite3.connect(repo.db_path)) as conn, conn:
        conn.execute('DROP INDEX idx_delivery_receipts_event')

    class Failing(sqlite3.Connection):
        def execute(self, sql, *args):
            result = super().execute(sql, *args)
            if sql.startswith('CREATE INDEX idx_delivery_receipts_event'):
                raise sqlite3.OperationalError('injected failure after index creation')
            return result

    with closing(sqlite3.connect(repo.db_path, factory=Failing, isolation_level=None)) as conn:
        with pytest.raises(sqlite3.OperationalError):
            repo._init_delivery_receipts(conn)
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='idx_delivery_receipts_event'").fetchone() is None
        assert conn.execute('SELECT COUNT(*) FROM delivery_receipts').fetchone()[0] == 2
    repo.init()


def test_wrong_receipt_fk_index_is_rejected(tmp_path):
    repo = repository(tmp_path)
    with closing(sqlite3.connect(repo.db_path)) as conn, conn:
        conn.execute('DROP INDEX idx_delivery_receipts_event')
        conn.execute('CREATE INDEX idx_delivery_receipts_event ON delivery_receipts(sequence)')
    with pytest.raises(ValueError, match='delivery_receipts_schema'):
        repo.init()


def test_small_retention_batch_does_not_scan_large_active_session(tmp_path, monkeypatch):
    from hub.infrastructure import platform_retention as module
    repo = repository(tmp_path)
    seed(repo.db_path, 'active', 30_000, RECENT)
    seed(repo.db_path, 'expired', 12)
    connect = module.sqlite_connect
    observed = []

    def bounded_connect(*args, **kwargs):
        conn = connect(*args, **kwargs)
        observed.append(budget(conn))
        return conn

    monkeypatch.setattr(module, 'sqlite_connect', bounded_connect)
    retention = PlatformRetention(None, RetentionPolicy(batch_size=5, max_batches=2),
                                  transcript_db=repo.db_path)
    assert retention(now=NOW) == {'redacted_events': 10}
    assert sum(value[0] for value in observed) <= 50_000
    with closing(sqlite3.connect(repo.db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM redacted_events WHERE session_id='active'").fetchone()[0] == 30_000


def test_one_unparseable_timestamp_preserves_whole_session(tmp_path):
    repo = repository(tmp_path)
    seed(repo.db_path, 'uncertain', 2)
    with closing(sqlite3.connect(repo.db_path)) as conn, conn:
        conn.execute("UPDATE redacted_events SET emitted_at='invalid-time' WHERE sequence=2")
    assert PlatformRetention(None, transcript_db=repo.db_path)(now=NOW) == {}
    with closing(sqlite3.connect(repo.db_path)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM redacted_events').fetchone()[0] == 2


@pytest.mark.parametrize('stamp', ['now', 'TODAY', 'invalid', '2020-01-01Tinvalid'])
def test_retention_index_upgrade_retains_relative_and_invalid_dates(tmp_path, stamp):
    repo = repository(tmp_path)
    with closing(sqlite3.connect(repo.db_path)) as conn, conn:
        conn.execute('DROP INDEX idx_redacted_retention_time')
    seed(repo.db_path, 'uncertain', 2)
    with closing(sqlite3.connect(repo.db_path)) as conn, conn:
        conn.execute('UPDATE redacted_events SET emitted_at=? WHERE sequence=2', (stamp,))
    repo.init()
    assert PlatformRetention(None, transcript_db=repo.db_path)(now=NOW) == {}


def test_retention_compares_absolute_times_and_preserves_cutoff_boundary(tmp_path):
    from datetime import timedelta
    repo = repository(tmp_path)
    cutoff = NOW - 30 * 86400
    for sid, delta in [('old', -1), ('equal', 0), ('recent', 1)]:
        value = datetime.fromtimestamp(cutoff + delta, timezone(timedelta(hours=8)))
        seed(repo.db_path, sid, 1, value.isoformat().replace('T', 't'))
    assert PlatformRetention(None, transcript_db=repo.db_path)(now=NOW) == {'redacted_events': 1}
    with closing(sqlite3.connect(repo.db_path)) as conn:
        assert {r[0] for r in conn.execute('SELECT session_id FROM redacted_events')} == {'equal', 'recent'}


def test_retention_rechecks_new_activity_between_committed_batches(tmp_path, monkeypatch):
    repo = repository(tmp_path)
    seed(repo.db_path, 'reactivated', 4)
    retention = PlatformRetention(None, RetentionPolicy(batch_size=2, max_batches=2),
                                  transcript_db=repo.db_path)
    original = retention._batch
    writes = []

    def batch(conn, prune, cutoff, tables):
        result = original(conn, prune, cutoff, tables)
        if prune.__name__ == '_prune_redacted_events' and not writes:
            with closing(sqlite3.connect(repo.db_path)) as writer, writer:
                writer.execute('INSERT INTO redacted_events '
                    "SELECT session_id,'new_activity',stream_id,machine_id,999,kind,capture_quality,?,redacted_json "
                    'FROM redacted_events LIMIT 1', (RECENT,))
            writes.append(True)
        return result

    monkeypatch.setattr(retention, '_batch', batch)
    assert retention(now=NOW) == {'redacted_events': 2}
    with closing(sqlite3.connect(repo.db_path)) as conn:
        assert {r[0] for r in conn.execute('SELECT event_id FROM redacted_events')} == {
            'event_00000002', 'event_00000003', 'new_activity'}


def test_session_scan_continues_past_active_prefix_and_wraps_for_new_sessions(tmp_path):
    repo = repository(tmp_path)
    with closing(sqlite3.connect(repo.db_path)) as conn, conn:
        conn.executemany('INSERT INTO redacted_events(session_id,event_id,sequence,kind,'
                         'capture_quality,emitted_at,redacted_json) '
                         "VALUES(?,'e',1,'assistant_message','structured',?,'{}')",
                         ((f'active_{i:04}', RECENT) for i in range(129)))
    seed(repo.db_path, 'z_expired', 2)
    retention = PlatformRetention(None, RetentionPolicy(batch_size=2, max_batches=1),
                                  transcript_db=repo.db_path)
    assert retention(now=NOW) == {}
    assert retention(now=NOW) == {}
    assert retention(now=NOW) == {'redacted_events': 2}
    seed(repo.db_path, 'a_new_expired', 1)
    assert retention(now=NOW) == {}  # finish the previous sweep and wrap
    assert retention(now=NOW) == {'redacted_events': 1}


def test_failed_batch_keeps_scan_boundary_and_rolls_back_all_deletions(tmp_path):
    repo = repository(tmp_path)
    seed(repo.db_path, 'a_active', 1, RECENT)
    seed(repo.db_path, 'expired', 3)
    retention = PlatformRetention(None, RetentionPolicy(batch_size=3, max_batches=1),
                                  transcript_db=repo.db_path)
    with closing(sqlite3.connect(repo.db_path)) as conn, conn:
        conn.execute("CREATE TRIGGER fail_prune AFTER DELETE ON redacted_events "
                     "WHEN OLD.event_id='event_00000001' BEGIN SELECT RAISE(ABORT,'fixture'); END")
    with pytest.raises(sqlite3.IntegrityError):
        retention(now=NOW)
    with closing(sqlite3.connect(repo.db_path)) as conn, conn:
        assert conn.execute('SELECT COUNT(*) FROM redacted_events').fetchone()[0] == 4
        assert conn.execute('SELECT COUNT(*) FROM redacted_event_order').fetchone()[0] == 4
        conn.execute('DROP TRIGGER fail_prune')
    assert retention(now=NOW) == {'redacted_events': 3}


def test_retention_index_creation_is_atomic_and_wrong_definition_is_rejected(tmp_path):
    from hub.infrastructure import transcript_retention
    repo = repository(tmp_path)
    seed(repo.db_path, 'legacy', 2)
    with closing(sqlite3.connect(repo.db_path)) as conn, conn:
        conn.execute('DROP INDEX idx_redacted_retention_time')

    class Failing(sqlite3.Connection):
        def execute(self, sql, *args):
            result = super().execute(sql, *args)
            if sql == transcript_retention.INDEX_SQL:
                raise sqlite3.OperationalError('injected failure after index creation')
            return result

    with closing(sqlite3.connect(repo.db_path, factory=Failing, isolation_level=None)) as conn:
        with pytest.raises(sqlite3.OperationalError):
            transcript_retention.initialize(conn)
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='idx_redacted_retention_time'").fetchone() is None
        assert conn.execute('SELECT COUNT(*) FROM redacted_events').fetchone()[0] == 2
        conn.execute('CREATE INDEX idx_redacted_retention_time ON redacted_events(sequence)')
    with pytest.raises(ValueError, match='transcript_retention_index_schema'):
        repo.init()
    with pytest.raises(ValueError, match='transcript_retention_index_schema'):
        PlatformRetention(None, transcript_db=repo.db_path)(now=NOW)


@pytest.mark.parametrize('limit', [0, -1, True, '2', 2.5])
def test_invalid_retention_batch_cannot_delete_history(tmp_path, limit):
    repo = repository(tmp_path)
    seed(repo.db_path, 'expired', 3)
    retention = PlatformRetention(None, RetentionPolicy(batch_size=limit, max_batches=1),
                                  transcript_db=repo.db_path)
    with pytest.raises(ValueError, match='invalid_retention_limit'):
        retention(now=NOW)
    with closing(sqlite3.connect(repo.db_path)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM redacted_events').fetchone()[0] == 3


def test_invalid_retention_batch_fails_before_any_database_job(tmp_path, monkeypatch):
    repo = repository(tmp_path)
    retention = PlatformRetention(repo.db_path, RetentionPolicy(batch_size=-1),
                                  transcript_db=repo.db_path)
    monkeypatch.setattr(retention, '_run_jobs',
                        lambda *args: pytest.fail('invalid limit reached a database job'))
    with pytest.raises(ValueError, match='invalid_retention_limit'):
        retention(now=NOW)


def test_transcript_retention_caps_each_transaction_at_1000_events(tmp_path):
    repo = repository(tmp_path)
    seed(repo.db_path, 'expired', 1005)
    retention = PlatformRetention(None, RetentionPolicy(batch_size=10000, max_batches=1),
                                  transcript_db=repo.db_path)
    assert retention(now=NOW)['redacted_events'] == 1000
    with closing(sqlite3.connect(repo.db_path)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM redacted_events').fetchone()[0] == 5
