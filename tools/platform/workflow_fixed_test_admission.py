"""Pure Node consumer for caller-owned schema-2 fixed-test admission.

The wire request contains digests and identity references.  It is not an
admission record and cannot be used to reconstruct one.  This module accepts
the original admitted context, the original qualification snapshot and an
administrator-owned resolver for the retained pin.  It performs bounded
in-memory binding checks only; a concrete provider remains responsible for
retaining physical controller authority and for installing this seam behind
the default-off execution gate.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from fleet_core.capability import CapabilityError
from fleet_core.capability_execution import CapabilityExecutionContext
from fleet_core.platform_command import (
    args_hash as command_args_hash,
    canonical_command_bytes,
)
from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION
from fleet_core.workflow.dag_fixed_test_codec import (
    DagFixedTestRequest,
    parse_dag_fixed_test_request,
)
from fleet_core.workflow.dag_fixed_test_contract import (
    DagAdmittedTestContext,
    NodeSandboxQualification,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.node_sandbox_identity import SandboxPin
from platform_schema import validate_id


_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MAX_SAFE_INTEGER = 9007199254740991
_MAX_TIMESTAMP = 253402300799


class NodeFixedTestAdmissionError(WorkflowValidationError):
    """Malformed or conflicting caller-owned admission authority."""


def _fail(code: str = "dag_fixed_test_admission_conflict") -> None:
    raise NodeFixedTestAdmissionError(code)


def _digest(value: object, code: str = "dag_fixed_test_admission_digest_invalid") -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        _fail(code)
    return value


def _timestamp(value: object) -> float:
    if (type(value) not in (int, float) or type(value) is bool
            or not math.isfinite(value) or not 0 <= value <= _MAX_TIMESTAMP):
        _fail("dag_fixed_test_admission_time_invalid")
    return float(value)


@runtime_checkable
class OriginalFixedTestPinResolver(Protocol):
    """Caller-owned authority that resolves the original retained pin."""

    def resolve_pin(
        self, *, admitted_context: DagAdmittedTestContext,
        qualification: NodeSandboxQualification, command_digest: str,
    ) -> SandboxPin:
        ...


@dataclass(frozen=True, slots=True)
class FixedTestAdmissionSource:
    """Original admission values supplied by a trusted Node owner.

    These values are descriptions unless the resolver retains the original
    physical resource domain.  Equality with a request or a canonical DTO
    cannot create that retained authority.
    """

    admitted_context: DagAdmittedTestContext
    qualification: NodeSandboxQualification
    pin_resolver: OriginalFixedTestPinResolver

    def __post_init__(self) -> None:
        # Validation is intentionally deferred to the resolver boundary.  A
        # caller may be holding a frozen, drifted snapshot after a restart;
        # constructing this transport DTO must not turn that drift into an
        # exception before the resolver can classify it as unavailable.
        return None


@dataclass(frozen=True, slots=True)
class TrustedFixedTestAdmission:
    """Exact source values and the resolver's original pin description."""

    admitted_context: DagAdmittedTestContext
    qualification: NodeSandboxQualification
    pin: SandboxPin

    def __post_init__(self) -> None:
        if type(self.admitted_context) is not DagAdmittedTestContext:
            _fail("dag_fixed_test_admission_context_invalid")
        if type(self.qualification) is not NodeSandboxQualification:
            _fail("dag_fixed_test_admission_qualification_invalid")
        if type(self.pin) is not SandboxPin:
            _fail("dag_fixed_test_admission_pin_invalid")
        try:
            self.admitted_context.__post_init__()
            self.qualification.__post_init__()
            self.pin.__post_init__()
        except NodeFixedTestAdmissionError:
            raise
        except Exception as exc:
            raise NodeFixedTestAdmissionError("dag_fixed_test_admission_input_invalid") from exc


def _validate_source(value: object) -> FixedTestAdmissionSource:
    if type(value) is not FixedTestAdmissionSource:
        _fail("dag_fixed_test_admission_source_invalid")
    context = value.admitted_context
    qualification = value.qualification
    resolver = value.pin_resolver
    if type(context) is not DagAdmittedTestContext:
        _fail("dag_fixed_test_admission_context_invalid")
    if type(qualification) is not NodeSandboxQualification:
        _fail("dag_fixed_test_admission_qualification_invalid")
    if not isinstance(resolver, OriginalFixedTestPinResolver):
        _fail("dag_fixed_test_admission_resolver_invalid")
    try:
        # Revalidate nested frozen values.  Source construction and resolution
        # both use this path so object.__setattr__ cannot forge authority.
        context.__post_init__()
        qualification.__post_init__()
        reparsed_context = DagAdmittedTestContext.parse(context.canonical_bytes)
        reparsed_qualification = NodeSandboxQualification.parse(qualification.canonical_bytes)
        if reparsed_context != context or reparsed_qualification != qualification:
            _fail("dag_fixed_test_admission_input_invalid")
        if (context.qualification_digest, context.qualification_snapshot,
                context.node_id, context.node_boot_id, context.physical_resource_key) != (
                qualification.qualification_digest, qualification.canonical_bytes,
                qualification.node_id, qualification.node_boot_id,
                qualification.physical_resource_key):
            _fail("dag_fixed_test_admission_qualification_conflict")
    except NodeFixedTestAdmissionError:
        raise
    except Exception as exc:
        raise NodeFixedTestAdmissionError("dag_fixed_test_admission_input_invalid") from exc
    return value


def _validate_capability(
    capability_context: object, *, context: DagAdmittedTestContext,
    request: DagFixedTestRequest,
) -> None:
    if type(capability_context) is not CapabilityExecutionContext:
        _fail("dag_fixed_test_admission_capability_invalid")
    try:
        capability_context.__post_init__()
        binding = capability_context.binding
        binding.__post_init__()
        binding_digest = hashlib.sha256(binding.snapshot).hexdigest()
    except (CapabilityError, WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
        raise NodeFixedTestAdmissionError("dag_fixed_test_admission_capability_invalid") from exc
    if (capability_context.capability_id, capability_context.adapter_id,
            binding.node_id, binding.input_digest, binding_digest) != (
            "coding.test", "fixed-tests", context.node_id,
            request.payload_hash, context.binding_digest):
        _fail("dag_fixed_test_admission_capability_conflict")


def _validate_command(
    command: object, *, request: DagFixedTestRequest,
    context: DagAdmittedTestContext, capability_context: CapabilityExecutionContext,
    command_digest: object, supplied_args_hash: object, workspace: object,
) -> tuple[str, str]:
    if not isinstance(command, Mapping):
        _fail("dag_fixed_test_admission_command_invalid")
    if type(workspace) is not str:
        _fail("dag_fixed_test_admission_workspace_invalid")
    try:
        validate_id(workspace, "resource_id")
        arguments = command["arguments"]
        if not isinstance(arguments, Mapping):
            _fail("dag_fixed_test_admission_command_invalid")
        raw_command = canonical_command_bytes(command)
        computed_command_digest = hashlib.sha256(raw_command).hexdigest()
        computed_args_hash = command_args_hash(arguments)
    except NodeFixedTestAdmissionError:
        raise
    except Exception as exc:
        raise NodeFixedTestAdmissionError("dag_fixed_test_admission_command_invalid") from exc
    _digest(command_digest, "dag_fixed_test_admission_command_digest_invalid")
    _digest(supplied_args_hash, "dag_fixed_test_admission_args_digest_invalid")
    if computed_args_hash != supplied_args_hash or command.get("args_hash") != supplied_args_hash:
        _fail("dag_fixed_test_admission_args_digest_conflict")
    if computed_command_digest != command_digest:
        _fail("dag_fixed_test_admission_command_digest_conflict")
    if (command.get("action"), command.get("retry_class"), command.get("run_id"),
            command.get("grant_id")) != (REMOTE_TEST_ACTION, "manual_only", None, None):
        _fail("dag_fixed_test_admission_command_conflict")
    if (command.get("command_id"), command.get("target_node"), command.get("resource_id")) != (
            request.command_id, request.node_id, workspace):
        _fail("dag_fixed_test_admission_command_conflict")
    if workspace != context.workspace_id:
        _fail("dag_fixed_test_admission_workspace_conflict")
    if (capability_context.capability_id, capability_context.adapter_id) != (
            "coding.test", "fixed-tests"):
        _fail("dag_fixed_test_admission_capability_conflict")
    signature = command.get("signature")
    if type(signature) is not str or not signature:
        _fail("dag_fixed_test_admission_command_invalid")
    return computed_command_digest, computed_args_hash


def resolve_trusted_fixed_test_admission(
    source: FixedTestAdmissionSource, *, command: Mapping[str, Any],
    request: DagFixedTestRequest, capability_context: CapabilityExecutionContext,
    command_digest: str, args_hash: str, now: float, workspace: str,
    current_node_boot_id: str,
) -> TrustedFixedTestAdmission:
    """Bind a signed request to original caller-owned admission authority.

    The function only consumes source values and invokes the source's pin
    resolver.  It never reads a store, opens a path, probes a process or
    converts a successful structural check into provider availability.
    """
    try:
        item = _validate_source(source)
        if type(request) is not DagFixedTestRequest:
            _fail("dag_fixed_test_admission_request_invalid")
        request.__post_init__()
        request = parse_dag_fixed_test_request(request.canonical_bytes)
        context = item.admitted_context
        qualification = item.qualification
        if type(current_node_boot_id) is not str or not current_node_boot_id:
            _fail("dag_fixed_test_admission_boot_invalid")
        if current_node_boot_id != context.node_boot_id:
            _fail("dag_fixed_test_admission_boot_conflict")
        _timestamp(now)
        _validate_capability(capability_context, context=context, request=request)
        computed_command_digest, _ = _validate_command(
            command, request=request, context=context,
            capability_context=capability_context, command_digest=command_digest,
            supplied_args_hash=args_hash, workspace=workspace,
        )
        if DagFixedTestRequest.from_context(context) != request:
            _fail("dag_fixed_test_admission_request_conflict")
        if not qualification.qualified_at < float(now) < qualification.valid_until:
            _fail("dag_fixed_test_admission_qualification_expired")
        try:
            pin = item.pin_resolver.resolve_pin(
                admitted_context=context, qualification=qualification,
                command_digest=computed_command_digest,
            )
        except NodeFixedTestAdmissionError:
            raise
        except Exception as exc:
            raise NodeFixedTestAdmissionError("dag_fixed_test_admission_pin_unavailable") from exc
        if type(pin) is not SandboxPin:
            _fail("dag_fixed_test_admission_pin_invalid")
        try:
            pin.__post_init__()
        except Exception as exc:
            raise NodeFixedTestAdmissionError("dag_fixed_test_admission_pin_invalid") from exc
        if (pin.node_id, pin.node_boot_id, pin.physical_resource_key,
                pin.context_digest, pin.command_digest) != (
                context.node_id, context.node_boot_id,
                context.physical_resource_key, context.context_digest,
                computed_command_digest):
            _fail("dag_fixed_test_admission_pin_conflict")
        return TrustedFixedTestAdmission(context, qualification, pin)
    except NodeFixedTestAdmissionError:
        raise
    except Exception as exc:
        code = getattr(exc, "code", "dag_fixed_test_admission_unavailable")
        if not isinstance(code, str) or not code.startswith("dag_fixed_test_admission_"):
            code = "dag_fixed_test_admission_unavailable"
        raise NodeFixedTestAdmissionError(code) from exc


__all__ = [
    "FixedTestAdmissionSource",
    "NodeFixedTestAdmissionError",
    "OriginalFixedTestPinResolver",
    "TrustedFixedTestAdmission",
    "resolve_trusted_fixed_test_admission",
]
