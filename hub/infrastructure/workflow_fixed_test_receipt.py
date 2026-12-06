"""Authenticated original-command receipt storage; no execution or settlement."""
from __future__ import annotations

import hashlib
import math
import sqlite3

from fleet_core.capability import CapabilityError
from fleet_core.capability_execution import (
    CAPABILITY_ARGUMENT,
    CapabilityExecutionContext,
)
from fleet_core.platform_command import (
    args_hash,
    canonical_command_bytes,
    verify_command,
)
from fleet_core.workflow.dag_fixed_test_closure import DagFixedTestClosureError
from fleet_core.workflow.dag_fixed_test_codec import (
    DagFixedTestRequest,
    parse_dag_fixed_test_request,
)
from fleet_core.workflow.dag_fixed_test_stopped import parse_dag_fixed_test_outcome
from fleet_core.workflow.dag_fixed_test_contract import DagAdmittedTestContext
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.infrastructure.platform_db_node_auth import node_credential_is_current


class WorkflowFixedTestReceiptError(WorkflowPersistenceError):
    """The original authenticated journal association is unavailable or invalid."""


def _fail(code="workflow_fixed_test_receipt_conflict"):
    raise WorkflowFixedTestReceiptError(code)


def _wire(value):
    from fleet_core.workflow.dag_fixed_test_receipt import DagFixedTestJournalReceipt
    if type(value) is not dict:
        _fail()
    return DagFixedTestJournalReceipt(**value).canonical_bytes


def _rows(connection, sql, parameters=()):
    cursor = connection.cursor()
    try:
        cursor.row_factory = sqlite3.Row
        return cursor.execute(sql, parameters).fetchall()
    finally:
        cursor.close()


def _schema(connection, *, require_closure: bool = False):
    from .workflow_fixed_test_schema import inspect_catalog_schema
    from .workflow_schema import inspect_schema
    if not isinstance(connection, sqlite3.Connection) or not connection.in_transaction:
        _fail("workflow_fixed_test_receipt_unavailable")
    metadata = inspect_schema(connection)
    if metadata is None or metadata["minimum_reader_version"] not in (21, 22, 23, 24):
        return False
    if metadata["minimum_reader_version"] in (22, 23, 24):
        from .workflow_fixed_test_schema import inspect_closure_catalog_schema
        return bool(inspect_closure_catalog_schema(connection))
    if require_closure:
        return False
    return bool(inspect_catalog_schema(connection))


def _execution_witness_schema(connection) -> bool:
    """Inspect the exact reader-24 leaf in the caller's writer transaction."""
    from .workflow_fixed_test_execution_witness_schema import inspect_optional_schema_in_writer
    if not isinstance(connection, sqlite3.Connection) or not connection.in_transaction:
        _fail("workflow_fixed_test_execution_witness_unavailable")
    return inspect_optional_schema_in_writer(connection)


def _digest(value, code="workflow_fixed_test_execution_witness_conflict"):
    if (type(value) is not str or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)):
        _fail(code)
    return value


def is_schema2_fixed_test(command):
    arguments = command.get("arguments")
    return (command.get("action") == "tool.workflow.test" and type(arguments) is dict
            and arguments.get("schema_version") == 2 and type(arguments.get("schema_version")) is int
            and arguments.get("protocol") == "dag-fixed-test")


def _command_row(connection, command_id):
    # Never materialize unbounded/corrupt TEXT from the store. A failed bound
    # becomes NULL, which the decoder rejects before JSON parsing.
    limits = {"command_id": 128, "owner_id": 128, "target_node": 128, "action": 128,
              "resource_id": 128, "arguments": 65536, "retry_class": 32, "args_hash": 64,
              "run_id": 128, "grant_id": 128, "signature": 256, "status": 32, "result": 65536}
    projections = [f'CASE WHEN "{key}" IS NULL THEN NULL '
                   f'WHEN typeof("{key}")=\'text\' AND length(CAST("{key}" AS BLOB)) '
                   f'BETWEEN 1 AND {limit} THEN CAST("{key}" AS BLOB) ELSE X\'\' END AS "{key}"'
                   for key, limit in limits.items()]
    projections += [f'CASE WHEN typeof("{key}") IN (\'integer\',\'real\') THEN "{key}" '
                    f'ELSE NULL END AS "{key}"' for key in ("expires_at", "updated_at")]
    rows = _rows(connection, "SELECT " + ",".join(projections)
                 + " FROM main.platform_commands WHERE command_id=? LIMIT 2", (command_id,))
    if len(rows) != 1:
        _fail("workflow_fixed_test_receipt_unavailable")
    value = dict(rows[0])
    for key in limits:
        raw = value[key]
        if raw is None and key in {"run_id", "grant_id", "result"}:
            continue
        if type(raw) is not bytes or not raw:
            _fail()
        value[key] = raw.decode("utf-8", errors="strict")
    for key in ("arguments", "result"):
        if value[key] is not None:
            from .workflow_fixed_test_schema import _bounded_json
            value[key] = _bounded_json(value[key].encode("utf-8"), maximum=65536)
    return value


def _context(connection, command):
    from .workflow_fixed_test_schema import _text, _text_projection
    names = ("owner_id", "workspace_id", "workflow_id", "step_key", "dispatch_token", "command_id",
             "physical_resource_key", "context_digest", "qualification_digest")
    projections = [_text_projection(name, maximum=128) for name in names]
    projections += [
        "CASE WHEN typeof(generation)='integer' THEN generation ELSE NULL END AS generation",
        ("CASE WHEN typeof(context_snapshot)='blob' AND length(context_snapshot) BETWEEN 1 AND 65536 "
         "THEN context_snapshot ELSE NULL END AS context_snapshot"),
        ("CASE WHEN typeof(qualification_snapshot)='blob' AND length(qualification_snapshot) BETWEEN 1 AND 65536 "
         "THEN qualification_snapshot ELSE NULL END AS qualification_snapshot"),
    ]
    rows = _rows(connection,
        "SELECT " + ",".join(projections) + " FROM main.workflow_fixed_test_contexts "
        "WHERE command_id=? LIMIT 2", (command["command_id"],))
    if len(rows) != 1:
        _fail("workflow_fixed_test_receipt_unavailable")
    row = dict(rows[0])
    for name in names:
        row[name] = _text(row[name], "workflow_fixed_test_receipt_conflict")
    context = DagAdmittedTestContext.parse(row["context_snapshot"])
    from fleet_core.workflow.dag_fixed_test_contract import NodeSandboxQualification
    qualification = NodeSandboxQualification.parse(row["qualification_snapshot"])
    if (context.context_digest != row["context_digest"]
            or qualification.qualification_digest != row["qualification_digest"]
            or (row["owner_id"], row["workspace_id"], row["workflow_id"], row["step_key"], row["generation"],
                row["dispatch_token"], row["command_id"], row["physical_resource_key"]) != (
                context.owner_id, context.workspace_id, context.workflow_id, context.step_key,
                context.generation, context.dispatch_token, command["command_id"], context.physical_resource_key)
            or (qualification.node_id, qualification.node_boot_id, qualification.physical_resource_key,
                qualification.qualification_digest) != (context.node_id, context.node_boot_id,
                context.physical_resource_key, context.qualification_digest)):
        _fail()
    return context


def _validate(command, context, receipt, public_key, status, result):
    from fleet_core.workflow.dag_fixed_test_receipt import dag_fixed_test_result_digest
    if type(context) is not DagAdmittedTestContext:
        _fail()
    expected = DagFixedTestRequest.from_context(context)
    if (not is_schema2_fixed_test(command) or type(public_key) is not bytes or len(public_key) != 32
            or not verify_command(command, public_key)
            or args_hash(command["arguments"]) != command["args_hash"]
            or (command["owner_id"], command["target_node"], command["resource_id"],
                command["retry_class"], command["run_id"], command["grant_id"], command["command_id"]) != (
                    context.owner_id, context.node_id, context.workspace_id, "manual_only", None, None,
                    expected.command_id)):
        _fail()
    payload = dict(command["arguments"])
    payload.pop(CAPABILITY_ARGUMENT, None)
    request = parse_dag_fixed_test_request(canonical_json(payload))
    capability = CapabilityExecutionContext.from_command(command)
    if (request != expected or capability.capability_id != "coding.test" or capability.adapter_id != "fixed-tests"
            or capability.binding.node_id != context.node_id
            or capability.binding.input_digest != context.dispatch_payload_hash
            or hashlib.sha256(capability.binding.snapshot).hexdigest() != context.binding_digest):
        _fail()
    expected_fields = {"command_id": expected.command_id,
        "command_digest": hashlib.sha256(canonical_command_bytes(command)).hexdigest(),
        "args_hash": command["args_hash"], "context_digest": context.context_digest,
        "capability_context_digest": hashlib.sha256(capability.snapshot).hexdigest(),
        "binding_digest": context.binding_digest, "node_id": context.node_id,
        "node_boot_id": context.node_boot_id, "physical_resource_key": context.physical_resource_key,
        "qualification_digest": context.qualification_digest, "workflow_id": context.workflow_id,
        "step_key": context.step_key, "generation": context.generation,
        "dispatch_token": context.dispatch_token, "request_digest": hashlib.sha256(request.canonical_bytes).hexdigest(),
        "journal_state": status, "result_digest": dag_fixed_test_result_digest(result)}
    if status not in {"succeeded", "failed", "unknown"} or any(getattr(receipt, key) != value
                                                   for key, value in expected_fields.items()):
        _fail()
    if type(result) is not dict:
        _fail()
    if (set(result) != {"command_id", "state", "result"}
            or result.get("state") != status or result.get("command_id") != expected.command_id
            or type(result["result"]) is not dict):
        _fail()
    if status == "succeeded":
        parsed = parse_dag_fixed_test_outcome(canonical_json(result["result"]), request=request)
        proof = parsed.terminal_proof
        if (proof.command_digest, proof.args_hash) != (receipt.command_digest, receipt.args_hash):
            _fail()
    return receipt


def _closure_values(*, command, context, receipt, status, result, closure_bytes,
                    closure_digest, closure_size, source_receipt_digest,
                    publication_state):
    """Validate an immutable closure candidate before the first receipt insert."""
    supplied = (closure_bytes, closure_digest, closure_size, source_receipt_digest)
    if all(value is None for value in supplied) and publication_state == "published":
        return None
    if type(publication_state) is not str or publication_state not in {"published", "unknown"}:
        _fail("workflow_fixed_test_closure_publication_invalid")
    if type(closure_bytes) is not bytes or not 1 <= len(closure_bytes) <= 16384:
        _fail("workflow_fixed_test_closure_bytes_invalid")
    if type(closure_digest) is not str or len(closure_digest) != 64 or any(
            char not in "0123456789abcdef" for char in closure_digest):
        _fail("workflow_fixed_test_closure_digest_invalid")
    if type(closure_size) is not int or type(closure_size) is bool or not 1 <= closure_size <= 16384:
        _fail("workflow_fixed_test_closure_size_invalid")
    if closure_size != len(closure_bytes):
        _fail("workflow_fixed_test_closure_size_conflict")
    if hashlib.sha256(closure_bytes).hexdigest() != closure_digest:
        _fail("workflow_fixed_test_closure_digest_conflict")
    if source_receipt_digest is None:
        source_receipt_digest = receipt.receipt_digest
    if type(source_receipt_digest) is not str or source_receipt_digest != receipt.receipt_digest:
        _fail("workflow_fixed_test_closure_receipt_conflict")
    from fleet_core.workflow.dag_fixed_test_closure import (
        validate_closure_against_terminal_proof,
    )
    from fleet_core.workflow.dag_fixed_test_closure_codec import (
        parse_dag_fixed_test_authority_issued_closure_bytes,
        parse_dag_fixed_test_physical_closure_bytes,
    )
    issued = None
    try:
        try:
            issued = parse_dag_fixed_test_authority_issued_closure_bytes(closure_bytes)
            closure = issued.closure
        except (DagFixedTestClosureError, TypeError, ValueError, AttributeError):
            closure = parse_dag_fixed_test_physical_closure_bytes(closure_bytes)
        canonical_bytes = issued.canonical_bytes if issued is not None else closure.canonical_bytes
        if canonical_bytes != closure_bytes:
            _fail("workflow_fixed_test_closure_noncanonical")
    except WorkflowFixedTestReceiptError:
        raise
    except Exception as exc:
        raise WorkflowFixedTestReceiptError("workflow_fixed_test_closure_noncanonical") from exc
    parsed_result = parse_dag_fixed_test_outcome(
        canonical_json(result["result"]), request=DagFixedTestRequest.from_context(context),
    )
    if status != "succeeded" or parsed_result.terminal_proof is None:
        _fail("workflow_fixed_test_closure_terminal_state_conflict")
    if issued is not None:
        from .workflow_fixed_test_closure import (
            validate_schema2_closure_evidence_binding,
        )
        validate_schema2_closure_evidence_binding(
            issued,
            parsed_result.terminal_proof,
            closure_digest=closure_digest,
            closure_size=closure_size,
        )
    try:
        validate_closure_against_terminal_proof(closure, parsed_result.terminal_proof)
    except (DagFixedTestClosureError, WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
        raise WorkflowFixedTestReceiptError("workflow_fixed_test_closure_scope_conflict") from exc
    if (closure.command_id, closure.context_digest, closure.execution_result_digest) != (
            command["command_id"], context.context_digest,
            parsed_result.terminal_proof.execution_result_digest):
        _fail("workflow_fixed_test_closure_scope_conflict")
    if (closure.node_id, closure.physical_resource_key, closure.qualification_digest) != (
            context.node_id, context.physical_resource_key, context.qualification_digest):
        _fail("workflow_fixed_test_closure_scope_conflict")
    return (source_receipt_digest, closure_bytes, closure_digest, closure_size, publication_state)


def validate_execution_witness_binding(*, witness_bytes, witness_digest, witness_size,
        receipt, context, result, closure_bytes, closure_digest, closure_size,
        credential_digest):
    """Validate retained evidence identities without granting execution authority.

    ``result=None`` supports a quarantined restore whose command result has been
    replaced. The immutable receipt, context, closure and witness remain bound;
    the caller separately validates the signed original command and provenance.
    """
    from fleet_core.workflow.dag_fixed_test_closure_codec import (
        parse_dag_fixed_test_authority_issued_closure_bytes,
    )
    from fleet_core.workflow.dag_fixed_test_execution_witness import (
        parse_dag_fixed_test_execution_witness,
    )
    from fleet_core.workflow.dag_fixed_test_receipt import (
        DagFixedTestJournalReceipt, dag_fixed_test_result_digest,
    )
    from fleet_core.workflow.identity import canonical_digest
    from .workflow_fixed_test_closure import validate_schema2_closure_evidence_binding
    try:
        if (type(witness_bytes) is not bytes or not 1 <= len(witness_bytes) <= 24576
                or type(witness_size) is not int or witness_size != len(witness_bytes)
                or hashlib.sha256(witness_bytes).hexdigest() != _digest(witness_digest)
                or type(closure_bytes) is not bytes or not 1 <= len(closure_bytes) <= 16384
                or type(closure_size) is not int or closure_size != len(closure_bytes)
                or hashlib.sha256(closure_bytes).hexdigest() != _digest(closure_digest)
                or type(context) is not DagAdmittedTestContext
                or type(receipt) is not DagFixedTestJournalReceipt):
            _fail("workflow_fixed_test_execution_witness_conflict")
        _digest(credential_digest, "workflow_fixed_test_execution_witness_credential_conflict")
        witness = parse_dag_fixed_test_execution_witness(witness_bytes)
        issued = parse_dag_fixed_test_authority_issued_closure_bytes(closure_bytes)
        context.__post_init__()
        receipt.__post_init__()
        request = DagFixedTestRequest.from_context(context)
        if (witness.canonical_bytes != witness_bytes or issued.canonical_bytes != closure_bytes
                or receipt.journal_state != "succeeded"):
            _fail("workflow_fixed_test_execution_witness_conflict")
        identity, closure = witness.identity, issued.closure
        expected = {
            "command_id": request.command_id, "command_digest": receipt.command_digest,
            "args_hash": receipt.args_hash, "context_digest": context.context_digest,
            "dispatch_token": context.dispatch_token,
            "execution_result_digest": closure.execution_result_digest,
            "node_id": context.node_id, "node_boot_id": context.node_boot_id,
            "credential_digest": credential_digest,
            "source_receipt_digest": canonical_digest(context.source_input.receive_receipt.payload()),
            "physical_resource_key": context.physical_resource_key,
            "qualification_digest": context.qualification_digest,
            "closure_digest": closure_digest, "closure_size": closure_size,
        }
        if any(getattr(identity, key) != value for key, value in expected.items()):
            _fail("workflow_fixed_test_execution_witness_identity_conflict")
        receipt_fields = {
            "command_id": request.command_id, "context_digest": context.context_digest,
            "binding_digest": context.binding_digest, "node_id": context.node_id,
            "node_boot_id": context.node_boot_id, "physical_resource_key": context.physical_resource_key,
            "qualification_digest": context.qualification_digest, "workflow_id": context.workflow_id,
            "step_key": context.step_key, "generation": context.generation,
            "dispatch_token": context.dispatch_token,
            "request_digest": hashlib.sha256(request.canonical_bytes).hexdigest(),
        }
        if any(getattr(receipt, key) != value for key, value in receipt_fields.items()):
            _fail("workflow_fixed_test_execution_witness_receipt_conflict")
        for key in ("command_id", "command_digest", "args_hash", "context_digest", "dispatch_token",
                    "execution_result_digest", "node_id", "node_boot_id", "physical_resource_key",
                    "qualification_digest"):
            if getattr(closure, key) != getattr(identity, key):
                _fail("workflow_fixed_test_execution_witness_closure_conflict")
        facts, issuer, physical = closure.controller_facts, issued.issuer_provenance, witness.physical_stop
        if (physical.controller_scope_id, physical.controller_facts_digest,
                physical.controller_issuer_id, physical.controller_issuer_epoch,
                physical.controller_issuer_digest) != (
                facts.controller_scope_id, facts.digest, issuer.issuer_id,
                issuer.issuer_epoch, issuer.issuer_digest):
            _fail("workflow_fixed_test_execution_witness_issuer_conflict")
        if result is not None:
            if (type(result) is not dict or set(result) != {"command_id", "state", "result"}
                    or result["command_id"] != request.command_id or result["state"] != "succeeded"
                    or type(result["result"]) is not dict
                    or dag_fixed_test_result_digest(result) != receipt.result_digest):
                _fail("workflow_fixed_test_execution_witness_result_conflict")
            parsed = parse_dag_fixed_test_outcome(canonical_json(result["result"]), request=request)
            from fleet_core.workflow.dag_fixed_test_closure import (
                validate_authority_issued_closure_against_terminal_proof,
            )
            validate_authority_issued_closure_against_terminal_proof(issued, parsed.terminal_proof)
            validate_schema2_closure_evidence_binding(issued, parsed.terminal_proof,
                closure_digest=closure_digest, closure_size=closure_size)
            if parsed.terminal_proof.execution_result_digest != identity.execution_result_digest:
                _fail("workflow_fixed_test_execution_witness_result_conflict")
        return witness
    except WorkflowFixedTestReceiptError:
        raise
    except (WorkflowValidationError, TypeError, ValueError, KeyError, AttributeError, RecursionError) as exc:
        raise WorkflowFixedTestReceiptError("workflow_fixed_test_execution_witness_conflict") from exc


def read_execution_witness_qualification_binding(connection, *, context, witness,
        credential_fingerprint, registration_id=None, observation_sequence=None):
    """Read the exact immutable qualification history, independent of current auth."""
    from .workflow_fixed_test_qualification_schema import (
        OBSERVATION_COLUMNS, OBSERVATION_TABLE, ROW_COLUMNS, REGISTRATION_TABLE,
        _projection, _registration, inspect_optional_schema,
    )
    from .workflow_fixed_test_qualification_repository import _observation_from_row
    try:
        if (not isinstance(connection, sqlite3.Connection) or not connection.in_transaction
                or not inspect_optional_schema(connection)):
            _fail("workflow_fixed_test_execution_witness_qualification_unavailable")
        _digest(credential_fingerprint)
        if (registration_id is None) != (observation_sequence is None):
            _fail("workflow_fixed_test_execution_witness_qualification_conflict")
        if registration_id is not None and (
                type(registration_id) is not str or not 1 <= len(registration_id.encode("utf-8")) <= 128
                or type(observation_sequence) is not int or not 1 <= observation_sequence <= 9007199254740991):
            _fail("workflow_fixed_test_execution_witness_qualification_conflict")
        query = (f"SELECT {_projection(ROW_COLUMNS)} FROM main.{REGISTRATION_TABLE} "
                 "WHERE owner_id=? AND workspace_id=? AND registration_digest=?")
        parameters = (context.owner_id, context.workspace_id, context.registration_digest)
        if registration_id is not None:
            query += " AND registration_id=?"
            parameters += (registration_id,)
        records = _rows(connection, query + " LIMIT 2", parameters)
        if len(records) != 1:
            _fail("workflow_fixed_test_execution_witness_qualification_unavailable")
        row = tuple(records[0])
        registration, policy = _registration(row)
        if (registration.registration_digest != context.registration_digest
                or registration.definition_digest != context.definition_digest
                or context.step_key not in registration.step_keys
                or registration.source_alias != context.source_input.ref_key
                or policy.canonical_bytes != context.qualification_snapshot
                or policy.qualification_digest != context.qualification_digest
                or row[6] != witness.physical_stop.controller_issuer_id
                or (policy.node_id, policy.node_boot_id, policy.physical_resource_key) != (
                    context.node_id, context.node_boot_id, context.physical_resource_key)):
            _fail("workflow_fixed_test_execution_witness_qualification_conflict")
        selected = None
        sequence, previous_time = 0, row[10]
        if _rows(connection, f"SELECT 1 FROM main.{OBSERVATION_TABLE} "
                "WHERE owner_id=? AND workspace_id=? AND registration_id=? "
                "AND (typeof(observation_sequence)<>'integer' OR observation_sequence NOT BETWEEN 1 AND 9007199254740991) LIMIT 1",
                row[:3]):
            _fail("workflow_fixed_test_execution_witness_qualification_conflict")
        while True:
            page = _rows(connection,
                f"SELECT {_projection(OBSERVATION_COLUMNS)} FROM main.{OBSERVATION_TABLE} "
                "WHERE owner_id=? AND workspace_id=? AND registration_id=? AND observation_sequence>? "
                "ORDER BY observation_sequence LIMIT 128", (*row[:3], sequence))
            if not page:
                break
            for stored in page:
                observation = _observation_from_row(stored)
                if ((observation.owner_id, observation.workspace_id, observation.registration_id) != row[:3]
                        or observation.observation_sequence != sequence + 1
                        or observation.issuer_id != row[6] or observation.node_id != row[3]
                        or observation.node_boot_id != policy.node_boot_id
                        or observation.qualification_snapshot != policy.canonical_bytes
                        or observation.observed_at < previous_time
                        or not policy.qualified_at <= observation.observed_at < policy.valid_until
                        or (row[12] is not None and observation.observed_at > row[12])):
                    _fail("workflow_fixed_test_execution_witness_qualification_conflict")
                matches = observation.credential_fingerprint == credential_fingerprint
                if observation_sequence is not None:
                    matches = matches and observation.observation_sequence == observation_sequence
                if matches:
                    if selected is not None:
                        _fail("workflow_fixed_test_execution_witness_qualification_ambiguous")
                    selected = observation
                sequence, previous_time = observation.observation_sequence, observation.observed_at
        if selected is None:
            _fail("workflow_fixed_test_execution_witness_qualification_unavailable")
        return registration.registration_id, selected.observation_sequence
    except WorkflowFixedTestReceiptError:
        raise
    except (sqlite3.Error, WorkflowPersistenceError, WorkflowValidationError, TypeError, ValueError,
            KeyError, AttributeError, RecursionError) as exc:
        raise WorkflowFixedTestReceiptError("workflow_fixed_test_execution_witness_qualification_conflict") from exc


def _read(connection, command, context):
    from fleet_core.workflow.dag_fixed_test_receipt import (
        parse_dag_fixed_test_journal_receipt,
    )

    from .workflow_fixed_test_schema import _text, _text_projection
    names = ("command_id", "owner_id", "node_id", "worker_id", "credential_fingerprint", "command_digest",
             "args_hash", "result_digest", "receipt_digest", "status")
    projections = [_text_projection(name, maximum=128) for name in names]
    projections += [
        ("CASE WHEN typeof(received_at)='real' AND received_at BETWEEN 0 AND 253402300799 "
         "THEN received_at ELSE NULL END AS received_at"),
        ("CASE WHEN typeof(command_public_key)='blob' AND length(command_public_key)=32 "
         "THEN command_public_key ELSE NULL END AS command_public_key"),
    ]
    provenance = _rows(connection, "SELECT " + ",".join(projections)
                       + " FROM main.platform_command_receipt_provenance WHERE command_id=? LIMIT 2",
                       (command["command_id"],))
    journal = _rows(connection,
        "SELECT CASE WHEN typeof(receipt_snapshot)='blob' AND length(receipt_snapshot) BETWEEN 1 AND 16384 "
        "THEN receipt_snapshot ELSE NULL END," + _text_projection("receipt_digest", maximum=64)
        + " FROM main.platform_node_journal_receipts "
        "WHERE command_id=? LIMIT 2", (command["command_id"],))
    if len(provenance) != 1 or len(journal) != 1:
        _fail("workflow_fixed_test_receipt_unavailable")
    row = dict(provenance[0])
    for name in names:
        row[name] = _text(row[name], "workflow_fixed_test_receipt_conflict")
    receipt = parse_dag_fixed_test_journal_receipt(journal[0][0])
    journal_digest = _text(journal[0][1], "workflow_fixed_test_receipt_conflict")
    if (type(row["received_at"]) is not float or not math.isfinite(row["received_at"])
            or row["received_at"] != command["updated_at"]
            or type(row["credential_fingerprint"]) is not str or len(row["credential_fingerprint"]) != 64
            or any(char not in "0123456789abcdef" for char in row["credential_fingerprint"])
            or type(row["worker_id"]) is not str or not 1 <= len(row["worker_id"].encode("utf-8")) <= 128
            or (row["owner_id"], row["node_id"], row["command_id"], row["status"], row["command_digest"],
                row["args_hash"], row["result_digest"], row["receipt_digest"], journal_digest) != (
                    context.owner_id, context.node_id, command["command_id"], command["status"],
                    receipt.command_digest, receipt.args_hash, receipt.result_digest,
                    receipt.receipt_digest, receipt.receipt_digest)):
        _fail()
    return _validate(command, context, receipt, row["command_public_key"], command["status"], command["result"])


def read_authenticated_fixed_test_receipt(connection, *, command: dict, context: DagAdmittedTestContext):
    """Read retained authentication evidence; never infer it from command status.

    Credential rotation does not rewrite an original authenticated receipt. The
    writer verified the credential generation while accepting it; this reader
    verifies its retained digest and signed envelope without current auth I/O.
    """
    try:
        if not connection.in_transaction or not _schema(connection):
            _fail("workflow_fixed_test_receipt_unavailable")
        stored = _command_row(connection, command["command_id"])
        if any(stored[key] != command.get(key) for key in stored):
            _fail()
        if _context(connection, stored) != context:
            _fail()
        return _read(connection, stored, context)
    except WorkflowFixedTestReceiptError:
        raise
    except (sqlite3.Error, WorkflowPersistenceError, WorkflowValidationError, CapabilityError, TypeError, ValueError,
            KeyError, AttributeError, RecursionError) as exc:
        raise WorkflowFixedTestReceiptError("workflow_fixed_test_receipt_conflict") from exc


def record_authenticated_fixed_test_receipt(connection, *, command, status, result,
        worker_id, owner_id, node_id, credential_fingerprint, public_key, journal_receipt, now,
        credential_digest=None, replay=False, closure_bytes=None, closure_digest=None, closure_size=None,
        source_receipt_digest=None, publication_state="published",
        execution_witness_bytes=None, execution_witness_digest=None,
        execution_witness_size=None, execution_witness_receipt_digest=None):
    """Participate in the original receipt transaction; never open or commit it."""
    if journal_receipt is None or not is_schema2_fixed_test(command):
        return
    try:
        if not _schema(connection):
            return
        if credential_digest is not None:
            _digest(credential_digest, "workflow_fixed_test_receipt_credential_invalid")
        if ((owner_id, node_id) != (command["owner_id"], command["target_node"])
                or not node_credential_is_current(connection, owner=owner_id, node=node_id,
                                                  fingerprint=credential_fingerprint)):
            _fail("workflow_fixed_test_receipt_credential_revoked")
        from fleet_core.workflow.dag_fixed_test_receipt import (
            parse_dag_fixed_test_journal_receipt,
        )
        receipt = parse_dag_fixed_test_journal_receipt(_wire(journal_receipt))
        context = _context(connection, command)
        _validate(command, context, receipt, public_key, status, result)
        closure = _closure_values(
            command=command, context=context, receipt=receipt, status=status, result=result,
            closure_bytes=closure_bytes, closure_digest=closure_digest,
            closure_size=closure_size, source_receipt_digest=source_receipt_digest,
            publication_state=publication_state,
        )
        witness_supplied = any(value is not None for value in (
            execution_witness_bytes, execution_witness_digest,
            execution_witness_size, execution_witness_receipt_digest))
        witness_schema = _execution_witness_schema(connection)
        witness = None
        qualification_key = None
        if witness_supplied:
            if (not witness_schema or status != "succeeded"
                    or any(value is None for value in (
                        execution_witness_bytes, execution_witness_digest,
                        execution_witness_size, execution_witness_receipt_digest,
                        credential_digest))):
                _fail("workflow_fixed_test_execution_witness_unavailable")
            if _digest(execution_witness_receipt_digest) != receipt.receipt_digest:
                _fail("workflow_fixed_test_execution_witness_receipt_conflict")
            witness = validate_execution_witness_binding(
                witness_bytes=execution_witness_bytes,
                witness_digest=execution_witness_digest,
                witness_size=execution_witness_size,
                receipt=receipt,
                context=context,
                result=result,
                closure_bytes=None if closure is None else closure[1],
                closure_digest=None if closure is None else closure[2],
                closure_size=None if closure is None else closure[3],
                credential_digest=credential_digest,
            )
            qualification_key = read_execution_witness_qualification_binding(
                connection, context=context, witness=witness,
                credential_fingerprint=credential_fingerprint,
            )
        elif witness_schema and status == "succeeded" and not replay:
            _fail("workflow_fixed_test_execution_witness_missing")
        if (closure is None and status == "succeeded"
                and _schema(connection, require_closure=True)):
            _fail("workflow_fixed_test_closure_missing")
        if replay:
            if command["status"] != status or command["result"] != result:
                _fail()
            exists = _rows(connection, "SELECT 1 FROM main.platform_command_receipt_provenance "
                               "WHERE command_id=? LIMIT 1", (command["command_id"],))
            if exists:
                original = _read(connection, command, context)
                if original.canonical_bytes != receipt.canonical_bytes:
                    _fail()
                if witness_schema and status == "succeeded":
                    from .workflow_fixed_test_execution_witness_schema import read_execution_witness_in_writer
                    if not witness_supplied:
                        _fail("workflow_fixed_test_execution_witness_missing")
                    stored = read_execution_witness_in_writer(connection, command_id=command["command_id"])
                    expected = {
                        "command_id": command["command_id"], "witness_bytes": execution_witness_bytes,
                        "witness_digest": execution_witness_digest, "witness_size": execution_witness_size,
                        "receipt_digest": execution_witness_receipt_digest,
                        "credential_fingerprint": credential_fingerprint, "credential_digest": credential_digest,
                        "owner_id": owner_id, "workspace_id": context.workspace_id,
                        "registration_id": qualification_key[0], "observation_sequence": qualification_key[1],
                    }
                    if stored != expected:
                        _fail("workflow_fixed_test_execution_witness_conflict")
                if closure is not None:
                    rows = _rows(connection,
                        "SELECT source_receipt_digest,closure_bytes,closure_digest,closure_size,publication_state "
                        "FROM main.platform_fixed_test_closure_publications WHERE command_id=? LIMIT 2",
                        (command["command_id"],))
                    if len(rows) != 1 or tuple(rows[0]) != tuple(closure):
                        _fail("workflow_fixed_test_closure_conflict")
                elif _schema(connection, require_closure=True):
                    rows = _rows(connection,
                        "SELECT 1 FROM main.platform_fixed_test_closure_publications WHERE command_id=? LIMIT 2",
                        (command["command_id"],))
                    if len(rows) != 1:
                        _fail("workflow_fixed_test_closure_missing")
            elif witness_supplied:
                _fail("workflow_fixed_test_execution_witness_missing")
            # An original terminal row without provenance stays unauthoritative.
            return
        if (type(worker_id) is not str or not 1 <= len(worker_id.encode("utf-8")) <= 128
                or type(now) is not float or not math.isfinite(now)):
            _fail()
        connection.execute("INSERT INTO platform_command_receipt_provenance("
            "command_id,owner_id,node_id,worker_id,credential_fingerprint,received_at,command_digest,"
            "args_hash,result_digest,receipt_digest,status,command_public_key) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (command["command_id"], owner_id, node_id, worker_id, credential_fingerprint, now,
             receipt.command_digest, receipt.args_hash, receipt.result_digest, receipt.receipt_digest, status, public_key))
        connection.execute("INSERT INTO platform_node_journal_receipts VALUES(?,?,?)",
                           (command["command_id"], receipt.canonical_bytes, receipt.receipt_digest))
        if witness is not None:
            try:
                connection.execute(
                    "INSERT INTO platform_fixed_test_execution_witnesses("
                    "command_id,receipt_digest,witness_bytes,witness_digest,witness_size,owner_id,"
                    "workspace_id,registration_id,observation_sequence,credential_fingerprint,credential_digest) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (command["command_id"], receipt.receipt_digest, execution_witness_bytes,
                     execution_witness_digest, execution_witness_size, owner_id, context.workspace_id,
                     qualification_key[0], qualification_key[1], credential_fingerprint, credential_digest),
                )
            except sqlite3.Error as exc:
                raise WorkflowFixedTestReceiptError("workflow_fixed_test_execution_witness_store") from exc
        if closure is not None:
            if not _schema(connection, require_closure=True):
                _fail("workflow_fixed_test_closure_unavailable")
            try:
                connection.execute(
                    "INSERT INTO platform_fixed_test_closure_publications("
                    "command_id,source_receipt_digest,closure_bytes,closure_digest,closure_size,publication_state) "
                    "VALUES(?,?,?,?,?,?)", (command["command_id"], *closure))
            except sqlite3.Error as exc:
                raise WorkflowFixedTestReceiptError("workflow_fixed_test_closure_store") from exc
    except WorkflowFixedTestReceiptError:
        raise
    except (sqlite3.Error, WorkflowPersistenceError, WorkflowValidationError, CapabilityError, TypeError, ValueError,
            KeyError, AttributeError, RecursionError) as exc:
        raise WorkflowFixedTestReceiptError("workflow_fixed_test_receipt_conflict") from exc
