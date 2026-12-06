"""Frozen future storage fixture and read-only Fixed-test schema checks.

The DDL below is intentionally declared in the test fixture rather than
imported from the implementation: it represents the exact uninstalled schema
contract and lets the inspector be tested against a real SQLite catalog.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from fleet_core.remote_workflow_test import remote_test_command_id
from fleet_core.platform_command import args_hash, canonical_command_bytes
from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestTerminalProof
from fleet_core.workflow.identity import canonical_json, dispatch_token
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest
from hub.infrastructure.workflow_fixed_test_schema import (
    READER_VERSION,
    WorkflowFixedTestSchemaError,
    inspect_optional_schema,
    read_contexts,
)
from hub.infrastructure.workflow_repository import WorkflowRepository
from hub.infrastructure.command_repository import CommandRepository
from hub.infrastructure import workflow_fixed_test_schema as fixed_schema
from test_workflow_dag_fixed_test_contract import admitted
from test_workflow_repository import OWNER, WORKSPACE, create, prepare_database


FIXTURE_DDL = (
    """CREATE TABLE workflow_fixed_test_schema_meta (
        singleton INTEGER NOT NULL PRIMARY KEY
            CHECK(typeof(singleton)='integer' AND singleton=1),
        schema_version INTEGER NOT NULL
            CHECK(typeof(schema_version)='integer' AND schema_version=1),
        minimum_reader_version INTEGER NOT NULL
            CHECK(typeof(minimum_reader_version)='integer' AND minimum_reader_version=21)
    )""",
    """CREATE TABLE workflow_fixed_test_contexts (
        owner_id TEXT NOT NULL,
        workspace_id TEXT NOT NULL,
        workflow_id TEXT NOT NULL,
        step_key TEXT NOT NULL,
        generation INTEGER NOT NULL
            CHECK(typeof(generation)='integer' AND generation BETWEEN 1 AND 9007199254740991),
        dispatch_token TEXT NOT NULL UNIQUE
            CHECK(typeof(dispatch_token)='text' AND length(dispatch_token)=64
                AND dispatch_token NOT GLOB '*[^0-9a-f]*')
            REFERENCES workflow_dispatches(token),
        context_snapshot BLOB NOT NULL
            CHECK(typeof(context_snapshot)='blob' AND length(context_snapshot) BETWEEN 1 AND 65536),
        context_digest TEXT NOT NULL
            CHECK(typeof(context_digest)='text' AND length(context_digest)=64
                AND context_digest NOT GLOB '*[^0-9a-f]*'),
        command_id TEXT NOT NULL CHECK(typeof(command_id)='text' AND length(command_id) BETWEEN 1 AND 128),
        physical_resource_key TEXT NOT NULL
            CHECK(typeof(physical_resource_key)='text' AND length(physical_resource_key)=64
                AND physical_resource_key NOT GLOB '*[^0-9a-f]*'),
        qualification_snapshot BLOB NOT NULL
            CHECK(typeof(qualification_snapshot)='blob' AND length(qualification_snapshot) BETWEEN 1 AND 65536),
        qualification_digest TEXT NOT NULL
            CHECK(typeof(qualification_digest)='text' AND length(qualification_digest)=64
                AND qualification_digest NOT GLOB '*[^0-9a-f]*'),
        terminal_proof_snapshot BLOB
            CHECK(terminal_proof_snapshot IS NULL OR
                (typeof(terminal_proof_snapshot)='blob' AND length(terminal_proof_snapshot) BETWEEN 1 AND 8192)),
        terminal_proof_digest TEXT
            CHECK(terminal_proof_digest IS NULL OR
                (typeof(terminal_proof_digest)='text' AND length(terminal_proof_digest)=64
                    AND terminal_proof_digest NOT GLOB '*[^0-9a-f]*')),
        PRIMARY KEY(owner_id,workflow_id,step_key,generation),
        CHECK((terminal_proof_snapshot IS NULL AND terminal_proof_digest IS NULL) OR
            (terminal_proof_snapshot IS NOT NULL AND terminal_proof_digest IS NOT NULL)),
        FOREIGN KEY(owner_id,workspace_id,workflow_id,step_key,generation)
            REFERENCES workflow_steps(owner_id,workspace_id,workflow_id,step_key,generation)
    )""",
    """CREATE INDEX workflow_fixed_test_contexts_physical_resource
        ON workflow_fixed_test_contexts(physical_resource_key)""",
    """CREATE TABLE platform_command_receipt_provenance (
        command_id TEXT NOT NULL PRIMARY KEY REFERENCES platform_commands(command_id) ON DELETE CASCADE,
        owner_id TEXT NOT NULL CHECK(typeof(owner_id)='text' AND length(CAST(owner_id AS BLOB)) BETWEEN 1 AND 128),
        node_id TEXT NOT NULL CHECK(typeof(node_id)='text' AND length(CAST(node_id AS BLOB)) BETWEEN 1 AND 128),
        worker_id TEXT NOT NULL CHECK(typeof(worker_id)='text' AND length(CAST(worker_id AS BLOB)) BETWEEN 1 AND 128),
        credential_fingerprint TEXT NOT NULL CHECK(typeof(credential_fingerprint)='text' AND length(credential_fingerprint)=64 AND credential_fingerprint NOT GLOB '*[^0-9a-f]*'),
        received_at REAL NOT NULL CHECK(typeof(received_at)='real' AND received_at>=0 AND received_at<=253402300799),
        command_digest TEXT NOT NULL CHECK(typeof(command_digest)='text' AND length(command_digest)=64 AND command_digest NOT GLOB '*[^0-9a-f]*'),
        args_hash TEXT NOT NULL CHECK(typeof(args_hash)='text' AND length(args_hash)=64 AND args_hash NOT GLOB '*[^0-9a-f]*'),
        result_digest TEXT NOT NULL CHECK(typeof(result_digest)='text' AND length(result_digest)=64 AND result_digest NOT GLOB '*[^0-9a-f]*'),
        receipt_digest TEXT NOT NULL CHECK(typeof(receipt_digest)='text' AND length(receipt_digest)=64 AND receipt_digest NOT GLOB '*[^0-9a-f]*'),
        status TEXT NOT NULL CHECK(typeof(status)='text' AND status IN ('succeeded','failed','unknown')),
        command_public_key BLOB NOT NULL CHECK(typeof(command_public_key)='blob' AND length(command_public_key)=32)
    )""",
    """CREATE TABLE platform_node_journal_receipts (
        command_id TEXT NOT NULL PRIMARY KEY REFERENCES platform_command_receipt_provenance(command_id) ON DELETE CASCADE,
        receipt_snapshot BLOB NOT NULL CHECK(typeof(receipt_snapshot)='blob' AND length(receipt_snapshot) BETWEEN 1 AND 16384),
        receipt_digest TEXT NOT NULL CHECK(typeof(receipt_digest)='text' AND length(receipt_digest)=64 AND receipt_digest NOT GLOB '*[^0-9a-f]*')
    )""",
)


def _context(repository: WorkflowRepository, workflow_id: str = "workflow-a"):
    run = create(repository, workflow_id)
    candidate = admitted()
    token = dispatch_token(OWNER, run.workflow_id, "develop", 1)
    return replace(candidate, owner_id=OWNER, workspace_id=WORKSPACE,
        workflow_id=run.workflow_id, step_key="develop", dispatch_token=token)


def _install(connection: sqlite3.Connection, context=None, *, proof=None) -> None:
    for statement in FIXTURE_DDL:
        connection.execute(statement)
    connection.execute("INSERT INTO workflow_fixed_test_schema_meta VALUES(1,1,21)")
    if context is None:
        return
    connection.execute(
        "INSERT INTO workflow_dispatches(owner_id,workspace_id,workflow_id,step_key,generation,token,"
        "payload_hash,target_key,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (context.owner_id, context.workspace_id, context.workflow_id, context.step_key,
         context.generation, context.dispatch_token, context.dispatch_payload_hash, "node-a", 1, 1),
    )
    proof_bytes = None if proof is None else proof.canonical_bytes
    proof_digest = None if proof is None else proof.proof_digest
    connection.execute(
        "INSERT INTO workflow_fixed_test_contexts(owner_id,workspace_id,workflow_id,step_key,generation,"
        "dispatch_token,context_snapshot,context_digest,command_id,physical_resource_key,"
        "qualification_snapshot,qualification_digest,terminal_proof_snapshot,terminal_proof_digest) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (context.owner_id, context.workspace_id, context.workflow_id, context.step_key,
         context.generation, context.dispatch_token, context.canonical_bytes, context.context_digest,
         remote_test_command_id(context.dispatch_token), context.physical_resource_key,
         context.qualification_snapshot, context.qualification_digest, proof_bytes, proof_digest),
    )


def _readonly(repository: WorkflowRepository) -> sqlite3.Connection:
    connection = sqlite3.connect(repository.db_path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("BEGIN")
    connection.execute("PRAGMA query_only=ON")
    return connection


@pytest.fixture
def repository(tmp_path: Path) -> WorkflowRepository:
    return prepare_database(tmp_path / "platform.db")


@pytest.fixture
def installed(repository: WorkflowRepository):
    context = _context(repository)
    with repository.transaction() as connection:
        _install(connection, context)
    return context


def test_candidate_reader_schema_is_inspected_without_installing(repository: WorkflowRepository) -> None:
    assert READER_VERSION == 21
    with repository.transaction(write=False) as connection:
        before = connection.execute("SELECT name,sql FROM main.sqlite_master ORDER BY name").fetchall()
    connection = _readonly(repository)
    try:
        assert inspect_optional_schema(connection, repository=repository) is False
        assert read_contexts(connection, repository=repository, owner_id=OWNER,
                             workflow_id="workflow-a") == ()
    finally:
        connection.close()
    with repository.transaction(write=False) as connection:
        after = connection.execute("SELECT name,sql FROM main.sqlite_master ORDER BY name").fetchall()
    assert [tuple(row) for row in after] == [tuple(row) for row in before]


@pytest.mark.parametrize("row_factory", [None, sqlite3.Row])
def test_catalog_inspection_allows_platform_without_workflow(tmp_path, row_factory) -> None:
    from hub.infrastructure.platform_db import PlatformRepository

    path = tmp_path / "platform.db"
    PlatformRepository(path).init()
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
    try:
        connection.row_factory = row_factory
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        trace = []
        connection.set_trace_callback(trace.append)
        before = connection.total_changes
        assert fixed_schema.inspect_catalog_schema(connection) is False
        assert fixed_schema.validate_snapshot(connection) is False
        assert connection.in_transaction
        assert connection.total_changes == before
        assert connection.row_factory is row_factory
        assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)
    finally:
        connection.close()


def test_leaf_inspection_does_not_advance_parent_reader_or_prove_enablement(repository, installed) -> None:
    connection = _readonly(repository)
    try:
        marker_before = connection.execute(
            "SELECT minimum_reader_version FROM workflow_schema_meta WHERE singleton=1").fetchone()[0]
        assert inspect_optional_schema(connection, repository=repository) is True
        marker = connection.execute(
            "SELECT minimum_reader_version FROM workflow_schema_meta WHERE singleton=1").fetchone()[0]
        assert marker == marker_before < READER_VERSION
    finally:
        connection.close()


def test_parent_reader_21_without_candidate_leaf_is_incomplete(repository: WorkflowRepository) -> None:
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_schema_meta SET minimum_reader_version=21 WHERE singleton=1")
    connection = _readonly(repository)
    try:
        with pytest.raises(WorkflowFixedTestSchemaError, match="incomplete_workflow_fixed_test_schema"):
            inspect_optional_schema(connection, repository=repository)
    finally:
        connection.close()


def test_exact_fixture_round_trips_admitted_context_and_qualification(repository, installed) -> None:
    connection = _readonly(repository)
    try:
        assert inspect_optional_schema(connection, repository=repository) is True
        rows = read_contexts(connection, repository=repository, owner_id=OWNER,
                             workflow_id=installed.workflow_id)
        assert len(rows) == 1
        assert rows[0].context == installed
        assert rows[0].qualification.qualification_digest == installed.qualification_digest
        assert rows[0].terminal_proof is None
        assert rows[0].command_id == remote_test_command_id(installed.dispatch_token)
    finally:
        connection.close()


def test_terminal_proof_is_canonical_and_cross_linked(repository: WorkflowRepository) -> None:
    context = _context(repository)
    proof = DagFixedTestTerminalProof(1, remote_test_command_id(context.dispatch_token),
        "e" * 64, "f" * 64, context.context_digest, context.dispatch_token,
        context.node_id, context.node_boot_id, context.physical_resource_key,
        context.qualification_digest, "1" * 64, "completed",
        (ArtifactReference("closed-a", "2" * 64, 32),), context.architecture_revision, 0, 0)
    with repository.transaction() as connection:
        _install(connection, context, proof=proof)
    connection = _readonly(repository)
    try:
        rows = read_contexts(connection, repository=repository, owner_id=OWNER,
                             workflow_id=context.workflow_id)
        assert rows[0].terminal_proof == proof
    finally:
        connection.close()


def _persist_command(repository: WorkflowRepository, context, *, owner_id=OWNER, arguments=None, **overrides):
    CommandRepository(repository.db_path).init()
    request = DagFixedTestRequest.from_context(context).payload()
    command_arguments = {**request, "_fleet_capability": {}} if arguments is None else arguments
    digest = args_hash(command_arguments)
    command = {
        "command_id": remote_test_command_id(context.dispatch_token),
        "target_node": context.node_id,
        "action": "tool.workflow.test",
        "resource_id": context.workspace_id,
        "arguments": command_arguments,
        "retry_class": "manual_only",
        "expires_at": 150.0,
        "args_hash": digest,
        "run_id": None,
        "grant_id": None,
        **overrides,
    }
    with repository.transaction() as connection:
        connection.execute(
            "INSERT INTO platform_commands(command_id,owner_id,target_node,action,resource_id,arguments,"
            "retry_class,expires_at,args_hash,run_id,grant_id,signature,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL,'queued',1,1)",
            (command["command_id"], owner_id, command["target_node"], command["action"],
             command["resource_id"], json.dumps(command["arguments"], sort_keys=True,
                 separators=(",", ":"), ensure_ascii=True), command["retry_class"],
             command["expires_at"], command["args_hash"], command["run_id"], command["grant_id"]),
        )
    wire = {**command, "arguments": command_arguments}
    command_digest = hashlib.sha256(canonical_command_bytes(wire)).hexdigest()
    return command, command_digest


def _proof_for(context, command_digest, args_digest):
    return DagFixedTestTerminalProof(1, remote_test_command_id(context.dispatch_token),
        command_digest, args_digest, context.context_digest, context.dispatch_token,
        context.node_id, context.node_boot_id, context.physical_resource_key,
        context.qualification_digest, "1" * 64, "completed",
        (ArtifactReference("closed-a", "2" * 64, 32),), context.architecture_revision, 0, 0)


def test_proof_checks_persisted_command_shape_and_canonical_digest(repository: WorkflowRepository) -> None:
    context = _context(repository)
    command, command_digest = _persist_command(repository, context)
    proof = _proof_for(context, command_digest, command["args_hash"])
    with repository.transaction() as connection:
        _install(connection, context, proof=proof)
    connection = _readonly(repository)
    try:
        assert read_contexts(connection, repository=repository, owner_id=OWNER,
                             workflow_id=context.workflow_id)[0].terminal_proof == proof
    finally:
        connection.close()


@pytest.mark.parametrize("argument_storage", [
    "oversized_text", "oversized_utf8", "blob", "invalid_utf8_text",
    "oversized_invalid_utf8_text", "nul_suffixed_text", "empty_text", "integer",
])
def test_command_arguments_are_type_and_size_checked_before_body_read(repository, argument_storage: str) -> None:
    context = _context(repository)
    _persist_command(repository, context)
    with repository.transaction() as connection:
        if argument_storage == "oversized_text":
            connection.execute("UPDATE platform_commands SET arguments=? WHERE command_id=?",
                ("x" * 1_000_000, remote_test_command_id(context.dispatch_token)))
        elif argument_storage == "oversized_utf8":
            connection.execute("UPDATE platform_commands SET arguments=? WHERE command_id=?",
                ("😀" * 16_385, remote_test_command_id(context.dispatch_token)))
        elif argument_storage == "blob":
            connection.execute("UPDATE platform_commands SET arguments=? WHERE command_id=?",
                (sqlite3.Binary(b"{}"), remote_test_command_id(context.dispatch_token)))
        elif argument_storage == "invalid_utf8_text":
            connection.execute("UPDATE platform_commands SET arguments=CAST(? AS TEXT) WHERE command_id=?",
                (sqlite3.Binary(b"\xff"), remote_test_command_id(context.dispatch_token)))
        elif argument_storage == "oversized_invalid_utf8_text":
            connection.execute("UPDATE platform_commands SET arguments=CAST(? AS TEXT) WHERE command_id=?",
                (sqlite3.Binary(b"\xff" + b"x" * 1_000_000),
                 remote_test_command_id(context.dispatch_token)))
        elif argument_storage == "nul_suffixed_text":
            connection.execute("UPDATE platform_commands SET arguments=arguments || ? WHERE command_id=?",
                ("\x00" + "x" * 1_000_000, remote_test_command_id(context.dispatch_token)))
        elif argument_storage == "empty_text":
            connection.execute("UPDATE platform_commands SET arguments='' WHERE command_id=?",
                (remote_test_command_id(context.dispatch_token),))
        elif argument_storage == "integer":
            connection.execute("UPDATE platform_commands SET arguments=123 WHERE command_id=?",
                (remote_test_command_id(context.dispatch_token),))
        _install(connection, context)
    connection = _readonly(repository)
    try:
        def bounded_text(raw: bytes):
            # Any direct projection of the oversized body fails before the
            # reader can mask it as a later JSON or digest rejection.
            assert len(raw) <= 65536, "unbounded command text crossed the SQLite boundary"
            return raw.decode("utf-8", errors="strict")

        connection.text_factory = bounded_text
        with pytest.raises(WorkflowFixedTestSchemaError, match="workflow_fixed_test_command_conflict"):
            read_contexts(connection, repository=repository, owner_id=OWNER,
                          workflow_id=context.workflow_id)
    finally:
        connection.close()


@pytest.mark.parametrize("bad_identity", ["null_owner", "wrong_owner", "wrong_retry", "missing_shape"])
def test_present_command_row_requires_exact_supported_shape(repository: WorkflowRepository, bad_identity: str) -> None:
    context = _context(repository)
    if bad_identity == "missing_shape":
        with repository.transaction() as connection:
            connection.execute("CREATE TABLE platform_commands(command_id TEXT PRIMARY KEY)")
            connection.execute("INSERT INTO platform_commands VALUES(?)",
                               (remote_test_command_id(context.dispatch_token),))
    else:
        options = {"owner_id": OWNER}
        overrides = {}
        if bad_identity == "null_owner":
            options["owner_id"] = None
        elif bad_identity == "wrong_owner":
            options["owner_id"] = "other-owner"
        elif bad_identity == "wrong_retry":
            overrides["retry_class"] = "read_only"
        _persist_command(repository, context, **options, **overrides)
    with repository.transaction() as connection:
        _install(connection, context)
    connection = _readonly(repository)
    try:
        with pytest.raises(WorkflowFixedTestSchemaError, match="workflow_fixed_test_command_conflict"):
            read_contexts(connection, repository=repository, owner_id=OWNER,
                          workflow_id=context.workflow_id)
    finally:
        connection.close()


def test_proof_without_persisted_command_is_rejected_when_commands_table_exists(repository: WorkflowRepository) -> None:
    context = _context(repository)
    CommandRepository(repository.db_path).init()
    proof = _proof_for(context, "e" * 64, "f" * 64)
    with repository.transaction() as connection:
        _install(connection, context, proof=proof)
    connection = _readonly(repository)
    try:
        with pytest.raises(WorkflowFixedTestSchemaError, match="workflow_fixed_test_command_conflict"):
            read_contexts(connection, repository=repository, owner_id=OWNER,
                          workflow_id=context.workflow_id)
    finally:
        connection.close()


@pytest.mark.parametrize("change", ["context_bytes", "context_digest", "scope", "dispatch", "qualification", "proof_pair"])
def test_reader_rejects_corrupt_snapshots_digest_and_scope(repository: WorkflowRepository, installed, change: str) -> None:
    with repository.transaction() as connection:
        if change == "context_bytes":
            connection.execute("UPDATE workflow_fixed_test_contexts SET context_snapshot=?",
                               (b"\xff",))
        elif change == "context_digest":
            connection.execute("UPDATE workflow_fixed_test_contexts SET context_digest=?", ("0" * 64,))
        elif change == "scope":
            body = json.loads(installed.canonical_bytes)
            body["workflow_id"] = "other-workflow"
            snapshot = canonical_json(body)
            connection.execute("UPDATE workflow_fixed_test_contexts SET context_snapshot=?,context_digest=?",
                               (snapshot, hashlib.sha256(snapshot).hexdigest()))
        elif change == "dispatch":
            body = json.loads(installed.canonical_bytes)
            body["dispatch_token"] = "0" * 64
            snapshot = canonical_json(body)
            connection.execute("UPDATE workflow_fixed_test_contexts SET context_snapshot=?,context_digest=?",
                               (snapshot, hashlib.sha256(snapshot).hexdigest()))
        elif change == "qualification":
            connection.execute("UPDATE workflow_fixed_test_contexts SET qualification_digest=?", ("0" * 64,))
        else:
            connection.execute("PRAGMA ignore_check_constraints=ON")
            connection.execute("UPDATE workflow_fixed_test_contexts SET terminal_proof_digest=?", ("0" * 64,))
    connection = _readonly(repository)
    try:
        with pytest.raises(WorkflowFixedTestSchemaError):
            read_contexts(connection, repository=repository, owner_id=OWNER,
                          workflow_id=installed.workflow_id)
    finally:
        connection.close()


def test_reader_rejects_boolean_scalar_hidden_in_valid_canonical_json(repository: WorkflowRepository, installed) -> None:
    body = json.loads(installed.canonical_bytes)
    body["generation"] = True
    snapshot = canonical_json(body)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_fixed_test_contexts SET context_snapshot=?,context_digest=?",
                           (snapshot, hashlib.sha256(snapshot).hexdigest()))
    connection = _readonly(repository)
    try:
        with pytest.raises(WorkflowFixedTestSchemaError):
            read_contexts(connection, repository=repository, owner_id=OWNER,
                          workflow_id=installed.workflow_id)
    finally:
        connection.close()


def test_limit_uses_sentinel_before_parsing_and_never_joins_away_missing_scope(repository, installed) -> None:
    second = replace(installed, generation=2,
        dispatch_token=dispatch_token(OWNER, installed.workflow_id, "develop", 2))
    with repository.transaction() as connection:
        connection.execute("INSERT INTO workflow_steps(owner_id,workspace_id,workflow_id,step_key,generation,"
            "position,kind,is_current,contract_snapshot,created_at,updated_at) "
            "SELECT owner_id,workspace_id,workflow_id,step_key,2,position,kind,0,contract_snapshot,created_at,updated_at "
            "FROM workflow_steps WHERE owner_id=? AND workflow_id=? AND step_key='develop' AND generation=1",
            (OWNER, installed.workflow_id))
        _install_dispatch_only(connection, second)
    connection = _readonly(repository)
    try:
        with pytest.raises(WorkflowFixedTestSchemaError):
            read_contexts(connection, repository=repository, owner_id=OWNER,
                          workflow_id=installed.workflow_id, limit=1)
    finally:
        connection.close()


def _install_dispatch_only(connection: sqlite3.Connection, context) -> None:
    connection.execute(
        "INSERT INTO workflow_dispatches(owner_id,workspace_id,workflow_id,step_key,generation,token,"
        "payload_hash,target_key,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (context.owner_id, context.workspace_id, context.workflow_id, context.step_key,
         context.generation, context.dispatch_token, context.dispatch_payload_hash, "node-a", 1, 1),
    )
    connection.execute(
        "INSERT INTO workflow_fixed_test_contexts(owner_id,workspace_id,workflow_id,step_key,generation,"
        "dispatch_token,context_snapshot,context_digest,command_id,physical_resource_key,"
        "qualification_snapshot,qualification_digest) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (context.owner_id, context.workspace_id, context.workflow_id, context.step_key,
         context.generation, context.dispatch_token, context.canonical_bytes, context.context_digest,
         remote_test_command_id(context.dispatch_token), context.physical_resource_key,
         context.qualification_snapshot, context.qualification_digest),
    )


@pytest.mark.parametrize("connection_state", ["no_transaction", "foreign_keys_off", "query_only_off", "temp_object", "attached"])
def test_inspector_requires_explicit_main_snapshot_constraints(repository, connection_state, tmp_path: Path) -> None:
    if connection_state == "no_transaction":
        connection = sqlite3.connect(repository.db_path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA query_only=ON")
    else:
        connection = _readonly(repository)
        if connection_state == "foreign_keys_off":
            connection.close()
            connection = sqlite3.connect(repository.db_path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
            connection.execute("BEGIN")
            connection.execute("PRAGMA query_only=ON")
        elif connection_state == "query_only_off":
            connection.close()
            connection = sqlite3.connect(repository.db_path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN")
        elif connection_state == "temp_object":
            connection.close()
            connection = sqlite3.connect(repository.db_path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
            connection.execute("CREATE TEMP TABLE shadow(value)")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN")
            connection.execute("PRAGMA query_only=ON")
        else:
            connection.close()
            connection = sqlite3.connect(repository.db_path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
            connection.execute("ATTACH DATABASE ? AS extra", (str(tmp_path / "extra.db"),))
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN")
            connection.execute("PRAGMA query_only=ON")
    try:
        with pytest.raises(WorkflowFixedTestSchemaError):
            inspect_optional_schema(connection, repository=repository)
    finally:
        connection.close()


def test_exact_catalog_rejects_triggers_and_unrecognized_objects(repository: WorkflowRepository, installed) -> None:
    with repository.transaction() as connection:
        connection.execute("CREATE TRIGGER extra_fixed_test_trigger AFTER UPDATE ON workflow_fixed_test_contexts BEGIN SELECT 1; END")
    connection = _readonly(repository)
    try:
        with pytest.raises(WorkflowFixedTestSchemaError):
            inspect_optional_schema(connection, repository=repository)
    finally:
        connection.close()


def _corrupt_text(repository: WorkflowRepository, table: str, column: str, raw: bytes) -> None:
    # Simulate a damaged file rather than requiring current DDL constraints to
    # allow corruption. This connection never changes the declarations.
    connection = sqlite3.connect(repository.db_path)
    try:
        connection.execute("PRAGMA ignore_check_constraints=ON")
        connection.execute(f'UPDATE "{table}" SET "{column}"=CAST(? AS TEXT)', (raw,))
        connection.commit()
    finally:
        connection.close()


def _bounded_text(raw: bytes) -> str:
    assert len(raw) <= 65536, "unbounded persisted text crossed the SQLite boundary"
    return raw.decode("utf-8", errors="strict")


@pytest.mark.parametrize("column", [
    "workspace_id", "step_key", "generation", "dispatch_token", "context_digest",
    "command_id", "physical_resource_key", "qualification_digest", "terminal_proof_digest",
])
@pytest.mark.parametrize("storage", ["nul_suffix", "invalid_utf8", "multibyte"])
def test_context_text_is_bounded_before_read(repository, installed, column: str, storage: str) -> None:
    raw = {"nul_suffix": b"x\x00" + b"x" * 1_000_000,
           "invalid_utf8": b"\xff", "multibyte": "😀".encode() * 32768}[storage]
    _corrupt_text(repository, "workflow_fixed_test_contexts", column, raw)
    connection = _readonly(repository)
    try:
        connection.text_factory = _bounded_text
        with pytest.raises(WorkflowFixedTestSchemaError):
            read_contexts(connection, repository=repository, owner_id=OWNER,
                          workflow_id=installed.workflow_id)
    finally:
        connection.close()


@pytest.mark.parametrize("table,column", [
    ("workflow_dispatches", "owner_id"), ("workflow_dispatches", "workspace_id"),
    ("workflow_dispatches", "workflow_id"), ("workflow_dispatches", "step_key"),
    ("workflow_dispatches", "generation"), ("workflow_dispatches", "payload_hash"),
    ("workflow_steps", "workspace_id"),
])
@pytest.mark.parametrize("storage", ["nul_suffix", "invalid_utf8"])
def test_related_scope_text_is_bounded_before_read(repository, installed, table: str, column: str,
                                                   storage: str) -> None:
    raw = b"x\x00" + b"x" * 1_000_000 if storage == "nul_suffix" else b"\xff"
    _corrupt_text(repository, table, column, raw)
    connection = _readonly(repository)
    try:
        connection.text_factory = _bounded_text
        with pytest.raises(WorkflowFixedTestSchemaError, match="workflow_fixed_test_scope_conflict"):
            read_contexts(connection, repository=repository, owner_id=OWNER,
                          workflow_id=installed.workflow_id)
    finally:
        connection.close()


@pytest.mark.parametrize("column", [
    "owner_id", "target_node", "action", "resource_id", "retry_class", "expires_at",
    "args_hash", "run_id", "grant_id",
])
@pytest.mark.parametrize("storage", ["nul_suffix", "invalid_utf8"])
def test_command_metadata_text_is_bounded_before_read(repository, column: str, storage: str) -> None:
    context = _context(repository)
    _persist_command(repository, context)
    with repository.transaction() as connection:
        _install(connection, context)
    raw = b"x\x00" + b"x" * 1_000_000 if storage == "nul_suffix" else b"\xff"
    _corrupt_text(repository, "platform_commands", column, raw)
    connection = _readonly(repository)
    try:
        connection.text_factory = _bounded_text
        with pytest.raises(WorkflowFixedTestSchemaError, match="workflow_fixed_test_command_conflict"):
            read_contexts(connection, repository=repository, owner_id=OWNER,
                          workflow_id=context.workflow_id)
    finally:
        connection.close()


def test_writer_inspection_uses_original_connection_without_mutation_or_reopening(repository, monkeypatch) -> None:
    context = _context(repository)
    connection = sqlite3.connect(repository.db_path, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN IMMEDIATE")
        _install(connection, context)
        # The supplied connection has uncommitted catalog and row state. An
        # inspector that reopens the database cannot observe this context.
        def caller_rows(cursor, row):
            return {item[0]: value for item, value in zip(cursor.description, row)}

        connection.row_factory = caller_rows
        connection.text_factory = _bounded_text
        changes = connection.total_changes
        statements = []
        connection.set_trace_callback(statements.append)

        def readonly_sql(action, arg1, arg2, database, source):
            permitted = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
                         sqlite3.SQLITE_RECURSIVE}
            if action == sqlite3.SQLITE_PRAGMA:
                return sqlite3.SQLITE_OK if arg2 is None or arg1 in {
                    "table_xinfo", "index_xinfo", "index_list", "foreign_key_list",
                } else sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK if action in permitted else sqlite3.SQLITE_DENY

        connection.set_authorizer(readonly_sql)

        def no_reopen(*args, **kwargs):
            raise AssertionError("inspector reopened the caller's writer transaction")

        monkeypatch.setattr(sqlite3, "connect", no_reopen)
        inspector = getattr(fixed_schema, "inspect_optional_schema_in_writer")
        reader = getattr(fixed_schema, "read_contexts_in_writer")
        assert inspector(connection, repository=repository) is True
        records = reader(connection, repository=repository, owner_id=OWNER, workflow_id=context.workflow_id)
        assert len(records) == 1 and records[0].context == context
        assert connection.in_transaction
        assert connection.total_changes == changes
        assert connection.row_factory is caller_rows
        assert connection.text_factory is _bounded_text
        assert not any(sql.lstrip().upper().startswith(("COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE",
                                                        "BEGIN", "INSERT", "UPDATE", "CREATE"))
                       for sql in statements)
        with pytest.raises(WorkflowFixedTestSchemaError, match="invalid_workflow_fixed_test_transaction"):
            inspect_optional_schema(connection, repository=repository)
        connection.set_authorizer(None)
        connection.execute("ROLLBACK")
        assert connection.execute("SELECT name FROM sqlite_master WHERE name='workflow_fixed_test_contexts'").fetchone() is None
        assert connection.execute("PRAGMA query_only").fetchone()["query_only"] == 0
    finally:
        connection.set_authorizer(None)
        connection.close()


@pytest.mark.parametrize("state", ["no_transaction", "foreign_keys_off", "query_only_on", "temp_object", "empty_temp",
                                  "attached", "wrong_database"])
def test_writer_inspection_rejects_unsafe_supplied_transactions(repository, tmp_path: Path, state: str) -> None:
    path = tmp_path / "other.db" if state == "wrong_database" else repository.db_path
    connection = sqlite3.connect(path, isolation_level=None)
    try:
        if state != "foreign_keys_off":
            connection.execute("PRAGMA foreign_keys=ON")
        if state == "query_only_on":
            connection.execute("PRAGMA query_only=ON")
        elif state in {"temp_object", "empty_temp"}:
            connection.execute("CREATE TEMP TABLE shadow(value)")
            if state == "empty_temp":
                connection.execute("DROP TABLE temp.shadow")
        elif state == "attached":
            connection.execute("ATTACH DATABASE ? AS extra", (str(tmp_path / "extra.db"),))
        if state != "no_transaction":
            connection.execute("BEGIN")
        inspector = getattr(fixed_schema, "inspect_optional_schema_in_writer")
        reader = getattr(fixed_schema, "read_contexts_in_writer")
        with pytest.raises(WorkflowFixedTestSchemaError, match="invalid_workflow_fixed_test_transaction"):
            inspector(connection, repository=repository)
        with pytest.raises(WorkflowFixedTestSchemaError, match="invalid_workflow_fixed_test_transaction"):
            reader(connection, repository=repository, owner_id=OWNER, workflow_id="workflow-a")
    finally:
        connection.close()


def test_writer_optional_absence_preserves_catalog_marker_and_caller_transaction(repository) -> None:
    with repository.transaction() as connection:
        catalog_before = connection.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY name").fetchall()
        marker_before = connection.execute("SELECT * FROM workflow_schema_meta").fetchall()
        changes_before = connection.total_changes
        assert fixed_schema.inspect_optional_schema_in_writer(connection, repository=repository) is False
        assert fixed_schema.read_contexts_in_writer(connection, repository=repository, owner_id=OWNER,
                                                   workflow_id="workflow-a") == ()
        assert connection.in_transaction
        assert connection.total_changes == changes_before
        assert [tuple(row) for row in connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY name")] == [tuple(row) for row in catalog_before]
        assert [tuple(row) for row in connection.execute("SELECT * FROM workflow_schema_meta")] == [
            tuple(row) for row in marker_before]


def test_writer_rejected_leaf_does_not_commit_rollback_or_repair_caller_changes(repository) -> None:
    context = _context(repository)
    connection = sqlite3.connect(repository.db_path, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN IMMEDIATE")
        _install(connection, context)
        connection.execute("UPDATE workflow_fixed_test_contexts SET context_digest=?", ("0" * 64,))
        marker_before = connection.execute("SELECT minimum_reader_version FROM workflow_schema_meta").fetchone()[0]
        changes_before = connection.total_changes
        with pytest.raises(WorkflowFixedTestSchemaError, match="workflow_fixed_test_context_digest_conflict"):
            fixed_schema.read_contexts_in_writer(connection, repository=repository, owner_id=OWNER,
                                                 workflow_id=context.workflow_id)
        assert connection.in_transaction
        assert connection.total_changes == changes_before
        assert connection.execute("SELECT context_digest FROM workflow_fixed_test_contexts").fetchone()[0] == "0" * 64
        assert connection.execute("SELECT minimum_reader_version FROM workflow_schema_meta").fetchone()[0] == marker_before
        connection.rollback()
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name='workflow_fixed_test_contexts'").fetchone() is None
    finally:
        connection.close()


@pytest.mark.parametrize("table,column", [
    ("workflow_fixed_test_contexts", "workspace_id"),
    ("workflow_fixed_test_contexts", "command_id"),
    ("workflow_fixed_test_contexts", "dispatch_token"),
    ("workflow_fixed_test_contexts", "context_digest"),
    ("workflow_fixed_test_contexts", "physical_resource_key"),
    ("workflow_fixed_test_contexts", "qualification_digest"),
    ("workflow_dispatches", "payload_hash"),
])
def test_bounded_invalid_utf8_is_rejected_without_calling_caller_text_decoder(repository, installed,
                                                                            table: str, column: str) -> None:
    # Exactly 64 bytes also passes digest storage-length guards. The inspector
    # must strictly decode bounded BLOBs itself and surface its domain error.
    _corrupt_text(repository, table, column, b"\xff" * 64)
    connection = _readonly(repository)
    try:
        connection.text_factory = _bounded_text
        with pytest.raises(WorkflowFixedTestSchemaError):
            read_contexts(connection, repository=repository, owner_id=OWNER,
                          workflow_id=installed.workflow_id)
    finally:
        connection.close()
