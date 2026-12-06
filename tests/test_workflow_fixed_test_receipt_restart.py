"""Original authenticated receipt retries from the durable Node outbox."""
from __future__ import annotations

import base64
import os
import sqlite3
from dataclasses import replace

import pytest

from tests.test_workflow_fixed_test_authenticated_node import (
    _authenticated_ready, _assert_held, _closure_rows, _fixed_receipt, _l2_controller,
)
from tests.test_workflow_fixed_test_execution_witness_http import _capture
from tools.platform.node_runtime import NodeRuntime
from tools.platform.workflow_fixed_test_provider import RetainedLinuxFixedTestProvider
from tests.test_workflow_dag_fixed_test_integration import NODE, OWNER


@pytest.fixture(params=("none", "fresh"))
def pending_restart(tmp_path, monkeypatch, request):
    retained = _l2_controller(tmp_path, monkeypatch)
    try:
        setup = _authenticated_ready(tmp_path, monkeypatch, retained, coordinator_dispatch=True)
        captured = _capture(setup, monkeypatch)
        original_provider = retained.provider
        config = setup.value.runtime.config
        if request.param == "none":
            config = replace(config,
                fixed_test_execution_provider=None, fixed_test_execution_provider_factory=None)
        setup.value.runtime.close_all()
        setup.value.runtime = NodeRuntime(config, transport=setup.value.transport,
            clock=setup.value.clock)
        retained.runtime = setup.value.runtime
        provider = setup.value.runtime.workflow_test_executor.provider
        if request.param == "none":
            assert provider is None
        else:
            assert provider is not None and provider is not original_provider
            assert provider._request is provider._claim is provider._execution_witness_producer is None
        yield captured
    finally:
        if retained.runtime is not None:
            retained.runtime.close_all()
        os.close(retained.fd)
        retained.root._close()


def test_first_upload_uses_original_durable_evidence(tmp_path, monkeypatch):
    retained = _l2_controller(tmp_path, monkeypatch)

    def unexpected_memory_read(*args, **kwargs):
        pytest.fail("receipt upload must read the original durable journal evidence")

    monkeypatch.setattr(RetainedLinuxFixedTestProvider,
        "execution_witness_for_receipt", unexpected_memory_read)
    monkeypatch.setattr(RetainedLinuxFixedTestProvider,
        "closure_publication_for_receipt", unexpected_memory_read)
    try:
        setup = _authenticated_ready(tmp_path, monkeypatch, retained, coordinator_dispatch=True)
        value = setup.value
        assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
        evidence = value.runtime.journal.fixed_test_receipt_evidence(setup.dispatch.command_id)
        transmitted = _fixed_receipt(setup)[2]
        assert transmitted["journal_receipt"] == evidence["journal_receipt"]
        for section, field in (("execution_witness", "witness_bytes"), ("closure_publication", "closure_bytes")):
            assert base64.b64decode(transmitted[section][field], validate=True) == evidence[section][field]
        assert retained.events.count("pytest") == len(retained.dispatches) == 1
        assert value.runtime.journal.get(setup.dispatch.command_id)["receipt_pending"] is False
    finally:
        if retained.runtime is not None:
            retained.runtime.close_all()
        os.close(retained.fd)
        retained.root._close()


def test_restart_replays_original_receipt_once(pending_restart):
    candidate = pending_restart
    setup, value = candidate.setup, candidate.setup.value
    assert value.runtime.journal.get(setup.dispatch.command_id)["receipt_pending"] is True
    retry = value.runtime.poll_once(limit=1)
    assert retry.get("ok") is True and retry.get("receipts") == 1, retry
    assert retry.get("commands") == 0
    replay = _fixed_receipt(setup)
    assert replay[2] == candidate.body
    assert replay[3] == candidate.headers
    assert base64.b64decode(replay[2]["execution_witness"]["witness_bytes"], validate=True) == (
        base64.b64decode(candidate.body["execution_witness"]["witness_bytes"], validate=True))
    closure, = _closure_rows(setup)
    assert closure["closure_bytes"] == base64.b64decode(
        candidate.body["closure_publication"]["closure_bytes"], validate=True)
    assert value.commands.get(setup.dispatch.command_id)["status"] == "succeeded"
    assert value.runtime.journal.get(setup.dispatch.command_id)["receipt_pending"] is False
    repeated = value.runtime.poll_once(limit=1)
    assert repeated.get("commands") == repeated.get("receipts") == 0
    assert setup.retained.events.count("pytest") == 1
    assert len(setup.retained.dispatches) == 1
    assert len([row for row in value.transport.requests if row[1].endswith("/receipts")
        and row[2]["command_id"] == setup.dispatch.command_id]) == 1
    _assert_held(setup)


@pytest.mark.parametrize("drift", [
    "old_schema", "missing_closure", "corrupt_closure", "closure_digest", "closure_size",
    "receipt_digest", "lineage_digest", "missing_witness", "witness_digest",
])
def test_restart_with_missing_or_corrupt_evidence_remains_pending(pending_restart, drift):
    setup, value = pending_restart.setup, pending_restart.setup.value
    command_id = setup.dispatch.command_id
    with sqlite3.connect(value.runtime.journal.path) as connection:
        if drift == "old_schema":
            connection.execute("DROP TABLE fixed_test_closure_receipt")
        elif drift == "missing_closure":
            connection.execute("DELETE FROM fixed_test_closure_receipt WHERE command_id=?", (command_id,))
        elif drift == "corrupt_closure":
            connection.execute("UPDATE fixed_test_closure_receipt SET closure_payload=? WHERE command_id=?",
                (b"{}", command_id))
        elif drift == "missing_witness":
            connection.execute("DELETE FROM fixed_test_execution_witness WHERE command_id=?", (command_id,))
        elif drift == "witness_digest":
            connection.execute("UPDATE fixed_test_execution_witness SET witness_digest=? WHERE command_id=?",
                ("0" * 64, command_id))
        else:
            field = {"closure_digest": "closure_digest", "closure_size": "closure_size",
                "receipt_digest": "source_receipt_digest", "lineage_digest": "lineage_digest"}[drift]
            connection.execute(f"UPDATE fixed_test_closure_receipt SET {field}=? WHERE command_id=?",
                (1 if drift == "closure_size" else "0" * 64, command_id))
    if drift == "old_schema":
        value.runtime.journal.init()
        assert value.runtime.journal.fixed_test_receipt_evidence(command_id) is None
    retry = value.runtime.poll_once(limit=1)
    assert retry.get("ok") is True and retry.get("receipts") == 0, retry
    assert value.runtime.journal.get(command_id)["receipt_pending"] is True
    assert value.commands.get(command_id)["status"] == "leased"
    assert _closure_rows(setup) == []
    assert setup.retained.events.count("pytest") == 1
    _assert_held(setup)


@pytest.mark.parametrize("use_rotated_credential", [False, True])
def test_restart_credential_rotation_cannot_rebind_original_receipt(pending_restart, use_rotated_credential):
    setup, value = pending_restart.setup, pending_restart.setup.value
    platform = setup.app.extensions["fleet"]["platform_repository"]
    rotated = platform.provision_node_credential(OWNER, NODE, secret="r" * 40)
    if use_rotated_credential:
        config = replace(value.runtime.config, credential=rotated["credential"])
        value.runtime.close_all()
        value.runtime = NodeRuntime(config, transport=value.transport, clock=value.clock)
        setup.retained.runtime = value.runtime
    saved = value.runtime.journal.get(setup.dispatch.command_id)
    assert value.runtime.client._upload_receipt(setup.dispatch.command_id,
        {"status": saved["state"], "result": saved["result"]}, worker_id=saved["worker_id"]) is False
    assert value.runtime.journal.get(setup.dispatch.command_id)["receipt_pending"] is True
    assert value.commands.get(setup.dispatch.command_id)["status"] == "leased"
    assert setup.retained.events.count("pytest") == 1
    assert _closure_rows(setup) == []
    _assert_held(setup)
