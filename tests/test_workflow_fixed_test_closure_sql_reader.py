"""Reader-22 SQL closure persistence characterization tests.

These tests describe the narrow Hub adapter that must read a closure row from
the caller-owned original receipt transaction.  They intentionally do not
authorize settlement, release, retry, provider execution, or Linux stop.
"""
from __future__ import annotations

import hashlib
from dataclasses import replace

import pytest
from test_workflow_fixed_test_receipt_provenance import (
    _accept,
    _closure_material,
    _receipt_candidate,
)

from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestAuthorityIssuedClosure,
    DagFixedTestPhysicalClosure,
    DagFixedTestPhysicalClosureFacts,
)
from fleet_core.workflow.dag_fixed_test_closure_codec import (
    parse_dag_fixed_test_authority_issued_closure_bytes,
)
from fleet_core.workflow.dag_fixed_test_receipt import DagFixedTestJournalReceipt
from hub.infrastructure.workflow_fixed_test_closure import (
    FixedTestClosurePersistenceObservation,
    WorkflowFixedTestClosureError,
)
from hub.infrastructure.workflow_fixed_test_receipt import (
    WorkflowFixedTestReceiptError,
)
from hub.infrastructure.workflow_fixed_test_schema import inspect_optional_schema


def _read_sql(candidate, connection):
    from hub.infrastructure.workflow_fixed_test_closure import (
        read_authenticated_fixed_test_closure_in_writer,
    )

    return read_authenticated_fixed_test_closure_in_writer(
        connection,
        command=candidate.value.commands.get(candidate.command["command_id"]),
        context=candidate.context,
    )


def test_same_writer_sql_reader_returns_exact_canonical_row(tmp_path):
    candidate = _receipt_candidate(tmp_path, accept=False, closure_schema=True)
    try:
        raw, digest, size = _closure_material(candidate)
        _accept(candidate, closure_bytes=raw, closure_digest=digest, closure_size=size)
        with candidate.value.workflows.transaction(write=False) as connection:
            before = connection.total_changes
            trace = []
            connection.set_trace_callback(trace.append)
            row = _read_sql(candidate, connection)
            connection.set_trace_callback(None)
            assert connection.total_changes == before
            assert connection.in_transaction
            assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)
        assert isinstance(row, FixedTestClosurePersistenceObservation)
        assert row.physical_stop_authority is False
        assert row.settlement_authorized is False
        assert row.occupancy_retained is True
        snapshot = row.snapshot
        assert (snapshot.command_id, snapshot.source_receipt_digest, snapshot.closure_bytes,
                snapshot.closure_digest, snapshot.closure_size) == (
                    candidate.command["command_id"],
                    DagFixedTestJournalReceipt(**candidate.journal_receipt).receipt_digest,
                    raw, digest, size,
                )
    finally:
        candidate.value.runtime.close_all()


def test_same_writer_sql_reader_returns_complete_schema2_issuer_envelope(tmp_path):
    candidate = _receipt_candidate(
        tmp_path, accept=False, closure_schema=True, issuer_envelope=True,
    )
    try:
        raw = candidate.closure_bytes
        digest = candidate.closure_digest
        _accept(candidate)
        with candidate.value.workflows.transaction(write=False) as connection:
            row = _read_sql(candidate, connection)
        assert row.snapshot.closure_bytes == raw
        assert row.snapshot.closure_digest == digest
        assert row.snapshot.closure_size == len(raw)
    finally:
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["inner", "issuer", "digest"])
def test_schema2_sql_reader_rejects_issuer_or_outer_digest_drift(tmp_path, mutation):
    candidate = _receipt_candidate(
        tmp_path, accept=False, closure_schema=True, issuer_envelope=True,
    )
    try:
        issued = candidate.closure_issued
        raw = candidate.closure_bytes
        _accept(candidate)
        with candidate.value.workflows.transaction() as connection:
            connection.execute("PRAGMA ignore_check_constraints=ON")
            if mutation == "inner":
                altered = DagFixedTestAuthorityIssuedClosure(
                    2, issued.closure_type,
                    DagFixedTestPhysicalClosure.from_terminal_proof(
                        candidate.result.terminal_proof,
                        DagFixedTestPhysicalClosureFacts(
                            "sql-reader22-schema2-other", "a" * 64, "b" * 64,
                            "c" * 64, "d" * 64,
                        ),
                    ),
                    issued.issuer_provenance,
                ).canonical_bytes
                altered_digest = hashlib.sha256(altered).hexdigest()
                connection.execute(
                    "UPDATE platform_fixed_test_closure_publications SET closure_bytes=?,closure_digest=?,closure_size=?",
                    (altered, altered_digest, len(altered)),
                )
            elif mutation == "issuer":
                altered = replace(
                    issued,
                    issuer_provenance=replace(
                        issued.issuer_provenance, issuer_id="sql-reader-other-controller",
                    ),
                ).canonical_bytes
                parsed_alternate = parse_dag_fixed_test_authority_issued_closure_bytes(altered)
                assert parsed_alternate.canonical_bytes == altered
                assert parsed_alternate.closure == issued.closure
                assert altered != raw
                connection.execute(
                    "UPDATE platform_fixed_test_closure_publications SET closure_bytes=?,closure_digest=?,closure_size=?",
                    (altered, hashlib.sha256(altered).hexdigest(), len(altered)),
                )
            else:
                connection.execute(
                    "UPDATE platform_fixed_test_closure_publications SET closure_digest=?",
                    ("f" * 64,),
                )
        with (candidate.value.workflows.transaction(write=False) as connection,
              pytest.raises(WorkflowFixedTestClosureError)):
            _read_sql(candidate, connection)
    finally:
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["bytes", "digest", "size", "source"])
def test_same_writer_sql_reader_rechecks_persisted_bytes_and_bindings(tmp_path, mutation):
    candidate = _receipt_candidate(tmp_path, accept=False, closure_schema=True)
    try:
        raw, digest, size = _closure_material(candidate)
        _accept(candidate, closure_bytes=raw, closure_digest=digest, closure_size=size)
        with candidate.value.workflows.transaction() as connection:
            connection.execute("PRAGMA ignore_check_constraints=ON")
            if mutation == "bytes":
                connection.execute(
                    "UPDATE platform_fixed_test_closure_publications SET closure_bytes=?",
                    (b"tampered",),
                )
            elif mutation == "digest":
                connection.execute(
                    "UPDATE platform_fixed_test_closure_publications SET closure_digest=?",
                    ("f" * 64,),
                )
            elif mutation == "size":
                connection.execute(
                    "UPDATE platform_fixed_test_closure_publications SET closure_size=1"
                )
            else:
                connection.execute(
                    "UPDATE platform_fixed_test_closure_publications SET source_receipt_digest=?",
                    ("f" * 64,),
                )
        with (candidate.value.workflows.transaction(write=False) as connection,
              pytest.raises((WorkflowFixedTestClosureError, WorkflowFixedTestReceiptError))):
            _read_sql(candidate, connection)
    finally:
        candidate.value.runtime.close_all()


def test_missing_or_duplicate_sql_closure_row_fails_closed(tmp_path):
    candidate = _receipt_candidate(tmp_path, accept=False, closure_schema=True)
    try:
        raw, digest, size = _closure_material(candidate)
        _accept(candidate, closure_bytes=raw, closure_digest=digest, closure_size=size)
        with candidate.value.workflows.transaction() as connection:
            connection.execute(
                "DELETE FROM platform_fixed_test_closure_publications WHERE command_id=?",
                (candidate.command["command_id"],),
            )
        with (candidate.value.workflows.transaction(write=False) as connection,
              pytest.raises((WorkflowFixedTestClosureError, WorkflowFixedTestReceiptError))):
            _read_sql(candidate, connection)
    finally:
        candidate.value.runtime.close_all()


def test_reader21_rejects_an_authority_bearing_closure_table(tmp_path):
    candidate = _receipt_candidate(tmp_path, accept=False, closure_schema=False)
    try:
        with candidate.value.workflows.transaction() as connection:
            connection.execute(
                "CREATE TABLE platform_fixed_test_closure_publications(command_id TEXT)"
            )
        with (candidate.value.workflows.transaction(write=False) as connection,
              pytest.raises(Exception, match="workflow_fixed_test")):
            inspect_optional_schema(connection, repository=candidate.value.workflows)
    finally:
        candidate.value.runtime.close_all()
