"""Exact signed step/ref source reads; these are not sandbox qualification."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from test_artifact_receive import receive as receive
from tools.platform.artifact_transfer import ArtifactReceiveError


def _scope(**changes: Any) -> dict[str, Any]:
    return dict(workspace_id="workspace", workflow_id="wf-a", step_key="test-a",
                generation=1, ref_key="bundle-a", input_digest="a" * 64) | changes


def _ready(receive: Any) -> tuple[Any, dict[str, Any]]:
    node = receive.receiver()
    receipt = node.receive(receive.command(arguments={"step_key": "test-a", "ref_key": "bundle-a"}))
    return node, receipt


def test_original_signed_ready_step_and_ref_open_after_restart_without_network(receive: Any) -> None:
    _node, receipt = _ready(receive)
    node = receive.receiver(clock=lambda: 1001.)
    with node.open_received_for_step(receipt, **_scope()) as source:
        assert source.read() == receive.transport.data
    assert len(receive.transport.requests) == 1


@pytest.mark.parametrize("change", [
    {"workspace_id": "other"}, {"workflow_id": "other"}, {"step_key": "test-b"},
    {"generation": 2}, {"ref_key": "bundle-b"}, {"input_digest": "b" * 64},
    {"generation": True}, {"generation": 1.0},
])
def test_scope_disagreement_rejected_before_input_root_open(receive: Any, monkeypatch: Any,
                                                           change: dict[str, Any]) -> None:
    node, receipt = _ready(receive)
    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("mismatched source scope reached input root")
    monkeypatch.setattr("tools.platform.artifact_transfer._root_handle", forbidden)
    with pytest.raises(ArtifactReceiveError, match="receive_scope_unavailable"):
        with node.open_received_for_step(receipt, **_scope(**change)):
            pytest.fail("mismatched source scope yielded bytes")


def test_step_reader_requires_original_receipt_and_original_durable_ready_row(receive: Any) -> None:
    node, receipt = _ready(receive)
    with pytest.raises(ArtifactReceiveError, match="invalid_receive_receipt"):
        with node.open_received_for_step(receipt | {"artifact_id": "other"}, **_scope()):
            pytest.fail("changed source receipt yielded bytes")
    with node.journal.transaction() as connection:
        connection.execute("UPDATE artifact_receives SET state='receiving'")
    with pytest.raises(ArtifactReceiveError, match="receive_scope_unavailable"):
        with node.open_received_for_step(receipt, **_scope()):
            pytest.fail("non-ready source receipt yielded bytes")


@pytest.mark.parametrize("attack", ["content", "symlink", "hardlink"])
def test_scoped_reader_preserves_original_descriptor_and_content_checks(receive: Any,
                                                                      tmp_path: Path,
                                                                      attack: str) -> None:
    node, receipt = _ready(receive)
    target = receive.root / ("a" * 64 + ".tar")
    original = tmp_path / "original-input.tar"
    if attack == "content":
        target.chmod(0o600)
        target.write_bytes(b"X" * len(receive.transport.data))
    else:
        target.rename(original)
        if attack == "symlink":
            target.symlink_to(original)
        else:
            target.hardlink_to(original)
    with pytest.raises(ArtifactReceiveError):
        with node.open_received_for_step(receipt, **_scope()):
            pytest.fail("changed or aliased input yielded bytes")


def test_legacy_reader_retains_exact_test_source_scope(receive: Any) -> None:
    node, receipt = _ready(receive)
    legacy_scope = _scope()
    del legacy_scope["step_key"]
    del legacy_scope["ref_key"]
    with pytest.raises(ArtifactReceiveError, match="receive_scope_unavailable"):
        with node.open_received(receipt, **legacy_scope):
            pytest.fail("legacy reader accepted another step/ref scope")


def test_legacy_reader_still_opens_original_test_source_receipt(receive: Any) -> None:
    node = receive.receiver()
    receipt = node.receive(receive.command(arguments={"step_key": "test", "ref_key": "source"}))
    legacy_scope = _scope()
    del legacy_scope["step_key"]
    del legacy_scope["ref_key"]
    with node.open_received(receipt, **legacy_scope) as source:
        assert source.read() == receive.transport.data
