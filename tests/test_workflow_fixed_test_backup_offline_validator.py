"""Reader-22 backup/restore keeps the same frozen fixed-test boundary."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_workflow_dag_fixed_test_contract import remote_result

pytest_plugins = ("test_workflow_fixed_test_reader21_backup_authority",)

from fleet_core.capability_execution import CapabilityExecutionContext
from fleet_core.platform_command import canonical_command_bytes
from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestAuthorityIssuedClosure,
    DagFixedTestClosureIssuerProvenance,
    DagFixedTestPhysicalClosure,
    DagFixedTestPhysicalClosureFacts,
)
from fleet_core.workflow.dag_fixed_test_closure_codec import (
    encode_dag_fixed_test_physical_closure_bytes,
    parse_dag_fixed_test_authority_issued_closure_bytes,
)
from fleet_core.workflow.dag_fixed_test_codec import (
    DagFixedTestRequest,
    DagFixedTestResult,
)
from fleet_core.workflow.dag_fixed_test_composition import (
    DagFixedTestProvisionalClosure,
    DagFixedTestResultFacts,
    compose_dag_fixed_test_result,
)
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestTerminalProof
from fleet_core.workflow.dag_fixed_test_receipt import DagFixedTestJournalReceipt
from fleet_core.workflow.identity import canonical_digest, canonical_json
from fleet_core.workflow.validators import revision_payload
from hub.infrastructure.platform_backup import BackupError
from tools.platform.journal import NodeJournal


def _publish_admitted_reader22_receipt(tmp_path, fixture, *, issuer_envelope=False):
    """Create an authenticated receipt and closure for the real dispatch row.

    Terminal result and closure facts are deliberately fixture-owned. This
    exercises persistence and backup quarantine, not Linux execution or
    physical-stop authority.
    """
    value, dispatched, public, _service = fixture
    context = dispatched.context
    command_id = dispatched.binding.execution_id
    assert value.workflows.migrate_workflow_fixed_test_closure(
        enabled=True,
        artifact_root=value.artifacts.root,
        backup_root=tmp_path / "pre-reader22-authenticated-closure",
        fixed_test_command_public_key=public,
        fixed_test_source_command_public_key=value.workflows.artifact_input_public_key,
    ) is True

    value.commands.fixed_test_receipt_public_key = public
    pending = value.commands.get(command_id)
    capability = CapabilityExecutionContext.from_command(pending)

    def guard(_connection, command, _now):
        assert CapabilityExecutionContext.from_command(command) == capability

    value.commands.capability_guard = guard
    worker_id = "reader22-backup-node-worker"
    claimed = value.commands.claim_for_node(
        context.node_id,
        worker_id,
        owner_id=context.owner_id,
        credential_fingerprint=value.fingerprint,
    )
    assert len(claimed) == 1 and claimed[0]["command_id"] == command_id
    command = claimed[0]

    journal = NodeJournal(tmp_path / "reader22-backup-node-journal.db")
    journal.init()
    first_claim = journal.begin(
        command_id,
        now=value.clock(),
        command=command,
        worker_id=worker_id,
    )
    assert first_claim["claimed"] is True

    request = DagFixedTestRequest.from_context(context)
    nested = remote_result(request, passed=True)
    fields = {
        "command_id": command_id,
        "context_digest": context.context_digest,
        "workflow_id": context.workflow_id,
        "step_key": context.step_key,
        "generation": context.generation,
        "dispatch_token": context.dispatch_token,
        "binding_digest": context.binding_digest,
        "node_id": context.node_id,
        "node_boot_id": context.node_boot_id,
        "physical_resource_key": context.physical_resource_key,
        "qualification_digest": context.qualification_digest,
        "producer_pins_digest": request.producer_pins_digest,
        "source_revision_digest": canonical_digest(revision_payload(request.source_revision)),
        "subject_digest": request.subject_digest,
        "architecture_revision": request.architecture_revision,
        "test_result": nested,
    }
    result_without_proof = {
        "schema_version": 2,
        "protocol": "dag-fixed-test",
        **{key: item for key, item in fields.items()
           if key not in {"architecture_revision", "test_result"}},
        "architecture_revision": {
            "id": request.architecture_revision.id,
            "revision": request.architecture_revision.revision,
        },
        "test_result": nested.payload(),
    }
    command_digest = hashlib.sha256(canonical_command_bytes(command)).hexdigest()
    closure_facts = DagFixedTestPhysicalClosureFacts(
        "fixture-owned-reader22-closure", "4" * 64, "5" * 64, "6" * 64, "7" * 64,
    )
    if issuer_envelope:
        class RetainedFixtureAuthority:
            issuer_provenance = DagFixedTestClosureIssuerProvenance(
                "retained-node-controller", "backup-schema2-controller",
                "8" * 64, "9" * 64,
            )

            def issue_closure_facts(self, *, proof):
                self.proof = proof
                return closure_facts

            def assert_owns_closure_facts(self, *, proof, facts):
                if proof is not getattr(self, "proof", None) or facts is not closure_facts:
                    raise ValueError("fixture_closure_authority_conflict")

        result_facts = DagFixedTestResultFacts.from_request(
            request, nested, command_digest=command_digest, args_hash=command["args_hash"],
        )
        provisional = DagFixedTestProvisionalClosure.from_retained_authority(
            result_facts, RetainedFixtureAuthority(),
        )
        closure_bytes = provisional.issued_closure.canonical_bytes
        closure_digest = provisional.closure_digest
        closure_path = tmp_path / "reader22-issuer-envelope.json"
        closure_path.write_bytes(closure_bytes)
        closure_manifest = value.artifacts.put_file(
            context.owner_id,
            context.workspace_id,
            closure_path,
            name="dag-fixed-test-physical-closure.json",
            content_type="application/json",
            artifact_id="dag-fixed-test-closure-" + closure_digest,
        )
        artifact = ArtifactReference(
            closure_manifest["artifact_id"], closure_manifest["sha256"], closure_manifest["size"],
        )
        result = compose_dag_fixed_test_result(
            provisional,
            SimpleNamespace(
                state="published", occupancy_retained=True,
                closure_digest=closure_digest, artifact=artifact,
            ),
        )
        proof = result.terminal_proof
    else:
        evidence_path = tmp_path / "reader22-terminal-closure-evidence.json"
        evidence_path.write_bytes(b'{"fixture":"terminal-result-evidence"}')
        manifest = value.artifacts.put_file(
            context.owner_id,
            context.workspace_id,
            evidence_path,
            content_type="application/json",
        )
        evidence = ArtifactReference(manifest["artifact_id"], manifest["sha256"], manifest["size"])
        proof = DagFixedTestTerminalProof(
            1,
            command_id,
            command_digest,
            command["args_hash"],
            context.context_digest,
            context.dispatch_token,
            context.node_id,
            context.node_boot_id,
            context.physical_resource_key,
            context.qualification_digest,
            hashlib.sha256(canonical_json(result_without_proof)).hexdigest(),
            "completed",
            (evidence,),
            context.architecture_revision,
            0,
            0,
        )
        result = DagFixedTestResult(**fields, terminal_proof=proof)
    outer = {"command_id": command_id, "state": "succeeded", "result": result.payload()}
    journal.finish(command_id, "succeeded", outer, now=value.clock(), worker_id=worker_id)
    journal_receipt = journal.terminal_receipt(command_id)
    assert journal_receipt is not None

    if not issuer_envelope:
        closure = DagFixedTestPhysicalClosure.from_terminal_proof(proof, closure_facts)
        closure_bytes = encode_dag_fixed_test_physical_closure_bytes(closure)
    closure_digest = hashlib.sha256(closure_bytes).hexdigest()
    saved = value.commands.record_receipt(
        command_id,
        "succeeded",
        result=outer,
        worker_id=worker_id,
        owner_id=context.owner_id,
        node_id=context.node_id,
        credential_fingerprint=value.fingerprint,
        journal_receipt=journal_receipt,
        closure_bytes=closure_bytes,
        closure_digest=closure_digest,
        closure_size=len(closure_bytes),
    )
    assert saved["status"] == "succeeded"
    return SimpleNamespace(
        value=value,
        dispatched=dispatched,
        service=fixture[3],
        command_id=command_id,
        closure_bytes=closure_bytes,
        closure_digest=closure_digest,
        closure_size=len(closure_bytes),
        journal_receipt=journal_receipt,
        receipt_digest=DagFixedTestJournalReceipt(**journal_receipt).receipt_digest,
    )


def _closure_row(database, command_id):
    with sqlite3.connect(database) as connection:
        return connection.execute(
            "SELECT source_receipt_digest,closure_bytes,closure_digest,closure_size,publication_state "
            "FROM platform_fixed_test_closure_publications WHERE command_id=?",
            (command_id,),
        ).fetchone()


@pytest.mark.parametrize("encrypted", [False, True])
def test_reader22_authenticated_closure_survives_plain_and_encrypted_quarantine(
        tmp_path, admitted_backup, encrypted):
    prepared = _publish_admitted_reader22_receipt(tmp_path, admitted_backup)
    value, _dispatched, service = prepared.value, prepared.dispatched, prepared.service
    command_id = prepared.command_id
    source_closure = _closure_row(value.workflows.db_path, command_id)
    assert source_closure == (
        prepared.receipt_digest,
        prepared.closure_bytes,
        prepared.closure_digest,
        prepared.closure_size,
        "published",
    )
    backup = tmp_path / "backup"
    restore = tmp_path / "restore"
    if encrypted:
        key = b"r" * 32
        result = service.create_encrypted_backup(
            value.workflows.db_path, value.artifacts.root, backup, key, "reader22-key",
        )
        assert result["source"]["workflow"]["minimum_reader_version"] == 22
        service.inspect_encrypted_backup(backup, key=key, expected_key_id="reader22-key")
        service.restore_encrypted_backup(backup, restore, key, expected_key_id="reader22-key")
    else:
        result = service.create_backup(value.workflows.db_path, value.artifacts.root, backup)
        assert result["workflow"]["minimum_reader_version"] == 22
        service.inspect_backup(backup)
        service.restore_backup(backup, restore)

    with sqlite3.connect(restore / "platform.db") as connection:
        assert connection.execute(
            "SELECT minimum_reader_version,admission_mode FROM workflow_schema_meta WHERE singleton=1"
        ).fetchone() == (22, "frozen")
        assert connection.execute(
            "SELECT count(*) FROM platform_fixed_test_closure_publications"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT status,result,lease_owner,lease_until FROM platform_commands WHERE command_id=?",
            (command_id,),
        ).fetchone() == (
            "unknown", '{"reason":"restored_backup_requires_reconciliation"}', None, None,
        )
        assert connection.execute(
            "SELECT state,lease_owner,lease_until FROM platform_command_outbox WHERE command_id=?",
            (command_id,),
        ).fetchone() == ("quarantined", None, None)
        assert connection.execute(
            "SELECT settlement,charged_tokens,charged_requests FROM workflow_budget_reservations"
        ).fetchone() == ("unknown", None, None)
        assert connection.execute(
            "SELECT settlement,charged_tokens,charged_requests FROM workflow_dag_root_reservations"
        ).fetchone() == ("unknown", 0, 0)
        assert connection.execute(
            "SELECT state FROM capability_reservations"
        ).fetchone()[0] == "held"
        assert connection.execute(
            "SELECT state FROM workflow_dag_writer_leases"
        ).fetchone()[0] == "held"
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert _closure_row(restore / "platform.db", command_id) == source_closure
    service.inspect_backup(restore)


@pytest.mark.parametrize("encrypted", [False, True])
def test_reader22_schema2_issuer_envelope_survives_plain_and_encrypted_quarantine(
        tmp_path, admitted_backup, encrypted):
    prepared = _publish_admitted_reader22_receipt(
        tmp_path, admitted_backup, issuer_envelope=True,
    )
    value, service = prepared.value, prepared.service
    command_id = prepared.command_id
    source_closure = _closure_row(value.workflows.db_path, command_id)
    assert source_closure == (
        prepared.receipt_digest,
        prepared.closure_bytes,
        prepared.closure_digest,
        prepared.closure_size,
        "published",
    )
    backup = tmp_path / "schema2-backup"
    restore = tmp_path / "schema2-restore"
    if encrypted:
        key = b"s" * 32
        service.create_encrypted_backup(
            value.workflows.db_path, value.artifacts.root, backup, key, "schema2-key",
        )
        service.restore_encrypted_backup(backup, restore, key, expected_key_id="schema2-key")
    else:
        service.create_backup(value.workflows.db_path, value.artifacts.root, backup)
        service.restore_backup(backup, restore)
    with sqlite3.connect(restore / "platform.db") as connection:
        assert connection.execute(
            "SELECT minimum_reader_version,admission_mode FROM workflow_schema_meta WHERE singleton=1"
        ).fetchone() == (22, "frozen")
        restored = connection.execute(
            "SELECT closure_bytes,closure_digest,closure_size FROM "
            "platform_fixed_test_closure_publications WHERE command_id=?",
            (command_id,),
        ).fetchone()
        assert connection.execute(
            "SELECT status,result,lease_owner,lease_until FROM platform_commands WHERE command_id=?",
            (command_id,),
        ).fetchone() == (
            "unknown", '{"reason":"restored_backup_requires_reconciliation"}', None, None,
        )
        assert connection.execute(
            "SELECT state,lease_owner,lease_until FROM platform_command_outbox WHERE command_id=?",
            (command_id,),
        ).fetchone() == ("quarantined", None, None)
        assert connection.execute(
            "SELECT settlement,charged_tokens,charged_requests FROM workflow_budget_reservations"
        ).fetchone() == ("unknown", None, None)
        assert connection.execute(
            "SELECT settlement,charged_tokens,charged_requests FROM workflow_dag_root_reservations"
        ).fetchone() == ("unknown", 0, 0)
        assert connection.execute(
            "SELECT state FROM capability_reservations"
        ).fetchone()[0] == "held"
        assert connection.execute(
            "SELECT state FROM workflow_dag_writer_leases"
        ).fetchone()[0] == "held"
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert restored == (prepared.closure_bytes, prepared.closure_digest, prepared.closure_size)
    assert _closure_row(restore / "platform.db", command_id) == source_closure
    service.inspect_backup(restore)
    value.runtime.close_all()


def test_reader22_backup_rejects_schema2_proof_drift_with_recomputed_outer_digest(
        tmp_path, admitted_backup):
    prepared = _publish_admitted_reader22_receipt(
        tmp_path, admitted_backup, issuer_envelope=True,
    )
    value, service = prepared.value, prepared.service
    command_id = prepared.command_id
    issued = parse_dag_fixed_test_authority_issued_closure_bytes(prepared.closure_bytes)
    drifted_inner = replace(issued.closure, node_boot_id="schema2-drifted-boot")
    drifted = DagFixedTestAuthorityIssuedClosure(
        issued.schema_version, issued.closure_type, drifted_inner,
        issued.issuer_provenance,
    )
    with value.workflows.transaction() as connection:
        connection.execute(
            "UPDATE platform_fixed_test_closure_publications "
            "SET closure_bytes=?,closure_digest=?,closure_size=? WHERE command_id=?",
            (drifted.canonical_bytes, drifted.closure_digest,
             len(drifted.canonical_bytes), command_id),
        )
    with pytest.raises(BackupError, match="workflow_fixed_test_(closure|terminal_authority)"):
        service.create_backup(
            value.workflows.db_path, value.artifacts.root,
            tmp_path / "must-not-backup-schema2-proof-drift",
        )
    value.runtime.close_all()


def test_reader22_backup_rejects_canonical_alternate_schema2_issuer_envelope(
        tmp_path, admitted_backup):
    prepared = _publish_admitted_reader22_receipt(
        tmp_path, admitted_backup, issuer_envelope=True,
    )
    value, service = prepared.value, prepared.service
    command_id = prepared.command_id
    issued = parse_dag_fixed_test_authority_issued_closure_bytes(prepared.closure_bytes)
    alternate = replace(
        issued,
        issuer_provenance=replace(
            issued.issuer_provenance,
            issuer_id="backup-alternate-controller",
        ),
    )
    assert alternate.canonical_bytes != prepared.closure_bytes
    assert alternate.closure == issued.closure
    altered = alternate.canonical_bytes
    with value.workflows.transaction() as connection:
        connection.execute(
            "UPDATE platform_fixed_test_closure_publications "
            "SET closure_bytes=?,closure_digest=?,closure_size=? WHERE command_id=?",
            (altered, hashlib.sha256(altered).hexdigest(), len(altered), command_id),
        )
    with pytest.raises(BackupError, match="workflow_fixed_test_terminal_authority_unavailable"):
        service.create_backup(
            value.workflows.db_path, value.artifacts.root,
            tmp_path / "must-not-backup-schema2-envelope-drift",
        )
    value.runtime.close_all()


def test_reader22_restored_unknown_rejects_recomputed_issuer_envelope_without_artifact(
        tmp_path, admitted_backup):
    prepared = _publish_admitted_reader22_receipt(
        tmp_path, admitted_backup, issuer_envelope=True,
    )
    value, service = prepared.value, prepared.service
    command_id = prepared.command_id
    backup = tmp_path / "restored-envelope-backup"
    restore = tmp_path / "restored-envelope-copy"
    service.create_backup(value.workflows.db_path, value.artifacts.root, backup)
    service.restore_backup(backup, restore)

    issued = parse_dag_fixed_test_authority_issued_closure_bytes(prepared.closure_bytes)
    alternate = replace(
        issued,
        issuer_provenance=replace(
            issued.issuer_provenance,
            issuer_id="restored-alternate-controller",
        ),
    )
    altered = alternate.canonical_bytes
    with sqlite3.connect(restore / "platform.db") as connection:
        connection.execute(
            "UPDATE platform_fixed_test_closure_publications "
            "SET closure_bytes=?,closure_digest=?,closure_size=? WHERE command_id=?",
            (altered, hashlib.sha256(altered).hexdigest(), len(altered), command_id),
        )
    envelope_path = restore / "backup.json"
    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
    raw_database = (restore / "platform.db").read_bytes()
    envelope["database"] = {
        "filename": "platform.db",
        "size": len(raw_database),
        "sha256": hashlib.sha256(raw_database).hexdigest(),
    }
    envelope_path.write_text(
        json.dumps(envelope, ensure_ascii=True, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )
    with pytest.raises(BackupError, match="workflow_artifact_missing"):
        service.inspect_backup(restore)
    value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["missing", "bytes", "digest", "size", "source_digest"])
def test_reader22_backup_rejects_missing_or_tampered_authenticated_closure(
        tmp_path, admitted_backup, mutation):
    prepared = _publish_admitted_reader22_receipt(tmp_path, admitted_backup)
    value, service = prepared.value, prepared.service
    command_id = prepared.command_id
    with value.workflows.transaction() as connection:
        if mutation == "missing":
            connection.execute(
                "DELETE FROM platform_fixed_test_closure_publications WHERE command_id=?",
                (command_id,),
            )
        elif mutation == "bytes":
            damaged = b"changed canonical closure"
            connection.execute(
                "UPDATE platform_fixed_test_closure_publications "
                "SET closure_bytes=?,closure_digest=?,closure_size=? WHERE command_id=?",
                (damaged, hashlib.sha256(damaged).hexdigest(), len(damaged), command_id),
            )
        elif mutation == "digest":
            connection.execute(
                "UPDATE platform_fixed_test_closure_publications SET closure_digest=? WHERE command_id=?",
                ("f" * 64, command_id),
            )
        elif mutation == "size":
            connection.execute("PRAGMA ignore_check_constraints=ON")
            connection.execute(
                "UPDATE platform_fixed_test_closure_publications SET closure_size=closure_size+1 "
                "WHERE command_id=?",
                (command_id,),
            )
        else:
            connection.execute(
                "UPDATE platform_fixed_test_closure_publications SET source_receipt_digest=? "
                "WHERE command_id=?",
                ("f" * 64, command_id),
            )
    with pytest.raises(BackupError):
        service.create_backup(
            value.workflows.db_path,
            value.artifacts.root,
            tmp_path / "must-not-backup-invalid-closure",
        )
