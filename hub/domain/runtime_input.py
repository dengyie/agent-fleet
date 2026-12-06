"""Strict opaque values for Hub runtime-input persistence.

These values express source-authorized facts, not authority granted by a
browser, a family name, a native acknowledgement, or a transcript timestamp.
The service still owns current source policy and protocol-version eligibility.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
import unicodedata

from fleet_core.prompt_queue import canonical_bytes
from fleet_core.runtime_input import RuntimeInputCapability, RuntimeInputError


FRESHNESS_S = 30
BODY_RETENTION_S = 7 * 86400
GLOBAL_CAPACITY = 10000
RATE_LIMIT = 60
RATE_WINDOW_S = 60
MAX_OBSERVATIONS = 32
OPERATIONS = {'steer': 'steer_native_turn', 'interrupt': 'interrupt_native_turn'}
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,255}\Z')
_BOOT = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')
_GENERATION = re.compile(r'rig_[a-f0-9]{64}\Z')
_HEX = re.compile(r'[a-f0-9]{64}\Z')
_REQUEST = re.compile(r'ri_[a-f0-9]{32}\Z')
_REASON = re.compile(r'[a-z][a-z0-9_]{0,127}\Z')


def identifier(value, *, empty=False):
    return type(value) is str and ((empty and value == '') or _ID.fullmatch(value) is not None)


def digest(value, *, empty=False):
    return type(value) is str and ((empty and value == '') or _HEX.fullmatch(value) is not None)


def generation(value, *, empty=False):
    return type(value) is str and ((empty and value == '') or _GENERATION.fullmatch(value) is not None)


def validate_token(value):
    if (type(value) is not str or not 1 <= len(value) <= 128
            or value != value.strip()
            or any(unicodedata.category(c) in {'Cc', 'Cs'} for c in value)):
        raise RuntimeInputError('invalid_runtime_input_token')
    return value


def validate_request_id(value):
    if type(value) is not str or _REQUEST.fullmatch(value) is None:
        raise RuntimeInputError('invalid_runtime_input_operation')
    return value


def token_digest(value):
    return hashlib.sha256(validate_token(value).encode('utf-8')).hexdigest()


def canonical_digest(value):
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def _capabilities(value):
    return (type(value) is tuple and len(value) <= 2
            and all(type(x) is str and x in OPERATIONS for x in value)
            and len(set(value)) == len(value))


def _actor(value):
    return (type(value) is str and 1 <= len(value) <= 256
            and value == value.strip()
            and not any(unicodedata.category(c) in {'Cc', 'Cs'} for c in value))


@dataclass(frozen=True, repr=False)
class RuntimeInputScope:
    actor: str
    session_id: str
    machine_id: str
    attempt_id: str
    can_read: bool
    can_control: bool
    runtime_generation: str
    target_digest: str
    reason_code: str = ''
    capabilities: tuple[str, ...] = ()
    account_digest: str = ''
    workspace_digest: str = ''

    def __post_init__(self):
        if (not _actor(self.actor) or not identifier(self.session_id)
                or not identifier(self.machine_id, empty=True)
                or not identifier(self.attempt_id, empty=True)
                or type(self.can_read) is not bool or type(self.can_control) is not bool
                or not generation(self.runtime_generation, empty=True)
                or not digest(self.target_digest, empty=True)
                or not digest(self.account_digest, empty=True)
                or not digest(self.workspace_digest, empty=True)
                or not _capabilities(self.capabilities)
                or type(self.reason_code) is not str
                or (self.reason_code != '' and _REASON.fullmatch(self.reason_code) is None)):
            raise RuntimeInputError('invalid_runtime_input_scope')


@dataclass(frozen=True, repr=False)
class RuntimeObservation:
    machine_id: str
    session_id: str
    attempt_id: str
    node_boot_id: str
    sequence: int
    runtime_generation: str
    target_digest: str
    account_digest: str
    workspace_digest: str
    capabilities: tuple[str, ...]
    runtime_protocol: str
    protocol_version: str

    def __post_init__(self):
        if (any(not identifier(value) for value in
                (self.machine_id, self.session_id, self.attempt_id))
                or type(self.node_boot_id) is not str
                or _BOOT.fullmatch(self.node_boot_id) is None
                or type(self.sequence) is not int or not 1 <= self.sequence < 2**63
                or any(not digest(value) for value in
                       (self.target_digest, self.account_digest, self.workspace_digest))
                or not _capabilities(self.capabilities)):
            raise RuntimeInputError('invalid_runtime_input_observation')
        try:
            RuntimeInputCapability('steer' in self.capabilities, 'interrupt' in self.capabilities,
                self.runtime_protocol, self.protocol_version, self.runtime_generation)
        except RuntimeInputError:
            raise RuntimeInputError('invalid_runtime_input_observation') from None


@dataclass(frozen=True, repr=False)
class RuntimeCompletionEvidence:
    request_id: str
    command_id: str
    machine_id: str
    session_id: str
    runtime_generation: str
    target_digest: str
    foreground_ended: bool
    writer_released: bool
    children_released: bool
    proof_digest: str

    def __post_init__(self):
        if (type(self.request_id) is not str or _REQUEST.fullmatch(self.request_id) is None
                or any(not identifier(value) for value in
                       (self.command_id, self.machine_id, self.session_id))
                or not generation(self.runtime_generation)
                or not digest(self.target_digest) or not digest(self.proof_digest)
                or any(type(value) is not bool for value in
                       (self.foreground_ended, self.writer_released, self.children_released))):
            raise RuntimeInputError('invalid_runtime_input_evidence')

    @property
    def releases_writer(self):
        return self.foreground_ended and self.writer_released and self.children_released
