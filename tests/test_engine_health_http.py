"""Flask and original SQLite health boundaries with strict authentication."""
import json
import sqlite3

import pytest

from hub.composition.engine_health import wire_engine_health
from hub.http.engine_health_routes import bp
from hub.http.errors import register_error_handlers
from tests.test_engine_health_composition import (
    ACCOUNT,
    assembly,
    configuration,
    families,
    provider_service,
    registration,
)
from tests.test_engine_health_repository import health, setup_health

REPORT = '/api/platform/v1/nodes/engine-health'
EXPLAIN = '/api/platform/v1/engine-health/explain'


def setup(tmp_path, *, reporting=True, explain=False):
    repo, platform, _, fp, credential, _, req, _ = setup_health(tmp_path)
    config = configuration(tmp_path, platform_engine_health_reporting_enabled=reporting,
        platform_engine_health_explain_enabled=explain)
    app = assembly(repo.capabilities, platform, config)
    app.config.update(TESTING=True, DEV_OPERATOR=req.owner_id)
    clock = [100]
    route = registration(req)
    wire_engine_health(app, config, {'engine_health': repo, 'workflow_steps': (route,),
        'engine_health_route_families': families(route), 'workflow_clock': lambda: clock[0]})
    app.register_blueprint(bp)
    register_error_handlers(app)
    return app, repo, platform, fp, credential, req, route, clock


def headers(credential):
    return {'X-Platform-Node-Credential': credential['credential']}


def query(req, route, **changes):
    return {'workspace_id': req.workspace_id, 'definition_digest': route.definition_digest,
        'step_key': route.step_key, **changes}


def test_default_off_routes_hidden_even_without_credentials(tmp_path):
    app, _, _, _, _, _, _, _ = setup(tmp_path, reporting=False)
    assert app.test_client().post(REPORT, json=health().payload()).status_code == 404
    assert app.test_client().get(EXPLAIN).status_code == 404


def test_report_uses_authenticated_identity_returns_scoped_receipt_and_exact_retry_does_not_refresh(tmp_path):
    app, repo, _, _, credential, req, _, clock = setup(tmp_path)
    client = app.test_client()
    first = client.post(REPORT, json=health().payload(), headers=headers(credential))
    assert first.status_code == 200
    assert first.json == {'ok': True, 'report': {'node_id': 'node-a', 'family': 'codex',
        'account_ref': 'account_a', 'revision': '1', 'received_at': '1970-01-01T00:01:40Z'}}
    clock[0] = 110
    second = client.post(REPORT, json=health().payload(), headers=headers(credential))
    assert second.json == first.json
    assert repo.observations(req.owner_id, ('node-a',), 'codex')[0].observation.received_s == 100


@pytest.mark.parametrize('value', [{}, {'X-Agent-Fleet-Token': 'ingest'},
    {'X-Runner-Credential': 'node-a:secret'}, {'Cf-Access-Authenticated-User-Email': 'owner@example.test'}])
def test_other_authentication_domains_never_authorize_node_reports(tmp_path, value):
    app, *_ = setup(tmp_path)
    assert app.test_client().post(REPORT, json=health().payload(), headers=value).status_code in {401, 403}


@pytest.mark.parametrize('extra', [{'owner_id': 'other'}, {'node_id': 'other'},
    {'credential_fingerprint': 'f' * 64}, {'revision': '99'}, {'received_s': 1},
    {'ready': True}, {'api_key': 'never-store'}, {'candidates': []}])
def test_report_rejects_identity_revision_and_authority_overrides(tmp_path, extra):
    app, repo, _, _, credential, *_ = setup(tmp_path)
    result = app.test_client().post(REPORT, json={**health().payload(), **extra}, headers=headers(credential))
    assert result.status_code == 400
    with sqlite3.connect(repo.db_path) as connection:
        assert connection.execute('SELECT count(*) FROM engine_health_observations').fetchone()[0] == 0


@pytest.mark.parametrize('field,value', [('schema_version', True), ('active_slots', True),
    ('capacity', 1.0), ('quota_state', 'unlimited'), ('family', 'missing'),
    ('observed_at', '2026-12-02T24:00:00Z'), ('reset_at', None)])
def test_strict_report_types_are_rejected(tmp_path, field, value):
    app, _, _, _, credential, *_ = setup(tmp_path)
    result = app.test_client().post(REPORT, json={**health().payload(), field: value}, headers=headers(credential))
    assert result.status_code == 400


@pytest.mark.parametrize('raw', [b'[]', b'null', b'{', b'\xff', b'\xef\xbb\xbf{}', b'{"capacity":NaN}',
    b'{"family":"codex","family":"agy"}'])
def test_malformed_nonobject_duplicate_and_nonfinite_json_are_rejected(tmp_path, raw):
    app, _, _, _, credential, *_ = setup(tmp_path)
    result = app.test_client().post(REPORT, data=raw, content_type='application/json', headers=headers(credential))
    assert result.status_code == 400


def test_report_enforces_exact_4096_byte_bound_and_rejects_query_or_non_json(tmp_path):
    app, _, _, _, credential, *_ = setup(tmp_path)
    client = app.test_client()
    raw = json.dumps(health().payload()).encode()
    assert client.post(REPORT, data=raw + b' ' * (4096 - len(raw)),
        content_type='application/json', headers=headers(credential)).status_code == 200
    assert client.post(REPORT, data=raw + b' ' * (4097 - len(raw)),
        content_type='application/json', headers=headers(credential)).status_code == 413
    assert client.post(REPORT + '?node_id=other', json=health().payload(), headers=headers(credential)).status_code == 400
    assert client.post(REPORT, data=raw, content_type='text/plain', headers=headers(credential)).status_code == 400


@pytest.mark.parametrize('change', ['disable', 'rotate'])
def test_rotation_between_authentication_and_original_writer_refuses_report(tmp_path, monkeypatch, change):
    app, repo, platform, _, credential, req, *_ = setup(tmp_path)
    original = repo.record

    def race(*args, **kwargs):
        if change == 'disable':
            with repo.capabilities.workflows.transaction() as connection:
                connection.execute('UPDATE node_credentials SET enabled=0 WHERE owner_id=? AND node_id=?',
                    (req.owner_id, 'node-a'))
        else:
            platform.provision_node_credential(req.owner_id, 'node-a', secret='changed' * 8)
        return original(*args, **kwargs)

    monkeypatch.setattr(repo, 'record', race)
    result = app.test_client().post(REPORT, json=health().payload(), headers=headers(credential))
    assert result.status_code == 409 and result.json['error'] == 'credential_revoked'


def test_reporting_without_installed_schema_is_explicitly_unavailable_and_never_ddl(tmp_path):
    from tests.test_capability_reservations import setup_catalog

    caps, platform, _, _, credential, *_ = setup_catalog(tmp_path)
    config = configuration(tmp_path, platform_engine_health_reporting_enabled=True)
    app = assembly(caps, platform, config)
    app.config['TESTING'] = True
    wire_engine_health(app, config, {'workflow_clock': lambda: 100})
    app.register_blueprint(bp)
    result = app.test_client().post(REPORT, json=health().payload(), headers=headers(credential))
    assert result.status_code == 503 and result.json['error'] == 'engine_health_uninitialized'
    with sqlite3.connect(caps.workflows.db_path) as connection:
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name='engine_health_schema_meta'").fetchone() is None


def test_operator_explanation_uses_only_registered_requirements_and_is_readonly(tmp_path, monkeypatch):
    app, repo, _, _, credential, req, route, _ = setup(tmp_path, explain=True)
    client = app.test_client()
    assert client.post(REPORT, json=health(family='agy').payload(), headers=headers(credential)).status_code == 200
    monkeypatch.setattr(repo.capabilities.workflows, 'transaction',
        lambda **_: pytest.fail('readonly explanation opened writer'))
    result = client.get(EXPLAIN, query_string=query(req, route))
    assert result.status_code == 200
    assert result.json == {'ok': True, 'explanation': {'selected': None, 'proposals': [],
        'exclusions': [{'node_id': 'node-a', 'account_ref': 'account_a', 'reason_code': 'engine_account_not_ready'}]}}
    assert 'credential' not in result.get_data(as_text=True)
    assert 'binding_digest' not in result.get_data(as_text=True)


@pytest.mark.parametrize('value', [{'X-Agent-Fleet-Token': 'ingest'},
    {'X-Platform-Node-Credential': 'node-a:invalid'}, {'Authorization': 'Bearer invalid'},
    {'Cf-Access-Authenticated-User-Email': 'owner@example.test', 'X-Runner-Credential': 'runner:secret'}])
def test_foreign_auth_headers_never_reach_operator_explanation(tmp_path, value):
    app, _, _, _, _, req, route, _ = setup(tmp_path, explain=True)
    assert app.test_client().get(EXPLAIN, query_string=query(req, route), headers=value).status_code == 401


@pytest.mark.parametrize('changes', [{'owner_id': 'other'}, {'family': 'codex'}, {'candidates': '[]'},
    {'requirements': '{}'}, {'acknowledge_unknown_quota': 'true'}, {'received_s': '100'}])
def test_operator_cannot_construct_candidate_or_authority_from_query(tmp_path, changes):
    app, _, _, _, _, req, route, _ = setup(tmp_path, explain=True)
    assert app.test_client().get(EXPLAIN, query_string=query(req, route, **changes)).status_code == 400


def test_operator_scope_registration_and_duplicate_query_are_fail_closed(tmp_path):
    app, _, _, _, _, req, route, _ = setup(tmp_path, explain=True)
    client = app.test_client()
    assert client.get(EXPLAIN, query_string=query(req, route, workspace_id='other')).status_code == 404
    assert client.get(EXPLAIN, query_string=query(req, route),
        headers={'Cf-Access-Authenticated-User-Email': 'other-owner'}).status_code == 404
    items = [*query(req, route).items(), ('step_key', 'develop')]
    assert client.get(EXPLAIN, query_string=items).status_code == 400
    assert client.get(EXPLAIN).status_code == 400


def test_exact_ready_agy_account_explains_without_mutation_or_secret_exposure(tmp_path, monkeypatch):
    app, repo, _, _, credential, req, route, _ = setup(tmp_path, explain=True)
    service, target = provider_service(tmp_path, req.owner_id)
    app.extensions['fleet']['services']['provider_accounts'] = service
    config = configuration(tmp_path, platform_engine_health_reporting_enabled=True,
        platform_engine_health_explain_enabled=True)
    wire_engine_health(app, config, {'engine_health': repo, 'workflow_steps': (route,),
        'engine_health_route_families': families(route), 'engine_health_account_mappings': (target,),
        'workflow_clock': lambda: 102})
    client = app.test_client()
    assert client.post(REPORT, json=health(family='agy', account_ref=ACCOUNT).payload(),
        headers=headers(credential)).status_code == 200
    with sqlite3.connect(repo.db_path) as connection:
        before = '\n'.join(connection.iterdump())
    monkeypatch.setattr(service.repository, '_connect', lambda: pytest.fail('GET opened provider writer'))
    monkeypatch.setattr(repo.capabilities.workflows, 'transaction', lambda **_: pytest.fail('GET opened platform writer'))
    result = client.get(EXPLAIN, query_string=query(req, route))
    assert result.status_code == 200
    assert result.json['explanation']['selected']['account_ref'] == ACCOUNT
    assert result.json['explanation']['selected']['family'] == 'agy'
    assert result.headers['Cache-Control'] == 'no-store'
    assert {'binding_digest', 'provider_account_revision', 'credential_fingerprint', 'machine_id'}.isdisjoint(
        result.json['explanation']['selected'])
    with sqlite3.connect(repo.db_path) as connection:
        assert '\n'.join(connection.iterdump()) == before
