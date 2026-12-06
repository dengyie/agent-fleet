"""G3a1 foundation; native delegation deliberately remains unsupported."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
import hashlib
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from fleet_core.prompt_queue import QueueError, parse_submission
from hub.application.errors import ApplicationError
from hub.application.prompt_queue_service import PromptQueueService
from hub.application.task_service import TaskHostPolicy, TaskService
from hub.domain.prompt_queue import QueueScope
from hub.infrastructure.prompt_queue_repository import PromptQueueRepository, _QUEUE_WRITER
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
from hub.infrastructure.task_repository import SqliteTaskRepository
from tests.test_prompt_queue_repository import install_runtime_lane
from tests.test_prompt_queue_repository import idle_for, insert_command
from tests.test_runtime_input_queue_fallback import (  # noqa: F401
    convert, counts, fallback, rejected,
)
from tests.test_runtime_input_service import runtime  # noqa: F401


@pytest.fixture
def queue(tmp_path):
    path = tmp_path / 'supervisor' / 'commands.db'
    SupervisorCommandRepository(path).init()
    repository = PromptQueueRepository(path, key=bytes(range(32)), clock=lambda: 1000.)
    repository.init()
    scope = QueueScope('owner', 'runner_one', 'm1', 'a1', 'a' * 64, True, True, '')
    return repository, scope


def _submission(token='foundation'):
    return parse_submission({'client_token': token, 'text': 'queued'})


@pytest.mark.parametrize('state', ['pending', 'accepted', 'rejected', 'unknown'])
def test_reserved_item_identity_never_grants_lane_bypass(queue, state):
    repository, scope = queue
    request_id = install_runtime_lane(repository, scope, state)
    with pytest.raises(QueueError, match='writer_busy'):
        with repository._transaction(write=True) as connection:
            repository._submit_in_transaction(connection, scope, _submission(),
                _writer=_QUEUE_WRITER, item_id='pqi_ri_' + request_id[3:])
    with sqlite3.connect(repository.db_path) as connection:
        assert connection.execute('SELECT count(*) FROM prompt_queue_items').fetchone()[0] == 0


def test_reserved_item_without_lane_still_requires_fallback_permit(queue):
    repository, scope = queue
    with pytest.raises(QueueError, match='invalid_queue_action'):
        with repository._transaction(write=True) as connection:
            repository._submit_in_transaction(connection, scope, _submission(),
                _writer=_QUEUE_WRITER, item_id='pqi_ri_' + 'a' * 32)


def test_genuine_fallback_consumes_private_exact_permit(fallback, monkeypatch):
    service, _, _, _ = fallback
    original = rejected(service)
    repository = service.prompt_queue.repository
    submit = repository._submit_in_transaction
    calls = []

    def capture(connection, scope, submission, **options):
        permit = options.get('_fallback_permit')
        assert permit is not None
        calls.append((connection, permit))
        return submit(connection, scope, submission, **options)

    monkeypatch.setattr(repository, '_submit_in_transaction', capture)
    first = convert(service, original)
    assert len(calls) == 1
    assert first['replayed'] is False
    assert counts(service)[-2:] == (0, 1)
    assert convert(service, original)['replayed'] is True
    assert len(calls) == 1


@pytest.mark.parametrize('damage', [
    'request', 'session', 'command', 'generation', 'outcome', 'outcome_command',
    'operation', 'state', 'missing',
])
def test_fallback_permit_is_rechecked_on_current_exact_lane(fallback, damage):
    service, state, _, _ = fallback
    original = rejected(service)
    repository = service.prompt_queue.repository
    scope = state['queue_scope']
    with service.repository._transaction(write=True) as connection:
        permit = repository._issue_rejected_runtime_fallback_permit(connection,
            request_id=original['request_id'], session_id=scope.session_id, _writer=_QUEUE_WRITER)
        connection.execute('PRAGMA defer_foreign_keys=ON')
        if damage == 'request':
            connection.execute("UPDATE runtime_input_lanes SET request_id=?", ('ri_' + 'f' * 32,))
        elif damage == 'session':
            connection.execute("UPDATE runtime_input_lanes SET session_id='other'")
        elif damage == 'command':
            connection.execute("UPDATE runtime_input_lanes SET command_id='other'")
        elif damage == 'generation':
            connection.execute("UPDATE runtime_input_lanes SET runtime_generation=?", ('rig_' + 'f' * 64,))
        elif damage == 'outcome':
            connection.execute("UPDATE runtime_input_outcomes SET state='unknown'")
        elif damage == 'outcome_command':
            connection.execute("UPDATE runtime_input_outcomes SET command_id='other'")
        elif damage == 'operation':
            connection.execute("UPDATE runtime_input_operations SET operation='interrupt',body_cipher=NULL")
        elif damage == 'state':
            connection.execute("UPDATE runtime_input_lanes SET state='unknown'")
        else:
            connection.execute('DELETE FROM runtime_input_lanes')
        with pytest.raises(QueueError, match='writer_busy'):
            repository._submit_in_transaction(connection, scope, _submission(),
                _writer=_QUEUE_WRITER, item_id='pqi_ri_' + original['request_id'][3:],
                _fallback_permit=permit)
        assert connection.execute('SELECT count(*) FROM prompt_queue_items').fetchone()[0] == 0
        # These test-only mutations intentionally break references. Roll them
        # back rather than asking the owner to commit a damaged fixture.
        connection.rollback()


def test_fallback_permit_cannot_cross_connection_or_reserved_identity(fallback):
    service, state, _, _ = fallback
    original = rejected(service)
    repository, scope = service.prompt_queue.repository, state['queue_scope']
    with service.repository._transaction(write=True) as connection:
        permit = repository._issue_rejected_runtime_fallback_permit(connection,
            request_id=original['request_id'], session_id=scope.session_id, _writer=_QUEUE_WRITER)
        with pytest.raises(QueueError, match='invalid_queue_action'):
            repository._submit_in_transaction(connection, scope, _submission(),
                _writer=_QUEUE_WRITER, item_id='pqi_ri_' + 'f' * 32, _fallback_permit=permit)
    with service.repository._transaction(write=True) as other:
        with pytest.raises(QueueError, match='invalid_queue_action'):
            repository._submit_in_transaction(other, scope, _submission(),
                _writer=_QUEUE_WRITER, item_id='pqi_ri_' + original['request_id'][3:],
                _fallback_permit=permit)


def test_fabricated_permit_and_missing_writer_are_rejected(queue):
    repository, scope = queue
    request = install_runtime_lane(repository, scope, 'rejected')
    with repository._transaction(write=True) as connection:
        with pytest.raises(QueueError, match='queue_unavailable'):
            repository._issue_rejected_runtime_fallback_permit(connection,
                request_id=request, session_id=scope.session_id)
        with pytest.raises(QueueError, match='invalid_queue_action'):
            repository._submit_in_transaction(connection, scope, _submission(),
                _writer=_QUEUE_WRITER, item_id='pqi_ri_' + request[3:],
                _fallback_permit={'request_id': request})


def test_reserved_identity_cannot_be_used_for_ordinary_replay(fallback):
    service, state, _, _ = fallback
    original = rejected(service)
    receipt = convert(service, original)
    repository, scope = service.prompt_queue.repository, state['queue_scope']
    submission = parse_submission({'client_token': 'fallback-1', 'text': 'private supplement'})
    with pytest.raises(QueueError, match='invalid_queue_action'):
        with repository._transaction(write=True) as connection:
            repository._submit_in_transaction(connection, scope, submission,
                _writer=_QUEUE_WRITER, item_id=receipt['queue']['item_id'])
    # Omitting privileged reserved-identity arguments retains original Q's
    # metadata recovery, including a receipt first created by genuine fallback.
    assert repository.submit(scope, submission)['replayed'] is True


@pytest.mark.parametrize('field', ['session_id', 'actor', 'machine_id', 'attempt_id'])
def test_fallback_permit_cannot_cross_queue_scope(fallback, field):
    service, state, _, _ = fallback
    original = rejected(service)
    repository, scope = service.prompt_queue.repository, state['queue_scope']
    with service.repository._transaction(write=True) as connection:
        permit = repository._issue_rejected_runtime_fallback_permit(connection,
            request_id=original['request_id'], session_id=scope.session_id, _writer=_QUEUE_WRITER)
        with pytest.raises(QueueError, match='invalid_queue_action'):
            repository._submit_in_transaction(connection, replace(scope, **{field: 'other'}), _submission(),
                _writer=_QUEUE_WRITER, item_id='pqi_ri_' + original['request_id'][3:],
                _fallback_permit=permit)


@pytest.fixture
def task_binding(tmp_path):
    repository = SqliteTaskRepository(tmp_path / 'fleet.db')
    repository.init()
    task, _ = repository.create_task(machine='m1', agent_type='agy', project='fixture',
        instruction='private task body', requested_by='owner',
        provider_account_id='pa_' + 'a' * 32)
    session = {'machine_id': 'm1', 'attempt_id': task['attempt_id'], 'agent_family': 'agy',
        'provider_account_id': task['provider_account_id'],
        'session_id': 'runner_' + hashlib.sha256(b'm1').hexdigest()[:16] + '_' + task['attempt_id']}
    return repository, task, session


@pytest.mark.parametrize('query_only', [False, True])
def test_same_handle_metadata_reader_opens_nothing_and_reads_no_bodies(task_binding, monkeypatch, query_only):
    repository, task, _ = task_binding
    connection = repository._connect()
    try:
        hydrated = []

        def audited_row(cursor, values):
            hydrated.append(tuple(column[0] for column in cursor.description))
            assert 'private task body' not in values
            return sqlite3.Row(cursor, values)

        connection.row_factory = audited_row
        connection.execute(f'PRAGMA query_only={int(query_only)}')
        connection.execute('BEGIN' if query_only else 'BEGIN IMMEDIATE')
        settings = (connection.row_factory, connection.isolation_level, connection.total_changes,
            connection.execute('PRAGMA query_only').fetchone()[0],
            connection.execute('PRAGMA foreign_keys').fetchone()[0],
            tuple(tuple(row) for row in connection.execute('PRAGMA database_list')))
        statements = []
        connection.set_trace_callback(statements.append)

        def forbidden(*_args, **_kwargs):
            pytest.fail('same-handle metadata reader opened or initialized another connection')

        monkeypatch.setattr(repository, '_connect', forbidden)
        monkeypatch.setattr(repository, '_connect_readonly', forbidden)
        monkeypatch.setattr(repository, 'init', forbidden)
        monkeypatch.setattr('hub.infrastructure.sqlite.connect', forbidden)
        metadata = repository.get_session_account_binding(task['attempt_id'], 'm1', connection=connection)
        assert metadata == {key: task[key] for key in (
            'machine', 'agent_type', 'attempt_id', 'requested_by', 'provider_account_id', 'task_id')}
        assert connection.in_transaction
        assert settings == (connection.row_factory, connection.isolation_level, connection.total_changes,
            connection.execute('PRAGMA query_only').fetchone()[0],
            connection.execute('PRAGMA foreign_keys').fetchone()[0],
            tuple(tuple(row) for row in connection.execute('PRAGMA database_list')))
        assert ('task_id',) in hydrated
        assert all('instruction' not in statement and 'log_summary' not in statement
                   and 'test_summary' not in statement for statement in statements)
        assert not any(word in statement.upper() for statement in statements
                       for word in ('JOURNAL_MODE', 'CREATE ', 'INSERT ', 'UPDATE ', 'COMMIT', 'ROLLBACK'))
    finally:
        connection.close()


@pytest.mark.parametrize('invalid', [
    'inactive', 'foreign', 'wrong_row_factory', 'tuple_row_factory', 'attached', 'symlink', 'closed',
])
def test_same_handle_metadata_reader_rejects_unowned_transaction(task_binding, tmp_path, invalid):
    repository, task, _ = task_binding
    connection = repository._connect()
    try:
        if invalid in {'foreign', 'attached'}:
            connection.close()
            connection = sqlite3.connect(tmp_path / 'foreign.db', isolation_level=None)
            connection.row_factory = sqlite3.Row
            if invalid == 'attached':
                connection.execute('ATTACH DATABASE ? AS task', (str(repository.db_path),))
        if invalid != 'inactive':
            connection.execute('BEGIN')
        if invalid == 'wrong_row_factory':
            connection.row_factory = None
        if invalid == 'tuple_row_factory':
            connection.row_factory = lambda _cursor, values: values
        if invalid == 'closed':
            connection.close()
        if invalid == 'symlink':
            link = tmp_path / 'link.db'
            link.symlink_to(repository.db_path)
            repository = SqliteTaskRepository(link)
        with pytest.raises(sqlite3.ProgrammingError, match='task metadata'):
            repository.get_session_account_binding(task['attempt_id'], 'm1', connection=connection)
    finally:
        connection.close()


@pytest.mark.parametrize('stage', ['database_list', 'binding', 'metadata'])
@pytest.mark.parametrize('failure', [KeyError, IndexError])
def test_same_handle_metadata_reader_bounds_incompatible_row_shapes(task_binding, stage, failure):
    repository, task, _ = task_binding

    class BrokenNamedRow:
        def __init__(self, row):
            self.row = row

        def keys(self):
            return self.row.keys()

        def __getitem__(self, key):
            if isinstance(key, str):
                raise failure('private row implementation detail')
            return self.row[key]

    def row_factory(cursor, values):
        columns = tuple(column[0] for column in cursor.description)
        malformed = (stage == 'database_list' and columns == ('seq', 'name', 'file')
            or stage == 'binding' and columns == ('task_id',)
            or stage == 'metadata' and 'provider_account_id' in columns)
        row = sqlite3.Row(cursor, values)
        return BrokenNamedRow(row) if malformed else row

    with repository._connect() as connection:
        connection.row_factory = row_factory
        connection.execute('BEGIN IMMEDIATE')
        with pytest.raises(sqlite3.ProgrammingError, match='task metadata') as unavailable:
            repository.get_session_account_binding(task['attempt_id'], 'm1', connection=connection)
        assert 'private row implementation detail' not in str(unavailable.value)
        assert connection.row_factory is row_factory and connection.in_transaction
        assert connection.execute('PRAGMA query_only').fetchone()[0] == 0


def test_same_handle_metadata_reader_retains_old_attempt_without_result_body(task_binding):
    repository, task, _ = task_binding
    lease = repository.lease_task(machine='m1', runner_id='runner',
        provider_account_bindings=((task['provider_account_id'], 'owner'),))
    assert lease is not None
    repository.complete_task(attempt_id=lease['attempt_id'], nonce=lease['nonce'],
        exit_code=1, log_summary='private output', diff_stat='', duration_s=1)
    repository.retry_task(task['task_id'], 'owner')
    with repository._connect() as connection:
        connection.execute('BEGIN')
        found = repository.get_session_account_binding(lease['attempt_id'], 'm1', connection=connection)
        assert found is not None and found['task_id'] == task['task_id']
        assert 'result' not in found and 'instruction' not in found


@pytest.mark.parametrize('table', ['tasks', 'leases', 'results'])
def test_same_handle_metadata_reader_ignores_temp_authority_shadow(task_binding, table):
    repository, task, _ = task_binding
    with repository._connect() as connection:
        if table == 'tasks':
            connection.execute('CREATE TEMP TABLE tasks AS SELECT * FROM main.tasks')
            connection.execute("UPDATE temp.tasks SET requested_by='forged'")
        else:
            connection.execute(f'CREATE TEMP TABLE {table}(task_id,attempt_id)')
            connection.execute(f'INSERT INTO temp.{table} VALUES(?,?)',
                               ('forged-task', task['attempt_id']))
        connection.execute('BEGIN')
        metadata = repository.get_session_account_binding(task['attempt_id'], 'm1', connection=connection)
        assert metadata['requested_by'] == 'owner'


def test_same_handle_metadata_reader_accepts_main_with_unrelated_attachment(task_binding, tmp_path):
    repository, task, _ = task_binding
    with repository._connect() as connection:
        connection.execute('ATTACH DATABASE ? AS other', (str(tmp_path / 'other.db'),))
        connection.execute('CREATE TABLE other.tasks(task_id,attempt_id,requested_by)')
        connection.execute('INSERT INTO other.tasks VALUES(?,?,?)',
                           ('forged-task', task['attempt_id'], 'forged'))
        connection.execute('BEGIN IMMEDIATE')
        databases = tuple(tuple(row) for row in connection.execute('PRAGMA database_list'))
        metadata = repository.get_session_account_binding(task['attempt_id'], 'm1', connection=connection)
        assert metadata['task_id'] == task['task_id'] and metadata['requested_by'] == 'owner'
        assert connection.in_transaction
        assert tuple(tuple(row) for row in connection.execute('PRAGMA database_list')) == databases


def test_same_handle_task_admission_never_passes_task_handle_to_provider(task_binding, queue, monkeypatch):
    repository, task, session = task_binding
    queue_repository, _ = queue
    service = TaskService(repository, None, None, TaskHostPolicy())
    seen = []
    service.provider_accounts = SimpleNamespace(assert_ready=lambda identifier, machine, actor, *, connection:
        seen.append((identifier, machine, actor, connection)))
    task_connection = repository._connect()
    try:
        with queue_repository._transaction(write=True) as supervisor_connection:
            task_connection.execute('BEGIN IMMEDIATE')
            monkeypatch.setattr(repository, 'get_task_for_attempt', lambda *_: pytest.fail('hydrated Task'))
            monkeypatch.setattr(repository, 'get_task', lambda *_: pytest.fail('hydrated Task'))
            binding = service.assert_session_account(session, 'owner', task_connection=task_connection,
                supervisor_connection=supervisor_connection)
            assert binding['provider_account_id'] == task['provider_account_id']
            assert seen == [(task['provider_account_id'], 'm1', 'owner', supervisor_connection)]
            assert task_connection is not supervisor_connection
    finally:
        task_connection.close()


def test_same_handle_task_admission_rejects_ambiguous_supervisor_arguments(task_binding, queue):
    repository, _, session = task_binding
    service = TaskService(repository, None, None, TaskHostPolicy())
    with queue[0]._transaction(write=True) as connection:
        with pytest.raises(ApplicationError) as error:
            service.assert_session_account(session, 'owner', connection=connection,
                supervisor_connection=connection)
        assert (error.value.code, error.value.status) == ('tasks_unavailable', 503)


@pytest.mark.parametrize('supervisor_argument', ['connection', 'supervisor_connection'])
def test_same_handle_task_admission_cannot_lend_task_handle_to_supervisor(task_binding, supervisor_argument):
    repository, _, session = task_binding
    service = TaskService(repository, None, None, TaskHostPolicy())
    service.provider_accounts = SimpleNamespace(assert_ready=lambda *_args, **_kwargs:
        pytest.fail('Task handle was lent to Supervisor provider'))
    with repository._connect() as connection:
        connection.execute('BEGIN IMMEDIATE')
        with pytest.raises(ApplicationError) as error:
            service.assert_session_account(session, 'owner', task_connection=connection,
                **{supervisor_argument: connection})
        assert (error.value.code, error.value.status) == ('tasks_unavailable', 503)


@pytest.mark.parametrize('legacy_provider', [False, True])
def test_same_handle_task_admission_cannot_open_supervisor_after_task(task_binding, queue, legacy_provider):
    repository, _, session = task_binding
    service = TaskService(repository, None, None, TaskHostPolicy())

    def cannot_call(*_args):
        pytest.fail('source-fenced admission called a provider without an existing S connection')

    service.provider_accounts = SimpleNamespace(assert_ready=cannot_call)
    with queue[0]._transaction(write=True) as supervisor_connection:
        with repository._connect() as task_connection:
            task_connection.execute('BEGIN IMMEDIATE')
            options = {'supervisor_connection': supervisor_connection} if legacy_provider else {}
            with pytest.raises(ApplicationError) as error:
                service.assert_session_account(session, 'owner', task_connection=task_connection, **options)
            assert (error.value.code, error.value.status) == ('tasks_unavailable', 503)


def test_same_handle_queue_admission_keeps_two_handles_distinct(queue, task_binding):
    repository, _ = queue
    task_repository, _, session = task_binding
    expected = {'machine_id': 'm1', 'session_id': session['session_id'],
        'attempt_id': session['attempt_id'], 'owner_id': 'owner',
        'provider_account_id': session['provider_account_id']}
    received = []

    def admission(row, actor, **handles):
        received.append(handles)
        return expected

    sessions = SimpleNamespace(account_admission=admission,
        _check_personal_account=lambda *_args, **_kwargs: pytest.fail('split handles lost'))
    service = PromptQueueService(repository, sessions, None, None)
    task_connection = task_repository._connect()
    try:
        with repository._transaction(write=True) as supervisor_connection:
            task_connection.execute('BEGIN IMMEDIATE')
            assert service._account_binding(session, 'owner', task_connection=task_connection,
                supervisor_connection=supervisor_connection) == expected
            assert received == [{'task_connection': task_connection,
                'supervisor_connection': supervisor_connection}]
    finally:
        task_connection.close()


def test_same_handle_queue_admission_unsupported_callback_cannot_discard_fence(queue, task_binding):
    repository, _ = queue
    task_repository, _, session = task_binding
    sessions = SimpleNamespace(account_admission=lambda row, actor: {},
        _check_personal_account=lambda *_args, **_kwargs: pytest.fail('lost source fence'))
    service = PromptQueueService(repository, sessions, None, None)
    with task_repository._connect() as task_connection:
        task_connection.execute('BEGIN')
        with pytest.raises(QueueError, match='queue_unavailable'):
            service._account_binding(session, 'owner', task_connection=task_connection)


def test_same_handle_queue_admission_rejects_one_handle_for_both_stores(queue, task_binding):
    repository, _ = queue
    task_repository, _, session = task_binding
    sessions = SimpleNamespace(account_admission=lambda *_args, **_kwargs:
        pytest.fail('Task handle entered Supervisor callback'))
    service = PromptQueueService(repository, sessions, None, None)
    with task_repository._connect() as connection:
        connection.execute('BEGIN')
        with pytest.raises(QueueError, match='queue_unavailable'):
            service._account_binding(session, 'owner', task_connection=connection,
                supervisor_connection=connection)


@pytest.mark.parametrize('outcome', ['commit', 'rollback'])
def test_resource_lifetime_keeps_task_fence_through_supervisor_close(queue, task_binding, outcome):
    repository, scope = queue
    task_repository, task, _ = task_binding
    events = []
    attempted, revoked = threading.Event(), threading.Event()
    handles = {}

    def revoke():
        with sqlite3.connect(task_repository.db_path, timeout=3) as connection:
            attempted.set()
            connection.execute('BEGIN IMMEDIATE')
            connection.execute("UPDATE tasks SET state='cancelled' WHERE task_id=?", (task['task_id'],))
            connection.commit()
        revoked.set()

    @contextmanager
    def source_fence():
        # S must already own its writer before T is acquired. An independent
        # zero-wait S writer cannot begin; both files are real and distinct.
        with sqlite3.connect(repository.db_path, timeout=0) as contender:
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                contender.execute('BEGIN IMMEDIATE')
        connection = task_repository._connect()
        handles['task'] = connection
        connection.execute('BEGIN IMMEDIATE')
        events.append('task acquired after supervisor')
        try:
            yield connection
        finally:
            assert not revoked.is_set()
            with pytest.raises(sqlite3.ProgrammingError, match='closed'):
                handles['supervisor'].execute('SELECT 1')
            events.append('supervisor closed before task release')
            connection.rollback()
            connection.close()

    class Abort(Exception):
        pass

    with ThreadPoolExecutor(max_workers=1) as worker:
        future = None
        try:
            with repository._writer_transaction() as (connection, resources):
                handles['supervisor'] = connection
                resources.enter_context(source_fence())

                def trace(statement):
                    if statement in {'COMMIT', 'ROLLBACK'}:
                        assert handles['task'].in_transaction
                        assert not revoked.is_set()
                        events.append('supervisor ' + statement.lower())

                connection.set_trace_callback(trace)
                repository._submit_in_transaction(connection, scope, _submission(), _writer=_QUEUE_WRITER)
                future = worker.submit(revoke)
                assert attempted.wait(1)
                assert not revoked.wait(.05)
                if outcome == 'rollback':
                    raise Abort('rollback fixture')
        except Abort:
            assert outcome == 'rollback'
        assert future is not None
        future.result(timeout=3)
    assert revoked.is_set()
    assert events == ['task acquired after supervisor', 'supervisor ' + outcome,
                      'supervisor closed before task release']
    with sqlite3.connect(repository.db_path) as connection:
        count = connection.execute('SELECT count(*) FROM prompt_queue_items').fetchone()[0]
        assert count == (1 if outcome == 'commit' else 0)


@pytest.mark.parametrize('committed', [True, False])
def test_resource_lifetime_cleanup_failure_reports_actual_commit(queue, committed):
    repository, scope = queue

    @contextmanager
    def broken_resource():
        try:
            yield
        finally:
            raise RuntimeError('private source path cleanup failed')

    with pytest.raises(QueueError) as error:
        with repository._writer_transaction() as (connection, resources):
            resources.enter_context(broken_resource())
            repository._submit_in_transaction(connection, scope, _submission(), _writer=_QUEUE_WRITER)
            if not committed:
                raise ValueError('force original rollback')
    assert error.value.code == ('queue_source_release_unknown' if committed else 'queue_source_release_failed')
    assert error.value.committed is committed
    assert 'private' not in str(error.value)
    with sqlite3.connect(repository.db_path) as connection:
        assert connection.execute('SELECT count(*) FROM prompt_queue_items').fetchone()[0] == int(committed)


def test_resource_lifetime_cannot_suppress_original_transaction_error(queue):
    repository, scope = queue
    seen = []

    class Suppressor:
        def __enter__(self):
            return self

        def __exit__(self, kind, error, traceback):
            seen.append((kind, str(error)))
            return True

    with pytest.raises(ValueError, match='original queue failure'):
        with repository._writer_transaction() as (connection, resources):
            resources.enter_context(Suppressor())
            repository._submit_in_transaction(connection, scope, _submission(), _writer=_QUEUE_WRITER)
            raise ValueError('original queue failure')
    assert seen == [(ValueError, 'original queue failure')]
    assert repository.snapshot(scope)['items'] == []


def test_resource_lifetime_records_commit_before_connection_close_failure(queue, monkeypatch):
    repository, scope = queue

    class CloseFailure(sqlite3.Connection):
        def close(self):
            super().close()
            raise RuntimeError('injected close failure after commit')

    def connect(**_options):
        connection = sqlite3.connect(repository.db_path, factory=CloseFailure, isolation_level=None)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def bad_source():
        try:
            yield
        finally:
            raise RuntimeError('source cleanup failure')

    monkeypatch.setattr(repository, '_connect', connect)
    with pytest.raises(QueueError) as error:
        with repository._writer_transaction() as (connection, resources):
            resources.enter_context(bad_source())
            repository._submit_in_transaction(connection, scope, _submission(), _writer=_QUEUE_WRITER)
    assert (error.value.code, error.value.committed) == ('queue_source_release_unknown', True)
    with sqlite3.connect(repository.db_path) as connection:
        assert connection.execute('SELECT count(*) FROM prompt_queue_items').fetchone()[0] == 1


def test_ordinary_promotion_enters_no_source_resource(queue, task_binding, monkeypatch):
    repository, scope = queue
    task_repository, _, _ = task_binding
    repository.submit(scope, _submission())
    owner = repository._writer_transaction
    inspected = []

    @contextmanager
    def inspect_resources():
        with owner() as (connection, resources):
            yield connection, resources
            inspected.append(len(resources._exit_callbacks))

    def no_task_handle(*_args, **_kwargs):
        pytest.fail('ordinary Q opened Task resources')

    monkeypatch.setattr(repository, '_writer_transaction', inspect_resources)
    monkeypatch.setattr(task_repository, '_connect', no_task_handle)
    monkeypatch.setattr(task_repository, '_connect_readonly', no_task_handle)
    promoted = repository.promote(scope, idle_for(scope),
        lambda connection, current, _text, _item: insert_command(connection, current, 'ordinary'))
    assert promoted['command_id'] == 'ordinary'
    assert inspected == [0]
