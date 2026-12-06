"""Conservative v1 accounting reader candidate, without settlement authority.

The existing local event and remote schema-1 receipt do not carry the pinned,
authenticated source/report/resource-closure proof required for exact zero.
This read-only candidate therefore keeps every supported completion unknown;
its future marker is deliberately never promoted into terminal authority.
"""
from __future__ import annotations

import hashlib
import sqlite3

from hub.application.workflow_templates import coding_delivery_definition
from hub.domain.workflow_budget import WorkflowUsage
from hub.domain.workflow_contract import parse_definition
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_identity import dispatch_token, validate_reference
from hub.domain.workflow_json import decode_snapshot

from .workflow_repository import WorkflowRepositoryError, _integer

_TABLES = frozenset({
    "workflow_runs", "workflow_steps", "workflow_dispatches", "workflow_budget_reservations",
    "runs", "run_events", "platform_usage_events", "platform_usage_reservations",
    "legacy_task_links",
})
_EVENT_FIELDS = frozenset({
    "run_id", "state", "passed", "report_hash", "accounting_revision", "accounting_kind",
    "provider_tokens", "provider_requests",
})


def _one(connection: sqlite3.Connection, sql: str, parameters: tuple) -> dict | None:
    cursor = connection.cursor()
    cursor.row_factory = None
    try:
        cursor.execute(sql + " LIMIT 2", parameters)
        rows = cursor.fetchmany(2)
        if len(rows) != 1:
            return None
        return dict(zip((item[0] for item in cursor.description), rows[0]))
    finally:
        cursor.close()


def _json(raw: object, *, limit: int = 65536) -> dict:
    if type(raw) is str:
        raw = raw.encode("utf-8")
    if type(raw) is not bytes:
        raise WorkflowValidationError("invalid_fixed_test_accounting_snapshot")
    return decode_snapshot(raw, max_bytes=limit)


def _candidate(connection: sqlite3.Connection, owner: str, workflow: str,
               step_key: str, generation: int) -> None:
    placeholders = ",".join("?" for _ in _TABLES)
    tables = {row[0] for row in connection.execute(
        "SELECT name FROM main.sqlite_schema WHERE type='table' AND name IN (" + placeholders + ")",
        tuple(sorted(_TABLES)))}
    if not _TABLES <= tables:
        return
    workflow_row = _one(connection,
        "SELECT workspace_id,definition_snapshot,definition_digest FROM main.workflow_runs "
        "WHERE owner_id=? AND workflow_id=?", (owner, workflow))
    if workflow_row is None or step_key != "test":
        return
    definition_raw = workflow_row["definition_snapshot"]
    if type(definition_raw) is not bytes:
        return
    definition = parse_definition(definition_raw)
    if (definition != coding_delivery_definition() or definition.snapshot != definition_raw
            or hashlib.sha256(definition_raw).hexdigest() != workflow_row["definition_digest"]):
        return
    token = dispatch_token(owner, workflow, step_key, generation)
    run_id = "wf-run-" + token
    scope = (owner, workflow_row["workspace_id"], workflow, step_key, generation)
    dispatch = _one(connection,
        "SELECT d.token,d.stage,d.target_key,d.binding_kind,d.binding_id,d.binding_run_id,"
        "s.state,s.is_current,s.target_key AS step_target,b.child_request_id,b.reserved_tokens,"
        "b.reserved_requests,b.charged_tokens,b.charged_requests FROM main.workflow_dispatches d "
        "JOIN main.workflow_steps s USING(owner_id,workspace_id,workflow_id,step_key,generation) "
        "JOIN main.workflow_budget_reservations b USING(owner_id,workspace_id,workflow_id,step_key,generation) "
        "WHERE d.owner_id=? AND d.workspace_id=? AND d.workflow_id=? AND d.step_key=? AND d.generation=?", scope)
    if dispatch is None or (
            dispatch["token"], dispatch["stage"], dispatch["binding_kind"], dispatch["binding_id"],
            dispatch["binding_run_id"], dispatch["child_request_id"], dispatch["state"], dispatch["is_current"],
            dispatch["target_key"]) != (token, "bound", "run", run_id, run_id, run_id, "succeeded", 1, dispatch["step_target"]):
        return
    for key in ("reserved_tokens", "reserved_requests", "charged_tokens", "charged_requests"):
        value = dispatch[key]
        if value is None and key.startswith("charged_"):
            continue
        if type(value) is not int or value != 0:
            return
    if _one(connection, "SELECT token FROM main.workflow_dispatches WHERE binding_run_id=?", (run_id,)) != {"token": token}:
        return
    for table in ("platform_usage_events", "platform_usage_reservations", "legacy_task_links"):
        if connection.execute("SELECT 1 FROM main." + table + " WHERE run_id=? LIMIT 1", (run_id,)).fetchone():
            return
    run = _one(connection, "SELECT owner_id,state,config_snapshot FROM main.runs WHERE run_id=?", (run_id,))
    event = _one(connection, "SELECT payload FROM main.run_events WHERE run_id=? AND kind='workflow_test_finished'", (run_id,))
    if run is None or event is None or (run["owner_id"], run["state"]) != (owner, "succeeded"):
        return
    config, marker = _json(run["config_snapshot"]), _json(event["payload"], limit=16384)
    remote = "workflow_remote_test" in config
    if set(marker) != _EVENT_FIELDS | ({"command_id"} if remote else set()) or any(
            type(marker[key]) is not int or marker[key] != value for key, value in (
                ("accounting_revision", 1), ("provider_tokens", 0), ("provider_requests", 0))):
        return
    if (marker["accounting_kind"], marker["run_id"], marker["state"]) != (
            "v1-fixed-test-no-provider", run_id, "succeeded") or type(marker["passed"]) is not bool:
        return
    # This is only a structurally eligible candidate. Local reports and source
    # publication bodies live outside SQLite; a hash/receipt cannot authenticate
    # their absent bytes. The remote schema-1 result also has no admission-time
    # boot/profile pin or trusted full-resource terminal proof. A nonempty
    # signature, terminal state or future event marker cannot close those gaps.
    # Keep None until the original ArtifactStore, authenticated schema-2 receipt
    # writer and original budget projector are jointly wired and qualified.
    return


def verified_v1_fixed_test_usage(connection: sqlite3.Connection, *, owner_id: str,
                                 workflow_id: str, step_key: str, generation: int) -> WorkflowUsage | None:
    """Leave v1 completions unknown until their original proof chain exists.

    The caller owns one SQLite connection and explicit transaction. Every read
    addresses ``main`` so TEMP or attached tables cannot shadow authority. No
    writes, transactions, clocks, ArtifactStore reads or live Node calls occur.
    Malformed evidence returns None; SQLite failures retain a typed store cause.
    This function is not connected to settlement and currently returns no zero.
    """
    if not isinstance(connection, sqlite3.Connection):
        raise WorkflowRepositoryError("invalid_fixed_test_accounting_connection")
    for value in (owner_id, workflow_id, step_key):
        validate_reference(value)
    _integer(generation)
    try:
        if not connection.in_transaction:
            raise WorkflowRepositoryError("fixed_test_accounting_transaction_required")
        return _candidate(connection, owner_id, workflow_id, step_key, generation)
    except sqlite3.Error as exc:
        raise WorkflowRepositoryError("fixed_test_accounting_store") from exc
    except (WorkflowValidationError, ValueError, TypeError, KeyError, AttributeError):
        return None
