"""Queue API authority and command admission use real independent stores."""
from copy import deepcopy
from pathlib import Path
import sqlite3

import pytest

from fleet_core.prompt_queue import QueueError
from hub.application.prompt_queue_service import PromptQueueService
from hub.bootstrap import create_app
from hub.config import FleetConfig

SID = 'runner_queue_test'
OWNER = 'owner@example.test'


def observation(state='idle', sequence=1):
    return dict(version=1, machine_id='m1', session_id=SID, attempt_id='a1',
        process_group_id='g1', provider_account_id='pa_'+'c'*32,
        workspace_registration_identity='a'*64, native_binding_revision='b'*64,
        queued_followup_v1=True, native_identity_state='verified', state=state,
        end_observed=state == 'idle', node_boot_id='boot1', observation_sequence=sequence)


@pytest.fixture
def app(tmp_path):
    app = create_app(FleetConfig.from_root(tmp_path, dev_operator=OWNER,
        frontend_dir=Path(__file__).resolve().parents[1]/'frontend',
        session_repositories_enabled=True, supervisor_enabled=True,
        supervisor_signing_raw=bytes(range(32)), session_encryption_raw=bytes(range(32)),
        supervisor_credentials={'m1':'test-secret'}, prompt_queue_enabled=True))
    services = app.extensions['fleet']['services']
    # These contract fixtures exercise queue/lane behavior independently from
    # the AGY personal-account admission suite. Production composition wires
    # the real TaskService.assert_session_account; this fixture explicitly
    # supplies a permissive test authority for its synthetic session.
    services['sessions'].account_admission = lambda session, actor: {
        'machine_id': session['machine_id'], 'session_id': session['session_id'],
        'attempt_id': session['attempt_id'], 'owner_id': actor,
        'provider_account_id': session.get('provider_account_id') or 'pa_' + 'c' * 32,
    }
    repo = services['sessions'].session_repo
    repo.upsert_session(dict(session_id=SID, machine_id='m1', attempt_id='a1',
        process_group_id='g1', managed=True, agent_family='agy', capture_quality='structured'))
    repo.update_session_metadata(SID, 1, {'runtime_protocol':'acp', 'native_identity_state':'verified'})
    repo.set_capabilities(SID, ['native_resume'])
    services['prompt_queue'].ingest_observations('m1', [observation()])
    return app


def test_busy_submission_persists_but_direct_message_remains_busy(app):
    svc = app.extensions['fleet']['services']['prompt_queue']
    svc.ingest_observations('m1', [observation('busy',2)])
    client = app.test_client()
    prefix = f'/api/sessions/{SID}'
    result = client.post(prefix+'/prompt-queue/items', json={'client_token':'q1','text':'later'})
    assert result.status_code == 202, result.json
    detail = client.get(prefix).json['session']
    assert detail['input_capabilities']['queue']['available'] is True
    direct = client.post(prefix+'/messages', json={'text':'now'})
    assert direct.status_code == 409
    assert direct.json['error'] in {'session_busy','queue_pending'}
    assert not app.extensions['fleet']['services']['supervisor'].poll('m1')


def test_actor_scoped_lookup_and_strict_fields(app):
    client = app.test_client(); prefix = f'/api/sessions/{SID}/prompt-queue'
    assert client.post(prefix+'/items',json={'client_token':'q1','text':'keep'}).status_code == 202
    other = client.post(prefix+'/operations/lookup',json={'client_token':'q1'},
        headers={'Cf-Access-Authenticated-User-Email':'other@example.test'})
    assert other.status_code == 404
    assert 'keep' not in other.get_data(as_text=True)
    assert client.post(prefix+'/items',json={'client_token':'q2','text':'x','native_id':'forged'}).status_code == 400
    assert client.post(prefix+'/operations/lookup',json={'client_token':'q1','request_id':'m1'}).status_code == 400
    assert client.get(prefix+'/events?limit=1&limit=2').status_code == 400


def test_queue_disabled_opens_no_store_or_routes(tmp_path):
    result = create_app(FleetConfig.from_root(tmp_path, tasks_enabled=False))
    assert 'prompt_queue' not in result.extensions['fleet']['services']
    assert not (tmp_path/'var'/'supervisor'/'commands.db').exists()
    assert not any('/prompt-queue' in str(rule) for rule in result.url_map.iter_rules())


def test_enabled_queue_requires_durable_dependencies(tmp_path):
    with pytest.raises(ValueError, match='prompt queue'):
        create_app(FleetConfig.from_root(tmp_path,prompt_queue_enabled=True))


def test_observation_reordering_wrong_machine_and_old_boot_fail_closed(app):
    svc = app.extensions['fleet']['services']['prompt_queue']
    svc.ingest_observations('m1',[observation('busy',3)])
    svc.ingest_observations('m1',[observation('idle',2)])
    assert svc.read_context(SID,OWNER)[0]['current_state'] == 'running'
    with pytest.raises(QueueError):
        svc.ingest_observations('m2',[observation('idle',4)])
    next_boot=observation('busy',1); next_boot['node_boot_id']='boot2'
    svc.ingest_observations('m1',[next_boot])
    svc.ingest_observations('m1',[observation('idle',999)])
    assert svc.read_context(SID,OWNER)[0]['node_boot_id'] == 'boot2'


def test_new_direct_append_cannot_pass_pending_queue_but_token_recovery_can(app):
    services=app.extensions['fleet']['services']; sessions=services['sessions']
    direct=sessions.send_message(SID,'first',actor=OWNER,client_token='direct1')
    services['prompt_queue'].submit(SID,{'client_token':'q1','text':'second'},OWNER)
    assert sessions.send_message(SID,'first',actor=OWNER,client_token='direct1')['command_id']==direct['command_id']
    with pytest.raises(Exception, match='session_busy|queue_pending'):
        sessions.send_message(SID,'third',actor=OWNER,client_token='direct2')


def test_queue_does_not_advertise_support_from_captured_capability_alone(app):
    services=app.extensions['fleet']['services']; svc=services['prompt_queue']
    raw=observation('unsupported',2); raw['queued_followup_v1']=False; raw['end_observed']=False; raw['native_identity_state']='unbound'
    svc.ingest_observations('m1',[raw])
    caps=services['sessions'].get_session(SID)['session']['input_capabilities']['queue']
    assert caps['supported'] is False and caps['available'] is False
    with pytest.raises(QueueError,match='queue_unsupported|native_session_unbound'):
        svc.submit(SID,{'client_token':'q1','text':'x'},OWNER)


def test_observation_permanently_remembers_queue_participation(app):
    services=app.extensions['fleet']['services']; svc=services['prompt_queue']
    svc.ingest_observations('m1',[observation()])
    with sqlite3.connect(svc.repository.db_path) as conn:
        assert conn.execute('SELECT target_digest FROM prompt_queue_sessions WHERE session_id=?',(SID,)).fetchone()
    raw=observation('unsupported',2)
    raw.update(queued_followup_v1=False,end_observed=False,native_identity_state='unbound')
    svc.ingest_observations('m1',[raw])
    with pytest.raises(Exception,match='session_busy|queue_target_changed'):
        services['supervisor'].enqueue('m1',SID,'a1','append_user_turn','operator_requested',payload={'text':'cannot escape'})


def test_observation_store_failure_is_bounded_503(app,monkeypatch):
    svc=app.extensions['fleet']['services']['prompt_queue']
    def fail(*args):
        raise sqlite3.OperationalError('secret SQL location')
    monkeypatch.setattr(svc.observations,'get',fail)
    response=app.test_client().get(f'/api/sessions/{SID}/prompt-queue')
    assert response.status_code==503
    assert response.json['error']=='queue_unavailable'
    assert 'secret' not in response.get_data(as_text=True)


def test_capability_separates_protocol_support_from_current_policy(app,monkeypatch):
    services=app.extensions['fleet']['services']
    monkeypatch.setattr(services['supervisor'],'available_actions',lambda:[])
    caps=services['sessions'].get_session(SID)['session']['input_capabilities']['queue']
    assert caps['supported'] is True and caps['available'] is False
    assert caps['reason_code']=='queue_unavailable'
