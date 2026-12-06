"""Production composition gates validate before any original stores are opened."""
from dataclasses import replace
import sqlite3

import pytest

from hub.bootstrap import create_app
from hub.config import FleetConfig
from tests.test_capability_reservations import setup_catalog
from tests.test_engine_health_repository import health


GATES = tuple('platform_engine_health_'+name+'_enabled'
    for name in ('reporting', 'migration', 'routing', 'explain'))


@pytest.mark.parametrize('gate', GATES)
@pytest.mark.parametrize('bad', [None, 1, 'true', [], {}])
def test_strict_gates_reject_before_any_io(tmp_path, gate, bad):
    with pytest.raises(ValueError, match='health gate'):
        FleetConfig.from_root(tmp_path, **{gate: bad})
    with pytest.raises(ValueError, match='health gate'):
        create_app(replace(FleetConfig.from_root(tmp_path), **{gate: bad}))
    assert not (tmp_path/'var').exists()


@pytest.mark.parametrize('gate', GATES)
@pytest.mark.parametrize('missing', ['platform', 'workflows', 'capability'])
def test_missing_original_authority_fails_before_io(tmp_path, gate, missing):
    values = {'platform_enabled': True, 'platform_workflows_enabled': True,
        'platform_capability_routing_enabled': True, gate: True}
    values[{'platform': 'platform_enabled', 'workflows': 'platform_workflows_enabled',
        'capability': 'platform_capability_routing_enabled'}[missing]] = False
    with pytest.raises(ValueError, match='engine health requires'):
        FleetConfig.from_root(tmp_path, **values)
    base = FleetConfig.from_root(tmp_path)
    with pytest.raises(ValueError, match='engine health requires'):
        create_app(replace(base, **values))
    assert not (tmp_path/'var').exists()


def test_real_root_default_off_does_not_create_optional_health_schema(tmp_path):
    config = FleetConfig.from_root(tmp_path, platform_enabled=True,
        platform_workflows_enabled=True, platform_capability_routing_enabled=True,
        serve_frontend=False, dev_operator='owner@example.test')
    app = create_app(config)
    assert all(getattr(config, gate) is False for gate in GATES)
    assert 'engine_health' not in app.extensions['fleet']['repositories']
    with sqlite3.connect(config.platform_db) as conn:
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'engine_health_%'").fetchall()
    assert app.test_client().post('/api/platform/v1/nodes/engine-health', json={}).status_code == 404
    assert app.test_client().get('/api/platform/v1/engine-health/explain').status_code == 404


def test_real_root_explicit_migration_and_node_ingress_share_original_authority(tmp_path):
    caps, _platform, _req, _fp, credential, *_ = setup_catalog(tmp_path)
    config = FleetConfig.from_root(tmp_path, platform_enabled=True, platform_db=caps.workflows.db_path,
        platform_workflows_enabled=True, platform_capability_routing_enabled=True,
        platform_engine_health_reporting_enabled=True, platform_engine_health_migration_enabled=True,
        platform_engine_health_backup_root=tmp_path/'health-backup',
        serve_frontend=False, dev_operator='owner@example.test')
    config.platform_artifact_root.mkdir(parents=True)
    app = create_app(config, repositories={'workflows': caps.workflows,
        'capabilities': caps, 'workflow_clock': lambda: 100})
    fleet = app.extensions['fleet']
    assert fleet['repositories']['engine_health'].capabilities is fleet['repositories']['capabilities']
    assert fleet['repositories']['capabilities'].workflows is fleet['repositories']['workflows']
    assert 'engine_health_routing' not in fleet['services']
    assert 'engine_health_explain' not in fleet['services']
    response = app.test_client().post('/api/platform/v1/nodes/engine-health',
        json=health().payload(), headers={'X-Platform-Node-Credential': credential['credential']})
    assert response.status_code == 200, response.json
    assert response.json['report']['revision'] == '1'
    with sqlite3.connect(tmp_path/'health-backup'/'platform.db') as conn:
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name='engine_health_schema_meta'").fetchall()
