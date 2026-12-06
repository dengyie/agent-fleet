"""Queue inbox observations preserve the original command authority boundary."""
from dataclasses import replace
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

from fleet_core.prompt_queue import QueueError
from hub.domain.workbench_inbox import InboxError
from hub.infrastructure.supervisor_command_repository import (
    SupervisorCommandRepository, SupervisorCommandRepositoryError,
)
from tests.test_prompt_queue_repository import store, submit, idle_for, insert_command  # noqa: F401 - shared pytest fixture
from hub.infrastructure import prompt_queue_inbox
from hub.application.prompt_queue_service import PromptQueueService
from tests.test_prompt_queue_authority import personal_queue  # noqa: F401 - shared pytest fixture


def migrate(repo, tmp_path):
    return repo.migrate_inbox(enabled=True, backup_root=tmp_path / 'command-inbox-backup')


def unknown(repo, scope, *, command='c1', token='q1'):
    item = submit(repo, scope, token)['item']['item_id']
    repo.promote(scope, idle_for(scope),
                 lambda conn, scope, _text, _item: insert_command(conn, scope, command))
    repo.reconcile(scope, replace(idle_for(scope), command_id=command,
                                 execution='unknown', reason_code='result_missing'))
    return item


def dump(path):
    with sqlite3.connect(path) as connection:
        return '\n'.join(connection.iterdump())


def test_queue_inbox_requires_explicit_migration_and_independent_backup(store, tmp_path):
    repo, _, _ = store
    before = dump(repo.db_path)
    assert repo.migrate_inbox() is False
    assert dump(repo.db_path) == before
    with pytest.raises(InboxError, match='inbox_backup_required'):
        repo.migrate_inbox(enabled=True)
    assert dump(repo.db_path) == before
    assert migrate(repo, tmp_path) is True
    backup = tmp_path / 'command-inbox-backup'
    manifest = json.loads((backup / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['schema'] == 'supervisor_workbench_inbox_v1'
    assert manifest['source'] == str(repo.db_path.resolve())
    assert manifest['sha256'] == hashlib.sha256((backup / 'commands.db').read_bytes()).hexdigest()
    assert dump(backup / 'commands.db') == before
    restored = tmp_path / 'restored-commands.db'
    with sqlite3.connect(backup / 'commands.db') as source, sqlite3.connect(restored) as target:
        source.backup(target)
    assert dump(restored) == before
    SupervisorCommandRepository(restored).init()
    assert repo.migrate_inbox(enabled=True) is False
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT * FROM supervisor_workbench_inbox_meta').fetchall() == [(1, 1, 1)]


def test_unknown_occurrence_requires_recorded_entry_and_does_not_read_body(store, tmp_path, monkeypatch):
    repo, scope, _ = store
    migrate(repo, tmp_path)
    item = unknown(repo, scope)
    monkeypatch.setattr(repo, '_decrypt', lambda *_: pytest.fail('observer decrypted body'))
    before = dump(repo.db_path)
    with repo.inbox_read() as connection:
        batch = repo.observe_inbox(scope.actor, connection=connection)
    assert batch.source_status == 'ok'
    assert len(batch.candidates) == 1
    assert batch.candidates[0].item_id == item
    assert batch.candidates[0].occurrence.source_kind == 'queue'
    assert batch.candidates[0].occurrence.evidence_digest
    assert dump(repo.db_path) == before


def test_inbox_queries_are_bounded_indexed_and_reject_invalid_cursors(store, tmp_path):
    repo, scope, _ = store
    migrate(repo, tmp_path)
    unknown(repo, scope)
    with repo.inbox_read() as connection:
        plan = connection.execute(
            "EXPLAIN QUERY PLAN SELECT q.item_id,e.entry_event_id FROM prompt_queue_items q "
            "INDEXED BY idx_prompt_queue_owner LEFT JOIN prompt_queue_inbox_evidence e "
            "INDEXED BY uq_prompt_queue_inbox_active ON e.item_id=q.item_id "
            "AND e.resolution_event_id IS NULL WHERE q.operator_id=? AND q.state='unknown' "
            "AND q.item_id>? ORDER BY q.item_id LIMIT ?", ('owner', '', 32)).fetchall()
        assert any('idx_prompt_queue_owner' in row['detail'] for row in plan)
        assert any('uq_prompt_queue_inbox_active' in row['detail'] for row in plan)
        page = repo.observe_inbox('owner', limit=1, connection=connection)
    assert page.next_scan_cursor is not None
    with pytest.raises(InboxError, match='invalid_inbox_cursor'):
        repo.observe_inbox('other', after_cursor=page.next_scan_cursor)
    with pytest.raises(InboxError, match='invalid_inbox_cursor'):
        repo.observe_inbox('owner', after_cursor=('A' if page.next_scan_cursor[0] != 'A' else 'B') + page.next_scan_cursor[1:])
    for limit in (0, 33, True, 1.0):
        with pytest.raises(InboxError, match='invalid_inbox_limit'):
            repo.observe_inbox('owner', limit=limit)


def test_observer_sql_authorizer_rejects_writes_and_body_columns(store, tmp_path):
    repo, scope, _ = store
    migrate(repo, tmp_path)
    unknown(repo, scope)
    with repo.inbox_read() as connection:
        reads, writes = [], []
        def authorizer(action, arg1, arg2, database, source):
            if action == sqlite3.SQLITE_READ:
                reads.append((arg1, arg2))
            elif action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
                            sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_INDEX,
                            sqlite3.SQLITE_DROP_TABLE, sqlite3.SQLITE_DROP_INDEX}:
                writes.append((action, arg1, arg2))
            return sqlite3.SQLITE_OK
        connection.set_authorizer(authorizer)
        repo.observe_inbox(scope.actor, connection=connection)
        assert not writes
        assert not any(table == 'prompt_queue_items' and column in {
            'body_cipher', 'initial_content_digest', 'current_content_digest'} for table, column in reads)


def test_old_unknown_rows_are_partial_without_fabricated_backfill(store, tmp_path):
    repo, scope, _ = store
    unknown(repo, scope)
    migrate(repo, tmp_path)
    with repo.inbox_read() as conn:
        batch = repo.observe_inbox(scope.actor, connection=conn)
    assert batch.source_status == 'partial'
    assert batch.warning_code == 'evidence_unavailable'
    assert batch.candidates == ()
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM prompt_queue_inbox_evidence').fetchone()[0] == 0


def test_entry_survives_same_unknown_updates_and_only_exact_reconciliation_resolves(store, tmp_path):
    repo, scope, _ = store
    migrate(repo, tmp_path)
    unknown(repo, scope)
    with repo.inbox_read() as conn:
        original = repo.observe_inbox(scope.actor, connection=conn).candidates[0]
    repo.reconcile(scope, replace(idle_for(scope), command_id='c1', execution='unknown', reason_code='stale_observation'))
    with repo.inbox_read() as conn:
        current = repo.observe_inbox(scope.actor, connection=conn).candidates[0]
        assert current.occurrence.occurrence_revision == original.occurrence.occurrence_revision
        assert current.occurrence.source_revision != original.occurrence.source_revision
        assert repo.inspect_inbox(scope.actor, original.occurrence, connection=conn).resolution is None
    for evidence in (replace(idle_for(scope), command_id='other', execution='succeeded'),
                     replace(idle_for(scope), command_id='c1', attempt_id='other', execution='succeeded'),
                     replace(idle_for(scope), command_id='c1', target_digest='b'*64, execution='succeeded')):
        repo.reconcile(scope, evidence)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("UPDATE supervisor_commands SET receipt_status='succeeded',status='expired' WHERE command_id='c1'")
    with repo.inbox_read() as conn:
        assert repo.inspect_inbox(scope.actor, original.occurrence, connection=conn).resolution is None
    repo.reconcile(scope, replace(idle_for(scope), command_id='c1', execution='running'))
    with repo.inbox_read() as conn:
        inspected = repo.inspect_inbox(scope.actor, original.occurrence, connection=conn)
    assert inspected.resolution.evidence_kind == 'exact_reconciliation'
    assert inspected.resolution.evidence_digest == original.occurrence.evidence_digest
    repo.reconcile(scope, replace(idle_for(scope), command_id='c1', execution='unknown', reason_code='result_missing'))
    with repo.inbox_read() as conn:
        repeated = repo.observe_inbox(scope.actor, connection=conn).candidates[0]
    assert repeated.occurrence.occurrence_revision != original.occurrence.occurrence_revision


@pytest.mark.parametrize('corruption', [
    'CREATE TABLE prompt_queue_inbox_unrecognised(x)',
    'CREATE TRIGGER unexpected_queue_inbox_trigger AFTER INSERT ON prompt_queue_inbox_evidence BEGIN SELECT 1; END',
    'UPDATE supervisor_workbench_inbox_meta SET minimum_reader_version=2',
    'DROP INDEX idx_prompt_queue_inbox_owner',
])
def test_optional_schema_corruption_fails_closed_before_supervisor_base_ddl(store, tmp_path, corruption):
    repo, _, _ = store
    migrate(repo, tmp_path)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute(corruption)
        conn.execute('DROP INDEX idx_supervisor_poll')
    before = dump(repo.db_path)
    with pytest.raises(SupervisorCommandRepositoryError, match='command_unavailable'):
        SupervisorCommandRepository(repo.db_path).init()
    assert dump(repo.db_path) == before


def test_supervisor_startup_revalidates_optional_schema_after_writer_lock(store, monkeypatch):
    repo, _, _ = store
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('DROP INDEX idx_supervisor_poll')
    original = prompt_queue_inbox.inspect_optional_schema
    calls = []
    def race(connection):
        calls.append(1)
        result = original(connection)
        if len(calls) == 1:
            # Inject a competing partial installation after read-only preflight,
            # before SupervisorCommandRepository acquires BEGIN IMMEDIATE.
            with sqlite3.connect(repo.db_path) as competing:
                competing.execute('CREATE TABLE supervisor_workbench_inbox_fragment(x)')
        return result
    monkeypatch.setattr(prompt_queue_inbox, 'inspect_optional_schema', race)
    with pytest.raises(SupervisorCommandRepositoryError, match='command_unavailable'):
        SupervisorCommandRepository(repo.db_path).init()
    assert len(calls) == 2
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='idx_supervisor_poll'").fetchone() is None
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='supervisor_workbench_inbox_fragment'").fetchone()


def test_install_failure_rolls_back_schema_but_retains_independent_backup(store, tmp_path, monkeypatch):
    repo, _, _ = store
    before = dump(repo.db_path)
    broken = dict(prompt_queue_inbox.DDL)
    broken['uq_prompt_queue_inbox_active'] = 'CREATE INDEX deliberately_invalid'
    monkeypatch.setattr(prompt_queue_inbox, 'DDL', broken)
    with pytest.raises(InboxError, match='inbox_source_unavailable'):
        repo.migrate_inbox(enabled=True, backup_root=tmp_path / 'command-inbox-backup')
    assert dump(repo.db_path) == before
    assert dump(tmp_path / 'command-inbox-backup' / 'commands.db') == before


def test_explicit_migration_rechecks_schema_after_readonly_preflight(store, tmp_path, monkeypatch):
    repo, _, _ = store
    original = prompt_queue_inbox.inspect_optional_schema
    calls = []
    def race(connection):
        calls.append(1)
        result = original(connection)
        if len(calls) == 1:
            with sqlite3.connect(repo.db_path) as competing:
                competing.execute('CREATE TABLE prompt_queue_inbox_future(x)')
        return result
    monkeypatch.setattr(prompt_queue_inbox, 'inspect_optional_schema', race)
    with pytest.raises(InboxError, match='inbox_source_unavailable'):
        repo.migrate_inbox(enabled=True, backup_root=tmp_path / 'command-inbox-backup')
    assert len(calls) == 2
    assert not (tmp_path / 'command-inbox-backup').exists()
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='supervisor_workbench_inbox_meta'").fetchone() is None


def test_hard_source_budget_uses_keyset_and_owner_isolation(store, tmp_path):
    repo, base, _ = store
    migrate(repo, tmp_path)
    for index in range(34):
        scope = replace(base, session_id=f'runner_{index}')
        unknown(repo, scope, command=f'c{index}', token=f'q{index}')
    first = repo.observe_inbox(base.actor)
    assert len(first.candidates) == 32
    assert first.source_status == 'partial'
    second = repo.observe_inbox(base.actor, after_cursor=first.next_scan_cursor)
    assert len(second.candidates) == 2
    assert second.source_status == 'ok'
    assert second.next_scan_cursor is None
    assert not ({row.item_id for row in first.candidates} & {row.item_id for row in second.candidates})
    assert repo.observe_inbox('other').candidates == ()


def test_reconciliation_resolution_order_uses_event_revision_not_wall_clock(store, tmp_path):
    repo, scope, clock = store
    migrate(repo, tmp_path)
    unknown(repo, scope)
    occurrence = repo.observe_inbox(scope.actor).candidates[0].occurrence
    clock[0] -= 1
    repo.reconcile(scope, replace(idle_for(scope), command_id='c1', execution='succeeded'))
    assert repo.inspect_inbox(scope.actor, occurrence).resolution is not None


def test_schema_absence_does_not_change_existing_queue_writers_or_startup(store):
    repo, scope, _ = store
    unknown(repo, scope)
    SupervisorCommandRepository(repo.db_path).init()
    with sqlite3.connect(repo.db_path) as conn:
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name LIKE '%inbox%'").fetchall()


def inbox_service(repo, scope, monkeypatch):
    sessions = SimpleNamespace(inbox_read_context=lambda session, actor: {
        'session_id': scope.session_id, 'machine_id': scope.machine_id, 'attempt_id': scope.attempt_id})
    service = PromptQueueService(repo, sessions, SimpleNamespace(), SimpleNamespace(),
                                 authorize=lambda actor: actor == scope.actor)
    from hub.infrastructure import prompt_queue_read_context
    monkeypatch.setattr(prompt_queue_read_context, 'read_context',
        lambda connection, queue, native, actor: replace(scope, actor=actor, can_control=actor == scope.actor))
    return service


def test_service_partial_scan_never_contains_resolution_and_rechecks_authority(store, tmp_path, monkeypatch):
    repo, scope, _ = store
    migrate(repo, tmp_path)
    unknown(repo, scope)
    service = inbox_service(repo, scope, monkeypatch)
    initial = service.observe_inbox(scope.actor, limit=1)
    assert initial.source_status == 'partial'
    assert initial.resolutions == ()
    occurrence = initial.occurrences[0]
    repo.reconcile(scope, replace(idle_for(scope), command_id='c1', execution='running'))
    inspected = service.inspect_inbox_occurrence(scope.actor, occurrence)
    assert inspected.source_status == 'ok'
    assert len(inspected.resolutions) == 1
    assert inspected.occurrences == ()
    service.authorize = lambda _actor: False
    assert service.observe_inbox(scope.actor).occurrences == ()
    assert service.inspect_inbox_occurrence(scope.actor, occurrence).resolutions == ()
    assert service.authorize_inbox_item(scope.actor, occurrence) is False


def test_service_storage_error_hides_resolution_and_invalid_cursor_is_not_accepted(store, tmp_path, monkeypatch):
    repo, scope, _ = store
    migrate(repo, tmp_path)
    unknown(repo, scope)
    service = inbox_service(repo, scope, monkeypatch)
    occurrence = service.observe_inbox(scope.actor).occurrences[0]
    with pytest.raises(QueueError, match='invalid_cursor'):
        service.observe_inbox(scope.actor, after_cursor='tampered')
    def broken(*_args, **_kwargs):
        raise sqlite3.DatabaseError('private source path')
    monkeypatch.setattr(service.sessions, 'inbox_read_context', broken)
    assert service.observe_inbox(scope.actor).occurrences == ()
    assert service.inspect_inbox_occurrence(scope.actor, occurrence).resolutions == ()
    with pytest.raises(InboxError, match='inbox_source_unavailable'):
        service.authorize_inbox_item(scope.actor, occurrence)


def test_real_personal_account_observer_is_readonly_and_revocation_hides(personal_queue, tmp_path, monkeypatch):
    _, services, sid, _account, _task, _raw = personal_queue
    service = services['prompt_queue']
    repo = service.repository
    migrate(repo, tmp_path)
    from tests.test_prompt_queue_service import OWNER
    services['sessions'].inbox_authorize = lambda actor: actor == OWNER
    _, scope = service.read_context(sid, OWNER)
    unknown(repo, scope)
    before = dump(repo.db_path)
    def forbidden(*_args, **_kwargs):
        pytest.fail('read-only inbox called source maintenance or dispatch')
    for name in ('_decrypt', 'snapshot', '_expire', '_purge_terminal_bodies', '_reconcile', 'promote'):
        monkeypatch.setattr(repo, name, forbidden)
    monkeypatch.setattr(services['provider_accounts'].repository, '_expire', forbidden)
    monkeypatch.setattr(services['supervisor'], 'enqueue', forbidden)
    page = service.observe_inbox(OWNER)
    assert page.source_status == 'ok', page.warning_code
    assert len(page.occurrences) == 1
    occurrence = page.occurrences[0]
    assert service.authorize_inbox_item(OWNER, occurrence)
    assert service.inspect_inbox_occurrence(OWNER, occurrence).resolutions == ()
    assert dump(repo.db_path) == before
    service.authorize = lambda _actor: False
    assert service.observe_inbox(OWNER).occurrences == ()
    assert service.authorize_inbox_item(OWNER, occurrence) is False
    assert service.inspect_inbox_occurrence(OWNER, occurrence).resolutions == ()


def test_real_personal_inbox_all_connections_are_readonly(personal_queue, tmp_path, monkeypatch):
    from tests.test_prompt_queue_service import OWNER
    _, services, sid, _, _, _ = personal_queue
    service = services['prompt_queue']
    services['sessions'].inbox_authorize = lambda actor: actor == OWNER
    migrate(service.repository, tmp_path)
    _, scope = service.read_context(sid, OWNER)
    unknown(service.repository, scope)
    original_connect = sqlite3.connect
    reads, opened = [], []
    def checked_connect(path, *args, **kwargs):
        assert kwargs.get('uri') is True and '?mode=ro' in str(path), 'inbox opened a writable connection'
        opened.append(str(path))
        connection = original_connect(path, *args, **kwargs)
        def authorize(action, table, column, database, source):
            if action == sqlite3.SQLITE_READ:
                reads.append((table, column))
            if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE}:
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_PRAGMA and table == 'journal_mode':
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        connection.set_authorizer(authorize)
        return connection
    monkeypatch.setattr(sqlite3, 'connect', checked_connect)
    page = service.observe_inbox(OWNER)
    assert page.source_status == 'ok' and len(page.occurrences) == 1, page.warning_code
    occurrence = page.occurrences[0]
    assert service.authorize_inbox_item(OWNER, occurrence)
    assert len(service.inspect_inbox_occurrence(OWNER, occurrence).occurrences) == 1
    assert opened
    assert not any(table == 'tasks' and column == 'instruction' for table, column in reads)
    assert not any(table == 'results' and column in {'log_summary', 'test_summary'} for table, column in reads)
    assert not any(table == 'supervisor_commands' and column == 'wire_json' for table, column in reads)
