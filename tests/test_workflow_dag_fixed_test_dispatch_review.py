"""Schema-2 no-provider and lookup-only recovery contracts."""
from __future__ import annotations

import pytest
from test_remote_workflow_test_node import NodeFixture
from test_workflow_dag_fixed_test_dispatch import _signed_admitted_command

from fleet_core.remote_workflow_test import RemoteTestError


def test_no_provider_refuses_after_first_claim_without_running_pytest(tmp_path, monkeypatch):
    fixture = NodeFixture(tmp_path)
    pending, prepare, _public_key, request = _signed_admitted_command(fixture)
    calls = []
    original = fixture.executor.runner.run

    async def record(*args, **kwargs):
        calls.append((args, kwargs))
        return await original(*args, **kwargs)

    monkeypatch.setattr(fixture.executor.runner, "run", record)
    command = prepare(None, pending).as_dict()
    claim = fixture.journal.claim_fixed_test(command, now=100)
    with pytest.raises(RemoteTestError) as error:
        fixture.executor.execute(command, fixed_test_claim=claim)
    assert error.value.code == "dag_fixed_test_execution_unavailable"
    assert calls == []
    assert request.command_id == command["command_id"]


def test_manual_only_recovery_must_not_rerun_when_lookup_is_missing(tmp_path, monkeypatch):
    fixture = NodeFixture(tmp_path)
    pending, prepare, _public_key, request = _signed_admitted_command(fixture)
    command = prepare(None, pending).as_dict()
    monkeypatch.setattr(fixture.executor.runner, "run", lambda *args, **kwargs:
                        pytest.fail("manual_only recovery must never rerun pytest"))
    recovered = fixture.client().recover_fixed_test(command)
    assert recovered["status"] == "unknown"
    assert recovered["deferred"] is True
    assert recovered["execution_authorized"] is False
    assert recovered["occupancy_retained"] is True
    assert request.dispatch_token in command["arguments"]["dispatch_token"]
