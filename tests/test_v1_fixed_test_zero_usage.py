"""Provider admission denial is not zero settlement or sandbox-stop evidence."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from test_platform_usage import CountingProvider, NoopBroker
from test_remote_workflow_test_execution import RemoteExecutionFixture
from test_workflow_budget import running
from test_workflow_repository import OWNER
from test_workflow_test_execution import ExecutionFixture

from hub.domain.workflow_contract import parse_resolved
from hub.domain.workflow_identity import dispatch_token
from hub.infrastructure.usage_repository import UsageLimitExceeded, UsageRepository
from hub.infrastructure.workflow_budget import WorkflowBudgetRepository
from hub.platform.providers.base import ModelResponse
from hub.platform.runtime.native import NativeAssistantRuntime


@pytest.fixture(params=[ExecutionFixture, RemoteExecutionFixture], ids=["local", "remote"])
def fixed(request: pytest.FixtureRequest, tmp_path: Path) -> ExecutionFixture:
    return request.param(tmp_path.resolve())


def usage_for(fixture: ExecutionFixture) -> UsageRepository:
    usage = UsageRepository(fixture.repository.db_path, enforce_limits=False)
    usage.init()
    return usage


def facts(fixture: ExecutionFixture) -> tuple[list[tuple], list[tuple], list[tuple], list[tuple]]:
    with fixture.repository.transaction(write=False) as connection:
        return tuple([tuple(row) for row in connection.execute(sql)] for sql in (
            "SELECT * FROM platform_usage_events ORDER BY reservation_id",
            "SELECT * FROM platform_usage_reservations ORDER BY reservation_id",
            "SELECT * FROM workflow_budget_reservations ORDER BY step_key,generation",
            "SELECT * FROM capability_reservations ORDER BY step_key,generation",
        ))


def deny(usage: UsageRepository, run_id: str, *, owner: str = OWNER) -> None:
    with pytest.raises(UsageLimitExceeded) as error:
        usage.admit(owner, "model", run_id, 1, 1, now=110, estimated_tokens=1)
    assert error.value.dimension == "usage"


def test_original_fixed_test_run_denies_provider_without_mutating_authorities(fixed: ExecutionFixture) -> None:
    observation = fixed.dispatch()
    usage = usage_for(fixed)
    before = facts(fixed)
    deny(usage, observation.binding.run_id)
    assert facts(fixed) == before


@pytest.mark.parametrize("settled", [False, True], ids=["pending", "event"])
def test_legacy_provider_row_cannot_bypass_fixed_test_denial(fixed: ExecutionFixture, settled: bool) -> None:
    usage = usage_for(fixed)
    run_id = "wf-run-" + dispatch_token(OWNER, "workflow-a", "test", 1)
    # Seed the pre-existing Usage row through its real writer before the Run
    # exists, representing historical ledger state, not a provider invocation.
    pending = usage.admit(OWNER, "model", run_id, 1, 1, now=109, estimated_tokens=1)
    if settled:
        usage.settle(pending, {"input_tokens": 1, "output_tokens": 1}, "succeeded", now=109)
    assert fixed.dispatch().binding.run_id == run_id
    before = facts(fixed)
    deny(usage, run_id)
    assert facts(fixed) == before


@pytest.mark.parametrize("mutation", [
    "recipe_bool", "provider_config", "stripped_markers", "empty_config", "broken_config",
    "budget_unbound", "dispatch_unbound", "all_links_unbound", "payload", "resolved",
    "contract", "message", "missing_run", "duplicate_dispatch", "owner",
])
def test_broken_fixed_origin_fails_closed(fixed: ExecutionFixture, mutation: str) -> None:
    run_id = fixed.dispatch().binding.run_id
    usage = usage_for(fixed)
    # An isolated fixture database deliberately models damaged persisted facts.
    # No live store or another worker's state is modified by this corruption.
    with sqlite3.connect(fixed.repository.db_path) as connection:
        raw = connection.execute("SELECT config_snapshot FROM runs WHERE run_id=?", (run_id,)).fetchone()[0]
        config = json.loads(raw)
        if mutation == "recipe_bool":
            config["workflow_test"]["revision"] = True
        elif mutation == "provider_config":
            config["provider_snapshot"] = {"provider": "unexpected"}
        elif mutation in {"stripped_markers", "all_links_unbound"}:
            config.pop("workflow_test")
            config.pop("workflow_remote_test", None)
        elif mutation == "empty_config":
            config = {}
        if mutation == "broken_config":
            raw = "{"
        else:
            raw = json.dumps(config)
        connection.execute("UPDATE runs SET config_snapshot=? WHERE run_id=?", (raw, run_id))
        if mutation in {"budget_unbound", "all_links_unbound"}:
            connection.execute("UPDATE workflow_budget_reservations SET child_request_id=NULL WHERE step_key='test'")
        if mutation in {"dispatch_unbound", "all_links_unbound"}:
            connection.execute("UPDATE workflow_dispatches SET binding_run_id=NULL WHERE step_key='test'")
        if mutation == "payload":
            connection.execute("UPDATE workflow_dispatches SET payload_hash=? WHERE step_key='test'", ("0" * 64,))
        elif mutation == "resolved":
            connection.execute("UPDATE workflow_steps SET resolved_snapshot=? WHERE step_key='test'", (b"{}",))
        elif mutation == "contract":
            connection.execute("UPDATE workflow_steps SET contract_snapshot=? WHERE step_key='test'", (b"{}",))
        elif mutation == "message":
            connection.execute("UPDATE messages SET content='altered' WHERE message_id=(SELECT trigger_message_id FROM runs WHERE run_id=?)", (run_id,))
        elif mutation == "missing_run":
            connection.execute("UPDATE runs SET run_id='removed-run' WHERE run_id=?", (run_id,))
        elif mutation == "duplicate_dispatch":
            connection.execute("UPDATE workflow_dispatches SET binding_run_id=? WHERE step_key='develop'", (run_id,))
    before = facts(fixed)
    deny(usage, run_id, owner="other@example.test" if mutation == "owner" else OWNER)
    assert facts(fixed) == before


def test_ordinary_standalone_usage_keeps_first_admission_and_replays(tmp_path: Path) -> None:
    usage = UsageRepository(tmp_path / "usage.db", enforce_limits=False)
    usage.init()
    first = usage.admit(OWNER, "model", "ordinary-run", 1, 1, now=100)
    assert usage.admit(OWNER, "model", "ordinary-run", 1, 1, now=101).reservation_id == first.reservation_id
    usage.settle(first, {"input_tokens": 1, "output_tokens": 2}, "succeeded", now=101)
    replay = usage.admit(OWNER, "model", "ordinary-run", 1, 1, now=102)
    assert replay.reservation_id == first.reservation_id and replay.already_settled


def test_non_test_workflow_usage_keeps_original_budget_and_replays(tmp_path: Path) -> None:
    setup, usage, _ = running(tmp_path)
    first = usage.admit(OWNER, "model", setup.run_id(), 1, 1, now=setup.clock())
    assert usage.admit(OWNER, "model", setup.run_id(), 1, 1, now=setup.clock()).reservation_id == first.reservation_id
    usage.settle(first, {"input_tokens": 1, "output_tokens": 2}, "succeeded", now=setup.clock())
    replay = usage.admit(OWNER, "model", setup.run_id(), 1, 1, now=setup.clock())
    assert replay.reservation_id == first.reservation_id and replay.already_settled


@pytest.mark.parametrize("marker", ["workflow_test", "workflow_remote_test"])
@pytest.mark.parametrize("legacy", ["fresh", "pending", "settled"])
def test_fixed_marker_denies_even_when_attached_to_an_ordinary_workflow(
    tmp_path: Path, marker: str, legacy: str,
) -> None:
    setup, usage, _ = running(tmp_path)
    run_id = setup.run_id()
    if legacy != "fresh":
        reservation = usage.admit(OWNER, "model", run_id, 1, 1, now=setup.clock())
        if legacy == "settled":
            usage.settle(reservation, {"input_tokens": 1, "output_tokens": 2},
                         "succeeded", now=setup.clock())
    with setup.repository.transaction() as connection:
        raw = connection.execute(
            "SELECT config_snapshot FROM runs WHERE run_id=?", (run_id,),
        ).fetchone()[0]
        config = json.loads(raw)
        # A malformed marker is evidence to deny provider admission, never a
        # proof that this otherwise ordinary Run is a valid fixed-test target.
        config[marker] = {"revision": True}
        connection.execute("UPDATE runs SET config_snapshot=? WHERE run_id=?",
                           (json.dumps(config), run_id))
    before = facts(setup)

    deny(usage, run_id)

    assert facts(setup) == before


def test_stripped_markers_cannot_hide_changed_static_test_contract(fixed: ExecutionFixture) -> None:
    run_id = fixed.dispatch().binding.run_id
    usage = usage_for(fixed)
    with sqlite3.connect(fixed.repository.db_path) as connection:
        row = connection.execute("SELECT contract_snapshot,resolved_snapshot FROM workflow_steps WHERE step_key='test'").fetchone()
        contract, resolved = json.loads(row[0]), json.loads(row[1])
        contract["objective"] = resolved["contract"]["objective"] = "Changed static test objective"
        parsed = parse_resolved(json.dumps(resolved).encode())
        config = json.loads(connection.execute("SELECT config_snapshot FROM runs WHERE run_id=?", (run_id,)).fetchone()[0])
        config.pop("workflow_test")
        config.pop("workflow_remote_test", None)
        config["workflow_dispatch"]["payload_hash"] = parsed.digest
        connection.execute("UPDATE runs SET config_snapshot=? WHERE run_id=?", (json.dumps(config), run_id))
        connection.execute("UPDATE workflow_steps SET contract_snapshot=?,resolved_snapshot=?,resolved_digest=? WHERE step_key='test'",
            (json.dumps(contract).encode(), parsed.snapshot, parsed.digest))
        connection.execute("UPDATE workflow_dispatches SET payload_hash=? WHERE step_key='test'", (parsed.digest,))
    before = facts(fixed)
    deny(usage, run_id)
    assert facts(fixed) == before


def test_runtime_consumes_fixed_test_denial_before_provider(fixed: ExecutionFixture) -> None:
    run_id = fixed.dispatch().binding.run_id
    usage = usage_for(fixed)
    provider = CountingProvider([ModelResponse(kind="final", text="must not execute")])
    result = NativeAssistantRuntime(provider, NoopBroker(), usage_meter=usage, model_key="model", clock=fixed.clock).run(
        run_id=run_id, owner_id=OWNER, epoch=1, messages=[], tools=[])
    assert result.state == "failed"
    assert provider.calls == 0
    assert usage.get_run_usage(OWNER, run_id)["provider_requests"] == 0


def test_fixed_worker_still_publishes_once_without_promoting_unknown_usage(fixed: ExecutionFixture) -> None:
    observation = fixed.dispatch()
    usage = usage_for(fixed)
    deny(usage, observation.binding.run_id)
    assert fixed.worker().run_once(OWNER)["state"] == "succeeded"
    assert fixed.worker().run_once(OWNER) is None
    assert set(fixed.outputs()) == {"test_report", "junit"}
    observed = asyncio.run(fixed.executor.inspect(observation.binding))
    record = fixed.repository.get_dispatch(OWNER, "workflow-a", "test", 1)
    fixed.repository.apply_observation(fixed.claim, record, observed, now=fixed.now)
    WorkflowBudgetRepository(fixed.repository).project_due(now=fixed.now)
    with fixed.repository.transaction(write=False) as connection:
        row = connection.execute("SELECT settlement,charged_tokens,charged_requests FROM workflow_budget_reservations WHERE step_key='test'").fetchone()
    assert tuple(row) == ("unknown", None, None)
    assert usage.get_run_usage(OWNER, observation.binding.run_id)["provider_requests"] == 0
