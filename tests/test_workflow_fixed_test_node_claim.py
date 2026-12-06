"""Original first-claim authority and lookup-only manual recovery.

The plumbing provider is deliberately not Linux qualification evidence. These
tests verify journal/consumer authority before any physical provider is used.
"""
from __future__ import annotations

import copy
import hashlib
import multiprocessing
import os
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest

pytest_plugins = ("test_workflow_dag_command_consumer",)

from test_workflow_dag_command_consumer import command, install_plumbing_provider

from fleet_core.platform_command import canonical_command_bytes
from fleet_core.remote_workflow_test import RemoteTestError
from fleet_core.workflow.dag_fixed_test_lineage import (
    DagFixedTestClosurePublicationLineage,
)
from fleet_core.workflow.dag_fixed_test_receipt import dag_fixed_test_result_digest
from tools.platform import journal_execution_lock as execution_lock
from tools.platform.journal import (
    JournalError,
    NodeJournal,
    _enable_wal,
    _FixedTestFirstClaim,
)
from tools.platform.journal_execution_lock import JournalExecutionFenceError
from tools.platform.node_client import NodeClient
from tools.platform.node_executor import NodeToolExecutor


def _process_try_execution_fence(path, command_id, result_queue):
    journal = NodeJournal(path)
    journal.init()
    try:
        with journal.fixed_test_execution_fence(command_id):
            result_queue.put("acquired")
    except JournalExecutionFenceError as exc:
        result_queue.put(exc.code)


def _process_bootstrap_execution_fence(path, start, result_queue):
    assert start.wait(5)
    journal = NodeJournal(path)
    journal.init()
    result_queue.put(journal._execution_identity.values() if journal._execution_identity else None)


def _process_try_recovery(path, signed, mutation, result_queue):
    journal = NodeJournal(path)
    journal.init()
    if mutation == "begin":
        outcome = journal.begin(signed["command_id"], command=signed, now=101)
    elif mutation == "lookup":
        outcome = journal.lookup_fixed_test(signed, now=101)
    elif mutation == "finish":
        outcome = journal.finish(signed["command_id"], "unknown", {}, now=101)
    else:
        outcome = None
        journal.recover_unknown(now=101)
    result_queue.put((outcome, journal.get(signed["command_id"]), journal.pending_receipts()))


def client_at(setup, path):
    journal = NodeJournal(path)
    journal.init()
    unbound = setup.executor
    bound = type(unbound)(unbound.receiver, launcher=unbound.launcher,
        clock=unbound.clock, should_cancel=unbound.should_cancel,
        provider=unbound.provider, expected_fixed_test_journal=journal)
    bound._run = unbound._run
    bound.runner.run = unbound.runner.run
    setup.executor = bound
    tool = NodeToolExecutor(None, workflow_test_executor=setup.executor,
        capability_prepare=lambda value: dict(value))
    client = NodeClient(journal, executor=tool, clock=lambda: 100,
        node_id=setup.request.node_id, public_key=setup.public)
    return client, journal, tool


def test_direct_signed_provider_entry_requires_original_first_claim(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    client_at(setup, tmp_path / "node.db")

    with pytest.raises(RemoteTestError, match="dag_fixed_test_first_claim_unavailable") as error:
        setup.executor.execute(command(setup))

    assert error.value.uncertain is True
    assert provider.calls == []


def _lineage_for(setup, signed, *, state="published", changed=None):
    digest = hashlib.sha256(canonical_command_bytes(signed)).hexdigest()
    values = {
        "schema_version": 1,
        "lineage_type": "dag-fixed-test-closure-publication-lineage",
        "command_id": signed["command_id"],
        "command_digest": digest,
        "args_hash": signed["args_hash"],
        "context_digest": setup.request.context_digest,
        "binding_digest": setup.request.binding_digest,
        "node_id": setup.request.node_id,
        "node_boot_id": setup.request.node_boot_id,
        "physical_resource_key": setup.request.physical_resource_key,
        "qualification_digest": setup.request.qualification_digest,
        "execution_result_digest": "a" * 64,
        "publication_state": state,
        "artifact_id": "artifact-1" if state == "published" else None,
        "artifact_digest": "b" * 64 if state == "published" else None,
        "artifact_size": 12 if state == "published" else None,
        "source_receipt_digest": None,
        "error_code": None if state == "published" else "closure_unknown",
    }
    values.update(changed or {})
    return DagFixedTestClosurePublicationLineage(**values)


def test_closure_lineage_requires_consumed_claim_and_execution_fence(setup, tmp_path):
    _client, journal, _tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    claim = journal.claim_fixed_test(signed, now=100)
    lineage = _lineage_for(setup, signed)
    with pytest.raises(JournalError, match="authority_unavailable"):
        journal.record_fixed_test_closure_lineage(claim, lineage, now=100)
    with journal.fixed_test_execution_fence(signed["command_id"]):
        journal._consume_fixed_test_claim(claim, signed)
        recorded = journal.record_fixed_test_closure_lineage(claim, lineage, now=100)
        assert recorded is lineage
        assert journal.fixed_test_closure_lineage(signed["command_id"]) == lineage


def test_closure_lineage_is_one_shot_and_replay_exact(setup, tmp_path):
    _client, journal, _tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    claim = journal.claim_fixed_test(signed, now=100)
    lineage = _lineage_for(setup, signed)
    with journal.fixed_test_execution_fence(signed["command_id"]):
        journal._consume_fixed_test_claim(claim, signed)
        journal.record_fixed_test_closure_lineage(claim, lineage, now=100)
        assert journal.record_fixed_test_closure_lineage(claim, lineage, now=101) == lineage
        with pytest.raises(JournalError, match="lineage_conflict"):
            journal.record_fixed_test_closure_lineage(
                claim, _lineage_for(setup, signed, changed={"artifact_size": 13}), now=101,
            )
    restarted = NodeJournal(journal.path)
    restarted.init()
    assert restarted.fixed_test_closure_lineage(signed["command_id"]) == lineage


def test_unknown_lineage_is_durable_and_retains_occupancy(setup, tmp_path):
    _client, journal, _tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    claim = journal.claim_fixed_test(signed, now=100)
    lineage = _lineage_for(setup, signed, state="unknown")
    with journal.fixed_test_execution_fence(signed["command_id"]):
        journal._consume_fixed_test_claim(claim, signed)
        journal.record_fixed_test_closure_lineage(claim, lineage, now=100)
    stored = journal.fixed_test_closure_lineage(signed["command_id"])
    assert stored is not None and stored.publication_state == "unknown"
    assert journal.get(signed["command_id"])["state"] == "running"


def test_finish_rejects_result_digest_that_does_not_match_published_lineage(setup, tmp_path):
    _client, journal, _tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    claim = journal.claim_fixed_test(signed, now=100)
    lineage = _lineage_for(setup, signed, changed={
        "execution_result_digest": dag_fixed_test_result_digest({"expected": True}),
    })
    with journal.fixed_test_execution_fence(signed["command_id"]):
        journal._consume_fixed_test_claim(claim, signed)
        journal.record_fixed_test_closure_lineage(claim, lineage, now=100)
        with pytest.raises(JournalError, match="result_invalid"):
            journal._finish_fixed_test_result(
                claim, "succeeded", {"state": "succeeded", "result": {"actual": True},
                "command_id": signed["command_id"]}, now=100,
            )
    assert journal.get(signed["command_id"])["state"] == "running"


def test_finish_validates_success_even_without_publication_lineage(setup, tmp_path):
    _client, journal, _tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    claim = journal.claim_fixed_test(signed, now=100)
    with journal.fixed_test_execution_fence(signed["command_id"]):
        journal._consume_fixed_test_claim(claim, signed)
        assert journal.fixed_test_closure_lineage(signed["command_id"]) is None
        with pytest.raises(JournalError, match="result_invalid"):
            journal._finish_fixed_test_result(
                claim, "succeeded", {"state": "succeeded", "result": {"actual": True},
                "command_id": signed["command_id"]}, now=100,
            )
        assert journal.get(signed["command_id"])["state"] == "running"
        assert journal.pending_receipts() == []
        assert journal._active_fixed_claims[signed["command_id"]] is claim
        assert claim._revoked is False


def test_lineage_schema_drift_fails_closed_without_repair(tmp_path):
    path = tmp_path / "node.db"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE fixed_test_closure_lineage(command_id TEXT PRIMARY KEY, private TEXT)"
        )
    with pytest.raises(JournalError, match="lineage_schema_unavailable"):
        NodeJournal(path).init()
    with sqlite3.connect(path) as connection:
        columns = [row[1] for row in connection.execute(
            "PRAGMA table_info(fixed_test_closure_lineage)"
        )]
    assert columns == ["command_id", "private"]


def test_original_client_claim_reaches_provider_once_and_terminal_replays(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    client, journal, _tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)

    first = client.handle(signed)
    second = client.handle(signed)

    assert first == second
    assert first["status"] == "succeeded"
    assert journal.terminal_receipt(signed["command_id"])["journal_state"] == "succeeded"
    assert [call[0] for call in provider.calls] == ["prepare", "execute"]


def test_first_claim_is_one_use_and_copied_values_cannot_restore_authority(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    _client, journal, tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    original = journal.claim_fixed_test(signed, now=100)

    copied = copy.copy(original)
    rejected = tool.execute_claimed(signed, claim=copied)
    assert rejected["state"] == "unknown"
    assert rejected["error_code"] == "dag_fixed_test_first_claim_unavailable"
    assert provider.calls == []

    accepted = tool.execute_claimed(signed, claim=original)
    reused = tool.execute_claimed(signed, claim=original)

    assert accepted["state"] == "succeeded"
    assert reused["state"] == "unknown"
    assert reused["error_code"] == "dag_fixed_test_first_claim_unavailable"
    assert [call[0] for call in provider.calls] == ["prepare", "execute"]
    with pytest.raises(JournalError):
        journal.claim_fixed_test(signed, now=100)


def test_boolean_admission_and_noop_consumer_cannot_forge_authority(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    _client, journal, tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)

    admission = journal.begin(signed["command_id"], command=signed, now=100)
    assert admission["claimed"] is True
    assert type(admission["fixed_test_claim"]).__name__ == "_FixedTestFirstClaim"
    assert not hasattr(journal, "issue_fixed_test_claim")

    class NoopConsumer:
        def consume(self, _command):
            return None

    forged = tool.execute_claimed(signed, claim={"claimed": True})
    noop = tool.execute_claimed(signed, claim=NoopConsumer())

    assert forged["state"] == noop["state"] == "unknown"
    assert forged["error_code"] == noop["error_code"] == "dag_fixed_test_first_claim_unavailable"
    assert provider.calls == []
    # The forged attempts cannot consume or replace the capability created by
    # the original insertion.
    accepted = tool.execute_claimed(signed, claim=admission["fixed_test_claim"])
    assert accepted["state"] == "succeeded"
    assert [call[0] for call in provider.calls] == ["prepare", "execute"]


def test_claim_is_bound_to_issuing_journal_and_cannot_be_reissued(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    _client, journal, tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    claim = journal.claim_fixed_test(signed, now=100)

    # A replacement journal over the same durable file has no process-local
    # authority to reconstruct the first-claim capability.
    restarted = NodeJournal(journal.path)
    restarted.init()
    with pytest.raises(JournalError):
        restarted.claim_fixed_test(signed, now=100)
    rejected = tool.execute_claimed(signed, claim=claim)
    assert rejected["state"] == "unknown"
    assert rejected["error_code"] == (
        "dag_fixed_test_first_claim_unavailable"
    )
    assert provider.calls == []


def test_revoked_claim_cannot_be_reissued_after_lookup_recovery(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    client, journal, tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    claim = journal.claim_fixed_test(signed, now=100)

    assert client.recover_fixed_test(signed)["status"] == "unknown"
    with pytest.raises(JournalError):
        journal.claim_fixed_test(signed, now=100)
    late = tool.execute_claimed(signed, claim=claim)

    assert late["state"] == "unknown"
    assert late["error_code"] == "dag_fixed_test_first_claim_unavailable"
    assert provider.calls == []


def test_exact_claim_type_with_forged_journal_does_not_enter_provider(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    _client, journal, tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    original = journal.claim_fixed_test(signed, now=100)

    class NoopJournal:
        def _consume_fixed_test_claim(self, *_args):
            return None

    forged = _FixedTestFirstClaim(NoopJournal(), original.command_id,
        original.command_digest, original.args_hash)
    rejected = tool.execute_claimed(signed, claim=forged)

    assert rejected["state"] == "unknown"
    assert rejected["error_code"] == "dag_fixed_test_first_claim_unavailable"
    assert provider.calls == []


def test_expired_terminal_command_can_only_recover_original_history(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    client, journal, _tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    original = client.handle(signed)
    receipt = journal.terminal_receipt(signed["command_id"])
    provider.calls.clear()
    client.clock = lambda: 200

    recovered = client.recover_fixed_test(signed)

    assert recovered["status"] == original["status"]
    assert recovered["result"] == original["result"]
    assert recovered["execution_authorized"] is False
    assert journal.terminal_receipt(signed["command_id"]) == receipt
    assert provider.calls == []


def test_expired_missing_recovery_creates_no_durable_history(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    client, journal, _tool = client_at(setup, tmp_path / "node.db")
    client.clock = lambda: 200
    signed = command(setup)

    recovered = client.recover_fixed_test(signed)

    assert recovered["status"] == "unknown"
    assert recovered["execution_authorized"] is False
    assert recovered["deferred"] is True
    assert journal.get(signed["command_id"]) is None
    assert provider.calls == []


def test_concurrent_consumers_can_enter_provider_only_once(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    _client, journal, tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    claim = journal.claim_fixed_test(signed, now=100)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda _index: tool.execute_claimed(signed, claim=claim), range(2),
        ))

    assert sorted(result["state"] for result in results) == ["succeeded", "unknown"]
    assert [call[0] for call in provider.calls] == ["prepare", "execute"]


def test_second_journal_recovery_commits_before_consume_blocks_provider(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    _client, journal, tool = client_at(setup, tmp_path / "node.db")
    recovery_journal = NodeJournal(journal.path)
    recovery_journal.init()
    signed = command(setup)
    claim = journal.claim_fixed_test(signed, now=100)
    recovery_done = threading.Event()
    recovery_result = {}
    original_transaction = recovery_journal._transaction

    @contextmanager
    def record_recovery_commit(*, write=False):
        with original_transaction(write=write) as connection:
            yield connection
        if write:
            recovery_done.set()

    recovery_journal._transaction = record_recovery_commit

    def recover():
        recovery_result["value"] = recovery_journal.lookup_fixed_test(signed, now=101)

    thread = threading.Thread(target=recover)
    thread.start()
    assert recovery_done.wait(2)
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert recovery_result["value"]["status"] == "unknown"

    late = tool.execute_claimed(signed, claim=claim)
    assert late["state"] == "unknown"
    assert late["error_code"] == "dag_fixed_test_first_claim_unavailable"
    assert provider.calls == []


def test_consume_writer_linearizes_before_second_journal_recovery(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    _client, journal, tool = client_at(setup, tmp_path / "node.db")
    recovery_journal = NodeJournal(journal.path)
    recovery_journal.init()
    signed = command(setup)
    claim = journal.claim_fixed_test(signed, now=100)
    consume_entered = threading.Event()
    release_consume = threading.Event()
    recovery_attempted = threading.Event()
    recovery_done = threading.Event()
    original_consume_transaction = journal._transaction
    original_recovery_transaction = recovery_journal._transaction

    @contextmanager
    def gate_consume(*, write=False):
        with original_consume_transaction(write=write) as connection:
            if write:
                consume_entered.set()
                assert release_consume.wait(2)
            yield connection

    @contextmanager
    def observe_recovery(*, write=False):
        if write:
            recovery_attempted.set()
        with original_recovery_transaction(write=write) as connection:
            yield connection
        if write:
            recovery_done.set()

    journal._transaction = gate_consume
    recovery_journal._transaction = observe_recovery
    consume_result = {}
    recovery_result = {}

    def consume():
        consume_result["value"] = tool.execute_claimed(signed, claim=claim)

    def recover():
        recovery_result["value"] = recovery_journal.lookup_fixed_test(signed, now=101)

    consume_thread = threading.Thread(target=consume)
    consume_thread.start()
    assert consume_entered.wait(2)
    recovery_thread = threading.Thread(target=recover)
    recovery_thread.start()
    assert recovery_attempted.wait(2)
    assert not recovery_done.is_set()
    release_consume.set()
    consume_thread.join(timeout=2)
    recovery_thread.join(timeout=2)
    assert not consume_thread.is_alive()
    assert not recovery_thread.is_alive()

    assert consume_result["value"]["state"] == "succeeded"
    assert recovery_result["value"]["status"] in {"unknown", "succeeded"}
    state = journal.get(signed["command_id"])["state"]
    if recovery_result["value"]["status"] == "succeeded":
        assert state == "succeeded"
    elif recovery_result["value"].get("deferred"):
        assert state in {"running", "succeeded"}
    else:
        assert state == "unknown"
    assert [call[0] for call in provider.calls] == ["prepare", "execute"]


def test_recovery_before_claim_consumption_prevents_late_provider_entry(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    client, journal, tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    first = journal.claim_fixed_test(signed, now=100)

    recovered = client.recover_fixed_test(signed)
    late = tool.execute_claimed(signed, claim=first)

    assert recovered["status"] == "unknown"
    assert recovered["occupancy_retained"] is True
    assert late["state"] == "unknown"
    assert late["error_code"] == "dag_fixed_test_first_claim_unavailable"
    assert provider.calls == []
    assert journal.get(signed["command_id"])["state"] == "unknown"


def test_missing_recovery_lookup_never_creates_claim_or_calls_executor(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    client, journal, _tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)

    recovered = client.recover_fixed_test(signed)

    assert recovered == {"command_id": signed["command_id"], "status": "unknown",
        "result": {"reason": "dag_fixed_test_lookup_unavailable"}, "deferred": True,
        "execution_authorized": False, "occupancy_retained": True}
    assert journal.get(signed["command_id"]) is None
    assert provider.calls == []
    with sqlite3.connect(journal.path) as connection:
        assert connection.execute("SELECT count(*) FROM command_dag_bindings").fetchone()[0] == 0


def test_recovered_terminal_returns_original_bytes_without_provider(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    client, journal, _tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    original = client.handle(signed)
    before = journal.terminal_receipt(signed["command_id"])
    provider.calls.clear()

    recovered = client.recover_fixed_test(signed)

    assert recovered["status"] == original["status"]
    assert recovered["result"] == original["result"]
    assert recovered["execution_authorized"] is False
    assert recovered["occupancy_retained"] is True
    assert journal.terminal_receipt(signed["command_id"]) == before
    assert provider.calls == []


def test_recovery_changed_signed_identity_rejects_and_preserves_running(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    client, journal, _tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    journal.begin(signed["command_id"], command=signed, now=100)
    changed = command(setup, changes={"expires_at": 151})

    recovered = client.recover_fixed_test(changed)

    assert recovered["status"] == "rejected"
    assert recovered["reason"] == "command_binding_conflict"
    assert recovered["deferred"] is True
    assert journal.get(signed["command_id"])["state"] == "running"
    assert provider.calls == []


def test_lookup_corrupt_association_never_mutates_or_executes(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    client, journal, _tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    journal.begin(signed["command_id"], command=signed, now=100)
    with sqlite3.connect(journal.path) as connection:
        connection.execute("UPDATE command_dag_bindings SET node_boot_id='changed'")

    recovered = client.recover_fixed_test(signed)

    assert recovered["status"] == "rejected"
    assert recovered["reason"] == "command_binding_corrupt"
    assert provider.calls == []
    with pytest.raises(JournalError):
        journal.get(signed["command_id"])


def test_recovery_after_consume_commit_cannot_invalidate_before_provider_prepare(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    _client, journal, tool = client_at(setup, tmp_path / "node.db")
    recovery_journal = NodeJournal(journal.path)
    recovery_journal.init()
    signed = command(setup)
    claim = journal.claim_fixed_test(signed, now=100)
    committed = threading.Event()
    release = threading.Event()
    transaction = journal._transaction

    @contextmanager
    def pause_after_commit(*, write=False):
        with transaction(write=write) as connection:
            yield connection
        if write:
            committed.set()
            assert release.wait(5)

    journal._transaction = pause_after_commit
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(tool.execute_claimed, signed, claim=claim)
        try:
            assert committed.wait(5)
            assert provider.calls == []
            recovered = recovery_journal.lookup_fixed_test(signed, now=101)
            assert recovered.get("deferred") is True
            assert recovered["occupancy_retained"] is True
            assert journal.get(signed["command_id"])["state"] == "running"
            assert journal.terminal_receipt(signed["command_id"]) is None
        finally:
            release.set()
        assert future.result(timeout=5)["state"] == "succeeded"
    assert [call[0] for call in provider.calls] == ["prepare", "execute"]


@pytest.mark.parametrize("replacement", ["other_database", "same_path_replacement"])
def test_executor_rejects_claims_from_a_journal_other_than_its_bound_original(setup, tmp_path, replacement):
    provider = install_plumbing_provider(setup)
    _client, original, tool = client_at(setup, tmp_path / "node.db")
    path = original.path if replacement == "same_path_replacement" else tmp_path / "other.db"
    other = NodeJournal(path)
    other.init()
    signed = command(setup)
    claim = other.claim_fixed_test(signed, now=100)

    rejected = tool.execute_claimed(signed, claim=claim)

    assert rejected["state"] == "unknown"
    assert rejected["error_code"] == "dag_fixed_test_first_claim_unavailable"
    assert provider.calls == []
    assert other.get(signed["command_id"])["state"] == "running"


def test_provider_lifecycle_fence_defers_recovery_until_local_call_returns(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    client, journal, _tool = client_at(setup, tmp_path / "node.db")
    recovery_journal = NodeJournal(journal.path)
    recovery_journal.init()
    signed = command(setup)
    entered = threading.Event()
    release = threading.Event()
    original_execute = provider.execute

    def blocked_execute(**kwargs):
        entered.set()
        assert release.wait(5)
        return original_execute(**kwargs)

    provider.execute = blocked_execute
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(client.handle, signed)
        try:
            assert entered.wait(5)
            recovered = recovery_journal.lookup_fixed_test(signed, now=101)
            assert recovered["status"] == "unknown"
            assert recovered["deferred"] is True
            assert recovered["occupancy_retained"] is True
            assert journal.get(signed["command_id"])["state"] == "running"
            assert journal.terminal_receipt(signed["command_id"]) is None
        finally:
            release.set()
        assert future.result(timeout=5)["status"] == "succeeded"
    assert journal.get(signed["command_id"])["state"] == "succeeded"


@pytest.mark.skipif(os.name != "posix", reason="execution fences require POSIX flock")
def test_execution_fence_is_cross_process_and_lock_file_remains_stable(setup, tmp_path):
    _client, journal, _tool = client_at(setup, tmp_path / "node.db")
    context = multiprocessing.get_context("spawn")
    result_queue = context.Queue()
    lock_files = list(tmp_path.glob(".journal-exec-*.lock"))
    assert not lock_files
    with journal.fixed_test_execution_fence("command-process-fence"):
        lock_files = list(tmp_path.glob(".journal-exec-*.lock"))
        assert len(lock_files) == 1
        lock_identity = (lock_files[0].stat().st_dev, lock_files[0].stat().st_ino)
        process = context.Process(target=_process_try_execution_fence,
            args=(str(journal.path), "command-process-fence", result_queue))
        process.start()
        process.join(timeout=5)
        assert not process.is_alive()
        assert process.exitcode == 0
        assert result_queue.get(timeout=2) == "journal_execution_fence_busy"
    assert lock_files[0].exists()
    assert (lock_files[0].stat().st_dev, lock_files[0].stat().st_ino) == lock_identity


@pytest.mark.skipif(os.name != "posix", reason="execution fences require POSIX flock")
def test_canonical_path_alias_shares_fence_identity(setup, tmp_path):
    _client, journal, _tool = client_at(setup, tmp_path / "node.db")
    alias = tmp_path / "node-alias.db"
    alias.symlink_to(journal.path)
    alias_journal = NodeJournal(alias)
    alias_journal.init()
    with journal.fixed_test_execution_fence("command-alias"), pytest.raises(
        JournalExecutionFenceError, match="journal_execution_fence_busy"
    ), alias_journal.fixed_test_execution_fence("command-alias"):
        pytest.fail("canonical alias acquired a second execution fence")


def test_identity_schema_drift_disables_execution_fence_without_repair(setup, tmp_path):
    _client, journal, _tool = client_at(setup, tmp_path / "node.db")
    with sqlite3.connect(journal.path) as connection:
        connection.execute("UPDATE journal_execution_identity SET inode=inode+1 WHERE singleton=1")
    with pytest.raises(JournalExecutionFenceError, match="journal_execution_identity_unavailable"), journal.fixed_test_execution_fence("command-drift"):
        pytest.fail("drifted identity granted an execution fence")
    with sqlite3.connect(journal.path) as connection:
        assert connection.execute(
            "SELECT inode FROM journal_execution_identity WHERE singleton=1"
        ).fetchone()[0] == journal._execution_identity.inode + 1


def test_existing_legacy_journal_does_not_auto_bind_new_execution_identity(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE command_journal (command_id TEXT PRIMARY KEY, state TEXT NOT NULL, result TEXT, updated_at REAL NOT NULL)")
    journal = NodeJournal(path)
    journal.init()
    assert journal._execution_identity is None
    with sqlite3.connect(path) as connection:
        assert connection.execute(
            "SELECT count(*) FROM journal_execution_identity"
        ).fetchone()[0] == 0
    assert journal.begin("legacy-command", now=100)["claimed"] is True
    assert journal.finish("legacy-command", "succeeded", {"legacy": True}, now=101)["state"] == "succeeded"


@pytest.mark.skipif(os.name != "posix", reason="execution fences require POSIX flock")
def test_original_journal_claim_fails_closed_after_database_inode_replacement(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    _client, journal, tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    claim = journal.claim_fixed_test(signed, now=100)
    original_path = journal.path
    replacement = tmp_path / "replacement.db"
    NodeJournal(replacement).init()
    original_path.rename(tmp_path / "old.db")
    replacement.rename(original_path)

    result = tool.execute_claimed(signed, claim=claim)

    assert result["state"] == "unknown"
    assert result["error_code"] == "dag_fixed_test_first_claim_unavailable"
    assert provider.calls == []


def test_orphan_anchor_after_bootstrap_rollback_is_never_rebound(tmp_path, monkeypatch):
    path = tmp_path / "node.db"
    journal = NodeJournal(path)
    original_verify = execution_lock.verify_journal_identity_anchor

    def crash_after_anchor(identity):
        raise RuntimeError("simulated interruption after durable anchor before DB commit")

    monkeypatch.setattr("tools.platform.journal.verify_journal_identity_anchor", crash_after_anchor)
    with pytest.raises(RuntimeError, match="simulated interruption"):
        journal.init()
    anchors = list(tmp_path.glob(".journal-identity-*.json"))
    assert len(anchors) == 1
    original_bytes = anchors[0].read_bytes()
    monkeypatch.setattr("tools.platform.journal.verify_journal_identity_anchor", original_verify)
    replacement = NodeJournal(path)
    replacement.init()

    assert replacement._execution_identity is None
    assert anchors[0].read_bytes() == original_bytes
    with pytest.raises(JournalExecutionFenceError), replacement.fixed_test_execution_fence("command-orphan"):
        pytest.fail("orphan anchor was rebound")


@pytest.mark.parametrize("mutation", ["begin", "lookup", "recover_unknown", "finish"])
def test_busy_fence_keeps_running_without_terminal_receipt_or_new_claim(setup, tmp_path, mutation):
    _client, journal, tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    claim = journal.claim_fixed_test(signed, now=100)
    other = NodeJournal(journal.path)
    other.init()
    with journal.fixed_test_execution_fence(signed["command_id"]):
        if mutation == "begin":
            outcome = other.begin(signed["command_id"], command=signed, now=101)
            assert outcome["claimed"] is False
            assert "fixed_test_claim" not in outcome
        elif mutation == "lookup":
            outcome = other.lookup_fixed_test(signed, now=101)
        elif mutation == "finish":
            outcome = other.finish(signed["command_id"], "unknown", {}, now=101)
        else:
            outcome = None
            other.recover_unknown(now=101)
        if outcome is not None:
            assert outcome["deferred"] is True
            assert outcome["occupancy_retained"] is True
        assert journal.get(signed["command_id"])["state"] == "running"
        assert journal.pending_receipts() == []
        assert journal.terminal_receipt(signed["command_id"]) is None
    install_plumbing_provider(setup)
    assert tool.execute_claimed(signed, claim=claim)["state"] == "succeeded"


def test_client_replay_while_provider_busy_is_deferred_and_not_uploaded(setup, tmp_path):
    _client, journal, tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    journal.claim_fixed_test(signed, now=100)
    replay = NodeClient(NodeJournal(journal.path), executor=tool, clock=lambda: 100,
        node_id=setup.request.node_id, public_key=setup.public)
    replay.journal.init()
    with journal.fixed_test_execution_fence(signed["command_id"]):
        result = replay.handle(signed)
        assert result["status"] == "unknown"
        assert result["deferred"] is True
        assert result["occupancy_retained"] is True
        assert journal.get(signed["command_id"])["state"] == "running"
        assert journal.pending_receipts() == []


def test_unbound_executor_rejects_real_claim_even_when_provider_available(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    signed = command(setup)
    journal = NodeJournal(tmp_path / "node.db")
    journal.init()
    claim = journal.claim_fixed_test(signed, now=100)
    assert setup.executor.dag_available is False
    with pytest.raises(RemoteTestError, match="dag_fixed_test_execution_unavailable") as error:
        setup.executor.execute(signed, fixed_test_claim=claim)
    assert error.value.uncertain is False
    assert provider.calls == []


def test_windows_fence_unavailable_preserves_legacy_journal(setup, tmp_path, monkeypatch):
    monkeypatch.setattr(execution_lock, "_supported", lambda: False)
    provider = install_plumbing_provider(setup)
    _client, journal, tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    claim = journal.claim_fixed_test(signed, now=100)
    result = tool.execute_claimed(signed, claim=claim)
    assert result["state"] == "failed"
    assert result["error_code"] == "dag_fixed_test_execution_unavailable"
    assert setup.executor.dag_available is False
    assert provider.calls == []
    saved = journal.finish(signed["command_id"], "failed", result, now=101)
    assert saved["state"] == "running"
    assert saved["deferred"] is True
    assert saved["occupancy_retained"] is True
    assert journal.pending_receipts() == []
    recovered = journal.lookup_fixed_test(signed, now=101)
    assert recovered["deferred"] is True
    assert journal.get(signed["command_id"])["state"] == "running"
    assert journal.begin("legacy-command", now=100)["claimed"] is True
    assert journal.finish("legacy-command", "succeeded", {"legacy": True}, now=101)["state"] == "succeeded"


@pytest.mark.skipif(os.name != "posix", reason="execution fences require POSIX flock")
def test_two_process_bootstrap_shares_one_identity_and_anchor(tmp_path):
    path = str(tmp_path / "node.db")
    context = multiprocessing.get_context("spawn")
    result_queue, start = context.Queue(), context.Event()
    processes = [context.Process(target=_process_bootstrap_execution_fence,
        args=(path, start, result_queue)) for _ in range(2)]
    for process in processes:
        process.start()
    start.set()
    for process in processes:
        process.join(timeout=5)
        assert not process.is_alive()
        assert process.exitcode == 0
    identities = [result_queue.get(timeout=2) for _ in range(2)]
    assert identities[0] == identities[1]
    assert identities[0] is not None
    assert len(list(tmp_path.glob(".journal-identity-*.json"))) == 1


# SQLite result-code names were added to Python's sqlite3 module in 3.11.
@pytest.mark.parametrize("error_code", [5, 6], ids=["busy", "locked"])
def test_wal_bootstrap_retries_only_busy_or_locked(monkeypatch, error_code):
    statements, sleeps = [], []

    class Connection:
        def execute(self, statement):
            statements.append(statement)
            if len(statements) < 3:
                error = sqlite3.OperationalError("startup contention")
                error.sqlite_errorcode = error_code
                raise error

    monkeypatch.setattr("tools.platform.journal.time.sleep", sleeps.append)
    _enable_wal(Connection())
    assert statements == ["PRAGMA journal_mode=WAL"] * 3
    assert sleeps == [0.01, 0.02]


@pytest.mark.parametrize("message", [
    "database is locked", "database table is locked", "database schema is locked",
])
def test_wal_bootstrap_retries_python310_lock_messages(monkeypatch, message):
    statements, sleeps = [], []

    class Connection:
        def execute(self, statement):
            statements.append(statement)
            if len(statements) == 1:
                raise sqlite3.OperationalError(message)

    monkeypatch.setattr("tools.platform.journal.time.sleep", sleeps.append)
    _enable_wal(Connection())
    assert statements == ["PRAGMA journal_mode=WAL"] * 2
    assert sleeps == [0.01]


def test_wal_bootstrap_does_not_retry_unknown_python310_operational_error(monkeypatch):
    error = sqlite3.OperationalError("database busy-ish")
    statements, sleeps = [], []

    class Connection:
        def execute(self, statement):
            statements.append(statement)
            raise error

    monkeypatch.setattr("tools.platform.journal.time.sleep", sleeps.append)
    with pytest.raises(sqlite3.OperationalError) as caught:
        _enable_wal(Connection())
    assert caught.value is error
    assert statements == ["PRAGMA journal_mode=WAL"]
    assert sleeps == []


@pytest.mark.parametrize("error_code,attempts", [(5, 6), (10, 1)], ids=["busy", "ioerr"])
def test_wal_bootstrap_retry_is_bounded_and_other_errors_are_not_retried(monkeypatch, error_code, attempts):
    statements, sleeps = [], []
    error = sqlite3.OperationalError("cannot bootstrap")
    error.sqlite_errorcode = error_code

    class Connection:
        def execute(self, statement):
            statements.append(statement)
            raise error

    monkeypatch.setattr("tools.platform.journal.time.sleep", sleeps.append)
    with pytest.raises(sqlite3.OperationalError) as caught:
        _enable_wal(Connection())
    assert caught.value is error
    assert len(statements) == attempts
    assert len(sleeps) == attempts - 1


@pytest.mark.skipif(os.name != "posix", reason="execution fences require POSIX flock")
@pytest.mark.parametrize("mutation", ["begin", "lookup", "recover_unknown", "finish"])
def test_other_process_cannot_mutate_busy_running_command(setup, tmp_path, mutation):
    _client, journal, _tool = client_at(setup, tmp_path / "node.db")
    signed = command(setup)
    journal.claim_fixed_test(signed, now=100)
    context = multiprocessing.get_context("spawn")
    queue = context.Queue()
    with journal.fixed_test_execution_fence(signed["command_id"]):
        process = context.Process(target=_process_try_recovery,
            args=(str(journal.path), signed, mutation, queue))
        process.start()
        process.join(timeout=5)
        assert not process.is_alive()
        assert process.exitcode == 0
        outcome, persisted, pending = queue.get(timeout=2)
        assert persisted["state"] == "running"
        assert pending == []
        if outcome is not None:
            assert outcome["deferred"] is True
            assert outcome["occupancy_retained"] is True


@pytest.mark.parametrize("damage", ["missing", "corrupt", "unsafe_permissions", "symlink", "hardlink"])
def test_missing_or_drifted_anchor_is_not_repaired(setup, tmp_path, damage):
    _client, journal, _tool = client_at(setup, tmp_path / "node.db")
    anchor, = tmp_path.glob(".journal-identity-*.json")
    if damage == "missing":
        anchor.rename(anchor.with_suffix(".saved"))
    elif damage == "corrupt":
        anchor.write_bytes(b"{}")
    elif damage == "unsafe_permissions":
        anchor.chmod(0o666)
    else:
        saved = anchor.with_suffix(".saved")
        anchor.rename(saved)
        if damage == "symlink":
            anchor.symlink_to(saved)
        else:
            os.link(saved, anchor)
    restarted = NodeJournal(journal.path)
    restarted.init()
    assert restarted._execution_identity is None
    with pytest.raises(JournalExecutionFenceError), restarted.fixed_test_execution_fence("command-anchor"):
        pytest.fail("damaged anchor acquired a fence")
    if damage == "missing":
        assert not anchor.exists()
    elif damage == "corrupt":
        assert anchor.read_bytes() == b"{}"
    elif damage == "unsafe_permissions":
        assert anchor.stat().st_mode & 0o777 == 0o666


@pytest.mark.parametrize("drift", ["rename", "copy", "replacement"])
def test_renamed_copied_or_replaced_database_cannot_rebind_execution_identity(setup, tmp_path, drift):
    _client, original, _tool = client_at(setup, tmp_path / "node.db")
    original.begin("legacy-command", now=100)
    original.finish("legacy-command", "succeeded", {"legacy": True}, now=101)
    moved = tmp_path / "moved.db"
    if drift == "copy":
        with sqlite3.connect(original.path) as source, sqlite3.connect(moved) as destination:
            source.backup(destination)
        path = moved
    else:
        with sqlite3.connect(original.path) as connection:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        original.path.rename(moved)
        path = moved if drift == "rename" else original.path
    replacement = NodeJournal(path)
    replacement.init()
    assert replacement._execution_identity is None
    with pytest.raises(JournalExecutionFenceError), replacement.fixed_test_execution_fence("command-drift"):
        pytest.fail("database drift minted a new execution authority")
    if drift != "replacement":
        assert replacement.get("legacy-command")["state"] == "succeeded"
    else:
        assert replacement.begin("new-legacy-command", now=100)["claimed"] is True


@pytest.mark.parametrize("damage", ["extra_column", "trigger", "missing_row", "bad_value", "view"])
def test_execution_identity_schema_is_strict_and_never_auto_repaired(setup, tmp_path, damage):
    _client, journal, _tool = client_at(setup, tmp_path / "node.db")
    with sqlite3.connect(journal.path) as connection:
        if damage == "extra_column":
            connection.execute("ALTER TABLE journal_execution_identity ADD COLUMN other TEXT")
        elif damage == "trigger":
            connection.execute("CREATE TRIGGER forbidden_identity AFTER INSERT ON journal_execution_identity BEGIN SELECT 1; END")
        elif damage == "missing_row":
            connection.execute("UPDATE journal_execution_identity SET singleton=1 WHERE singleton=2")
            connection.execute("DELETE FROM journal_execution_identity WHERE singleton=1")
        elif damage == "bad_value":
            connection.execute("UPDATE journal_execution_identity SET parent_device='invalid'")
        else:
            connection.execute("ALTER TABLE journal_execution_identity RENAME TO preserved_identity")
            connection.execute("CREATE VIEW journal_execution_identity AS SELECT * FROM preserved_identity")
    restarted = NodeJournal(journal.path)
    restarted.init()
    assert restarted._execution_identity is None
    assert restarted.begin("legacy-command", now=100)["claimed"] is True
    assert restarted.finish("legacy-command", "succeeded", {}, now=101)["state"] == "succeeded"


@pytest.mark.skipif(os.name != "posix", reason="execution fences require POSIX flock")
@pytest.mark.parametrize("damage", ["symlink", "hardlink", "directory", "unsafe_permissions"])
def test_unsafe_existing_lock_file_does_not_split_fence(setup, tmp_path, damage):
    _client, journal, _tool = client_at(setup, tmp_path / "node.db")
    with journal.fixed_test_execution_fence("command-unsafe"):
        pass
    lock, = tmp_path.glob(".journal-exec-*.lock")
    saved = tmp_path / "saved-lock"
    if damage == "unsafe_permissions":
        lock.chmod(0o666)
    else:
        lock.rename(saved)
        if damage == "symlink":
            lock.symlink_to(saved)
        elif damage == "hardlink":
            os.link(saved, lock)
        else:
            lock.mkdir()
    with pytest.raises(JournalExecutionFenceError), journal.fixed_test_execution_fence("command-unsafe"):
        pytest.fail("unsafe lock file acquired a fence")


@pytest.mark.skipif(os.name != "posix", reason="execution fences require POSIX flock")
def test_group_or_world_writable_database_disables_execution_without_changing_permissions(setup, tmp_path):
    _client, journal, _tool = client_at(setup, tmp_path / "node.db")
    journal.path.chmod(0o666)
    restarted = NodeJournal(journal.path)
    restarted.init()
    assert restarted._execution_identity is None
    with pytest.raises(JournalExecutionFenceError), journal.fixed_test_execution_fence("command-unsafe-db"):
        pytest.fail("writable database acquired a fence")
    assert journal.path.stat().st_mode & 0o777 == 0o666


def test_provider_result_is_durable_before_recovery_can_overwrite_it(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    client, journal, _tool = client_at(setup, tmp_path / "node.db")
    recovery_journal = NodeJournal(journal.path)
    recovery_journal.init()
    signed = command(setup)
    provider_returned = threading.Event()
    release_finish = threading.Event()
    original_finish = journal.finish

    def gate_finish(*args, **kwargs):
        provider_returned.set()
        assert release_finish.wait(5)
        return original_finish(*args, **kwargs)

    journal.finish = gate_finish
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(client.handle, signed)
        try:
            assert provider_returned.wait(5)
            assert [call[0] for call in provider.calls] == ["prepare", "execute"]
            recovered = recovery_journal.lookup_fixed_test(signed, now=101)
            assert recovered["status"] == "succeeded"
            assert recovered["result"]["state"] == "succeeded"
            assert not recovered.get("deferred")
        finally:
            release_finish.set()
        outcome = future.result(timeout=5)
        assert outcome["status"] == "succeeded"
        assert recovered["result"] == outcome["result"]
    assert journal.terminal_receipt(signed["command_id"])["journal_state"] == "succeeded"
    assert client.handle(signed)["status"] == "succeeded"
    assert client.recover_fixed_test(signed)["status"] == "succeeded"
    assert [call[0] for call in provider.calls] == ["prepare", "execute"]
