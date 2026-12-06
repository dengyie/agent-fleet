"""Exact W2 provider revision admission through Hub lease and node runtime."""
from __future__ import annotations

from datetime import datetime, timezone
from contextlib import closing
import hashlib
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleet_core.control import generate_ed25519_keypair
from hub.bootstrap import create_app
from support.hub_env import HubStores
from tools.adapters.agy import AgyAdapter
from tools.adapters.native_resume import build_resume_argv, continuation_options
from tools.providers.agy_accounts import AgyAccounts
from test_provider_account_e2e import PEER, eventually, submit
from test_provider_accounts import hub as revision_hub
import test_provider_accounts as revision_fixtures
from test_provider_account_binding import load_runner
from tools.spawn_policy import UnsafeInstruction

ACTOR = 'operator@example.test'
OWNER_DIGEST = hashlib.sha256(ACTOR.encode()).hexdigest()


@pytest.fixture
def profile_chain(tmp_path, monkeypatch):
    if os.name == 'nt':
        pytest.skip('Full Hub requires POSIX ownership; node account checks are portable')
    monkeypatch.setenv('GOOGLE_API_KEY', 'ambient-private-google')
    stores = HubStores(tmp_path / 'hub')
    stores.store.save_snapshot('fixture', {'machine': 'fixture', 'reachable': True,
        'timestamp': datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
        'agents': {'agy': {'installed': True,
            'provider_accounts': {'schema_version': 1}}}})
    private, public = generate_ed25519_keypair()
    app = create_app(stores.config(dev_operator=ACTOR, supervisor_enabled=True,
        supervisor_signing_raw=private, session_encryption_raw=b'k' * 32,
        supervisor_credentials={'fixture': 'secret'}, runner_credentials={'fixture': 'runner'},
        project_whitelist={'fixture': ['fleet']}, workbench_profiles_enabled=True,
        workbench_profile_migrations_enabled=True))
    from tools.supervisor.supervisor import Supervisor
    from tools.supervisor.control_client import ControlClient, NonceStore
    from tools.providers.agy_auth import AgyAccountControl

    cfg = SimpleNamespace(supervisor_manifest_dir=tmp_path / 'node', machine='fixture',
        agents={'agy': {'command': [sys.executable, str(PEER)]}})
    supervisor = Supervisor(cfg.supervisor_manifest_dir, 'fixture')
    node_accounts = AgyAccountControl(cfg, supervisor)
    def transport(path, data, headers):
        with app.test_client() as client:
            response = client.post(path, json=data, headers=headers)
            return response.status_code, response.json
    control = ControlClient(hub_url='https://fixture.invalid', machine_id='fixture', credential='secret',
        hub_public_key=public, public_supervisor=supervisor, provider_accounts=node_accounts,
        nonce_store=NonceStore(tmp_path / 'nonce'), transport=transport)
    hub_client = app.test_client()
    # Reuse the real account store initialized by app composition and bind the
    # same runner delivery service used by the HTTP route.
    services = app.extensions['fleet']['services']
    accounts = services['provider_accounts']
    accounts.authorize = lambda actor: actor == ACTOR
    services['runner'].provider_accounts = accounts
    yield hub_client, control, node_accounts, supervisor, stores, accounts, services
    node_accounts.close()
    for session in list(supervisor._entries):
        supervisor.terminate_session(session, grace_s=.1)


def create_ready_account(chain, name='profile-account'):
    client, control, node_accounts, _, _, accounts, _ = chain
    created = client.post('/api/machines/fixture/provider-accounts', json={
        'name': name, 'client_token': 'create-' + name})
    assert created.status_code == 201, created.json
    identifier = created.json['account']['account_id']
    assert control.poll_once()['ok']
    flow = submit(chain, identifier, 'login', 'login-' + name)['operation']
    waiting = eventually(lambda: accounts.get(identifier, ACTOR)['account'],
        lambda row: row['state'] in {'waiting', 'failed'})
    assert waiting['state'] == 'waiting', waiting
    submit(chain, identifier, 'submit_login', 'answer-' + name,
        login_command_id=flow['command_id'], response='fixture-code')
    ready = eventually(lambda: accounts.get(identifier, ACTOR)['account'],
        lambda row: row['state'] in {'ready', 'failed'})
    assert ready['state'] == 'ready', ready
    return identifier, ready


def login_again(chain, identifier, token):
    _, _, _, _, _, accounts, _ = chain
    flow = submit(chain, identifier, 'login', 'login-' + token)['operation']
    waiting = eventually(lambda: accounts.get(identifier, ACTOR)['account'],
        lambda row: row['state'] in {'waiting', 'failed'})
    assert waiting['state'] == 'waiting', waiting
    submit(chain, identifier, 'submit_login', 'answer-' + token,
        login_command_id=flow['command_id'], response='fixture-code')
    ready = eventually(lambda: accounts.get(identifier, ACTOR)['account'],
        lambda row: row['state'] in {'ready', 'failed'})
    assert ready['state'] == 'ready', ready
    return ready


def create_profile_task(chain, identifier, revision, token):
    client, _, _, _, _, _, services = chain
    service = services['workbench_profiles']
    target = service.registry.list(ACTOR)[0]
    created = service.create(ACTOR, {'client_token': 'profile-' + token, 'profile': {
        'display_name': 'Exact account ' + token,
        'registered_project_id': target.project_id,
        'registered_project_revision': target.revision, 'family': 'agy',
        'provider_account_id': identifier, 'provider_account_revision': revision}})
    profile = created['profile']
    result = service.launch(ACTOR, profile['profile_id'], {
        'expected_profile_revision': profile['revision'], 'instruction': 'Inspect fixture',
        'client_token': 'launch-' + token})
    return result


def test_old_runner_cannot_lease_profile_task_after_account_revision_changes(profile_chain):
    chain = profile_chain
    identifier, original = create_ready_account(chain)
    launched = create_profile_task(chain, identifier, original['revision'], 'stale')
    changed = login_again(chain, identifier, 'stale-again')
    assert changed['revision'] > launched['profile_snapshot']['provider_account_revision']

    leased = chain[6]['runner'].poll('fixture', 'legacy-runner',
        provider_accounts_schema=1)['task']
    assert leased is None, 'old-capability runner must leave a profile-bound task queued'
    task = chain[6]['runner'].repo.get_task(launched['task']['task_id'])
    assert task['state'] == 'queued'


def test_revision_two_launch_cannot_deliver_after_real_revision_three_login_report(revision_hub,
                                                                                 tmp_path):
    """The exact original report reproducer, with no mocked policy/account row."""
    from hub.application.native_target_registry import NativeTargetRegistry
    from hub.application.task_service import TaskHostPolicy
    from hub.application.workbench_profile_service import WorkbenchProfileService
    from hub.infrastructure.agent_profile_repository import AgentProfileRepository

    chain = revision_hub
    identifier = revision_fixtures.signed_out(chain)
    login = revision_fixtures.operate(chain, identifier, 'login', 'revision-two-login')
    assert login.status_code == 202
    revision_fixtures.dispatch(chain)
    assert revision_fixtures.report(chain, login.json['operation'], 'ready').json['accepted']
    assert chain[3].get(identifier, ACTOR)['account']['revision'] == 2
    now = chain[5][0]
    chain[0].store.save_snapshot('mac-local', {'machine': 'mac-local', 'reachable': True,
        'timestamp': datetime.fromtimestamp(now, timezone.utc).isoformat().replace('+00:00', 'Z'),
        'agents': {'agy': {'installed': True, 'provider_accounts': {'schema_version': 1}}}})
    tasks = chain[1].extensions['fleet']['services']['tasks']
    policy = TaskHostPolicy(project_whitelist={'mac-local': ['fleet']})
    profiles = AgentProfileRepository(tasks.task_repo.db_path, clock=lambda: now)
    profiles.migrate(enabled=True, backup_root=tmp_path / 'profiles-backup')
    registry = NativeTargetRegistry(policy, chain[0].store,
        native_authorized=lambda _: True, clock=lambda: now)
    service = WorkbenchProfileService(profiles, registry, tasks, provider_accounts=chain[3])
    target = registry.list(ACTOR)[0]
    profile = service.create(ACTOR, {'client_token': 'revision-profile', 'profile': {
        'display_name': 'Revision two', 'registered_project_id': target.project_id,
        'registered_project_revision': target.revision, 'family': 'agy',
        'provider_account_id': identifier, 'provider_account_revision': 2}})['profile']
    launched = service.launch(ACTOR, profile['profile_id'], {'expected_profile_revision': 1,
        'instruction': 'Inspect fixture', 'client_token': 'revision-launch'})
    login = revision_fixtures.operate(chain, identifier, 'login', 'revision-three-login')
    assert login.status_code == 202
    revision_fixtures.dispatch(chain)
    assert revision_fixtures.report(chain, login.json['operation'], 'ready').json['accepted']
    assert chain[3].get(identifier, ACTOR)['account']['revision'] == 3
    headers = {'X-Runner-Credential': 'mac-local:runner-secret'}
    for capability in ({'provider_accounts_schema': 1},
                       {'provider_accounts_schema': 1, 'profile_binding_schema': 1}):
        response = chain[2].post('/api/commands/poll', json=capability, headers=headers)
        assert response.status_code == 200 and response.json['task'] is None
    assert tasks.task_repo.get_task(launched['task']['task_id'])['state'] == 'queued'
    assert service.launch_receipt(ACTOR, profile['profile_id'], 'revision-launch')[
        'profile_snapshot']['provider_account_revision'] == 2


def test_profile_capability_leases_only_current_exact_hub_revision(profile_chain):
    chain = profile_chain
    stale_id, stale = create_ready_account(chain, 'stale-profile')
    stale_launch = create_profile_task(chain, stale_id, stale['revision'], 'stale-current')
    login_again(chain, stale_id, 'stale-current-again')

    current_id, current = create_ready_account(chain, 'current-profile')
    current_launch = create_profile_task(chain, current_id, current['revision'], 'current')
    lease = chain[6]['runner'].poll('fixture', 'profile-runner', provider_accounts_schema=1,
        profile_binding_schema=1)['task']
    assert lease['task_id'] == current_launch['task']['task_id']
    assert lease['provider_account_revision'] == current['revision']
    stale_row = chain[6]['runner'].repo.get_task(stale_launch['task']['task_id'])
    current_row = chain[6]['runner'].repo.get_task(current_launch['task']['task_id'])
    assert stale_row['state'] == 'queued' and current_row['state'] == 'leased'


def test_node_rejects_lease_revision_race_and_keeps_hub_revision_distinct_from_generation(profile_chain,
                                                                                          tmp_path):
    chain = profile_chain
    identifier, initial = create_ready_account(chain, 'node-race')
    launched = create_profile_task(chain, identifier, initial['revision'], 'node-race')
    runner = chain[6]['runner']
    lease = runner.poll('fixture', 'profile-runner', provider_accounts_schema=1,
        profile_binding_schema=1)['task']
    assert lease['task_id'] == launched['task']['task_id']
    assert lease['provider_account_revision'] == initial['revision']

    account_root = chain[2].accounts.root
    state = AgyAccounts(account_root).read(identifier)
    adapter = AgyAdapter(command=[sys.executable, str(PEER)]).bind_account(
        account_root, identifier, OWNER_DIGEST, generation=state['generation'],
        expected_revision=lease['provider_account_revision'])
    argv = adapter.build_argv('Inspect fixture')
    recipe = continuation_options('agy', argv)
    resumed = build_resume_argv('agy', argv[0], 'account-fixture-session', 'Inspect retained', recipe)
    for command in (argv, resumed):
        assert command.count('--account-revision') == 1
        assert command[command.index('--account-revision') + 1] == str(initial['revision'])
    changed = login_again(chain, identifier, 'node-race-again')
    assert changed['revision'] > lease['provider_account_revision']
    trace = AgyAccounts(account_root).profile(identifier) / 'fixture-trace.jsonl'
    launches = trace.with_name('fixture-launches.jsonl')
    before = trace.read_bytes()
    before_launches = launches.read_bytes()
    result = subprocess.run(argv, cwd=tmp_path, env=adapter.execution_env(tmp_path),
        capture_output=True, text=True, timeout=10, check=False)
    assert result.returncode == 127
    assert 'provider_unavailable' in result.stdout
    assert trace.read_bytes() == before, 'stale lease must fail before spawning the vendor peer'
    assert launches.read_bytes() == before_launches, 'stale lease must cause zero vendor starts'
    assert launched['profile_snapshot']['provider_account_revision'] != state['generation']
    resumed_result = subprocess.run(resumed, cwd=tmp_path, env=adapter.execution_env(tmp_path),
        capture_output=True, text=True, timeout=10, check=False)
    assert resumed_result.returncode == 127
    assert trace.read_bytes() == before
    assert launches.read_bytes() == before_launches
    current = AgyAccounts(account_root).read(identifier)
    # Even deliberately matching the new local generation cannot authorize an
    # old Hub revision. This failure exercises revision, not the older fence.
    latest_generation = AgyAdapter(command=[sys.executable, str(PEER)]).bind_account(
        account_root, identifier, OWNER_DIGEST, generation=current['generation'],
        expected_revision=lease['provider_account_revision'])
    rejected = subprocess.run(latest_generation.build_argv('Inspect stale revision'), cwd=tmp_path,
        env=latest_generation.execution_env(tmp_path), capture_output=True, text=True,
        timeout=10, check=False)
    assert rejected.returncode == 127
    assert trace.read_bytes() == before
    assert launches.read_bytes() == before_launches


def test_same_revision_worker_executes_when_node_generation_has_different_number(profile_chain,
                                                                                tmp_path):
    chain = profile_chain
    identifier, original = create_ready_account(chain, 'distinct-generation')
    state = chain[2].accounts.read(identifier)
    assert original['revision'] == state['revision'] != state['generation']
    adapter = AgyAdapter(command=[sys.executable, str(PEER)]).bind_account(chain[2].accounts.root,
        identifier, OWNER_DIGEST, generation=state['generation'], expected_revision=state['revision'])
    result = subprocess.run(adapter.build_argv('Inspect fixture'), cwd=tmp_path,
        env=adapter.execution_env(tmp_path), capture_output=True, text=True, timeout=10, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'Fixture account admitted' in result.stdout


def test_durable_supervisor_continuation_preserves_frozen_revision_and_refuses_new_login(
        profile_chain, tmp_path):
    from tools.supervisor.supervisor import Supervisor

    chain = profile_chain
    identifier, ready = create_ready_account(chain, 'durable-revision')
    account_root = chain[2].accounts.root
    state = chain[2].accounts.read(identifier)
    adapter = AgyAdapter(command=[sys.executable, str(PEER)]).bind_account(account_root,
        identifier, OWNER_DIGEST, generation=state['generation'], expected_revision=ready['revision'])
    manifests = tmp_path / 'revision-manifests'
    owner = Supervisor(manifests, 'fixture')
    manifest = owner.launch(agent='agy', command=adapter.build_argv('Inspect fixture'),
        cwd=str(tmp_path), env_allowlist=adapter.execution_env(tmp_path),
        session_id='runner_profile_revision', capability_manifest={'provider_account_id': identifier})
    rows = []
    assert owner.wait_session(manifest.session_id, timeout_s=5, on_line=rows.append).exit_code == 0, rows
    restored = Supervisor(manifests, 'fixture')
    assert restored.continuation_ready(manifest.session_id)
    retained = restored._entries[manifest.session_id]
    assert retained.resume_options.count('--account-revision') == 1
    at = retained.resume_options.index('--account-revision')
    assert retained.resume_options[at + 1] == str(ready['revision'])
    argv = build_resume_argv('agy', retained.exe_path, retained.resume_token,
        'Inspect retained', retained.resume_options)

    login_again(chain, identifier, 'durable-revision-again')
    launches = chain[2].accounts.profile(identifier) / 'fixture-launches.jsonl'
    before = launches.read_bytes()
    result = subprocess.run(argv, cwd=tmp_path, env=retained.env,
        capture_output=True, text=True, timeout=10, check=False)
    assert result.returncode == 127
    assert 'provider_unavailable' in result.stdout
    assert launches.read_bytes() == before, 'restored continuation must cause zero vendor starts'


@pytest.mark.parametrize('option', ['--account-generation', '--account-revision'])
def test_worker_rejects_zero_valued_partial_account_fence_before_vendor_spawn(
        monkeypatch, capsys, option):
    from tools.providers import agy_worker

    spawned = []
    def unexpected_spawn(*args, **kwargs):
        spawned.append((args, kwargs))
        raise OSError('fixture spawn observed')

    monkeypatch.setattr(agy_worker.signal, 'signal', lambda *_: None)
    monkeypatch.setattr(agy_worker, 'popen_local', unexpected_spawn)
    status = agy_worker.main(['--vendor-command', '["agy", "acp"]', '--instruction', 'fixture',
        option, '0'])
    assert status == 127
    assert spawned == [], 'even a zero-valued supplied fence must activate account validation'
    assert 'provider_unavailable' in capsys.readouterr().out


def test_old_capability_skips_current_profile_and_keeps_ordinary_binding_contract(profile_chain):
    chain = profile_chain
    identifier, ready = create_ready_account(chain, 'legacy-compatible')
    launched = create_profile_task(chain, identifier, ready['revision'], 'legacy-compatible')
    tasks = chain[6]['runner'].repo
    ordinary, _ = tasks.create_task(machine='fixture', agent_type='agy', project='fleet',
        instruction='Ordinary fixture', requested_by=ACTOR, provider_account_id=identifier)
    leased = chain[6]['runner'].poll('fixture', 'legacy-node', provider_accounts_schema=1)['task']
    assert leased['task_id'] == ordinary['task_id']
    assert leased['provider_account_id'] == identifier and 'provider_account_revision' not in leased
    assert tasks.get_task(launched['task']['task_id'])['state'] == 'queued'


@pytest.mark.parametrize('schema', [None, False, True, 0, 2, '1', [], {}])
def test_profile_capability_http_rejects_non_integer_one_without_consuming_task(profile_chain, schema):
    client = profile_chain[0]
    response = client.post('/api/commands/poll', json={
        'provider_accounts_schema': 1, 'profile_binding_schema': schema},
        headers={'X-Runner-Credential': 'fixture:runner'})
    assert response.status_code == 400
    assert response.json['error'] == 'invalid_runner_capability'


def test_profile_capability_requires_the_existing_account_capability(profile_chain):
    response = profile_chain[0].post('/api/commands/poll', json={'profile_binding_schema': 1},
        headers={'X-Runner-Credential': 'fixture:runner'})
    assert response.status_code == 400 and response.json['error'] == 'invalid_runner_capability'


def test_profile_delivery_revalidates_current_owner_authorization_on_every_poll(profile_chain):
    chain = profile_chain
    identifier, ready = create_ready_account(chain, 'delivery-authorization')
    launched = create_profile_task(chain, identifier, ready['revision'], 'delivery-authorization')
    repository, service = chain[6]['runner'].repo, chain[5]
    allowed, checks = [False], []
    def authorize(actor):
        checks.append(actor)
        return actor == ACTOR and allowed[0]
    service.authorize = authorize

    def poll():
        return chain[0].post('/api/commands/poll', json={
            'provider_accounts_schema': 1, 'profile_binding_schema': 1},
            headers={'X-Runner-Credential': 'fixture:runner'})

    denied = poll()
    assert denied.status_code == 200 and denied.json['task'] is None
    assert checks == [ACTOR]
    assert repository.get_task(launched['task']['task_id'])['state'] == 'queued'
    allowed[0] = True
    admitted = poll()
    assert admitted.status_code == 200
    assert admitted.json['task']['task_id'] == launched['task']['task_id']
    assert checks == [ACTOR, ACTOR]


@pytest.mark.parametrize('wrong', ['account', 'owner', 'revision', 'machine'])
def test_profile_delivery_exact_grant_cannot_cross_binding_dimensions(profile_chain, wrong):
    chain = profile_chain
    identifier, ready = create_ready_account(chain, 'exact-' + wrong)
    launched = create_profile_task(chain, identifier, ready['revision'], 'exact-' + wrong)
    repo = chain[6]['runner'].repo
    exact = (identifier, ACTOR, ready['revision'])
    altered = (('pa_' + 'a' * 32, ACTOR, ready['revision']) if wrong == 'account'
        else (identifier, 'other@example.test', ready['revision']) if wrong == 'owner'
        else (identifier, ACTOR, ready['revision'] + 1) if wrong == 'revision' else exact)
    with closing(repo._connect()) as connection:
        before = '\n'.join(connection.iterdump())
    assert repo.lease_task(machine='other' if wrong == 'machine' else 'fixture', runner_id='fixture',
        provider_account_bindings=[(identifier, ACTOR)], profile_account_bindings=[altered]) is None
    with closing(repo._connect()) as connection:
        assert '\n'.join(connection.iterdump()) == before
    assert repo.get_task(launched['task']['task_id'])['state'] == 'queued'


@pytest.mark.parametrize('invalid', ['disabled', 'not-ready', 'owner', 'machine', 'operation'])
def test_profile_delivery_rejects_current_provider_binding_or_ready_evidence_change(
        profile_chain, invalid):
    chain = profile_chain
    identifier, ready = create_ready_account(chain, 'provider-' + invalid)
    launched = create_profile_task(chain, identifier, ready['revision'], 'provider-' + invalid)
    repository = chain[5].repository
    with closing(repository._connect()) as connection:
        if invalid == 'operation':
            connection.execute("UPDATE provider_account_operations SET operation='logout' "
                'WHERE account_id=? AND revision=?', (identifier, ready['revision']))
        else:
            assignments = {'disabled': 'enabled=0', 'not-ready': "state='signed_out'",
                'owner': "owner_id='other@example.test'", 'machine': "machine='other'"}
            connection.execute('UPDATE provider_accounts SET ' + assignments[invalid] +
                ' WHERE account_id=?', (identifier,))
        before = '\n'.join(connection.iterdump())
    response = chain[0].post('/api/commands/poll', json={
        'provider_accounts_schema': 1, 'profile_binding_schema': 1},
        headers={'X-Runner-Credential': 'fixture:runner'})
    assert response.status_code == 200 and response.json['task'] is None
    with closing(repository._connect()) as connection:
        assert '\n'.join(connection.iterdump()) == before
    assert chain[6]['runner'].repo.get_task(launched['task']['task_id'])['state'] == 'queued'


def test_profile_delivery_refuses_damaged_task_family_without_binding_fallback(profile_chain):
    chain = profile_chain
    identifier, ready = create_ready_account(chain, 'task-family')
    launched = create_profile_task(chain, identifier, ready['revision'], 'task-family')
    repo = chain[6]['runner'].repo
    with closing(repo._connect()) as connection:
        connection.execute("UPDATE tasks SET agent_type='codex' WHERE task_id=?",
            (launched['task']['task_id'],))
        before = '\n'.join(connection.iterdump())
    response = chain[0].post('/api/commands/poll', json={
        'provider_accounts_schema': 1, 'profile_binding_schema': 1},
        headers={'X-Runner-Credential': 'fixture:runner'})
    assert response.status_code == 200 and response.json['task'] is None
    with closing(repo._connect()) as connection:
        assert '\n'.join(connection.iterdump()) == before


def test_exact_delivery_holds_provider_writer_until_task_lease_commit(profile_chain, monkeypatch):
    chain = profile_chain
    identifier, ready = create_ready_account(chain, 'delivery-fence')
    launched = create_profile_task(chain, identifier, ready['revision'], 'delivery-fence')
    runner, providers = chain[6]['runner'], chain[5].repository
    lease_task = runner.repo.lease_task
    phases = []
    def fenced_lease(**kwargs):
        for phase in ('before', 'after'):
            with closing(sqlite3.connect(providers.db_path, timeout=0,
                                         isolation_level=None)) as other:
                with pytest.raises(sqlite3.OperationalError, match='locked'):
                    other.execute('BEGIN IMMEDIATE')
            phases.append(phase)
            if phase == 'before':
                result = lease_task(**kwargs)
        return result
    monkeypatch.setattr(runner.repo, 'lease_task', fenced_lease)
    response = chain[0].post('/api/commands/poll', json={
        'provider_accounts_schema': 1, 'profile_binding_schema': 1},
        headers={'X-Runner-Credential': 'fixture:runner'})
    assert response.status_code == 200
    assert response.json['task']['task_id'] == launched['task']['task_id']
    assert response.json['task']['provider_account_revision'] == ready['revision']
    assert phases == ['before', 'after']
    with closing(sqlite3.connect(providers.db_path, timeout=0, isolation_level=None)) as other:
        other.execute('BEGIN IMMEDIATE')
        other.execute('ROLLBACK')


def test_profile_delivery_requires_current_operation_ready_proof_but_ordinary_task_stays_compatible(
        profile_chain):
    chain = profile_chain
    identifier, ready = create_ready_account(chain, 'operation-proof')
    launched = create_profile_task(chain, identifier, ready['revision'], 'operation-proof')
    with closing(chain[5].repository._connect()) as connection:
        connection.execute("UPDATE provider_account_operations SET state='starting' "
            'WHERE account_id=? AND revision=?', (identifier, ready['revision']))
    repo = chain[6]['runner'].repo
    ordinary, _ = repo.create_task(machine='fixture', agent_type='agy', project='fleet',
        instruction='Legacy contract', requested_by=ACTOR, provider_account_id=identifier)
    leased = chain[6]['runner'].poll('fixture', 'new-node', provider_accounts_schema=1,
        profile_binding_schema=1)['task']
    assert leased['task_id'] == ordinary['task_id']
    assert 'provider_account_revision' not in leased
    assert repo.get_task(launched['task']['task_id'])['state'] == 'queued'


def test_managed_runner_carries_lease_revision_without_replacing_it_from_latest_local_state(
        profile_chain, tmp_path, monkeypatch):
    chain = profile_chain
    identifier, initial = create_ready_account(chain, 'runner-revision')
    launched = create_profile_task(chain, identifier, initial['revision'], 'runner-revision')
    lease = chain[6]['runner'].poll('fixture', 'new-node', provider_accounts_schema=1,
        profile_binding_schema=1)['task']
    runner = load_runner()
    cfg = SimpleNamespace(projects={'fleet': tmp_path}, agents={'agy': {'command': ['agy', 'acp']}},
        machine='fixture', supervisor_manifest_dir=chain[2].cfg.supervisor_manifest_dir,
        heartbeat_interval_s=60)
    monkeypatch.setattr(runner, '_prepare_source_task', lambda *_: (None, None))
    monkeypatch.setattr(runner.worktree, 'create_worktree', lambda *_: tmp_path)
    monkeypatch.setattr(runner.worktree, 'cleanup_worktree', lambda *_: None)
    monkeypatch.setattr(runner, '_submit_result', lambda *_: None)
    calls = []
    def observe_binding(adapter, root, account_id, owner, **kwargs):
        calls.append((account_id, owner, kwargs))
        raise UnsafeInstruction('fixture_binding_observed')
    monkeypatch.setattr(AgyAdapter, 'bind_account', observe_binding)
    runner.run_task_managed(cfg, lease, SimpleNamespace())
    assert calls == [(identifier, OWNER_DIGEST, {
        'generation': chain[2].accounts.read(identifier)['generation'],
        'expected_revision': launched['profile_snapshot']['provider_account_revision']})]
    login_again(chain, identifier, 'runner-revision-again')
    calls.clear()
    result = runner.run_task_managed(cfg, lease, SimpleNamespace())
    assert result['exit_code'] == runner.EXIT_UNSAFE_INSTRUCTION
    assert calls == [], 'new local generation must not replace the frozen account revision'
