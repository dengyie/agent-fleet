"""Personal AGY ownership across real HTTP, SQLite and the signed outbox."""
import hashlib
import os
import sqlite3

import pytest

from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.application.agent_session_service import AgentSessionService
from hub.application.errors import ApplicationError

OWNER = 'owner@example.test'
OTHER = 'other@example.test'
MACHINE = 'personal-mac'
pytestmark = pytest.mark.skipif(os.name == 'nt',
    reason='Hub signed-command store requires POSIX ownership; node isolation runs on Windows')


@pytest.fixture
def personal_hub(tmp_path):
    app = create_app(FleetConfig.from_root(tmp_path, dev_operator=OWNER,
        supervisor_enabled=True, supervisor_signing_raw=bytes(range(32)),
        session_encryption_raw=b'k' * 32, session_repositories_enabled=True,
        adoption_repositories_enabled=True, append_user_turn_enabled=True,
        project_whitelist={MACHINE: ['fleet']}))
    services = app.extensions['fleet']['services']
    services['observe'].ingest({'machine': MACHINE, 'reachable': True,
        'agents': {'agy': {'installed': True, 'provider_accounts': {'schema_version': 1}}}})
    account_service = services['provider_accounts']
    created = account_service.create(MACHINE, {'name': 'Personal', 'client_token': 'personal-create'}, OWNER)
    identifier = created['account']['account_id']
    services['supervisor'].poll(MACHINE)
    assert account_service.report(MACHINE, {**{key: created['operation'][key]
        for key in ('account_id', 'command_id', 'revision')}, 'state': 'signed_out'})['accepted']
    login = account_service.operate(identifier, {'operation': 'login', 'client_token': 'fixture-login'}, OWNER)
    services['supervisor'].poll(MACHINE)
    assert account_service.report(MACHINE, {**{key: login['operation'][key]
        for key in ('account_id', 'command_id', 'revision')}, 'state': 'ready'})['accepted']
    task = services['tasks'].create({'machine': MACHINE, 'agent_type': 'agy', 'project': 'fleet',
        'instruction': 'Explicit personal request', 'provider_account_id': identifier}, OWNER)['task']
    raw = services['tasks'].task_repo.get_task(task['task_id'])
    session_id = 'runner_' + hashlib.sha256(MACHINE.encode()).hexdigest()[:16] + '_' + raw['attempt_id']
    repo = services['sessions'].session_repo
    repo.upsert_session({'session_id': session_id, 'machine_id': MACHINE,
        'attempt_id': raw['attempt_id'], 'agent_family': 'agy', 'managed': True,
        'capture_quality': 'structured', 'process_group_id': 'fixture-group'})
    repo.update_session_metadata(session_id, 1, {'runtime_protocol': 'acp'})
    repo.set_capabilities(session_id, ['native_resume', 'interactive_questions'])
    return app, services, session_id, identifier


def send(hub, *, actor=OWNER, token='personal-message', text='Continue explicitly'):
    app, _, sid, _ = hub
    with app.test_client() as client:
        return client.post('/api/sessions/' + sid + '/messages',
            json={'text': text, 'client_token': token},
            headers={'Cf-Access-Authenticated-User-Email': actor})


def commands(hub):
    with sqlite3.connect(hub[1]['supervisor']._command_repository.db_path) as conn:
        return conn.execute("SELECT count(*) FROM supervisor_commands WHERE action IN "
            "('append_user_turn','answer_native_request')").fetchone()[0]


def test_foreign_administrator_cannot_use_personal_account_session(personal_hub):
    response = send(personal_hub, actor=OTHER)
    assert response.status_code == 403, response.json
    assert response.json['error'] == 'provider_account_forbidden'
    assert commands(personal_hub) == 0
    body = response.get_data(as_text=True)
    assert all(secret not in body for secret in (OWNER, personal_hub[3], 'Continue explicitly', 'personal-message'))
    assert send(personal_hub).status_code == 202
    assert commands(personal_hub) == 1


def test_disabled_profile_rejects_new_send_but_recovers_original_receipt(personal_hub):
    first = send(personal_hub)
    assert first.status_code == 202
    personal_hub[1]['provider_accounts'].operate(personal_hub[3],
        {'operation': 'disable', 'client_token': 'disable-personal'}, OWNER)
    replay = send(personal_hub)
    assert replay.status_code == 202 and replay.json == first.json
    denied = send(personal_hub, token='new-after-disable')
    assert denied.status_code == 409, denied.json
    assert denied.json['error'] == 'provider_account_not_ready'
    assert commands(personal_hub) == 1


def permission(hub, actor):
    with hub[0].test_client() as client:
        return client.post('/api/sessions/' + hub[2] + '/messages',
            headers={'Cf-Access-Authenticated-User-Email': actor}, json={
                'request_id': 'personal-permission', 'client_token': 'permission-owner' if actor == OWNER else 'permission-other',
                'selected': ['allow'], 'text': ''})


def test_foreign_permission_answer_cannot_reserve_owner_question(personal_hub):
    repo = personal_hub[1]['sessions'].session_repo
    repo.project_interaction(personal_hub[2], 2, 'interaction_request', {
        'request_id': 'personal-permission', 'question_type': 'single', 'prompt': 'Allow?',
        'options': [{'id': 'allow', 'label': 'Allow once'}], 'allow_custom': False,
        'tool_name': 'Native action', 'delivery': 'native_permission'})
    denied = permission(personal_hub, OTHER)
    assert denied.status_code == 403, denied.json
    assert commands(personal_hub) == 0
    allowed = permission(personal_hub, OWNER)
    assert allowed.status_code == 202, allowed.json
    assert commands(personal_hub) == 1


def test_assistant_entrypoint_uses_the_same_personal_guard(personal_hub):
    adapter = AgentSessionService(personal_hub[1]['sessions'],
        supervisor=personal_hub[1]['supervisor'], authorize=lambda actor: True)
    with pytest.raises(ApplicationError) as error:
        adapter.execute(tool='session.send_message', arguments={
            'session_id': personal_hub[2], 'text': 'Assistant request'}, owner_id=OTHER,
            command_id='foreign-assistant-step')
    assert error.value.code == 'provider_account_forbidden'
    assert commands(personal_hub) == 0


def test_default_native_account_is_bound_to_original_task_owner(personal_hub):
    services, sid = personal_hub[1:3]
    attempt = services['sessions'].get_session(sid)['session']['attempt_id']
    # Legacy/default-account tasks carry no profile ID, but still have an owner.
    with sqlite3.connect(services['tasks'].task_repo.db_path) as conn:
        conn.execute('UPDATE tasks SET provider_account_id=NULL WHERE attempt_id=?', (attempt,))
    assert send(personal_hub, actor=OTHER).status_code == 403
    assert send(personal_hub).status_code == 202
    assert commands(personal_hub) == 1


@pytest.mark.parametrize('damage', ['attempt', 'machine', 'family', 'missing_task', 'session_id'])
def test_unverifiable_binding_fails_closed(personal_hub, damage):
    services, sid = personal_hub[1:3]
    task_service = services['tasks']
    session = services['sessions'].get_session(sid)['session']
    if damage == 'missing_task':
        # Keep the expected Runner identity but remove its source task/attempt.
        session['attempt_id'] = 'unknown_attempt'
        session['session_id'] = 'runner_' + hashlib.sha256(MACHINE.encode()).hexdigest()[:16] + '_unknown_attempt'
    else:
        session[{'attempt': 'attempt_id', 'machine': 'machine_id',
                 'family': 'agent_family', 'session_id': 'session_id'}[damage]] = 'unbound'
    with pytest.raises(ApplicationError) as error:
        task_service.assert_session_account(session, OWNER)
    assert error.value.code == 'native_session_unbound'
    assert commands(personal_hub) == 0


@pytest.mark.parametrize('layer', ['task', 'account'])
def test_store_failure_is_bounded_and_never_queues(personal_hub, monkeypatch, layer):
    services = personal_hub[1]
    if layer == 'task':
        def broken(*_):
            raise sqlite3.OperationalError('secret /private/task.sqlite')
        monkeypatch.setattr(services['tasks'].task_repo, 'get_task_for_attempt', broken)
    else:
        from hub.infrastructure.provider_account_repository import ProviderAccountStoreError
        def broken(*_):
            raise ProviderAccountStoreError()
        monkeypatch.setattr(services['provider_accounts'].repository, 'get', broken)
    response = send(personal_hub)
    assert response.status_code == 503, response.json
    assert response.json['error'] == ('tasks_unavailable' if layer == 'task' else 'provider_accounts_unavailable')
    assert all(value not in response.get_data(as_text=True) for value in ('secret', '/private', personal_hub[3]))
    assert commands(personal_hub) == 0


def test_missing_account_service_and_admission_fail_closed(personal_hub):
    personal_hub[1]['tasks'].provider_accounts = None
    response = send(personal_hub)
    assert response.status_code == 409
    assert response.json['error'] == 'provider_accounts_unavailable'
    personal_hub[1]['sessions'].account_admission = None
    response = send(personal_hub)
    assert response.status_code == 409
    assert response.json['error'] == 'native_session_unbound'
    assert commands(personal_hub) == 0


def test_disabled_permission_does_not_consume_pending_question(personal_hub):
    services = personal_hub[1]
    services['sessions'].session_repo.project_interaction(personal_hub[2], 2, 'interaction_request', {
        'request_id': 'personal-permission', 'question_type': 'single', 'prompt': 'Allow?',
        'options': [{'id': 'allow', 'label': 'Allow once'}], 'allow_custom': False,
        'tool_name': 'Native action', 'delivery': 'native_permission'})
    services['provider_accounts'].operate(personal_hub[3],
        {'operation': 'disable', 'client_token': 'disable-permission'}, OWNER)
    response = permission(personal_hub, OWNER)
    assert response.status_code == 409
    assert response.json['error'] == 'provider_account_not_ready'
    with sqlite3.connect(services['sessions'].session_repo.db_path) as conn:
        row = conn.execute('SELECT status,client_token FROM interaction_requests WHERE session_id=?',
            (personal_hub[2],)).fetchone()
    assert row == ('pending', None)
    assert commands(personal_hub) == 0


def test_other_administrator_retains_operational_stop(personal_hub):
    with personal_hub[0].test_client() as client:
        response = client.post('/api/sessions/' + personal_hub[2] + '/control',
            json={'action': 'cancel_attempt'}, headers={'Cf-Access-Authenticated-User-Email': OTHER})
    assert response.status_code == 202, response.json
    assert commands(personal_hub) == 0


def test_retained_attempt_keeps_owner_account_after_task_retry(personal_hub):
    services = personal_hub[1]
    task_repo = services['tasks'].task_repo
    leased = task_repo.lease_task(machine=MACHINE, runner_id='fixture-runner',
        provider_account_bindings=[(personal_hub[3], OWNER)])
    sid = 'runner_' + hashlib.sha256(MACHINE.encode()).hexdigest()[:16] + '_' + leased['attempt_id']
    repo = services['sessions'].session_repo
    repo.upsert_session({'session_id': sid, 'machine_id': MACHINE,
        'attempt_id': leased['attempt_id'], 'agent_family': 'agy', 'managed': True,
        'capture_quality': 'structured', 'process_group_id': 'retained-group'})
    repo.update_session_metadata(sid, 1, {'runtime_protocol': 'acp'})
    repo.set_capabilities(sid, ['native_resume'])
    task_repo.cancel_task(leased['task_id'], OWNER)
    task_repo.retry_task(leased['task_id'], OWNER)
    assert task_repo.get_task(leased['task_id'])['attempt_id'] != leased['attempt_id']
    retained = (personal_hub[0], services, sid, personal_hub[3])
    assert send(retained, actor=OTHER).status_code == 403
    assert send(retained).status_code == 202
    assert commands(personal_hub) == 1


def test_agy_does_not_gain_external_model_configuration(personal_hub):
    from hub.application.session_service import SessionServiceError
    service, sid = personal_hub[1]['sessions'], personal_hub[2]
    service.session_repo.set_capabilities(sid, ['native_resume', 'model_takeover'])
    service.session_repo.close_session(sid, 'closed', '2026-12-01T00:00:00Z')
    with pytest.raises(SessionServiceError) as error:
        service.control(sid, action='configure_model', actor=OTHER,
            payload={'mode': 'original', 'owner_id': OTHER})
    assert error.value.code == 'session_action_unavailable'
