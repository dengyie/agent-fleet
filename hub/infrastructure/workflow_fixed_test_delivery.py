"""Schema-2 fixed-test historical publication consumer.

This dedicated consumer binds a reader-21 admitted context to the original
signed Command and terminal Node result, then records report/JUnit references
in the caller-owned writer transaction. ArtifactStore access is performed by
``prepare`` before that transaction. It never creates a Run or provider usage
event and never releases admission occupancy.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, Literal

from fleet_core.platform_command import (
    args_hash,
    canonical_command_bytes,
    verify_command,
)
from fleet_core.workflow.contract import (
    parse_contract,
    parse_resolved,
    reference_values,
)
from fleet_core.workflow.contract_types import (
    ArtifactReference,
    CodeRevisionReference,
    NamedReference,
)
from fleet_core.workflow.dag_fixed_test_codec import (
    DagFixedTestRequest,
    DagFixedTestResult,
    parse_dag_fixed_test_result,
)
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestTerminalProof
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import (
    canonical_digest,
    canonical_json,
    digest_value,
    validate_reference,
)
from fleet_core.workflow.validators import revision_payload
from hub.domain.workflow_dag_code_publications import parse_code_publication
from hub.domain.workflow_delivery import (
    DeliveryEvidence,
    DeliveryOutput,
    DeliveryReceipt,
    DeliveryRecord,
)
from hub.infrastructure.workflow_fixed_test_receipt import (
    WorkflowFixedTestReceiptError,
    read_authenticated_fixed_test_receipt,
)
from hub.infrastructure.workflow_fixed_test_schema import (
    inspect_optional_schema_in_writer,
    read_contexts_in_writer,
)
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)
from hub.platform.artifact_lock import artifact_snapshot_barrier
from hub.platform.artifacts import ArtifactStore


class WorkflowFixedTestDeliveryError(WorkflowValidationError):
    """Bounded fixed-test delivery failures."""


@dataclass(frozen=True, slots=True)
class FixedTestDeliveryRequest:
    """Caller-facing scope; candidate DTO values never supply authority."""

    owner_id: str
    workspace_id: str
    workflow_id: str
    step_key: str
    generation: int
    context_digest: str
    source_subject_digest: str
    source_revision: CodeRevisionReference
    terminal_proof: DagFixedTestTerminalProof
    record: DeliveryRecord

    def __post_init__(self) -> None:
        for value in (self.owner_id, self.workspace_id, self.workflow_id, self.step_key):
            try:
                validate_reference(value)
            except (WorkflowValidationError, TypeError, ValueError) as exc:
                raise WorkflowFixedTestDeliveryError("invalid_dag_fixed_test_delivery_request") from exc
        if type(self.generation) is not int or type(self.generation) is bool or not 1 <= self.generation <= 9007199254740991:
            raise WorkflowFixedTestDeliveryError("invalid_dag_fixed_test_delivery_request")
        try:
            digest_value(self.context_digest)
            digest_value(self.source_subject_digest)
        except WorkflowValidationError as exc:
            raise WorkflowFixedTestDeliveryError("invalid_dag_fixed_test_delivery_request") from exc
        if type(self.source_revision) is not CodeRevisionReference:
            raise WorkflowFixedTestDeliveryError("invalid_dag_fixed_test_delivery_request")
        if type(self.terminal_proof) is not DagFixedTestTerminalProof:
            raise WorkflowFixedTestDeliveryError("invalid_dag_fixed_test_delivery_request")
        if (self.terminal_proof.context_digest != self.context_digest
                or self.terminal_proof.terminal_reason != "completed"):
            raise WorkflowFixedTestDeliveryError("dag_fixed_test_delivery_proof_conflict")
        if type(self.record) is not DeliveryRecord:
            raise WorkflowFixedTestDeliveryError("invalid_dag_fixed_test_delivery_request")
        if self.record.subject_digest != self.source_subject_digest:
            raise WorkflowFixedTestDeliveryError("dag_fixed_test_delivery_subject_conflict")
        if {item.output_key for item in self.record.outputs} != {"junit", "test_report"}:
            raise WorkflowFixedTestDeliveryError("dag_fixed_test_delivery_outputs_conflict")


@dataclass(frozen=True, slots=True)
class PreparedFixedTestDelivery:
    """Verified immutable facts prepared outside the SQLite writer."""

    request: FixedTestDeliveryRequest
    command_id: str
    command_signature: str
    command_arguments_digest: str
    command_result_digest: str
    result: DagFixedTestResult
    record: DeliveryRecord
    request_digest: str
    source_authority: tuple[tuple[object, ...], ...]
    journal_receipt_digest: str
    _lease: _ArtifactPreparationLease
    _authenticator: bytes


@dataclass(slots=True)
class _ArtifactPreparationLease:
    """Proof that preflight and publication share one ArtifactStore barrier."""

    owner_thread: threading.Thread = field(default_factory=threading.current_thread, init=False)
    owner_process_id: int = field(default_factory=os.getpid, init=False)
    active: bool = True


@dataclass(frozen=True, slots=True)
class FixedTestDeliveryResult:
    """Publication receipt; never an execution grant."""

    receipt: DeliveryReceipt
    execution_authorized: Literal[False] = False


def _fail(code: str) -> None:
    raise WorkflowRepositoryError(code)


def _read_rows(connection: sqlite3.Connection, query: str,
               parameters: tuple[object, ...]) -> list[sqlite3.Row]:
    """Read named columns without changing the caller's row factory."""
    cursor = connection.cursor()
    cursor.row_factory = sqlite3.Row
    try:
        return cursor.execute(query, parameters).fetchall()
    finally:
        cursor.close()


def _canonical_json_object(raw: object, code: str) -> tuple[dict[str, object], bytes]:
    if type(raw) is not str:
        _fail(code)
    try:
        if not 1 <= len(raw.encode("utf-8", errors="strict")) <= 65536:
            _fail(code)
        value = json.loads(raw, object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
    except WorkflowRepositoryError:
        raise
    except (UnicodeError, json.JSONDecodeError, RecursionError, TypeError, ValueError) as exc:
        raise WorkflowRepositoryError(code) from exc
    if type(value) is not dict:
        _fail(code)
    try:
        canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                               allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise WorkflowRepositoryError(code) from exc
    if canonical.decode("utf-8") != raw:
        _fail(code)
    return value, canonical


def _unique_pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            _fail("dag_fixed_test_delivery_command_conflict")
        value[key] = item
    return value


def _reject_constant(_value):
    _fail("dag_fixed_test_delivery_command_conflict")


class WorkflowFixedTestDelivery:
    """Default-off reader-21 delivery participant with original-source checks."""

    def __init__(self, repository: WorkflowRepository, *, artifact_store=None,
                 command_public_key: bytes | None = None, enabled: bool = False) -> None:
        if type(repository) is not WorkflowRepository or type(enabled) is not bool:
            raise WorkflowRepositoryError("dag_fixed_test_delivery_configuration_invalid")
        if artifact_store is not None and type(artifact_store) is not ArtifactStore:
            raise WorkflowRepositoryError("dag_fixed_test_delivery_configuration_invalid")
        if command_public_key is not None and (type(command_public_key) is not bytes or len(command_public_key) != 32):
            raise WorkflowRepositoryError("dag_fixed_test_delivery_configuration_invalid")
        self.repository = repository
        self.artifact_store = artifact_store
        self.command_public_key = command_public_key
        self.enabled = enabled
        self._prepare_key = secrets.token_bytes(32)
        self._active_leases: dict[int, _ArtifactPreparationLease] = {}

    @contextmanager
    def prepare_publication(self, request: FixedTestDeliveryRequest | Callable[[], FixedTestDeliveryRequest]):
        """Hold the ArtifactStore snapshot fence from preflight through publish.

        Callers must acquire their SQLite writer and invoke
        ``publish_in_writer`` (or ``verify_published_in_writer`` for
        settlement) inside this context. The barrier is always acquired before
        opening the database reader/writer, and no ArtifactStore I/O occurs in
        either writer method.
        """
        if not self.enabled:
            _fail("dag_fixed_test_delivery_unavailable")
        self._require_artifact_services()
        lease = _ArtifactPreparationLease()
        try:
            with artifact_snapshot_barrier(self.artifact_store.root):
                self._active_leases[id(lease)] = lease
                if callable(request):
                    request = request()
                yield self._prepare_under_barrier(request, lease)
        finally:
            lease.active = False
            self._active_leases.pop(id(lease), None)

    def prepare(self, request: FixedTestDeliveryRequest) -> PreparedFixedTestDelivery:
        """Compatibility refusal: prepared facts need a held barrier context."""
        del request
        _fail("dag_fixed_test_delivery_barrier_required")

    def _prepare_under_barrier(self, request: FixedTestDeliveryRequest,
                               lease: _ArtifactPreparationLease) -> PreparedFixedTestDelivery:
        """Read original immutable authorities and artifact bytes outside a writer.

        This preflight is a convenience and protects the ArtifactStore/SQLite
        lock boundary. ``publish_in_writer`` re-reads the command and context
        and checks all prepared digests before writing.
        """
        if not self.enabled:
            _fail("dag_fixed_test_delivery_unavailable")
        if type(request) is not FixedTestDeliveryRequest:
            _fail("invalid_dag_fixed_test_delivery_request")
        self._require_artifact_services()
        try:
            with self.repository.transaction(write=False) as connection:
                contexts = read_contexts_in_writer(connection, repository=self.repository,
                    owner_id=request.owner_id, workflow_id=request.workflow_id,
                    step_key=request.step_key, generation=request.generation)
                if len(contexts) != 1:
                    _fail("dag_fixed_test_delivery_context_unavailable")
                context_record = contexts[0]
                command = self._read_command(connection, context_record.command_id, request, context_record.context)
                source_authority = self._prepare_source_authority(connection, request, context_record.context)
        except WorkflowRepositoryError:
            raise
        except Exception as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            raise WorkflowRepositoryError("dag_fixed_test_delivery_authority_unavailable") from exc
        result = self._terminal_result(command, request, context_record.context)
        self._check_source_publication(request, context_record.context)
        outputs = self._publish_artifacts(request, result)
        evidence = DeliveryEvidence("test-report@1", "passed" if result.test_result.passed else "failed",
            "dag-fixed-test:" + canonical_digest({"command_id": result.command_id,
                "context_digest": result.context_digest, "result_digest": result.execution_result_digest}),
            outputs["test_report"].artifact, hashlib.sha256(result.test_result.raw_report).hexdigest())
        record = DeliveryRecord(result.subject_digest, tuple(outputs[key] for key in ("junit", "test_report")),
                                evidence=evidence, source_generation=request.record.source_generation)
        request_digest = canonical_digest({"context_digest": result.context_digest,
            "command_id": result.command_id, "command_result_digest": command["result_digest"],
            "journal_receipt_digest": command["journal_receipt"].receipt_digest,
            "source_revision_digest": result.source_revision_digest, "subject_digest": result.subject_digest,
            "source_generation": request.record.source_generation,
            "source_authority": [list(item) for item in source_authority],
            "outputs": [{"key": item.output_key, "artifact_id": item.artifact.artifact_id,
                         "sha256": item.artifact.sha256, "size": item.artifact.size} for item in record.outputs]})
        authenticator = self._authenticate_prepared(request, result.command_id, command["signature"],
            command["arguments_digest"], command["result_digest"], result, record, request_digest,
            source_authority, command["journal_receipt"].receipt_digest)
        return PreparedFixedTestDelivery(request, result.command_id, command["signature"],
            command["arguments_digest"], command["result_digest"], result, record, request_digest,
            source_authority, command["journal_receipt"].receipt_digest, lease, authenticator)

    def _authenticate_prepared(self, request, command_id, signature, arguments_digest,
                               result_digest, result, record, request_digest,
                               source_authority, journal_receipt_digest) -> bytes:
        evidence = record.evidence
        data = canonical_json({"request": {"owner_id": request.owner_id, "workspace_id": request.workspace_id,
            "workflow_id": request.workflow_id, "step_key": request.step_key, "generation": request.generation,
            "context_digest": request.context_digest, "source_subject_digest": request.source_subject_digest,
            "source_revision": reference_values((NamedReference("source", request.source_revision),))[0],
            "terminal_proof": request.terminal_proof.payload(),
            "record_subject_digest": record.subject_digest,
            "record_source_generation": record.source_generation}, "command_id": command_id,
            "signature": signature, "arguments_digest": arguments_digest, "result_digest": result_digest,
            "result_digest_bytes": hashlib.sha256(result.canonical_bytes).hexdigest(),
            "journal_receipt_digest": journal_receipt_digest,
            "source_authority": [list(item) for item in source_authority], "request_digest": request_digest,
            "evidence": None if evidence is None else {"validator_ref": evidence.validator_ref,
                "result": evidence.result, "source": evidence.source,
                "report": {"artifact_id": evidence.report.artifact_id, "sha256": evidence.report.sha256,
                    "size": evidence.report.size}, "content_digest": evidence.content_digest},
            "outputs": [{"key": item.output_key, "kind": item.kind, "artifact_id": item.artifact.artifact_id,
                "sha256": item.artifact.sha256, "size": item.artifact.size} for item in record.outputs]})
        return hmac.new(self._prepare_key, data, hashlib.sha256).digest()

    def _require_artifact_services(self) -> None:
        if self.artifact_store is None or self.command_public_key is None:
            _fail("dag_fixed_test_delivery_unavailable")

    def _read_command(self, connection: sqlite3.Connection, command_id: str,
                      request: FixedTestDeliveryRequest, context) -> dict[str, object]:
        if self.command_public_key is None:
            _fail("dag_fixed_test_delivery_unavailable")
        if not inspect_optional_schema_in_writer(connection, repository=self.repository):
            _fail("dag_fixed_test_terminal_provenance_unavailable")
        # Bound every stored text field in SQL before decoding it. The reader
        # helper then independently checks the retained signature, original
        # credential acceptance record, exact NodeJournal attestation, and the
        # canonical command/result associations.
        columns = {
            "command_id": 128, "owner_id": 128, "target_node": 128, "action": 128,
            "resource_id": 128, "arguments": 65536, "retry_class": 32, "args_hash": 64,
            "grant_id": 128, "signature": 256, "status": 32, "result": 65536,
            "idempotency_key": 128,
        }
        projections = [f"CASE WHEN typeof({name})='text' AND length(CAST({name} AS BLOB)) "
                       f"BETWEEN 1 AND {maximum} THEN CAST({name} AS BLOB) ELSE NULL END AS {name}"
                       for name, maximum in columns.items()]
        projections.extend((
            "CASE WHEN run_id IS NULL THEN NULL ELSE CAST(run_id AS BLOB) END AS run_id",
            "CASE WHEN typeof(expires_at) IN ('integer','real') THEN expires_at ELSE NULL END AS expires_at",
            "CASE WHEN typeof(updated_at) IN ('integer','real') THEN updated_at ELSE NULL END AS updated_at",
        ))
        cursor = connection.cursor()
        cursor.row_factory = sqlite3.Row
        try:
            rows = cursor.execute("SELECT " + ",".join(projections) +
                                  " FROM main.platform_commands WHERE command_id=? LIMIT 2",
                                  (command_id,)).fetchall()
        finally:
            cursor.close()
        if len(rows) != 1:
            _fail("dag_fixed_test_delivery_command_unavailable")
        row = rows[0]
        decoded: dict[str, object] = {}
        for name in columns:
            value = row[name]
            if name in ("grant_id", "result") and value is None:
                decoded[name] = None
                continue
            if type(value) is not bytes:
                _fail("dag_fixed_test_delivery_command_conflict")
            try:
                decoded[name] = value.decode("utf-8", errors="strict")
            except UnicodeError as exc:
                raise WorkflowRepositoryError("dag_fixed_test_delivery_command_conflict") from exc
        args, args_raw = _canonical_json_object(decoded["arguments"], "dag_fixed_test_delivery_command_conflict")
        if args_hash(args) != decoded["args_hash"]:
            _fail("dag_fixed_test_delivery_command_conflict")
        result, result_raw = _canonical_json_object(decoded["result"], "dag_fixed_test_delivery_terminal_conflict")
        command = {"command_id": decoded["command_id"], "owner_id": decoded["owner_id"],
            "target_node": decoded["target_node"], "action": decoded["action"], "resource_id": decoded["resource_id"],
            "arguments": args, "retry_class": decoded["retry_class"], "expires_at": row["expires_at"],
            "args_hash": decoded["args_hash"], "run_id": None if row["run_id"] is None else row["run_id"].decode("utf-8", errors="strict"),
            "grant_id": decoded["grant_id"], "signature": decoded["signature"],
            "status": decoded["status"], "result": result, "updated_at": row["updated_at"],
            "idempotency_key": decoded["idempotency_key"]}
        if (command["owner_id"], command["target_node"], command["action"], command["resource_id"],
                command["retry_class"], command["run_id"], command["grant_id"], command["idempotency_key"]) != (
                request.owner_id, context.node_id, "tool.workflow.test", request.workspace_id,
                "manual_only", None, None, context.dispatch_token):
            _fail("dag_fixed_test_delivery_command_conflict")
        if not verify_command(command, self.command_public_key):
            _fail("dag_fixed_test_delivery_command_signature_invalid")
        if (type(command["expires_at"]) not in (int, float) or isinstance(command["expires_at"], bool)
                or not math.isfinite(command["expires_at"]) or command["expires_at"] <= 0
                or type(command["signature"]) is not str or type(command["updated_at"]) not in (int, float)
                or isinstance(command["updated_at"], bool) or not math.isfinite(command["updated_at"])):
            _fail("dag_fixed_test_delivery_command_conflict")
        outbox = connection.execute("SELECT event_type,payload,state FROM main.platform_command_outbox "
            "WHERE command_id=? LIMIT 2", (command_id,)).fetchall()
        expected_outbox = json.dumps({"command_id": command_id, "owner_id": request.owner_id,
            "target_node": context.node_id}, sort_keys=True, separators=(",", ":"))
        if (len(outbox) != 1 or (outbox[0]["event_type"], outbox[0]["payload"]) !=
                ("command_queued", expected_outbox) or outbox[0]["state"] not in ("sent", "pending")):
            _fail("dag_fixed_test_delivery_outbox_conflict")
        if command["status"] != "succeeded" or (result.get("state"), result.get("command_id")) != ("succeeded", command_id):
            _fail("dag_fixed_test_delivery_terminal_unavailable")
        payload = result.get("result")
        if type(payload) is not dict:
            _fail("dag_fixed_test_delivery_terminal_conflict")
        try:
            receipt = read_authenticated_fixed_test_receipt(connection, command=command, context=context)
        except WorkflowFixedTestReceiptError as exc:
            code = "dag_fixed_test_terminal_provenance_unavailable" if exc.code.endswith("unavailable") else "dag_fixed_test_terminal_provenance_conflict"
            raise WorkflowRepositoryError(code) from exc
        payload_bytes = canonical_json(payload)
        return {"command": command, "signature": command["signature"],
                "arguments_digest": hashlib.sha256(args_raw).hexdigest(),
                "result_digest": hashlib.sha256(result_raw).hexdigest(),
                "result_payload": payload_bytes, "journal_receipt": receipt}

    def _terminal_result(self, command: dict[str, object], request: FixedTestDeliveryRequest, context) -> DagFixedTestResult:
        try:
            args = command["command"]["arguments"]
            expected_request = DagFixedTestRequest.from_context(context)
            if type(args) is not dict or set(args) != set(expected_request.payload()) | {"_fleet_capability"}:
                _fail("dag_fixed_test_delivery_command_conflict")
            for key, value in expected_request.payload().items():
                if args.get(key) != value:
                    _fail("dag_fixed_test_delivery_command_conflict")
            from fleet_core.capability import freeze
            from fleet_core.capability_execution import CapabilityExecutionContext

            capability = CapabilityExecutionContext.from_snapshot(freeze(args["_fleet_capability"]))
            binding = capability.binding
            if (capability.capability_id, capability.adapter_id, binding.node_id,
                    binding.input_digest, hashlib.sha256(binding.snapshot).hexdigest()) != (
                    "coding.test", "fixed-tests", context.node_id, context.resolved_digest,
                    context.binding_digest):
                _fail("dag_fixed_test_delivery_command_conflict")
            result = parse_dag_fixed_test_result(command["result_payload"], request=expected_request)
        except WorkflowRepositoryError:
            raise
        except (WorkflowValidationError, TypeError, ValueError, KeyError) as exc:
            raise WorkflowRepositoryError("dag_fixed_test_delivery_terminal_conflict") from exc
        proof = result.terminal_proof
        if (result.context_digest, result.workflow_id, result.step_key, result.generation,
                result.dispatch_token, result.node_id, result.node_boot_id, result.physical_resource_key,
                result.qualification_digest, result.subject_digest, proof) != (
                request.context_digest, request.workflow_id, request.step_key, request.generation,
                context.dispatch_token, context.node_id, context.node_boot_id,
                context.physical_resource_key, context.qualification_digest, request.source_subject_digest,
                request.terminal_proof):
            _fail("dag_fixed_test_delivery_terminal_conflict")
        if result.test_result.timed_out or proof.terminal_reason != "completed":
            _fail("dag_fixed_test_delivery_terminal_unavailable")
        expected_command_digest = hashlib.sha256(canonical_command_bytes(command["command"])).hexdigest()
        if (proof.command_digest, proof.args_hash) != (
                expected_command_digest, command["command"]["args_hash"]):
            _fail("dag_fixed_test_delivery_terminal_conflict")
        source_revision_digest = canonical_digest(revision_payload(request.source_revision))
        if result.source_revision_digest != source_revision_digest:
            _fail("dag_fixed_test_delivery_source_conflict")
        return result

    def _source_rows(self, connection: sqlite3.Connection, request: FixedTestDeliveryRequest,
                     context) -> tuple[tuple[object, ...], ...]:
        """Read retained source pins using their historical generation keys."""
        if (context.source_input.reference != request.source_revision
                or context.source_subject_digest != request.source_subject_digest):
            _fail("dag_fixed_test_delivery_source_conflict")
        rows: list[tuple[object, ...]] = []
        for pin in context.producer_pins:
            steps = _read_rows(connection, "SELECT state,subject_digest FROM main.workflow_steps "
                "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=? LIMIT 2",
                (request.owner_id, request.workspace_id, request.workflow_id,
                 pin.step_key, pin.generation))
            if len(steps) != 1 or steps[0]["state"] != "succeeded":
                _fail("dag_fixed_test_delivery_source_conflict")
            output = _read_rows(connection, "SELECT artifact_id,sha256,size FROM main.workflow_artifact_refs "
                "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=? "
                "AND output_key=? LIMIT 2", (request.owner_id, request.workspace_id, request.workflow_id,
                 pin.step_key, pin.generation, "output:" + pin.output_key))
            if len(output) != 1:
                _fail("dag_fixed_test_delivery_source_conflict")
            published = ArtifactReference(output[0]["artifact_id"], output[0]["sha256"], output[0]["size"])
            encoded_pin = canonical_json(reference_values((NamedReference(pin.ref_key, pin.reference),))[0]).decode("utf-8")
            rows.append((pin.ref_key, pin.step_key, pin.generation, pin.output_key,
                         steps[0]["subject_digest"], published.artifact_id, published.sha256,
                         published.size, encoded_pin))
        return tuple(rows)

    def _prepare_source_authority(self, connection: sqlite3.Connection, request: FixedTestDeliveryRequest,
                                  context) -> tuple[tuple[object, ...], ...]:
        """Read historical producer rows and verify their original-store bytes."""
        pins = {(pin.ref_key, pin.step_key, pin.generation, pin.output_key): pin
                for pin in context.producer_pins}
        source_pin = next((pin for pin in context.producer_pins
                           if pin.ref_key == context.source_input.ref_key), None)
        if request.record.source_generation != (source_pin.generation if source_pin else None):
            _fail("dag_fixed_test_delivery_source_conflict")
        source_rows = self._source_rows(connection, request, context)
        source_row = next((row for row in source_rows if row[0] == context.source_input.ref_key), None)
        if source_row is not None:
            if source_row[4] != request.source_subject_digest:
                _fail("dag_fixed_test_delivery_source_conflict")
        elif canonical_digest({"schema_version": 1, "kind": "dag-fixed-test-external-source",
                "source": reference_values((NamedReference(context.source_input.ref_key, request.source_revision),))[0]}) != request.source_subject_digest:
            _fail("dag_fixed_test_delivery_source_conflict")
        for row in source_rows:
            ref_key, step_key, generation, output_key = row[:4]
            pin = pins[(ref_key, step_key, generation, output_key)]
            published = ArtifactReference(row[5], row[6], row[7])
            if type(pin.reference) is ArtifactReference:
                if published != pin.reference:
                    _fail("dag_fixed_test_delivery_source_conflict")
                self._verify_artifact(published, request.owner_id, request.workspace_id)
            elif type(pin.reference) is CodeRevisionReference:
                # A code-revision output has a separate immutable publication
                # envelope and source bundle. Compare both to the historical
                # revision pin; never select the producer's current head.
                raw = self._verify_artifact(published, request.owner_id, request.workspace_id)
                try:
                    producer_rows = connection.execute("SELECT contract_snapshot FROM main.workflow_steps "
                        "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=? LIMIT 2",
                        (request.owner_id, request.workspace_id, request.workflow_id,
                         pin.step_key, pin.generation)).fetchall()
                    if len(producer_rows) != 1 or type(producer_rows[0]["contract_snapshot"]) not in (bytes, str):
                        _fail("dag_fixed_test_delivery_source_conflict")
                    snapshot = producer_rows[0]["contract_snapshot"]
                    contract = parse_contract(snapshot if type(snapshot) is bytes else snapshot.encode("utf-8"))
                    spec = next((item for item in contract.output_specs if item.output_key == pin.output_key), None)
                    if spec is None or spec.kind != "code_revision":
                        _fail("dag_fixed_test_delivery_source_conflict")
                    revision = parse_code_publication(raw, spec)
                    if revision != pin.reference:
                        _fail("dag_fixed_test_delivery_source_conflict")
                except (UnicodeDecodeError, WorkflowValidationError, TypeError, ValueError) as exc:
                    raise WorkflowRepositoryError("dag_fixed_test_delivery_source_conflict") from exc
                self._verify_artifact(pin.reference.source_bundle, request.owner_id, request.workspace_id)
            else:
                _fail("dag_fixed_test_delivery_source_conflict")
        return source_rows

    def _recheck_source_authority(self, connection: sqlite3.Connection, request: FixedTestDeliveryRequest,
                                  context, prepared: PreparedFixedTestDelivery) -> None:
        """Compare historical source metadata in-writer without artifact I/O."""
        if self._source_rows(connection, request, context) != prepared.source_authority:
            _fail("dag_fixed_test_delivery_source_conflict")

    def _check_source_publication(self, request: FixedTestDeliveryRequest, context) -> None:
        if self.artifact_store is None:
            _fail("dag_fixed_test_delivery_unavailable")
        revision = context.source_input.reference
        if revision != request.source_revision or context.source_subject_digest != request.source_subject_digest:
            _fail("dag_fixed_test_delivery_source_conflict")
        # Validate the bundle manifest/content directly through the original
        # owner-scoped ArtifactStore. Candidate producer pins remain frozen in
        # the context and cannot be replaced with a current producer head.
        bundle = revision.source_bundle
        self._verify_artifact(bundle, request.owner_id, request.workspace_id)
        for evidence in request.terminal_proof.closure_evidence:
            self._verify_artifact(evidence, request.owner_id, request.workspace_id)

    def _verify_artifact(self, reference: ArtifactReference, owner: str, workspace: str) -> bytes:
        try:
            manifest = self.artifact_store.get(owner, workspace, reference.artifact_id)
            if (type(manifest) is not dict or (manifest.get("artifact_id"), manifest.get("owner_id"),
                    manifest.get("workspace_id"), manifest.get("sha256"), manifest.get("size")) != (
                    reference.artifact_id, owner, workspace, reference.sha256, reference.size)):
                _fail("dag_fixed_test_delivery_artifact_conflict")
            raw = self.artifact_store.read(owner, workspace, reference.artifact_id)
        except WorkflowRepositoryError:
            raise
        except Exception as exc:
            raise WorkflowRepositoryError("dag_fixed_test_delivery_artifact_unavailable") from exc
        if type(raw) is not bytes or len(raw) != reference.size or hashlib.sha256(raw).hexdigest() != reference.sha256:
            _fail("dag_fixed_test_delivery_artifact_conflict")
        return raw

    def _publish_artifacts(self, request: FixedTestDeliveryRequest,
                           result: DagFixedTestResult) -> dict[str, DeliveryOutput]:
        if self.artifact_store is None:
            _fail("dag_fixed_test_delivery_unavailable")
        expected_bytes = {"junit": result.test_result.junit, "test_report": result.test_result.raw_report}
        supplied = {item.output_key: item for item in request.record.outputs}
        if set(supplied) != set(expected_bytes):
            _fail("dag_fixed_test_delivery_outputs_conflict")
        prepared: dict[str, DeliveryOutput] = {}
        for key, raw in expected_bytes.items():
            candidate = supplied[key]
            if candidate.kind != "artifact":
                _fail("dag_fixed_test_delivery_outputs_conflict")
            # A caller-supplied artifact ref is only acceptable when the
            # original store proves the bytes are exactly the authenticated
            # Node result. This consumer does not invent artifact identifiers.
            actual = self._verify_artifact(candidate.artifact, request.owner_id, request.workspace_id)
            if actual != raw:
                _fail("dag_fixed_test_delivery_artifact_conflict")
            prepared[key] = DeliveryOutput(key, "artifact", candidate.artifact)
        if prepared["test_report"].artifact.sha256 != result.test_result.report_hash:
            _fail("dag_fixed_test_delivery_report_conflict")
        return prepared

    def publish_in_writer(self, connection: sqlite3.Connection, request: FixedTestDeliveryRequest, *,
                          prepared: PreparedFixedTestDelivery | None = None,
                          now: float) -> FixedTestDeliveryResult:
        """Recheck prepared facts and atomically record one immutable receipt."""
        if not self.enabled:
            _fail("dag_fixed_test_delivery_unavailable")
        # The old DTO-only call shape intentionally remains a refusal. A
        # writer cannot authenticate terminal bytes or ArtifactStore manifests
        # from the candidate request alone; callers must perform ``prepare``
        # first so the publication is generation pinned.
        if prepared is None:
            _fail("dag_fixed_test_delivery_unavailable")
        if (type(request) is not FixedTestDeliveryRequest or type(prepared) is not PreparedFixedTestDelivery
                or prepared.request != request or type(now) not in (int, float) or isinstance(now, bool)
                or not math.isfinite(now) or not 0 <= now <= 253402300799):
            _fail("invalid_dag_fixed_test_delivery_transaction")
        self._require_preparation_barrier(connection, prepared)
        with self.repository._connection(connection) as writer:
            context = self._verify_prepared_in_writer(writer, prepared)
            prior = self._published(writer, prepared, context, required=False)
            if prior is not None:
                return prior
            return self._publish(writer, prepared, context, now=float(now))

    def verify_published_in_writer(self, connection: sqlite3.Connection,
                                   prepared: PreparedFixedTestDelivery) -> FixedTestDeliveryResult:
        """Re-read original publication authority on the caller's writer.

        Settlement uses this read-only method while the preparation barrier
        remains active. It performs no filesystem I/O, publication, or budget
        mutation. DTO-only or another consumer instance's facts cannot pass.
        """
        context = self._verify_prepared_in_writer(connection, prepared)
        return self._published(connection, prepared, context, required=True)

    def _require_preparation_barrier(self, connection, prepared):
        """Reject transferred leases before touching the caller's writer.

        Keeping the actual Thread object prevents thread identifier reuse from
        inheriting authority. A fork retains Python objects but changes the
        process identity; its copy cannot own the parent's held barrier.
        """
        if not self.enabled:
            _fail("dag_fixed_test_delivery_unavailable")
        if (type(connection) is not sqlite3.Connection or not connection.in_transaction
                or type(prepared) is not PreparedFixedTestDelivery
                or type(prepared._lease) is not _ArtifactPreparationLease or prepared._lease.active is not True
                or prepared._lease.owner_thread is not threading.current_thread()
                or prepared._lease.owner_process_id != os.getpid()
                or self._active_leases.get(id(prepared._lease)) is not prepared._lease):
            _fail("dag_fixed_test_delivery_barrier_required")

    def _verify_prepared_in_writer(self, connection, prepared):
        self._require_preparation_barrier(connection, prepared)
        request = prepared.request
        if type(request) is not FixedTestDeliveryRequest:
            _fail("invalid_dag_fixed_test_delivery_request")
        self._require_artifact_services()
        if not inspect_optional_schema_in_writer(connection, repository=self.repository):
            _fail("dag_fixed_test_delivery_schema_required")
        contexts = read_contexts_in_writer(connection, repository=self.repository,
            owner_id=request.owner_id, workflow_id=request.workflow_id,
            step_key=request.step_key, generation=request.generation)
        if len(contexts) != 1:
            _fail("dag_fixed_test_delivery_context_unavailable")
        record = contexts[0]
        context = record.context
        if (record.workspace_id, record.context.context_digest, record.command_id) != (
                request.workspace_id, request.context_digest, prepared.command_id):
            _fail("dag_fixed_test_delivery_context_conflict")
        if record.terminal_proof not in (None, request.terminal_proof):
            _fail("dag_fixed_test_delivery_proof_conflict")
        current = self._read_command(connection, record.command_id, request, context)
        current_result = self._terminal_result(current, request, context)
        if (current["signature"], current["arguments_digest"], current["result_digest"],
                current["journal_receipt"].receipt_digest,
                current_result.canonical_bytes) != (prepared.command_signature, prepared.command_arguments_digest,
                prepared.command_result_digest, prepared.journal_receipt_digest, prepared.result.canonical_bytes):
            _fail("dag_fixed_test_delivery_terminal_conflict")
        self._step_and_source(connection, request, context)
        self._recheck_source_authority(connection, request, context, prepared)
        expected_authenticator = self._authenticate_prepared(request, prepared.command_id,
            prepared.command_signature, prepared.command_arguments_digest, prepared.command_result_digest,
            prepared.result, prepared.record, prepared.request_digest,
            prepared.source_authority, prepared.journal_receipt_digest)
        if not hmac.compare_digest(expected_authenticator, prepared._authenticator):
            _fail("dag_fixed_test_delivery_preparation_invalid")
        if (prepared.record.outputs != tuple(sorted(request.record.outputs, key=lambda item: item.output_key))
                or prepared.record.source_generation != request.record.source_generation
                or prepared.record.subject_digest != request.source_subject_digest):
            _fail("dag_fixed_test_delivery_preparation_invalid")
        return context

    @staticmethod
    def _evidence_key(prepared):
        evidence = prepared.record.evidence
        if evidence is None:
            _fail("dag_fixed_test_delivery_evidence_required")
        return "ev:" + canonical_digest({"step": prepared.request.step_key,
            "generation": prepared.request.generation, "validator": evidence.validator_ref})

    @staticmethod
    def _evidence_values(prepared):
        request, record, evidence = prepared.request, prepared.record, prepared.record.evidence
        if evidence is None:
            _fail("dag_fixed_test_delivery_evidence_required")
        return (request.workspace_id, request.step_key, request.generation, record.subject_digest,
                evidence.validator_ref, evidence.source, evidence.result, evidence.report.artifact_id,
                evidence.report.sha256, evidence.report.size, evidence.content_digest, 1)

    def _published(self, connection, prepared, context, *, required):
        request = prepared.request
        prior = _read_rows(connection, "SELECT workspace_id,request_digest,receipt FROM main.workflow_operations "
            "WHERE owner_id=? AND workflow_id=? AND client_token=? LIMIT 2",
            (request.owner_id, request.workflow_id, self._operation_token(context)))
        if not prior:
            if required:
                _fail("dag_fixed_test_delivery_publication_unavailable")
            return None
        if (len(prior) != 1 or prior[0]["workspace_id"] != request.workspace_id
                or prior[0]["request_digest"] != prepared.request_digest
                or type(prior[0]["receipt"]) is not bytes or len(prior[0]["receipt"]) > 16384):
            _fail("idempotency_conflict")
        receipt = self._decode_receipt(prior[0]["receipt"])
        if (receipt.subject_digest, receipt.outputs, receipt.evidence_key) != (
                prepared.record.subject_digest, prepared.record.outputs, self._evidence_key(prepared)):
            _fail("dag_fixed_test_delivery_publication_conflict")
        outputs = _read_rows(connection, "SELECT output_key,artifact_id,sha256,size FROM main.workflow_artifact_refs "
            "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=? "
            "AND output_key LIKE 'output:%' ORDER BY output_key LIMIT 17",
            (request.owner_id, request.workspace_id, request.workflow_id, request.step_key,
             request.generation))
        expected_outputs = [("output:" + item.output_key, item.artifact.artifact_id,
                             item.artifact.sha256, item.artifact.size) for item in prepared.record.outputs]
        if [tuple(row) for row in outputs] != sorted(expected_outputs):
            _fail("dag_fixed_test_delivery_publication_conflict")
        evidence_prior = _read_rows(connection, "SELECT workspace_id,step_key,generation,subject_digest,validator_ref,source,"
            "result,report_artifact_id,report_hash,report_size,content_digest,is_current "
            "FROM main.workflow_evidence WHERE owner_id=? AND workflow_id=? AND evidence_key=? LIMIT 2",
            (request.owner_id, request.workflow_id, receipt.evidence_key))
        if len(evidence_prior) != 1 or tuple(evidence_prior[0]) != self._evidence_values(prepared):
            _fail("dag_fixed_test_delivery_publication_conflict")
        step = self._step_and_source(connection, request, context)
        if step["subject_digest"] != prepared.record.subject_digest:
            _fail("dag_fixed_test_delivery_publication_conflict")
        return FixedTestDeliveryResult(receipt)

    def _publish(self, connection, prepared, context, *, now):
        request, outputs = prepared.request, prepared.record.outputs
        evidence, evidence_key = prepared.record.evidence, self._evidence_key(prepared)
        # Conflicts are checked before the first write, and the enclosing
        # repository savepoint protects every mutation including inbox/event
        # projections without committing or rolling back caller prior writes.
        for output in outputs:
            previous = connection.execute("SELECT 1 FROM main.workflow_artifact_refs WHERE owner_id=? "
                "AND workflow_id=? AND step_key=? AND generation=? AND output_key=? LIMIT 1",
                (request.owner_id, request.workflow_id, request.step_key, request.generation,
                 "output:" + output.output_key)).fetchone()
            if previous is not None:
                _fail("output_conflict")
        if connection.execute("SELECT 1 FROM main.workflow_evidence WHERE owner_id=? AND workflow_id=? "
                "AND evidence_key=? LIMIT 1", (request.owner_id, request.workflow_id, evidence_key)).fetchone():
            _fail("evidence_conflict")
        for output in outputs:
            connection.execute("INSERT INTO main.workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)",
                (request.owner_id, request.workspace_id, request.workflow_id, request.step_key,
                 request.generation, "output:" + output.output_key, output.artifact.artifact_id,
                 output.artifact.sha256, output.artifact.size))
        connection.execute("INSERT INTO main.workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
            (request.owner_id, request.workspace_id, request.workflow_id, request.step_key,
             request.generation, evidence_key, evidence.validator_ref, prepared.record.subject_digest,
             evidence.source, evidence.result, evidence.report.artifact_id, evidence.report.sha256,
             evidence.report.size, evidence.content_digest, now))
        connection.execute("UPDATE main.workflow_steps SET subject_digest=?,updated_at=? "
            "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
            (prepared.record.subject_digest, now, request.owner_id, request.workspace_id, request.workflow_id,
             request.step_key, request.generation))
        connection.execute("UPDATE main.workflow_runs SET revision=revision+1,next_poll_at=?,updated_at=?,"
            "delivery_digest=NULL,acceptance_state=CASE WHEN acceptance_required=1 THEN 'pending' ELSE 'not_requested' END "
            "WHERE owner_id=? AND workspace_id=? AND workflow_id=?",
            (now, now, request.owner_id, request.workspace_id, request.workflow_id))
        workflow = connection.execute("SELECT revision FROM main.workflow_runs WHERE owner_id=? "
            "AND workspace_id=? AND workflow_id=? LIMIT 2",
            (request.owner_id, request.workspace_id, request.workflow_id)).fetchall()
        if len(workflow) != 1 or type(workflow[0][0]) is not int or workflow[0][0] < 1:
            _fail("dag_fixed_test_delivery_workflow_conflict")
        receipt = DeliveryReceipt(workflow[0][0], prepared.record.subject_digest, outputs, evidence_key)
        receipt_bytes = canonical_json({"revision": receipt.revision, "subject_digest": receipt.subject_digest,
            "evidence_key": evidence_key, "outputs": [{"output_key": item.output_key, "kind": item.kind,
                "artifact_id": item.artifact.artifact_id, "sha256": item.artifact.sha256,
                "size": item.artifact.size} for item in outputs]})
        connection.execute("INSERT INTO main.workflow_operations VALUES(?,?,?,?,?,?,?)",
            (request.owner_id, request.workspace_id, request.workflow_id,
             self._operation_token(context), prepared.request_digest, receipt_bytes, now))
        self.repository._event(connection, request.owner_id, request.workflow_id, "step.delivery_recorded",
            {"step_key": request.step_key, "generation": request.generation,
             "subject_digest": prepared.record.subject_digest,
             "output_keys": [item.output_key for item in outputs], "evidence_key": evidence_key}, now)
        self.repository._refresh_owner_queue(connection, request.owner_id)
        return FixedTestDeliveryResult(receipt)

    @staticmethod
    def _step_and_source(connection: sqlite3.Connection, request: FixedTestDeliveryRequest, context):
        # The admitted context freezes producer generation and output refs.
        # Verify the source workflow input envelope and fixed-test step are
        # still present in the original database before recording publication.
        step = _read_rows(connection, "SELECT contract_snapshot,resolved_snapshot,resolved_digest,subject_digest,is_current,state "
            "FROM main.workflow_steps WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=? LIMIT 2",
            (request.owner_id, request.workspace_id, request.workflow_id, request.step_key, request.generation))
        if len(step) != 1 or step[0]["is_current"] != 1:
            _fail("dag_fixed_test_delivery_step_conflict")
        if (context.source_subject_digest, context.source_input.reference) != (
                request.source_subject_digest, request.source_revision):
            _fail("dag_fixed_test_delivery_source_conflict")
        # Admission may precede delivery, so a NULL step subject is valid.
        if (step[0]["resolved_digest"] != context.resolved_digest
                or step[0]["subject_digest"] not in (None, request.source_subject_digest)):
            _fail("dag_fixed_test_delivery_source_conflict")
        try:
            contract = parse_contract(bytes(step[0]["contract_snapshot"]))
            raw = bytes(step[0]["resolved_snapshot"])
            if hashlib.sha256(raw).hexdigest() != context.resolved_digest:
                _fail("dag_fixed_test_delivery_source_conflict")
            # Resolved contracts use the shared strict parser. Historical
            # producer generations are independently frozen in the context.
            resolved = parse_resolved(raw)
            source = next((item.reference for item in resolved.contract.input_refs
                           if item.ref_key == context.source_input.ref_key), None)
            if source != request.source_revision:
                _fail("dag_fixed_test_delivery_source_conflict")
            if "test-report@1" not in {f"{item.id}@{item.revision}" for item in contract.validator_refs}:
                _fail("validator_not_declared")
            specs = {item.output_key: item for item in contract.output_specs}
            for output in request.record.outputs:
                spec = specs.get(output.output_key)
                if (spec is None or spec.kind != "artifact" or not spec.required
                        or spec.max_bytes is not None and output.artifact.size > spec.max_bytes):
                    _fail("output_not_declared")
        except WorkflowRepositoryError:
            raise
        except (WorkflowValidationError, TypeError, ValueError, AttributeError, StopIteration) as exc:
            raise WorkflowRepositoryError("dag_fixed_test_delivery_source_conflict") from exc
        return step[0]

    @staticmethod
    def _operation_token(context) -> str:
        return "delivery:" + canonical_digest({"token": context.dispatch_token, "operation": "fixed_test"})

    @staticmethod
    def _decode_receipt(raw: bytes) -> DeliveryReceipt:
        try:
            if type(raw) is not bytes or not 1 <= len(raw) <= 16384:
                _fail("invalid_delivery_receipt")
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
                               parse_constant=_reject_constant)
            if (type(value) is not dict or set(value) != {"revision", "subject_digest", "outputs", "evidence_key"}
                    or type(value["revision"]) is not int or not 1 <= value["revision"] <= 9007199254740991
                    or type(value["outputs"]) is not list or len(value["outputs"]) != 2
                    or canonical_json(value) != raw):
                _fail("invalid_delivery_receipt")
            digest_value(value["subject_digest"])
            validate_reference(value["evidence_key"])
            for item in value["outputs"]:
                if type(item) is not dict or set(item) != {"output_key", "kind", "artifact_id", "sha256", "size"}:
                    _fail("invalid_delivery_receipt")
            outputs = tuple(DeliveryOutput(item["output_key"], item["kind"],
                ArtifactReference(item["artifact_id"], item["sha256"], item["size"])) for item in value["outputs"])
            if tuple(item.output_key for item in outputs) != ("junit", "test_report"):
                _fail("invalid_delivery_receipt")
            return DeliveryReceipt(value["revision"], value["subject_digest"], outputs, value["evidence_key"])
        except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError, WorkflowValidationError) as exc:
            raise WorkflowRepositoryError("invalid_delivery_receipt") from exc


__all__ = [
    "FixedTestDeliveryRequest",
    "FixedTestDeliveryResult",
    "PreparedFixedTestDelivery",
    "WorkflowFixedTestDelivery",
    "WorkflowFixedTestDeliveryError",
]
