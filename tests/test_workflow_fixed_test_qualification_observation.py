"""Failure-first tests for the caller-owned qualification observation boundary.

This is an immutable read contract only. It must not create qualification
authority, infer facts from health/slot DTOs, or enable fixed-test execution.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from fleet_core.workflow.qualification_observation import (
    QualificationObservation,
    QualificationObservationBinding,
    QualificationObservationError,
    QualificationObservationReader,
)

OWNER = "owner-a"
WORKSPACE = "workspace-a"
NODE = "node-a"
BOOT = "boot-a"
RESOURCE = "a" * 64
PROFILE = "b" * 64
RUNTIME = "c" * 64
LAUNCHER = "d" * 64
NAMESPACE = "e" * 64
CREDENTIAL = "f" * 64
SOURCE = "source-a"


def binding(**changes):
    value = {
        "owner_id": OWNER,
        "workspace_id": WORKSPACE,
        "node_id": NODE,
        "node_boot_id": BOOT,
        "physical_resource_key": RESOURCE,
        "profile_digest": PROFILE,
        "runtime_digest": RUNTIME,
        "launcher_digest": LAUNCHER,
        "namespace_digest": NAMESPACE,
        "credential_fingerprint": CREDENTIAL,
        "source_alias": SOURCE,
        "now": 100.0,
    }
    value.update(changes)
    return QualificationObservationBinding(**value)


def observation(**changes):
    value = {
        "owner_id": OWNER,
        "workspace_id": WORKSPACE,
        "node_id": NODE,
        "node_boot_id": BOOT,
        "physical_resource_key": RESOURCE,
        "profile_digest": PROFILE,
        "runtime_digest": RUNTIME,
        "launcher_digest": LAUNCHER,
        "namespace_digest": NAMESPACE,
        "credential_fingerprint": CREDENTIAL,
        "source_alias": SOURCE,
        "qualified_at": 10.0,
        "valid_until": 200.0,
        "revoked": False,
    }
    value.update(changes)
    return QualificationObservation(**value)


class Source:
    def __init__(self, value):
        self.value = value
        self.calls = 0

    def read_qualification_observation_readonly(self, requested):
        self.calls += 1
        return self.value


def test_missing_source_fails_closed_without_io():
    reader = QualificationObservationReader(source=None, enabled=True)
    with pytest.raises(QualificationObservationError, match="qualification_source_unavailable"):
        reader.read(binding())


def test_disabled_reader_does_not_enter_source():
    source = Source(observation())
    reader = QualificationObservationReader(source=source, enabled=False)
    with pytest.raises(QualificationObservationError, match="qualification_reader_disabled"):
        reader.read(binding())
    assert source.calls == 0


@pytest.mark.parametrize("field", [
    "owner_id", "workspace_id", "node_id", "node_boot_id", "physical_resource_key",
    "profile_digest", "runtime_digest", "launcher_digest", "namespace_digest",
    "credential_fingerprint", "source_alias",
])
def test_binding_drift_fails_closed(field):
    source = Source(observation())
    reader = QualificationObservationReader(source=source, enabled=True)
    changes = {field: "other" if field.endswith("_id") or field == "source_alias" else "0" * 64}
    with pytest.raises(QualificationObservationError, match="qualification_observation_unavailable"):
        reader.read(binding(**changes))
    assert source.calls == 1


@pytest.mark.parametrize("changes", [
    {"revoked": True},
    {"qualified_at": 100.001},
    {"valid_until": 100.0},
    {"valid_until": 99.0},
])
def test_revoked_or_expired_observation_fails_closed(changes):
    source = Source(observation(**changes))
    reader = QualificationObservationReader(source=source, enabled=True)
    with pytest.raises(QualificationObservationError, match="qualification_observation_unavailable"):
        reader.read(binding())


def test_copied_observation_is_not_authority():
    source_value = observation()
    source = Source(source_value)
    reader = QualificationObservationReader(source=source, enabled=True)
    copied = replace(source_value)
    with pytest.raises(QualificationObservationError, match="qualification_observation_identity_conflict"):
        reader.read(binding(), expected=copied)
    assert reader.read(binding(), expected=source_value) is source_value


def test_same_writer_revalidation_requires_original_source_identity():
    first = observation()
    source = Source(first)
    reader = QualificationObservationReader(source=source, enabled=True)
    retained = reader.read(binding())
    source.value = replace(first)
    with pytest.raises(QualificationObservationError, match="qualification_observation_identity_conflict"):
        reader.revalidate(binding(), retained)


def test_health_or_slot_dto_cannot_be_observation():
    class HealthLike:
        owner_id = OWNER
        workspace_id = WORKSPACE
        node_id = NODE

    source = Source(HealthLike())
    reader = QualificationObservationReader(source=source, enabled=True)
    with pytest.raises(QualificationObservationError, match="qualification_observation_invalid"):
        reader.read(binding())


def test_observation_is_immutable_and_never_execution_authority():
    value = observation()
    assert value.execution_authorized is False
    with pytest.raises((AttributeError, TypeError)):
        value.node_id = "other"


def test_qualification_starts_at_qualified_at_like_original_admission():
    value = observation(qualified_at=100.0)
    reader = QualificationObservationReader(Source(value), enabled=True)
    assert reader.read(binding(now=100.0)) is value


@pytest.mark.parametrize("field", ["now", "qualified_at", "valid_until"])
def test_unbounded_integer_timestamp_raises_domain_error(field):
    with pytest.raises(QualificationObservationError, match="qualification_time_invalid"):
        if field == "now":
            binding(now=10**1000)
        else:
            observation(**{field: 10**1000})


@pytest.mark.parametrize("change", ["revoke", "expire", "copy", "exception"])
def test_revalidation_rereads_source_after_retention(change):
    original = observation()
    source = Source(original)
    reader = QualificationObservationReader(source, enabled=True)
    retained = reader.read(binding())
    assert retained is original and retained.execution_authorized is False
    if change == "revoke":
        source.value = replace(original, revoked=True)
        error = "qualification_observation_unavailable"
    elif change == "expire":
        source.value = replace(original, valid_until=100.0)
        error = "qualification_observation_unavailable"
    elif change == "copy":
        source.value = replace(original)
        error = "qualification_observation_identity_conflict"
    else:
        def unavailable(_requested):
            source.calls += 1
            raise RuntimeError("source unavailable")
        source.read_qualification_observation_readonly = unavailable
        error = "qualification_source_unavailable"
    with pytest.raises(QualificationObservationError, match=error):
        reader.revalidate(binding(), retained)
    assert source.calls == 2


def test_forged_binding_missing_time_fails_with_domain_error():
    requested = binding()
    object.__delattr__(requested, "now")
    source = Source(observation())
    reader = QualificationObservationReader(source, enabled=True)
    with pytest.raises(QualificationObservationError, match="qualification_binding_invalid"):
        reader.read(requested)
    assert source.calls == 0
