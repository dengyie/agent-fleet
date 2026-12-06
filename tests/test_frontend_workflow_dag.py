"""Strict browser contracts for original, read-only DAG operator responses."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from hub.application.workflow_templates import (
    RegisteredWorkflowTemplate,
    WorkflowTemplateCatalog,
)
from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.domain.workflow_identity import canonical_digest
from tests.test_workflow_browser import _browser_acceptance
from tests.test_workflow_dag import definition as dag_definition
from tests.test_workflow_dag import step as dag_step
from tests.test_workflow_dag_operator import dag_http
from tests.test_workflow_repository import OWNER, WORKSPACE

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def dag_payload(count=9):
    summary = {
        "workflow_id": "dag-a", "workspace_id": "workspace-a", "template_id": "review-fan",
        "template_revision": 1, "execution_state": "running", "validation_state": "not_requested",
        "acceptance_state": "pending", "revision": 1, "reason_code": None,
        "created_at": "1970-01-01T00:01:40.000Z", "updated_at": "1970-01-01T00:01:40.000Z",
        "workflow_definition_version": 2, "execution_supported": False, "operations_supported": False,
        "support_reason_code": "dag_dispatch_unsupported",
    }
    steps = [{
        "step_key": f"n{i:02}", "generation": 1, "kind": "fixed_tool", "position": i,
        "requires": [] if i == 0 else [f"n{i - 1:02}"], "isolation_mode": "read_only",
        "execution_state": "pending", "validation_state": "not_requested", "subject_digest": None,
        "reason_code": None, "outputs": [], "evidence": [],
    } for i in range(count)]
    return {"ok": True, "workflow": {**summary,
        "delivery_state": "unavailable", "delivery_digest": None, "steps": steps,
        "budget": [{"step_key": s["step_key"], "generation_count": 0, "reserved_tokens": None,
                    "reserved_requests": None, "charged_tokens": None, "charged_requests": None,
                    "settlement": "unavailable", "cost": None, "cost_state": "unknown"} for s in steps],
        "root_budget": None, "cancel_requested": False, "pause_requested": False,
        "admission_mode": "open", "max_parallel": 2, "failure_policy": "fail_fast", "event_sequence": 1,
        "ready_steps": ["n00"], "active_steps": [], "required_outputs_ready": True,
        "all_steps_succeeded": False,
    }}


def run_node(payload, script):
    if NODE is None:
        pytest.skip("node unavailable")
    result = subprocess.run([NODE, "--input-type=module", "-e",
        "import assert from 'node:assert/strict';\n"
        "const c = await import(process.env.CONTRACTS_URL);\n"
        "const data = JSON.parse(process.env.WORKFLOW_PAYLOAD);\n" + script],
        env={**os.environ, "CONTRACTS_URL": (ROOT / "frontend/assets/api/contracts.js").as_uri(),
             "WORKFLOW_PAYLOAD": json.dumps(payload)}, capture_output=True, text=True, timeout=15, check=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("count", [1, 9, 32])
def test_dag_contract_preserves_complete_graph_and_null_budget(count):
    run_node(dag_payload(count), """
const parsed = c.parseWorkflowDetail(data).workflow;
assert.deepEqual(parsed, data.workflow);
assert.equal(parsed.delivery_digest, null);
assert.ok(parsed.budget.every(row => row.charged_tokens === null));
const fields = ['workflow_id','workspace_id','template_id','template_revision','execution_state',
 'validation_state','acceptance_state','revision','reason_code','created_at','updated_at',
 'workflow_definition_version','execution_supported','operations_supported','support_reason_code'];
const summary = Object.fromEntries(fields.map(key => [key, parsed[key]]));
const v1 = Object.fromEntries(fields.slice(0, 11).map(key => [key, parsed[key]]));
v1.workflow_id = 'linear-a';
assert.deepEqual(c.parseWorkflowPage({ok: true, workflows: [summary, v1], next_cursor: null}).workflows, [summary, v1]);
""")


def test_dag_contract_rejects_authority_and_graph_corruption():
    run_node(dag_payload(), """
for (const mutate of [
 d => { d.workflow_definition_version = 3; },
 d => { delete d.workflow_definition_version; },
 d => { d.execution_supported = true; },
 d => { d.operations_supported = 0; },
 d => { d.support_reason_code = 'ready'; },
 d => { d.delivery_digest = 'a'.repeat(64); },
 d => { d.delivery_state = 'delivered'; },
 d => { d.steps.push(structuredClone(d.steps[0])); },
 d => { d.steps[0].position = true; },
 d => { d.steps[0].position = 1; },
 d => { d.steps[0].requires = ['n01']; },
 d => { d.steps[1].requires = ['n00', 'n00']; },
 d => { d.steps[0].isolation_mode = 'sandbox'; },
 d => { d.steps[0].owner_id = 'private'; },
 d => { d.ready_steps = ['absent']; },
 d => { d.active_steps = ['n00']; },
 d => { d.budget.pop(); },
 d => { d.budget[0].generation_count = 1025; },
 d => { d.budget[0].reserved_tokens = 0; },
 d => { d.budget[0].cost_state = 'known'; },
 d => { d.root_budget = {}; },
 d => { d.max_parallel = 5; },
 d => { d.event_sequence = Number.MAX_SAFE_INTEGER + 1; },
 d => { d.all_steps_succeeded = true; },
]) {
 const changed = structuredClone(data); mutate(changed.workflow);
 assert.throws(() => c.parseWorkflowDetail(changed), c.ContractError);
}
""")


def test_dag_contract_preserves_historical_unknown_and_code_publication_identity():
    payload = dag_payload()
    payload["workflow"]["budget"][0].update(generation_count=2, reserved_tokens="9007199254740992",
        reserved_requests=3, charged_requests=1, settlement="unknown")
    payload["workflow"]["steps"][0]["outputs"] = [{"output_key": "source", "kind": "code_publication",
        "artifact_id": "publication-envelope", "sha256": "a" * 64, "size": 127}]
    payload["workflow"]["root_budget"] = {"max_tokens": 100, "max_requests": 10,
        "charged_tokens": 0, "charged_requests": 0, "settlement": "unknown"}
    run_node(payload, """
assert.deepEqual(c.parseWorkflowDetail(data).workflow, data.workflow);
const invalid = structuredClone(data);
invalid.workflow.steps[0].outputs[0].kind = 'code_revision';
assert.throws(() => c.parseWorkflowDetail(invalid), c.ContractError);
invalid.workflow.steps[0].outputs[0].kind = 'code_publication';
invalid.workflow.steps[0].outputs[0].source_bundle = {};
assert.throws(() => c.parseWorkflowDetail(invalid), c.ContractError);
""")


def test_dag_events_allow_32_generation_tuples_only_with_explicit_version():
    run_node(dag_payload(), """
const event = {sequence: 1, kind: 'dag.status', created_at: data.workflow.created_at,
 payload: {generations: Array.from({length: 32}, (_, i) => ['n' + i, 1])}};
const page = {ok: true, events: [event], next_cursor: 1};
assert.throws(() => c.parseWorkflowEvents(page), c.ContractError);
assert.deepEqual(c.parseWorkflowEvents(page, 2), page);
for (const version of [true, '2', 0, 3]) assert.throws(() => c.parseWorkflowEvents(page, version), c.ContractError);
page.events[0].payload.generations.push(['n32', 1]);
assert.throws(() => c.parseWorkflowEvents(page, 2), c.ContractError);
""")


def test_dag_read_only_operator_in_real_chrome(tmp_path):
    if not os.environ.get("FLEET_PLAYWRIGHT_MODULE"):
        pytest.skip("Set FLEET_PLAYWRIGHT_MODULE to run installed Chrome acceptance")
    graph = dag_definition([dag_step('n00'), *(
        dag_step(f'n{index:02}', (f'n{index - 1:02}',)) for index in range(1, 32)
    )])
    _, _, setup, _, repository, run = dag_http(tmp_path, count=32, reader=19, graph=graph)
    from tests.test_workflow_dag_operator import reserve

    with repository.transaction() as connection:
        reserve(connection, run, 1, settlement='unknown', tokens=None, requests=None)
        connection.execute('INSERT INTO workflow_dag_root_reservations VALUES(?,?,?,?,?,?,?,?)',
            (OWNER, WORKSPACE, run.workflow_id, 1000, 100, 12, 3, 'unknown'))
    config = FleetConfig.from_root(tmp_path, frontend_dir=ROOT / "frontend", dev_operator=OWNER,
        platform_enabled=True, platform_workflows_enabled=True, platform_db=repository.db_path)
    catalog = WorkflowTemplateCatalog((RegisteredWorkflowTemplate(OWNER, WORKSPACE, setup.definition),))
    browser_app = create_app(config, repositories={"workflow_templates": catalog, "workflow_clock": setup.clock})
    platform = browser_app.extensions["fleet"]["platform_repository"]
    platform.upsert_model(OWNER, {"profile_id": "fixture", "provider": "deterministic", "model": "Workflow fixture"})
    platform.update_defaults(OWNER, {"model_profile_id": "fixture", "workspace_id": WORKSPACE}, 0)
    _browser_acceptance(browser_app, "workflow_dag_browser.cjs", str(run.workflow_id), canonical_digest({"operator": OWNER}))
