"""Pure trusted Node admission resolver tests.

The resolver consumes caller-owned admission values and a test resolver that
stands in for the retained Node pin authority.  No test here enables the
provider gate or claims Linux confinement.
"""
from __future__ import annotations

import builtins
import hashlib
import json
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_workflow_dag_fixed_test_contract import admitted as contract_admitted

from fleet_core.capability import BoundCapability, TargetBinding
from fleet_core.capability_execution import CapabilityExecutionContext
from fleet_core.platform_command import PlatformCommand, canonical_command_bytes
from fleet_core.control import generate_ed25519_keypair
from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest
from fleet_core.workflow.node_sandbox_identity import SandboxPin
from fleet_core.workflow.identity import canonical_json
from tools.platform.workflow_fixed_test_admission import (
    FixedTestAdmissionSource,
    NodeFixedTestAdmissionError,
    TrustedFixedTestAdmission,
    resolve_trusted_fixed_test_admission,
)


class OriginalPinResolver:
    def __init__(self, *, pin_factory=None):
        self.calls = []
        self.pin_factory = pin_factory

    def resolve_pin(self, *, admitted_context, qualification, command_digest):
        self.calls.append((admitted_context, qualification, command_digest))
        if self.pin_factory is not None:
            return self.pin_factory(admitted_context, qualification, command_digest)
        return SandboxPin(
            admitted_context.node_id,
            admitted_context.node_boot_id,
            admitted_context.physical_resource_key,
            "9" * 64,
            admitted_context.context_digest,
            command_digest,
        )


class WrongResolver:
    """Has a similar method but is not an accepted resolver protocol object."""

    def pin(self, **_kwargs):
        return None


def _fixture(*, resolver=None):
    original = contract_admitted()
    qualification = __import__(
        "fleet_core.workflow.dag_fixed_test_contract", fromlist=["NodeSandboxQualification"]
    ).NodeSandboxQualification.parse(original.qualification_snapshot)
    binding = TargetBinding(
        original.node_id,
        1,
        "a" * 64,
        "b" * 64,
        (BoundCapability("coding.test", 1, "d" * 64),),
        original.resolved_digest,
        "e" * 64,
        0,
        0,
    )
    context = replace(
        original,
        binding_digest=hashlib.sha256(binding.snapshot).hexdigest(),
    )
    request = DagFixedTestRequest.from_context(context)
    capability = CapabilityExecutionContext("coding.test", "fixed-tests", binding)
    arguments = {**request.payload(), "_fleet_capability": json.loads(capability.snapshot)}
    private, _public = generate_ed25519_keypair()
    command = PlatformCommand.create(
        command_id=request.command_id,
        target_node=request.node_id,
        resource_id=context.workspace_id,
        action=REMOTE_TEST_ACTION,
        retry_class="manual_only",
        expires_at=150,
        arguments=arguments,
    ).signed(private).as_dict()
    command_digest = hashlib.sha256(canonical_command_bytes(command)).hexdigest()
    source = FixedTestAdmissionSource(
        context,
        qualification,
        resolver or OriginalPinResolver(),
    )
    return SimpleNamespace(
        source=source,
        context=context,
        qualification=qualification,
        request=request,
        capability=capability,
        command=command,
        command_digest=command_digest,
        args_hash=command["args_hash"],
    )


def _resolve(fixture, **changes):
    values = {
        "source": fixture.source,
        "command": fixture.command,
        "request": fixture.request,
        "capability_context": fixture.capability,
        "command_digest": fixture.command_digest,
        "args_hash": fixture.args_hash,
        "now": 15,
        "workspace": fixture.context.workspace_id,
        "current_node_boot_id": fixture.context.node_boot_id,
    }
    values.update(changes)
    return resolve_trusted_fixed_test_admission(**values)


def test_matching_source_returns_original_values_and_calls_original_resolver():
    fixture = _fixture()
    result = _resolve(fixture)
    assert type(result) is TrustedFixedTestAdmission
    assert result.admitted_context is fixture.context
    assert result.qualification is fixture.qualification
    assert result.pin.command_digest == fixture.command_digest
    assert fixture.source.pin_resolver.calls == [
        (fixture.context, fixture.qualification, fixture.command_digest)
    ]


def test_wire_request_is_equality_checked_against_original_context():
    fixture = _fixture()
    changed = replace(fixture.request, node_boot_id="boot-other")
    with pytest.raises(NodeFixedTestAdmissionError, match="dag_fixed_test_admission_request_conflict"):
        _resolve(fixture, request=changed)
    assert fixture.source.pin_resolver.calls == []


@pytest.mark.parametrize("field,value", [
    ("command_id", "workflow-test-" + "f" * 64),
    ("target_node", "node-other"),
    ("resource_id", "workspace-other"),
    ("action", "tool.workspace.exec"),
    ("retry_class", "read_only"),
    ("run_id", "wf-run-forged"),
    ("grant_id", "f" * 64),
])
def test_command_scope_conflicts_fail_before_resolver(field, value):
    fixture = _fixture()
    changed = dict(fixture.command)
    changed[field] = value
    with pytest.raises(NodeFixedTestAdmissionError):
        _resolve(fixture, command=changed)
    assert fixture.source.pin_resolver.calls == []


def test_command_digest_and_args_hash_bind_complete_signed_envelope():
    fixture = _fixture()
    with pytest.raises(NodeFixedTestAdmissionError, match="command_digest_conflict"):
        _resolve(fixture, command_digest="f" * 64)
    with pytest.raises(NodeFixedTestAdmissionError, match="args_digest_conflict"):
        _resolve(fixture, args_hash="f" * 64)
    assert fixture.source.pin_resolver.calls == []


@pytest.mark.parametrize("field,value", [
    ("capability_id", "workspace.files"),
    ("adapter_id", "other-adapter"),
])
def test_capability_binding_scope_conflicts_fail_closed(field, value):
    fixture = _fixture()
    changed = replace(fixture.capability)
    object.__setattr__(changed, field, value)
    with pytest.raises(NodeFixedTestAdmissionError):
        _resolve(fixture, capability_context=changed)
    assert fixture.source.pin_resolver.calls == []


def test_binding_digest_and_input_digest_are_original_facts():
    fixture = _fixture()
    changed_binding = replace(fixture.capability.binding, input_digest="f" * 64)
    changed_context = CapabilityExecutionContext(
        fixture.capability.capability_id,
        fixture.capability.adapter_id,
        changed_binding,
    )
    with pytest.raises(NodeFixedTestAdmissionError):
        _resolve(fixture, capability_context=changed_context)
    assert fixture.source.pin_resolver.calls == []


@pytest.mark.parametrize("field,value", [
    ("node_boot_id", "boot-other"),
    ("physical_resource_key", "f" * 64),
    ("qualification_digest", "f" * 64),
])
def test_original_context_and_qualification_identity_drift_fail_closed(field, value):
    fixture = _fixture()
    changed = replace(fixture.context)
    object.__setattr__(changed, field, value)
    changed_source = replace(fixture.source, admitted_context=changed)
    with pytest.raises(NodeFixedTestAdmissionError):
        _resolve(fixture, source=changed_source)


@pytest.mark.parametrize("now", [0, 20, 10, True, float("nan"), "15"])
def test_qualification_must_be_current_with_exact_time_type(now):
    fixture = _fixture()
    expected = "dag_fixed_test_admission_time_invalid" if type(now) is bool or isinstance(now, str) or (isinstance(now, float) and now != now) else None
    with pytest.raises(NodeFixedTestAdmissionError) as caught:
        _resolve(fixture, now=now)
    if expected:
        assert caught.value.code == expected
    else:
        assert caught.value.code == "dag_fixed_test_admission_qualification_expired"


def test_boot_identity_is_current_node_fact():
    fixture = _fixture()
    with pytest.raises(NodeFixedTestAdmissionError, match="boot_conflict"):
        _resolve(fixture, current_node_boot_id="boot-other")
    assert fixture.source.pin_resolver.calls == []


@pytest.mark.parametrize("source", [None, object(), WrongResolver()])
def test_missing_or_wrong_source_fails_closed(source):
    fixture = _fixture()
    with pytest.raises(NodeFixedTestAdmissionError):
        _resolve(fixture, source=source)


def test_forged_frozen_source_dtos_are_revalidated():
    fixture = _fixture()
    forged_context = replace(fixture.context)
    object.__setattr__(forged_context, "generation", True)
    with pytest.raises(NodeFixedTestAdmissionError, match="input_invalid"):
        _resolve(fixture, source=replace(fixture.source, admitted_context=forged_context))

    forged_qualification = replace(fixture.qualification)
    object.__setattr__(forged_qualification, "valid_until", True)
    with pytest.raises(NodeFixedTestAdmissionError, match="input_invalid"):
        _resolve(fixture, source=replace(fixture.source, qualification=forged_qualification))


@pytest.mark.parametrize("pin_factory", [
    lambda *_: None,
    lambda *_: SandboxPin("node-other", "boot-a", "c" * 64, "9" * 64, "8" * 64, "7" * 64),
])
def test_resolver_missing_or_drifted_pin_fails_closed(pin_factory):
    resolver = OriginalPinResolver(pin_factory=pin_factory)
    fixture = _fixture(resolver=resolver)
    with pytest.raises(NodeFixedTestAdmissionError):
        _resolve(fixture)


def test_resolver_returns_the_original_pin_object():
    fixture = _fixture()
    original_pin = {}

    def resolve(*, admitted_context, qualification, command_digest):
        original_pin["value"] = SandboxPin(admitted_context.node_id, admitted_context.node_boot_id,
            admitted_context.physical_resource_key, "9" * 64,
            admitted_context.context_digest, command_digest)
        return original_pin["value"]

    fixture = _fixture(resolver=OriginalPinResolver(pin_factory=lambda c, q, d: resolve(
        admitted_context=c, qualification=q, command_digest=d)))
    result = _resolve(fixture)
    assert result.pin is original_pin["value"]


def test_resolver_exception_is_bounded_and_no_fallback_is_attempted():
    class FailingResolver:
        def resolve_pin(self, **_kwargs):
            raise OSError("controller unavailable")

    fixture = _fixture(resolver=FailingResolver())
    with pytest.raises(NodeFixedTestAdmissionError, match="pin_unavailable"):
        _resolve(fixture)


def test_pure_resolver_has_no_sql_or_filesystem_side_effect(monkeypatch):
    fixture = _fixture()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("resolver performed I/O")

    monkeypatch.setattr(sqlite3, "connect", forbidden)
    monkeypatch.setattr(builtins, "open", forbidden)
    result = _resolve(fixture)
    assert result.pin.node_id == fixture.context.node_id


def test_resolution_does_not_mutate_caller_owned_values():
    fixture = _fixture()
    before = (
        fixture.context.canonical_bytes,
        fixture.qualification.canonical_bytes,
        fixture.request.canonical_bytes,
        canonical_json(fixture.command),
    )
    _resolve(fixture)
    assert before == (
        fixture.context.canonical_bytes,
        fixture.qualification.canonical_bytes,
        fixture.request.canonical_bytes,
        canonical_json(fixture.command),
    )
