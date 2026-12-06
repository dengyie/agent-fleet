"""Runner credential and original Task writer evidence for internal delegation."""
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError

from flask import Flask, g
import pytest

from fleet_core.delegation import DelegationBudget, DelegationError, DelegationGrant, parse_delegation_request
from hub.domain.delegation_execution import LegacyReleaseReceipt
from hub.auth import require_runner
from hub.application.agent_delegation_service import AgentDelegationService
from hub.infrastructure.agent_delegation_repository import (
    AgentDelegationRepository, DelegationAgentRegistration, DelegationSource,
)
from hub.infrastructure.agent_delegation_runner_source import TaskRunnerDelegationAdapter
from hub.infrastructure.task_repository import SqliteTaskRepository
from tests.test_delegation_execution_admission import seed_historical_dispatched_task

OWNER = 'runner-owner@example.test'
NOW = 1796173323
BUDGET = DelegationBudget(100, 10, 100)


def dump(path):
    with sqlite3.connect(path) as connection:
        return '\n'.join(connection.iterdump())


@pytest.fixture
def ready(tmp_path):
    path = tmp_path / 'fleet.db'
    tasks = SqliteTaskRepository(path)
    tasks.init()
    repo = AgentDelegationRepository(path, clock=lambda: NOW)
    repo.migrate(enabled=True, backup_root=tmp_path / 'prebackup')
    for name, machine in [('source', 'source-machine'), ('target', 'child-machine'), ('other', 'other-machine')]:
        repo.register_agent(DelegationAgentRegistration(name, OWNER, 'workspace', 'task', 1,
            machine, 'codex', 'project'))
    parent, _ = tasks.create_task(machine='source-machine', agent_type='codex', project='project',
        instruction='root', requested_by=OWNER, now=NOW)
    lease = tasks.lease_task(machine='source-machine', runner_id='runner', now=NOW)
    source = DelegationSource(OWNER, 'source', parent['task_id'], lease['attempt_id'])
    repo.initialize_root(source, workspace_id='workspace', trace_id='trace', budget=BUDGET)
    grant = DelegationGrant('grant', OWNER, 'source', 'target', 'workspace', 'delegate', 1, NOW + 600)
    repo.put_grant(grant)
    app = Flask(__name__)
    app.config['RUNNER_CREDENTIALS'] = {'source-machine': 'source-secret', 'child-machine': 'child-secret',
        'other-machine': 'other-secret'}
    app.config['DEV_OPERATOR'] = OWNER
    service = AgentDelegationService(repo, tasks)
    adapter = TaskRunnerDelegationAdapter(service)
    raw = {'client_token': 'one', 'source_ref': source.agent_ref, 'target_ref': 'target',
        'parent_task_ref': source.task_ref, 'instruction': 'review', 'artifact_refs': [],
        'max_budget': {'max_tokens': 10, 'max_model_requests': 1, 'max_active_seconds': 10}}
    return app, repo, tasks, lease, source, grant, adapter, raw


def invoke(ready, *, raw=None, token=None, credential='source-machine:source-secret', attempt=None, nonce=None):
    app, _, _, lease, _, _, adapter, request = ready
    headers = {'X-Runner-Credential': credential} if credential is not None else {}
    with app.test_request_context('/internal-test', headers=headers):
        if token is not None:
            return adapter.find_original(token, attempt_ref=attempt or lease['attempt_id'], nonce=nonce or lease['nonce'])
        return adapter.submit(request if raw is None else raw,
            attempt_ref=attempt or lease['attempt_id'], nonce=nonce or lease['nonce'])


def invoke_release(ready, operation_ref, *, credential='source-machine:source-secret', attempt=None, nonce=None):
    app, _, _, lease, _, _, adapter, _ = ready
    headers = {'X-Runner-Credential': credential} if credential is not None else {}
    with app.test_request_context('/internal-test', headers=headers):
        return adapter.release_unstarted(operation_ref,
            attempt_ref=attempt or lease['attempt_id'], nonce=nonce or lease['nonce'])


def test_original_runner_auth_then_same_writer_derive_source_creates_one_child(ready, monkeypatch):
    app, repo, tasks, _, _, _, _, raw = ready
    opened = []
    original_connect = repo._connect

    def connect(**kwargs):
        connection = original_connect(**kwargs)
        opened.append(connection)
        return connection

    monkeypatch.setattr(repo, '_connect', connect)
    monkeypatch.setattr(tasks, '_connect', lambda: pytest.fail('second Task writer'))
    receipt, created = invoke(ready)
    assert created and receipt.delivery_channel == 'task'
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute('SELECT 1')
    assert invoke(ready) == (receipt, False)
    assert invoke(ready, token=raw['client_token']) == receipt
    assert invoke(ready, token='missing') is None
    assert len(app.url_map._rules) == 1  # Only Flask's original static route.


@pytest.mark.parametrize('credential', [None, 'source-machine:wrong', 'other-machine:other-secret',
    'child-machine:child-secret', 'source-machine:', 'invalid machine:source-secret'])
def test_ordinary_owner_or_wrong_runner_cannot_be_source(ready, credential):
    before = dump(ready[1].db_path)
    with pytest.raises(DelegationError):
        invoke(ready, credential=credential)
    assert dump(ready[1].db_path) == before


def test_operator_header_and_forged_flask_machine_do_not_authenticate_runner(ready):
    app, repo, _, lease, _, _, adapter, raw = ready
    before = dump(repo.db_path)
    with app.test_request_context('/internal', headers={'Cf-Access-Authenticated-User-Email': OWNER}):
        g.runner_machine = 'source-machine'
        with pytest.raises(DelegationError, match='delegation_runner_unsupported'):
            adapter.submit(raw, attempt_ref=lease['attempt_id'], nonce=lease['nonce'])
    assert dump(repo.db_path) == before


def test_no_request_and_platform_run_claim_are_unsupported(ready):
    _, repo, _, lease, source, _, adapter, raw = ready
    before = dump(repo.db_path)
    with pytest.raises(DelegationError, match='delegation_runner_unsupported'):
        adapter.submit(raw, attempt_ref=lease['attempt_id'], nonce=lease['nonce'])
    with pytest.raises(TypeError):
        adapter.submit(raw, owner_id=source.owner_id, source=source)
    assert dump(repo.db_path) == before


@pytest.mark.parametrize('field,value', [('owner_id', OWNER), ('machine', 'source-machine'),
    ('attempt_ref', 'forged'), ('nonce', 'forged'), ('source_authorized', True)])
def test_model_body_cannot_inject_trusted_context(ready, field, value):
    before = dump(ready[1].db_path)
    with pytest.raises(DelegationError, match='invalid_delegation_request'):
        invoke(ready, raw={**ready[7], field: value})
    assert dump(ready[1].db_path) == before


@pytest.mark.parametrize('mutation', ['nonce', 'attempt', 'machine', 'owner', 'lease_expiry',
    'task_expiry', 'state', 'scope_owner', 'scope_agent', 'registration_revision', 'registration_active'])
def test_task_source_authority_rechecked_from_original_writer(ready, mutation):
    _, repo, _, lease, source, _, _, _ = ready
    statements = {
        'nonce': ("UPDATE leases SET nonce='changed' WHERE attempt_id=?", (lease['attempt_id'],)),
        'attempt': ("UPDATE tasks SET attempt_id='changed' WHERE task_id=?", (source.task_ref,)),
        'machine': ("UPDATE tasks SET machine='other-machine' WHERE task_id=?", (source.task_ref,)),
        'owner': ("UPDATE tasks SET requested_by='other-owner' WHERE task_id=?", (source.task_ref,)),
        'lease_expiry': ("UPDATE leases SET expires_at='2000-01-01T00:00:00Z' WHERE attempt_id=?", (lease['attempt_id'],)),
        'task_expiry': ("UPDATE tasks SET expires_at='2000-01-01T00:00:00Z' WHERE task_id=?", (source.task_ref,)),
        'state': ("UPDATE tasks SET state='cancelled' WHERE task_id=?", (source.task_ref,)),
        'scope_owner': ("UPDATE agent_delegation_task_scopes SET owner_id='other-owner' WHERE task_ref=?", (source.task_ref,)),
        'scope_agent': ("UPDATE agent_delegation_task_scopes SET agent_ref='other' WHERE task_ref=?", (source.task_ref,)),
        'registration_revision': ("UPDATE agent_delegation_agents SET revision=2 WHERE agent_ref='source'", ()),
        'registration_active': ("UPDATE agent_delegation_agents SET active=0 WHERE agent_ref='source'", ()),
    }
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute(*statements[mutation])
    before = dump(repo.db_path)
    for action in (lambda: invoke(ready), lambda: invoke(ready, token='one')):
        with pytest.raises(DelegationError):
            action()
    assert dump(repo.db_path) == before


def test_nonce_mismatch_and_initial_receipt_attempt_cannot_authenticate_child(ready):
    _, repo, tasks, _, _, _, _, raw = ready
    receipt, _ = invoke(ready)
    lease = seed_historical_dispatched_task(repo.db_path, receipt, now=NOW, runner_id='historical-child')
    child_raw = {**raw, 'client_token': 'child-one', 'source_ref': 'target',
        'parent_task_ref': receipt.child_task_ref, 'target_ref': 'other'}
    repo.put_grant(DelegationGrant('child-grant', OWNER, 'target', 'other', 'workspace', 'delegate', 1, NOW + 600))
    assert lease['attempt_id'] != receipt.child_attempt_ref
    for attempt, nonce in [(receipt.child_attempt_ref, lease['nonce']), (lease['attempt_id'], 'bad')]:
        with pytest.raises(DelegationError):
            invoke(ready, raw=child_raw, credential='child-machine:child-secret', attempt=attempt, nonce=nonce)
    child_receipt, created = invoke(ready, raw=child_raw, credential='child-machine:child-secret',
        attempt=lease['attempt_id'], nonce=lease['nonce'])
    assert created and child_receipt.parent_task_ref == receipt.child_task_ref


@pytest.mark.parametrize('dispatch', [None, 'forged'])
def test_child_source_requires_original_dispatched_attempt(ready, dispatch):
    _, repo, tasks, _, _, _, _, raw = ready
    receipt, _ = invoke(ready)
    lease = seed_historical_dispatched_task(repo.db_path, receipt, now=NOW, runner_id='historical-child')
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute('UPDATE agent_delegations SET dispatched_attempt_ref=? WHERE operation_ref=?',
            (dispatch, receipt.operation_ref))
    before = dump(repo.db_path)
    child_raw = {**raw, 'source_ref': 'target', 'parent_task_ref': receipt.child_task_ref, 'target_ref': 'other'}
    with pytest.raises(DelegationError):
        invoke(ready, raw=child_raw, credential='child-machine:child-secret',
            attempt=lease['attempt_id'], nonce=lease['nonce'])
    assert dump(repo.db_path) == before


def test_final_child_source_check_rejects_changed_original_dispatch(ready, monkeypatch):
    _, repo, tasks, _, _, _, adapter, raw = ready
    receipt, _ = invoke(ready)
    lease = seed_historical_dispatched_task(repo.db_path, receipt, now=NOW, runner_id='historical-child')
    repo.put_grant(DelegationGrant('child-grant', OWNER, 'target', 'other', 'workspace', 'delegate', 1, NOW + 600))
    before = dump(repo.db_path)
    original = adapter.service._submit_in_transaction

    def change(request, *, source, connection):
        result = original(request, source=source, connection=connection)
        connection.execute("UPDATE agent_delegations SET dispatched_attempt_ref='changed' WHERE operation_ref=?",
            (receipt.operation_ref,))
        return result

    monkeypatch.setattr(adapter.service, '_submit_in_transaction', change)
    child_raw = {**raw, 'source_ref': 'target', 'parent_task_ref': receipt.child_task_ref, 'target_ref': 'other'}
    with pytest.raises(DelegationError):
        invoke(ready, raw=child_raw, credential='child-machine:child-secret',
            attempt=lease['attempt_id'], nonce=lease['nonce'])
    assert dump(repo.db_path) == before


def test_token_only_lookup_remains_original_after_revoke_and_rejects_new_body(ready, monkeypatch):
    _, repo, tasks, _, _, grant, _, raw = ready
    receipt, _ = invoke(ready)
    repo.revoke_grant(OWNER, grant.grant_id, expected_revision=1)
    monkeypatch.setattr(tasks, 'create_task', lambda **_: pytest.fail('lookup must not create'))
    assert invoke(ready, token='one') == receipt
    assert invoke(ready) == (receipt, False)
    with pytest.raises(DelegationError, match='delegation_submission_conflict'):
        invoke(ready, raw={**raw, 'instruction': 'changed'})


def test_token_lookup_is_scoped_to_original_owner_agent_and_parent(ready):
    app, repo, tasks, _, _, _, adapter, _ = ready
    receipt, _ = invoke(ready)
    other_owner = 'other-owner@example.test'
    repo.register_agent(DelegationAgentRegistration('source', other_owner, 'workspace', 'task', 1,
        'source-machine', 'codex', 'project'))
    for owner in (OWNER, other_owner):
        parent, _ = tasks.create_task(machine='source-machine', agent_type='codex', project='project',
            instruction='different parent', requested_by=owner, now=NOW)
        lease = tasks.lease_task(machine='source-machine', runner_id='other', now=NOW)
        source = DelegationSource(owner, 'source', parent['task_id'], lease['attempt_id'])
        repo.initialize_root(source, workspace_id='workspace', trace_id='trace-' + parent['task_id'], budget=BUDGET)
        with app.test_request_context('/internal', headers={'X-Runner-Credential': 'source-machine:source-secret'}):
            assert adapter.find_original('one', attempt_ref=lease['attempt_id'], nonce=lease['nonce']) is None
    assert invoke(ready, token='one') == receipt


def test_missing_trusted_root_scope_never_bootstraps_authority(ready):
    app, repo, tasks, _, _, _, adapter, raw = ready
    parent, _ = tasks.create_task(machine='source-machine', agent_type='codex', project='project',
        instruction='unregistered scope', requested_by=OWNER, now=NOW)
    lease = tasks.lease_task(machine='source-machine', runner_id='other', now=NOW)
    before = dump(repo.db_path)
    with app.test_request_context('/internal', headers={'X-Runner-Credential': 'source-machine:source-secret'}):
        with pytest.raises(DelegationError, match='delegation_source_unavailable'):
            adapter.submit({**raw, 'parent_task_ref': parent['task_id']},
                attempt_ref=lease['attempt_id'], nonce=lease['nonce'])
    assert dump(repo.db_path) == before


@pytest.mark.parametrize('mutation', ['nonce', 'attempt', 'machine', 'lease_expiry', 'state', 'scope', 'clock'])
def test_final_source_recheck_rolls_back_child_and_reservation(ready, monkeypatch, mutation):
    _, repo, _, lease, source, _, adapter, _ = ready
    before = dump(repo.db_path)
    original = adapter.service._submit_in_transaction

    def change(request, *, source, connection):
        result = original(request, source=source, connection=connection)
        if mutation == 'clock':
            repo.clock = lambda: NOW + 301
        else:
            sql = {'nonce': "UPDATE leases SET nonce='changed' WHERE attempt_id=?",
                'attempt': "UPDATE tasks SET attempt_id='changed' WHERE task_id=?",
                'machine': "UPDATE tasks SET machine='other-machine' WHERE task_id=?",
                'state': "UPDATE tasks SET state='cancelled' WHERE task_id=?",
                'scope': "UPDATE agent_delegation_task_scopes SET agent_ref='other' WHERE task_ref=?",
                'lease_expiry': "UPDATE leases SET expires_at='2000-01-01T00:00:00Z' WHERE attempt_id=?"}[mutation]
            connection.execute(sql, (lease['attempt_id'] if mutation in {'nonce', 'lease_expiry'} else source.task_ref,))
        return result

    monkeypatch.setattr(adapter.service, '_submit_in_transaction', change)
    with pytest.raises(DelegationError):
        invoke(ready)
    assert dump(repo.db_path) == before


def test_cancellation_waits_for_runner_source_writer_and_then_blocks_replay(ready, monkeypatch):
    _, repo, tasks, _, source, _, adapter, _ = ready
    entered, release, cancelling = threading.Event(), threading.Event(), threading.Event()
    original = adapter.service._submit_in_transaction

    def hold(request, *, source, connection):
        result = original(request, source=source, connection=connection)
        entered.set()
        assert release.wait(5)
        return result

    def cancel():
        cancelling.set()
        return tasks.cancel_task(source.task_ref, OWNER, now=NOW + 1)

    monkeypatch.setattr(adapter.service, '_submit_in_transaction', hold)
    with ThreadPoolExecutor(max_workers=2) as pool:
        submitted = pool.submit(invoke, ready)
        try:
            assert entered.wait(5)
            cancelled = pool.submit(cancel)
            assert cancelling.wait(5)
            assert not cancelled.done()
        finally:
            release.set()
        receipt, created = submitted.result(timeout=5)
        cancelled.result(timeout=5)
    assert created and tasks.get_task(source.task_ref)['state'] == 'cancelled'
    assert tasks.get_task(receipt.child_task_ref)['state'] == 'queued'
    with pytest.raises(DelegationError):
        invoke(ready, token='one')


@pytest.mark.parametrize('source_disposition', ['cancelled', 'expired_lease'])
def test_retained_runner_can_recover_only_original_proved_unstarted_release(ready, source_disposition):
    _, repo, tasks, lease, source, _, _, _ = ready
    receipt, created = invoke(ready)
    assert created
    tasks.cancel_task(receipt.child_task_ref, OWNER, now=NOW + 1)
    if source_disposition == 'cancelled':
        tasks.cancel_task(source.task_ref, OWNER, now=NOW + 2)
    else:
        with sqlite3.connect(repo.db_path) as connection:
            connection.execute("UPDATE leases SET expires_at='2000-01-01T00:00:00Z' WHERE attempt_id=?",
                               (lease['attempt_id'],))

    released = invoke_release(ready, receipt.operation_ref)
    expected_evidence = 'task_cancelled_unstarted:' + receipt.child_task_ref + ':' + receipt.child_attempt_ref
    expected = LegacyReleaseReceipt(receipt.operation_ref, receipt.parent_task_ref, receipt.child_task_ref,
                                    receipt.child_attempt_ref, expected_evidence)
    assert released == expected
    assert repo.budget(source)['held'] == DelegationBudget(0, 0, 0)
    assert invoke_release(ready, receipt.operation_ref) == expected


def test_retained_release_auth_rejects_forged_attempt_nonce_machine_and_unproved_child(ready):
    _, repo, tasks, lease, _source, _, _, _ = ready
    receipt, _ = invoke(ready)
    before = dump(repo.db_path)
    for credential, attempt, nonce in (
        ('source-machine:source-secret', 'forged-attempt', lease['nonce']),
        ('source-machine:source-secret', lease['attempt_id'], 'forged-nonce'),
        ('other-machine:other-secret', lease['attempt_id'], lease['nonce']),
    ):
        with pytest.raises(DelegationError, match='delegation_source_unavailable'):
            invoke_release(ready, receipt.operation_ref, credential=credential, attempt=attempt, nonce=nonce)
    assert dump(repo.db_path) == before

    assert invoke_release(ready, receipt.operation_ref) is None
    assert dump(repo.db_path) == before
    tasks.cancel_task(receipt.child_task_ref, OWNER, now=NOW + 1)
    released = invoke_release(ready, receipt.operation_ref)
    assert type(released) is LegacyReleaseReceipt
    after_first_release = dump(repo.db_path)
    assert invoke_release(ready, receipt.operation_ref) == released
    assert dump(repo.db_path) == after_first_release


def test_retained_release_receipt_is_bound_to_immutable_original_evidence(ready):
    _, repo, tasks, _, _, _, _, _ = ready
    receipt, _ = invoke(ready)
    tasks.cancel_task(receipt.child_task_ref, OWNER, now=NOW + 1)
    released = invoke_release(ready, receipt.operation_ref)
    with pytest.raises(FrozenInstanceError):
        released.evidence_ref = 'forged'

    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("UPDATE agent_delegation_reservations SET evidence_ref='forged' WHERE operation_ref=?",
                           (receipt.operation_ref,))
    with pytest.raises(DelegationError, match='delegation_store_unavailable'):
        invoke_release(ready, receipt.operation_ref)


def test_adapter_uses_original_require_runner_domain_without_registering_route(ready):
    app, _, _, lease, _, _, adapter, raw = ready

    @require_runner
    def original_runner_test_view():
        return adapter.submit(raw, attempt_ref=lease['attempt_id'], nonce=lease['nonce'])

    with app.test_request_context('/internal-test', headers={'X-Runner-Credential': 'source-machine:source-secret'}):
        receipt, created = original_runner_test_view()
        assert created and receipt.parent_task_ref == raw['parent_task_ref']


def test_runner_same_token_race_uses_one_original_writer(ready):
    barrier = threading.Barrier(2)

    def submit(_):
        barrier.wait()
        return invoke(ready)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, range(2)))
    assert sorted(created for _, created in results) == [False, True]
    assert results[0][0] == results[1][0]


def test_credentials_rechecked_per_call_and_secret_never_enters_receipt(ready):
    app, repo, _, _, _, _, _, _ = ready
    receipt, _ = invoke(ready)
    assert 'source-secret' not in repr(receipt)
    assert 'source-secret' not in dump(repo.db_path)
    app.config['RUNNER_CREDENTIALS']['source-machine'] = 'rotated'
    with pytest.raises(DelegationError, match='delegation_runner_unsupported'):
        invoke(ready, token='one')
    assert invoke(ready, token='one', credential='source-machine:rotated') == receipt


@pytest.mark.parametrize('token', [True, None, '', '../outside', 'x' * 129, {'client_token': 'one'}])
def test_token_only_lookup_requires_exact_bounded_token(ready, token):
    app, repo, _, lease, _, _, adapter, _ = ready
    before = dump(repo.db_path)
    with app.test_request_context('/internal', headers={'X-Runner-Credential': 'source-machine:source-secret'}):
        with pytest.raises(DelegationError):
            adapter.find_original(token, attempt_ref=lease['attempt_id'], nonce=lease['nonce'])
    assert dump(repo.db_path) == before


def test_connection_participation_rejects_foreign_raw_and_closed_handles(ready):
    _, repo, tasks, _, source, _, _, raw = ready
    request = parse_delegation_request(raw)
    before = dump(repo.db_path)
    with sqlite3.connect(repo.db_path, isolation_level=None) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('BEGIN IMMEDIATE')
        with pytest.raises(DelegationError, match='delegation_task_atomicity_unavailable'):
            repo.submit_task(request, source=source, task_repository=tasks, connection=connection)
        connection.rollback()
    with repo._transaction() as owned:
        other = AgentDelegationRepository(repo.db_path)
        with pytest.raises(DelegationError, match='delegation_task_atomicity_unavailable'):
            other.submit_task(request, source=source, task_repository=tasks, connection=owned)
    with pytest.raises(DelegationError, match='delegation_task_atomicity_unavailable'):
        repo.submit_task(request, source=source, task_repository=tasks, connection=owned)
    assert dump(repo.db_path) == before


def test_caught_participant_failure_rolls_back_only_its_savepoint(ready, monkeypatch):
    _, repo, tasks, _, source, _, _, raw = ready
    request = parse_delegation_request(raw)
    original = tasks.create_task

    def fail(**kwargs):
        original(**kwargs)
        raise RuntimeError('insertion observer failed')

    monkeypatch.setattr(tasks, 'create_task', fail)
    with repo._transaction() as connection:
        connection.execute("INSERT INTO task_repository_meta VALUES('preserve_outer_writer','yes')")
        with pytest.raises(RuntimeError, match='insertion observer failed'):
            repo.submit_task(request, source=source, task_repository=tasks, connection=connection)
        assert connection.in_transaction
        assert connection.execute('SELECT count(*) FROM agent_delegations').fetchone()[0] == 0
        assert connection.execute('SELECT children FROM agent_delegation_trace_totals').fetchone()[0] == 0
        assert connection.execute('SELECT held_tokens FROM agent_delegation_budget_accounts').fetchone()[0] == 0
        assert connection.execute('SELECT count(*) FROM tasks').fetchone()[0] == 1
    with sqlite3.connect(repo.db_path) as connection:
        assert connection.execute("SELECT value FROM task_repository_meta WHERE key='preserve_outer_writer'").fetchone()[0] == 'yes'


@pytest.mark.parametrize('mutation', ['row_factory', 'isolation', 'attach', 'readonly'])
def test_connection_participation_rejects_changed_or_readonly_owned_handles(ready, mutation):
    _, repo, tasks, _, source, _, _, raw = ready
    request = parse_delegation_request(raw)
    before = dump(repo.db_path)
    with repo._transaction(read_only=mutation == 'readonly') as connection:
        if mutation == 'row_factory':
            connection.row_factory = None
        elif mutation == 'isolation':
            connection.isolation_level = 'DEFERRED'
        elif mutation == 'attach':
            connection.execute("ATTACH DATABASE ':memory:' AS other")
        with pytest.raises(DelegationError, match='delegation_task_atomicity_unavailable'):
            repo.submit_task(request, source=source, task_repository=tasks, connection=connection)
    assert dump(repo.db_path) == before


@pytest.mark.parametrize('action', ['commit', 'rollback', 'close', 'executescript', 'grant', 'attach'])
def test_runner_task_creation_observer_cannot_escape_original_writer(ready, monkeypatch, action):
    _, repo, tasks, _, _, _, _, _ = ready
    before = dump(repo.db_path)
    original = tasks.create_task

    def injected(**kwargs):
        result = original(**kwargs)
        connection = kwargs['connection']
        try:
            if action in {'commit', 'rollback', 'close'}:
                getattr(connection, action)()
            elif action == 'executescript':
                connection.executescript('SELECT 1;')
            elif action == 'grant':
                connection.execute('UPDATE agent_delegation_grants SET revoked=1')
            else:
                connection.execute("ATTACH DATABASE ':memory:' AS other")
        except (DelegationError, sqlite3.Error):
            pass
        return result

    monkeypatch.setattr(tasks, 'create_task', injected)
    with pytest.raises(DelegationError, match='delegation_task_atomicity_unavailable'):
        invoke(ready)
    assert dump(repo.db_path) == before
