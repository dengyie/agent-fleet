"""Collaboration HTTP composes original Workflow authority and readonly recovery."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import json

import pytest
from flask import Flask

from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.domain.workflow_control import WorkflowControlRequest
from hub.domain.workflow_identity import canonical_json
from tests.test_collaboration_workbench import service_setup
from tests.test_workflow_repository import OWNER, WORKSPACE


BASE = '/api/platform/v1/collaboration'
ORIGIN = {'Origin': 'http://localhost'}


def setup_http(tmp_path, *, enabled=True, index=1):
    from hub.http.collaboration_routes import bp

    setup = service_setup(tmp_path, index=index)
    app = Flask(__name__)
    app.config.update(PLATFORM_COLLABORATION_ENABLED=enabled, PLATFORM_WORKFLOWS_ENABLED=True,
        DEV_OPERATOR=OWNER, ACCOUNT_ORIGIN='http://localhost')
    app.extensions['fleet'] = {'services': {'collaboration': setup.service}}
    app.register_blueprint(bp)
    return app, app.test_client(), setup


def create_body(setup, token='create'):
    return {'template_id': setup.definition.template_id, 'revision': 1,
        'workspace_id': WORKSPACE, 'input_refs': json.loads(setup.definition.steps[0].contract.snapshot)['input_refs'],
        'client_token': token, 'expected_policy_revision': 1}


def test_discovery_create_projection_and_original_journal(tmp_path):
    app, client, setup = setup_http(tmp_path)
    response = client.get(BASE+'/capabilities')
    assert response.status_code == 200
    assert response.json == {'ok': True, 'capabilities': {'enabled': True,
        'can_create': True, 'can_control': True, 'can_accept': True}}
    templates = client.get(BASE+'/templates?workspace_id='+WORKSPACE)
    assert templates.status_code == 200 and len(templates.json['templates']) == 3
    created = client.post(BASE+'/workflows', json=create_body(setup), headers=ORIGIN)
    assert created.status_code == 201, created.json
    repeated = client.post(BASE+'/workflows', json=create_body(setup), headers=ORIGIN)
    assert repeated.json == created.json
    detail = client.get(BASE+'/workflows/workflow-a')
    assert detail.status_code == 200 and detail.json['workflow']['execution_ready'] is True
    assert detail.json['workflow']['steps'][1]['input_sources'][0]['step_key'] == 'investigate'
    assert client.get(BASE+'/workflows?workspace_id='+WORKSPACE).json['workflows'] == [created.json['workflow']]
    with setup.database.transaction(write=False) as conn:
        assert conn.execute('SELECT count(*) FROM workflow_runs').fetchone()[0] == 1
        assert conn.execute('SELECT count(*) FROM workflow_dispatches').fetchone()[0] == 0
    assert app.extensions['fleet']['services']['collaboration'].operator is setup.operator


def test_default_off_has_no_service_or_schema_and_private_404(tmp_path):
    config = FleetConfig.from_root(tmp_path, dev_operator=OWNER, serve_frontend=False)
    assert config.platform_collaboration_enabled is False
    app = create_app(config)
    assert 'collaboration' not in app.extensions['fleet']['services']
    assert config.platform_db is None
    for path in ('/capabilities', '/templates', '/workflows', '/operations/lookup?client_token=absent'):
        response = app.test_client().get(BASE+path)
        assert response.status_code == 404
        assert response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('bad', [None, 1, 'true', [], {}])
def test_gate_is_strict_before_store_creation(tmp_path, bad):
    with pytest.raises(ValueError, match='collaboration gate'):
        FleetConfig.from_root(tmp_path, platform_collaboration_enabled=bad)
    config = FleetConfig.from_root(tmp_path)
    with pytest.raises(ValueError, match='collaboration gate'):
        create_app(replace(config, platform_collaboration_enabled=bad))
    assert not (tmp_path/'var').exists()


def test_enabled_gate_requires_original_workflow_before_io(tmp_path):
    with pytest.raises(ValueError, match='collaboration requires'):
        FleetConfig.from_root(tmp_path, platform_collaboration_enabled=True)
    config = FleetConfig.from_root(tmp_path)
    with pytest.raises(ValueError, match='collaboration requires'):
        create_app(replace(config, platform_collaboration_enabled=True))
    assert not (tmp_path/'var').exists()


@pytest.mark.parametrize('header', ['Authorization', 'X-Agent-Fleet-Token', 'X-Runner-Credential',
    'X-Supervisor-Credential', 'X-Platform-Node-Credential'])
def test_operator_boundary_refuses_machine_credentials(tmp_path, header):
    _, client, _ = setup_http(tmp_path)
    response = client.get(BASE+'/capabilities', headers={header: 'private'})
    assert response.status_code == 401
    assert response.headers['Cache-Control'] == 'no-store'


def test_current_owner_identity_and_origin_cannot_be_supplied_in_body(tmp_path):
    app, client, setup = setup_http(tmp_path)
    body = create_body(setup)
    assert client.post(BASE+'/workflows', json=body).status_code == 403
    assert client.post(BASE+'/workflows', json=body, headers={'Origin': 'https://evil.test'}).status_code == 403
    assert client.post(BASE+'/workflows', json={**body, 'owner_id': OWNER}, headers=ORIGIN).status_code == 400
    assert client.post(BASE+'/workflows', json=body, headers=ORIGIN).status_code == 201
    response = client.get(BASE+'/workflows/workflow-a', headers={'Cf-Access-Authenticated-User-Email': 'other@example.test'})
    assert response.status_code == 404
    app.config['DEV_OPERATOR'] = None
    assert client.get(BASE+'/capabilities').status_code == 401


@pytest.mark.parametrize('suffix', ['/templates?workspace_id=a&workspace_id=b', '/workflows?limit=51',
    '/workflows?limit=true', '/workflows?owner_id=other', '/workflows/workflow-a?extra=x',
    '/operations/lookup', '/operations/lookup?client_token=a&client_token=b'])
def test_queries_are_bounded_and_exact(tmp_path, suffix):
    _, client, _ = setup_http(tmp_path)
    response = client.get(BASE+suffix)
    assert response.status_code == 400
    assert response.headers['Cache-Control'] == 'no-store'


def test_strict_json_size_duplicate_and_integer_contract(tmp_path):
    _, client, setup = setup_http(tmp_path)
    body = create_body(setup)
    assert client.post(BASE+'/workflows', data='{"revision":1,"revision":2}',
        content_type='application/json', headers=ORIGIN).status_code == 400
    assert client.post(BASE+'/workflows', data='{"x":"'+'a'*65536+'"}',
        content_type='application/json', headers=ORIGIN).status_code == 413
    assert client.post(BASE+'/workflows', json={**body, 'revision': True}, headers=ORIGIN).status_code == 400
    assert client.post(BASE+'/workflows', json={**body, 'expected_policy_revision': '1'}, headers=ORIGIN).status_code == 400


def test_lookup_is_original_owner_scoped_readonly_metadata_without_hydration(tmp_path, monkeypatch):
    _, client, setup = setup_http(tmp_path)
    assert client.post(BASE+'/workflows', json=create_body(setup), headers=ORIGIN).status_code == 201
    asyncio.run(setup.service.control(WorkflowControlRequest(OWNER, 'workflow-a', 'pause', 1, 'paused')))
    before = setup.database.db_path.read_bytes()
    states = []
    original = setup.service.reader._connect

    def measured():
        conn = original()
        states.append(conn.execute('PRAGMA query_only').fetchone()[0])
        return conn

    monkeypatch.setattr(setup.service.reader, '_connect', measured)
    monkeypatch.setattr(setup.service, 'detail', lambda *a: pytest.fail('lookup hydrated details'))
    monkeypatch.setattr(setup.operator.catalog, 'instantiate', lambda *a: pytest.fail('lookup replayed create'))
    for token, kind in [('create', 'create'), ('paused', 'control')]:
        response = client.get(BASE+'/operations/lookup?client_token='+token)
        assert response.status_code == 200, response.json
        value = response.json['operation']
        assert set(value) == {'operation_type', 'workflow_id', 'client_token', 'request_digest'}
        assert value['operation_type'] == kind and value['workflow_id'] == 'workflow-a'
        assert value['client_token'] == token and len(value['request_digest']) == 64
    assert client.get(BASE+'/operations/lookup?client_token=missing').json == {'ok': True, 'operation': None}
    assert client.get(BASE+'/operations/lookup?client_token=create', headers={
        'Cf-Access-Authenticated-User-Email': 'other@example.test'}).json == {'ok': True, 'operation': None}
    assert states and all(value == 1 for value in states)
    assert setup.database.db_path.read_bytes() == before


@pytest.mark.parametrize('action,kind', [('retry', 'step'), ('invalidate', 'step'), ('reconcile', 'step'), ('acceptance', 'acceptance')])
def test_lookup_classifies_only_original_fixed_receipt_actions(tmp_path, action, kind):
    _, client, setup = setup_http(tmp_path)
    assert client.post(BASE+'/workflows', json=create_body(setup), headers=ORIGIN).status_code == 201
    receipt = canonical_json({'action': action, 'revision': 2})
    with setup.database.transaction() as conn:
        conn.execute('INSERT INTO workflow_operations VALUES(?,?,?,?,?,?,?)',
            (OWNER, WORKSPACE, 'workflow-a', 'op-token', 'b'*64, receipt, 100))
    response = client.get(BASE+'/operations/lookup?client_token=op-token')
    assert response.status_code == 200 and response.json['operation']['operation_type'] == kind


def test_lookup_ambiguous_token_fails_closed_and_never_picks_first_workflow(tmp_path):
    _, client, setup = setup_http(tmp_path)
    assert client.post(BASE+'/workflows', json=create_body(setup), headers=ORIGIN).status_code == 201
    asyncio.run(setup.service.control(WorkflowControlRequest(OWNER, 'workflow-a', 'pause', 1, 'create')))
    response = client.get(BASE+'/operations/lookup?client_token=create')
    assert response.status_code == 409 and response.json['error'] == 'operation_token_ambiguous'


def test_token_lookup_has_vm_budget_for_legacy_workflow_scoped_token_index(tmp_path, monkeypatch):
    _, client, setup = setup_http(tmp_path)
    assert client.post(BASE+'/workflows', json=create_body(setup), headers=ORIGIN).status_code == 201
    with setup.database.transaction() as connection:
        connection.executemany('INSERT INTO workflow_operations VALUES(?,?,?,?,?,?,?)', [
            (OWNER, WORKSPACE, 'workflow-a', 'token-'+str(index), 'b'*64,
             canonical_json({'action': 'pause', 'revision': 2}), 100)
            for index in range(2000)
        ])
    before = setup.database.db_path.read_bytes()
    monkeypatch.setattr(setup.service.reader, 'MAX_LOOKUP_OPCODES', 1000, raising=False)
    response = client.get(BASE+'/operations/lookup?client_token=missing')
    assert response.status_code == 503
    assert response.json['error'] == 'workflow_store_unavailable'
    assert setup.database.db_path.read_bytes() == before


def test_http_composition_reuses_injected_operator_and_coordinator(tmp_path):
    setup = service_setup(tmp_path, index=0)
    config = FleetConfig.from_root(tmp_path, platform_enabled=True, platform_db=setup.database.db_path,
        platform_workflows_enabled=True, platform_collaboration_enabled=True,
        platform_workflow_dispatch_enabled=True, dev_operator=OWNER, serve_frontend=False)
    app = create_app(config, repositories={'workflow_templates': setup.operator.catalog,
        'workflow_clock': lambda: 100, 'workflow_identity': lambda: 'real-workflow',
        'workflow_steps': tuple(setup.coordinator.registrations.values()),
        'workflow_executors': tuple((key[0], key[1], key[2], value.executor) for key, value in setup.coordinator.dispatchers.items()),
        'collaboration_registrations': (setup.registration,)})
    services = app.extensions['fleet']['services']
    assert services['collaboration'].operator is services['workflows']
    assert services['collaboration'].coordinator is services['workflow_coordinator']
    assert services['collaboration'].templates(OWNER, WORKSPACE)['templates'][0]['execution_ready'] is True
    response = app.test_client().post(BASE+'/workflows', json=create_body(setup), headers=ORIGIN)
    assert response.status_code == 201, response.json
    assert response.json['workflow']['workflow_id'] == 'real-workflow'
    with setup.database.transaction(write=False) as conn:
        assert conn.execute('SELECT count(*) FROM workflow_runs').fetchone()[0] == 1
        assert not conn.execute('SELECT count(*) FROM workflow_dispatches').fetchone()[0]
