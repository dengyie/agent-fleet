"""Bounded read-only facts for the collaboration workbench.

This reader is intentionally weaker than the Workflow operator repository: it
cannot mutate state, dispatch work, or recover a live template.  The operator
detail remains the authority for current execution and acceptance state.
"""
from __future__ import annotations

from contextlib import contextmanager
import base64
import binascii
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Iterator

from hub.domain.collaboration_workbench import PRESET_IDS, CollaborationStepContext, WorkflowContext, opaque_target_ref
from hub.domain.workflow_contract import parse_contract, parse_definition, parse_resolved, rebind_contract
from hub.domain.workflow_contract_types import PriorOutputReference
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_identity import canonical_json, digest_value, validate_reference
from hub.domain.workflow_json import decode_snapshot
from hub.infrastructure.workflow_schema import READER_VERSION


class CollaborationReaderError(RuntimeError):
    def __init__(self, code: str, status: int = 503) -> None:
        self.code = code
        self.status = status
        super().__init__(code)


class CollaborationWorkflowReader:
    MAX_WORKFLOWS = 50
    MAX_STEPS = 8
    MAX_EVENTS = 100
    MAX_OUTPUTS = 128
    MAX_EVIDENCE = 256
    MAX_LOOKUP_OPCODES = 250000

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).absolute()

    def _connect(self) -> sqlite3.Connection:
        if self.db_path.is_symlink() or not self.db_path.is_file():
            raise CollaborationReaderError("workflow_store_unavailable")
        connection = None
        try:
            connection = sqlite3.connect(self.db_path.as_uri() + "?mode=ro", uri=True,
                                         isolation_level=None, timeout=2)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN")
            marker = connection.execute("SELECT schema_version,minimum_reader_version,admission_mode FROM workflow_schema_meta WHERE singleton=1").fetchone()
            if (marker is None or type(marker["schema_version"]) is not int or marker["schema_version"] != 1
                    or type(marker["minimum_reader_version"]) is not int or not 1 <= marker["minimum_reader_version"] <= READER_VERSION
                    or marker["admission_mode"] not in ("open", "drain", "frozen")):
                connection.close()
                raise CollaborationReaderError("workflow_store_unavailable")
            return connection
        except (OSError, sqlite3.Error, ValueError) as exc:
            if connection is not None:
                connection.close()
            raise CollaborationReaderError("workflow_store_unavailable") from exc

    @contextmanager
    def _read(self, *, opcode_budget: int | None = None) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        if opcode_budget is not None:
            remaining = [opcode_budget]

            def budget_exhausted():
                remaining[0] -= 1000
                return int(remaining[0] <= 0)

            connection.set_progress_handler(budget_exhausted, 1000)
        try:
            yield connection
        except CollaborationReaderError:
            raise
        except (sqlite3.Error, ValueError, TypeError, UnicodeError, RecursionError, WorkflowValidationError) as exc:
            raise CollaborationReaderError("workflow_store_unavailable") from exc
        finally:
            if connection.in_transaction:
                connection.rollback()
            connection.close()

    @staticmethod
    def _opaque(kind: str, owner: str, workspace: str, value: str) -> str:
        scoped = f"{owner}\0{workspace}\0{value}".encode()
        return f"{kind}_{hashlib.sha256(scoped).hexdigest()[:32]}"

    def read_workflow(self, owner_id: str, workspace_id: str, workflow_id: str) -> WorkflowContext:
        try:
            for value in (owner_id, workspace_id, workflow_id):
                validate_reference(value)
        except WorkflowValidationError as exc:
            raise CollaborationReaderError("invalid_reference", 400) from exc
        with self._read() as connection:
            row = connection.execute(
                "SELECT workflow_id,owner_id,workspace_id,revision,conversation_id,definition_digest,"
                "CASE WHEN length(definition_snapshot)<=65536 THEN definition_snapshot END AS definition_snapshot "
                "FROM workflow_runs WHERE owner_id=? AND workspace_id=? AND workflow_id=?",
                (owner_id, workspace_id, workflow_id),
            ).fetchone()
            if row is None:
                raise CollaborationReaderError("workflow_not_found", 404)
            if row["definition_snapshot"] is None:
                raise CollaborationReaderError("workflow_snapshot_invalid")
            snapshot = bytes(row["definition_snapshot"])
            if hashlib.sha256(snapshot).hexdigest() != row["definition_digest"]:
                raise CollaborationReaderError("workflow_snapshot_invalid")
            try:
                definition = parse_definition(snapshot)
            except WorkflowValidationError as exc:
                raise CollaborationReaderError("workflow_snapshot_invalid") from exc
            step_rows = connection.execute(
                "SELECT s.step_key,s.generation,s.kind,s.target_key,s.resolved_digest,"
                "length(s.resolved_snapshot) AS resolved_size,"
                "CASE WHEN length(s.contract_snapshot)<=16384 THEN s.contract_snapshot END AS contract_snapshot,"
                "CASE WHEN length(s.resolved_snapshot)<=65536 THEN s.resolved_snapshot END AS resolved_snapshot,"
                "d.target_key AS dispatch_target,d.binding_run_id,r.conversation_id AS execution_conversation,"
                "c.workspace_id AS execution_workspace "
                "FROM workflow_steps s LEFT JOIN workflow_dispatches d "
                "USING(owner_id,workspace_id,workflow_id,step_key,generation) "
                "LEFT JOIN runs r ON r.owner_id=s.owner_id AND r.run_id=d.binding_run_id "
                "LEFT JOIN conversations c ON c.owner_id=r.owner_id AND c.conversation_id=r.conversation_id "
                "WHERE s.owner_id=? AND s.workspace_id=? AND s.workflow_id=? AND s.is_current=1 "
                "ORDER BY s.position LIMIT ?",
                (owner_id, workspace_id, workflow_id, self.MAX_STEPS + 1),
            ).fetchall()
            if len(step_rows) > self.MAX_STEPS or len(step_rows) != len(definition.steps):
                raise CollaborationReaderError("workflow_cardinality")
            steps = []
            for declared, saved in zip(definition.steps, step_rows):
                if (saved["step_key"], saved["kind"]) != (declared.step_key, declared.kind) or saved["contract_snapshot"] is None:
                    raise CollaborationReaderError("workflow_snapshot_invalid")
                current = parse_contract(bytes(saved["contract_snapshot"]))
                if rebind_contract(declared.contract, current.input_refs) != current:
                    raise CollaborationReaderError("workflow_snapshot_invalid")
                inputs = current.input_refs
                is_resolved = saved["resolved_size"] is not None
                if is_resolved:
                    if saved["resolved_snapshot"] is None:
                        raise CollaborationReaderError("workflow_snapshot_invalid")
                    resolved = parse_resolved(bytes(saved["resolved_snapshot"]))
                    envelope = decode_snapshot(resolved.snapshot)
                    if ((resolved.owner_id, resolved.workspace_id, resolved.step_key, resolved.digest) !=
                            (owner_id, workspace_id, declared.step_key, saved["resolved_digest"])
                            or (envelope["template_id"], envelope["template_revision"]) != (definition.template_id, definition.revision)):
                        raise CollaborationReaderError("workflow_snapshot_invalid")
                    expected, actual = decode_snapshot(current.snapshot), decode_snapshot(resolved.contract.snapshot)
                    actual["input_refs"] = expected["input_refs"]
                    if actual != expected or len(current.input_refs) != len(resolved.contract.input_refs):
                        raise CollaborationReaderError("workflow_snapshot_invalid")
                    for original, concrete in zip(current.input_refs, resolved.contract.input_refs):
                        if original.ref_key != concrete.ref_key or (
                                type(original.reference) is not PriorOutputReference and original != concrete):
                            raise CollaborationReaderError("workflow_snapshot_invalid")
                    inputs = resolved.contract.input_refs
                source_session = None
                if saved["binding_run_id"] is not None:
                    if (saved["dispatch_target"] != saved["target_key"] or saved["execution_workspace"] != workspace_id
                            or saved["execution_conversation"] is None):
                        raise CollaborationReaderError("workflow_snapshot_invalid")
                    source_session = self._opaque("session", owner_id, workspace_id, saved["execution_conversation"])
                steps.append(CollaborationStepContext(
                    saved["step_key"], saved["generation"], saved["kind"],
                    opaque_target_ref(owner_id, workspace_id, saved["target_key"]) if saved["target_key"] else None,
                    None, source_session, inputs, is_resolved,
                ))
            return WorkflowContext(
                owner_id, workflow_id, workspace_id, row["revision"], row["definition_digest"], snapshot,
                self._opaque("session", owner_id, workspace_id, row["conversation_id"]) if row["conversation_id"] else None,
                steps[0].input_refs, tuple(steps),
            )

    def lookup_operation(self, owner_id: str, client_token: str) -> dict[str, str] | None:
        """Metadata-only recovery on original receipts, never POST.

        Control tokens were historically scoped to a workflow, so ambiguity
        across workflows or create/control namespaces must not pick a receipt.
        Their legacy index starts with owner/workflow, so cap SQLite VM work
        as well as returned rows without silently migrating the original DB.
        """
        validate_reference(owner_id)
        validate_reference(client_token)
        with self._read(opcode_budget=self.MAX_LOOKUP_OPCODES) as connection:
            created = connection.execute('SELECT workflow_id,request_digest,NULL AS receipt FROM workflow_runs '
                'WHERE owner_id=? AND client_token=? LIMIT 2', (owner_id, client_token)).fetchall()
            operations = connection.execute('SELECT workflow_id,request_digest,CASE WHEN length(receipt)<=16384 '
                'THEN receipt END AS receipt FROM workflow_operations WHERE owner_id=? AND client_token=? LIMIT 2',
                (owner_id, client_token)).fetchall()
            if len(created) + len(operations) > 1:
                raise CollaborationReaderError('operation_token_ambiguous', 409)
            if not created and not operations:
                return None
            row = (created or operations)[0]
            workflow_id = validate_reference(row['workflow_id'])
            digest_value(row['request_digest'])
            saved = connection.execute('SELECT definition_digest,CASE WHEN length(definition_snapshot)<=65536 '
                'THEN definition_snapshot END FROM workflow_runs WHERE owner_id=? AND workflow_id=?',
                (owner_id, workflow_id)).fetchone()
            if saved is None or saved[1] is None:
                raise CollaborationReaderError('workflow_snapshot_invalid')
            snapshot = bytes(saved[1])
            if hashlib.sha256(snapshot).hexdigest() != saved[0]:
                raise CollaborationReaderError('workflow_snapshot_invalid')
            definition = parse_definition(snapshot)
            if (definition.template_id, definition.revision) not in PRESET_IDS:
                return None
            operation_type = 'create'
            if operations:
                if row['receipt'] is None:
                    raise CollaborationReaderError('workflow_receipt_invalid')
                receipt = decode_snapshot(bytes(row['receipt']))
                action = receipt.get('action')
                operation_type = {'pause': 'control', 'resume': 'control', 'cancel': 'control',
                    'retry': 'step', 'invalidate': 'step', 'reconcile': 'step', 'acceptance': 'acceptance'}.get(action)
                if operation_type is None:
                    raise CollaborationReaderError('workflow_receipt_invalid')
            return {'operation_type': operation_type, 'workflow_id': workflow_id,
                'client_token': client_token, 'request_digest': row['request_digest']}

    @staticmethod
    def _cursor(owner_id: str, workspace_id: str, before: str | None) -> str | None:
        if before is None:
            return None
        scope = hashlib.sha256(canonical_json([owner_id, workspace_id])).hexdigest()
        payload = canonical_json({"v": 1, "scope": scope, "before": before})
        return base64.urlsafe_b64encode(payload).decode().rstrip("=")

    @classmethod
    def _decode_cursor(cls, owner_id: str, workspace_id: str, cursor: str | None) -> str | None:
        if cursor is None:
            return None
        if type(cursor) is not str or not 1 <= len(cursor) <= 512:
            raise CollaborationReaderError("invalid_cursor", 400)
        try:
            raw = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
            value = json.loads(raw)
            before = value["before"]
            if cls._cursor(owner_id, workspace_id, before) != cursor:
                raise ValueError
            return validate_reference(before)
        except (ValueError, KeyError, TypeError, binascii.Error, WorkflowValidationError) as exc:
            raise CollaborationReaderError("invalid_cursor", 400) from exc

    def list_workflows(self, owner_id: str, *, workspace_id: str | None = None,
                       limit: int = 50, before: str | None = None) -> dict[str, object]:
        try:
            validate_reference(owner_id)
            if workspace_id is not None:
                validate_reference(workspace_id)
            if type(limit) is not int or not 1 <= limit <= self.MAX_WORKFLOWS:
                raise CollaborationReaderError("invalid_limit", 400)
            decoded = self._decode_cursor(owner_id, workspace_id or "*", before)
        except CollaborationReaderError:
            raise
        except WorkflowValidationError as exc:
            raise CollaborationReaderError("invalid_reference", 400) from exc
        with self._read() as connection:
            clauses = ["owner_id=?"]
            params: list[object] = [owner_id]
            if workspace_id is not None:
                clauses.append("workspace_id=?")
                params.append(workspace_id)
            if decoded is not None:
                clauses.append("workflow_id<?")
                params.append(decoded)
            params.append(limit + 1)
            rows = connection.execute(
                "SELECT workflow_id,workspace_id,json_extract(definition_snapshot,'$.template_id') AS template_id,"
                "json_extract(definition_snapshot,'$.revision') AS template_revision,execution_state,validation_state,"
                "acceptance_state,revision,reason_code,created_at,updated_at FROM workflow_runs WHERE "
                + " AND ".join(clauses) + " ORDER BY workflow_id DESC LIMIT ?", params,
            ).fetchall()
            if len(rows) > limit:
                rows = rows[:limit]
            workflows = [{"workflow_id": row["workflow_id"], "workspace_id": row["workspace_id"],
                          "template_id": row["template_id"], "template_revision": row["template_revision"],
                          "execution_state": row["execution_state"], "validation_state": row["validation_state"],
                          "acceptance_state": row["acceptance_state"], "revision": row["revision"],
                          "reason_code": row["reason_code"]} for row in rows]
            return {"workflows": workflows,
                    "next_cursor": self._cursor(owner_id, workspace_id or "*", rows[-1]["workflow_id"]) if len(rows) == limit else None}


__all__ = ["CollaborationReaderError", "CollaborationWorkflowReader"]
