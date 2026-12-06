"""Independent, strict default-off health gates over original authorities."""
import os
import sqlite3
import threading
from contextlib import closing
from types import SimpleNamespace

import pytest
from flask import Flask

from hub.application.engine_health_accounts import EngineProviderAccountMapping
from hub.application.provider_account_service import ProviderAccountService
from hub.composition.engine_health import wire_engine_health
from hub.domain.capability_routing import RegisteredCapabilityRoute
from hub.domain.workflow_contract_types import CatalogRef
from hub.infrastructure.engine_health_repository import EngineHealthStoreError
from hub.infrastructure.provider_account_repository import ProviderAccountRepository
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
from tests.test_capability_reservations import setup_catalog
from tests.test_engine_health_repository import health, record, setup_health

GATES = ('reporting', 'migration', 'routing', 'explain')
ACCOUNT = 'pa_' + 'a' * 32


def configuration(tmp_path, **changes):
    value = {'platform_enabled': True, 'platform_workflows_enabled': True,
        'platform_capability_routing_enabled': True, 'platform_artifact_root': tmp_path / 'artifacts',
        'platform_engine_health_backup_root': tmp_path / 'backup'}
    value.update({f'platform_engine_health_{gate}_enabled': False for gate in GATES})
    return SimpleNamespace(**{**value, **changes})


def assembly(caps, platform, config):
    app = Flask(__name__)
    app.extensions['fleet'] = {'config': config, 'platform_repository': platform,
        'repositories': {'workflows': caps.workflows, 'capabilities': caps}, 'services': {}}
    return app


def registration(req):
    return RegisteredCapabilityRoute('d' * 64, 'develop', CatalogRef(req.adapter_id, 1),
        req.template, req, 100, 2)


def families(route, family='agy'):
    return ((route.owner_id, route.workspace_id, route.definition_digest, route.step_key, family),)


def provider_service(tmp_path, owner):
    if os.name == 'nt':
        pytest.skip('Supervisor account store requires POSIX ownership')
    path = tmp_path / 'supervisor' / 'commands.db'
    SupervisorCommandRepository(path).init()
    repository = ProviderAccountRepository(path, clock=lambda: 100)
    repository.init()
    with closing(repository._connect()) as connection:
        connection.execute("INSERT INTO provider_accounts VALUES(?,?,?,?,?,7,'ready',1,NULL,NULL,0,'',100,100)",
            (ACCOUNT, owner, 'runner-machine', 'Fixture', 'agy'))
    observations = SimpleNamespace(read_current=lambda _: {'reachable': True,
        'agents': {'agy': {'installed': True, 'provider_accounts': {'schema_version': 1}}}})
    service = ProviderAccountService(repository, None, observations)
    service.authorize = lambda actor: actor == owner
    target = EngineProviderAccountMapping(owner, 'node-a', 'agy', 'runner-machine', ACCOUNT)
    return service, target


def test_default_off_helper_is_inert_no_schema_no_thread_no_service(tmp_path):
    caps, platform, *_ = setup_catalog(tmp_path)
    config = configuration(tmp_path)
    app = assembly(caps, platform, config)
    before = {thread.ident for thread in threading.enumerate()}
    with sqlite3.connect(caps.workflows.db_path) as connection:
        schema = connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
    wire_engine_health(app, config, {})
    assert not app.extensions['fleet']['services']
    assert 'engine_health' not in app.extensions['fleet']['repositories']
    assert not list(app.url_map.iter_rules()) or all(rule.endpoint == 'static' for rule in app.url_map.iter_rules())
    assert before == {thread.ident for thread in threading.enumerate()}
    with sqlite3.connect(caps.workflows.db_path) as connection:
        assert connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall() == schema


@pytest.mark.parametrize('gate', GATES)
@pytest.mark.parametrize('value', [None, 0, 1, 'true', 'false', [], {}])
def test_gates_reject_truthy_and_falsey_non_booleans(tmp_path, gate, value):
    config = configuration(tmp_path, **{f'platform_engine_health_{gate}_enabled': value})
    app = Flask(__name__)
    app.extensions['fleet'] = {'repositories': {}, 'services': {}}
    with pytest.raises(ValueError, match='engine_health_gate'):
        wire_engine_health(app, config, {})


@pytest.mark.parametrize('gate', GATES)
def test_each_enabled_gate_requires_original_platform_workflow_authority(tmp_path, gate):
    caps, platform, *_ = setup_catalog(tmp_path)
    config = configuration(tmp_path, platform_enabled=False,
        **{f'platform_engine_health_{gate}_enabled': True})
    app = assembly(caps, platform, config)
    with pytest.raises(ValueError, match='engine_health_gate_dependencies'):
        wire_engine_health(app, config, {})


@pytest.mark.parametrize('gate', ['migration', 'routing', 'explain'])
def test_routing_and_explanation_require_original_capability_gate(tmp_path, gate):
    caps, platform, *_ = setup_catalog(tmp_path)
    config = configuration(tmp_path, platform_capability_routing_enabled=False,
        **{f'platform_engine_health_{gate}_enabled': True})
    app = assembly(caps, platform, config)
    with pytest.raises(ValueError, match='engine_health_gate_dependencies'):
        wire_engine_health(app, config, {})


def test_reporting_without_migration_publishes_only_repository_and_never_installs(tmp_path):
    caps, platform, *_ = setup_catalog(tmp_path)
    config = configuration(tmp_path, platform_engine_health_reporting_enabled=True)
    app = assembly(caps, platform, config)
    wire_engine_health(app, config, {'workflow_clock': lambda: 100})
    repo = app.extensions['fleet']['repositories']['engine_health']
    assert repo.capabilities is caps
    assert 'engine_health_routing' not in app.extensions['fleet']['services']
    assert 'engine_health_explain' not in app.extensions['fleet']['services']
    with pytest.raises(EngineHealthStoreError, match='engine_health_uninitialized'):
        repo.validate_read()
    assert not config.platform_engine_health_backup_root.exists()


def test_migration_is_independent_explicit_backed_up_and_does_not_enable_runtime(tmp_path):
    caps, platform, *_ = setup_catalog(tmp_path)
    config = configuration(tmp_path, platform_engine_health_migration_enabled=True)
    config.platform_artifact_root.mkdir()
    app = assembly(caps, platform, config)
    wire_engine_health(app, config, {})
    assert app.extensions['fleet']['repositories']['engine_health'].validate_read()
    assert not app.extensions['fleet']['services']
    assert (config.platform_engine_health_backup_root / 'platform.db').is_file()
    with sqlite3.connect(config.platform_engine_health_backup_root / 'platform.db') as connection:
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name='engine_health_schema_meta'").fetchone() is None


@pytest.mark.parametrize('gate', ['routing', 'explain'])
def test_readers_require_preexisting_health_schema_without_auto_migration(tmp_path, gate):
    caps, platform, *_ = setup_catalog(tmp_path)
    config = configuration(tmp_path, **{f'platform_engine_health_{gate}_enabled': True})
    app = assembly(caps, platform, config)
    with pytest.raises(EngineHealthStoreError, match='engine_health_uninitialized'):
        wire_engine_health(app, config, {})
    with sqlite3.connect(caps.workflows.db_path) as connection:
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name='engine_health_schema_meta'").fetchone() is None


def test_readonly_explanation_uses_original_registration_family_and_no_account_grant(tmp_path):
    repo, platform, _, _, _, _, req, _ = setup_health(tmp_path)
    config = configuration(tmp_path, platform_engine_health_explain_enabled=True)
    app = assembly(repo.capabilities, platform, config)
    route = registration(req)
    wire_engine_health(app, config, {'engine_health': repo, 'workflow_steps': (route,),
        'engine_health_route_families': families(route), 'workflow_clock': lambda: 102})
    service = app.extensions['fleet']['services']['engine_health_explain']
    assert service.explain(req.owner_id, req.workspace_id, route.definition_digest, route.step_key).selected is None
    assert 'engine_health_routing' not in app.extensions['fleet']['services']
    with pytest.raises(EngineHealthStoreError, match='engine_health_registration_missing'):
        service.explain('other-owner', req.workspace_id, route.definition_digest, route.step_key)


@pytest.mark.parametrize('case', ['no_steps', 'no_family', 'wrong_family_key'])
def test_missing_registered_spec_is_fail_closed(tmp_path, case):
    repo, platform, _, _, _, _, req, _ = setup_health(tmp_path)
    config = configuration(tmp_path, platform_engine_health_explain_enabled=True)
    app = assembly(repo.capabilities, platform, config)
    route = registration(req)
    dependencies = {'engine_health': repo, 'workflow_steps': (route,), 'engine_health_route_families': families(route)}
    if case == 'no_steps':
        dependencies['workflow_steps'] = ()
    elif case == 'no_family':
        dependencies['engine_health_route_families'] = ()
    else:
        dependencies['engine_health_route_families'] = ((route.owner_id, 'wrong-workspace',
            route.definition_digest, route.step_key, 'agy'),)
    wire_engine_health(app, config, dependencies)
    with pytest.raises(EngineHealthStoreError, match='engine_health_registration_missing'):
        app.extensions['fleet']['services']['engine_health_explain'].explain(
            req.owner_id, req.workspace_id, route.definition_digest, route.step_key)


def test_injected_health_cannot_rebind_original_authority(tmp_path):
    a = tmp_path / 'a'
    b = tmp_path / 'b'
    a.mkdir()
    b.mkdir()
    repo, *_ = setup_health(a)
    caps, platform, *_ = setup_catalog(b)
    config = configuration(tmp_path, platform_engine_health_reporting_enabled=True)
    app = assembly(caps, platform, config)
    with pytest.raises(ValueError, match='engine_health_authority'):
        wire_engine_health(app, config, {'engine_health': repo})


@pytest.mark.parametrize('gate', GATES)
def test_each_gate_rejects_disabled_original_workflow_domain(tmp_path, gate):
    config = configuration(tmp_path, platform_workflows_enabled=False,
        **{f'platform_engine_health_{gate}_enabled': True})
    app = Flask(__name__)
    app.extensions['fleet'] = {'repositories': {}, 'services': {}}
    with pytest.raises(ValueError, match='engine_health_gate_dependencies'):
        wire_engine_health(app, config, {})


@pytest.mark.parametrize('missing', ['workflows', 'capabilities'])
def test_original_authority_cannot_be_substituted_or_missing(tmp_path, missing):
    caps, platform, *_ = setup_catalog(tmp_path)
    config = configuration(tmp_path, platform_engine_health_reporting_enabled=True)
    app = assembly(caps, platform, config)
    app.extensions['fleet']['repositories'][missing] = object()
    with pytest.raises(ValueError, match='engine_health_authority'):
        wire_engine_health(app, config, {})


def test_routing_gate_uses_exact_provider_fence_and_does_not_enable_explain_or_reporting(tmp_path):
    repo, platform, _, fp, _, prepared, req, _ = setup_health(tmp_path)
    service, target = provider_service(tmp_path, req.owner_id)
    record(repo, fp, health(family='agy', account_ref=ACCOUNT))
    config = configuration(tmp_path, platform_engine_health_routing_enabled=True)
    app = assembly(repo.capabilities, platform, config)
    app.extensions['fleet']['services']['provider_accounts'] = service
    wire_engine_health(app, config, {'engine_health': repo,
        'engine_health_account_mappings': (target,), 'workflow_clock': lambda: 102})
    routing = app.extensions['fleet']['services']['engine_health_routing']
    assert routing.accounts.service is service
    proposal = routing.explain(req, 'agy', now=102).selected
    assert proposal.account.revision == '7'
    claim, revision = prepared[0]
    result = routing.admit(claim, step_key='develop', generation=1, expected_revision=revision,
        requirements=req, family='agy', reserve_tokens=100, reserve_requests=2, now=102)
    assert result.intent.target_key == 'node-a'
    assert 'engine_health_explain' not in app.extensions['fleet']['services']
    assert app.config['PLATFORM_ENGINE_HEALTH_REPORTING_ENABLED'] is False


def test_service_presence_without_explicit_mapping_never_grants_readiness(tmp_path):
    repo, platform, _, fp, _, _, req, _ = setup_health(tmp_path)
    service, _ = provider_service(tmp_path, req.owner_id)
    record(repo, fp, health(family='agy', account_ref=ACCOUNT))
    config = configuration(tmp_path, platform_engine_health_routing_enabled=True)
    app = assembly(repo.capabilities, platform, config)
    app.extensions['fleet']['services']['provider_accounts'] = service
    wire_engine_health(app, config, {'engine_health': repo})
    result = app.extensions['fleet']['services']['engine_health_routing'].explain(req, 'agy', now=102)
    assert result.selected is None
    assert result.health.exclusions[0].reason_code == 'engine_account_not_ready'


@pytest.mark.parametrize('rows', [[], (('owner', 'workspace', 'd' * 64, 'develop', 'codex'),),
    (('owner', 'workspace', 'd' * 64, 'develop'),),
    (('owner', 'workspace', 'd' * 64, 'develop', 'agy'),) * 2])
def test_untrusted_or_ambiguous_registration_family_map_is_rejected(tmp_path, rows):
    repo, platform, *_ = setup_health(tmp_path)
    config = configuration(tmp_path, platform_engine_health_explain_enabled=True)
    app = assembly(repo.capabilities, platform, config)
    with pytest.raises(ValueError, match='engine_health_registration'):
        wire_engine_health(app, config, {'engine_health': repo, 'engine_health_route_families': rows})
