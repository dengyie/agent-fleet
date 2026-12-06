"""Node terminal receipts attest to the immutable first-claim association."""
from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest
from test_node_journal_dag_binding import dag_command, journal_at
from test_workflow_fixed_test_provider import retained as retained  # noqa: PLC0414 - pytest fixture export

from fleet_core.platform_command import canonical_command_bytes
from fleet_core.workflow.dag_fixed_test_receipt import (
    DagFixedTestJournalReceipt,
    DagFixedTestJournalReceiptError,
    dag_fixed_test_association_digest,
    dag_fixed_test_result_digest,
    parse_dag_fixed_test_journal_receipt,
)
from tools.platform.journal import JournalError
from tools.platform.node_client import NodeClient
from tools.platform.node_executor import NodeToolExecutor


@pytest.fixture
def terminal(retained):
    """Produce success through the real first claim, provider and journal.

    Only retained controller operations are fixture ports. The original source
    receipt, command signature, claim/fence, result composer, closure publisher
    and terminal Journal handoff validate the success used by these tests.
    """
    journal, command = retained.fixture.journal, retained.command
    claim = journal.claim_fixed_test(command, now=100)
    result = retained.executor.execute(command, fixed_test_claim=claim)
    stored = journal.get(command["command_id"])
    assert stored["state"] == "succeeded" and stored["receipt_pending"] is True
    assert stored["result"] == {
        "command_id": command["command_id"], "state": "succeeded", "result": result,
    }
    assert retained.events.count("execute") == 1
    assert journal.fixed_test_closure_lineage(command["command_id"]).publication_state == "published"
    executor = NodeToolExecutor(None, allowed_tools=frozenset(),
        workflow_test_executor=retained.executor)
    return SimpleNamespace(journal=journal, command=command, outer=stored["result"],
        executor=executor, retained=retained)


def _client(terminal, transport, *, executor=None):
    return NodeClient(terminal.journal,
        executor=terminal.executor if executor is None else executor,
        node_id=terminal.command["target_node"],
        credential=terminal.retained.fixture.receiver.credential,
        hub_url="http://hub", transport=transport, clock=lambda: 102)


def test_terminal_receipt_exports_validated_association_and_exact_result(terminal):
    journal, command, outer = terminal.journal, terminal.command, terminal.outer

    receipt = journal.terminal_receipt(command["command_id"])

    assert receipt["command_id"] == command["command_id"]
    assert receipt["command_digest"] == hashlib.sha256(
        canonical_command_bytes(command)
    ).hexdigest()
    assert receipt["args_hash"] == command["args_hash"]
    assert receipt["node_boot_id"] == command["arguments"]["node_boot_id"]
    assert receipt["journal_state"] == "succeeded"
    assert receipt["association_digest"] == dag_fixed_test_association_digest(receipt)
    assert receipt["result_digest"] == dag_fixed_test_result_digest(outer)
    parsed = parse_dag_fixed_test_journal_receipt(
        DagFixedTestJournalReceipt(**receipt).canonical_bytes
    )
    assert parsed.payload() == receipt
    replay = journal.begin(command["command_id"], now=102, command=command)
    assert replay["claimed"] is False
    assert journal.terminal_receipt(command["command_id"]) == receipt


@pytest.mark.parametrize("state", ["running", "non-dag"])
def test_running_or_non_dag_rows_do_not_export_dag_provenance(tmp_path, state):
    journal = journal_at(tmp_path / "node.db")
    if state == "running":
        command = dag_command()
        journal.begin(command["command_id"], now=100, command=command)
        command_id = command["command_id"]
    else:
        command_id = "ordinary-command"
        journal.begin(command_id, now=100)
        journal.finish(command_id, "succeeded", {"state": "succeeded"}, now=101)

    assert journal.terminal_receipt(command_id) is None


@pytest.mark.parametrize("mutation", ["missing", "tamper", "invalid_digest"])
def test_missing_or_tampered_association_blocks_receipt_export(terminal, mutation):
    journal, command = terminal.journal, terminal.command
    with sqlite3.connect(journal.path) as connection:
        if mutation == "missing":
            connection.execute(
                "DELETE FROM command_dag_bindings WHERE command_id=?", (command["command_id"],)
            )
        else:
            connection.execute(
                "UPDATE command_dag_bindings SET qualification_digest=? WHERE command_id=?",
                ("0" * 64 if mutation == "tamper" else "G" * 64, command["command_id"]),
            )

    with pytest.raises(JournalError, match="journal_command_binding_(unavailable|corrupt)"):
        journal.terminal_receipt(command["command_id"])


def test_unknown_terminal_retains_provenance_but_is_not_rewritten_as_success(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    command = dag_command()
    first = journal.begin(command["command_id"], now=100, command=command)
    assert first["claimed"] is True

    replay = journal.begin(command["command_id"], now=101, command=command)
    proof = journal.terminal_receipt(command["command_id"])

    assert replay["state"] == proof["journal_state"] == "unknown"
    assert replay["result"] == {"reason": "executor_interrupted"}
    unknown_outer = {
        "command_id": command["command_id"], "state": "unknown",
        "result": replay["result"],
    }
    assert proof["result_digest"] == dag_fixed_test_result_digest(unknown_outer)
    assert journal.begin(command["command_id"], now=102, command=command)["state"] == "unknown"
    assert journal.terminal_receipt(command["command_id"]) == proof

    transport = _Transport()
    client = NodeClient(journal, executor=lambda _command: {}, node_id="node-a",
        credential="node-a:secret", hub_url="http://hub", transport=transport)
    assert client._upload_receipt(command["command_id"], {
        "status": "unknown", "result": replay["result"],
    }) is True
    uploaded = transport.receipts[-1]
    assert uploaded["result"] == {
        "command_id": command["command_id"], "state": "unknown",
        "result": {"reason": "executor_interrupted"},
    }
    assert uploaded["journal_receipt"]["journal_state"] == "unknown"
    assert uploaded["journal_receipt"]["result_digest"] == dag_fixed_test_result_digest(uploaded["result"])


def test_receipt_codec_rejects_noncanonical_unknown_fields_and_digest_tampering(terminal):
    journal, command = terminal.journal, terminal.command
    payload = journal.terminal_receipt(command["command_id"])
    encoded = DagFixedTestJournalReceipt(**payload).canonical_bytes

    for raw in (
        encoded.replace(b'"version":1', b'"version":true'),
        encoded.replace(b"{", b'{"extra":0,', 1),
        encoded.replace(b",", b", ", 1),
    ):
        with pytest.raises(DagFixedTestJournalReceiptError):
            parse_dag_fixed_test_journal_receipt(raw)

    payload["node_boot_id"] = "replaced-boot"
    with pytest.raises(DagFixedTestJournalReceiptError):
        DagFixedTestJournalReceipt(**payload)

    payload = journal.terminal_receipt(command["command_id"])
    payload["association_digest"] = "0" * 64
    with pytest.raises(DagFixedTestJournalReceiptError):
        DagFixedTestJournalReceipt(**payload)
    with pytest.raises(DagFixedTestJournalReceiptError):
        parse_dag_fixed_test_journal_receipt(encoded + b" " * 65537)


def test_result_digest_uses_exact_ascii_canonical_bytes_and_bounds_expansion():
    result = {"unicode": "中文", "integer": 3}
    expected = json.dumps(result, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False).encode("ascii")
    assert dag_fixed_test_result_digest(result) == hashlib.sha256(expected).hexdigest()

    with pytest.raises(DagFixedTestJournalReceiptError):
        dag_fixed_test_result_digest({"large": "中" * 11000})


@pytest.mark.parametrize("field,value", [
    ("generation", True), ("version", 1.0), ("journal_state", "running"),
    ("result_digest", "ABCDEF" * 10 + "abcd"), ("command_digest", "bad"),
    ("node_id", "bad\nnode"), ("step_key", "../step"),
])
def test_receipt_codec_rejects_invalid_fields(terminal, field, value):
    journal, command = terminal.journal, terminal.command
    payload = journal.terminal_receipt(command["command_id"])
    payload[field] = value
    with pytest.raises(DagFixedTestJournalReceiptError):
        DagFixedTestJournalReceipt(**payload)


def test_terminal_export_uses_one_snapshot_and_rejects_unbounded_result(terminal):
    journal, command = terminal.journal, terminal.command
    traces = []
    original_connect = journal._connect

    def traced_connect():
        connection = original_connect()
        connection.set_trace_callback(traces.append)
        return connection

    journal._connect = traced_connect
    assert journal.terminal_receipt(command["command_id"]) is not None
    assert traces[0] == "BEGIN"
    assert traces[-1] == "COMMIT"
    assert traces.count("BEGIN") == traces.count("COMMIT") == 1
    with sqlite3.connect(journal.path) as connection:
        connection.execute("UPDATE command_journal SET result=? WHERE command_id=?",
            ('{"large":"' + "x" * 65536 + '"}', command["command_id"]))
    with pytest.raises(JournalError, match="journal_command_binding_corrupt"):
        journal.terminal_receipt(command["command_id"])


class _Transport:
    def __init__(self, *, accepted=True):
        self.accepted = accepted
        self.receipts = []

    def post_json(self, url, body, _headers):
        if url.endswith("/api/platform/v1/nodes/receipts"):
            self.receipts.append(dict(body))
            return (200, {"ok": True}) if self.accepted else (503, {"ok": False})
        if url.endswith("/api/platform/v1/nodes/poll"):
            return 200, {"ok": True, "commands": []}
        raise AssertionError(url)


def test_node_upload_attaches_own_journal_proof_and_retry_preserves_it(terminal):
    journal, command, outer = terminal.journal, terminal.command, terminal.outer
    transport = _Transport(accepted=False)
    client = _client(terminal, transport)

    supplied = {"status": "succeeded", "result": outer}
    assert client._upload_receipt(command["command_id"], supplied) is False
    first = transport.receipts[-1]
    assert first["journal_receipt"] == journal.terminal_receipt(command["command_id"])
    assert journal.get(command["command_id"])["receipt_pending"] is True
    lineage = journal.fixed_test_closure_lineage(command["command_id"])
    assert base64.b64decode(first["closure_publication"]["closure_bytes"], validate=True) == (
        terminal.retained.provider._publisher.artifact_store.read(
            terminal.retained.context.owner_id, terminal.retained.context.workspace_id,
            lineage.artifact_id))

    transport.accepted = True
    assert client.poll_once() == {"ok": True, "commands": 0, "receipts": 1}
    second = transport.receipts[-1]
    assert second["journal_receipt"] == first["journal_receipt"]
    assert second["result"] == first["result"]
    assert second["closure_publication"] == first["closure_publication"]
    assert journal.get(command["command_id"])["receipt_pending"] is False
    assert terminal.retained.events.count("execute") == 1


@pytest.mark.parametrize("mutation", ["state", "result"])
def test_node_omits_proof_when_uploaded_result_or_state_differs(terminal, mutation):
    command = terminal.command
    transport = _Transport()
    client = _client(terminal, transport)

    assert client._upload_receipt(command["command_id"], {
        "status": "failed" if mutation == "state" else "succeeded",
        "result": terminal.outer if mutation == "state" else {"forged": True},
    }) is False
    assert transport.receipts == []
    assert terminal.journal.get(command["command_id"])["receipt_pending"] is True


def test_node_never_accepts_caller_supplied_journal_provenance(terminal):
    journal, command, outer = terminal.journal, terminal.command, terminal.outer
    transport = _Transport()
    client = _client(terminal, transport)
    forged = {"version": 1, "type": "dag-fixed-test", "command_id": "forged"}

    assert client._upload_receipt(command["command_id"], {
        "status": "succeeded", "result": outer, "journal_receipt": forged,
    }) is True
    assert transport.receipts[-1]["journal_receipt"] == journal.terminal_receipt(command["command_id"])
    assert transport.receipts[-1]["journal_receipt"]["command_id"] != "forged"


def test_unvalidated_schema2_success_cannot_export_or_upload_provenance(tmp_path):
    """Keep the old synthetic success as explicit missing-evidence coverage."""
    journal = journal_at(tmp_path / "node.db")
    command = dag_command()
    journal.begin(command["command_id"], now=100, command=command)
    outer = {"command_id": command["command_id"], "state": "succeeded",
             "result": {"payload": "original"}}
    journal.finish(command["command_id"], "succeeded", outer, now=101)
    with pytest.raises(JournalError, match="^journal_command_binding_corrupt$"):
        journal.terminal_receipt(command["command_id"])
    transport = _Transport()
    client = NodeClient(journal, executor=lambda _command: {}, node_id="node-a",
        credential="node-a:secret", hub_url="http://hub", transport=transport)
    assert client._upload_receipt(command["command_id"], {
        "status": "succeeded", "result": outer,
    }) is False
    assert transport.receipts == []
    assert journal.get(command["command_id"])["receipt_pending"] is True


@pytest.mark.parametrize("missing", ["provider", "lineage", "artifact"])
def test_success_upload_requires_original_closure_evidence(terminal, monkeypatch, missing):
    journal, command = terminal.journal, terminal.command
    transport = _Transport()
    client = _client(terminal, transport)
    # Validate the complete success before removing one independent source of
    # publication evidence; the failure must happen at the upload boundary.
    assert journal.terminal_receipt(command["command_id"])["journal_state"] == "succeeded"
    if missing == "provider":
        client.executor = NodeToolExecutor(None, allowed_tools=frozenset())
    elif missing == "lineage":
        with sqlite3.connect(journal.path) as connection:
            connection.execute("DELETE FROM fixed_test_closure_lineage WHERE command_id=?",
                (command["command_id"],))
    else:
        store = terminal.retained.provider._publisher.artifact_store
        monkeypatch.setattr(store, "read", lambda *_args, **_kwargs: b"")
    assert client._upload_receipt(command["command_id"], {
        "status": "succeeded", "result": terminal.outer,
    }) is False
    assert transport.receipts == []
    assert journal.get(command["command_id"])["receipt_pending"] is True
    assert terminal.retained.events.count("execute") == 1


def test_non_dag_receipt_upload_remains_compatible_without_optional_field(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    journal.begin("ordinary", now=100)
    journal.finish("ordinary", "succeeded", {"ok": True}, now=101)
    transport = _Transport()
    client = NodeClient(journal, executor=lambda _command: {}, node_id="node-a",
        credential="node-a:secret", hub_url="http://hub", transport=transport)

    assert client._upload_receipt("ordinary", {
        "status": "succeeded", "result": {"ok": True},
    }) is True
    assert "journal_receipt" not in transport.receipts[-1]
