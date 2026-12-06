"""Original authenticated receipt provenance, without qualifying execution.

Preparation, admission, credential authentication, signed Command enqueue/claim
and NodeJournal first-claim are real public operations. The command capability
guard is an explicit dispatch seam and the terminal result/closure/qualification
are fixture supplied; this suite establishes neither coordinator composition
nor Linux confinement, pytest execution, physical stop or settlement authority.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_workflow_dag_fixed_test_contract import remote_result
from test_workflow_fixed_test_atomic_admission import _admit, _prepared, _service

from fleet_core.capability_execution import (
    CAPABILITY_ARGUMENT,
    CapabilityExecutionContext,
)
from fleet_core.control import generate_ed25519_keypair
from fleet_core.platform_command import (
    PlatformCommand,
    args_hash,
    canonical_command_bytes,
)
from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestAuthorityIssuedClosure,
    DagFixedTestClosureIssuerProvenance,
    DagFixedTestPhysicalClosure,
    DagFixedTestPhysicalClosureFacts,
)
from fleet_core.workflow.dag_fixed_test_closure_codec import (
    encode_dag_fixed_test_physical_closure_bytes,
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
from fleet_core.workflow.dag_fixed_test_receipt import (
    DagFixedTestJournalReceipt,
    dag_fixed_test_association_digest,
    dag_fixed_test_result_digest,
)
from fleet_core.workflow.identity import canonical_digest, canonical_json
from fleet_core.workflow.validators import revision_payload
from hub.application.command_delivery_service import CommandDeliveryService
from hub.infrastructure.command_repository import CommandRepositoryError
from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.workflow_fixed_test_receipt import (
    WorkflowFixedTestReceiptError,
    read_authenticated_fixed_test_receipt,
)
from tools.platform.journal import NodeJournal


def _receipt_candidate(tmp_path, *, passed=True, state="succeeded", accept=True,
                       closure_schema=False, issuer_envelope=False):
    """Reusable receipt fixture. Caller must close ``value.runtime.close_all()``."""
    setup = _prepared(tmp_path, leaf=False)
    value = setup[0]
    assert value.workflows.migrate_workflow_fixed_test(enabled=True,
        artifact_root=value.artifacts.root, backup_root=tmp_path / "pre-receipt-reader21")
    if closure_schema:
        assert value.workflows.migrate_workflow_fixed_test_closure(
            enabled=True, artifact_root=value.artifacts.root,
            backup_root=tmp_path / "pre-receipt-reader22") is True
    admission = _admit(_service(setup), setup)
    context = admission.context
    request = DagFixedTestRequest.from_context(context)
    private, public = generate_ed25519_keypair()
    service = CommandDeliveryService(value.commands, signing_key=private, require_signature=True,
                                     clock=value.clock)
    capability = CapabilityExecutionContext("coding.test", "fixed-tests", admission.selection.binding)
    pending = PlatformCommand.create(command_id=request.command_id, owner_id=context.owner_id,
        target_node=context.node_id, resource_id=context.workspace_id, action="tool.workflow.test",
        retry_class="manual_only", expires_at=value.clock() + 30, arguments=request.payload())

    def prepare(_connection, command):
        arguments = {**command.arguments, CAPABILITY_ARGUMENT: json.loads(capability.snapshot)}
        return replace(command, arguments=arguments, args_digest=args_hash(arguments)).signed(private)

    # Dedicated schema-2 coordinator dispatch remains a separate integration
    # RED. Check only this fixture's pinned capability, without manufacturing a
    # bound workflow dispatch, Run, terminal row or provenance row.
    def guard(_connection, command, _now):
        assert CapabilityExecutionContext.from_command(command) == capability

    value.commands.capability_guard = guard
    value.commands.enqueue(pending, idempotency_key=request.dispatch_token,
                           require_signature=True, prepare=prepare)
    worker = "receipt-node-worker"
    command, = value.commands.claim_for_node(context.node_id, worker, owner_id=context.owner_id,
        credential_fingerprint=value.fingerprint, limit=1, lease_s=30)
    journal = NodeJournal(tmp_path / "receipt-node-journal.db")
    journal.init()
    assert journal.begin(command["command_id"], now=value.clock(), command=command)["claimed"] is True
    parsed = None
    closure_bytes = closure_digest = closure_size = None
    issued_closure = closure_authority = None
    if state == "succeeded":
        nested = remote_result(request, passed=passed)
        fields = {"command_id": command["command_id"], "context_digest": context.context_digest,
            "workflow_id": context.workflow_id, "step_key": context.step_key, "generation": context.generation,
            "dispatch_token": context.dispatch_token, "binding_digest": context.binding_digest,
            "node_id": context.node_id, "node_boot_id": context.node_boot_id,
            "physical_resource_key": context.physical_resource_key,
            "qualification_digest": context.qualification_digest,
            "producer_pins_digest": request.producer_pins_digest,
            "source_revision_digest": canonical_digest(revision_payload(request.source_revision)),
            "subject_digest": request.subject_digest, "architecture_revision": request.architecture_revision,
            "test_result": nested}
        result_without_proof = {
            "schema_version": 2, "protocol": "dag-fixed-test",
            **{key: item for key, item in fields.items()
               if key not in {"architecture_revision", "test_result"}},
            "architecture_revision": {"id": request.architecture_revision.id,
                                      "revision": request.architecture_revision.revision},
            "test_result": nested.payload(),
        }
        command_digest = hashlib.sha256(canonical_command_bytes(command)).hexdigest()
        if issuer_envelope:
            class RetainedFixtureAuthority:
                issuer_provenance = DagFixedTestClosureIssuerProvenance(
                    "retained-node-controller", "receipt-schema2-controller",
                    "8" * 64, "9" * 64,
                )

                def __init__(self):
                    self.facts = DagFixedTestPhysicalClosureFacts(
                        "fixture-owned-receipt-closure", "4" * 64, "5" * 64,
                        "6" * 64, "7" * 64,
                    )

                def issue_closure_facts(self, *, proof):
                    self.proof = proof
                    return self.facts

                def assert_owns_closure_facts(self, *, proof, facts):
                    if proof is not getattr(self, "proof", None) or facts is not self.facts:
                        raise ValueError("fixture_closure_authority_conflict")

            closure_authority = RetainedFixtureAuthority()
            result_facts = DagFixedTestResultFacts.from_request(
                request, nested, command_digest=command_digest, args_hash=command["args_hash"],
            )
            provisional = DagFixedTestProvisionalClosure.from_retained_authority(
                result_facts, closure_authority,
            )
            issued_closure = provisional.issued_closure
            closure_bytes = issued_closure.canonical_bytes
            closure_digest = provisional.closure_digest
            closure_size = len(closure_bytes)
            closure_path = tmp_path / "fixture-schema2-closure.json"
            closure_path.write_bytes(closure_bytes)
            manifest = value.artifacts.put_file(
                context.owner_id, context.workspace_id, closure_path,
                name="dag-fixed-test-physical-closure.json", content_type="application/json",
                artifact_id="dag-fixed-test-closure-" + closure_digest,
            )
            artifact = ArtifactReference(manifest["artifact_id"], manifest["sha256"], manifest["size"])
            parsed = compose_dag_fixed_test_result(
                provisional,
                SimpleNamespace(state="published", occupancy_retained=True,
                                 closure_digest=closure_digest, artifact=artifact),
            )
        else:
            closure_path = tmp_path / "fixture-closure.json"
            closure_path.write_bytes(b'{"fixture":"no-live-linux-closure"}')
            manifest = value.artifacts.put_file(context.owner_id, context.workspace_id, closure_path,
                                                content_type="application/json")
            evidence = ArtifactReference(manifest["artifact_id"], manifest["sha256"], manifest["size"])
            proof = DagFixedTestTerminalProof(1, command["command_id"],
                command_digest, command["args_hash"],
                context.context_digest, context.dispatch_token, context.node_id, context.node_boot_id,
                context.physical_resource_key, context.qualification_digest,
                hashlib.sha256(canonical_json(result_without_proof)).hexdigest(), "completed", (evidence,),
                context.architecture_revision, 0, 0)
            parsed = DagFixedTestResult(**fields, terminal_proof=proof)
        outer = {"command_id": command["command_id"], "state": state, "result": parsed.payload()}
    else:
        outer = {"command_id": command["command_id"], "state": state,
                 "result": {"reason": "fixture-interrupted" if state == "unknown" else "fixture-failed"}}
    journal.finish(command["command_id"], state, outer, now=value.clock())
    receipt = journal.terminal_receipt(command["command_id"])
    candidate = SimpleNamespace(value=value, admission=admission, context=context, request=request,
        command=command, result=parsed, outer=outer, journal=journal, journal_receipt=receipt,
        public=public, private=private, service=service, worker=worker, state=state, setup=setup,
        closure_bytes=closure_bytes, closure_digest=closure_digest, closure_size=closure_size,
        closure_issued=issued_closure, closure_authority=closure_authority)
    if accept:
        _accept(candidate)
    return candidate


def _accept(candidate, **changes):
    values = {"result": candidate.outer, "worker_id": candidate.worker,
        "owner_id": candidate.context.owner_id, "node_id": candidate.context.node_id,
        "credential_fingerprint": candidate.value.fingerprint, "journal_receipt": candidate.journal_receipt}
    if candidate.closure_bytes is not None:
        values.update(closure_bytes=candidate.closure_bytes,
                      closure_digest=candidate.closure_digest,
                      closure_size=candidate.closure_size)
    values.update(changes)
    return candidate.value.commands.record_receipt(candidate.command["command_id"], candidate.state, **values)


def _closure_material(candidate):
    """Return a canonical closure envelope for persistence-boundary tests.

    The facts are deliberately test-owned.  The production writer must still
    bind these bytes to the authenticated receipt and terminal proof; the
    fixture facts alone never authorize physical stop or settlement.
    """
    if candidate.result is None:
        pytest.fail("closure material requires a succeeded fixed-test result")
    closure = DagFixedTestPhysicalClosure.from_terminal_proof(
        candidate.result.terminal_proof,
        DagFixedTestPhysicalClosureFacts(
            "linux-sandbox-receipt-persistence",
            "4" * 64,
            "5" * 64,
            "6" * 64,
            "7" * 64,
        ),
    )
    raw = encode_dag_fixed_test_physical_closure_bytes(closure)
    return raw, hashlib.sha256(raw).hexdigest(), len(raw)


def _issuer_closure_material(candidate, *, issuer_id="receipt-replay-controller"):
    """Build a structurally valid fixture envelope; no controller authority."""
    inner_bytes, _digest, _size = _closure_material(candidate)
    from fleet_core.workflow.dag_fixed_test_closure_codec import (
        parse_dag_fixed_test_physical_closure_bytes,
    )

    inner = parse_dag_fixed_test_physical_closure_bytes(inner_bytes)
    issued = DagFixedTestAuthorityIssuedClosure(
        2, "dag_fixed_test_physical_resource_closure", inner,
        DagFixedTestClosureIssuerProvenance(
            "retained-node-controller", issuer_id,
            "8" * 64, "9" * 64,
        ),
    )
    return issued.canonical_bytes, issued.closure_digest, len(issued.canonical_bytes)


def _install_closure_reader22(candidate):
    """Ask the explicit successor migration to install the additive table."""
    return candidate.value.workflows.migrate_workflow_fixed_test_closure(
        enabled=True,
        artifact_root=candidate.value.artifacts.root,
        backup_root=candidate.setup[0].artifacts.root.parent / "pre-closure-reader22",
        fixed_test_command_public_key=candidate.public,
        fixed_test_source_command_public_key=candidate.value.workflows.artifact_input_public_key,
    )


def _read(candidate, connection):
    return read_authenticated_fixed_test_receipt(connection,
        command=candidate.value.commands.get(candidate.command["command_id"]), context=candidate.context)


def _snapshot(candidate):
    with candidate.value.workflows.transaction(write=False) as connection:
        return tuple(tuple(tuple(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY rowid"))
            for table in ("platform_commands", "platform_command_receipt_provenance", "platform_node_journal_receipts"))


@pytest.mark.parametrize("state", ["succeeded", "failed", "unknown"])
def test_authenticated_terminal_original_writer_and_read_only_reader(tmp_path, state):
    candidate = _receipt_candidate(tmp_path, state=state)
    try:
        with candidate.value.workflows.transaction(write=False) as connection:
            before = connection.total_changes
            trace = []
            connection.set_trace_callback(trace.append)
            receipt = _read(candidate, connection)
            assert receipt.payload() == candidate.journal_receipt
            assert receipt.journal_state == state
            assert connection.total_changes == before and connection.in_transaction
            assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)
    finally:
        candidate.value.runtime.close_all()


def test_duplicate_retains_exact_first_authenticated_bytes_and_timestamp(tmp_path):
    candidate = _receipt_candidate(tmp_path)
    try:
        before = _snapshot(candidate)
        candidate.value.clock.now += 1
        _accept(candidate)
        assert _snapshot(candidate) == before
    finally:
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["missing", "rotate", "revoke", "owner", "node", "worker"])
def test_absent_or_changed_authenticated_authority_never_inserts_provenance(tmp_path, mutation):
    candidate = _receipt_candidate(tmp_path, accept=False, closure_schema=True)
    try:
        changes = {}
        if mutation == "missing":
            changes["credential_fingerprint"] = None
        elif mutation == "rotate":
            PlatformRepository(candidate.value.workflows.db_path).provision_node_credential(
                candidate.context.owner_id, candidate.context.node_id, secret="r" * 40)
        elif mutation == "revoke":
            with candidate.value.workflows.transaction() as connection:
                connection.execute("UPDATE node_credentials SET enabled=0 WHERE node_id=?", (candidate.context.node_id,))
        else:
            changes[{"owner": "owner_id", "node": "node_id", "worker": "worker_id"}[mutation]] = "wrong"
        before = _snapshot(candidate)
        with pytest.raises(CommandRepositoryError):
            _accept(candidate, **changes)
        assert _snapshot(candidate) == before
    finally:
        candidate.value.runtime.close_all()


def test_historical_authenticated_receipt_survives_credential_rotation(tmp_path):
    candidate = _receipt_candidate(tmp_path)
    try:
        PlatformRepository(candidate.value.workflows.db_path).provision_node_credential(
            candidate.context.owner_id, candidate.context.node_id, secret="r" * 40)
        with candidate.value.workflows.transaction(write=False) as connection:
            assert _read(candidate, connection).payload() == candidate.journal_receipt
        with pytest.raises(CommandRepositoryError, match="credential_revoked"):
            _accept(candidate)
    finally:
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("field", ["command_digest", "args_hash", "context_digest", "node_boot_id",
    "physical_resource_key", "qualification_digest", "request_digest", "binding_digest"])
def test_canonical_changed_association_cannot_be_accepted(tmp_path, field):
    candidate = _receipt_candidate(tmp_path, accept=False)
    try:
        changed = dict(candidate.journal_receipt)
        changed[field] = "other-boot" if field == "node_boot_id" else "f" * 64
        changed["association_digest"] = dag_fixed_test_association_digest(changed)
        before = _snapshot(candidate)
        with pytest.raises(CommandRepositoryError, match="workflow_fixed_test_receipt_conflict"):
            _accept(candidate, journal_receipt=changed)
        assert _snapshot(candidate) == before
    finally:
        candidate.value.runtime.close_all()


def test_changed_terminal_duplicate_does_not_rewrite_original_receipt(tmp_path):
    candidate = _receipt_candidate(tmp_path, state="failed")
    try:
        changed = {**candidate.outer, "result": {"reason": "changed"}}
        evidence = {**candidate.journal_receipt, "result_digest": dag_fixed_test_result_digest(changed)}
        before = _snapshot(candidate)
        with pytest.raises(CommandRepositoryError, match="workflow_fixed_test_receipt_conflict"):
            _accept(candidate, result=changed, journal_receipt=evidence)
        assert _snapshot(candidate) == before
    finally:
        candidate.value.runtime.close_all()


def test_original_terminal_without_provenance_cannot_be_backfilled(tmp_path):
    candidate = _receipt_candidate(tmp_path, accept=False)
    try:
        _accept(candidate, journal_receipt=None)
        before = _snapshot(candidate)
        _accept(candidate)
        assert _snapshot(candidate) == before
        with (candidate.value.workflows.transaction(write=False) as connection,
              pytest.raises(WorkflowFixedTestReceiptError, match="workflow_fixed_test_receipt_unavailable")):
            _read(candidate, connection)
    finally:
        candidate.value.runtime.close_all()


def test_reader22_success_requires_journal_and_closure_in_the_same_receipt(tmp_path):
    candidate = _receipt_candidate(tmp_path, accept=False, closure_schema=True)
    try:
        raw, digest, size = _closure_material(candidate)
        with pytest.raises(CommandRepositoryError, match="workflow_fixed_test_closure_missing"):
            _accept(candidate, journal_receipt=None, closure_bytes=raw,
                    closure_digest=digest, closure_size=size)
        with candidate.value.workflows.transaction(write=False) as connection:
            row = connection.execute(
                "SELECT status FROM platform_commands WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone()
            assert row[0] == "leased"
            assert connection.execute(
                "SELECT count(*) FROM platform_command_receipt_provenance"
            ).fetchone()[0] == 0
            assert connection.execute(
                "SELECT count(*) FROM platform_node_journal_receipts"
            ).fetchone()[0] == 0
            assert connection.execute(
                "SELECT count(*) FROM platform_fixed_test_closure_publications"
            ).fetchone()[0] == 0
    finally:
        candidate.value.runtime.close_all()


def test_schema2_receipt_rejects_canonical_envelope_not_bound_to_terminal_evidence(tmp_path):
    candidate = _receipt_candidate(
        tmp_path, accept=False, closure_schema=True, issuer_envelope=True,
    )
    try:
        alternate = replace(
            candidate.closure_issued,
            issuer_provenance=replace(
                candidate.closure_issued.issuer_provenance,
                issuer_id="receipt-alternate-controller",
            ),
        )
        assert alternate.canonical_bytes != candidate.closure_bytes
        assert alternate.closure == candidate.closure_issued.closure
        with pytest.raises(
                CommandRepositoryError,
                match="workflow_fixed_test_receipt_conflict"):
            _accept(
                candidate,
                closure_bytes=alternate.canonical_bytes,
                closure_digest=hashlib.sha256(alternate.canonical_bytes).hexdigest(),
                closure_size=len(alternate.canonical_bytes),
            )
        with candidate.value.workflows.transaction(write=False) as connection:
            assert connection.execute(
                "SELECT status FROM platform_commands WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone()[0] == "leased"
            assert connection.execute(
                "SELECT count(*) FROM platform_command_receipt_provenance"
            ).fetchone()[0] == 0
            assert connection.execute(
                "SELECT count(*) FROM platform_fixed_test_closure_publications"
            ).fetchone()[0] == 0
    finally:
        candidate.value.runtime.close_all()


def test_non_fixed_test_receipt_rejects_closure_parameters_instead_of_ignoring_them(tmp_path):
    candidate = _receipt_candidate(tmp_path, accept=False)
    try:
        value = candidate.value
        value.commands.capability_guard = None
        command = PlatformCommand.create(
            command_id="generic-closure-probe",
            owner_id=candidate.context.owner_id,
            target_node=candidate.context.node_id,
            resource_id=candidate.context.workspace_id,
            action="workspace.read",
            retry_class="read_only",
            expires_at=value.clock() + 30,
            arguments={"path": "README.md"},
        )
        value.commands.enqueue(command, idempotency_key=command.command_id)
        claimed, = value.commands.claim_for_node(
            candidate.context.node_id,
            "generic-closure-worker",
            owner_id=candidate.context.owner_id,
            credential_fingerprint=value.fingerprint,
            limit=1,
            lease_s=30,
        )
        with pytest.raises(CommandRepositoryError, match="workflow_fixed_test_closure_unavailable"):
            value.commands.record_receipt(
                claimed["command_id"], "succeeded", result={"ok": True},
                worker_id="generic-closure-worker", owner_id=candidate.context.owner_id,
                node_id=candidate.context.node_id,
                credential_fingerprint=value.fingerprint,
                closure_bytes=b"{}", closure_digest=hashlib.sha256(b"{}").hexdigest(),
                closure_size=2,
            )
        assert value.commands.get(claimed["command_id"])["status"] == "leased"
    finally:
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("table,action,column", [
    ("platform_command_receipt_provenance", sqlite3.SQLITE_INSERT, None),
    ("platform_node_journal_receipts", sqlite3.SQLITE_INSERT, None),
    ("platform_commands", sqlite3.SQLITE_UPDATE, "result"),
])
def test_each_original_receipt_write_failure_rolls_back_all_tables(tmp_path, monkeypatch, table, action, column):
    candidate = _receipt_candidate(tmp_path, accept=False)
    try:
        before = _snapshot(candidate)
        rejected = []
        original = candidate.value.commands._connect

        def connect():
            connection = original()

            def deny(operation, name, field, _database, _trigger):
                if operation == action and name == table and (column is None or field == column):
                    rejected.append((name, field))
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            connection.set_authorizer(deny)
            return connection

        with monkeypatch.context() as patch:
            patch.setattr(candidate.value.commands, "_connect", connect)
            with pytest.raises(CommandRepositoryError):
                _accept(candidate)
        assert rejected
        assert _snapshot(candidate) == before
    finally:
        candidate.value.runtime.close_all()


def test_late_original_command_receipt_never_creates_provenance(tmp_path):
    candidate = _receipt_candidate(tmp_path, accept=False)
    try:
        candidate.value.clock.now += 31
        with pytest.raises(CommandRepositoryError, match="lease_expired"):
            _accept(candidate)
        with candidate.value.workflows.transaction(write=False) as connection:
            assert connection.execute("SELECT count(*) FROM platform_command_receipt_provenance").fetchone()[0] == 0
            assert connection.execute("SELECT count(*) FROM platform_node_journal_receipts").fetchone()[0] == 0
        assert candidate.value.commands.get(candidate.command["command_id"])["status"] == "unknown"
    finally:
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["missing-journal", "public-key", "signature", "time", "fingerprint",
    "nullable-run", "nullable-grant", "result", "context", "journal-bytes"])
def test_damaged_stored_authority_fails_closed_with_only_read_sql(tmp_path, mutation):
    candidate = _receipt_candidate(tmp_path)
    try:
        saved = candidate.value.commands.get(candidate.command["command_id"])
        with candidate.value.workflows.transaction() as connection:
            connection.execute("PRAGMA ignore_check_constraints=ON")
            if mutation == "missing-journal":
                connection.execute("DELETE FROM platform_node_journal_receipts")
            elif mutation == "public-key":
                connection.execute("UPDATE platform_command_receipt_provenance SET command_public_key=?", (b"x" * 32,))
            elif mutation == "signature":
                connection.execute("UPDATE platform_commands SET signature='bad' WHERE command_id=?", (saved["command_id"],))
            elif mutation == "time":
                connection.execute("UPDATE platform_command_receipt_provenance SET received_at=received_at+1")
            elif mutation == "fingerprint":
                connection.execute("UPDATE platform_command_receipt_provenance SET credential_fingerprint=?", ("x" * 100000,))
            elif mutation.startswith("nullable-"):
                column = "run_id" if mutation == "nullable-run" else "grant_id"
                connection.execute(f"UPDATE platform_commands SET {column}=X'FF' WHERE command_id=?", (saved["command_id"],))
            elif mutation == "result":
                connection.execute("UPDATE platform_commands SET result='{}' WHERE command_id=?", (saved["command_id"],))
            elif mutation == "context":
                connection.execute("UPDATE workflow_fixed_test_contexts SET context_snapshot=X'FF'")
            else:
                connection.execute("UPDATE platform_node_journal_receipts SET receipt_snapshot=X'FF'")
        with candidate.value.workflows.transaction(write=False) as connection:
            trace = []
            before = connection.total_changes
            connection.set_trace_callback(trace.append)
            with pytest.raises(WorkflowFixedTestReceiptError):
                read_authenticated_fixed_test_receipt(connection, command=saved, context=candidate.context)
            assert connection.total_changes == before and connection.in_transaction
            assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)
    finally:
        candidate.value.runtime.close_all()


def test_authenticated_receipt_and_canonical_closure_commit_as_one_writer_unit(tmp_path):
    candidate = _receipt_candidate(tmp_path, accept=False, closure_schema=True)
    try:
        raw, digest, size = _closure_material(candidate)
        _accept(candidate, closure_bytes=raw, closure_digest=digest, closure_size=size)
        with candidate.value.workflows.transaction(write=False) as connection:
            command = connection.execute(
                "SELECT status,result FROM platform_commands WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone()
            provenance = connection.execute(
                "SELECT receipt_digest FROM platform_command_receipt_provenance WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone()
            journal = connection.execute(
                "SELECT receipt_digest FROM platform_node_journal_receipts WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone()
            closure = connection.execute(
                "SELECT source_receipt_digest,closure_bytes,closure_digest,closure_size,publication_state "
                "FROM platform_fixed_test_closure_publications WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone()
        assert command[0] == "succeeded"
        receipt = DagFixedTestJournalReceipt(**candidate.journal_receipt)
        assert provenance[0] == journal[0] == closure[0] == receipt.receipt_digest
        assert tuple(closure[1:]) == (raw, digest, size, "published")
    finally:
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("field,value", [
    ("closure_digest", "f" * 64),
    ("closure_size", 1),
    ("source_receipt_digest", "f" * 64),
    ("closure_bytes", b"not-a-canonical-closure"),
])
def test_invalid_closure_candidate_rolls_back_all_original_receipt_rows(tmp_path, field, value):
    candidate = _receipt_candidate(tmp_path, accept=False, closure_schema=True)
    try:
        raw, digest, size = _closure_material(candidate)
        values = {"closure_bytes": raw, "closure_digest": digest,
                  "closure_size": size, "source_receipt_digest": DagFixedTestJournalReceipt(
                      **candidate.journal_receipt).receipt_digest}
        values[field] = value
        before = _snapshot(candidate)
        with pytest.raises(CommandRepositoryError, match="workflow_fixed_test_closure_"):
            _accept(candidate, **values)
        assert _snapshot(candidate) == before
    finally:
        candidate.value.runtime.close_all()


def test_closure_insert_failure_rolls_back_command_and_authenticated_receipt(tmp_path, monkeypatch):
    candidate = _receipt_candidate(tmp_path, accept=False, closure_schema=True)
    try:
        raw, digest, size = _closure_material(candidate)
        before = _snapshot(candidate)
        original = candidate.value.commands._connect

        def connect():
            connection = original()

            def deny(operation, name, field, _database, _trigger):
                if operation == sqlite3.SQLITE_INSERT and name == "platform_fixed_test_closure_publications":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            connection.set_authorizer(deny)
            return connection

        monkeypatch.setattr(candidate.value.commands, "_connect", connect)
        with pytest.raises(CommandRepositoryError, match="workflow_fixed_test_closure"):
            _accept(candidate, closure_bytes=raw, closure_digest=digest, closure_size=size)
        assert _snapshot(candidate) == before
    finally:
        candidate.value.runtime.close_all()


def test_exact_closure_replay_does_not_rewrite_original_bytes_or_timestamp(tmp_path):
    candidate = _receipt_candidate(tmp_path, accept=False, closure_schema=True)
    try:
        raw, digest, size = _closure_material(candidate)
        _accept(candidate, closure_bytes=raw, closure_digest=digest, closure_size=size)
        with candidate.value.workflows.transaction(write=False) as connection:
            before = tuple(connection.execute(
                "SELECT received_at FROM platform_command_receipt_provenance WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone())
            closure_before = tuple(connection.execute(
                "SELECT source_receipt_digest,closure_bytes,closure_digest,closure_size,publication_state "
                "FROM platform_fixed_test_closure_publications WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone())
        candidate.value.clock.now += 1
        _accept(candidate, closure_bytes=raw, closure_digest=digest, closure_size=size)
        with candidate.value.workflows.transaction(write=False) as connection:
            after = tuple(connection.execute(
                "SELECT received_at FROM platform_command_receipt_provenance WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone())
            closure_after = tuple(connection.execute(
                "SELECT source_receipt_digest,closure_bytes,closure_digest,closure_size,publication_state "
                "FROM platform_fixed_test_closure_publications WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone())
        assert after == before
        assert closure_after == closure_before
    finally:
        candidate.value.runtime.close_all()


def test_exact_issuer_envelope_replay_preserves_bytes_digest_and_timestamp(tmp_path):
    candidate = _receipt_candidate(
        tmp_path, accept=False, closure_schema=True, issuer_envelope=True,
    )
    try:
        raw, digest, size = candidate.closure_bytes, candidate.closure_digest, candidate.closure_size
        _accept(candidate, closure_bytes=raw, closure_digest=digest, closure_size=size)
        with candidate.value.workflows.transaction(write=False) as connection:
            received_before = connection.execute(
                "SELECT received_at FROM platform_command_receipt_provenance WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone()[0]
            closure_before = tuple(connection.execute(
                "SELECT source_receipt_digest,closure_bytes,closure_digest,closure_size,publication_state "
                "FROM platform_fixed_test_closure_publications WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone())
        candidate.value.clock.now += 1
        _accept(candidate, closure_bytes=raw, closure_digest=digest, closure_size=size)
        with candidate.value.workflows.transaction(write=False) as connection:
            received_after = connection.execute(
                "SELECT received_at FROM platform_command_receipt_provenance WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone()[0]
            closure_after = tuple(connection.execute(
                "SELECT source_receipt_digest,closure_bytes,closure_digest,closure_size,publication_state "
                "FROM platform_fixed_test_closure_publications WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone())
        assert received_after == received_before
        assert closure_after == closure_before
        assert closure_after[1:4] == (raw, digest, size)
    finally:
        candidate.value.runtime.close_all()


def test_issuer_envelope_drift_is_rejected_as_replay_conflict(tmp_path):
    candidate = _receipt_candidate(
        tmp_path, accept=False, closure_schema=True, issuer_envelope=True,
    )
    try:
        raw, digest, size = candidate.closure_bytes, candidate.closure_digest, candidate.closure_size
        _accept(candidate, closure_bytes=raw, closure_digest=digest, closure_size=size)
        drifted_issued = replace(
            candidate.closure_issued,
            issuer_provenance=replace(
                candidate.closure_issued.issuer_provenance,
                issuer_id="receipt-replay-other-controller",
            ),
        )
        drifted = drifted_issued.canonical_bytes
        drifted_digest = hashlib.sha256(drifted).hexdigest()
        drifted_size = len(drifted)
        with pytest.raises(CommandRepositoryError, match="workflow_fixed_test_receipt_conflict"):
            _accept(
                candidate,
                closure_bytes=drifted,
                closure_digest=drifted_digest,
                closure_size=drifted_size,
            )
        with candidate.value.workflows.transaction(write=False) as connection:
            persisted = tuple(connection.execute(
                "SELECT closure_bytes,closure_digest,closure_size FROM "
                "platform_fixed_test_closure_publications WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone())
        assert persisted == (raw, digest, size)
    finally:
        candidate.value.runtime.close_all()


def test_unknown_closure_publication_keeps_occupancy_and_never_authorizes_settlement(tmp_path):
    candidate = _receipt_candidate(tmp_path, accept=False, closure_schema=True)
    try:
        raw, digest, size = _closure_material(candidate)
        tables = (
            "workflow_budget_reservations", "workflow_dag_root_reservations",
            "capability_reservations", "workflow_dag_writer_leases", "workflow_runs",
            "workflow_events",
        )
        with candidate.value.workflows.transaction(write=False) as connection:
            before = tuple(
                (table, tuple(tuple(row) for row in connection.execute(
                    f"SELECT * FROM {table} ORDER BY rowid")))
                for table in tables
            )
        _accept(candidate, closure_bytes=raw, closure_digest=digest, closure_size=size,
                publication_state="unknown")
        with candidate.value.workflows.transaction(write=False) as connection:
            state = connection.execute(
                "SELECT publication_state FROM platform_fixed_test_closure_publications WHERE command_id=?",
                (candidate.command["command_id"],),
            ).fetchone()[0]
            assert state == "unknown"
            after = tuple(
                (table, tuple(tuple(row) for row in connection.execute(
                    f"SELECT * FROM {table} ORDER BY rowid")))
                for table in tables
            )
            assert after == before
    finally:
        candidate.value.runtime.close_all()
