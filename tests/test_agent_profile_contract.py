"""Native profile input is preference data, never an execution grant."""
from dataclasses import FrozenInstanceError

import pytest

from hub.domain.agent_profiles import (
    AgentProfile, NativeProjectRegistration, ProfileDefinition, ProfileError,
    canonical_json, frozen_snapshot, profile_definition, profile_from_dict,
    profile_launch,
)


OWNER = "owner@example.test"
PROFILE = "ap_" + "a" * 32
PROJECT = "rproj_" + "b" * 64
REVISION = "c" * 64
STAMP = "2026-12-02T01:02:03.000000Z"


@pytest.fixture
def registration():
    return NativeProjectRegistration(PROJECT, OWNER, REVISION, "mac-local", "agent-fleet")


def payload(**extra):
    return {"display_name": "Code review", "registered_project_id": PROJECT,
            "registered_project_revision": REVISION, "family": "codex", **extra}


def test_definition_uses_only_server_registration_names(registration):
    definition = profile_definition(OWNER, payload(), registration)
    assert definition.registration is registration
    assert definition.registration.machine_id == "mac-local"
    assert definition.registration.project_name == "agent-fleet"
    assert definition.enabled is True
    assert definition.provider_account_id is None
    with pytest.raises(FrozenInstanceError):
        definition.family = "agy"


@pytest.mark.parametrize("extra", [
    {"machine_id": "other"}, {"registered_project_name": "/private/repo"},
    {"command": "sh"}, {"env": {}}, {"owner_id": "other"},
    {"endpoint": "https://provider.invalid"}, {"capabilities": {"execute": True}},
])
def test_definition_rejects_authority_overrides(registration, extra):
    with pytest.raises(ProfileError, match="invalid_profile"):
        profile_definition(OWNER, payload(**extra), registration)


@pytest.mark.parametrize("name", ["", " ", "x" * 81, "bad\nname", "bad\x00name", "bad\x7fname", "bad\ud800name"])
def test_definition_rejects_invalid_display_name(registration, name):
    with pytest.raises(ProfileError, match="invalid_profile_name"):
        profile_definition(OWNER, payload(display_name=name), registration)


def test_display_name_limits_apply_after_safe_whitespace_trim(registration):
    assert profile_definition(OWNER, payload(display_name="  " + "x" * 80 + "  "), registration).display_name == "x" * 80


@pytest.mark.parametrize("value", [0, 1, None, "true"])
def test_enabled_requires_exact_boolean(registration, value):
    with pytest.raises(ProfileError, match="invalid_profile"):
        profile_definition(OWNER, payload(enabled=value), registration)


def test_registration_is_owner_and_revision_scoped(registration):
    with pytest.raises(ProfileError) as failure:
        profile_definition("other", payload(), registration)
    assert (failure.value.code, failure.value.status) == ("registered_project_not_found", 404)
    with pytest.raises(ProfileError, match="registered_project_revision_conflict"):
        profile_definition(OWNER, payload(registered_project_revision="d" * 64), registration)
    with pytest.raises(ProfileError, match="registered_project_not_found"):
        profile_definition(OWNER, payload(registered_project_id="rproj_" + "d" * 64), registration)


@pytest.mark.parametrize("machine,project", [("/tmp/mac", "p"), ("m", "../p"), ("", "p"), ("m", "p" * 65)])
def test_registered_machine_and_project_are_names_only(machine, project):
    with pytest.raises(ProfileError, match="invalid_registration"):
        NativeProjectRegistration(PROJECT, OWNER, REVISION, machine, project)


@pytest.mark.parametrize("family", ["generic", "shell", "claude", None, []])
def test_only_canonical_executable_families(registration, family):
    with pytest.raises(ProfileError, match="invalid_profile_family"):
        profile_definition(OWNER, payload(family=family), registration)


@pytest.mark.parametrize("extra", [
    {"family": "agy"},
    {"family": "agy", "provider_account_id": "pa_" + "d" * 32},
    {"family": "agy", "provider_account_revision": 1},
    {"family": "agy", "provider_account_id": "pa_" + "d" * 32, "provider_account_revision": True},
    {"family": "codex", "provider_account_id": "pa_" + "d" * 32, "provider_account_revision": 1},
])
def test_explicit_exact_agy_account_pair_required(registration, extra):
    with pytest.raises(ProfileError, match="invalid_profile_account"):
        profile_definition(OWNER, payload(**extra), registration)


def test_agy_binding_and_public_profile_roundtrip(registration):
    definition = profile_definition(OWNER, payload(family="agy", provider_account_id="pa_" + "d" * 32,
                                                 provider_account_revision=7), registration)
    profile = AgentProfile(PROFILE, OWNER, 2, definition, STAMP, STAMP)
    public = profile.to_dict()
    assert public["provider_account_revision"] == 7
    assert public["registered_project_owner_id"] == OWNER
    assert profile_from_dict(public) == profile
    public["command"] = "sh"
    with pytest.raises(ProfileError, match="invalid_profile"):
        profile_from_dict(public)


@pytest.mark.parametrize("revision", [True, False, 0, -1, 1.0, "1", 2**53, 2**53 + 1, None])
def test_launch_revision_requires_exact_bounded_integer(revision):
    with pytest.raises(ProfileError, match="invalid_profile_revision"):
        profile_launch(PROFILE, {"expected_profile_revision": revision,
                                 "instruction": "inspect", "client_token": "launch-1"})


def test_profile_and_account_revision_fit_exact_javascript_integer(registration):
    assert profile_launch(PROFILE, {'expected_profile_revision': 2**53 - 1,
        'instruction': 'inspect', 'client_token': 'largest'}).expected_profile_revision == 2**53 - 1
    with pytest.raises(ProfileError, match='invalid_profile_account'):
        profile_definition(OWNER, payload(family='agy', provider_account_id='pa_' + 'd' * 32,
            provider_account_revision=2**53), registration)


@pytest.mark.parametrize("token", [None, "", "x" * 129, "line\nend", "bad\x00", "bad\ud800", True,
    "request/123", "/leading", "back\\slash", "space token", "percent%2Ftoken", ".", "..", "中文"])
def test_launch_token_is_bounded_and_no_control(token):
    with pytest.raises(ProfileError, match="invalid_profile_token"):
        profile_launch(PROFILE, {"expected_profile_revision": 1,
                                 "instruction": "inspect", "client_token": token})


@pytest.mark.parametrize("instruction", ["", "  ", "x" * 2001, None, 3, "bad\ud800"])
def test_launch_instruction_is_strictly_bounded(instruction):
    with pytest.raises(ProfileError, match="invalid_profile_instruction"):
        profile_launch(PROFILE, {"expected_profile_revision": 1,
                                 "instruction": instruction, "client_token": "launch-1"})


def test_launch_rejects_model_override_and_unknown_fields():
    body = {"expected_profile_revision": 1, "instruction": "inspect", "client_token": "launch-1"}
    with pytest.raises(ProfileError) as failure:
        profile_launch(PROFILE, {**body, "model_profile_id": "mp_future"})
    assert (failure.value.code, failure.value.status) == ("profile_model_unsupported", 409)
    with pytest.raises(ProfileError, match="invalid_profile_launch"):
        profile_launch(PROFILE, {**body, "provider_account_id": "pa_" + "d" * 32})


def test_snapshot_is_native_only_selected_data(registration):
    profile = AgentProfile(PROFILE, OWNER, 1, profile_definition(OWNER, payload(), registration), STAMP, STAMP)
    snapshot = frozen_snapshot(profile, STAMP)
    assert snapshot["execution_mode"] == "native_only"
    assert snapshot["schema_version"] == 1
    assert snapshot["model_profile_id"] is None
    assert snapshot["registered_project_revision"] == REVISION
    assert snapshot["profile_revision"] == 1
    assert not ({"display_name", "instruction", "path", "command", "env", "authorization_url", "capabilities"} & snapshot.keys())
    future = AgentProfile(PROFILE, OWNER, 2,
                          profile_definition(OWNER, payload(model_profile_id="mp_future"), registration), STAMP, STAMP)
    with pytest.raises(ProfileError, match="profile_model_unsupported"):
        frozen_snapshot(future, STAMP)


def test_canonical_utf8_json_rejects_nonfinite_values():
    assert canonical_json({"乙": 2, "a": 1}) == '{"a":1,"乙":2}'
    with pytest.raises((ValueError, ProfileError)):
        canonical_json({"value": float("nan")})
