"""Native inbox evidence is written only by original source transactions."""
import hashlib
import json
import sqlite3

import pytest

from hub.domain.workbench_inbox import InboxError
from hub.infrastructure.session_repository import SessionRepository
from hub.application.session_service import SessionService


@pytest.fixture
def native(tmp_path):
    repo = SessionRepository(tmp_path / 'session' / 'sessions.db')
    repo.init()
    repo.inbox_cursor_key = b'n' * 32
    repo.upsert_session({'session_id': 's1', 'machine_id': 'm1', 'attempt_id': 'a1',
                         'process_group_id': 'g1', 'managed': True, 'agent_family': 'claude',
                         'capture_quality': 'structured'})
    repo.set_capabilities('s1', ['interactive_questions'])
    return repo


def migrate(repo, tmp_path):
    return repo.migrate_inbox(enabled=True, backup_root=tmp_path / 'native-inbox-backup')


def dump(path):
    with sqlite3.connect(path) as conn:
        return '\n'.join(conn.iterdump())


def question():
    return {'request_id': 'q1', 'question_type': 'single', 'prompt': 'private question',
            'options': [{'id': 'a', 'label': 'private label'}], 'allow_custom': False}


def all_candidates(repo, actor='operator', limit=32):
    result, cursor = [], None
    for _ in range(8):
        page = repo.observe_inbox(actor, after_cursor=cursor, limit=limit)
        result.extend(page.candidates)
        cursor = page.next_scan_cursor
        if cursor is None:
            return result, page
    pytest.fail('bounded native sweep did not finish')


def test_native_inbox_explicit_migration_with_independent_backup_and_restore(native, tmp_path):
    before = dump(native.db_path)
    assert native.migrate_inbox() is False
    with pytest.raises(InboxError, match='inbox_backup_required'):
        native.migrate_inbox(enabled=True)
    assert dump(native.db_path) == before
    assert migrate(native, tmp_path) is True
    backup = tmp_path / 'native-inbox-backup'
    manifest = json.loads((backup / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['schema'] == 'session_workbench_inbox_v1'
    assert manifest['source'] == str(native.db_path.resolve())
    assert manifest['sha256'] == hashlib.sha256((backup / 'sessions.db').read_bytes()).hexdigest()
    assert dump(backup / 'sessions.db') == before
    with sqlite3.connect(backup / 'sessions.db') as source, sqlite3.connect(tmp_path / 'restored.db') as restored:
        source.backup(restored)
    assert dump(tmp_path / 'restored.db') == before
    assert native.migrate_inbox(enabled=True) is False


def test_same_state_refresh_keeps_entry_and_new_state_reentry_changes_identity(native, tmp_path):
    migrate(native, tmp_path)
    native.update_agent_state('s1', 'running', 'hook', 'high', 1)
    native.update_agent_state('s1', 'unknown', 'hook', 'high', 2)
    original = all_candidates(native)[0][0].occurrence
    native.update_agent_state('s1', 'unknown', 'hook', 'high', 3)
    refreshed = all_candidates(native)[0][0].occurrence
    assert original.occurrence_revision == refreshed.occurrence_revision
    assert original.source_revision != refreshed.source_revision
    native.update_agent_state('s1', 'running', 'hook', 'high', 4)
    resolution = native.inspect_inbox('operator', original).resolution
    assert resolution.evidence_kind == 'state_transition'
    native.update_agent_state('s1', 'unknown', 'hook', 'high', 5)
    assert all_candidates(native)[0][0].occurrence.occurrence_revision != original.occurrence_revision


def test_queued_answer_does_not_resolve_real_response_does(native, tmp_path):
    migrate(native, tmp_path)
    native.project_interaction('s1', 2, 'interaction_request', question())
    occurrence = all_candidates(native)[0][0].occurrence
    native.reserve_interaction('s1', 'q1', 'answer-1', {'selected': ['a'], 'text': ''})
    native.finish_interaction('s1', 'q1', 'cmd1')
    assert native.inspect_inbox('operator', occurrence).resolution is None
    assert any(row.occurrence.key == occurrence.key for row in all_candidates(native)[0])
    native.project_interaction('s1', 3, 'interaction_response', {'request_id': 'q1'})
    resolution = native.inspect_inbox('operator', occurrence).resolution
    assert resolution.evidence_kind == 'interaction_response'
    assert resolution.evidence_digest == occurrence.evidence_digest


def test_only_newer_close_expires_original_request_even_after_queue_answer(native, tmp_path):
    migrate(native, tmp_path)
    native.project_interaction('s1', 4, 'interaction_request', question())
    occurrence = all_candidates(native)[0][0].occurrence
    native.project_interaction('s1', 3, 'session_close', {})
    assert native.inspect_inbox('operator', occurrence).resolution is None
    native.reserve_interaction('s1', 'q1', 'answer-1', {'selected': ['a'], 'text': ''})
    native.finish_interaction('s1', 'q1', 'cmd1')
    native.project_interaction('s1', 5, 'session_close', {})
    assert native.inspect_inbox('operator', occurrence).resolution.evidence_kind == 'session_close_expiry'


def test_legacy_unknown_or_pending_has_no_fabricated_evidence(native, tmp_path):
    native.project_interaction('s1', 2, 'interaction_request', question())
    migrate(native, tmp_path)
    candidates, page = all_candidates(native)
    assert candidates == []
    assert page.source_status == 'partial'
    assert page.warning_code == 'evidence_unavailable'


def test_close_failure_and_agent_failure_have_distinct_source_authorities(native, tmp_path):
    migrate(native, tmp_path)
    native.update_agent_state('s1', 'running', 'hook', 'high', 1)
    native.update_agent_state('s1', 'unknown', 'hook', 'high', 2)
    unknown = all_candidates(native)[0][0].occurrence
    native.close_session('s1', 'failed', '2026-12-02T00:00:00Z', sequence=3)
    assert native.get_session('s1')['current_state'] == 'unknown'
    assert native.inspect_inbox('operator', unknown).resolution.evidence_kind == 'terminal_replacement'
    failures = [row.occurrence for row in all_candidates(native)[0] if row.occurrence.notice_class == 'native_failed']
    assert len(failures) == 1


def test_feature_off_never_installs_source_objects(native):
    native.update_agent_state('s1', 'running', 'hook', 'high', 1)
    native.update_agent_state('s1', 'failed', 'hook', 'high', 2)
    native.project_interaction('s1', 3, 'interaction_request', question())
    native.init()
    with sqlite3.connect(native.db_path) as conn:
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name LIKE '%inbox%'").fetchall()


def test_native_observer_reads_no_payload_answer_or_transcript(native, tmp_path):
    migrate(native, tmp_path)
    native.project_interaction('s1', 2, 'interaction_request', question())
    with native.inbox_read() as conn:
        reads, writes = [], []
        def authorizer(action, table, column, database, source):
            if action == sqlite3.SQLITE_READ:
                reads.append((table, column))
            if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE}:
                writes.append((table, column))
            return sqlite3.SQLITE_OK
        conn.set_authorizer(authorizer)
        native.observe_inbox('operator', connection=conn)
    assert writes == []
    assert not any(table == 'interaction_requests' and column in {'payload', 'answer', 'client_token'} for table, column in reads)


def test_native_service_operator_callback_defaults_closed(native, tmp_path):
    migrate(native, tmp_path)
    native.project_interaction('s1', 2, 'interaction_request', question())
    service = SessionService(native, object())
    assert service.observe_inbox('operator').occurrences == ()


def allow_service(repo):
    from types import SimpleNamespace
    service = SessionService(repo, object())
    service.inbox_authorize = lambda actor: actor == 'operator'
    service.supervisor = SimpleNamespace(available_actions=lambda: frozenset({'terminate_session'}))
    return service


def trusted_unknown(repo):
    repo.update_agent_state('s1', 'running', 'hook', 'high', 1)
    repo.update_agent_state('s1', 'unknown', 'hook', 'high', 2)
    return all_candidates(repo)[0][0].occurrence


def test_default_unknown_zero_is_ignored(native, tmp_path):
    migrate(native, tmp_path)
    candidates, page = all_candidates(native)
    assert candidates == []
    assert page.source_status == 'ok'


def test_ordered_successful_close_resolves_unknown_without_reopening_it(native, tmp_path):
    migrate(native, tmp_path)
    occurrence = trusted_unknown(native)
    native.close_session('s1', 'closed', '2026-12-02T00:00:00Z', sequence=3)
    assert native.inspect_inbox('operator', occurrence).resolution.evidence_kind == 'terminal_replacement'
    candidates, page = all_candidates(native)
    assert candidates == []
    assert page.source_status == 'ok'


def test_equal_sequence_response_cannot_poison_future_real_response(native, tmp_path):
    migrate(native, tmp_path)
    native.project_interaction('s1', 2, 'interaction_request', question())
    occurrence = all_candidates(native)[0][0].occurrence
    native.project_interaction('s1', 2, 'interaction_response', {'request_id': 'q1'})
    assert native.inspect_inbox('operator', occurrence).resolution is None
    native.project_interaction('s1', 3, 'interaction_response', {'request_id': 'q1'})
    inspected = native.inspect_inbox('operator', occurrence)
    assert inspected.source_status == 'ok'
    assert inspected.resolution.evidence_kind == 'interaction_response'


def test_failed_state_then_failed_close_retains_occurrence(native, tmp_path):
    migrate(native, tmp_path)
    native.update_agent_state('s1', 'running', 'hook', 'high', 1)
    native.update_agent_state('s1', 'failed', 'hook', 'high', 2)
    original = all_candidates(native)[0][0].occurrence
    native.close_session('s1', 'failed', '2026-12-02T00:00:00Z', sequence=3)
    candidates, page = all_candidates(native)
    assert [row.occurrence.key for row in candidates] == [original.key]
    assert native.inspect_inbox('operator', original).resolution is None


def test_state_stronger_rank_same_sequence_remains_conflict_not_resolution(native, tmp_path):
    migrate(native, tmp_path)
    occurrence = trusted_unknown(native)
    native.update_agent_state('s1', 'running', 'supervisor', 'high', 2)
    inspected = native.inspect_inbox('operator', occurrence)
    assert inspected.source_status == 'partial'
    assert inspected.resolution is None


def test_old_close_cannot_resolve_newer_state(native, tmp_path):
    migrate(native, tmp_path)
    occurrence = trusted_unknown(native)
    native.close_session('s1', 'closed', '2026-12-02T00:00:00Z', sequence=1)
    inspected = native.inspect_inbox('operator', occurrence)
    assert inspected.source_status == 'partial'
    assert inspected.resolution is None


def test_service_rechecks_operator_and_cross_actor_occurrence(native, tmp_path):
    migrate(native, tmp_path)
    occurrence = trusted_unknown(native)
    service = allow_service(native)
    assert service.authorize_item('operator', occurrence) is True
    assert service.authorize_item('another', occurrence) is False
    assert service.inspect_occurrence('another', occurrence).occurrences == ()
    assert service.inspect_occurrence('another', occurrence).resolutions == ()
    service.inbox_authorize = lambda actor: False
    assert service.authorize_item('operator', occurrence) is False
    assert service.observe('operator').occurrences == ()
    with pytest.raises(InboxError) as failed:
        service.inbox_read_context('s1', 'operator')
    assert failed.value.status == 404


def test_service_exact_result_contains_only_resolution_or_occurrence(native, tmp_path):
    migrate(native, tmp_path)
    occurrence = trusted_unknown(native)
    service = allow_service(native)
    original = service.inspect_occurrence('operator', occurrence)
    assert len(original.occurrences) == 1 and not original.resolutions
    native.update_agent_state('s1', 'running', 'hook', 'high', 3)
    resolved = service.inspect_occurrence('operator', occurrence)
    assert not resolved.occurrences and len(resolved.resolutions) == 1


def test_service_revoked_adoption_hides_inbox(native, tmp_path):
    from types import SimpleNamespace
    migrate(native, tmp_path)
    native.upsert_session({'session_id': 'adopt_s1', 'machine_id': 'm1', 'managed': True,
        'capture_quality': 'structured', 'process_group_id': 'g2', 'attempt_id': 'a2',
        'agent_family': 'claude'})
    native.project_interaction('adopt_s1', 2, 'interaction_request', question())
    occurrence = all_candidates(native)[0][0].occurrence
    service = allow_service(native)
    adoption = SimpleNamespace(machine_id='m1', agent_family='claude', status='adopted', native_file_path='/bound')
    service.adoptions = SimpleNamespace(adoption_repo=SimpleNamespace(get_access_readonly=lambda ids: {'adopt_s1': adoption}))
    assert service.authorize_item('operator', occurrence)
    adoption.status = 'revoked'
    assert not service.authorize_item('operator', occurrence)
    assert service.observe('operator').occurrences == ()


def test_service_operator_outage_cannot_be_cached_grant(native, tmp_path):
    migrate(native, tmp_path)
    occurrence = trusted_unknown(native)
    service = allow_service(native)
    assert service.authorize_item('operator', occurrence)
    def fail(actor):
        raise OSError('must not leak path')
    service.inbox_authorize = fail
    with pytest.raises(InboxError, match='inbox_source_unavailable') as failed:
        service.authorize_item('operator', occurrence)
    assert failed.value.status == 503
    assert service.observe('operator').source_status == 'partial'


def test_cursor_is_authenticated_actor_scoped_and_schema_bound(native, tmp_path):
    migrate(native, tmp_path)
    cursor = native.observe_inbox('operator', limit=1).next_scan_cursor
    assert cursor
    for actor, token in [('other', cursor), ('operator', cursor[:-1] + ('A' if cursor[-1] != 'A' else 'B'))]:
        with pytest.raises(InboxError, match='invalid_inbox_cursor'):
            native.observe_inbox(actor, after_cursor=token)
    native.inbox_cursor_key = b'x' * 32
    with pytest.raises(InboxError, match='invalid_inbox_cursor'):
        native.observe_inbox('operator', after_cursor=cursor)


def test_missing_cursor_key_is_partial_without_io(native, tmp_path):
    migrate(native, tmp_path)
    trusted_unknown(native)
    native.inbox_cursor_key = None
    before = dump(native.db_path)
    assert native.observe_inbox('operator').source_status == 'partial'
    assert native.observe_inbox('operator').candidates == ()
    assert dump(native.db_path) == before


def test_native_source_writer_failure_rolls_back_original_state(native, tmp_path, monkeypatch):
    from hub.infrastructure import native_session_inbox
    migrate(native, tmp_path)
    native.update_agent_state('s1', 'running', 'hook', 'high', 1)
    before = dump(native.db_path)
    def broken(*args):
        args[0].execute('UPDATE native_session_inbox_clock SET revision=99')
        raise sqlite3.OperationalError('source evidence failure')
    monkeypatch.setattr(native_session_inbox, 'record_state', broken)
    with pytest.raises(sqlite3.OperationalError):
        native.update_agent_state('s1', 'failed', 'hook', 'high', 2)
    assert dump(native.db_path) == before


def test_native_source_writer_failure_rolls_back_original_question(native, tmp_path, monkeypatch):
    from hub.infrastructure import native_session_inbox
    migrate(native, tmp_path)
    before = dump(native.db_path)
    def broken(*args):
        raise sqlite3.OperationalError('source evidence failure')
    monkeypatch.setattr(native_session_inbox, 'record_interaction', broken)
    with pytest.raises(sqlite3.OperationalError):
        native.project_interaction('s1', 2, 'interaction_request', question())
    assert dump(native.db_path) == before


def test_legacy_failed_terminal_refresh_does_not_fabricate_entry(native, tmp_path):
    native.close_session('s1', 'failed', '2026-12-02T00:00:00Z', sequence=2)
    migrate(native, tmp_path)
    native.close_session('s1', 'failed', '2026-12-02T00:00:01Z', sequence=3)
    candidates, page = all_candidates(native)
    assert candidates == []
    assert page.source_status == 'partial'


def test_closed_success_cannot_create_failure_from_later_noop_status(native, tmp_path):
    native.close_session('s1', 'closed', '2026-12-02T00:00:00Z', sequence=2)
    migrate(native, tmp_path)
    native.close_session('s1', 'failed', '2026-12-02T00:00:01Z', sequence=3)
    assert all_candidates(native)[0] == []


def test_legacy_state_refresh_does_not_fabricate_entry(native, tmp_path):
    native.update_agent_state('s1', 'running', 'hook', 'high', 1)
    native.update_agent_state('s1', 'unknown', 'hook', 'high', 2)
    migrate(native, tmp_path)
    native.update_agent_state('s1', 'unknown', 'hook', 'high', 3)
    candidates, page = all_candidates(native)
    assert candidates == []
    assert page.source_status == 'partial'
    with sqlite3.connect(native.db_path) as connection:
        assert connection.execute('SELECT state_entry_sequence FROM sessions').fetchone() == (0,)


def test_startup_rejects_partial_schema_before_baseline_ddl(native):
    with sqlite3.connect(native.db_path) as connection:
        connection.execute('DROP INDEX idx_sessions_machine')
        connection.execute('CREATE TABLE session_workbench_inbox_future(x)')
    before = dump(native.db_path)
    reopened = SessionRepository(native.db_path)
    reopened.init()
    assert reopened.management_available is False
    assert dump(native.db_path) == before


def test_startup_rechecks_optional_schema_after_writer_admission(native, monkeypatch):
    from hub.infrastructure import native_session_inbox
    with sqlite3.connect(native.db_path) as connection:
        connection.execute('DROP INDEX idx_sessions_machine')
    original = native_session_inbox.inspect_optional_schema
    calls = []
    def race(connection):
        calls.append(1)
        result = original(connection)
        if len(calls) == 1:
            with sqlite3.connect(native.db_path) as competing:
                competing.execute('CREATE TABLE native_session_inbox_future(x)')
        return result
    monkeypatch.setattr(native_session_inbox, 'inspect_optional_schema', race)
    native.init()
    assert native.management_available is False
    assert len(calls) == 2
    with sqlite3.connect(native.db_path) as connection:
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name='idx_sessions_machine'").fetchone() is None
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name='native_session_inbox_future'").fetchone()


def test_explicit_migration_rechecks_after_reader_preflight(native, tmp_path, monkeypatch):
    from hub.infrastructure import native_session_inbox
    original = native_session_inbox.inspect_optional_schema
    calls = []
    def race(connection):
        calls.append(1)
        result = original(connection)
        if len(calls) == 1:
            with sqlite3.connect(native.db_path) as competing:
                competing.execute('CREATE TABLE native_session_inbox_future(x)')
        return result
    monkeypatch.setattr(native_session_inbox, 'inspect_optional_schema', race)
    with pytest.raises(InboxError, match='inbox_source_unavailable'):
        migrate(native, tmp_path)
    assert len(calls) == 2
    assert not (tmp_path / 'native-inbox-backup').exists()


def test_partial_column_schema_rejected_before_startup_writes(native):
    with sqlite3.connect(native.db_path) as connection:
        connection.execute('DROP INDEX idx_sessions_machine')
        connection.execute('ALTER TABLE sessions ADD COLUMN state_entry_sequence INTEGER NOT NULL DEFAULT 0')
    before = dump(native.db_path)
    native.init()
    assert native.management_available is False
    assert dump(native.db_path) == before


@pytest.mark.parametrize('rewrite', [
    lambda sql: sql.replace("CHECK(typeof(state_entry_sequence)='integer' AND state_entry_sequence>=0)", ''),
    lambda sql: sql.replace('state_entry_sequence INTEGER NOT NULL DEFAULT 0', 'state_entry_sequence TEXT NOT NULL DEFAULT 0'),
    lambda sql: sql.replace('state_entry_sequence INTEGER NOT NULL DEFAULT 0', 'state_entry_sequence INTEGER DEFAULT 0'),
    lambda sql: sql.replace('state_entry_sequence INTEGER NOT NULL DEFAULT 0', 'state_entry_sequence INTEGER NOT NULL DEFAULT 1'),
])
def test_installed_column_type_default_and_constraints_fail_closed(native, tmp_path, rewrite):
    migrate(native, tmp_path)
    with sqlite3.connect(native.db_path) as connection:
        sql = connection.execute("SELECT sql FROM sqlite_master WHERE name='sessions'").fetchone()[0]
        corrupted = rewrite(sql)
        assert corrupted != sql
        connection.execute('PRAGMA writable_schema=ON')
        connection.execute("UPDATE sqlite_master SET sql=? WHERE name='sessions'", (corrupted,))
        version = connection.execute('PRAGMA schema_version').fetchone()[0]
        connection.execute(f'PRAGMA schema_version={version + 1}')
        connection.execute('PRAGMA writable_schema=OFF')
    before = dump(native.db_path)
    native.init()
    assert native.management_available is False
    assert dump(native.db_path) == before
    with pytest.raises(InboxError, match='inbox_source_unavailable'):
        native.observe_inbox('operator')


def test_installed_future_marker_and_extra_trigger_fail_closed(native, tmp_path):
    migrate(native, tmp_path)
    with sqlite3.connect(native.db_path) as connection:
        connection.execute('UPDATE session_workbench_inbox_meta SET minimum_reader_version=2')
    before = dump(native.db_path)
    native.init()
    assert native.management_available is False
    assert dump(native.db_path) == before
    with sqlite3.connect(native.db_path) as connection:
        connection.execute('UPDATE session_workbench_inbox_meta SET minimum_reader_version=1')
        connection.execute('CREATE TRIGGER extra_notice_write AFTER INSERT ON native_session_inbox_evidence BEGIN SELECT 1; END')
    before = dump(native.db_path)
    native.init()
    assert native.management_available is False
    assert dump(native.db_path) == before


def test_install_failure_rolls_back_columns_and_keeps_separate_backup(native, tmp_path, monkeypatch):
    from hub.infrastructure import native_session_inbox
    before = dump(native.db_path)
    broken = dict(native_session_inbox.DDL)
    broken['idx_native_session_inbox_active'] = 'CREATE INDEX deliberately_invalid'
    monkeypatch.setattr(native_session_inbox, 'DDL', broken)
    with pytest.raises(InboxError, match='inbox_source_unavailable'):
        migrate(native, tmp_path)
    assert dump(native.db_path) == before
    assert dump(tmp_path / 'native-inbox-backup' / 'sessions.db') == before


def test_bounded_sweeps_and_exact_queries_use_indexes(native, tmp_path):
    migrate(native, tmp_path)
    for index in range(34):
        native.project_interaction('s1', index + 1, 'interaction_request', {**question(), 'request_id': f'q{index}'})
    first = native.observe_inbox('operator')
    assert len(first.candidates) == 32
    assert first.next_scan_cursor and first.source_status == 'partial'
    second = native.observe_inbox('operator', after_cursor=first.next_scan_cursor)
    assert len(second.candidates) == 2
    assert not ({row.occurrence.key for row in first.candidates} & {row.occurrence.key for row in second.candidates})
    with native.inbox_read() as connection:
        from hub.infrastructure.native_session_inbox import _INSPECT_SQL
        statements = []
        connection.set_trace_callback(statements.append)
        cursor = None
        for _ in range(7):
            page = native.observe_inbox('operator', after_cursor=cursor, connection=connection)
            cursor = page.next_scan_cursor
            if cursor is None:
                break
        connection.set_trace_callback(None)
        sweep_sql = [sql for sql in statements if sql.startswith('SELECT ') and ' LIMIT ' in sql and 'sqlite_master' not in sql]
        assert sweep_sql
        for sql in sweep_sql:
            plan = connection.execute('EXPLAIN QUERY PLAN ' + sql).fetchall()
            details = '\n'.join(row['detail'] for row in plan)
            assert 'TEMP B-TREE' not in details
            assert not any(row['detail'] in {'SCAN sessions', 'SCAN interaction_requests'} for row in plan)
            assert 'native_session_inbox_' in details
        exact = connection.execute('EXPLAIN QUERY PLAN ' + _INSPECT_SQL, (1,)).fetchall()
        assert any('INTEGER PRIMARY KEY' in row['detail'] for row in exact)
        assert not any(row['detail'].startswith('SCAN ') for row in exact)


def test_all_sweep_phases_and_exact_inspection_read_no_source_bodies(native, tmp_path):
    migrate(native, tmp_path)
    occurrence = trusted_unknown(native)
    native.project_interaction('s1', 3, 'interaction_request', question())
    service = allow_service(native)
    with native.inbox_read() as connection:
        reads, writes = [], []
        def authorizer(action, table, column, database, source):
            if action == sqlite3.SQLITE_READ:
                reads.append((table, column))
                if table == 'interaction_requests' and column in {'payload', 'answer', 'client_token', 'command_id'}:
                    return sqlite3.SQLITE_DENY
                if table == 'sessions' and column in {'native_title', 'title_preview', 'model', 'provider'}:
                    return sqlite3.SQLITE_DENY
            if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
                sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_DROP_TABLE}:
                writes.append(action)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        connection.set_authorizer(authorizer)
        cursor = None
        for _ in range(6):
            page = native.observe_inbox('operator', after_cursor=cursor, connection=connection)
            cursor = page.next_scan_cursor
            if cursor is None:
                break
        inspected = native.inspect_inbox('operator', occurrence, connection=connection)
        assert service._inbox_grant('operator', inspected.candidate, connection)
    assert not writes
    assert not any(table == 'transcript' for table, column in reads)


def test_response_before_request_never_invents_pending_question(native, tmp_path):
    migrate(native, tmp_path)
    native.project_interaction('s1', 5, 'interaction_response', {'request_id': 'q1'})
    native.project_interaction('s1', 4, 'interaction_request', question())
    candidates, page = all_candidates(native)
    assert candidates == []
    assert page.source_status == 'ok'
    with sqlite3.connect(native.db_path) as connection:
        assert connection.execute('SELECT resolution_kind,resolution_sequence FROM interaction_requests').fetchall() == [('interaction_response', 5)]


def test_duplicate_question_keeps_occurrence_and_original_request_sequence(native, tmp_path):
    migrate(native, tmp_path)
    native.project_interaction('s1', 2, 'interaction_request', question())
    occurrence = all_candidates(native)[0][0].occurrence
    native.project_interaction('s1', 9, 'interaction_request', question())
    assert all_candidates(native)[0][0].occurrence.key == occurrence.key
    native.project_interaction('s1', 3, 'interaction_response', {'request_id': 'q1'})
    assert native.inspect_inbox('operator', occurrence).resolution is not None


def test_source_uses_sequence_order_when_wall_clock_moves_back(native, tmp_path, monkeypatch):
    import hub.infrastructure.session_repository as repository_module
    migrate(native, tmp_path)
    monkeypatch.setattr(repository_module, '_now_iso', lambda: '2026-12-02T01:00:00Z')
    occurrence = trusted_unknown(native)
    monkeypatch.setattr(repository_module, '_now_iso', lambda: '2026-12-02T00:00:00Z')
    native.update_agent_state('s1', 'running', 'hook', 'high', 3)
    assert native.inspect_inbox('operator', occurrence).resolution is not None


def test_missing_or_changed_live_binding_hides_without_resolution(native, tmp_path):
    migrate(native, tmp_path)
    occurrence = trusted_unknown(native)
    with sqlite3.connect(native.db_path) as connection:
        connection.execute("UPDATE sessions SET attempt_id='different' WHERE session_id='s1'")
    inspected = native.inspect_inbox('operator', occurrence)
    assert inspected.candidate is None and inspected.resolution is None
    assert inspected.source_status == 'partial'


def test_exact_interaction_resolution_cannot_be_faked_by_answer_status(native, tmp_path):
    migrate(native, tmp_path)
    native.project_interaction('s1', 2, 'interaction_request', question())
    occurrence = all_candidates(native)[0][0].occurrence
    with sqlite3.connect(native.db_path) as connection:
        connection.execute("UPDATE interaction_requests SET status='answered',command_id='queued' WHERE session_id='s1'")
    inspected = native.inspect_inbox('operator', occurrence)
    assert inspected.candidate is not None
    assert inspected.resolution is None


def test_service_read_context_does_not_require_optional_schema(native):
    service = allow_service(native)
    before = dump(native.db_path)
    row = service.inbox_read_context('s1', 'operator')
    assert row['session_id'] == 's1'
    assert 'payload' not in row and 'title_preview' not in row
    assert dump(native.db_path) == before


def test_real_personal_account_source_reads_without_expiry_or_dispatch(personal_queue, tmp_path, monkeypatch):
    from tests.test_prompt_queue_service import OWNER
    _, services, sid, account_id, _, _ = personal_queue
    service = services['sessions']
    repo = service.session_repo
    repo.inbox_cursor_key = b'n' * 32
    repo.migrate_inbox(enabled=True, backup_root=tmp_path / 'personal-native-backup')
    service.inbox_authorize = lambda actor: actor in {OWNER, 'other@example.test'}
    repo.update_agent_state(sid, 'running', 'hook', 'high', 2)
    repo.update_agent_state(sid, 'unknown', 'hook', 'high', 3)
    before = dump(repo.db_path)
    commands_path = services['supervisor']._repository.db_path
    before_commands = dump(commands_path)
    def forbidden(*_args, **_kwargs):
        pytest.fail('metadata observer invoked maintenance or dispatch')
    monkeypatch.setattr(services['provider_accounts'].repository, '_expire', forbidden)
    monkeypatch.setattr(services['supervisor'], 'enqueue', forbidden)
    monkeypatch.setattr(service.transcript_repo, '_connect', forbidden)
    page = service.observe_inbox(OWNER)
    assert len(page.occurrences) == 1, page.warning_code
    occurrence = page.occurrences[0]
    assert service.authorize_item(OWNER, occurrence)
    assert service.inbox_read_context(sid, OWNER)['session_id'] == sid
    assert service.observe_inbox('other@example.test').occurrences == ()
    assert not service.authorize_item('other@example.test', occurrence)
    assert dump(repo.db_path) == before
    assert dump(commands_path) == before_commands
    # Real current account authority is re-read, never cached in evidence.
    with sqlite3.connect(commands_path) as connection:
        connection.execute("UPDATE provider_accounts SET state='signed_out' WHERE account_id=?", (account_id,))
    assert service.observe_inbox(OWNER).occurrences == ()
    assert not service.authorize_item(OWNER, occurrence)


def test_personal_account_authority_storage_failure_is_unavailable(personal_queue, tmp_path, monkeypatch):
    from tests.test_prompt_queue_service import OWNER
    _, services, sid, _, _, _ = personal_queue
    service = services['sessions']
    repo = service.session_repo
    repo.inbox_cursor_key = b'n' * 32
    repo.migrate_inbox(enabled=True, backup_root=tmp_path / 'personal-native-backup')
    service.inbox_authorize = lambda actor: actor == OWNER
    repo.update_agent_state(sid, 'running', 'hook', 'high', 2)
    repo.update_agent_state(sid, 'unknown', 'hook', 'high', 3)
    occurrence = repo.observe_inbox(OWNER).candidates[0].occurrence
    def broken(*args, **kwargs):
        raise sqlite3.DatabaseError('private account database')
    monkeypatch.setattr(services['tasks'].task_repo, 'get_session_account_binding', broken)
    with pytest.raises(InboxError, match='inbox_source_unavailable'):
        service.authorize_item(OWNER, occurrence)
    assert service.observe_inbox(OWNER).occurrences == ()


# Shared real application fixture; its own setup is outside inbox observation.
from tests.test_prompt_queue_authority import personal_queue  # noqa: F401 - shared pytest fixture


def test_opaque_unicode_identifiers_keep_scan_cursor_within_contract(native, tmp_path):
    from hub.domain.workbench_inbox import InboxObservationPage
    migrate(native, tmp_path)
    session_id, request_id = '问' * 256, '答' * 256
    native.upsert_session({'session_id': session_id, 'machine_id': 'm1', 'managed': True,
        'attempt_id': 'a2', 'process_group_id': 'g2', 'capture_quality': 'structured'})
    native.project_interaction(session_id, 2, 'interaction_request', {**question(), 'request_id': request_id})
    cursor, seen = None, set()
    for _ in range(20):
        page = native.observe_inbox('operator', after_cursor=cursor, limit=1)
        InboxObservationPage(tuple(row.occurrence for row in page.candidates), (), page.next_scan_cursor,
            page.snapshot_watermark, page.source_status, page.warning_code)
        seen.update(row.session_id for row in page.candidates)
        cursor = page.next_scan_cursor
        if cursor is None:
            break
    else:
        pytest.fail('unicode scan failed to finish')
    assert session_id in seen
