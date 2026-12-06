"""Profile application and HTTP boundary tests using the real profile store."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import os
import threading
from types import MappingProxyType
from unittest.mock import Mock
import sqlite3
import uuid

from flask import Flask
import pytest

from hub.application.native_target_registry import NativeTargetRegistry
from hub.application.provider_account_service import ProviderAccountService
from hub.application.task_service import TaskHostPolicy, TaskService
from hub.application.workbench_profile_service import WorkbenchProfileService
from hub.domain.agent_profiles import ProfileError
from hub.http.workbench_profile_routes import bp
from hub.infrastructure.agent_profile_repository import AgentProfileRepository
from hub.infrastructure.provider_account_repository import ProviderAccountRepository
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
from hub.infrastructure.task_repository import SqliteTaskRepository

OWNER = 'owner@example.test'
OTHER = 'other@example.test'
NOW = 1796173323.0
STAMP = datetime.fromtimestamp(NOW, timezone.utc).isoformat().replace('+00:00', 'Z')
ACCOUNT = 'pa_' + 'a' * 32


class Observations:
    def __init__(self):
        self.snapshot = {'timestamp': STAMP, 'reachable': True,
            'agents': {'codex': {'installed': True}, 'agy': {'installed': True}}}

    def read_current(self, machine):
        return self.snapshot


class Accounts:
    def __init__(self):
        self.row = {'account_id': ACCOUNT, 'owner_id': OWNER, 'machine': 'node-a',
                    'revision': 3, 'state': 'ready', 'enabled': True}
        self.calls = []
        self.held = False

    def get(self, identifier, actor):
        self.calls.append(('get', identifier, actor))
        assert not self.held, 'guard must not acquire provider storage under task writer'
        if identifier != ACCOUNT or actor != self.row['owner_id']:
            raise ProfileError('provider_account_not_found', 404)
        return {'ok': True, 'account': dict(self.row)}

    @contextmanager
    def task_admission(self, identifier, machine, actor, *, expected_revision):
        self.calls.append(('enter', identifier, machine, actor, expected_revision))
        if (identifier != self.row['account_id'] or actor != self.row['owner_id'] or machine != self.row['machine']):
            raise ProfileError('provider_account_not_found', 404)
        if expected_revision != self.row['revision']:
            raise ProfileError('provider_account_revision_conflict', 409)
        if not self.row['enabled'] or self.row['state'] != 'ready':
            raise ProfileError('provider_account_not_ready', 409)
        self.held = True
        try:
            yield MappingProxyType({key: self.row[key] for key in ('account_id', 'owner_id', 'machine', 'revision')})
        finally:
            self.held = False
            self.calls.append(('exit',))


@pytest.fixture
def stack(tmp_path):
    tasks = SqliteTaskRepository(tmp_path / 'fleet.db'); tasks.init()
    repo = AgentProfileRepository(tasks.db_path, clock=lambda: NOW)
    repo.migrate(enabled=True, backup_root=tmp_path / 'backup')
    observations, allowed, accounts = Observations(), [True], Accounts()
    authorize = lambda actor: allowed[0] and actor in {OWNER, OTHER}
    policy = TaskHostPolicy(project_whitelist={'node-a': ['project-one', 'project-two']})
    registry = NativeTargetRegistry(policy, observations, native_authorized=authorize, clock=lambda: NOW)
    publisher = Mock()
    task_service = TaskService(tasks, observations, publisher, policy)
    service = WorkbenchProfileService(repo, registry, task_service,
        provider_accounts=accounts, native_authorized=authorize)
    return service, repo, tasks, registry, observations, allowed, accounts, publisher


def payload(registry, **changes):
    row = registry.list(OWNER)[0]
    return {'display_name': 'Review', 'registered_project_id': row.project_id,
        'registered_project_revision': row.revision, 'family': 'codex', **changes}


def create(stack, token='create-1', **changes):
    service, _, _, registry, *_ = stack
    return service.create(OWNER, {'client_token': token, 'profile': payload(registry, **changes)})['profile']


def launch_body(profile, token='launch-1', **changes):
    return {'expected_profile_revision': profile['revision'], 'instruction': 'Inspect the project',
            'client_token': token, **changes}


def test_create_and_mutate_original_receipts_survive_later_changes(stack):
    service, repo, _, registry, _, _, _, _ = stack
    body = {'client_token': 'create-1', 'profile': payload(registry)}
    first = service.create(OWNER, body)
    assert first['created'] is True
    profile = first['profile']
    mutation = {'request_id': 'change-1', 'expected_revision': 1, 'patch': {'display_name': 'Changed'}}
    changed = service.mutate(OWNER, profile['profile_id'], mutation)
    service.mutate(OWNER, profile['profile_id'], {
        'request_id': 'change-2', 'expected_revision': 2, 'patch': {'enabled': False, 'display_name': 'Latest'}})
    service.registry = NativeTargetRegistry(TaskHostPolicy(project_whitelist={}), registry.observations,
        native_authorized=lambda actor: True, clock=lambda: NOW)
    assert service.create(OWNER, body)['profile'] == profile
    assert service.mutate(OWNER, profile['profile_id'], mutation)['profile'] == changed['profile']
    assert repo.get(OWNER, profile['profile_id']).definition.display_name == 'Latest'


def test_mutation_replay_does_not_accept_different_patch_that_has_same_result(stack):
    service, *_ = stack
    profile = create(stack)
    original = {'request_id': 'change-1', 'expected_revision': 1, 'patch': {'display_name': 'Changed'}}
    service.mutate(OWNER, profile['profile_id'], original)
    with pytest.raises(ProfileError, match='profile_submission_conflict'):
        service.mutate(OWNER, profile['profile_id'], {**original, 'patch': {'enabled': True}})


def test_name_trim_canonicalizes_submission_and_cross_owner_isolation(stack):
    service, _, _, registry, *_ = stack
    body = {'client_token': 'create-1', 'profile': payload(registry, display_name='  Review  ')}
    first = service.create(OWNER, body)
    assert service.create(OWNER, {**body, 'profile': {**body['profile'], 'display_name': 'Review'}})['profile'] == first['profile']
    assert service.list(OTHER)['profiles'] == []
    with pytest.raises(ProfileError) as rejected:
        service.mutate(OTHER, first['profile']['profile_id'], {
            'request_id': 'change-1', 'expected_revision': 1, 'patch': {'enabled': False}})
    assert rejected.value.status == 404


@pytest.mark.parametrize('changes', [
    {'model_profile_id': 'override'}, {'model_profile_id': '/private/model'},
])
def test_nonnull_profile_model_rejected_before_storage(stack, changes):
    with pytest.raises(ProfileError, match='profile_model_unsupported'):
        create(stack, **changes)
    assert stack[1].list(OWNER) == ()


@pytest.mark.parametrize('body', [
    {}, {'client_token': 'x', 'profile': []},
    {'client_token': 'x', 'profile': {}, 'machine': 'node-a'},
])
def test_create_strict_envelope(stack, body):
    with pytest.raises(ProfileError):
        stack[0].create(OWNER, body)


@pytest.mark.parametrize('patch', [{}, {'machine_id': 'node-b'}, {'registered_project_revision': None},
    {'enabled': 1}, {'display_name': '\ud800'}, {'family': []}])
def test_mutation_rejects_invalid_patch_without_profile_write(stack, patch):
    profile = create(stack)
    with pytest.raises(ProfileError):
        stack[0].mutate(OWNER, profile['profile_id'], {'request_id':'change-1', 'expected_revision':1, 'patch':patch})
    assert stack[1].get(OWNER, profile['profile_id']).revision == 1


def test_agy_profile_uses_exact_current_account_reference(stack):
    service, _, _, _, _, _, accounts, _ = stack
    profile = create(stack, family='agy', provider_account_id=ACCOUNT, provider_account_revision=3)
    assert profile['provider_account_id'] == ACCOUNT and profile['provider_account_revision'] == 3
    assert accounts.calls == [('get', ACCOUNT, OWNER)]
    accounts.row['revision'] = 4
    with pytest.raises(ProfileError, match='provider_account_revision_conflict'):
        create(stack, token='create-2', display_name='Other', family='agy',
               provider_account_id=ACCOUNT, provider_account_revision=3)


def test_profile_preferences_can_reference_not_ready_account_but_launch_cannot(stack):
    stack[6].row['state'] = 'waiting'
    profile = create(stack, family='agy', provider_account_id=ACCOUNT, provider_account_revision=3)
    with pytest.raises(ProfileError, match='provider_account_not_ready'):
        stack[0].launch(OWNER, profile['profile_id'], launch_body(profile))
    assert stack[2].list_tasks() == []


def test_launch_atomically_freezes_snapshot_and_emits_after_commit(stack):
    service, repo, tasks, _, _, _, _, publisher = stack
    profile = create(stack)
    def after_commit(*args, **kwargs):
        assert repo.launch_receipt(OWNER, profile['profile_id'], 'launch-1') is not None
        assert len(tasks.list_tasks()) == 1
    publisher.emit.side_effect = after_commit
    response = service.launch(OWNER, profile['profile_id'], launch_body(profile))
    assert response['created'] is True
    assert response['profile_snapshot']['execution_mode'] == 'native_only'
    assert response['profile_snapshot']['model_profile_id'] is None
    assert response['task']['requested_by'] == OWNER
    assert len(tasks.list_tasks()) == 1
    assert publisher.emit.call_count == 1


def test_launch_replay_and_readonly_lookup_skip_mutable_admission(stack):
    service, _, _, registry, observations, _, accounts, publisher = stack
    profile = create(stack, family='agy', provider_account_id=ACCOUNT, provider_account_revision=3)
    request = launch_body(profile)
    first = service.launch(OWNER, profile['profile_id'], request)
    accounts.row.update(enabled=False, state='logged_out', revision=4)
    observations.snapshot = None
    service.registry = NativeTargetRegistry(TaskHostPolicy(project_whitelist={}), observations,
        native_authorized=lambda actor: True, clock=lambda: NOW)
    accounts.calls.clear()
    second = service.launch(OWNER, profile['profile_id'], request)
    found = service.launch_receipt(OWNER, profile['profile_id'], 'launch-1')
    assert second['task']['task_id'] == first['task']['task_id'] == found['task']['task_id']
    assert second['created'] is False and found['created'] is False
    assert accounts.calls == [] and publisher.emit.call_count == 1


def test_unauthorized_replay_is_denied_before_receipt(stack):
    service = stack[0]; profile = create(stack)
    service.launch(OWNER, profile['profile_id'], launch_body(profile))
    stack[5][0] = False
    for fn in (lambda: service.launch(OWNER, profile['profile_id'], launch_body(profile)),
               lambda: service.launch_receipt(OWNER, profile['profile_id'], 'launch-1'),
               lambda: service.list(OWNER)):
        with pytest.raises(ProfileError) as error:
            fn()
        assert error.value.status == 403


def test_launch_wrong_revision_stale_observation_and_model_fail_without_task(stack):
    service = stack[0]; profile = create(stack)
    for changes, code in (({'expected_profile_revision':2}, 'profile_revision_conflict'),
                          ({'model_profile_id':'override'}, 'profile_model_unsupported')):
        with pytest.raises(ProfileError, match=code):
            service.launch(OWNER, profile['profile_id'], launch_body(profile, **changes))
    stack[4].snapshot['agents']['codex']['installed'] = None
    with pytest.raises(ProfileError, match='profile_target_unavailable'):
        service.launch(OWNER, profile['profile_id'], launch_body(profile))
    assert stack[2].list_tasks() == []


def test_guard_rechecks_authority_inside_task_transaction_and_emits_no_failure(stack):
    service, repo, tasks, _, _, allowed, _, publisher = stack
    profile = create(stack)
    original = repo.launch
    def revoke_before_task_writer(*args, **kwargs):
        allowed[0] = False
        return original(*args, **kwargs)
    repo.launch = revoke_before_task_writer
    with pytest.raises(ProfileError, match='forbidden'):
        service.launch(OWNER, profile['profile_id'], launch_body(profile))
    assert tasks.list_tasks() == [] and publisher.emit.call_count == 0


def test_cross_owner_and_missing_launch_lookup_are_opaque(stack):
    service = stack[0]; profile = create(stack)
    service.launch(OWNER, profile['profile_id'], launch_body(profile))
    for actor, token in ((OTHER, 'launch-1'), (OWNER, 'missing')):
        with pytest.raises(ProfileError) as error:
            service.launch_receipt(actor, profile['profile_id'], token)
        assert (error.value.code, error.value.status) == ('profile_launch_not_found', 404)


@pytest.fixture
def client(stack):
    app = Flask(__name__); app.config['DEV_OPERATOR'] = OWNER
    app.extensions['fleet'] = {'services': {'workbench_profiles':stack[0]}}
    app.register_blueprint(bp)
    return app.test_client()


def test_http_roundtrip_and_cache_control(client, stack):
    response = client.get('/api/workbench/agent-profile-capabilities')
    assert response.status_code == 200
    assert response.get_json() == {'enabled': True}
    assert response.headers['Cache-Control'] == 'no-store'
    response = client.get('/api/workbench/registered-targets')
    assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
    body = {'client_token':'http-create', 'profile':payload(stack[3])}
    response = client.post('/api/workbench/agent-profiles', json=body)
    assert response.status_code == 201
    assert client.post('/api/workbench/agent-profiles', json=body).status_code == 200
    profile = response.get_json()['profile']
    launched = client.post('/api/workbench/agent-profiles/' + profile['profile_id'] + '/launch', json=launch_body(profile))
    assert launched.status_code == 201
    task = launched.get_json()['task']
    found = client.get('/api/workbench/agent-profiles/' + profile['profile_id'] + '/launch-receipts/launch-1')
    assert found.status_code == 200 and found.get_json()['task']['task_id'] == task['task_id']
    assert found.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('token', ['request/123', '/leading', 'back\\slash',
    'percent%2Ftoken', 'space token', '.', '..', '中文'])
def test_http_rejects_unrecoverable_tokens_before_any_write(client, stack, token):
    response = client.post('/api/workbench/agent-profiles', json={
        'client_token': token, 'profile': payload(stack[3])})
    assert response.status_code == 400
    assert response.get_json()['error'] == 'invalid_profile_token'
    assert stack[1].list(OWNER) == ()
    profile = create(stack)
    url = '/api/workbench/agent-profiles/' + profile['profile_id']
    mutated = client.post(url + '/mutations', json={'request_id': token,
        'expected_revision': 1, 'patch': {'display_name': 'Must not change'}})
    launched = client.post(url + '/launch', json=launch_body(profile, token=token))
    for rejected in (mutated, launched):
        assert rejected.status_code == 400
        assert rejected.get_json()['error'] == 'invalid_profile_token'
        assert rejected.headers['Cache-Control'] == 'no-store'
    assert stack[1].get(OWNER, profile['profile_id']).revision == 1
    assert stack[2].list_tasks() == []


@pytest.mark.parametrize('token', ['a', 'a' * 128, 'Request_123.safe~token-1'])
def test_http_every_accepted_token_can_recover_original_launch(client, stack, token):
    from urllib.parse import quote
    profile = create(stack)
    url = '/api/workbench/agent-profiles/' + profile['profile_id']
    launched = client.post(url + '/launch', json=launch_body(profile, token=token))
    assert launched.status_code == 201
    found = client.get(url + '/launch-receipts/' + quote(token, safe=''))
    assert found.status_code == 200
    assert found.get_json()['task']['task_id'] == launched.get_json()['task']['task_id']
    assert found.headers['Cache-Control'] == 'no-store'
    assert len(stack[2].list_tasks()) == 1


@pytest.mark.parametrize('query', ['?limit=1', '?kind=native', '?x=1&x=2'])
def test_http_no_query_arguments(client, query):
    response = client.get('/api/workbench/agent-profiles' + query)
    assert response.status_code == 400 and response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('body,content_type,status', [
    ('[]','application/json',400), ('{bad','application/json',400), ('{}','text/plain',415),
    ('null','application/json',400), ('{"client_token":"x","profile":{},"pid":1}','application/json',400),
])
def test_http_strict_json_errors_do_not_expose_private_details(client, body, content_type, status):
    response = client.post('/api/workbench/agent-profiles', data=body, content_type=content_type)
    assert response.status_code == status
    assert response.headers['Cache-Control'] == 'no-store'
    assert '/private/' not in response.get_data(as_text=True)


def test_http_foreign_identity_and_current_revocation(client, stack):
    assert client.get('/api/workbench/agent-profiles', headers={'X-Runner-Credential':'node:secret'}).status_code == 401
    stack[5][0] = False
    assert client.get('/api/workbench/agent-profiles').status_code == 403
    assert client.get('/api/workbench/agent-profile-capabilities').status_code == 403


def test_launch_requires_explicit_transaction_callback_without_attempting_legacy_insert(stack):
    service, _, tasks, _, _, _, _, publisher = stack
    profile = create(stack)
    calls = []
    def legacy_create(**kwargs):
        calls.append(kwargs)
        raise AssertionError('legacy insert must not be called')
    tasks.create_task = legacy_create
    with pytest.raises(ProfileError, match='profile_task_atomicity_unavailable'):
        service.launch(OWNER, profile['profile_id'], launch_body(profile))
    assert calls == [] and publisher.emit.call_count == 0


def test_held_account_binding_is_compared_without_refetch_under_task_lock(stack):
    service, _, tasks, _, _, _, accounts, publisher = stack
    profile = create(stack, family='agy', provider_account_id=ACCOUNT, provider_account_revision=3)
    @contextmanager
    def wrong_binding(*args, **kwargs):
        accounts.held = True
        try:
            yield MappingProxyType({'account_id': ACCOUNT, 'owner_id': OWNER,
                                    'machine': 'node-a', 'revision': 4})
        finally:
            accounts.held = False
    accounts.task_admission = wrong_binding
    with pytest.raises(ProfileError, match='provider_account_revision_conflict'):
        service.launch(OWNER, profile['profile_id'], launch_body(profile))
    assert tasks.list_tasks() == [] and publisher.emit.call_count == 0


def test_lost_retained_task_returns_gone_without_launch(stack):
    service = stack[0]; profile = create(stack)
    service.launch(OWNER, profile['profile_id'], launch_body(profile))
    stack[2].get_task = lambda task_id: None
    with pytest.raises(ProfileError) as error:
        service.launch_receipt(OWNER, profile['profile_id'], 'launch-1')
    assert (error.value.code, error.value.status) == ('profile_launch_unavailable', 410)


def test_create_and_mutate_replays_do_not_lookup_account(stack):
    service, _, _, registry, _, _, accounts, _ = stack
    body = {'client_token':'agy-create', 'profile':payload(registry, family='agy',
        provider_account_id=ACCOUNT, provider_account_revision=3)}
    profile = service.create(OWNER, body)['profile']
    change = {'request_id':'agy-change', 'expected_revision':1, 'patch':{'display_name':'Saved'}}
    changed = service.mutate(OWNER, profile['profile_id'], change)
    accounts.calls.clear()
    accounts.row.update(revision=4, state='logged_out', enabled=False)
    assert service.create(OWNER, body)['profile'] == profile
    assert service.mutate(OWNER, profile['profile_id'], change)['profile'] == changed['profile']
    assert accounts.calls == []


def test_real_account_service_fences_profile_launch_and_replay(stack, tmp_path):
    if os.name == 'nt':
        pytest.skip('Hub supervisor store requires POSIX ownership')
    service, _, tasks, _, observations, _, _, publisher = stack
    path = tmp_path / 'supervisor' / 'commands.db'
    SupervisorCommandRepository(path).init()
    accounts = ProviderAccountRepository(path, clock=lambda: NOW)
    accounts.init()
    with closing(accounts._connect()) as connection:
        connection.execute("INSERT INTO provider_accounts VALUES(?,?,?,?,?,7,'ready',1,NULL,NULL,0,'',?,?)",
            (ACCOUNT, OWNER, 'node-a', 'Fixture', 'agy', NOW, NOW))
    observations.snapshot['agents']['agy']['provider_accounts'] = {'schema_version': 1}
    service.accounts = ProviderAccountService(accounts, None, observations)
    service.accounts.authorize = lambda actor: actor == OWNER
    profile = create(stack, family='agy', provider_account_id=ACCOUNT, provider_account_revision=7)
    original = service.launch(OWNER, profile['profile_id'], launch_body(profile))
    assert original['task']['provider_account_id'] == ACCOUNT
    assert original['profile_snapshot']['provider_account_revision'] == 7
    with closing(accounts._connect()) as connection:
        connection.execute('UPDATE provider_accounts SET enabled=0 WHERE account_id=?', (ACCOUNT,))
    replay = service.launch(OWNER, profile['profile_id'], launch_body(profile))
    assert replay['task']['task_id'] == original['task']['task_id'] and replay['created'] is False
    with pytest.raises(ProfileError, match='provider_account_not_ready'):
        service.launch(OWNER, profile['profile_id'], launch_body(profile, token='launch-after-disable'))
    assert len(tasks.list_tasks()) == 1 and publisher.emit.call_count == 1


def test_simultaneous_same_launch_commits_and_emits_once(stack):
    service, _, tasks, _, _, _, _, publisher = stack
    profile = create(stack)
    barrier = threading.Barrier(2)
    def launch(_):
        barrier.wait(timeout=5)
        return service.launch(OWNER, profile['profile_id'], launch_body(profile))
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(launch, range(2)))
    assert sorted(response['created'] for response in responses) == [False, True]
    assert len({response['task']['task_id'] for response in responses}) == 1
    assert len(tasks.list_tasks()) == 1 and publisher.emit.call_count == 1
