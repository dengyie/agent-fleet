"""Pure signed permit contract; no Hub route or native process is enabled."""
from __future__ import annotations

import dataclasses
import inspect

import pytest

from fleet_core.control import generate_ed25519_keypair
from fleet_core.runtime_input_permit import (
    PERMIT_TTL_S,
    RuntimeInputPermitError,
    issue_runtime_input_permit,
    verify_runtime_input_permit,
)


def args(**changes):
    value = {"command_id": "cmd_1", "request_id": "ri_1", "action": "steer_native_turn",
        "session_id": "runner_1", "machine_id": "node_1", "target_digest": "a" * 64,
        "runtime_generation": "rig_" + "b" * 64, "authority_revision": "7",
        "issued_at": 100.0, "command_expires_at": 200.0,
        "permit_id": "rip_" + "c" * 32, "nonce": "d" * 32}
    value.update(changes)
    return value


def expected(**changes):
    value = {key: item for key, item in args().items() if key in {
        "command_id", "request_id", "action", "session_id", "machine_id",
        "target_digest", "runtime_generation", "command_expires_at"}}
    return {**value, **changes}


def test_issue_and_verify_binds_exact_scope_and_two_second_ttl():
    private, public = generate_ed25519_keypair()
    permit = issue_runtime_input_permit(private, **args())
    assert permit.expires_at - permit.issued_at == PERMIT_TTL_S
    assert verify_runtime_input_permit(public, permit, now=101, **expected())
    assert not verify_runtime_input_permit(public, permit, now=102, **expected())
    assert not verify_runtime_input_permit(public, permit, now=101, **expected(machine_id="node_2"))


def test_wire_is_exact_and_signature_tampering_fails():
    private, public = generate_ed25519_keypair()
    permit = issue_runtime_input_permit(private, **args())
    wire = permit.wire()
    assert set(wire) == {"schema_version", "permit_id", "command_id", "request_id",
        "action", "session_id", "machine_id", "target_digest", "runtime_generation",
        "authority_revision", "issued_at", "expires_at", "nonce", "signature"}
    assert verify_runtime_input_permit(public, {**wire, "machine_id": "node_2"}, now=101, **expected()) is False
    assert not verify_runtime_input_permit(public, {**wire, 'machine_id': 'node_2'},
        now=101, **expected(machine_id='node_2'))
    _, foreign_public = generate_ed25519_keypair()
    assert not verify_runtime_input_permit(foreign_public, wire, now=101, **expected())
    with pytest.raises(RuntimeInputPermitError, match="invalid_runtime_input_permit"):
        type(permit).from_wire({**wire, "extra": "x"})


@pytest.mark.parametrize("field,value", [
    ("action", "raw_cmd"), ("target_digest", "A" * 64),
    ("runtime_generation", "rig_" + "A" * 64), ("authority_revision", "0"),
    ("issued_at", True), ("expires_at", float("inf")), ("nonce", "x"),
    ("action", []), ("nonce", 1), ("nonce", ""), ("permit_id", ""),
    ("authority_revision", "01"), ("authority_revision", "9" * 100),
    ("issued_at", -1), ("issued_at", 10 ** 500),
    ("command_expires_at", 99), ("command_expires_at", True),
])
def test_permit_rejects_unbounded_or_ambiguous_fields(field, value):
    private, _ = generate_ed25519_keypair()
    with pytest.raises(RuntimeInputPermitError, match="invalid_runtime_input_permit"):
        issue_runtime_input_permit(private, **args(**{field: value}))


def test_permit_cannot_outlive_original_command_or_accept_future_time():
    private, public = generate_ed25519_keypair()
    permit = issue_runtime_input_permit(private, **args(command_expires_at=101))
    assert permit.expires_at == 101
    assert not verify_runtime_input_permit(public, permit, now=100.5,
        **expected(command_expires_at=100.25))
    assert not verify_runtime_input_permit(public, permit, now=99.999, **expected())
    assert not verify_runtime_input_permit(public, permit, now=True, **expected())


@pytest.mark.parametrize("field", list(expected()))
def test_verifier_requires_every_expected_scope(field):
    parameter = inspect.signature(verify_runtime_input_permit).parameters[field]
    assert parameter.default is inspect.Parameter.empty


@pytest.mark.parametrize("patch", [
    {"signature": "x"}, {"signature": "x" * 10000}, {"signature": 1},
    {"schema_version": True}, {"issued_at": float("nan")},
    {"expires_at": 102.0001}, {"action": []}, {"nonce": None},
    {"authority_revision": "01"},
])
def test_invalid_wire_returns_false_with_fixed_error_on_parse(patch):
    private, public = generate_ed25519_keypair()
    wire = issue_runtime_input_permit(private, **args()).wire()
    wire.update(patch)
    assert not verify_runtime_input_permit(public, wire, now=101, **expected())
    from fleet_core.runtime_input_permit import RuntimeInputPermit
    with pytest.raises(RuntimeInputPermitError, match="invalid_runtime_input_permit"):
        RuntimeInputPermit.from_wire(wire)


def test_permit_is_immutable_and_invalid_key_never_creates_wire():
    private, _ = generate_ed25519_keypair()
    permit = issue_runtime_input_permit(private, **args())
    with pytest.raises(dataclasses.FrozenInstanceError):
        permit.action = "interrupt_native_turn"
    with pytest.raises(RuntimeInputPermitError):
        issue_runtime_input_permit(b"bad", **args())


def test_string_subclass_cannot_override_exact_scope_comparison():
    class ScopeString(str):
        def __ne__(self, _other):
            return False
    private, public = generate_ed25519_keypair()
    wire = issue_runtime_input_permit(private, **args()).wire()
    wire['machine_id'] = ScopeString('node_1')
    assert not verify_runtime_input_permit(public, wire, now=101, **expected(machine_id='node_2'))
