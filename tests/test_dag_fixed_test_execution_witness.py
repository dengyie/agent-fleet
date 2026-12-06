"""Witness provenance through the original concrete provider lifecycle.

The Linux controller remains the retained fixture port from provider tests;
claim/fence, materialization, publication and journal completion are real.
"""
from __future__ import annotations

import copy
import hashlib
from dataclasses import replace

import pytest

from test_workflow_fixed_test_provider import retained, run
from fleet_core.remote_workflow_test import RemoteTestError
from fleet_core.workflow.dag_fixed_test_execution_witness import (
    DagFixedTestExecutionWitnessError,
    NoProviderInvocationLifecycle,
    NoProviderUsageAuthority,
    parse_dag_fixed_test_execution_witness,
    usage_scope_digest,
)
from fleet_core.workflow.identity import canonical_json
from tools.platform.workflow_fixed_test_execution_witness import RetainedFixedTestExecutionWitnessProducer


def _receipt(value):
    stored = value.fixture.journal.get(value.request.command_id)
    return value.provider.execution_witness_for_receipt(
        journal=value.fixture.journal, command_id=value.request.command_id,
        result=stored["result"],
    )


def _witness(value):
    run(value)
    return parse_dag_fixed_test_execution_witness(_receipt(value)["witness_bytes"])


def test_witness_round_trip_binds_preexecution_scope_and_retained_closure(retained, monkeypatch):
    original = type(retained.controller).execute
    scopes = []

    def execute(controller):
        producer = retained.provider._execution_witness_producer
        assert producer is not None
        assert producer._witness is None and producer._capture is None
        assert producer._started is True and producer._finished is False
        assert producer._claim is retained.provider._claim
        assert producer._journal._fence_is_held(retained.request.command_id)
        assert producer._claim._consumed and not producer._claim._revoked
        scopes.append(producer.scope)
        return original(controller)

    monkeypatch.setattr(type(retained.controller), "execute", execute)
    witness = _witness(retained)
    assert parse_dag_fixed_test_execution_witness(witness.canonical_bytes) == witness
    scopes[0].bind(witness.identity)
    assert scopes[0].scope_digest == usage_scope_digest(witness.identity)
    assert witness.identity.credential_digest == hashlib.sha256(
        retained.fixture.receiver.credential.encode()).hexdigest()
    lineage = retained.fixture.journal.fixed_test_closure_lineage(retained.request.command_id)
    assert witness.identity.closure_digest == lineage.artifact_digest
    assert witness.identity.execution_result_digest == lineage.execution_result_digest
    assert witness.physical_stop.controller_scope_id == retained.controller.scope_id
    assert witness.provider_zero.provider_tokens == witness.provider_zero.provider_requests == 0
    assert retained.events.count("execute") == 1


def test_post_result_counter_cannot_establish_execution_authority(retained):
    witness = _witness(retained)
    with pytest.raises(DagFixedTestExecutionWitnessError,
                       match="fixed_test_usage_preexecution_authority_required"):
        NoProviderInvocationLifecycle(identity=witness.identity)
    with pytest.raises(DagFixedTestExecutionWitnessError,
                       match="fixed_test_usage_preexecution_authority_required"):
        RetainedFixedTestExecutionWitnessProducer(provider=retained.provider)


def test_arbitrary_protocol_cannot_self_report_zero():
    class ArbitrarySurface:
        def seal_no_provider_snapshot(self, **kwargs):
            return {"invocation_attempts": 0, "in_flight_invocations": 0}

        def assert_owns_snapshot(self, **kwargs):
            return None

    with pytest.raises(DagFixedTestExecutionWitnessError,
                       match="fixed_test_usage_preexecution_authority_required"):
        NoProviderUsageAuthority(surface=ArbitrarySurface())
    with pytest.raises(DagFixedTestExecutionWitnessError,
                       match="fixed_test_usage_preexecution_authority_required"):
        RetainedFixedTestExecutionWitnessProducer(provider=ArbitrarySurface())


def test_provider_invocation_attempt_poisons_original_boundary(retained, monkeypatch):
    original = type(retained.controller).execute

    def execute(controller):
        with pytest.raises(DagFixedTestExecutionWitnessError,
                           match="fixed_test_usage_provider_invocation_forbidden"):
            retained.provider._execution_witness_producer.provider_invocation_attempt()
        return original(controller)

    monkeypatch.setattr(type(retained.controller), "execute", execute)
    with pytest.raises(RemoteTestError, match="fixed_test_usage_boundary_unknown"):
        run(retained)
    assert retained.provider._execution_witness_producer._witness is None
    assert retained.provider.outcome.occupancy_retained


@pytest.mark.parametrize("mutation", ["copied_authority", "copied_proof", "copied_closure", "credential", "producer"])
def test_copied_or_changed_retained_authority_cannot_seal(retained, monkeypatch, mutation):
    original = RetainedFixedTestExecutionWitnessProducer.seal

    def seal(producer, **kwargs):
        if mutation == "copied_authority":
            kwargs["closure_authority"] = copy.copy(kwargs["closure_authority"])
        elif mutation == "copied_proof":
            kwargs["authority_proof"] = replace(kwargs["authority_proof"])
        elif mutation == "copied_closure":
            kwargs["closure"] = replace(kwargs["closure"])
        elif mutation == "credential":
            retained.fixture.receiver.credential = "changed-credential"
        else:
            retained.provider._execution_witness_producer = copy.copy(producer)
        return original(producer, **kwargs)

    monkeypatch.setattr(RetainedFixedTestExecutionWitnessProducer, "seal", seal)
    with pytest.raises(RemoteTestError, match="fixed_test_usage_"):
        run(retained)
    assert retained.provider.outcome.occupancy_retained


def test_uncertain_capture_never_issues_witness(retained):
    retained.state.fail_at = "execute"
    with pytest.raises(RemoteTestError):
        run(retained)
    assert retained.provider._execution_witness_producer._witness is None
    assert retained.provider._execution_witness_producer._unknown


def test_receipt_accessor_rejects_other_journal_and_changed_result(retained):
    _witness(retained)
    stored = retained.fixture.journal.get(retained.request.command_id)
    with pytest.raises(DagFixedTestExecutionWitnessError):
        retained.provider.execution_witness_for_receipt(
            journal=object(), command_id=retained.request.command_id, result=stored["result"])
    changed = copy.deepcopy(stored["result"])
    changed["state"] = "unknown"
    with pytest.raises(DagFixedTestExecutionWitnessError):
        retained.provider.execution_witness_for_receipt(
            journal=retained.fixture.journal, command_id=retained.request.command_id, result=changed)


@pytest.mark.parametrize("mutation", ["identity", "requests", "scope", "snapshot", "bool", "unknown_field", "noncanonical", "duplicate"])
def test_witness_parser_rejects_tampering(retained, mutation):
    witness = _witness(retained)
    payload = witness.payload()
    if mutation == "identity":
        payload["identity"]["node_boot_id"] = "other-boot"
    elif mutation == "requests":
        payload["provider_zero"]["provider_requests"] = 1
    elif mutation == "scope":
        payload["provider_zero"]["usage_scope_digest"] = "a" * 64
    elif mutation == "snapshot":
        payload["provider_zero"]["usage_snapshot_digest"] = "a" * 64
    elif mutation == "bool":
        payload["provider_zero"]["provider_requests"] = False
    elif mutation == "unknown_field":
        payload["trusted"] = True
    raw = canonical_json(payload)
    if mutation == "noncanonical":
        raw += b"\n"
    elif mutation == "duplicate":
        raw = b'{"schema_version":1,' + raw[1:]
    with pytest.raises(DagFixedTestExecutionWitnessError):
        parse_dag_fixed_test_execution_witness(raw)


def test_journal_durably_binds_original_witness_to_terminal_receipt(retained):
    _witness(retained)
    stored = retained.fixture.journal.fixed_test_execution_witness(retained.request.command_id)
    assert stored["witness_bytes"] == _receipt(retained)["witness_bytes"]
    from fleet_core.workflow.dag_fixed_test_receipt import DagFixedTestJournalReceipt
    receipt = DagFixedTestJournalReceipt(**retained.fixture.journal.terminal_receipt(retained.request.command_id))
    assert stored["receipt_digest"] == receipt.receipt_digest


def test_journal_restart_reads_witness_without_reexecution(retained):
    from tools.platform.journal import NodeJournal
    _witness(retained)
    before = tuple(retained.events)
    original = retained.fixture.journal.fixed_test_execution_witness(retained.request.command_id)
    restarted = NodeJournal(retained.fixture.journal.path)
    restarted.init()
    assert restarted.fixed_test_execution_witness(retained.request.command_id) == original
    assert tuple(retained.events) == before


def test_legacy_journal_migration_does_not_backfill_post_result_witness(retained):
    import sqlite3
    from tools.platform.journal import NodeJournal
    _witness(retained)
    with sqlite3.connect(retained.fixture.journal.path) as connection:
        connection.execute("DROP TABLE fixed_test_execution_witness")
    restarted = NodeJournal(retained.fixture.journal.path)
    restarted.init()
    assert restarted.get(retained.request.command_id)["state"] == "succeeded"
    assert restarted.fixed_test_execution_witness(retained.request.command_id) is None


@pytest.mark.parametrize("column,value", [
    ("receipt_digest", "a" * 64),
    ("witness_digest", "b" * 64),
    ("witness_size", 1),
    ("witness_payload", b'{"schema_version":1}'),
    ("witness_payload", b"\xff"),
])
def test_journal_reader_rejects_tampered_witness(retained, column, value):
    import sqlite3
    from tools.platform.journal import JournalError
    _witness(retained)
    with sqlite3.connect(retained.fixture.journal.path) as connection:
        connection.execute(f"UPDATE fixed_test_execution_witness SET {column}=?", (value,))
    with pytest.raises(JournalError, match="journal_fixed_test_witness_"):
        retained.fixture.journal.fixed_test_execution_witness(retained.request.command_id)


@pytest.mark.parametrize("table,column,value", [
    ("command_journal", "state", "unknown"),
    ("fixed_test_closure_lineage", "lineage_digest", "a" * 64),
    ("fixed_test_closure_lineage", "publication_state", "unknown"),
])
def test_journal_reader_rejects_conflicting_terminal_lineage(retained, table, column, value):
    import sqlite3
    from tools.platform.journal import JournalError
    _witness(retained)
    with sqlite3.connect(retained.fixture.journal.path) as connection:
        connection.execute(f"UPDATE {table} SET {column}=?", (value,))
    with pytest.raises(JournalError, match="journal_fixed_test_witness_"):
        retained.fixture.journal.fixed_test_execution_witness(retained.request.command_id)


def test_witness_insert_failure_rolls_back_terminal_result(retained, monkeypatch):
    import sqlite3
    journal = retained.fixture.journal

    class FailingConnection(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if sql.startswith("INSERT INTO fixed_test_execution_witness"):
                raise sqlite3.OperationalError("injected witness write failure")
            return super().execute(sql, *args, **kwargs)

    def connect():
        connection = sqlite3.connect(str(journal.path), isolation_level=None, factory=FailingConnection)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    monkeypatch.setattr(journal, "_connect", connect)
    from tools.platform.journal import JournalError
    with pytest.raises(RemoteTestError, match="dag_fixed_test_first_claim_unavailable") as error:
        run(retained)
    assert isinstance(error.value.__cause__, JournalError)
    assert error.value.__cause__.code == "journal_store"
    assert isinstance(error.value.__cause__.__cause__, sqlite3.OperationalError)
    assert "injected witness write failure" in str(error.value.__cause__.__cause__)
    assert journal.get(retained.request.command_id)["state"] == "running"
    assert journal.fixed_test_execution_witness(retained.request.command_id) is None
    assert journal.terminal_receipt(retained.request.command_id) is None
    assert retained.provider.outcome.occupancy_retained


def test_unknown_recovery_never_backfills_witness(retained):
    retained.state.fail_at = "execute"
    with pytest.raises(RemoteTestError):
        run(retained)
    recovered = retained.fixture.journal.lookup_fixed_test(retained.command, now=101)
    assert recovered["status"] == "unknown"
    assert retained.fixture.journal.fixed_test_execution_witness(retained.request.command_id) is None


def test_postexecution_claim_cannot_retain_new_or_copied_producer(retained):
    from tools.platform.journal import JournalError
    _witness(retained)
    producer = retained.provider._execution_witness_producer
    for value in (producer, copy.copy(producer), object()):
        with pytest.raises(JournalError, match="journal_fixed_test_witness_authority_unavailable"):
            retained.fixture.journal._retain_fixed_test_witness_producer(producer._claim, value)
