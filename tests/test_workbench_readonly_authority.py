"""Live workbench authority uses bounded metadata through read-only stores."""
from dataclasses import asdict
import hashlib
import sqlite3
from types import SimpleNamespace

import pytest

from fleet_core.prompt_queue import QueueError
from hub.application.errors import ApplicationError
from hub.application.session_service import SessionService
from hub.domain.workbench_inbox import InboxError
from hub.infrastructure.adoption_repository import AdoptionRepository
from hub.infrastructure.provider_account_repository import ProviderAccountStoreError
from hub.infrastructure.session_repository import SessionRepository
from tests.test_adoption_repository import adoption_dict
from tests.test_prompt_queue_authority import OWNER, personal_queue  # noqa: F401 - shared fixture
from tests.test_prompt_queue_inbox import unknown


OTHER = 'other@example.test'


def _runner_session(attempt):
    return {'machine_id': 'm1', 'agent_family': 'agy', 'attempt_id': attempt,
            'session_id': 'runner_' + hashlib.sha256(b'm1').hexdigest()[:16] + '_' + attempt}


def _retained_session(services, account, task, history):
    repository = services['tasks'].task_repo
    lease = repository.lease_task(machine='m1', runner_id='readonly-fixture',
                                 provider_account_bindings=[(account, OWNER)])
    assert lease['task_id'] == task['task_id']
    if history == 'result':
        result = repository.complete_task(attempt_id=lease['attempt_id'], nonce=lease['nonce'],
            exit_code=0, log_summary='private result body', diff_stat='private diff', duration_s=1)
        assert result['stored']
        # A retained result is independently authoritative if a lease was pruned.
        with sqlite3.connect(repository.db_path) as connection:
            connection.execute('DELETE FROM leases WHERE attempt_id=?', (lease['attempt_id'],))
    else:
        repository.cancel_task(task['task_id'], OWNER)
    repository.retry_task(task['task_id'], OWNER)
    assert repository.get_task(task['task_id'])['attempt_id'] != lease['attempt_id']
    session = _runner_session(lease['attempt_id'])
    sessions = services['sessions'].session_repo
    sessions.upsert_session({**session, 'process_group_id': 'retained-group', 'managed': True,
                             'capture_quality': 'structured'})
    sessions.update_session_metadata(session['session_id'], 1, {'runtime_protocol': 'acp',
                                                               'native_identity_state': 'verified'})
    sessions.set_capabilities(session['session_id'], ['native_resume'])
    return session


def _guard_sqlite(monkeypatch, *, statements=None):
    """Assert URI/query_only and reject private values at hydration, not just DTO output."""
    original_connect = sqlite3.connect
    opened, reads = [], []
    forbidden = {
        'tasks': {'instruction'},
        'results': {'log_summary', 'diff_stat', 'diff_patch', 'test_summary'},
        'result_files': {'path', 'content'},
        'adoptions': {'pid', 'pgid', 'started_at', 'exe_path', 'actor'},
        'supervisor_commands': {'wire_json'},
        'provider_accounts': {'authorization_url', 'last_error'},
        'provider_account_operations': {'secret'},
        'prompt_queue_items': {'body_cipher'},
    }

    def checked_row(cursor, values):
        names = {column[0] for column in cursor.description}
        assert not names & {'native_file_path', 'pid', 'pgid', 'exe_path', 'instruction',
                            'log_summary', 'diff_patch', 'wire_json', 'body_cipher', 'secret'}
        assert '/private/native/session.jsonl' not in values
        return sqlite3.Row(cursor, values)

    class GuardedConnection(sqlite3.Connection):
        def __setattr__(self, key, value):
            if key == 'row_factory' and value is sqlite3.Row:
                value = checked_row
            super().__setattr__(key, value)

        def execute(self, sql, parameters=()):
            if sql.lstrip().upper().startswith('SELECT'):
                assert super().execute('PRAGMA query_only').fetchone()[0] == 1
            return super().execute(sql, parameters)

    def checked_connect(path, *args, **kwargs):
        assert kwargs.get('uri') is True and '?mode=ro' in str(path)
        assert 'factory' not in kwargs
        connection = original_connect(path, *args, **kwargs, factory=GuardedConnection)
        opened.append(str(path))
        if statements is not None:
            connection.set_trace_callback(statements.append)

        def authorize(action, table, column, database, source):
            if action == sqlite3.SQLITE_READ:
                reads.append((table, column))
                if column in forbidden.get(table, set()):
                    return sqlite3.SQLITE_DENY
            if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE}:
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_PRAGMA and table == 'journal_mode':
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(authorize)
        return connection

    monkeypatch.setattr(sqlite3, 'connect', checked_connect)
    return opened, reads


def test_readonly_task_binding_audits_only_authoritative_metadata(personal_queue, monkeypatch):
    _, services, _, _, task, _ = personal_queue
    statements = []
    opened, reads = _guard_sqlite(monkeypatch, statements=statements)

    metadata = services['tasks'].task_repo.get_session_account_binding(task['attempt_id'], 'm1')

    assert metadata == {key: task[key] for key in (
        'machine', 'agent_type', 'attempt_id', 'requested_by', 'provider_account_id', 'task_id')}
    assert len(opened) == 1 and ('tasks', 'requested_by') in reads
    selects = [statement for statement in statements if statement.lstrip().upper().startswith('SELECT')]
    assert selects and all('FROM main.' in statement for statement in selects)


@pytest.mark.parametrize('history', ['lease', 'result'])
def test_retained_attempt_after_retry_is_owner_only_and_reads_no_payload(personal_queue, monkeypatch, history):
    _, services, _, account, task, _ = personal_queue
    session = _retained_session(services, account, task, history)
    sessions = services['sessions']
    sessions.inbox_authorize = lambda actor: actor in {OWNER, OTHER}
    sessions.account_admission = lambda *_args, **_kwargs: pytest.fail('used control admission')
    opened, reads = _guard_sqlite(monkeypatch)

    binding = services['tasks'].assert_session_account_readonly(session, OWNER)
    assert binding['owner_id'] == OWNER and binding['attempt_id'] == session['attempt_id']
    assert sessions.inbox_read_context(session['session_id'], OWNER)['attempt_id'] == session['attempt_id']
    with pytest.raises(InboxError) as denied:
        sessions.inbox_read_context(session['session_id'], OTHER)
    assert denied.value.status == 404
    assert opened
    assert ('leases' if history == 'lease' else 'results', 'task_id') in reads
    assert ('provider_accounts', 'owner_id') in reads


@pytest.mark.parametrize('conflict', ['current_tasks', 'lease_and_result'])
def test_ambiguous_attempt_authority_fails_closed(personal_queue, conflict):
    _, services, _, account, task, _ = personal_queue
    repository = services['tasks'].task_repo
    attempt = task['attempt_id']
    if conflict == 'lease_and_result':
        leased = repository.lease_task(machine='m1', runner_id='fixture',
                                       provider_account_bindings=[(account, OWNER)])
        assert leased['task_id'] == task['task_id']
        attempt = leased['attempt_id']
    ambiguous, _ = repository.create_task(machine='m1', agent_type='agy', project='fixture',
        instruction='second private task', requested_by=OTHER)
    with sqlite3.connect(repository.db_path) as connection:
        if conflict == 'current_tasks':
            connection.execute('UPDATE tasks SET attempt_id=? WHERE task_id=?',
                               (attempt, ambiguous['task_id']))
        else:
            connection.execute('INSERT INTO results(attempt_id,task_id,finished_at) VALUES(?,?,?)',
                               (attempt, ambiguous['task_id'], '2026-12-02T00:00:00Z'))
    assert repository.get_session_account_binding(attempt, 'm1') is None
    with pytest.raises(ApplicationError) as denied:
        services['tasks'].assert_session_account_readonly(_runner_session(attempt), OWNER)
    assert denied.value.code == 'native_session_unbound'


def test_missing_readonly_callback_is_503_and_never_uses_control(personal_queue, tmp_path, monkeypatch):
    _, services, sid, _, _, _ = personal_queue
    sessions, queue = services['sessions'], services['prompt_queue']
    sessions.inbox_authorize = lambda actor: actor == OWNER
    queue.repository.migrate_inbox(enabled=True, backup_root=tmp_path / 'queue-inbox-backup')
    _, scope = queue.read_context(sid, OWNER)
    unknown(queue.repository, scope)
    native = sessions.inbox_read_context(sid, OWNER)
    occurrence = queue.observe_inbox(OWNER).occurrences[0]
    sessions.readonly_account_admission = None
    sessions.account_admission = lambda *_args, **_kwargs: pytest.fail('used control admission')
    monkeypatch.setattr(queue, 'read_context', lambda *_args, **_kwargs: pytest.fail('used control reader'))

    with pytest.raises(InboxError) as unavailable:
        sessions.inbox_read_context(sid, OWNER)
    assert unavailable.value.code == 'inbox_source_unavailable' and unavailable.value.status == 503
    with pytest.raises(InboxError) as unavailable:
        queue.authorize_inbox_item(OWNER, occurrence)
    assert unavailable.value.status == 503
    assert queue.observe_inbox(OWNER).occurrences == ()
    from hub.infrastructure.prompt_queue_read_context import read_context
    with queue.repository.inbox_read() as connection:
        with pytest.raises(QueueError) as unavailable:
            read_context(connection, queue, native, OWNER)
    assert unavailable.value.code == 'queue_unavailable' and unavailable.value.status == 503


def test_real_adoption_revocation_and_presence_only_readonly_metadata(tmp_path, monkeypatch):
    adoptions = AdoptionRepository(tmp_path / 'adoptions.db')
    adoptions.init()
    adoptions.upsert(adoption_dict(session_id='adopt_s1', status='adopted', agent_family='claude',
        exe_path='/private/agent/bin', native_file_path='/private/native/session.jsonl'))
    repo = SessionRepository(tmp_path / 'sessions.db')
    repo.init()
    repo.upsert_session({'session_id': 'adopt_s1', 'machine_id': 'm1', 'attempt_id': 'a1',
        'process_group_id': 'g1', 'managed': True, 'agent_family': 'claude', 'capture_quality': 'structured'})
    service = SessionService(repo, object())
    service.inbox_authorize = lambda actor: actor == OWNER
    service.supervisor = SimpleNamespace(available_actions=lambda: frozenset({'append_user_turn'}))
    service.adoptions = SimpleNamespace(adoption_repo=adoptions)

    with monkeypatch.context() as guarded:
        opened, reads = _guard_sqlite(guarded)
        access = adoptions.get_access_readonly(['adopt_s1'])['adopt_s1']
        assert asdict(access) == {'machine_id': 'm1', 'agent_family': 'claude',
                                  'status': 'adopted', 'native_file_path': 'bound'}
        assert service.inbox_read_context('adopt_s1', OWNER)['session_id'] == 'adopt_s1'
        assert opened and ('adoptions', 'native_file_path') in reads
    revoked, won = adoptions.revoke_cas('adopt_s1')
    assert won and revoked.status == 'revoked'
    with monkeypatch.context() as guarded:
        _guard_sqlite(guarded)
        assert adoptions.get_access_readonly(['adopt_s1'])['adopt_s1'].status == 'revoked'
        with pytest.raises(InboxError) as denied:
            service.inbox_read_context('adopt_s1', OWNER)
    assert denied.value.status == 404


@pytest.mark.parametrize('marker', [None, '2'])
def test_readonly_account_rejects_missing_or_future_schema(personal_queue, marker):
    _, services, _, account, _, _ = personal_queue
    repository = services['provider_accounts'].repository
    with sqlite3.connect(repository.db_path) as connection:
        if marker is None:
            connection.execute("DELETE FROM supervisor_meta WHERE key='provider_accounts_schema'")
        else:
            connection.execute("UPDATE supervisor_meta SET value=? WHERE key='provider_accounts_schema'", (marker,))
    with pytest.raises(ProviderAccountStoreError) as unavailable:
        repository.assert_ready_readonly(account, OWNER, 'm1')
    assert unavailable.value.code == 'provider_accounts_unavailable' and unavailable.value.status == 503


@pytest.mark.parametrize('failure', [sqlite3.OperationalError, OSError])
def test_readonly_account_open_errors_are_bounded_503(personal_queue, monkeypatch, failure):
    _, services, _, account, _, _ = personal_queue
    def broken(*_args, **_kwargs):
        raise failure('/private/credentials/provider-account.db')
    monkeypatch.setattr(sqlite3, 'connect', broken)
    with pytest.raises(ApplicationError) as unavailable:
        services['provider_accounts'].assert_ready_readonly(account, 'm1', OWNER)
    assert unavailable.value.code == 'provider_accounts_unavailable' and unavailable.value.status == 503
    assert '/private' not in str(unavailable.value)


@pytest.mark.parametrize('actor,machine', [(OTHER, 'm1'), (OWNER, 'other-machine')])
def test_readonly_account_requires_exact_owner_and_machine(personal_queue, actor, machine):
    _, services, _, account, _, _ = personal_queue
    with pytest.raises(ProviderAccountStoreError) as denied:
        services['provider_accounts'].repository.assert_ready_readonly(account, actor, machine)
    assert denied.value.code == 'provider_account_not_found' and denied.value.status == 404


def test_readonly_task_binding_cannot_use_foreign_owned_ready_account(personal_queue):
    _, services, _, account, task, _ = personal_queue
    with sqlite3.connect(services['provider_accounts'].repository.db_path) as connection:
        connection.execute('UPDATE provider_accounts SET owner_id=? WHERE account_id=?', (OTHER, account))
    with pytest.raises(ApplicationError) as denied:
        services['tasks'].assert_session_account_readonly(_runner_session(task['attempt_id']), OWNER)
    assert denied.value.code == 'provider_account_not_found' and denied.value.status == 404
