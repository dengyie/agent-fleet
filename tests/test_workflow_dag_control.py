"""Schema-2 DAG generation control remains bounded and default-off."""
from __future__ import annotations

import json
import multiprocessing
from dataclasses import replace

import pytest

from hub.domain.workflow_contract_types import (
    ArtifactReference,
    CodeRevisionReference,
    NamedReference,
)
from hub.domain.workflow_control import WorkflowControlRequest
from hub.domain.workflow_execution import (
    DispatchRecord,
    ExecutionBinding,
    ExecutionObservation,
)
from hub.domain.workflow_identity import canonical_json
from hub.domain.workflow_records import CoordinatorClaim
from hub.infrastructure.workflow_control_repository import WorkflowControlRepository
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)
from tests.test_workflow_dag import diamond, parse, step
from tests.test_workflow_dag_routing import routed
from tests.test_workflow_repository import OWNER, WORKSPACE


def create(tmp_path, *, control=False, extra_root=False):
    repository, _, _ = routed(tmp_path)
    repository = WorkflowRepository(repository.db_path, dag_creation_enabled=True,
                                     dag_control_enabled=control)
    graph = diamond()
    if extra_root:
        graph["steps"].append(step("unrelated-root"))
    return repository, repository.create_dag(OWNER, WORKSPACE, "dag-control", client_token="dag-control",
                                             definition=parse(graph), now=102)


def request(run, action="retry", *, step="review-a", generation=1, token="control-token"):
    return WorkflowControlRequest(OWNER, run.workflow_id, action, run.revision, token,
                                  step, generation, "operator_revision" if action == "invalidate" else None)


def logical_state(repository, workflow_id):
    """Capture control-owned durable facts for zero-side-effect assertions."""
    tables = (
        "workflow_runs", "workflow_steps", "workflow_dispatches", "workflow_events",
        "workflow_evidence", "workflow_artifact_refs", "workflow_operations",
        "workflow_budget_reservations", "capability_reservations",
        "workflow_dag_edges", "workflow_dag_writer_leases", "workflow_dag_root_reservations",
    )
    with repository.transaction(write=False) as connection:
        return tuple((table, tuple(tuple(row) for row in connection.execute(
            f"SELECT * FROM {table} WHERE workflow_id=? ORDER BY rowid", (workflow_id,))))
            for table in tables)


def _race_dag_control(path, barrier, outcomes, expected_revision):
    repository = WorkflowRepository(path, dag_control_enabled=True)
    barrier.wait(timeout=15)
    try:
        receipt = WorkflowControlRepository(repository).control(
            WorkflowControlRequest(OWNER, "dag-control", "retry", expected_revision,
                                   f"process-control-{multiprocessing.current_process().pid}",
                                   "review-a", 1), now=103)
        outcomes.put(("receipt", receipt.revision))
    except WorkflowRepositoryError as exc:
        outcomes.put(("error", exc.code))


def test_dag_control_is_default_off_without_side_effects(tmp_path):
    repository, run = create(tmp_path)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='failed' WHERE workflow_id=? AND step_key='review-a'",
                           (run.workflow_id,))
    before = repository.get(OWNER, run.workflow_id)
    with pytest.raises(WorkflowRepositoryError, match="workflow_schema_unsupported"):
        WorkflowControlRepository(repository).control(request(run), now=103)
    assert repository.get(OWNER, run.workflow_id) == before


def test_dag_retry_changes_selected_and_real_descendants_only(tmp_path):
    repository, run = create(tmp_path, control=True)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='failed' WHERE workflow_id=? AND step_key='review-a'",
                           (run.workflow_id,))
    receipt = WorkflowControlRepository(repository).control(request(run), now=103)
    assert receipt.generations == (("review-a", 2), ("join", 2))
    with repository.transaction(write=False) as connection:
        rows = connection.execute("SELECT step_key,generation,is_current FROM workflow_steps WHERE workflow_id=? ORDER BY step_key,generation",
                                  (run.workflow_id,)).fetchall()
    assert [(row[0], row[1], row[2]) for row in rows] == [
        ("code", 1, 1), ("join", 1, 0), ("join", 2, 1),
        ("review-a", 1, 0), ("review-a", 2, 1), ("review-b", 1, 1),
    ]


def test_dag_invalidate_preserves_additional_unrelated_root(tmp_path):
    repository, run = create(tmp_path, control=True, extra_root=True)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='succeeded' WHERE workflow_id=? AND step_key='review-a'",
                           (run.workflow_id,))
    receipt = WorkflowControlRepository(repository).control(
        request(run, action="invalidate", token="invalidate-with-extra-root"), now=103)
    assert receipt.generations == (("review-a", 2), ("join", 2))
    with repository.transaction(write=False) as connection:
        rows = connection.execute("SELECT step_key,generation,is_current FROM workflow_steps WHERE workflow_id=? ORDER BY step_key,generation",
                                  (run.workflow_id,)).fetchall()
    assert [(row[0], row[1], row[2]) for row in rows if row[0] == "unrelated-root"] == [
        ("unrelated-root", 1, 1),
    ]


def test_authorized_code_input_rebind_survives_generation_event_history_and_backup(tmp_path):
    """Control stores a canonical authorized rebind; all shared readers must accept it."""
    from fleet_core.workflow.contract import parse_contract, rebind_contract
    from hub.infrastructure.platform_backup import PlatformBackupService
    from hub.infrastructure.workflow_inputs import WorkflowArtifactInputAuthorizer
    from tests.test_workflow_dag_preparation_integration import make_original_slice

    value = make_original_slice(tmp_path / "fixture", family="direct_code")
    value.workflows.dag_control_enabled = True
    workflow_id = value.fixture.claim.workflow_id
    with value.workflows.transaction(write=False) as connection:
        original_pin = connection.execute(
            "SELECT artifact_id,sha256,size FROM workflow_artifact_refs "
            "WHERE workflow_id=? AND step_key='root' AND generation=1 AND output_key='input:source'",
            (workflow_id,),
        ).fetchone()
    original_bundle = ArtifactReference(*original_pin)

    source_path = tmp_path / "revised-source.tar"
    source_bytes = b"authorized replacement source bundle"
    source_path.write_bytes(source_bytes)
    manifest = value.artifacts.put_file(OWNER, WORKSPACE, source_path)
    source_bundle = ArtifactReference(manifest["artifact_id"], manifest["sha256"], manifest["size"])
    revised = CodeRevisionReference(
        "fixture-repository", "a" * 40, "e" * 40, "c" * 40, source_bundle,
    )
    input_refs = (NamedReference("source", revised),)
    request_value = WorkflowControlRequest(
        OWNER, workflow_id, "invalidate", value.workflows.get(OWNER, workflow_id).revision,
        "authorized-code-input-rebind", "root", 1, "operator_revision", input_refs,
    )
    authorized = WorkflowArtifactInputAuthorizer(value.workflows, value.artifacts)._authorize(request_value)
    store = WorkflowControlRepository(value.workflows)

    receipt = store.control(request_value, authorized_inputs=authorized, now=value.clock() + 1)

    assert receipt.generations == (("root", 2),)
    with value.workflows.transaction(write=False) as connection:
        rows = connection.execute(
            "SELECT generation,is_current,contract_snapshot FROM workflow_steps "
            "WHERE workflow_id=? AND step_key='root' ORDER BY generation", (workflow_id,),
        ).fetchall()
        pin = connection.execute(
            "SELECT workspace_id,artifact_id,sha256,size FROM workflow_artifact_refs "
            "WHERE workflow_id=? AND step_key='root' AND generation=2 AND output_key='input:source'",
            (workflow_id,),
        ).fetchone()
    original_contract = parse_contract(bytes(rows[0]["contract_snapshot"]))
    rebound = rebind_contract(original_contract, input_refs)
    assert [(row["generation"], row["is_current"]) for row in rows] == [(1, 0), (2, 1)]
    assert bytes(rows[1]["contract_snapshot"]) == rebound.snapshot
    assert tuple(pin) == (WORKSPACE, source_bundle.artifact_id, source_bundle.sha256, source_bundle.size)

    second_request = WorkflowControlRequest(
        OWNER, workflow_id, "invalidate", value.workflows.get(OWNER, workflow_id).revision,
        "authorized-code-input-rebind-again", "root", 2, "operator_revision", input_refs,
    )
    second_authorized = WorkflowArtifactInputAuthorizer(value.workflows, value.artifacts)._authorize(second_request)
    second_receipt = store.control(second_request, authorized_inputs=second_authorized, now=value.clock() + 2)
    assert second_receipt.generations == (("root", 3),)
    history = value.workflows.dag_steps(OWNER, workflow_id, history=True, limit=32)
    assert {(item.step_key, item.generation) for item in history.steps} >= {
        ("root", 1), ("root", 2), ("root", 3),
    }
    with value.workflows.transaction(write=False) as connection:
        pins = connection.execute(
            "SELECT generation,workspace_id,artifact_id,sha256,size FROM workflow_artifact_refs "
            "WHERE workflow_id=? AND step_key='root' AND output_key='input:source' ORDER BY generation",
            (workflow_id,),
        ).fetchall()
    assert [(row[0], row[1], row[2:]) for row in pins] == [
        (1, WORKSPACE, (original_bundle.artifact_id, original_bundle.sha256, original_bundle.size)),
        (2, WORKSPACE, (source_bundle.artifact_id, source_bundle.sha256, source_bundle.size)),
        (3, WORKSPACE, (source_bundle.artifact_id, source_bundle.sha256, source_bundle.size)),
    ]

    backup_root, restore_root = tmp_path / "backup", tmp_path / "restore"
    backup_service = PlatformBackupService()
    backup_service.create_backup(value.workflows.db_path, value.artifacts.root, backup_root)
    backup_service.inspect_backup(backup_root)
    backup_service.restore_backup(backup_root, restore_root)
    assert (restore_root / "artifacts" / source_bundle.artifact_id / "content").read_bytes() == source_bytes


def test_code_input_rebind_keeps_repository_identity_guard_and_rolls_back(tmp_path):
    from hub.infrastructure.workflow_inputs import WorkflowArtifactInputAuthorizer
    from tests.test_workflow_dag_preparation_integration import make_original_slice

    value = make_original_slice(tmp_path / "fixture", family="direct_code")
    value.workflows.dag_control_enabled = True
    workflow_id = value.fixture.claim.workflow_id
    source_path = tmp_path / "revised-source.tar"
    source_path.write_bytes(b"authorized replacement source bundle")
    manifest = value.artifacts.put_file(OWNER, WORKSPACE, source_path)
    source_bundle = ArtifactReference(manifest["artifact_id"], manifest["sha256"], manifest["size"])
    # The artifact is authorized, but changing the repository identity is not a
    # permitted rebind of the declared code input slot.
    invalid = CodeRevisionReference("other-repository", "a" * 40, "e" * 40, "c" * 40, source_bundle)
    request_value = WorkflowControlRequest(
        OWNER, workflow_id, "invalidate", value.workflows.get(OWNER, workflow_id).revision,
        "invalid-code-input-rebind", "root", 1, "operator_revision",
        (NamedReference("source", invalid),),
    )
    authorized = WorkflowArtifactInputAuthorizer(value.workflows, value.artifacts)._authorize(request_value)
    before = logical_state(value.workflows, workflow_id)
    with pytest.raises(WorkflowRepositoryError, match="input_reference_conflict"):
        WorkflowControlRepository(value.workflows).control(
            request_value, authorized_inputs=authorized, now=value.clock() + 1,
        )
    assert logical_state(value.workflows, workflow_id) == before


def test_reader_rejects_direct_contract_objective_tampering(tmp_path):
    repository, run = create(tmp_path, control=True)
    with repository.transaction() as connection:
        raw = connection.execute(
            "SELECT contract_snapshot FROM workflow_steps "
            "WHERE workflow_id=? AND step_key='review-a' AND generation=1", (run.workflow_id,),
        ).fetchone()[0]
        contract = json.loads(bytes(raw))
        contract["objective"] = "tampered objective"
        connection.execute(
            "UPDATE workflow_steps SET contract_snapshot=? WHERE workflow_id=? "
            "AND step_key='review-a' AND generation=1",
            (canonical_json(contract), run.workflow_id),
        )
    with pytest.raises(WorkflowRepositoryError, match="workflow_dag_step_closure"):
        repository.dag_snapshot(OWNER, run.workflow_id)


@pytest.mark.parametrize("blocker", ["held", "isolated", "waiting_external", "waiting_node", "paused"])
def test_dag_control_rejects_held_isolated_and_waiting_descendant_without_writes(tmp_path, blocker):
    repository, run = create(tmp_path, control=True)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='failed' WHERE workflow_id=? AND step_key='review-a'",
                           (run.workflow_id,))
        if blocker in {"held", "isolated"}:
            connection.execute("INSERT INTO capability_reservations(owner_id,workspace_id,workflow_id,step_key,generation,"
                               "target_key,state,created_at,updated_at) VALUES(?,?,?,?,1,'control-target',?,?,?)",
                               (OWNER, WORKSPACE, run.workflow_id, "join", blocker, 102, 102))
        else:
            connection.execute("UPDATE workflow_steps SET state=? WHERE workflow_id=? AND step_key='join'",
                               (blocker, run.workflow_id))
    before = logical_state(repository, run.workflow_id)
    with pytest.raises(WorkflowRepositoryError, match="unresolved_execution"):
        WorkflowControlRepository(repository).control(request(run), now=103)
    assert logical_state(repository, run.workflow_id) == before


def test_dag_retry_replay_is_immutable_and_conflicting_token_fails(tmp_path):
    repository, run = create(tmp_path, control=True)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='failed' WHERE workflow_id=? AND step_key='review-a'",
                           (run.workflow_id,))
    store = WorkflowControlRepository(repository)
    first = store.control(request(run), now=103)
    before = repository.get(OWNER, run.workflow_id)
    assert store.control(request(run), now=104) == first
    assert repository.get(OWNER, run.workflow_id) == before
    with pytest.raises(WorkflowRepositoryError, match="idempotency_conflict"):
        store.control(request(run, action="invalidate", token="control-token"), now=104)


@pytest.mark.parametrize("field", [
    "action", "expected_revision", "step_key", "expected_generation", "reason", "input_refs",
])
def test_dag_invalidate_replay_conflicts_for_each_digest_field(tmp_path, field):
    repository, run = create(tmp_path, control=True)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='succeeded' WHERE workflow_id=? AND step_key='review-a'",
                           (run.workflow_id,))
    store = WorkflowControlRepository(repository)
    original = request(run, action="invalidate", token="invalidate-field-replay")
    store.control(original, now=103)
    changed = {
        "action": replace(original, action="retry", reason=None),
        "expected_revision": replace(original, expected_revision=original.expected_revision + 1),
        "step_key": replace(original, step_key="review-b"),
        "expected_generation": replace(original, expected_generation=original.expected_generation + 1),
        "reason": replace(original, reason="different_reason"),
        "input_refs": replace(original, input_refs=(NamedReference(
            "source", ArtifactReference("artifact-a", "a" * 64, 1)),)),
    }[field]
    with pytest.raises(WorkflowRepositoryError, match="idempotency_conflict"):
        store.control(changed, now=104)


@pytest.mark.parametrize("state", ["running", "unknown", "cancelling"])
def test_dag_retry_rejects_unresolved_selected_state(tmp_path, state):
    repository, run = create(tmp_path, control=True)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state=? WHERE workflow_id=? AND step_key='review-a'",
                           (state, run.workflow_id))
    with pytest.raises(WorkflowRepositoryError, match="unresolved_execution"):
        WorkflowControlRepository(repository).control(request(run), now=103)


def test_second_diamond_generation_advances_only_selected_branch_and_join(tmp_path):
    repository, run = create(tmp_path, control=True)
    store = WorkflowControlRepository(repository)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='failed' WHERE workflow_id=? AND step_key='review-a'",
                           (run.workflow_id,))
    first = store.control(request(run, token="diamond-generation-1"), now=103)
    current = repository.get(OWNER, run.workflow_id)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='failed' WHERE workflow_id=? AND step_key='review-a' AND generation=2",
                           (run.workflow_id,))
    second_request = WorkflowControlRequest(OWNER, run.workflow_id, "retry", current.revision,
                                           "diamond-generation-2", "review-a", 2)
    second = store.control(second_request, now=104)
    assert first.generations == (("review-a", 2), ("join", 2))
    assert second.generations == (("review-a", 3), ("join", 3))
    with repository.transaction(write=False) as connection:
        rows = connection.execute("SELECT step_key,generation,is_current FROM workflow_steps WHERE workflow_id=? ORDER BY step_key,generation",
                                  (run.workflow_id,)).fetchall()
    assert [(row[0], row[1], row[2]) for row in rows] == [
        ("code", 1, 1), ("join", 1, 0), ("join", 2, 0), ("join", 3, 1),
        ("review-a", 1, 0), ("review-a", 2, 0), ("review-a", 3, 1), ("review-b", 1, 1),
    ]


def test_original_observation_path_cannot_apply_completion_to_old_dag_generation(tmp_path):
    repository, run = create(tmp_path, control=True)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='failed' WHERE workflow_id=? AND step_key='review-a'",
                           (run.workflow_id,))
        from fleet_core.workflow.identity import dispatch_token

        token = dispatch_token(OWNER, run.workflow_id, "review-a", 1)
        connection.execute("INSERT INTO workflow_dispatches(owner_id,workspace_id,workflow_id,step_key,generation,token,"
                           "payload_hash,stage,target_key,binding_kind,binding_id,created_at,updated_at) "
                           "VALUES(?,?,?,?,1,?,?,'bound','control-target','external','old-execution',102,102)",
                           (OWNER, WORKSPACE, run.workflow_id, "review-a", token, "a" * 64))
    old_binding = ExecutionBinding(OWNER, WORKSPACE, "control-target", token, "a" * 64,
                                   "external", "old-execution")
    old_record = DispatchRecord(run.workflow_id, "review-a", 1, "bound", token, "a" * 64,
                                "control-target", None, old_binding, run.revision, "failed")
    WorkflowControlRepository(repository).control(request(run, token="invalidate-before-late-completion"), now=103)
    latest = repository.get(OWNER, run.workflow_id)
    claim = CoordinatorClaim(OWNER, WORKSPACE, run.workflow_id, "late-observer", 1, 200)
    before = logical_state(repository, run.workflow_id)
    with pytest.raises(WorkflowRepositoryError, match="workflow_schema_unsupported"):
        repository.apply_observation(claim, old_record.__class__(old_record.workflow_id, old_record.step_key,
            old_record.generation, old_record.stage, old_record.token, old_record.payload_hash,
            old_record.target_key, old_record.resolved, old_record.binding, latest.revision,
            old_record.step_state), ExecutionObservation(old_binding, "succeeded"), now=104)
    assert logical_state(repository, run.workflow_id) == before


@pytest.mark.parametrize("failure_point", ["input-pins", "event"])
def test_dag_generation_control_mid_write_failure_rolls_back_every_table(tmp_path, monkeypatch, failure_point):
    repository, run = create(tmp_path, control=True)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='failed' WHERE workflow_id=? AND step_key='review-a'",
                           (run.workflow_id,))
        connection.execute("INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (OWNER, WORKSPACE, run.workflow_id, "review-a", 1, "proof", "fixture@1", "b" * 64,
                            "fixture", "passed", "report-artifact", "c" * 64, 1, "d" * 64, 1, 102))
    before = logical_state(repository, run.workflow_id)
    if failure_point == "input-pins":
        original = repository._input_artifacts
        calls = 0

        def fail_after_first_new_generation(*args, **kwargs):
            nonlocal calls
            calls += 1
            original(*args, **kwargs)
            if calls == 1:
                raise RuntimeError("injected-generation-failure")

        monkeypatch.setattr(repository, "_input_artifacts", fail_after_first_new_generation)
    else:
        original = repository._event

        def fail_after_event(*args, **kwargs):
            original(*args, **kwargs)
            if args[3] == "workflow.generations_created":
                raise RuntimeError("injected-generation-failure")

        monkeypatch.setattr(repository, "_event", fail_after_event)
    with pytest.raises(RuntimeError, match="injected-generation-failure"):
        WorkflowControlRepository(repository).control(request(run, token=f"rollback-{failure_point}"), now=103)
    assert logical_state(repository, run.workflow_id) == before


def test_two_os_process_dag_controls_share_one_cas_revision(tmp_path):
    repository, run = create(tmp_path, control=True)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='failed' WHERE workflow_id=? AND step_key='review-a'",
                           (run.workflow_id,))
    context = multiprocessing.get_context("spawn")
    barrier, outcomes = context.Barrier(2), context.Queue()
    processes = [context.Process(target=_race_dag_control,
                                 args=(str(repository.db_path), barrier, outcomes, run.revision))
                 for _ in range(2)]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=20)
        assert process.exitcode == 0
    results = [outcomes.get(timeout=3) for _ in processes]
    assert sorted(results, key=str) == sorted([("receipt", 2), ("error", "revision_conflict")], key=str)
    with repository.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM workflow_operations WHERE workflow_id=?",
                                  (run.workflow_id,)).fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM workflow_events WHERE workflow_id=? AND kind='workflow.generations_created'",
                                  (run.workflow_id,)).fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM workflow_steps WHERE workflow_id=? AND generation=2",
                                  (run.workflow_id,)).fetchone()[0] == 2
