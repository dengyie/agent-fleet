"""DAG request identity is durably associated with the Node first claim."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import replace

import pytest
from test_workflow_dag_fixed_test_contract import admitted

from fleet_core.capability import BoundCapability, TargetBinding
from fleet_core.capability_execution import (
    CAPABILITY_ARGUMENT,
    CapabilityExecutionContext,
)
from fleet_core.control import generate_ed25519_keypair
from fleet_core.platform_command import PlatformCommand, sign_command
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest
from tools.platform.journal import JournalError, NodeJournal
from tools.platform.node_client import NodeClient


def dag_command(*, request: DagFixedTestRequest | None = None, changes=None, argument_changes=None):
    private_key, _public_key = generate_ed25519_keypair()
    request = request or DagFixedTestRequest.from_context(admitted())
    binding = TargetBinding(
        request.node_id, 1, "a" * 64, "b" * 64,
        (BoundCapability("coding.test", 1, "d" * 64),),
        request.payload_hash, "e" * 64, 0, 0,
    )
    request = replace(request, binding_digest=hashlib.sha256(binding.snapshot).hexdigest())
    context = CapabilityExecutionContext("coding.test", "fixed-tests", binding)
    context_payload = json.loads(context.snapshot)
    context_payload.update((argument_changes or {}).get("capability_context", {}))
    arguments = {**request.payload(), CAPABILITY_ARGUMENT: context_payload}
    arguments.update(argument_changes or {})
    arguments.pop("capability_context", None)
    values = {
        "command_id": request.command_id,
        "target_node": request.node_id,
        "action": "tool.workflow.test",
        "resource_id": "workspace-a",
        "retry_class": "manual_only",
        "expires_at": 150,
        "run_id": None,
        "grant_id": None,
        "arguments": arguments,
    }
    values.update(changes or {})
    command = PlatformCommand.create(**values).as_dict()
    command["signature"] = sign_command(command, private_key)
    return command


def journal_at(path):
    journal = NodeJournal(path)
    journal.init()
    return journal


def _dag_binding(path, command_id):
    with sqlite3.connect(path) as connection:
        return connection.execute(
            "SELECT command_digest,args_hash,context_digest,capability_context_digest,binding_digest,"
            "node_id,node_boot_id,physical_resource_key,qualification_digest,workflow_id,step_key,"
            "generation,dispatch_token,request_digest FROM command_dag_bindings WHERE command_id=?",
            (command_id,),
        ).fetchone()


def test_first_dag_claim_persists_immutable_association_with_wire_binding(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    command = dag_command()

    claimed = journal.begin(command["command_id"], now=100, command=command)

    assert claimed["claimed"] is True
    stored = _dag_binding(journal.path, command["command_id"])
    assert stored is not None
    assert stored[0] == hashlib.sha256(canonical_command(command)).hexdigest()
    assert stored[1] == command["args_hash"]
    assert stored[2] == command["arguments"]["context_digest"]
    assert stored[5:10] == (
        command["target_node"], command["arguments"]["node_boot_id"],
        command["arguments"]["physical_resource_key"], command["arguments"]["qualification_digest"],
        command["arguments"]["workflow_id"],
    )
    assert stored[10:13] == (
        command["arguments"]["step_key"], command["arguments"]["generation"],
        command["arguments"]["dispatch_token"],
    )


def test_dag_claim_persists_versioned_main_row_association_summary(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    command = dag_command()

    journal.begin(command["command_id"], now=100, command=command)

    with sqlite3.connect(journal.path) as connection:
        summary = connection.execute(
            "SELECT dag_binding_version,dag_binding_type,dag_binding_digest "
            "FROM command_journal WHERE command_id=?",
            (command["command_id"],),
        ).fetchone()

    assert summary is not None
    assert summary[0] == 1
    assert summary[1] == "dag-fixed-test"
    assert isinstance(summary[2], str) and len(summary[2]) == 64


@pytest.mark.parametrize("mutation", ["delete", "tamper"])
def test_terminal_dag_side_corruption_blocks_reads_and_ack(tmp_path, mutation):
    journal = journal_at(tmp_path / "node.db")
    command = dag_command()
    journal.begin(command["command_id"], now=100, command=command)
    journal.finish(command["command_id"], "succeeded", {"ok": True}, now=101)

    with sqlite3.connect(journal.path) as connection:
        if mutation == "delete":
            connection.execute(
                "DELETE FROM command_dag_bindings WHERE command_id=?",
                (command["command_id"],),
            )
        else:
            connection.execute(
                "UPDATE command_dag_bindings SET node_boot_id=? WHERE command_id=?",
                ("wrong-boot", command["command_id"]),
            )

    with pytest.raises(JournalError) as error:
        journal.get(command["command_id"])
    assert error.value.code in {
        "journal_command_binding_unavailable",
        "journal_command_binding_corrupt",
    }

    with pytest.raises(JournalError):
        journal.pending_receipts()
    with pytest.raises(JournalError):
        journal.acknowledge_receipt(command["command_id"])


def test_corrupt_dag_side_blocks_finish_and_running_recovery(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    command = dag_command()
    journal.begin(command["command_id"], now=100, command=command)

    with sqlite3.connect(journal.path) as connection:
        connection.execute(
            "UPDATE command_dag_bindings SET node_boot_id=? WHERE command_id=?",
            ("wrong-boot", command["command_id"]),
        )

    with pytest.raises(JournalError):
        journal.finish(command["command_id"], "succeeded", {"ok": True}, now=101)
    with pytest.raises(JournalError):
        journal.recover_unknown(now=102)


def test_corrupt_dag_side_prevents_node_poll_from_uploading_old_receipt(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    command = dag_command()
    journal.begin(command["command_id"], now=100, command=command)
    journal.finish(command["command_id"], "succeeded", {"ok": True}, now=101)
    with sqlite3.connect(journal.path) as connection:
        connection.execute(
            "UPDATE command_dag_bindings SET node_boot_id=? WHERE command_id=?",
            ("wrong-boot", command["command_id"]),
        )

    class Transport:
        def __init__(self):
            self.receipts = []

        def post_json(self, url, body, _headers):
            if url.endswith("/api/platform/v1/nodes/receipts"):
                self.receipts.append(body)
                return 200, {"ok": True}
            if url.endswith("/api/platform/v1/nodes/poll"):
                return 200, {"ok": True, "commands": []}
            raise AssertionError(url)

    transport = Transport()
    client = NodeClient(
        journal,
        executor=lambda _command: {"state": "succeeded", "result": {}},
        node_id="node-a", credential="node-a:secret", hub_url="http://hub",
        transport=transport,
    )
    with pytest.raises(JournalError):
        client.poll_once()
    assert transport.receipts == []


@pytest.mark.parametrize("reader", ["get", "pending_receipts"])
def test_dag_read_paths_start_explicit_snapshot(tmp_path, reader):
    journal = journal_at(tmp_path / "node.db")
    command = dag_command()
    journal.begin(command["command_id"], now=100, command=command)
    traces = []
    original_connect = journal._connect

    def traced_connect():
        connection = original_connect()
        connection.set_trace_callback(traces.append)
        return connection

    journal._connect = traced_connect
    if reader == "get":
        journal.get(command["command_id"])
    else:
        journal.pending_receipts()

    assert any(statement == "BEGIN" for statement in traces)


def test_legacy_side_row_without_main_marker_is_migrated_unverified(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    command = dag_command()
    journal.begin(command["command_id"], now=100, command=command)
    with sqlite3.connect(journal.path) as connection:
        connection.execute(
            "UPDATE command_journal SET dag_binding_version=NULL,dag_binding_type=NULL,"
            "dag_binding_digest=NULL WHERE command_id=?",
            (command["command_id"],),
        )

    reopened = journal_at(journal.path)
    with sqlite3.connect(journal.path) as connection:
        marker = connection.execute(
            "SELECT dag_binding_version,dag_binding_type,dag_binding_digest "
            "FROM command_journal WHERE command_id=?",
            (command["command_id"],),
        ).fetchone()
    assert marker == (0, "unverified", None)
    with pytest.raises(JournalError) as error:
        reopened.get(command["command_id"])
    assert error.value.code == "journal_command_binding_unavailable"

    with sqlite3.connect(journal.path) as connection:
        connection.execute(
            "DELETE FROM command_dag_bindings WHERE command_id=?",
            (command["command_id"],),
        )
    with pytest.raises(JournalError) as error:
        reopened.get(command["command_id"])
    assert error.value.code == "journal_command_binding_unavailable"


def test_matching_dag_redelivery_preserves_unknown_and_does_not_reclaim(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    command = dag_command()
    first = journal.begin(command["command_id"], now=100, command=command)
    assert first["claimed"] is True

    again = journal.begin(command["command_id"], now=101, command=dict(command))

    assert again["claimed"] is False
    assert again["state"] == "unknown"
    assert again["result"]["reason"] == "executor_interrupted"
    assert journal.begin(command["command_id"], now=102, command=command)["state"] == "unknown"


@pytest.mark.parametrize("field,value", [
    ("context_digest", "0" * 64),
    ("node_boot_id", "boot-replaced"),
    ("physical_resource_key", "0" * 64),
    ("qualification_digest", "0" * 64),
])
def test_dag_redelivery_with_changed_association_is_rejected_without_mutation(tmp_path, field, value):
    journal = journal_at(tmp_path / "node.db")
    first_command = dag_command()
    first = journal.begin(first_command["command_id"], now=100, command=first_command)
    assert first["claimed"] is True
    before = _dag_binding(journal.path, first_command["command_id"])
    changed = dag_command(argument_changes={field: value})

    with pytest.raises(JournalError) as error:
        journal.begin(changed["command_id"], now=101, command=changed)

    assert error.value.code in {"journal_command_binding_conflict", "journal_command_binding_invalid"}
    assert _dag_binding(journal.path, first_command["command_id"]) == before
    assert journal.get(first_command["command_id"])["state"] == "running"


@pytest.mark.parametrize("field,value", [
    ("run_id", "forged-run"), ("grant_id", "forged-grant"),
    ("retry_class", "read_only"), ("action", "tool.workspace.write"),
    ("target_node", "node-b"),
])
def test_malformed_dag_outer_command_is_rejected_before_journal_claim(tmp_path, field, value):
    journal = journal_at(tmp_path / "node.db")
    marker = {"protocol": "dag-fixed-test"} if field == "action" else None
    command = dag_command(changes={field: value}, argument_changes=marker)

    with pytest.raises(JournalError) as error:
        journal.begin(command["command_id"], now=100, command=command)

    assert error.value.code == "journal_command_invalid"
    assert journal.get(command["command_id"]) is None


def test_ordinary_command_protocol_argument_keeps_legacy_journal_path(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    command = {
        "command_id": "ordinary-protocol", "target_node": "node-a",
        "action": "tool.workspace.write", "resource_id": "workspace-a",
        "retry_class": "manual_only", "expires_at": 150, "run_id": "run-a", "grant_id": None,
        "arguments": {"protocol": "workspace-edit-v1"},
    }
    from fleet_core.platform_command import args_hash

    command["args_hash"] = args_hash(command["arguments"])

    claim = journal.begin(command["command_id"], now=100, command=command)

    assert claim["claimed"] is True
    with sqlite3.connect(journal.path) as connection:
        assert connection.execute(
            "SELECT 1 FROM command_dag_bindings WHERE command_id=?", (command["command_id"],)
        ).fetchone() is None


@pytest.mark.parametrize("marker", [
    {"protocol": "future-protocol"}, {"schema_version": True},
    {"schema_version": 3}, {"context_digest": "bad"},
])
def test_unknown_or_malformed_dag_marker_never_claims_as_legacy_command(tmp_path, marker):
    journal = journal_at(tmp_path / "node.db")
    command = dag_command(argument_changes=marker)

    with pytest.raises(JournalError) as error:
        journal.begin(command["command_id"], now=100, command=command)

    assert error.value.code == "journal_command_invalid"
    assert journal.get(command["command_id"]) is None


def test_dag_marker_with_schema1_run_id_cannot_fall_back_to_v1_journal_claim(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    command = dag_command(changes={"run_id": "wf-run-legacy"},
        argument_changes={"protocol": "future-protocol"})

    with pytest.raises(JournalError) as error:
        journal.begin(command["command_id"], now=100, command=command)

    assert error.value.code == "journal_command_invalid"
    assert journal.get(command["command_id"]) is None


def test_dag_requires_the_fixed_tests_capability_adapter_before_claim(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    command = dag_command(argument_changes={
        "capability_context": {"adapter_id": "other-adapter"},
    })

    with pytest.raises(JournalError) as error:
        journal.begin(command["command_id"], now=100, command=command)

    assert error.value.code == "journal_command_invalid"
    assert journal.get(command["command_id"]) is None


def test_existing_dag_journal_row_without_association_fails_closed(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    command = dag_command()
    journal.begin(command["command_id"], now=100)

    with pytest.raises(JournalError) as error:
        journal.begin(command["command_id"], now=101, command=command)

    assert error.value.code == "journal_command_binding_unavailable"
    assert journal.get(command["command_id"])["state"] == "running"


def test_dag_binding_and_first_claim_rollback_together_on_association_failure(tmp_path):
    journal = journal_at(tmp_path / "node.db")
    command = dag_command()
    with sqlite3.connect(journal.path) as connection:
        connection.execute(
            "CREATE TRIGGER fail_dag_binding BEFORE INSERT ON command_dag_bindings "
            "BEGIN SELECT RAISE(ABORT, 'injected association failure'); END"
        )

    with pytest.raises(JournalError) as error:
        journal.begin(command["command_id"], now=100, command=command)

    assert error.value.code == "journal_store"
    assert journal.get(command["command_id"]) is None


def canonical_command(command):
    from fleet_core.platform_command import canonical_command_bytes

    return canonical_command_bytes(command)
