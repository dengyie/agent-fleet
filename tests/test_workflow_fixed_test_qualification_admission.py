"""Reader-23 qualification participates in the original admission transaction."""
from __future__ import annotations

import sqlite3
from dataclasses import replace

import pytest

from fleet_core.workflow.contract_types import ArtifactReference
from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.workflow_fixed_test_admission import WorkflowFixedTestAdmission
from hub.infrastructure.workflow_fixed_test_dispatch_writer import WorkflowFixedTestDispatchWriter
from hub.infrastructure.workflow_fixed_test_qualification_repository import (
    WorkflowFixedTestQualificationRepository,
)
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from tests.test_workflow_dag_fixed_test_integration import NODE, OWNER, STEP, WORKFLOW, WORKSPACE
from tests.test_workflow_fixed_test_atomic_admission import _admit, _snapshot
from tests.test_workflow_fixed_test_dispatch_writer import _dispatch, _fixture


ISSUER = "fixed-test-controller"


@pytest.fixture
def qualified(tmp_path):
    setup, writer, private, public = _fixture(tmp_path)
    value, facts, claim, registered, policy, capabilities = setup
    try:
        for migrate, name in (
            (value.workflows.migrate_workflow_fixed_test_closure, "closure"),
            (value.workflows.migrate_workflow_fixed_test_qualification, "qualification"),
        ):
            assert migrate(enabled=True, artifact_root=value.artifacts.root,
                backup_root=tmp_path / ("before-" + name),
                fixed_test_command_public_key=public,
                fixed_test_source_command_public_key=value.workflows.artifact_input_public_key)
        evidence_path = tmp_path / "qualification-evidence.json"
        evidence_path.write_bytes(b'{"kind":"local-admission-fixture"}')
        artifact = value.artifacts.put_file(OWNER, WORKSPACE, evidence_path)
        policy = replace(policy, valid_until=150.0, qualification_evidence=(ArtifactReference(
            artifact["artifact_id"], artifact["sha256"], artifact["size"]),))
        setup = value, facts, claim, registered, policy, capabilities
        store = WorkflowFixedTestQualificationRepository(value.workflows)
        store.register_admin_policy(registered, qualification_policy=policy,
            expected_issuer=ISSUER, actor_id=OWNER, now=value.clock())
        with value.workflows.transaction() as connection:
            store.record_node_observation(connection, registration_id=registered.registration_id,
                issuer_id=ISSUER, owner_id=OWNER, workspace_id=WORKSPACE, node_id=NODE,
                node_boot_id=policy.node_boot_id, qualification=policy,
                credential_fingerprint=value.fingerprint, now=value.clock())
        yield setup, writer, private, public, store
    finally:
        value.runtime.close_all()


def service(qualified, *, configured=True, **changes):
    setup, original, _private, _public, store = qualified
    kwargs = dict(qualification_repository=store, qualification_issuer=ISSUER) if configured else {}
    kwargs.update(changes)
    return WorkflowFixedTestAdmission(setup[5], setup[3], sandbox_ref=original.admission.sandbox_ref,
        qualification=setup[4], node_inputs=original.admission.node_inputs, enabled=True, **kwargs)


def test_reader23_rejects_dto_only_admission_without_execution_writes(qualified):
    setup = qualified[0]
    with setup[0].workflows.transaction() as connection:
        before = _snapshot(connection)
        with pytest.raises(WorkflowRepositoryError, match="qualification_authority_required"):
            _admit(service(qualified, configured=False), setup, connection)
        assert _snapshot(connection) == before


def test_durable_qualification_is_read_in_original_writer_before_signed_dispatch(qualified, monkeypatch):
    setup, original, private, public, store = qualified
    value = setup[0]
    writer = WorkflowFixedTestDispatchWriter(service(qualified), value.commands,
        signing_key=private, enabled=True)
    read_current = store.read_current_in_writer
    observed_connections = []

    def record_read(connection, **kwargs):
        before = connection.total_changes
        result = read_current(connection, **kwargs)
        assert connection.total_changes == before
        observed_connections.append(connection)
        return result

    monkeypatch.setattr(store, "read_current_in_writer", record_read)
    with value.workflows.transaction() as connection:
        monkeypatch.setattr(value.workflows, "transaction", lambda **kwargs:
            pytest.fail("qualification admission opened a second connection"))
        result = _dispatch(setup, writer, connection)
        assert observed_connections and all(item is connection for item in observed_connections)
        assert result.context.qualification_snapshot == setup[4].canonical_bytes
        assert result.context.node_boot_id == setup[4].node_boot_id
        assert result.context.node_boot_id != setup[5].boot_id
        assert result.execution_authorized is False and result.occupancy_retained is True
        row = connection.execute("SELECT status,signature FROM platform_commands WHERE command_id=?",
            (result.command_id,)).fetchone()
        assert row[0] == "queued" and row[1]
        assert connection.execute("SELECT count(*) FROM platform_command_outbox WHERE command_id=?",
            (result.command_id,)).fetchone()[0] == 1
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("mutation", ["missing", "revoked", "rotated", "node", "workspace",
    "boot", "issuer", "digest", "sequence", "future", "expired"])
def test_durable_qualification_changes_refuse_before_admission_writes(qualified, mutation):
    setup, _original, _private, _public, store = qualified
    value = setup[0]
    admission = service(qualified)
    if mutation == "rotated":
        PlatformRepository(value.workflows.db_path).provision_node_credential(OWNER, NODE)
    if mutation == "revoked":
        store.revoke(setup[3].registration_id, actor_id=OWNER, reason="operator", now=value.clock())
    if mutation == "expired":
        value.clock.now = setup[4].valid_until
    with value.workflows.transaction() as connection:
        statements = {
            "missing": "DELETE FROM platform_fixed_test_qualification_observations",
            "node": "UPDATE nodes SET enabled=0",
            "workspace": "UPDATE workspaces SET enabled=0",
            "boot": "UPDATE platform_fixed_test_qualification_observations SET node_boot_id='other-boot'",
            "issuer": "UPDATE platform_fixed_test_qualification_observations SET issuer_id='other-issuer'",
            "digest": "UPDATE platform_fixed_test_qualification_observations SET qualification_digest='" + "0" * 64 + "'",
            "sequence": "UPDATE platform_fixed_test_qualification_observations SET observation_sequence=2",
            "future": "UPDATE platform_fixed_test_qualification_observations SET observed_at=999.0",
        }
        if mutation in statements:
            connection.execute(statements[mutation])
        before = _snapshot(connection)
        expected = "policy_expired" if mutation == "expired" else None
        with pytest.raises(WorkflowRepositoryError, match=expected):
            _admit(admission, setup, connection)
        assert connection.in_transaction and _snapshot(connection) == before


def test_admission_rollback_preserves_caller_work_and_no_execution_footprint(qualified):
    setup = qualified[0]
    value = setup[0]
    with value.workflows.transaction() as connection:
        connection.execute("UPDATE workflow_runs SET reason_code='caller' WHERE workflow_id=?", (WORKFLOW,))
        before = _snapshot(connection)

        def deny(action, table, _column, _database, _trigger):
            if action == sqlite3.SQLITE_INSERT and table == "workflow_fixed_test_contexts":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(deny)
        with pytest.raises(WorkflowRepositoryError):
            _admit(service(qualified), setup, connection)
        connection.set_authorizer(None)
        assert connection.in_transaction and _snapshot(connection) == before


@pytest.mark.parametrize("mutation", ["issuer", "policy", "boot"])
def test_pinned_configuration_must_match_durable_policy(qualified, mutation):
    setup, original, _private, _public, store = qualified
    policy = setup[4]
    issuer = ISSUER
    if mutation == "issuer":
        issuer = "other-controller"
    elif mutation == "policy":
        policy = replace(policy, physical_resource_key="0" * 64)
    else:
        policy = replace(policy, node_boot_id="other-boot")
    admission = WorkflowFixedTestAdmission(setup[5], setup[3],
        sandbox_ref=original.admission.sandbox_ref, qualification=policy,
        node_inputs=original.admission.node_inputs, enabled=True,
        qualification_repository=store, qualification_issuer=issuer)
    with setup[0].workflows.transaction() as connection:
        before = _snapshot(connection)
        with pytest.raises(WorkflowRepositoryError, match="qualification"):
            _admit(admission, setup, connection)
        assert _snapshot(connection) == before


def test_disabled_admission_does_not_read_qualification(qualified, monkeypatch):
    admission = service(qualified)
    admission.enabled = False
    monkeypatch.setattr(qualified[4], "read_current_in_writer", lambda *_args, **_kwargs:
        pytest.fail("closed admission gate read qualification"))
    with pytest.raises(WorkflowRepositoryError, match="admission_disabled"):
        _admit(admission, qualified[0])


def test_replaced_registration_cannot_admit_with_its_retained_observation(qualified):
    setup, _original, _private, _public, store = qualified
    store.register_admin_policy(replace(setup[3], registration_id="replacement-registration"),
        qualification_policy=setup[4], expected_issuer=ISSUER, actor_id=OWNER,
        now=setup[0].clock(), replace_registration_id=setup[3].registration_id)
    with setup[0].workflows.transaction() as connection:
        before = _snapshot(connection)
        with pytest.raises(WorkflowRepositoryError, match="registration_inactive"):
            _admit(service(qualified), setup, connection)
        assert _snapshot(connection) == before


def test_frozen_reader23_cannot_admit_even_with_current_registration(qualified):
    setup = qualified[0]
    with setup[0].workflows.transaction() as connection:
        connection.execute("UPDATE workflow_schema_meta SET admission_mode='frozen'")
        before = _snapshot(connection)
        with pytest.raises(WorkflowRepositoryError):
            _admit(service(qualified), setup, connection)
        assert _snapshot(connection) == before


def test_revocation_between_admission_and_enqueue_rolls_back_entire_dispatch(qualified, monkeypatch):
    from hub.infrastructure.workflow_fixed_test_dispatch_writer import WorkflowFixedTestDispatchWriterError

    setup, _original, private, _public, _store = qualified
    value = setup[0]
    writer = WorkflowFixedTestDispatchWriter(service(qualified), value.commands,
        signing_key=private, enabled=True)
    enqueue = value.commands.enqueue

    def revoke_before_enqueue(command, **kwargs):
        connection = kwargs["connection"]
        connection.execute("UPDATE platform_fixed_test_sandbox_registrations SET lifecycle='revoked',"
            "retired_at=?,retired_actor_id=?,retirement_reason='operator'", (value.clock(), OWNER))
        return enqueue(command, **kwargs)

    monkeypatch.setattr(value.commands, "enqueue", revoke_before_enqueue)
    with value.workflows.transaction() as connection:
        before = _snapshot(connection)
        with pytest.raises(WorkflowFixedTestDispatchWriterError, match="registration_inactive"):
            _dispatch(setup, writer, connection)
        assert connection.in_transaction and _snapshot(connection) == before
        assert connection.execute("SELECT lifecycle FROM platform_fixed_test_sandbox_registrations").fetchone()[0] == "active"


def test_revoked_qualification_does_not_hide_existing_command_or_redispatch(qualified):
    from hub.infrastructure.workflow_fixed_test_coordinator import WorkflowFixedTestCoordinatorRepository

    setup, _original, private, _public, store = qualified
    value = setup[0]
    writer = WorkflowFixedTestDispatchWriter(service(qualified), value.commands,
        signing_key=private, enabled=True)
    with value.workflows.transaction() as connection:
        result = _dispatch(setup, writer, connection)
    store.revoke(setup[3].registration_id, actor_id=OWNER, reason="operator", now=value.clock())
    with value.workflows.transaction(write=False) as connection:
        before = _snapshot(connection)
    recovered = WorkflowFixedTestCoordinatorRepository(writer).recover_existing(
        setup[2], registration=setup[3], step_key=STEP, generation=1,
        expected_revision=result.workflow_revision, now=value.clock())
    assert recovered.command_id == result.command_id
    assert recovered.occupancy_retained is True
    with value.workflows.transaction(write=False) as connection:
        assert _snapshot(connection) == before


def test_parallel_admission_consumers_create_only_one_command(qualified):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from hub.infrastructure.workflow_fixed_test_dispatch_writer import WorkflowFixedTestDispatchWriterError

    setup, _original, private, _public, _store = qualified
    value = setup[0]
    writer = WorkflowFixedTestDispatchWriter(service(qualified), value.commands,
        signing_key=private, enabled=True)
    barrier = Barrier(2)

    def dispatch():
        barrier.wait(timeout=10)
        try:
            with value.workflows.transaction() as connection:
                return _dispatch(setup, writer, connection)
        except WorkflowFixedTestDispatchWriterError:
            return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(lambda _: dispatch(), range(2)))
    assert sum(outcome is not None for outcome in outcomes) == 1
    with value.workflows.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM platform_commands WHERE action='tool.workflow.test'").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM workflow_fixed_test_contexts").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM workflow_dag_writer_leases").fetchone()[0] == 1
