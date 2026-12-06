"""Health admission uses original authority, account fences and one writer."""
import multiprocessing
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from threading import RLock

import pytest

from hub.application.engine_health_routing import EngineHealthRoutingAdapter
from hub.infrastructure.engine_health_repository import EngineHealthStoreError
from tests.test_engine_health_repository import health, record, setup_health


class FixtureAccounts:
    """A fixture authority only; it does not represent a real provider account."""
    def __init__(self, binding):
        self.binding = binding
        self.ready = True
        self.lock = RLock()
        self.checks = 0

    def read_ready(self, owner, node, family, account_ref):
        binding = self.binding
        if self.ready and (binding.owner_id, binding.node_id, binding.family, binding.account_ref) == (owner, node, family, account_ref):
            return binding
        return None

    @contextmanager
    def admission(self, binding):
        with self.lock:
            def current():
                self.checks += 1
                return self.read_ready(binding.owner_id, binding.node_id, binding.family, binding.account_ref)
            yield current


def routing(tmp_path, *, slots=3, count=2, active_slots=0):
    repo, platform, policy, fp, _credential, prepared, req, binding = setup_health(tmp_path, slots=slots, count=count)
    record(repo, fp, health(capacity=slots, active_slots=active_slots))
    accounts = FixtureAccounts(binding)
    adapter = EngineHealthRoutingAdapter(repo, accounts=accounts)
    return adapter, accounts, platform, policy, fp, prepared, req


def admit(adapter, prepared, req, **changes):
    claim, revision = prepared
    return adapter.admit(claim, step_key='develop', generation=1, expected_revision=revision,
        requirements=req, family='codex', reserve_tokens=100, reserve_requests=2, now=102, **changes)


def test_routing_reserves_original_slot_budget_dispatch_and_health_pin_once(tmp_path):
    adapter, accounts, _, _, _, prepared, req = routing(tmp_path)
    proposed = adapter.explain(req, 'codex', now=102).selected
    assert proposed.health.node_id == 'node-a' and proposed.account == accounts.binding
    first = admit(adapter, prepared[0], req, expected_proposal=proposed)
    assert first.intent.target_key == 'node-a' and accounts.checks >= 2
    assert admit(adapter, prepared[0], req) == first
    with sqlite3.connect(adapter.repository.db_path) as conn:
        for table in ('workflow_dispatches', 'workflow_budget_reservations', 'capability_reservations',
                      'capability_step_bindings', 'engine_health_step_bindings'):
            assert conn.execute('SELECT count(*) FROM ' + table).fetchone() == (1,)


def test_unproven_node_active_and_unreported_reservations_are_added_not_maxed(tmp_path):
    adapter, _, _, _, _, prepared, req = routing(tmp_path, slots=2, active_slots=1)
    assert admit(adapter, prepared[0], req).intent is not None
    second = admit(adapter, prepared[1], req)
    assert second.intent is None
    assert second.selection.exclusions[0].reason_code == 'engine_capacity_exhausted'
    with sqlite3.connect(adapter.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM capability_reservations').fetchone() == (1,)


@pytest.mark.parametrize('change', ['policy', 'report', 'account', 'credential'])
def test_published_proposal_cannot_reserve_after_any_authority_revision_changes(tmp_path, change):
    adapter, accounts, platform, policy, fp, prepared, req = routing(tmp_path)
    proposal = adapter.explain(req, 'codex', now=102).selected
    if change == 'policy':
        adapter.repository.capabilities.register_node(replace(policy, priority=-1), now=101)
    elif change == 'report':
        record(adapter.repository, fp, health(stamp=101, quota_state='warning'), now=101)
    elif change == 'account':
        accounts.binding = replace(accounts.binding, revision='2', binding_digest='c' * 64)
    else:
        platform.provision_node_credential(policy.owner_id, policy.node_id, secret='x' * 32)
    with pytest.raises(EngineHealthStoreError, match='engine_health_proposal_changed'):
        admit(adapter, prepared[0], req, expected_proposal=proposal)
    with sqlite3.connect(adapter.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM workflow_dispatches').fetchone() == (0,)


def test_original_authority_rejects_before_account_reader_and_health_cannot_authorize(tmp_path):
    adapter, accounts, _, policy, _, _, req = routing(tmp_path)
    adapter.repository.capabilities.register_node(replace(policy, residency_aliases=()), now=101)
    accounts.read_ready = lambda *_: pytest.fail('forbidden candidate reached account reader')
    result = adapter.explain(req, 'codex', now=102)
    assert result.selected is None
    assert result.health.exclusions[0].reason_code == 'residency_forbidden'


def test_account_revocation_inside_original_writer_rolls_back_all_writes(tmp_path, monkeypatch):
    adapter, accounts, _, _, _, prepared, req = routing(tmp_path)
    original = adapter.repository._pin

    def revoke(*args, **kwargs):
        original(*args, **kwargs)
        accounts.ready = False

    monkeypatch.setattr(adapter.repository, '_pin', revoke)
    with pytest.raises(EngineHealthStoreError, match='engine_account_changed'):
        admit(adapter, prepared[0], req)
    with sqlite3.connect(adapter.repository.db_path) as conn:
        for table in ('workflow_dispatches', 'workflow_budget_reservations', 'capability_reservations',
                      'capability_step_bindings', 'engine_health_step_bindings'):
            assert conn.execute('SELECT count(*) FROM ' + table).fetchone() == (0,)
        assert conn.execute('SELECT state FROM workflow_steps WHERE workflow_id=?',
                            (prepared[0][0].workflow_id,)).fetchone() == ('ready',)


def test_health_pin_failure_rolls_back_original_admission_and_events(tmp_path, monkeypatch):
    adapter, _, _, _, _, prepared, req = routing(tmp_path)
    before = adapter.repository.capabilities.workflows.events(req.owner_id, prepared[0][0].workflow_id)
    monkeypatch.setattr(adapter.repository, '_pin', lambda *_: (_ for _ in ()).throw(RuntimeError('pin failed')))
    with pytest.raises(RuntimeError, match='pin failed'):
        admit(adapter, prepared[0], req)
    assert adapter.repository.capabilities.workflows.events(req.owner_id, prepared[0][0].workflow_id) == before
    with sqlite3.connect(adapter.repository.db_path) as conn:
        for table in ('workflow_dispatches', 'workflow_budget_reservations', 'capability_reservations',
                      'capability_step_bindings', 'engine_health_step_bindings'):
            assert conn.execute('SELECT count(*) FROM ' + table).fetchone() == (0,)


def test_dispatched_unknown_recovers_original_intent_without_reselecting_or_rebinding(tmp_path, monkeypatch):
    adapter, _, _, _, _, prepared, req = routing(tmp_path)
    first = admit(adapter, prepared[0], req)
    with sqlite3.connect(adapter.repository.db_path) as conn:
        conn.execute("UPDATE workflow_dispatches SET stage='unknown'")
        conn.execute("UPDATE workflow_steps SET state='unknown'")
    monkeypatch.setattr(adapter.accounts, 'read_ready', lambda *_: pytest.fail('replay selected account'))
    assert admit(adapter, prepared[0], req) == first


def test_explanation_is_readonly_and_absent_accounts_never_grant_admission(tmp_path, monkeypatch):
    adapter, _, _, _, _, _prepared, req = routing(tmp_path)
    monkeypatch.setattr(adapter.repository.capabilities.workflows, 'transaction',
                        lambda **_: pytest.fail('explanation opened original writer port'))
    assert adapter.explain(req, 'codex', now=102).selected is not None
    missing = EngineHealthRoutingAdapter(adapter.repository)
    assert missing.explain(req, 'codex', now=102).selected is None
    assert missing.explain(req, 'codex', now=102).health.exclusions[0].reason_code == 'engine_account_not_ready'


@pytest.mark.parametrize('quota', ['blocked', 'unknown'])
def test_quota_exclusions_do_not_create_dispatch_or_reset_automatically(tmp_path, quota):
    adapter, _, _, _, fp, prepared, req = routing(tmp_path)
    record(adapter.repository, fp, health(stamp=101, quota_state=quota, reset_at='1970-01-01T00:00:01Z'), now=101)
    outcome = admit(adapter, prepared[0], req)
    assert outcome.intent is None
    assert outcome.selection.exclusions[0].reason_code == f'engine_quota_{quota}'


def test_unknown_quota_only_allows_explicit_exact_manual_acknowledgement(tmp_path):
    adapter, _, _, _, fp, prepared, req = routing(tmp_path)
    record(adapter.repository, fp, health(stamp=101, quota_state='unknown'), now=101)
    assert admit(adapter, prepared[0], req, manual_target=('node-a', 'account_a'),
                 acknowledge_unknown_quota=True).intent is not None


def test_report_change_while_acquiring_account_fence_reselects_only_before_dispatch(tmp_path):
    adapter, accounts, _, _, fp, prepared, req = routing(tmp_path)
    original = accounts.admission
    changed = []

    @contextmanager
    def refresh(binding):
        with original(binding) as current:
            if not changed:
                changed.append(True)
                record(adapter.repository, fp, health(stamp=101, quota_state='warning'), now=101)
            yield current

    accounts.admission = refresh
    outcome = admit(adapter, prepared[0], req)
    assert outcome.intent is not None
    with adapter.repository.read() as conn:
        pinned = adapter.repository.replay(conn, prepared[0][0], 'develop', 1)
    assert pinned.health.quota_state == 'warning' and pinned.health.observation_revision == '2'


def test_report_change_during_account_fence_rejects_published_expected_proposal(tmp_path):
    adapter, accounts, _, _, fp, prepared, req = routing(tmp_path)
    proposal = adapter.explain(req, 'codex', now=102).selected
    original = accounts.admission

    @contextmanager
    def refresh(binding):
        with original(binding) as current:
            record(adapter.repository, fp, health(stamp=101, quota_state='blocked'), now=101)
            yield current

    accounts.admission = refresh
    with pytest.raises(EngineHealthStoreError, match='engine_health_proposal_changed'):
        admit(adapter, prepared[0], req, expected_proposal=proposal)
    with sqlite3.connect(adapter.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM workflow_dispatches').fetchone() == (0,)


def test_original_isolated_slot_is_not_hidden_by_fresh_report(tmp_path):
    adapter, _, _, _, _, prepared, req = routing(tmp_path, slots=2, active_slots=1)
    assert admit(adapter, prepared[0], req).intent is not None
    with sqlite3.connect(adapter.repository.db_path) as conn:
        conn.execute("UPDATE capability_reservations SET state='isolated'")
    assert admit(adapter, prepared[1], req).intent is None


@pytest.mark.parametrize('change', ['boot', 'hub_boot', 'credential', 'stale'])
def test_report_provenance_is_rechecked_before_account_authority(tmp_path, change):
    adapter, accounts, platform, policy, fp, _prepared, req = routing(tmp_path)
    if change == 'boot':
        record(adapter.repository, fp, health(stamp=101, account_ref='account_b', boot_id='node_boot_b'), now=101)
    elif change == 'hub_boot':
        adapter.repository.boot_id = 'next_hub_boot'
    elif change == 'credential':
        platform.provision_node_credential(policy.owner_id, policy.node_id, secret='q' * 32)
    else:
        with sqlite3.connect(adapter.repository.db_path) as conn:
            conn.execute('UPDATE engine_health_observations SET received_s=0')
    if change in {'hub_boot', 'credential'}:
        accounts.read_ready = lambda *_: pytest.fail('stale credential reached account reader')
    result = adapter.explain(req, 'codex', now=200 if change == 'stale' else 102)
    assert result.selected is None


def test_legacy_dispatch_without_health_pin_cannot_claim_health_provenance(tmp_path):
    adapter, _, _, _, _, prepared, req = routing(tmp_path)
    claim, revision = prepared[0]
    adapter.repository.capabilities.admit(claim, step_key='develop', generation=1,
        expected_revision=revision, requirements=req, reserve_tokens=100, reserve_requests=2, now=102)
    with pytest.raises(EngineHealthStoreError, match='engine_health_binding_missing'):
        admit(adapter, prepared[0], req)


@pytest.mark.parametrize('operation', ['COMMIT', 'ROLLBACK'])
def test_callback_cannot_close_original_writer_even_if_database_error_is_caught(tmp_path, monkeypatch, operation):
    adapter, _, _, _, _, prepared, req = routing(tmp_path)
    original = adapter.repository._pin

    def close_early(conn, *args):
        original(conn, *args)
        with pytest.raises(sqlite3.DatabaseError, match='not authorized'):
            conn.execute(operation)

    monkeypatch.setattr(adapter.repository, '_pin', close_early)
    with pytest.raises(EngineHealthStoreError):
        admit(adapter, prepared[0], req)
    with sqlite3.connect(adapter.repository.db_path) as conn:
        for table in ('workflow_dispatches', 'workflow_budget_reservations', 'capability_reservations',
                      'capability_step_bindings', 'engine_health_step_bindings'):
            assert conn.execute('SELECT count(*) FROM ' + table).fetchone() == (0,)


def _compete(repository, binding, prepared, req, start, output):
    adapter = EngineHealthRoutingAdapter(repository, accounts=FixtureAccounts(binding))
    try:
        assert start.wait(10)
        outcome = admit(adapter, prepared, req)
        output.put('admitted' if outcome.intent else 'waiting')
    except BaseException as exc:  # noqa: BLE001 - report every child failure to the assertion process
        output.put(type(exc).__name__ + ':' + str(exc))


def test_two_processes_cannot_reserve_same_last_unreported_slot(tmp_path):
    adapter, accounts, _, _, _, prepared, req = routing(tmp_path, slots=2, active_slots=1)
    context = multiprocessing.get_context('spawn')
    start, output = context.Event(), context.Queue()
    children = [context.Process(target=_compete, args=(adapter.repository, accounts.binding, item, req, start, output))
                for item in prepared]
    for child in children:
        child.start()
    start.set()
    try:
        assert sorted(output.get(timeout=20) for _ in children) == ['admitted', 'waiting']
        for child in children:
            child.join(10)
            assert child.exitcode == 0
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
            child.join(10)
