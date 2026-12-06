"""Trusted fixed presets join the actual root, operator and execution paths."""
import asyncio
import json

import pytest

from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.domain.workflow_contract import reference_values
from hub.platform.providers.base import ModelResponse
from tests.test_collaboration_execution import _completed_native
from tests.test_workflow_repository import OWNER, WORKSPACE


def assembled(tmp_path, *, enabled=True, specs=None):
    from hub.composition.collaboration_execution import CollaborationPresetTargets

    fixture = _completed_native(tmp_path)
    spec = CollaborationPresetTargets(fixture.definition, fixture.targets)
    config = FleetConfig.from_root(
        tmp_path, platform_enabled=True, platform_workflows_enabled=True,
        platform_collaboration_enabled=enabled, platform_workflow_dispatch_enabled=True,
        platform_worker_enabled=True, platform_db=fixture.repository.db_path,
        platform_artifact_root=fixture.store.root, dev_operator=OWNER,
        serve_frontend=False,
    )
    app = create_app(config, repositories={
        'workflows': fixture.repository, 'workflow_clock': fixture.clock,
        'workflow_identity': lambda: 'workflow-root',
        'collaboration_presets': (spec,) if specs is None else specs,
    })
    return app, fixture


def test_trusted_preset_composes_original_catalog_worker_and_http(tmp_path):
    app, fixture = assembled(tmp_path)
    services = app.extensions['fleet']['services']
    coordinator = services['workflow_coordinator']
    client = app.test_client()
    listed = client.get('/api/platform/v1/collaboration/templates').json
    ready = next(item for item in listed['templates'] if item['template_id'] == 'investigation-plan')
    assert ready['execution_ready'] is True
    assert services['runner'].workflow_delivery is services['workflow_coding_delivery']
    assert services['workflow_test_executor'].delivery is services['workflow_coding_delivery']
    assert services['platform_worker'].workflow_test_executor is services['workflow_test_executor']
    body = {
        'template_id': 'investigation-plan', 'revision': 1, 'workspace_id': WORKSPACE,
        'input_refs': reference_values(fixture.definition.steps[0].contract.input_refs),
        'client_token': 'create-root', 'expected_policy_revision': 1,
    }
    response = client.post('/api/platform/v1/collaboration/workflows', json=body,
        headers={'Origin': 'http://localhost'})
    assert response.status_code == 201, response.json
    worker = services['platform_worker']
    worker.clock = fixture.clock
    worker.run_events.clock = fixture.clock
    calls = []

    class Provider:
        def complete(self, messages, tools, *, request_observer=None):
            calls.append(messages)
            return ModelResponse(kind='final', text='# Plan\nUse original authority.\n')

    worker.provider_factory = lambda profile: Provider()
    for _ in range(30):
        tick = asyncio.run(coordinator.tick(fixture.clock()))
        assert not tick.failures, tick.failures
        worker.run_once(OWNER)
        detail = client.get('/api/platform/v1/collaboration/workflows/workflow-root')
        assert detail.status_code == 200, detail.json
        if detail.json['workflow']['execution_state'] == 'succeeded':
            break
        fixture.clock.now += 1
    else:
        pytest.fail(json.dumps(detail.json))
    result = detail.json['workflow']
    assert result['validation_state'] == 'passed'
    assert result['acceptance_state'] == 'pending'
    assert len(result['steps']) == 2
    assert all(step['outputs'] and step['evidence'] for step in result['steps'])
    with fixture.repository.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT count(*) FROM workflow_dispatches WHERE workflow_id='workflow-root'"
        ).fetchone()[0] == 2
    before = len(calls)
    repeated = client.post('/api/platform/v1/collaboration/workflows', json=body,
        headers={'Origin': 'http://localhost'})
    assert repeated.status_code == 201
    assert len(calls) == before


def test_preset_spec_requires_explicit_collaboration_gate(tmp_path):
    with pytest.raises(ValueError, match='collaboration'):
        assembled(tmp_path, enabled=False)


def test_duplicate_preset_registration_fails_closed(tmp_path):
    from hub.composition.collaboration_execution import CollaborationPresetTargets

    fixture = _completed_native(tmp_path)
    spec = CollaborationPresetTargets(fixture.definition, fixture.targets)
    config = FleetConfig.from_root(tmp_path, platform_enabled=True,
        platform_workflows_enabled=True, platform_collaboration_enabled=True,
        platform_db=fixture.repository.db_path, platform_artifact_root=fixture.store.root,
        dev_operator=OWNER, serve_frontend=False)
    with pytest.raises((ValueError, RuntimeError), match='duplicate|conflict'):
        create_app(config, repositories={'workflows': fixture.repository,
            'workflow_clock': fixture.clock, 'collaboration_presets': (spec, spec)})
