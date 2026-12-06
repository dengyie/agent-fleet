"""Signed DAG command routing rejects execution until physical authority exists."""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import math
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_workflow_dag_fixed_test_contract import admitted as contract_admitted
from test_workflow_dag_fixed_test_contract import remote_result
from test_workflow_dag_fixed_test_contract import request as contract_request

from fleet_core.capability import BoundCapability, TargetBinding
from fleet_core.capability_execution import (
    CAPABILITY_ARGUMENT,
    CapabilityExecutionContext,
)
from fleet_core.control import generate_ed25519_keypair
from fleet_core.platform_command import (
    PlatformCommand,
    args_hash,
    canonical_command_bytes,
    sign_command,
)
from fleet_core.remote_workflow_test import (
    REMOTE_TEST_ACTION,
    RemoteTestError,
    RemoteTestRequest,
)
from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestResult
from fleet_core.workflow.dag_fixed_test_contract import (
    DagFixedTestTerminalProof,
    NodeSandboxQualification,
)
from fleet_core.workflow.identity import canonical_digest, canonical_json
from fleet_core.workflow.validators import revision_payload
from tools.platform import workflow_remote_test as consumer
from tools.platform.journal import NodeJournal
from tools.platform.node_client import NodeClient
from tools.platform.node_executor import NodeToolExecutor
from tools.platform.workflow_remote_test import FixedTestExecutionAdmission


class AvailableExecutor(consumer.NodeRemoteTestExecutor):
    @property
    def available(self) -> bool:
        return True


class ConsumerFixture(SimpleNamespace):
    def __repr__(self) -> str:
        return "<signed DAG command fixture>"


class PlumbingProvider:
    """Test-only seam; this is not Linux qualification evidence."""

    available = True

    def __init__(self, admitted, cancel_flag):
        self.calls = []
        self.admitted = admitted
        self.cancel_flag = cancel_flag
        self.failure = None

    def prepare(self, *, command, request, context, command_digest, args_hash):
        self.calls.append(("prepare", command, request, context, command_digest, args_hash))
        if self.failure == "bad_admission":
            admitted = dataclasses.replace(self.admitted, workspace_id="other-workspace")
        else:
            admitted = self.admitted
        qualification = NodeSandboxQualification.parse(admitted.qualification_snapshot)
        from fleet_core.workflow.node_sandbox_identity import SandboxPin
        pin = SandboxPin(request.node_id, request.node_boot_id, request.physical_resource_key,
            "9" * 64, request.context_digest, command_digest)
        self.admission = FixedTestExecutionAdmission(admitted, qualification, pin)
        return self.admission

    def assert_retained_authority(self, *, admission, request, command_digest, args_hash):
        # This fixture deliberately models the caller-owned identity seam.  It
        # records the exact object returned by prepare; value equality alone is
        # not accepted as physical authority by the production consumer.
        assert admission is self.admission
        assert admission.admitted_context is self.admitted
        assert admission.pin.command_digest == command_digest
        assert request.context_digest == self.admission.admitted_context.context_digest
        assert type(args_hash) is str and len(args_hash) == 64

    def verify_admission(self, *, admission, request, command_digest, args_hash, now):
        assert admission is self.admission
        assert (admission.pin.context_digest, admission.pin.command_digest) == (
            request.context_digest, command_digest)
        assert 90 <= now < 150

    def execute(self, *, command, request, context, command_digest, args_hash, admission, should_cancel):
        self.calls.append(("execute", command, request, context, command_digest, args_hash))
        if self.failure == "exception":
            raise OSError("provider lifecycle uncertain")
        if self.failure == "cancel":
            self.cancel_flag[0] = True
            if should_cancel():
                raise RemoteTestError("remote_test_cancelled", uncertain=True)
        result = _result(request, command_digest, args_hash)
        if self.failure == "malformed":
            return {}  # type: ignore[return-value]
        if self.failure == "wrong_result":
            proof = dataclasses.replace(result.terminal_proof, command_digest="e" * 64)
            return dataclasses.replace(result, terminal_proof=proof)
        return result


def _result(request, command_digest, supplied_args_hash):
    nested = remote_result(request, passed=True)
    fields = {
        "command_id": request.command_id, "context_digest": request.context_digest,
        "workflow_id": request.workflow_id, "step_key": request.step_key,
        "generation": request.generation, "dispatch_token": request.dispatch_token,
        "binding_digest": request.binding_digest, "node_id": request.node_id,
        "node_boot_id": request.node_boot_id,
        "physical_resource_key": request.physical_resource_key,
        "qualification_digest": request.qualification_digest,
        "producer_pins_digest": request.producer_pins_digest,
        "source_revision_digest": canonical_digest(revision_payload(request.source_revision)),
        "subject_digest": request.subject_digest,
        "architecture_revision": request.architecture_revision, "test_result": nested,
    }
    digest_fields = {"schema_version": 2, "protocol": "dag-fixed-test", **fields}
    digest_fields["architecture_revision"] = {"id": request.architecture_revision.id,
        "revision": request.architecture_revision.revision}
    digest_fields["test_result"] = nested.payload()
    execution_digest = hashlib.sha256(canonical_json(digest_fields)).hexdigest()
    proof = DagFixedTestTerminalProof(1, request.command_id, command_digest, supplied_args_hash,
        request.context_digest, request.dispatch_token, request.node_id, request.node_boot_id,
        request.physical_resource_key, request.qualification_digest, execution_digest, "completed",
        (ArtifactReference("closed-fixture", "7" * 64, 32),), request.architecture_revision, 0, 0)
    return DagFixedTestResult(**fields, terminal_proof=proof)


@pytest.fixture
def setup(monkeypatch):
    private, public = generate_ed25519_keypair()
    request = contract_request()
    binding = TargetBinding(request.node_id, 1, "a" * 64, "b" * 64,
        (BoundCapability("coding.test", 1, "d" * 64),), request.payload_hash, "e" * 64, 0, 0)
    admitted = contract_admitted()
    qualified = replace(NodeSandboxQualification.parse(admitted.qualification_snapshot),
        qualified_at=90, valid_until=150)
    admitted = replace(admitted, qualification_snapshot=qualified.canonical_bytes,
        qualification_digest=qualified.qualification_digest,
        binding_digest=hashlib.sha256(binding.snapshot).hexdigest())
    request = consumer.DagFixedTestRequest.from_context(admitted)
    context = CapabilityExecutionContext("coding.test", "fixed-tests", binding)
    receiver = SimpleNamespace(node_id=request.node_id, public_key=public, available=True)
    cancelled = [False]
    executor = AvailableExecutor(receiver, launcher=(), clock=lambda: 100,
        should_cancel=lambda: cancelled[0])

    async def forbidden_run(*args, **kwargs):
        pytest.fail("DAG request must not enter the v1 runner")

    monkeypatch.setattr(executor, "_run", forbidden_run)
    monkeypatch.setattr(executor.runner, "run", forbidden_run)
    return ConsumerFixture(private=private, public=public, request=request, context=context,
        receiver=receiver, executor=executor, provider=None, admitted=admitted,
        cancelled=cancelled)


def install_plumbing_provider(setup):
    setup.provider = PlumbingProvider(setup.admitted, setup.cancelled)
    setup.executor.provider = setup.provider
    return setup.provider


def bind_executor_to_journal(setup, journal):
    previous = setup.executor
    executor = AvailableExecutor(previous.receiver, launcher=previous.launcher,
        clock=previous.clock, should_cancel=previous.should_cancel,
        provider=previous.provider, expected_fixed_test_journal=journal)
    if "_run" in previous.__dict__:
        executor._run = previous._run
    if "run" in previous.runner.__dict__:
        executor.runner.run = previous.runner.run
    setup.executor = executor
    return executor


def command(setup, *, request=None, changes=None, argument_changes=None):
    request = request or setup.request
    arguments = {**request.payload(), CAPABILITY_ARGUMENT: json.loads(setup.context.snapshot)}
    arguments.update(argument_changes or {})
    values = {"command_id": request.command_id, "target_node": request.node_id,
        "resource_id": "workspace-a", "action": REMOTE_TEST_ACTION, "retry_class": "manual_only",
        "run_id": None, "grant_id": None, "expires_at": 150, "arguments": arguments}
    values.update(changes or {})
    return PlatformCommand.create(**values).signed(setup.private).as_dict()


def resign(setup, value):
    value["args_hash"] = args_hash(value["arguments"])
    value["signature"] = sign_command(value, setup.private)
    return value


def error_code(executor, value):
    with pytest.raises(RemoteTestError) as caught:
        executor.execute(value)
    assert caught.value.uncertain is False
    return caught.value.code


def test_valid_signed_dag_command_is_consumed_then_explicitly_unavailable_without_provider(setup):
    assert error_code(setup.executor, command(setup)) == "dag_fixed_test_execution_unavailable"


def test_dag_routing_is_precise_without_launcher_or_linux(setup, monkeypatch):
    executor = consumer.NodeRemoteTestExecutor(setup.receiver, launcher=(),
        clock=lambda: 100, should_cancel=lambda: False)
    monkeypatch.setattr(consumer.sys, "platform", "darwin")
    assert executor.available is False
    assert error_code(executor, command(setup)) == "dag_fixed_test_execution_unavailable"


def test_dag_never_calls_the_v1_request_parser(setup, monkeypatch):
    monkeypatch.setattr(RemoteTestRequest, "parse",
        lambda *args: pytest.fail("schema 2 must have a separate parser"))
    assert error_code(setup.executor, command(setup)) == "dag_fixed_test_execution_unavailable"


def test_consumed_parse_seam_returns_only_the_existing_request_value(setup):
    value = command(setup)
    assert consumer._parse_dag_command(value, setup.context,
        node_id=setup.receiver.node_id, now=100) == setup.request


def test_dag_parse_seam_rejects_a_legacy_request_without_promotion(setup):
    request = RemoteTestRequest(setup.request.workflow_id, setup.request.generation,
        setup.request.dispatch_token, setup.request.payload_hash, setup.request.binding_digest,
        setup.request.source_revision, setup.request.subject_digest, setup.request.receive_receipt.payload())
    value = command(setup)
    value["arguments"] = {**request.payload(), CAPABILITY_ARGUMENT: json.loads(setup.context.snapshot)}
    with pytest.raises(RemoteTestError, match="invalid_dag_fixed_test_request_fields"):
        consumer._parse_dag_command(value, setup.context, node_id=setup.receiver.node_id, now=100)


def test_existing_tool_executor_returns_bounded_dag_failure_envelope(setup):
    tool = NodeToolExecutor(None, workflow_test_executor=setup.executor,
        capability_prepare=lambda value: dict(value))
    result = tool(command(setup))
    assert result == {"state": "failed", "result": {}, "command_id": setup.request.command_id,
        "error_code": "dag_fixed_test_execution_unavailable"}
    assert len(canonical_json(result)) < 1024


@pytest.mark.parametrize("field,value", [
    ("run_id", "wf-run-forged"), ("run_id", True), ("grant_id", "a" * 64),
    ("retry_class", "read_only"), ("action", "tool.workspace.exec"),
    ("command_id", "workflow-test-" + "0" * 64), ("target_node", "node-b"),
    ("resource_id", "../host"),
])
def test_dag_outer_command_identity_conflicts_are_rejected(setup, field, value):
    original = command(setup)
    original[field] = value
    assert error_code(setup.executor, resign(setup, original)) == "invalid_dag_fixed_test_command"


@pytest.mark.parametrize("field,value", [
    ("node_id", "node-b"), ("payload_hash", "0" * 64), ("binding_digest", "0" * 64),
])
def test_dag_request_must_match_original_capability_binding(setup, field, value):
    changed = replace(setup.request, **{field: value})
    assert error_code(setup.executor, command(setup, request=changed)) == "invalid_dag_fixed_test_command"


@pytest.mark.parametrize("field", ["context_digest", "qualification_digest", "node_boot_id", "physical_resource_key"])
def test_dag_pin_fields_are_required_but_not_self_authorizing(setup, field):
    original = command(setup)
    original["arguments"].pop(field)
    assert error_code(setup.executor, resign(setup, original)).startswith("invalid_dag_fixed_test_")
    changed = replace(setup.request, **{field: "boot-b" if field == "node_boot_id" else "0" * 64})
    assert error_code(setup.executor, command(setup, request=changed)) == "dag_fixed_test_execution_unavailable"


def test_typed_provider_returns_bound_terminal_result_and_node_journal_replays_once(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    journal = NodeJournal(tmp_path / "node-journal.db")
    journal.init()
    bind_executor_to_journal(setup, journal)
    tool = NodeToolExecutor(None, workflow_test_executor=setup.executor,
        capability_prepare=lambda value: dict(value))
    client = NodeClient(journal, executor=tool, clock=lambda: 100,
        node_id=setup.request.node_id, public_key=setup.public)
    signed = command(setup)

    first = client.handle(signed)
    replay = client.handle(signed)

    assert first["status"] == "succeeded"
    proof = parse_result(first["result"]["result"], setup.request).terminal_proof
    assert proof.command_digest == hashlib.sha256(canonical_command_bytes(signed)).hexdigest()
    assert proof.args_hash == signed["args_hash"]
    assert replay == first
    assert [call[0] for call in provider.calls] == ["prepare", "execute"]


def test_provider_without_caller_owned_authority_stops_before_execute(setup, tmp_path):
    provider = install_plumbing_provider(setup)

    class LegacyProvider:
        """A typed legacy seam without the retained-authority callback."""

        available = True

        def prepare(self, **kwargs):
            return provider.prepare(**kwargs)

        def verify_admission(self, **kwargs):
            return provider.verify_admission(**kwargs)

        def execute(self, **kwargs):
            return provider.execute(**kwargs)

    setup.executor.provider = LegacyProvider()
    journal = NodeJournal(tmp_path / "node-journal.db")
    journal.init()
    bind_executor_to_journal(setup, journal)
    tool = NodeToolExecutor(None, workflow_test_executor=setup.executor,
        capability_prepare=lambda value: dict(value))
    claim = journal.claim_fixed_test(command(setup), now=100)
    result = tool.execute_claimed(command(setup), claim=claim)
    assert result["state"] == "unknown"
    assert result["error_code"] == "dag_fixed_test_provider_authority_unavailable"
    assert [call[0] for call in provider.calls] == ["prepare"]


def test_value_equal_prepared_admission_copy_stops_before_execute(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    original_prepare = provider.prepare

    def copied_prepare(**kwargs):
        original = original_prepare(**kwargs)
        return dataclasses.replace(original)

    provider.prepare = copied_prepare
    journal = NodeJournal(tmp_path / "node-journal.db")
    journal.init()
    bind_executor_to_journal(setup, journal)
    tool = NodeToolExecutor(None, workflow_test_executor=setup.executor,
        capability_prepare=lambda value: dict(value))
    claim = journal.claim_fixed_test(command(setup), now=100)
    result = tool.execute_claimed(command(setup), claim=claim)
    assert result["state"] == "unknown"
    assert result["error_code"] == "dag_fixed_test_provider_authority_conflict"
    assert [call[0] for call in provider.calls] == ["prepare"]


def test_provider_exception_is_unknown_and_original_journal_replay_never_reexecutes(setup, tmp_path):
    provider = install_plumbing_provider(setup)
    provider.failure = "exception"
    journal = NodeJournal(tmp_path / "node-journal.db")
    journal.init()
    bind_executor_to_journal(setup, journal)
    tool = NodeToolExecutor(None, workflow_test_executor=setup.executor,
        capability_prepare=lambda value: dict(value))
    client = NodeClient(journal, executor=tool, clock=lambda: 100,
        node_id=setup.request.node_id, public_key=setup.public)
    signed = command(setup)

    first = client.handle(signed)
    replay = client.handle(signed)

    assert first["status"] == "unknown"
    assert replay == first
    assert [call[0] for call in provider.calls] == ["prepare", "execute"]


def parse_result(value, request):
    from fleet_core.workflow.dag_fixed_test_codec import parse_dag_fixed_test_result

    return parse_dag_fixed_test_result(canonical_json(value), request=request)


@pytest.mark.parametrize("failure", ["bad_admission", "malformed", "wrong_result", "exception", "cancel"])
def test_provider_conflict_or_uncertain_execution_never_becomes_succeeded(setup, failure, tmp_path):
    provider = install_plumbing_provider(setup)
    provider.failure = failure
    signed = command(setup)
    journal = NodeJournal(tmp_path / "node.db")
    journal.init()
    bind_executor_to_journal(setup, journal)
    tool = NodeToolExecutor(None, workflow_test_executor=setup.executor,
        capability_prepare=lambda value: dict(value))
    claim = journal.claim_fixed_test(signed, now=100)
    result = tool.execute_claimed(signed, claim=claim)
    assert result["state"] != "succeeded"
    if failure in {"malformed", "wrong_result", "exception", "cancel"}:
        assert result["state"] == "unknown"


def test_default_node_executor_does_not_advertise_provider_authority(setup):
    assert setup.executor.dag_available is False
    assert setup.executor.available is True  # preserves legacy v1 capability checks
    assert error_code(setup.executor, command(setup)) == "dag_fixed_test_execution_unavailable"


@pytest.mark.parametrize("field,value", [
    ("schema_version", 1), ("schema_version", True), ("schema_version", 3),
    ("protocol", "other"), ("recipe_id", "shell"), ("recipe_revision", 2),
    ("argv", ["sh", "-c", "true"]), ("path", "/host"), ("terminal_proof", {}),
])
def test_mixed_or_extended_dag_requests_are_rejected_without_v1_fallback(setup, monkeypatch, field, value):
    monkeypatch.setattr(RemoteTestRequest, "parse",
        lambda *args: pytest.fail("DAG markers must not fall back to v1"))
    assert error_code(setup.executor, command(setup, argument_changes={field: value})).startswith(
        "invalid_dag_fixed_test_")


@pytest.mark.parametrize("field,value", [("context_digest", "x"), ("qualification_digest", "x"),
    ("node_boot_id", ""), ("node_id", True), ("physical_resource_key", "x")])
def test_dag_pin_scalar_corruption_is_typed(setup, field, value):
    assert error_code(setup.executor, command(setup, argument_changes={field: value})).startswith(
        "invalid_dag_fixed_test_")


def test_signature_and_original_args_hash_are_required(setup):
    changed = command(setup)
    changed["arguments"]["context_digest"] = "0" * 64
    assert error_code(setup.executor, changed) == "invalid_signature"
    changed = command(setup)
    changed["args_hash"] = "0" * 64
    changed["signature"] = sign_command(changed, setup.private)
    assert error_code(setup.executor, changed) == "invalid_dag_fixed_test_command"


@pytest.mark.parametrize("value", [100, 99, True, float("inf"), float("nan"), "150", None])
def test_dag_expiry_is_finite_exact_and_live(setup, value):
    changed = command(setup)
    changed["expires_at"] = value
    if isinstance(value, float) and not math.isfinite(value):
        changed["signature"] = "invalid"
    else:
        changed["signature"] = sign_command(changed, setup.private)
    assert error_code(setup.executor, changed) in {
        "invalid_dag_fixed_test_command", "remote_test_expired"}


def test_oversized_dag_request_is_rejected_before_parser_and_runner(setup, monkeypatch):
    original = command(setup, argument_changes={"path": "x" * 65537})
    monkeypatch.setattr(RemoteTestRequest, "parse", lambda *args: pytest.fail("no v1 fallback"))
    assert error_code(setup.executor, original) == "invalid_dag_fixed_test_command"


def test_missing_or_wrong_capability_is_typed_and_never_executes(setup):
    original = command(setup)
    original["arguments"].pop(CAPABILITY_ARGUMENT)
    assert error_code(setup.executor, resign(setup, original)) == "invalid_capability_context"
    original = command(setup)
    context = copy.deepcopy(original["arguments"][CAPABILITY_ARGUMENT])
    context["capability_id"] = "workspace.files"
    original["arguments"][CAPABILITY_ARGUMENT] = context
    assert error_code(setup.executor, resign(setup, original)) == "invalid_capability_context"


def test_dag_requires_exact_fixed_tests_adapter_even_with_valid_signature(setup):
    original = command(setup)
    original["arguments"][CAPABILITY_ARGUMENT]["adapter_id"] = "other-adapter"

    assert error_code(setup.executor, resign(setup, original)) == "invalid_dag_fixed_test_command"


def test_legacy_v1_path_still_calls_its_original_runner(setup, monkeypatch):
    request = RemoteTestRequest(setup.request.workflow_id, setup.request.generation,
        setup.request.dispatch_token, setup.request.payload_hash, setup.request.binding_digest,
        setup.request.source_revision, setup.request.subject_digest, setup.request.receive_receipt.payload())
    outer = PlatformCommand.create(command_id=setup.request.command_id,
        target_node=setup.request.node_id, resource_id="workspace-a", action=REMOTE_TEST_ACTION,
        retry_class="manual_only", run_id="wf-run-" + request.dispatch_token, expires_at=150,
        arguments=request.payload())
    signed = setup.context.bind(outer).signed(setup.private).as_dict()
    calls = []

    async def run(actual, workspace, cancelled):
        calls.append((actual, workspace, cancelled()))
        return {"legacy": "result"}

    monkeypatch.setattr(setup.executor, "_run", run)
    assert setup.executor.execute(signed) == {"legacy": "result"}
    assert calls == [(request, "workspace-a", False)]
