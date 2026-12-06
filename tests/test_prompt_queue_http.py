"""HTTP error, lookup and lifecycle boundaries for persistent prompts."""
import sqlite3

import pytest

from tests.test_prompt_queue_service import app, observation, SID, OWNER  # noqa: F401


def base():
    return f'/api/sessions/{SID}/prompt-queue'


def test_auth_and_origin_guards_cover_every_queue_write_and_lookup(app):
    client=app.test_client(); app.config['DEV_OPERATOR']=None
    for suffix in ('items','mutations','operations/lookup'):
        response=client.post(base()+'/'+suffix,json={})
        assert response.status_code==401 and response.json['error']=='unauthorized'
    app.config['DEV_OPERATOR']=OWNER
    response=client.post(base()+'/items',json={'client_token':'q1','text':'x'},headers={'Origin':'https://foreign.example'})
    assert response.status_code==403 and response.json['error']=='invalid_origin'


def test_lookup_returns_original_rejection_and_never_writes(app):
    client=app.test_client()
    first=client.post(base()+'/items',json={'client_token':'q1','text':'original'}).json
    body=dict(request_id='m1',expected_revision=str(int(first['revision'])+1),
        action={'type':'edit','item_id':first['item']['item_id'],'text':'new'})
    rejected=client.post(base()+'/mutations',json=body)
    assert rejected.status_code==409 and rejected.json['error']=='queue_changed'
    db=app.extensions['fleet']['config'].supervisor_command_db
    def state():
        with sqlite3.connect(db) as conn:
            return tuple(conn.execute(f'SELECT count(*) FROM {name}').fetchone()[0] for name in (
                'prompt_queue_items','prompt_queue_mutations','prompt_queue_events','supervisor_commands'))
    before=state()
    result=client.post(base()+'/operations/lookup',json={'request_id':'m1'})
    assert result.status_code==200
    assert result.json['receipt']['outcome']=='rejected'
    assert result.json['receipt']['error']=={'code':'queue_changed','status':409}
    assert state()==before
    assert result.headers['Cache-Control']=='no-store'


def test_capacity_has_retry_after_and_does_not_own_submission_token(app):
    client=app.test_client()
    for index in range(50):
        assert client.post(base()+'/items',json={'client_token':f'q{index}','text':'x'}).status_code==202
    response=client.post(base()+'/items',json={'client_token':'last','text':'retained'})
    assert response.status_code==429 and response.json['error']=='queue_capacity'
    assert int(response.headers['Retry-After'])>0
    assert client.post(base()+'/operations/lookup',json={'client_token':'last'}).status_code==404


def test_poll_ingests_machine_observation_and_returns_no_plaintext(app):
    client=app.test_client()
    raw=observation('busy',2)
    response=client.post('/api/supervisor/poll',json={'queue_observations':[raw]},
        headers={'X-Supervisor-Credential':'m1:test-secret'})
    assert response.status_code==200
    assert response.json['commands']==[]
    caps=client.get(f'/api/sessions/{SID}').json['session']['input_capabilities']['queue']
    assert caps['available'] is True and caps['reason_code']=='session_busy'
    malformed={**raw,'received_s':1}
    assert client.post('/api/supervisor/poll',json={'queue_observations':[malformed]},
        headers={'X-Supervisor-Credential':'m1:test-secret'}).status_code==400


def test_app_construction_does_not_start_dispatcher(app,monkeypatch):
    # The fixture has already constructed a fully enabled API; the explicit
    # lifecycle function owns the dispatcher and returns its shutdown handle.
    assert 'prompt_queue_dispatcher' in app.extensions['fleet']['services']
    assert not any(t.name=='prompt-queue-dispatcher' for t in __import__('threading').enumerate())
