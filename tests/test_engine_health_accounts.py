"""Real provider account authority and writer fence for health narrowing."""
import os
import sqlite3
from contextlib import closing
from dataclasses import FrozenInstanceError, replace
from types import SimpleNamespace

import pytest

from fleet_core.engine_health import EngineAccountBinding
from hub.application.engine_health_accounts import (
    EngineProviderAccountAuthority,
    EngineProviderAccountMapping,
)
from hub.application.engine_health_routing import EngineHealthRoutingAdapter
from hub.application.errors import ApplicationError
from hub.application.provider_account_service import ProviderAccountService
from hub.infrastructure.engine_health_schema import EngineHealthStoreError
from hub.infrastructure.provider_account_repository import (
    ProviderAccountRepository,
    ProviderAccountStoreError,
)
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
from tests.test_engine_health_repository import health, record, setup_health

OWNER = 'owner@example.test'
NODE = 'platform-node'
MACHINE = 'runner-machine'
ACCOUNT = 'pa_' + 'a' * 32
NOW = 1796173323.0


def mapping(**changes):
    return EngineProviderAccountMapping(**{'owner_id': OWNER, 'node_id': NODE,
        'family': 'agy', 'machine_id': MACHINE, 'account_id': ACCOUNT, **changes})


@pytest.fixture
def authority(tmp_path):
    if os.name == 'nt':
        pytest.skip('Supervisor account store requires POSIX ownership')
    path = tmp_path / 'supervisor' / 'commands.db'
    SupervisorCommandRepository(path).init()
    repository = ProviderAccountRepository(path, clock=lambda: NOW)
    repository.init()
    with closing(repository._connect()) as connection:
        connection.execute("INSERT INTO provider_accounts VALUES(?,?,?,?,?,7,'ready',1,NULL,NULL,0,'',?,?)",
            (ACCOUNT, OWNER, MACHINE, 'Fixture', 'agy', NOW, NOW))
    observations = SimpleNamespace(read_current=lambda _: {'reachable': True,
        'agents': {'agy': {'installed': True, 'provider_accounts': {'schema_version': 1}}}})
    service = ProviderAccountService(repository, None, observations)
    service.authorize = lambda actor: actor == OWNER
    return EngineProviderAccountAuthority(service, mappings=(mapping(),)), service, repository, observations


def ready(authority):
    return authority.read_ready(OWNER, NODE, 'agy', ACCOUNT)


def dump(path):
    with sqlite3.connect(path) as connection:
        return '\n'.join(connection.iterdump())


def test_mapping_is_explicit_immutable_and_binds_machine():
    target = mapping()
    with pytest.raises(FrozenInstanceError):
        target.machine_id = NODE
    assert target.machine_id != target.node_id
    with pytest.raises(EngineHealthStoreError, match='invalid_engine_account_mapping'):
        mapping(family='codex')


@pytest.mark.parametrize('changes', [
    {'owner_id': ''}, {'node_id': '\x00'}, {'machine_id': '../runner'},
    {'account_id': 'report-alias'}, {'family': True},
])
def test_invalid_mapping_fails_before_directory_access(changes):
    with pytest.raises(EngineHealthStoreError, match='invalid_engine_account_mapping'):
        mapping(**changes)


def test_duplicate_unbounded_or_mutable_mappings_are_rejected():
    for targets in ((mapping(), mapping()), [mapping()], (mapping(),) * 257):
        with pytest.raises(EngineHealthStoreError, match='invalid_engine_account_mapping'):
            EngineProviderAccountAuthority(mappings=targets)


def test_read_uses_actual_revision_and_exact_mapping_without_side_effects(authority, monkeypatch):
    adapter, service, repository, _ = authority
    before = dump(repository.db_path)
    monkeypatch.setattr(repository, 'get', lambda *_, **__: pytest.fail('read opened provider writer'))
    monkeypatch.setattr(repository, '_expire', lambda *_, **__: pytest.fail('read expired account state'))
    monkeypatch.setattr(repository, '_connect', lambda: pytest.fail('read opened provider writer'))
    binding = ready(adapter)
    assert type(binding) is EngineAccountBinding
    assert (binding.owner_id, binding.node_id, binding.family, binding.account_ref, binding.revision) == (
        OWNER, NODE, 'agy', ACCOUNT, '7')
    assert len(binding.binding_digest) == 64 and binding == ready(adapter)
    assert dump(repository.db_path) == before
    assert {'secret', 'authorization_url', 'login_command_id'}.isdisjoint(binding.__slots__)
    service.authorize = lambda _: False
    assert ready(adapter) is None


def test_read_connections_are_mode_ro_query_only_and_metadata_only(authority, monkeypatch):
    adapter, _, _, _ = authority
    original = sqlite3.connect
    seen = []

    def connect(path, *args, **kwargs):
        assert kwargs.get('uri') is True and str(path).endswith('?mode=ro')
        connection = original(path, *args, **kwargs)

        def authorizer(action, table, column, _db, _trigger):
            if action == sqlite3.SQLITE_READ:
                assert table in {'supervisor_meta', 'provider_accounts'}
                assert column not in {'authorization_url', 'login_command_id', 'last_error', 'secret'}
            return sqlite3.SQLITE_OK

        connection.set_authorizer(authorizer)
        connection.set_trace_callback(seen.append)
        return connection

    monkeypatch.setattr(sqlite3, 'connect', connect)
    assert ready(adapter).revision == '7'
    assert sum(sql == 'PRAGMA query_only=ON' for sql in seen) == 2
    assert all(not sql.startswith(('INSERT', 'UPDATE', 'DELETE', 'BEGIN IMMEDIATE')) for sql in seen)


@pytest.mark.parametrize('owner,node,family,account', [
    ('other-owner', NODE, 'agy', ACCOUNT), (OWNER, MACHINE, 'agy', ACCOUNT),
    (OWNER, NODE, 'codex', ACCOUNT), (OWNER, NODE, 'agy', 'pa_' + 'b' * 32),
    (OWNER, NODE, 'agy', 'report-alias'),
])
def test_unmapped_identity_never_reaches_directory(authority, monkeypatch, owner, node, family, account):
    adapter, service, _, _ = authority
    monkeypatch.setattr(service, 'assert_ready_readonly', lambda *_, **__: pytest.fail('unmapped account was queried'))
    assert adapter.read_ready(owner, node, family, account) is None


def test_no_service_or_authorizer_cannot_grant_readiness(authority):
    assert ready(EngineProviderAccountAuthority(mappings=(mapping(),))) is None
    adapter, service, _, _ = authority
    service.authorize = None
    assert ready(adapter) is None


@pytest.mark.parametrize('snapshot', [None, {'reachable': False},
    {'agents': {'agy': {'installed': True}}},
    {'agents': {'agy': {'installed': True, 'provider_accounts': {'schema_version': True}}}},
])
def test_missing_or_unsupported_observation_never_becomes_ready(authority, snapshot):
    adapter, _, _, observations = authority
    observations.read_current = lambda _: snapshot
    assert ready(adapter) is None


@pytest.mark.parametrize('column,value', [('enabled', 0), ('state', 'signed_out'),
    ('state', 'disabled'), ('state', 'starting')])
def test_not_ready_exact_account_has_no_fallback(authority, column, value):
    adapter, _, repository, _ = authority
    with closing(repository._connect()) as connection:
        connection.execute(f'UPDATE provider_accounts SET {column}=? WHERE account_id=?', (value, ACCOUNT))
        connection.execute("INSERT INTO provider_accounts VALUES(?,?,?,?,?,7,'ready',1,NULL,NULL,0,'',?,?)",
            ('pa_' + 'b' * 32, OWNER, MACHINE, 'Alternative', 'agy', NOW, NOW))
    assert ready(adapter) is None


def test_revision_change_is_real_digest_change_and_old_binding_fails(authority):
    adapter, _, repository, _ = authority
    before = ready(adapter)
    with closing(repository._connect()) as connection:
        connection.execute('UPDATE provider_accounts SET revision=8 WHERE account_id=?', (ACCOUNT,))
    after = ready(adapter)
    assert after.revision == '8' and after.binding_digest != before.binding_digest
    with pytest.raises(EngineHealthStoreError, match='engine_account_changed'), adapter.admission(before):
        pytest.fail('stale account revision admitted')


def test_admission_holds_original_commands_writer_and_returns_live_proof(authority):
    adapter, _, repository, _ = authority
    binding = ready(adapter)
    with adapter.admission(binding) as current:
        assert current() == binding
        with closing(sqlite3.connect(repository.db_path, timeout=0, isolation_level=None)) as other, \
                pytest.raises(sqlite3.OperationalError, match='locked'):
            other.execute('BEGIN IMMEDIATE')
    assert current() is None
    with closing(repository._connect()) as connection:
        connection.execute('BEGIN IMMEDIATE')
        connection.execute('ROLLBACK')


@pytest.mark.parametrize('changes', [{'binding_digest': 'f' * 64}, {'owner_id': 'other-owner'},
    {'node_id': MACHINE}, {'family': 'codex'}, {'account_ref': 'pa_' + 'b' * 32}])
def test_admission_rejects_foreign_or_fabricated_binding(authority, changes):
    adapter, _, _, _ = authority
    with pytest.raises(EngineHealthStoreError, match='engine_account_changed'), \
            adapter.admission(replace(ready(adapter), **changes)):
        pytest.fail('foreign authority proof admitted')


def test_admission_rechecks_authorization_and_support(authority):
    adapter, service, _, observations = authority
    binding = ready(adapter)
    service.authorize = lambda _: False
    with pytest.raises(EngineHealthStoreError, match='engine_account_changed'), adapter.admission(binding):
        pytest.fail('revoked owner admitted')
    service.authorize = lambda _: True
    with adapter.admission(binding) as current:
        service.authorize = lambda _: False
        assert current() is None
        service.authorize = lambda _: True
        observations.read_current = lambda _: None
        assert current() is None


@pytest.mark.parametrize('error', [RuntimeError('downstream'), ValueError('downstream'),
    sqlite3.OperationalError('downstream'), ApplicationError('downstream'),
    ProviderAccountStoreError('downstream'), KeyboardInterrupt()])
def test_downstream_failure_is_preserved_and_fence_released(authority, error):
    adapter, _, repository, _ = authority
    with pytest.raises(type(error)) as failure, adapter.admission(ready(adapter)):
        raise error
    assert failure.value is error
    with closing(repository._connect()) as connection:
        connection.execute('BEGIN IMMEDIATE')
        connection.execute('ROLLBACK')


def test_future_provider_schema_is_bounded_and_not_repaired(authority):
    adapter, _, repository, _ = authority
    with closing(repository._connect()) as connection:
        connection.execute("UPDATE supervisor_meta SET value='9' WHERE key='provider_accounts_schema'")
    before = dump(repository.db_path)
    with pytest.raises(EngineHealthStoreError, match='engine_account_unavailable'):
        ready(adapter)
    assert dump(repository.db_path) == before


def real_routing(tmp_path, service):
    root = tmp_path / 'platform'
    root.mkdir()
    repo, _, _, fp, _, prepared, req, _ = setup_health(root, count=1)
    record(repo, fp, health(family='agy', account_ref=ACCOUNT))
    accounts = EngineProviderAccountAuthority(service, mappings=(mapping(node_id='node-a'),))
    return EngineHealthRoutingAdapter(repo, accounts=accounts), prepared[0], req


def admit(adapter, prepared, req):
    claim, revision = prepared
    return adapter.admit(claim, step_key='develop', generation=1, expected_revision=revision,
        requirements=req, family='agy', reserve_tokens=100, reserve_requests=2, now=102)


def test_real_provider_fence_wraps_original_platform_admission_until_pin_commits(authority, tmp_path, monkeypatch):
    _, service, provider, _ = authority
    adapter, prepared, req = real_routing(tmp_path, service)
    pin = adapter.repository._pin
    calls = []

    def verify_provider_fence(connection, *args, **kwargs):
        assert connection.in_transaction
        with closing(sqlite3.connect(provider.db_path, timeout=0, isolation_level=None)) as competitor, \
                pytest.raises(sqlite3.OperationalError, match='locked'):
            competitor.execute('BEGIN IMMEDIATE')
        calls.append(True)
        return pin(connection, *args, **kwargs)

    monkeypatch.setattr(adapter.repository, '_pin', verify_provider_fence)
    outcome = admit(adapter, prepared, req)
    assert outcome.intent is not None and calls == [True]
    with sqlite3.connect(adapter.repository.db_path) as connection:
        for table in ('workflow_dispatches', 'workflow_budget_reservations', 'capability_reservations',
                'capability_step_bindings', 'engine_health_step_bindings'):
            assert connection.execute('SELECT count(*) FROM ' + table).fetchone()[0] == 1
    with closing(provider._connect()) as connection:
        connection.execute('BEGIN IMMEDIATE')
        connection.execute('UPDATE provider_accounts SET enabled=0,revision=8 WHERE account_id=?', (ACCOUNT,))
        connection.execute('COMMIT')
    assert admit(adapter, prepared, req) == outcome


def test_real_provider_revocation_during_pin_rolls_back_every_original_admission_write(authority, tmp_path, monkeypatch):
    _, service, _, _ = authority
    adapter, prepared, req = real_routing(tmp_path, service)
    pin = adapter.repository._pin

    def revoke(connection, *args, **kwargs):
        pin(connection, *args, **kwargs)
        service.authorize = lambda _: False

    monkeypatch.setattr(adapter.repository, '_pin', revoke)
    with pytest.raises(EngineHealthStoreError, match='engine_account_changed'):
        admit(adapter, prepared, req)
    with sqlite3.connect(adapter.repository.db_path) as connection:
        for table in ('workflow_dispatches', 'workflow_budget_reservations', 'capability_reservations',
                'capability_step_bindings', 'engine_health_step_bindings'):
            assert connection.execute('SELECT count(*) FROM ' + table).fetchone()[0] == 0


def test_admission_requires_no_second_provider_writer_inside_original_platform_writer(authority, tmp_path, monkeypatch):
    _, service, provider, _ = authority
    adapter, prepared, req = real_routing(tmp_path, service)
    original = provider._connect
    calls = []

    def single_writer():
        calls.append(True)
        assert len(calls) == 1
        return original()

    monkeypatch.setattr(provider, '_connect', single_writer)
    assert admit(adapter, prepared, req).intent is not None
    assert calls == [True]
