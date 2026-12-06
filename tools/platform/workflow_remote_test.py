"""Fixed Node test execution and complete report validation at the Hub boundary."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from fleet_core.artifact_receive import ArtifactReceiveError
from fleet_core.backends.sandbox import SandboxBackend
from fleet_core.capability import CapabilityError
from fleet_core.capability_execution import (
    CAPABILITY_ARGUMENT,
    CapabilityExecutionContext,
)
from fleet_core.platform_command import (
    args_hash,
    canonical_command_bytes,
    verify_command,
)
from fleet_core.remote_workflow_test import (
    REMOTE_TEST_ACTION,
    REMOTE_TEST_RECIPE,
    RemoteTestError,
    RemoteTestRequest,
    remote_test_command_id,
    remote_test_executor_id,
)
from fleet_core.workflow import remote_test_codec as _codec
from fleet_core.workflow.contract_types import CodeRevisionReference
from fleet_core.workflow.dag_fixed_test_codec import (
    DagFixedTestRequest,
    DagFixedTestResult,
    encode_dag_fixed_test_result,
    parse_dag_fixed_test_request,
)
from fleet_core.workflow.dag_fixed_test_stopped import (
    DagFixedTestStoppedResult, encode_dag_fixed_test_stopped_result,
    parse_dag_fixed_test_outcome,
)
from fleet_core.workflow.dag_fixed_test_contract import (
    DagAdmittedTestContext,
    NodeSandboxQualification,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json
from fleet_core.workflow.node_sandbox_identity import SandboxPin
from platform_schema import validate_id
from tools.async_io import run_owned_io

from .artifact_transfer import ArtifactReceiver
from .journal import (
    JournalError,
    NodeJournal,
    _consume_fixed_test_first_claim,
    _FixedTestFirstClaim,
)
from .journal_execution_lock import (
    JournalExecutionFenceError,
    execution_fence_supported,
)
from .workflow_source import SourceExportError, extract_source_stream
from .workflow_validators import (
    CODING_DELIVERY_TEST_RECIPE,
    FixedTestRunner,
    TestValidation,
    WorkflowValidatorError,
)


def encode_test_result(result: TestValidation, revision: CodeRevisionReference) -> dict[str, Any]:
    return _codec.encode_test_result(result, revision, recipe=CODING_DELIVERY_TEST_RECIPE)


def decode_test_result(value: Mapping[str, Any], *, revision: CodeRevisionReference,
                       subject_digest: str, node_id: str) -> TestValidation:
    return _codec.decode_test_result(value, revision=revision, subject_digest=subject_digest,
        node_id=node_id, recipe=CODING_DELIVERY_TEST_RECIPE)


def _dag_marker(arguments: object) -> bool:
    """Identify the dedicated DAG protocol before any v1 parsing occurs."""
    return isinstance(arguments, Mapping) and (
        "protocol" in arguments
        or ("schema_version" in arguments and (
            type(arguments["schema_version"]) is not int or arguments["schema_version"] != 1))
        or "context_digest" in arguments
        or "qualification_digest" in arguments
    )


def _parse_dag_command(command: Mapping[str, Any], context: CapabilityExecutionContext, *,
                       node_id: str, now: float) -> DagFixedTestRequest:
    """Cross-check an authenticated DAG envelope without granting authority.

    This is intentionally a Node-side parsing seam.  It performs no SQLite,
    journal, qualification-provider, source, or process I/O.  A valid request
    still needs the future retained physical qualification consumer.  The
    journal's immutable association records identity without authorizing it.
    """
    try:
        arguments = command["arguments"]
        payload = dict(arguments)
        payload.pop(CAPABILITY_ARGUMENT)
        request = parse_dag_fixed_test_request(canonical_json(payload))
        validate_id(command.get("resource_id"), "resource_id")
        if (command.get("action"), command.get("retry_class"), command.get("run_id"),
                command.get("grant_id"), command.get("target_node"), context.capability_id,
                context.binding.node_id, context.adapter_id, request.node_id, command.get("command_id"),
                request.payload_hash, request.binding_digest, command.get("args_hash")) != (
                REMOTE_TEST_ACTION, "manual_only", None, None, node_id, "coding.test",
                node_id, "fixed-tests", node_id, request.command_id, context.binding.input_digest,
                hashlib.sha256(context.binding.snapshot).hexdigest(), args_hash(arguments)):
            raise RemoteTestError("invalid_dag_fixed_test_command")
        if len(canonical_command_bytes(command)) > 65536:
            raise RemoteTestError("invalid_dag_fixed_test_command")
        expiry = command.get("expires_at")
        if (type(expiry) not in (int, float) or not 0 < expiry <= 253402300799
                or type(now) not in (int, float) or not 0 <= now <= 253402300799):
            raise RemoteTestError("invalid_dag_fixed_test_command")
        if expiry <= now:
            raise RemoteTestError("remote_test_expired")
        return request
    except WorkflowValidationError as exc:
        raise RemoteTestError(exc.code) from exc
    except (CapabilityError, TypeError, ValueError, KeyError, UnicodeError) as exc:
        raise RemoteTestError("invalid_dag_fixed_test_command") from exc


@runtime_checkable
class FixedTestExecutionProvider(Protocol):
    """Trusted Node seam for the physical schema-2 fixed-test authority.

    A provider is deliberately injected rather than assembled from a launcher.
    Its implementation must retain and verify the qualification pin for the
    current Node boot and command binding, materialize the authenticated source
    receipt inside that retained resource domain, invoke the registered fixed
    runner exactly once, and close the controller before returning a
    ``DagFixedTestResult``.  The result's terminal proof is checked again by
    this consumer.  A JSON observation, harness report, or launcher flag does
    not satisfy this protocol.
    """

    @property
    def available(self) -> bool: ...

    def prepare(self, *, command: Mapping[str, Any], request: DagFixedTestRequest,
                context: CapabilityExecutionContext, command_digest: str,
                args_hash: str) -> FixedTestExecutionAdmission:
        """Resolve authenticated admission and acquire its current retained pin.

        No source materialization or runner invocation may occur here. Failure
        must retain any acquired domain for recovery. Serializable DTO equality
        does not recover the provider's original retained pin authority.
        """
        ...

    def verify_admission(self, *, admission: FixedTestExecutionAdmission,
                         request: DagFixedTestRequest, command_digest: str,
                         args_hash: str, now: float) -> None:
        """Verify the exact original retained pin object remains live."""
        ...

    def execute(self, *, command: Mapping[str, Any], request: DagFixedTestRequest,
                context: CapabilityExecutionContext, command_digest: str,
                args_hash: str, admission: FixedTestExecutionAdmission,
                should_cancel: Callable[[], bool]) -> DagFixedTestResult | DagFixedTestStoppedResult: ...


@dataclass(frozen=True, slots=True)
class FixedTestExecutionAdmission:
    """Values checked by the consumer; authority remains in the live provider."""

    admitted_context: DagAdmittedTestContext
    qualification: NodeSandboxQualification
    pin: SandboxPin


@runtime_checkable
class FixedTestProviderAuthority(Protocol):
    """Caller-owned identity check for a prepared provider admission.

    ``FixedTestExecutionAdmission`` is intentionally a value object.  It can
    be reparsed and validated, but that does not prove that it is the exact
    admission/qualification/pin retained by the provider.  A concrete Node
    provider must implement this callback and compare the supplied values by
    object identity with the values it retained during ``prepare``.  The
    callback runs before ``execute`` and therefore before source materializing
    or invoking the fixed runner.

    The provider may also use this boundary to check its retained closure and
    publication transaction state.  Returning a value is invalid; failures
    must be raised so an uncertain authority cannot continue.
    """

    def assert_retained_authority(
        self, *, admission: FixedTestExecutionAdmission,
        request: DagFixedTestRequest, command_digest: str, args_hash: str,
    ) -> None: ...


def _check_provider_admission(value: FixedTestExecutionAdmission, request: DagFixedTestRequest,
                              *, workspace: str, command_digest: str, now: float) -> None:
    if type(value) is not FixedTestExecutionAdmission:
        raise RemoteTestError("invalid_dag_fixed_test_provider_admission")
    admitted, qualification, pin = value.admitted_context, value.qualification, value.pin
    if (type(admitted) is not DagAdmittedTestContext or type(qualification) is not NodeSandboxQualification
            or type(pin) is not SandboxPin):
        raise RemoteTestError("invalid_dag_fixed_test_provider_admission")
    # Reparse independent canonical snapshots: DTOs are values, not live
    # physical authority, and frozen slots alone do not validate forged data.
    admitted = DagAdmittedTestContext.parse(admitted.canonical_bytes)
    qualification = NodeSandboxQualification.parse(qualification.canonical_bytes)
    SandboxPin.__post_init__(pin)
    if (DagFixedTestRequest.from_context(admitted) != request or admitted.workspace_id != workspace
            or admitted.qualification_snapshot != qualification.canonical_bytes
            or not qualification.qualified_at <= now < qualification.valid_until
            or (pin.node_id, pin.node_boot_id, pin.physical_resource_key,
                pin.context_digest, pin.command_digest) != (request.node_id, request.node_boot_id,
                request.physical_resource_key, request.context_digest, command_digest)):
        raise RemoteTestError("dag_fixed_test_provider_admission_conflict")


def _check_provider_authority(provider: object, *, admission: FixedTestExecutionAdmission,
                              request: DagFixedTestRequest, command_digest: str,
                              args_hash: str) -> None:
    """Require the provider's original retained authority before execution.

    The existing admission checks deliberately validate serializable values;
    they cannot distinguish an independently constructed, value-equal DTO
    from the provider's live authority.  Requiring this explicit caller-owned
    callback keeps that distinction at the provider boundary.  The provider
    itself owns the exact identity comparisons and may retain partial Linux
    resources for recovery when the check is uncertain.
    """
    if not isinstance(provider, FixedTestProviderAuthority):
        raise RemoteTestError("dag_fixed_test_provider_authority_unavailable", uncertain=True)
    try:
        outcome = provider.assert_retained_authority(
            admission=admission, request=request,
            command_digest=command_digest, args_hash=args_hash,
        )
    except RemoteTestError:
        raise
    except Exception as exc:
        code = getattr(exc, "code", "dag_fixed_test_provider_authority_conflict")
        if not isinstance(code, str) or not code.startswith("dag_fixed_test_provider_"):
            code = "dag_fixed_test_provider_authority_conflict"
        raise RemoteTestError(code, uncertain=True) from exc
    if outcome is not None:
        raise RemoteTestError("dag_fixed_test_provider_authority_invalid", uncertain=True)


class NodeRemoteTestExecutor:
    """The administrator supplies the launcher; the command supplies no executable."""

    def __init__(self, receiver: ArtifactReceiver, *, launcher: tuple[str, ...],
                 clock: Callable[[], float], should_cancel: Callable[[], bool],
                 provider: FixedTestExecutionProvider | None = None,
                 expected_fixed_test_journal: NodeJournal | None = None) -> None:
        self.receiver, self.launcher = receiver, tuple(launcher)
        self.clock, self.should_cancel = clock, should_cancel
        self.provider = provider
        self.expected_fixed_test_journal = expected_fixed_test_journal
        self.runner = FixedTestRunner(backend_factory=lambda root: SandboxBackend(root, launcher=self.launcher))

    def _execute_dag_provider(self, *, command, request, context,
                              command_digest, original_args_hash, provider_command,
                              cancelled) -> dict[str, Any]:
        try:
            admission = self.provider.prepare(command=provider_command, request=request, context=context,
                command_digest=command_digest, args_hash=original_args_hash)
            _check_provider_admission(admission, request, workspace=command["resource_id"],
                command_digest=command_digest, now=self.clock())
            _check_provider_authority(self.provider, admission=admission, request=request,
                command_digest=command_digest, args_hash=original_args_hash)
            self.provider.verify_admission(admission=admission, request=request,
                command_digest=command_digest, args_hash=original_args_hash, now=self.clock())
        except RemoteTestError:
            raise
        except (WorkflowValidationError, TypeError, ValueError, KeyError, AttributeError) as exc:
            raise RemoteTestError(getattr(exc, "code", "invalid_dag_fixed_test_provider_admission")) from exc
        try:
            if cancelled():
                raise RemoteTestError("remote_test_cancelled", uncertain=True)
            result = self.provider.execute(command=provider_command, request=request, context=context,
                command_digest=command_digest, args_hash=original_args_hash, admission=admission,
                should_cancel=cancelled)
            if type(result) is DagFixedTestResult:
                raw = encode_dag_fixed_test_result(result, request=request)
            elif type(result) is DagFixedTestStoppedResult:
                raw = encode_dag_fixed_test_stopped_result(result, request=request)
            else:
                raise RemoteTestError("invalid_dag_fixed_test_result")
            checked = parse_dag_fixed_test_outcome(raw, request=request)
            proof = checked.terminal_proof
            if proof.command_digest != command_digest or proof.args_hash != original_args_hash:
                raise RemoteTestError("dag_fixed_test_result_command_conflict")
            return checked.payload()
        except Exception as exc:
            # Releasing this local fence says only that this process left the
            # provider call. It is not evidence the physical runner stopped.
            code = getattr(exc, "code", "dag_fixed_test_execution_failed")
            if not isinstance(code, str) or not code or len(code) > 80:
                code = "dag_fixed_test_execution_failed"
            raise RemoteTestError(code, uncertain=True) from exc

    def _provider_available(self) -> bool:
        try:
            if type(self.expected_fixed_test_journal) is not NodeJournal or not execution_fence_supported():
                return False
            if self.expected_fixed_test_journal._execution_identity is None:
                return False
            if self.provider is None or not isinstance(self.provider, FixedTestExecutionProvider):
                return False
            ready = self.provider.available
            return type(ready) is bool and ready
        except Exception:
            return False

    @property
    def dag_available(self) -> bool:
        return self._provider_available()

    @property
    def available(self) -> bool:
        return bool(os.name == "posix" and sys.platform.startswith("linux") and self.receiver.available
            and self.launcher and shutil.which(self.launcher[0]))

    def execute(self, command: Mapping[str, Any], *, should_cancel=None,
                fixed_test_claim=None) -> dict[str, Any]:
        arguments = command.get("arguments") if isinstance(command, Mapping) else None
        if _dag_marker(arguments):
            try:
                # Bound signed data before the platform command encoder; this
                # does not trust the contents or invoke the legacy parser.
                canonical_json(arguments)
                if not verify_command(command, self.receiver.public_key):
                    raise RemoteTestError("invalid_signature")
                context = CapabilityExecutionContext.from_command(command)
                request = _parse_dag_command(command, context, node_id=self.receiver.node_id, now=self.clock())
            except CapabilityError as exc:
                raise RemoteTestError(exc.code) from exc
            except (WorkflowValidationError, TypeError, ValueError, KeyError, OverflowError) as exc:
                raise RemoteTestError("invalid_dag_fixed_test_command") from exc
            if not self._provider_available():
                # The configured launcher and ordinary artifact receiver are
                # plumbing only; neither establishes physical qualification.
                raise RemoteTestError("dag_fixed_test_execution_unavailable")
            if type(fixed_test_claim) is not _FixedTestFirstClaim:
                raise RemoteTestError("dag_fixed_test_first_claim_unavailable", uncertain=True)
            expiry = command.get("expires_at")
            def cancelled() -> bool:
                return self.should_cancel() or (should_cancel is not None and should_cancel()) or self.clock() >= expiry
            if cancelled():
                raise RemoteTestError("remote_test_cancelled")
            raw_command = canonical_command_bytes(command)
            command_digest = hashlib.sha256(raw_command).hexdigest()
            original_args_hash = command["args_hash"]
            # Only the verified wire envelope crosses the provider boundary;
            # Hub-local bookkeeping/owner metadata are not authenticated here.
            provider_command = json.loads(raw_command)
            provider_command["signature"] = command["signature"]
            journal = self.expected_fixed_test_journal
            if (type(journal) is not NodeJournal or fixed_test_claim._journal is not journal):
                raise RemoteTestError("dag_fixed_test_first_claim_unavailable", uncertain=True)
            try:
                with journal.fixed_test_execution_fence(command["command_id"]):
                    _consume_fixed_test_first_claim(fixed_test_claim, command,
                        expected_journal=journal, execution_fence_held=True)
                    result = self._execute_dag_provider(command=command, request=request, context=context,
                        command_digest=command_digest, original_args_hash=original_args_hash,
                        provider_command=provider_command, cancelled=cancelled)
                    # Persist the verified provider result before releasing the
                    # original execution fence.  The outer NodeClient still
                    # assembles its response and calls ``finish`` for
                    # compatibility, but recovery in another process can no
                    # longer turn this successful result into ``unknown`` in
                    # the provider-return/finish window.
                    journal._finish_fixed_test_result(
                        fixed_test_claim,
                        "succeeded",
                        {"state": "succeeded", "result": result, "command_id": command["command_id"]},
                        now=self.clock(),
                    )
                    return result
            except (JournalError, JournalExecutionFenceError) as exc:
                raise RemoteTestError(
                    "dag_fixed_test_first_claim_unavailable", uncertain=True,
                ) from exc
        if not self.available:
            raise RemoteTestError("capability_unavailable")
        try:
            if not verify_command(command, self.receiver.public_key):
                raise RemoteTestError("invalid_signature")
            context = CapabilityExecutionContext.from_command(command)
            arguments = dict(command["arguments"])
            arguments.pop(CAPABILITY_ARGUMENT)
            request = RemoteTestRequest.parse(arguments)
            if (command.get("action"), command.get("retry_class"), command.get("command_id"), command.get("run_id"),
                    command.get("target_node"), command.get("grant_id"), context.capability_id, context.binding.node_id,
                    context.binding.input_digest, hashlib.sha256(context.binding.snapshot).hexdigest()) != (
                    REMOTE_TEST_ACTION, "manual_only", remote_test_command_id(request.dispatch_token), "wf-run-" + request.dispatch_token,
                    self.receiver.node_id, None, "coding.test", self.receiver.node_id, request.input_digest, request.binding_digest):
                raise RemoteTestError("invalid_remote_test_command")
            expiry = command.get("expires_at")
            if type(expiry) not in (int, float) or expiry <= self.clock():
                raise RemoteTestError("remote_test_expired")
            def cancelled() -> bool:
                return self.should_cancel() or (should_cancel is not None and should_cancel()) or self.clock() >= expiry
            return asyncio.run(self._run(request, command["resource_id"], cancelled))
        except (CapabilityError, ArtifactReceiveError, WorkflowValidationError, SourceExportError, WorkflowValidatorError) as exc:
            uncertain = getattr(exc, "uncertain", False) or getattr(exc, "code", "") in {
                "test_execution_failed", "test_cancelled", "test_stop_unconfirmed",
            }
            raise RemoteTestError(exc.code, uncertain=uncertain) from exc

    async def _run(self, request: RemoteTestRequest, workspace: str, cancelled: Callable[[], bool]) -> dict[str, Any]:
        if self.runner.recipes.get(REMOTE_TEST_RECIPE) != CODING_DELIVERY_TEST_RECIPE:
            raise RemoteTestError("invalid_test_recipe")
        if cancelled():
            raise RemoteTestError("remote_test_cancelled")
        with tempfile.TemporaryDirectory(prefix="fleet-remote-fixed-test-") as temporary:
            checkout = Path(temporary) / "source"
            def materialize() -> None:
                with self.receiver.open_received(request.receive_receipt, workspace_id=workspace,
                        workflow_id=request.workflow_id, generation=request.generation, input_digest=request.input_digest) as source:
                    extract_source_stream(source, checkout, expected=request.source_revision, should_cancel=cancelled)
            await run_owned_io(materialize)
            if cancelled():
                raise RemoteTestError("remote_test_cancelled")
            result = await self.runner.run(request.source_revision, request.subject_digest, checkout,
                recipe_id=REMOTE_TEST_RECIPE, executor_id=remote_test_executor_id(self.receiver.node_id), should_cancel=cancelled)
            if cancelled():
                raise RemoteTestError("remote_test_cancelled", uncertain=True)
            return encode_test_result(result, request.source_revision)
