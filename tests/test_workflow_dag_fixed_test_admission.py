"""Characterize the current same-writer schema-2 admission boundary.

The fixture prepares a real source through the original coordinator and Node
receipt path, then demonstrates that the existing v1 capability admission
still rejects a DAG claim before writing any execution footprint. A future
dedicated schema-2 admission test must replace this negative characterization
only after it consumes the original writer and validates the full association
closure; pure candidates and observations are not an admission substitute.
"""
from __future__ import annotations

import pytest

from fleet_core.capability import CapabilityStoreError, SelectionRequirements
from fleet_core.workflow.contract_types import CapabilityRequirement, CatalogRef
from hub.infrastructure.capability_repository import CapabilityRepository
from test_workflow_dag_fixed_test_integration import (
    ADAPTER,
    CAPABILITY,
    NODE,
    OWNER,
    STEP,
    WORKFLOW,
    WORKSPACE,
    _original_slice,
)


def _facts(value):
    with value.workflows.transaction(write=False) as connection:
        run = tuple(connection.execute(
            "SELECT revision,event_sequence,execution_state FROM workflow_runs "
            "WHERE owner_id=? AND workflow_id=?", (OWNER, WORKFLOW)).fetchone())
        steps = tuple(tuple(row) for row in connection.execute(
            "SELECT step_key,generation,state,resolved_digest,active_deadline,wait_deadline "
            "FROM workflow_steps WHERE owner_id=? AND workflow_id=? ORDER BY step_key,generation",
            (OWNER, WORKFLOW)).fetchall())
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        names = (
            "workflow_dispatches", "workflow_budget_reservations", "workflow_dag_root_reservations",
            "workflow_dag_writer_leases", "capability_reservations", "capability_step_bindings",
            "platform_commands", "workflow_fixed_test_contexts",
        )
        footprint = []
        for name in names:
            if name not in tables:
                footprint.append((name, None))
                continue
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({name})").fetchall()}
            if {"owner_id", "workflow_id"}.issubset(columns):
                count = connection.execute(
                    f"SELECT count(*) FROM {name} WHERE owner_id=? AND workflow_id=?",
                    (OWNER, WORKFLOW)).fetchone()[0]
            elif name == "platform_commands" and {"owner_id", "action"}.issubset(columns):
                count = connection.execute(
                    "SELECT count(*) FROM platform_commands WHERE owner_id=? AND action=?",
                    (OWNER, "tool.workflow.test")).fetchone()[0]
            else:
                raise AssertionError(f"no bounded workflow scope query for {name}")
            footprint.append((name, count))
        footprint = tuple(footprint)
        return run, steps, footprint


def test_current_v1_capability_admission_refuses_ready_dag_without_writes(tmp_path):
    value = _original_slice(tmp_path)
    value.tick()
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    value.tick()
    facts = value.facts()
    assert facts.steps[0].state == "ready"
    assert facts.steps[0].resolved_digest

    claim, = value.workflows.claim_due(
        OWNER, worker_id="fixed-test-admission-probe", now=1000, limit=1, lease_seconds=60)
    capabilities = CapabilityRepository(value.workflows, boot_id="fixed-test-hub-boot")
    capabilities.init()
    requirements = SelectionRequirements(
        owner_id=OWNER,
        workspace_id=WORKSPACE,
        template=CatalogRef("fixed-test-integration", 1),
        owner_role="operator",
        adapter_id=ADAPTER.id,
        capabilities=(CapabilityRequirement(CAPABILITY.id, (1,)),),
        input_digest=facts.steps[0].resolved_digest,
        operating_systems=("linux",),
        architectures=("x86_64",),
        software=(("python", "3.10.21"),),
        input_aliases=("source",),
        residency_aliases=("private",),
        max_active_seconds=30,
    )
    before = _facts(value)

    with pytest.raises(CapabilityStoreError, match="workflow_schema_unsupported"):
        capabilities.admit(
            claim,
            step_key=STEP,
            generation=1,
            expected_revision=facts.scope.workflow_revision,
            requirements=requirements,
            reserve_tokens=0,
            reserve_requests=0,
            now=1000,
        )

    assert _facts(value) == before
