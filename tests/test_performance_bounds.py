"""Work/memory bounds, measured with SQLite VM steps and real encrypted spools."""
import gc
import json
import sqlite3
import threading
import tracemalloc
from types import SimpleNamespace

import pytest

from hub.infrastructure.session_repository import SessionRepository
from hub.infrastructure.transcript_repository import TranscriptRepository
from tools.session import spool as spool_module
from tools.session.spool import LocalSpool
from tools.session.uploader import SessionUploader
from tests.test_review_node_perf import _event


def _directory(tmp_path):
    repo = SessionRepository(tmp_path / 'sessions.db')
    repo.init()
    with sqlite3.connect(repo.db_path) as conn:
        conn.executemany('INSERT INTO sessions(session_id,machine_id,started_at) VALUES(?,?,?)',
                         ((f's{i}', 'sparse' if i < 3 else 'dense', '2026-01-01')
                          for i in range(30000)))
        conn.execute('INSERT INTO session_directory(session_id) SELECT session_id FROM sessions ORDER BY rowid')
    return repo


def _work_budget(monkeypatch, repo, steps=50000):
    connect = repo._connect
    work = [0]

    def bounded():
        conn = connect()

        def progress():
            work[0] += 1000
            return int(work[0] > steps)

        conn.set_progress_handler(progress, 1000)
        return conn

    monkeypatch.setattr(repo, '_connect', bounded)
    return work


def test_sparse_machine_directory_does_not_scan_other_machines(tmp_path, monkeypatch):
    repo = _directory(tmp_path)
    _work_budget(monkeypatch, repo)
    page = repo.list_sessions_page(machine_id='sparse', limit=10)
    assert [r['session_id'] for r in page['sessions']] == ['s2', 's1', 's0']
    assert not page['has_more']


def test_directory_snapshot_and_page_share_one_sqlite_read_snapshot(tmp_path, monkeypatch):
    repo = SessionRepository(tmp_path / 'sessions.db')
    repo.init()
    for i in range(3):
        repo.upsert_session({'session_id': f's{i}', 'machine_id': 'm'})
    connect = repo._connect

    class InterleavedWriter:
        def __init__(self, conn):
            self.conn = conn
            self.triggered = False

        def execute(self, sql, params=()):
            result = self.conn.execute(sql, params)
            if 'MAX(directory_cursor)' in sql and not self.triggered:
                self.triggered = True
                with sqlite3.connect(repo.db_path) as writer:
                    writer.execute("DELETE FROM session_directory WHERE session_id='s1'")
            return result

        def __getattr__(self, name):
            return getattr(self.conn, name)

    wrappers = []
    def interleaved_connect():
        wrapper = InterleavedWriter(connect())
        wrappers.append(wrapper)
        return wrapper

    monkeypatch.setattr(repo, '_connect', interleaved_connect)
    page = repo.list_sessions_page(machine_id='m', limit=10)
    assert page['snapshot_cursor'] == 3
    assert [row['session_id'] for row in page['sessions']] == ['s2', 's1', 's0']
    assert wrappers[0].triggered


@pytest.mark.parametrize('machine,before,expected', [
    ('dense', None, ['s29999', 's29998']),
    ('dense', 100, ['s98', 's97']),
    ('sparse', 3, ['s1', 's0']),
    ('absent', None, []),
    (None, 100, ['s98', 's97']),
])
def test_directory_deep_pages_have_bounded_work(tmp_path, monkeypatch, machine, before, expected):
    repo = _directory(tmp_path)
    _work_budget(monkeypatch, repo)
    page = repo.list_sessions_page(machine_id=machine, before_cursor=before, limit=2)
    assert [r['session_id'] for r in page['sessions']] == expected


def test_ack_gap_does_not_sort_entire_future_history(tmp_path, monkeypatch):
    repo = TranscriptRepository(tmp_path / 'transcript.db')
    repo.init()
    with sqlite3.connect(repo.db_path) as conn:
        conn.executemany(
            'INSERT INTO redacted_events(session_id,event_id,sequence,kind,capture_quality,emitted_at,redacted_json) '
            "VALUES('s',?,?,'assistant_message','structured','2026-01-01','{}')",
            ((f'e{i}', i) for i in range(2, 30002)))
    _work_budget(monkeypatch, repo)
    assert repo.contiguous_sequence('s', 0) == 0


@pytest.mark.parametrize('kind', ['policy', 'audit'])
def test_latest_diagnostic_windows_have_bounded_sqlite_work(tmp_path, monkeypatch, kind):
    repo = TranscriptRepository(tmp_path / 'diagnostics.db')
    repo.init()
    with sqlite3.connect(repo.db_path) as conn:
        if kind == 'policy':
            conn.executemany(
                'INSERT INTO policy_signals(session_id,emitted_at,severity,reason) '
                "VALUES('s','2026-01-01','warning',?)",
                ((str(i),) for i in range(30000)))
        else:
            conn.executemany(
                'INSERT INTO audit(ts,actor,action,target,detail) '
                "VALUES('2026-01-01','operator',?,'s',NULL)",
                ((str(i),) for i in range(30000)))
    _work_budget(monkeypatch, repo)
    rows = repo.read_policy_signals('s') if kind == 'policy' else repo.read_audit()
    field = 'reason' if kind == 'policy' else 'action'
    assert len(rows) == 1000
    assert rows[0][field] == '29000'
    assert rows[-1][field] == '29999'
    with sqlite3.connect(repo.db_path) as conn:
        table = 'policy_signals' if kind == 'policy' else 'audit'
        assert conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 30000
        assert conn.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


@pytest.mark.parametrize('session_id,expected', [('sparse', ['one']), ('absent', [])])
def test_policy_window_does_not_scan_other_sessions(tmp_path, monkeypatch, session_id, expected):
    repo = TranscriptRepository(tmp_path / 'policy-sessions.db')
    repo.init()
    with sqlite3.connect(repo.db_path) as conn:
        conn.executemany(
            'INSERT INTO policy_signals(session_id,emitted_at,severity,reason) '
            "VALUES('dense','2026-01-03','warning',?)",
            ((str(i),) for i in range(30000)))
        conn.execute(
            'INSERT INTO policy_signals(session_id,emitted_at,severity,reason) '
            "VALUES('sparse','2026-01-01','warning','one')")
    _work_budget(monkeypatch, repo)
    assert [row['reason'] for row in repo.read_policy_signals(session_id)] == expected


@pytest.mark.parametrize('limit', [None, True, False, 0, -1, 1001, '10', 1.0, 1 << 64])
def test_diagnostic_limits_are_validated_before_opening_database(tmp_path, monkeypatch, limit):
    from hub.domain.session_ports import TranscriptError
    repo = TranscriptRepository(tmp_path / 'absent.db')
    monkeypatch.setattr(repo, '_connect', lambda: pytest.fail('invalid limit opened database'))
    for read in (lambda: repo.read_policy_signals('s', limit=limit),
                 lambda: repo.read_audit(limit=limit)):
        with pytest.raises(TranscriptError) as raised:
            read()
        assert raised.value.code == 'invalid_query_limit'


def test_upload_cursor_reads_do_not_scan_machine_quota(tmp_path, monkeypatch):
    spool = LocalSpool(tmp_path / 'spool', 'm', 'sess_perf_1', key=b'x' * 32)
    try:
        for i in range(1, 4):
            spool.append(_event(i))
        scans = []
        machine_bytes = spool._machine_bytes

        def count():
            scans.append(1)
            return machine_bytes()

        monkeypatch.setattr(spool, '_machine_bytes', count)
        uploader = SessionUploader(lambda batch: {'accepted_through': batch['events'][-1]['sequence']},
                                   spool=spool, batch_events=1)
        assert uploader.flush_once() == 3
        assert scans == []
    finally:
        spool.close()


def test_quota_lock_registry_does_not_retain_inactive_roots(tmp_path):
    gc.collect()
    baseline = len(spool_module._QUOTA_LOCKS)
    for i in range(100):
        spool_module._thread_quota_lock(tmp_path / str(i))
    gc.collect()
    assert len(spool_module._QUOTA_LOCKS) <= baseline + 1


def test_sealed_cache_releases_compacted_segments(tmp_path):
    spool = LocalSpool(tmp_path / 'spool', 'm', 'sess_perf_1', key=b'x' * 32,
                       segment_target_bytes=1)
    try:
        for seq in range(1, 41):
            spool.append(_event(seq))
            assert spool.read_after(seq - 1, 1, 65536)[0]['sequence'] == seq
            spool.ack(seq)
        assert len(getattr(spool, '_sealed_max_seq', {})) <= 1
    finally:
        spool.close()


def _legacy_query_schema(conn):
    """Strip the new read projection from an isolated test DB, keeping v7 data."""
    for kind, name in conn.execute(
            "SELECT type,name FROM sqlite_master WHERE name LIKE 'trg_session_directory_projection_%' "
            "OR name IN ('idx_sessions_started','idx_sessions_machine_started','idx_sessions_machine_directory')").fetchall():
        conn.execute(f'DROP {kind} {name}')
    conn.execute('ALTER TABLE sessions DROP COLUMN directory_cursor')
    conn.execute("DELETE FROM meta WHERE key='session_query_schema'")


def test_directory_projection_migration_and_rollback_writer(tmp_path):
    repo = SessionRepository(tmp_path / 's.db')
    repo.init()
    repo.upsert_session({'session_id': 'old', 'machine_id': 'm'})
    cursor = repo.list_sessions_page()['snapshot_cursor']
    with sqlite3.connect(repo.db_path) as conn:
        _legacy_query_schema(conn)
    repo.init()
    assert repo.management_available
    assert repo.list_sessions_page(machine_id='m')['snapshot_cursor'] == cursor
    # Previous binaries use these explicit columns and INSERT OR IGNORE.
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("INSERT INTO sessions(session_id,machine_id) VALUES('new','m')")
        conn.execute("INSERT OR IGNORE INTO session_directory(session_id) VALUES('new')")
        assert conn.execute("SELECT directory_cursor FROM sessions WHERE session_id='new'").fetchone()[0] > cursor
        assert conn.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    page = repo.list_sessions_page(machine_id='m', snapshot_cursor=cursor)
    assert [r['session_id'] for r in page['sessions']] == ['old']
    assert [r['session_id'] for r in repo.list_sessions_page(machine_id='m')['sessions']] == ['new', 'old']
    assert 'directory_cursor' not in repo.get_session('new')
    repo.init()  # no duplicate projection rows/cursor changes on repeated init
    assert [r['session_id'] for r in repo.list_sessions_page(machine_id='m')['sessions']] == ['new', 'old']


def test_first_query_migration_recovers_legacy_sessions_missing_directory_rows(tmp_path):
    repo = SessionRepository(tmp_path / 's.db')
    repo.init()
    with sqlite3.connect(repo.db_path) as conn:
        _legacy_query_schema(conn)
        conn.execute("INSERT INTO sessions(session_id,machine_id) VALUES('legacy','m')")
    repo.init()
    assert [r['session_id'] for r in repo.list_sessions_page(machine_id='m')['sessions']] == ['legacy']


def test_query_migration_failure_is_atomic(tmp_path, monkeypatch):
    from hub.infrastructure import session_repository as module
    repo = SessionRepository(tmp_path / 's.db')
    repo.init()
    repo.upsert_session({'session_id': 'kept', 'machine_id': 'm'})
    with sqlite3.connect(repo.db_path) as conn:
        _legacy_query_schema(conn)
    migrate = module.migrate_session_queries

    def failing(conn, **kwargs):
        migrate(conn, **kwargs)
        raise sqlite3.OperationalError('private migration path')

    monkeypatch.setattr(module, 'migrate_session_queries', failing)
    repo.init()
    assert not repo.management_available
    with sqlite3.connect(repo.db_path) as conn:
        assert 'directory_cursor' not in {row[1] for row in conn.execute('PRAGMA table_info(sessions)')}
        assert conn.execute("SELECT value FROM meta WHERE key='session_query_schema'").fetchone() is None
        assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == '7'
        assert conn.execute("SELECT session_id FROM sessions").fetchall() == [('kept',)]


def test_declared_query_schema_without_projection_is_not_silently_repaired(tmp_path):
    repo = SessionRepository(tmp_path / 's.db')
    repo.init()
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('DROP TRIGGER trg_session_directory_projection_insert')
        conn.execute('DROP TRIGGER trg_session_directory_projection_update')
        conn.execute('DROP TRIGGER trg_session_directory_projection_delete')
        conn.execute('DROP INDEX idx_sessions_machine_directory')
        conn.execute('ALTER TABLE sessions DROP COLUMN directory_cursor')
    repo.init()
    assert not repo.management_available
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='session_query_schema'").fetchone()[0] == '1'
        assert 'directory_cursor' not in {r[1] for r in conn.execute('PRAGMA table_info(sessions)')}


@pytest.mark.parametrize('damage', ['version', 'index', 'trigger', 'column', 'default'])
def test_query_migration_rejects_damaged_schema(tmp_path, damage):
    repo = SessionRepository(tmp_path / 's.db')
    repo.init()
    repo.upsert_session({'session_id': 'kept', 'machine_id': 'm'})
    with sqlite3.connect(repo.db_path) as conn:
        if damage == 'version':
            conn.execute("UPDATE meta SET value='99' WHERE key='session_query_schema'")
        elif damage == 'index':
            conn.execute('DROP INDEX idx_sessions_machine_directory')
            conn.execute('CREATE INDEX idx_sessions_machine_directory ON sessions(machine_id)')
        elif damage == 'trigger':
            conn.execute('DROP TRIGGER trg_session_directory_projection_insert')
            conn.execute('CREATE TRIGGER trg_session_directory_projection_insert AFTER INSERT ON session_directory BEGIN SELECT 1; END')
        else:
            _legacy_query_schema(conn)
            declaration = 'TEXT' if damage == 'column' else 'INTEGER DEFAULT 0'
            conn.execute('ALTER TABLE sessions ADD COLUMN directory_cursor ' + declaration)
    repo.init()
    assert not repo.management_available
    assert repo.get_session('kept')['session_id'] == 'kept'


def test_reinitialization_does_not_backfill_and_sort_entire_directory(tmp_path, monkeypatch):
    repo = SessionRepository(tmp_path / 's.db')
    repo.init()
    statements = []
    connect = repo._connect

    def traced():
        conn = connect()
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(repo, '_connect', traced)
    repo.init()
    assert repo.management_available
    assert not [s for s in statements if 'SELECT session_id FROM sessions' in s]
    assert not [s for s in statements if s.startswith('UPDATE sessions SET directory_cursor=')]


def test_attempt_queries_chunk_and_deduplicate_without_binding_loss(tmp_path, monkeypatch):
    repo = SessionRepository(tmp_path / 's.db')
    repo.init()
    repo.upsert_session({'session_id': 's', 'machine_id': 'm', 'attempt_id': 'a0'})
    connect = repo._connect

    def constrained():
        conn = connect()
        if hasattr(conn, 'setlimit'):
            conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 501)
        return conn

    monkeypatch.setattr(repo, '_connect', constrained)
    rows = repo.sessions_for_attempts('m', [f'a{i}' for i in range(1200)] + ['a0'])
    assert [r['session_id'] for r in rows] == ['s']


def test_quota_lock_stays_shared_while_threads_wait(tmp_path):
    root = tmp_path / 'spool'
    first = spool_module._thread_quota_lock(root)
    entered = threading.Event()
    def enter():
        with spool_module._thread_quota_lock(root):
            entered.set()
    with first:
        worker = threading.Thread(target=enter)
        worker.start()
        gc.collect()
        assert spool_module._thread_quota_lock(root) is first
        assert not entered.wait(.02)
    worker.join(2)
    assert not worker.is_alive() and entered.is_set()


@pytest.mark.parametrize('family', ['agy', 'hermes'])
def test_native_archive_cursor_reads_do_not_scan_quota(tmp_path, monkeypatch, family):
    from tests.test_review_node_sync import _cfg, _client
    from tests.test_agy_native_history import _post
    if family == 'agy':
        from tests.test_agy_native_history import _native
        from tools.session.agy_archive import sync_agy as sync
        source = _native(tmp_path)
    else:
        from tests.test_hermes_native_history import _native
        from tools.session.hermes_archive import sync_hermes as sync
        source = _native(tmp_path) / 'session_fixture'
    calls = []
    original = LocalSpool.status
    def status(self):
        calls.append(1)
        return original(self)
    monkeypatch.setattr(LocalSpool, 'status', status)
    sync(_cfg(tmp_path), source, _post(_client(tmp_path)))
    assert calls == []


def test_native_recovery_cursor_reads_do_not_scan_quota(tmp_path, monkeypatch):
    from tools.session.native_receipt import recover_append
    spool = LocalSpool(tmp_path / 'spool', 'm', 'sess_perf_1', key=b'x' * 32)
    try:
        spool.append(_event(1))
        state = {'pending': {'event_id': 'evt_0001', 'sequence': 1}, 'receipts': []}
        capture = SimpleNamespace(bridge=SimpleNamespace(spool=spool))
        monkeypatch.setattr(spool, 'status', lambda: pytest.fail('cursor read scanned quota'))
        assert recover_append(capture, state, lambda _: None, error='invalid')['receipts'] == ['evt_0001']
    finally:
        spool.close()


def test_ten_thousand_event_pages_do_not_retain_history(tmp_path):
    """Real SQLite reads/JSON projection; retained heap depends on one page."""
    repo = TranscriptRepository(tmp_path / 'transcript.db')
    repo.init()
    with sqlite3.connect(repo.db_path) as conn:
        conn.executemany(
            'INSERT INTO redacted_events(session_id,event_id,sequence,kind,capture_quality,emitted_at,redacted_json) '
            "VALUES('s',?,?,'assistant_message','structured','2026-01-01',?)",
            ((f'e{i}', i, json.dumps({'payload': {'text': 'x' * 2048, 'is_complete': True}}))
             for i in range(1, 10001)))
    cursor = count = 0
    tracemalloc.start()
    try:
        for _ in range(100):
            rows = repo.read_redacted('s', after_cursor=cursor, limit=100)
            assert len(rows) == 100
            count += len(rows)
            cursor = rows[-1]['cursor']
            del rows
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert count == 10000
    assert repo.read_redacted('s', after_cursor=cursor) == []
    # Generous across Python versions, well below the 20MiB visible history.
    assert retained < 1 << 20
    assert peak < 4 << 20


def test_source_chunk_temporary_memory_is_independent_of_line_size(monkeypatch):
    from tools.session.bridge import SessionBridge
    # Isolate chunking overhead from the mandatory whole-record redaction and
    # from durable I/O (covered by SourceChunkingTests). Do not retain chunks.
    monkeypatch.setattr('tools.session.bridge.redact_secrets_text', lambda text: (text, False))
    count = total = completed = 0
    def emit(event):
        nonlocal count, total, completed
        count += 1
        total += len(event['payload']['text'])
        completed += int(event['payload']['is_complete'])
        return True
    capture = SimpleNamespace(_build=lambda kind, payload: {'kind': kind, 'payload': payload}, _emit_event=emit)
    text = 'x' * (8 << 20)
    tracemalloc.start()
    try:
        SessionBridge.record_source(capture, text)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert count == (len(text) + 3999) // 4000
    assert total == len(text) and completed == 1
    assert peak < 128 << 10


def test_repeated_acp_peers_release_pending_requests_threads_and_processes():
    """Real bounded stdio peers, no Agent executable, OAuth or model calls."""
    import subprocess
    import sys
    from fleet_core.process.local_process import popen
    from tools.providers.acp_transport import AcpTransport
    code = (
        'import sys,json\n'
        'for line in sys.stdin:\n'
        ' row=json.loads(line)\n'
        ' sys.stdout.write(json.dumps({"jsonrpc":"2.0","id":row["id"],"result":{}})+"\\n")\n'
        ' sys.stdout.flush()\n')
    for _ in range(6):
        peer = popen([sys.executable, '-u', '-c', code], stdin=subprocess.PIPE,
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        transport = AcpTransport(peer)
        try:
            for _ in range(20):
                assert transport.request('fixture', {}, timeout=2) == {}
            assert transport._pending == {} and transport.client_inflight == 0
            assert transport._outgoing.empty()
        finally:
            transport.close()
            peer.kill()
            peer.wait(timeout=2)
            for thread in (transport._reader, transport._writer, transport._stderr):
                thread.join(2)
                assert not thread.is_alive()
            for stream in (peer.stdin, peer.stdout, peer.stderr):
                stream.close()
        assert peer.returncode is not None


def test_default_raw_quota_adopts_live_headroom_without_becoming_unbounded(tmp_path, monkeypatch):
    # Model an already-accounted long history through the counter accessor;
    # encryption, transaction, event persistence and raw quota remain real.
    repo = TranscriptRepository(tmp_path / 'raw-budget.db', key=b'x' * 32,
                                max_total_raw_bytes=512 * 1024 * 1024)
    repo.init()
    used = [256 * 1024 * 1024 + 1]
    monkeypatch.setattr(repo, '_raw_store_bytes', lambda conn, session_id=None: used[0])
    first = repo.ingest(_event(1))
    assert first.status == 'accepted' and first.raw_written
    with sqlite3.connect(repo.db_path) as conn:
        size = conn.execute('SELECT length(nonce_ciphertext) FROM raw_events').fetchone()[0]
    used[0] = 320 * 1024 * 1024 - size
    edge = repo.ingest(_event(2))
    assert edge.status == 'accepted' and edge.raw_written
    used[0] = 320 * 1024 * 1024
    redacted_only = repo.ingest(_event(3))
    assert redacted_only.status == 'accepted' and redacted_only.reason == 'raw_quota_exceeded'
    assert not redacted_only.raw_written
    assert [row['sequence'] for row in repo.read_redacted('sess_perf_1')] == [1, 2, 3]
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM raw_events').fetchone()[0] == 2
        assert conn.execute('PRAGMA quick_check').fetchall() == [('ok',)]
