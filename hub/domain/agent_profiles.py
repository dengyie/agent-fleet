"""Strict native launch preferences; none of these values grants execution."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import re
from collections.abc import Mapping

from agent_profiles import EXECUTABLE_AGENT_TYPES
from hub.domain.task import MACHINE_RE, PROJECT_RE


_PROFILE_ID = re.compile(r"ap_[a-f0-9]{32}\Z")
_PROJECT_ID = re.compile(r"rproj_[a-f0-9]{64}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_ACCOUNT_ID = re.compile(r"pa_[a-f0-9]{32}\Z")
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._~-]{0,127}\Z")
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z\Z")
_PAYLOAD_FIELDS = frozenset(("display_name", "registered_project_id", "registered_project_revision", "family",
                             "provider_account_id", "provider_account_revision", "model_profile_id", "enabled"))
_PROFILE_FIELDS = frozenset(("profile_id", "owner_id", "revision", "display_name", "machine_id",
    "registered_project_id", "registered_project_owner_id", "registered_project_revision",
    "registered_project_name", "family", "provider_account_id", "provider_account_revision",
    "model_profile_id", "enabled", "created_at", "updated_at"))
SNAPSHOT_FIELDS = frozenset(("schema_version", "execution_mode", "owner_id", "profile_id", "profile_revision",
    "machine_id", "registered_project_id", "registered_project_owner_id", "registered_project_revision",
    "registered_project_name", "family", "provider_account_id", "provider_account_revision",
    "model_profile_id", "created_at"))
MAX_PROFILE_REVISION = 2**53 - 1


class ProfileError(ValueError):
    def __init__(self, code: str, status: int = 400):
        self.code, self.status = code, status
        super().__init__(code)


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _text(value, maximum):
    return (isinstance(value, str) and 1 <= len(value) <= maximum
            and not any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in value))


def validate_actor(actor: str) -> str:
    if not _text(actor, 320) or not actor.strip():
        raise ProfileError("invalid_profile_owner")
    return actor


def validate_profile_id(value: str) -> str:
    if not _matches(_PROFILE_ID, value):
        raise ProfileError("invalid_profile_id")
    return value


def validate_revision(value: int) -> int:
    if type(value) is not int or not 1 <= value <= MAX_PROFILE_REVISION:
        raise ProfileError("invalid_profile_revision")
    return value


def validate_token(value: str) -> str:
    # Every accepted token must survive a single URL segment for read-only
    # receipt recovery, including normal browser path normalization.
    if not _matches(_TOKEN, value):
        raise ProfileError("invalid_profile_token")
    return value


def validate_timestamp(value: str) -> str:
    if not _matches(_STAMP, value):
        raise ProfileError("invalid_profile_timestamp")
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ProfileError("invalid_profile_timestamp") from None
    return value


def canonical_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class NativeProjectRegistration:
    project_id: str
    owner_id: str
    revision: str
    machine_id: str
    project_name: str

    def __post_init__(self):
        validate_actor(self.owner_id)
        if (not _matches(_PROJECT_ID, self.project_id) or not _matches(_DIGEST, self.revision)
                or not _matches(MACHINE_RE, self.machine_id) or not _matches(PROJECT_RE, self.project_name)):
            raise ProfileError("invalid_registration")


@dataclass(frozen=True)
class ProfileDefinition:
    display_name: str
    registration: NativeProjectRegistration
    family: str
    provider_account_id: str | None = None
    provider_account_revision: int | None = None
    model_profile_id: str | None = None
    enabled: bool = True

    def __post_init__(self):
        if not _text(self.display_name, 80) or self.display_name != self.display_name.strip():
            raise ProfileError("invalid_profile_name")
        if not isinstance(self.registration, NativeProjectRegistration) or type(self.enabled) is not bool:
            raise ProfileError("invalid_profile")
        if not isinstance(self.family, str) or self.family not in EXECUTABLE_AGENT_TYPES:
            raise ProfileError("invalid_profile_family")
        if self.model_profile_id is not None and not _matches(_MODEL_ID, self.model_profile_id):
            raise ProfileError("invalid_profile_model")
        if self.family == "agy":
            if (not _matches(_ACCOUNT_ID, self.provider_account_id)
                    or type(self.provider_account_revision) is not int
                    or not 1 <= self.provider_account_revision <= MAX_PROFILE_REVISION):
                raise ProfileError("invalid_profile_account")
        elif self.provider_account_id is not None or self.provider_account_revision is not None:
            raise ProfileError("invalid_profile_account")

    def to_dict(self):
        registration = self.registration
        return {"display_name": self.display_name, "machine_id": registration.machine_id,
                "registered_project_id": registration.project_id, "registered_project_owner_id": registration.owner_id,
                "registered_project_revision": registration.revision, "registered_project_name": registration.project_name,
                "family": self.family, "provider_account_id": self.provider_account_id,
                "provider_account_revision": self.provider_account_revision,
                "model_profile_id": self.model_profile_id, "enabled": self.enabled}


@dataclass(frozen=True)
class AgentProfile:
    profile_id: str
    owner_id: str
    revision: int
    definition: ProfileDefinition
    created_at: str
    updated_at: str

    def __post_init__(self):
        validate_profile_id(self.profile_id)
        validate_actor(self.owner_id)
        validate_revision(self.revision)
        validate_timestamp(self.created_at)
        validate_timestamp(self.updated_at)
        if not isinstance(self.definition, ProfileDefinition):
            raise ProfileError("invalid_profile")
        if self.definition.registration.owner_id != self.owner_id:
            raise ProfileError("registered_project_not_found", 404)

    def to_dict(self):
        return {"profile_id": self.profile_id, "owner_id": self.owner_id, "revision": self.revision,
                **self.definition.to_dict(), "created_at": self.created_at, "updated_at": self.updated_at}


@dataclass(frozen=True)
class ProfileLaunch:
    profile_id: str
    expected_profile_revision: int
    instruction: str
    client_token: str
    model_profile_id: str | None = None

    def __post_init__(self):
        validate_profile_id(self.profile_id)
        validate_revision(self.expected_profile_revision)
        validate_token(self.client_token)
        if (not isinstance(self.instruction, str) or not 1 <= len(self.instruction) <= 2000
                or not self.instruction.strip() or "\x00" in self.instruction
                or any(0xD800 <= ord(char) <= 0xDFFF for char in self.instruction)):
            raise ProfileError("invalid_profile_instruction")
        if self.model_profile_id is not None:
            raise ProfileError("profile_model_unsupported", 409)


def profile_definition(actor: str, payload: Mapping[str, object],
                       registration: NativeProjectRegistration) -> ProfileDefinition:
    validate_actor(actor)
    required = {"display_name", "registered_project_id", "registered_project_revision", "family"}
    if not isinstance(payload, Mapping) or set(payload) - _PAYLOAD_FIELDS or not required <= set(payload):
        raise ProfileError("invalid_profile")
    if not isinstance(registration, NativeProjectRegistration):
        raise ProfileError("invalid_registration")
    if registration.owner_id != actor or payload["registered_project_id"] != registration.project_id:
        raise ProfileError("registered_project_not_found", 404)
    if payload["registered_project_revision"] != registration.revision:
        raise ProfileError("registered_project_revision_conflict", 409)
    name = payload["display_name"]
    if (not isinstance(name, str) or len(name) > 256 or not _text(name.strip(), 80)
            or any(ord(char) < 32 or ord(char) == 127 for char in name)):
        raise ProfileError("invalid_profile_name")
    return ProfileDefinition(name.strip(), registration, payload["family"],
        payload.get("provider_account_id"), payload.get("provider_account_revision"),
        payload.get("model_profile_id"), payload.get("enabled", True))


def profile_launch(profile_id: str, payload: Mapping[str, object]) -> ProfileLaunch:
    fields = {"expected_profile_revision", "instruction", "client_token"}
    if not isinstance(payload, Mapping) or set(payload) - fields - {"model_profile_id"} or not fields <= set(payload):
        raise ProfileError("invalid_profile_launch")
    return ProfileLaunch(profile_id, payload["expected_profile_revision"], payload["instruction"],
                         payload["client_token"], payload.get("model_profile_id"))


def profile_from_dict(value: Mapping[str, object]) -> AgentProfile:
    if not isinstance(value, Mapping) or set(value) != _PROFILE_FIELDS:
        raise ProfileError("invalid_profile")
    registration = NativeProjectRegistration(value["registered_project_id"], value["registered_project_owner_id"],
        value["registered_project_revision"], value["machine_id"], value["registered_project_name"])
    definition = ProfileDefinition(value["display_name"], registration, value["family"], value["provider_account_id"],
        value["provider_account_revision"], value["model_profile_id"], value["enabled"])
    return AgentProfile(value["profile_id"], value["owner_id"], value["revision"], definition,
                        value["created_at"], value["updated_at"])


def frozen_snapshot(profile: AgentProfile, created_at: str) -> dict:
    validate_timestamp(created_at)
    if profile.definition.model_profile_id is not None:
        raise ProfileError("profile_model_unsupported", 409)
    result = {"schema_version": 1, "execution_mode": "native_only", "owner_id": profile.owner_id,
              "profile_id": profile.profile_id, "profile_revision": profile.revision,
              **{key: value for key, value in profile.definition.to_dict().items()
                 if key not in {"display_name", "enabled"}}, "created_at": created_at}
    return validate_snapshot(result)


def validate_snapshot(value) -> dict:
    if (not isinstance(value, Mapping) or set(value) != SNAPSHOT_FIELDS
            or type(value["schema_version"]) is not int or value["schema_version"] != 1
            or value["execution_mode"] != "native_only" or value["model_profile_id"] is not None):
        raise ProfileError("invalid_profile_snapshot")
    registration = NativeProjectRegistration(value["registered_project_id"], value["registered_project_owner_id"],
        value["registered_project_revision"], value["machine_id"], value["registered_project_name"])
    # Reuse all reference/account invariants without persisting mutable display data.
    definition = ProfileDefinition("snapshot", registration, value["family"], value["provider_account_id"],
                                   value["provider_account_revision"])
    AgentProfile(value["profile_id"], value["owner_id"], value["profile_revision"], definition,
                 value["created_at"], value["created_at"])
    return dict(value)
