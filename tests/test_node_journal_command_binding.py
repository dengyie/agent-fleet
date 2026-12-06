"""Node journal outcomes remain bound to the original platform command bytes."""
from __future__ import annotations

import hashlib
import sqlite3

import pytest

from fleet_core.control import generate_ed25519_keypair
from fleet_core.platform_command import (
    PlatformCommand,
    args_hash,
    canonical_command_bytes,
    sign_command,
)
from tools.platform.journal import NodeJournal
from tools.platform.node_client import NodeClient


def command(command_id="cmd-bound", **overrides):
    value = PlatformCommand.create(
        command_id=command_id,
        target_node="node-a",
        action="tool.workspace.write",
        resource_id="workspace-a",
        arguments={"path": "result.txt", "content": "original"},
        retry_class="manual_only",
        expires_at=1000,
        run_id="run-a",
        grant_id="grant-a",
    ).as_dict()
    # Keep the numeric spelling as received from the wire; canonical command
    # identity does not coerce integer expiries to float.
    value["expires_at"] = 1000
    value.update(overrides)
    if "arguments" in overrides:
        value["args_hash"] = args_hash(value["arguments"])
    return value


def journal_at(path):
    journal = NodeJournal(path)
    journal.init()
    return journal


def client(journal, calls):
    def execute(envelope):
        calls.append(envelope)
        return {"state": "succeeded", "result": {"executed": len(calls)}}

    return NodeClient(journal, executor=execute, clock=lambda: 100)


@pytest.mark.parametrize("change", [
    {"target_node": "node-b"},
    {"action": "tool.workspace.read"},
    {"resource_id": "workspace-b"},
    {"run_id": "run-b"},
    {"grant_id": "grant-b"},
    {"retry_class": "read_only"},
    {"expires_at": 1001},
    {"expires_at": 1000.0},
    {"arguments": {"path": "result.txt", "content": "changed"}},
])
def test_reused_command_id_with_changed_wire_identity_is_not_replayed(tmp_path, change):
    journal = journal_at(tmp_path / "node.db")
    calls = []
    node = client(journal, calls)
    first = command()
    assert node.handle(first)["status"] == "succeeded"

    changed = {**first, **change}
    if "arguments" in change:
        changed["args_hash"] = args_hash(changed["arguments"])
    replay = node.handle(changed)

    assert replay["status"] == "rejected"
    assert replay["reason"] == "command_binding_conflict"
    assert replay["deferred"] is True
    assert "result" not in replay
    assert len(calls) == 1
    assert journal.get("cmd-bound")["state"] == "succeeded"


def test_matching_command_bytes_reuses_receipt_without_execution(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    calls = []
    node = client(journal, calls)
    original = command()
    first = node.handle(original)
    again = node.handle(dict(original))
    assert again == first
    assert len(calls) == 1

    with sqlite3.connect(journal.path) as connection:
        digest, stored_args_hash = connection.execute(
            "SELECT command_digest,args_hash FROM command_journal WHERE command_id=?",
            ("cmd-bound",),
        ).fetchone()
        columns = {row[1] for row in connection.execute("PRAGMA table_info(command_journal)")}
    assert digest == hashlib.sha256(canonical_command_bytes(original)).hexdigest()
    assert stored_args_hash == original["args_hash"]
    assert "command_bytes" not in columns


def test_legacy_terminal_row_is_readable_but_not_replayed_or_executed(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE command_journal (command_id TEXT PRIMARY KEY, state TEXT NOT NULL, "
            "result TEXT, updated_at REAL NOT NULL)"
        )
        connection.execute(
            "INSERT INTO command_journal VALUES('cmd-bound','succeeded','{\"executed\":true}',1)"
        )
    journal = journal_at(path)
    assert journal.get("cmd-bound")["result"] == {"executed": True}
    calls = []

    replay = client(journal, calls).handle(command())

    assert replay["status"] == "rejected"
    assert replay["reason"] == "command_binding_unavailable"
    assert replay["deferred"] is True
    assert "result" not in replay
    assert calls == []
    assert journal.get("cmd-bound")["result"] == {"executed": True}


def test_legacy_running_row_keeps_unknown_recovery_and_late_finish_fence(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    journal.begin("cmd-bound", now=99)
    calls = []
    replay = client(journal, calls).handle(command())
    assert replay["status"] == "unknown"
    assert calls == []
    saved = journal.get("cmd-bound")
    assert saved["state"] == "unknown"
    assert saved["receipt_pending"] is True
    assert saved["result"]["reason"] == "executor_interrupted"
    repeated = client(journal, calls).handle(command())
    assert repeated["status"] == "unknown"
    assert repeated["result"]["reason"] == "executor_interrupted"
    assert calls == []

    late = journal.finish("cmd-bound", "succeeded", {"executed": True}, now=101)
    assert late["state"] == "unknown"
    assert late["result"]["reason"] == "executor_interrupted"


def test_command_arguments_are_not_persisted_as_journal_bindings(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    calls = []
    node = client(journal, calls)
    secret = "private-form-body-9fbd12"
    envelope = command(arguments={"body": secret})
    assert node.handle(envelope)["status"] == "succeeded"
    with sqlite3.connect(journal.path) as connection:
        values = connection.execute(
            "SELECT command_digest,args_hash,result FROM command_journal WHERE command_id=?",
            ("cmd-bound",),
        ).fetchone()
    assert all(secret not in str(value) for value in values)


def test_partial_persisted_binding_fails_closed_without_mutation(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    calls = []
    node = client(journal, calls)
    original = command()
    assert node.handle(original)["status"] == "succeeded"
    with sqlite3.connect(journal.path) as connection:
        connection.execute("UPDATE command_journal SET args_hash=NULL WHERE command_id=?", ("cmd-bound",))
    replay = node.handle(original)
    assert replay["status"] == "rejected"
    assert replay["reason"] == "command_binding_corrupt"
    assert replay["deferred"] is True
    assert len(calls) == 1
    assert journal.get("cmd-bound")["state"] == "succeeded"


def test_signed_same_id_mutation_is_rejected_by_poll_without_receipt(tmp_path):
    private_key, public_key = generate_ed25519_keypair()
    journal = journal_at(tmp_path / "node.db")
    calls = []
    node = NodeClient(journal, executor=lambda item: calls.append(item) or {
        "state": "succeeded", "result": {"executed": len(calls)},
    }, clock=lambda: 100, node_id="node-a", public_key=public_key, require_signature=True,
       hub_url="http://hub", credential="node-a:secret")
    original = command()
    original["signature"] = sign_command(original, private_key)
    assert node.handle(original)["status"] == "succeeded"
    journal.acknowledge_receipt("cmd-bound")

    mutated = {**original, "arguments": {"path": "result.txt", "content": "signed replacement"}}
    mutated["args_hash"] = args_hash(mutated["arguments"])
    mutated["signature"] = sign_command(mutated, private_key)

    class Transport:
        def __init__(self):
            self.polls = 0
            self.receipts = []

        def post_json(self, url, body, _headers):
            if url.endswith("/api/platform/v1/nodes/poll"):
                self.polls += 1
                return 200, {"ok": True, "commands": [mutated] if self.polls == 1 else []}
            if url.endswith("/api/platform/v1/nodes/receipts"):
                self.receipts.append(body)
                return 200, {"ok": True}
            raise AssertionError(url)

    transport = Transport()
    node.transport = transport
    result = node.poll_once(limit=1)
    assert result["ok"] is True
    assert result["commands"] == 1
    assert result["receipts"] == 0
    assert transport.receipts == []
    assert len(calls) == 1
