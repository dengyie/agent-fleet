"""Strict health facts and deterministic proposals; no I/O or authority grants.

Callers must first apply the original capability policies and independently
verify the exact account. A proposal never reserves capacity or changes an
existing session binding. Hub receipt time, rather than node time, owns age.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from agent_profiles import EXECUTABLE_AGENT_TYPES

MAX_CANDIDATES = 256
MAX_SLOTS = 1024
MAX_REVISION = 2**53 - 1
AUTH_STATES = frozenset({'ready', 'signed_out', 'expired', 'unknown'})
HEALTH_STATES = frozenset({'healthy', 'degraded', 'unhealthy', 'unknown'})
QUOTA_STATES = frozenset({'ok', 'warning', 'blocked', 'unknown'})
BASE_REASON_CODES = frozenset({'owner_forbidden', 'node_disabled', 'workspace_forbidden',
    'template_forbidden', 'offer_missing', 'platform_mismatch', 'software_mismatch',
    'capability_unavailable', 'revision_mismatch', 'input_unreachable', 'residency_forbidden',
    'offer_stale', 'node_unhealthy', 'policy_forbidden', 'capacity_exhausted',
    'resource_evidence_missing', 'memory_insufficient', 'disk_insufficient'})
REASON_CODES = BASE_REASON_CODES | frozenset({'engine_family_mismatch',
    'engine_manual_target_mismatch', 'engine_account_not_ready', 'engine_health_missing',
    'engine_account_mismatch', 'engine_health_boot_mismatch', 'engine_health_stale',
    'engine_auth_expired', 'engine_auth_unavailable', 'engine_unhealthy',
    'engine_quota_blocked', 'engine_quota_unknown', 'engine_capacity_exhausted'})
_ACCOUNT = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z')
_BOOT = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z')
_REVISION = re.compile(r'[1-9][0-9]{0,15}\Z')
_DIGEST = re.compile(r'[a-f0-9]{64}\Z')
_UTC = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z\Z')
_WIRE_FIELDS = frozenset({'schema_version', 'family', 'account_ref', 'observed_at', 'boot_id',
                        'auth_state', 'health_state', 'quota_state', 'active_slots', 'capacity'})


class EngineHealthError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _identity(value):
    # Preserve existing internal UTF-8 identifiers; wire account refs have a
    # separate, deliberately narrower opaque grammar.
    if (type(value) is not str or not 1 <= len(value) <= 256
            or any(unicodedata.category(c) in {'Cc', 'Cs'} for c in value)
            or len(value.encode('utf-8')) > 1024):
        raise EngineHealthError('invalid_engine_health_identity')


def _match(pattern, value):
    if type(value) is not str or pattern.fullmatch(value) is None:
        raise EngineHealthError('invalid_engine_health_value')


def _family(value):
    if type(value) is not str or value not in EXECUTABLE_AGENT_TYPES:
        raise EngineHealthError('invalid_engine_health_family')


def _integer(value, *, minimum=0, maximum=MAX_SLOTS):
    if type(value) is not int or not minimum <= value <= maximum:
        raise EngineHealthError('invalid_engine_health_integer')


def _time(value):
    if (type(value) not in (int, float) or not 0 <= value <= 253402300799
            or not math.isfinite(value)):
        raise EngineHealthError('invalid_engine_health_time')
    return float(value)


def _utc(value):
    if type(value) is not str or _UTC.fullmatch(value) is None:
        raise EngineHealthError('invalid_engine_health_utc')
    if int(value[11:13]) > 23:
        raise EngineHealthError('invalid_engine_health_utc')
    try:
        # Python 3.10 requires an explicit offset instead of the Z extension.
        datetime.fromisoformat(value[:-1] + '+00:00')  # noqa: FURB162
    except ValueError:
        raise EngineHealthError('invalid_engine_health_utc') from None


def _revision(value):
    if type(value) is not str or _REVISION.fullmatch(value) is None or int(value) > MAX_REVISION:
        raise EngineHealthError('invalid_engine_health_revision')


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('ascii')).hexdigest()


@dataclass(frozen=True, slots=True)
class EngineAccountBinding:
    """Independent account authority, never reconstructed from a node report."""
    owner_id: str
    node_id: str
    family: str
    account_ref: str
    revision: str
    binding_digest: str

    def __post_init__(self):
        _identity(self.owner_id)
        _identity(self.node_id)
        _family(self.family)
        _match(_ACCOUNT, self.account_ref)
        _revision(self.revision)
        _match(_DIGEST, self.binding_digest)


@dataclass(frozen=True, slots=True)
class EngineAccountHealthV1:
    family: str
    account_ref: str
    observed_at: str
    boot_id: str
    auth_state: str
    health_state: str
    quota_state: str
    active_slots: int
    capacity: int
    reset_at: str | None = None

    def __post_init__(self):
        _family(self.family)
        _match(_ACCOUNT, self.account_ref)
        _match(_BOOT, self.boot_id)
        _utc(self.observed_at)
        if self.reset_at is not None:
            _utc(self.reset_at)
        for value, allowed in ((self.auth_state, AUTH_STATES), (self.health_state, HEALTH_STATES),
                               (self.quota_state, QUOTA_STATES)):
            if type(value) is not str or value not in allowed:
                raise EngineHealthError('invalid_engine_health_state')
        _integer(self.active_slots)
        _integer(self.capacity)

    def payload(self):
        value = {'schema_version': 1, 'family': self.family, 'account_ref': self.account_ref,
            'observed_at': self.observed_at, 'boot_id': self.boot_id, 'auth_state': self.auth_state,
            'health_state': self.health_state, 'quota_state': self.quota_state,
            'active_slots': self.active_slots, 'capacity': self.capacity}
        if self.reset_at is not None:
            value['reset_at'] = self.reset_at
        return value

    @property
    def digest(self):
        return _digest(self.payload())


def parse_engine_account_health(raw):
    if (type(raw) is not dict or len(raw) not in (len(_WIRE_FIELDS), len(_WIRE_FIELDS) + 1)
            or not _WIRE_FIELDS <= set(raw)
            or set(raw) - _WIRE_FIELDS - {'reset_at'}):
        raise EngineHealthError('invalid_engine_health_fields')
    if type(raw['schema_version']) is not int or raw['schema_version'] != 1:
        raise EngineHealthError('invalid_engine_health_schema')
    if 'reset_at' in raw and raw['reset_at'] is None:
        raise EngineHealthError('invalid_engine_health_utc')
    return EngineAccountHealthV1(**{key: value for key, value in raw.items() if key != 'schema_version'})


@dataclass(frozen=True, slots=True)
class EngineHealthObservation:
    health: EngineAccountHealthV1
    revision: str
    received_s: float

    def __post_init__(self):
        if type(self.health) is not EngineAccountHealthV1:
            raise EngineHealthError('invalid_engine_health_observation')
        _revision(self.revision)
        object.__setattr__(self, 'received_s', _time(self.received_s))

    @property
    def digest(self):
        return _digest({'health': self.health.payload(), 'revision': self.revision,
                        'received_s': self.received_s})


@dataclass(frozen=True, slots=True)
class EngineHealthCandidate:
    """Trusted original-authority facts, never a node or HTTP request shape."""
    owner_id: str
    node_id: str
    family: str
    account_ref: str
    current_boot_id: str
    policy_priority: int
    held_slots: int
    capacity_limit: int
    account_ready: bool
    observation: EngineHealthObservation | None
    base_reason_code: str = ''

    def __post_init__(self):
        _identity(self.owner_id)
        _identity(self.node_id)
        _family(self.family)
        _match(_ACCOUNT, self.account_ref)
        _match(_BOOT, self.current_boot_id)
        _integer(self.policy_priority, minimum=-1000000, maximum=1000000)
        _integer(self.held_slots, maximum=MAX_REVISION)
        _integer(self.capacity_limit)
        if type(self.account_ready) is not bool:
            raise EngineHealthError('invalid_engine_health_candidate')
        if self.observation is not None and type(self.observation) is not EngineHealthObservation:
            raise EngineHealthError('invalid_engine_health_observation')
        if (type(self.base_reason_code) is not str
                or self.base_reason_code != '' and self.base_reason_code not in BASE_REASON_CODES):
            raise EngineHealthError('invalid_engine_health_reason')


@dataclass(frozen=True, slots=True)
class EngineHealthProposal:
    node_id: str
    account_ref: str
    family: str
    observation_revision: str
    observation_digest: str
    policy_priority: int
    held_slots: int
    capacity: int
    received_s: float
    quota_state: str
    unknown_quota_acknowledged: bool

    def __post_init__(self):
        _identity(self.node_id)
        _match(_ACCOUNT, self.account_ref)
        _family(self.family)
        _revision(self.observation_revision)
        _match(_DIGEST, self.observation_digest)
        _integer(self.policy_priority, minimum=-1000000, maximum=1000000)
        _integer(self.capacity, minimum=1)
        _integer(self.held_slots, maximum=self.capacity - 1)
        object.__setattr__(self, 'received_s', _time(self.received_s))
        if (type(self.quota_state) is not str or self.quota_state not in {'ok', 'warning', 'unknown'}
                or type(self.unknown_quota_acknowledged) is not bool
                or self.unknown_quota_acknowledged != (self.quota_state == 'unknown')):
            raise EngineHealthError('invalid_engine_health_proposal')


@dataclass(frozen=True, slots=True)
class EngineHealthExclusion:
    node_id: str | None
    account_ref: str | None
    reason_code: str

    def __post_init__(self):
        if self.node_id is None:
            if self.account_ref is not None or self.reason_code != 'owner_forbidden':
                raise EngineHealthError('invalid_engine_health_exclusion')
        else:
            _identity(self.node_id)
            if self.account_ref is not None:
                _match(_ACCOUNT, self.account_ref)
            elif self.reason_code not in BASE_REASON_CODES | {'engine_health_missing'}:
                raise EngineHealthError('invalid_engine_health_exclusion')
        if type(self.reason_code) is not str or self.reason_code not in REASON_CODES:
            raise EngineHealthError('invalid_engine_health_reason')


@dataclass(frozen=True, slots=True)
class EngineHealthExplanation:
    proposals: tuple[EngineHealthProposal, ...] = ()
    exclusions: tuple[EngineHealthExclusion, ...] = ()

    def __post_init__(self):
        if (type(self.proposals) is not tuple or type(self.exclusions) is not tuple
                or len(self.proposals) + len(self.exclusions) > MAX_CANDIDATES
                or any(type(item) is not EngineHealthProposal for item in self.proposals)
                or any(type(item) is not EngineHealthExclusion for item in self.exclusions)):
            raise EngineHealthError('invalid_engine_health_explanation')

    @property
    def selected(self):
        return self.proposals[0] if self.proposals else None


def _assess(owner_id, family, candidate, now, freshness_seconds, manual_target, acknowledged):
    if candidate.owner_id != owner_id:
        return 'owner_forbidden'
    if candidate.base_reason_code:
        return candidate.base_reason_code
    if candidate.family != family:
        return 'engine_family_mismatch'
    if manual_target is not None and (candidate.node_id, candidate.account_ref) != manual_target:
        return 'engine_manual_target_mismatch'
    if not candidate.account_ready:
        return 'engine_account_not_ready'
    observation = candidate.observation
    if observation is None:
        return 'engine_health_missing'
    health = observation.health
    if health.family != candidate.family:
        return 'engine_family_mismatch'
    if health.account_ref != candidate.account_ref:
        return 'engine_account_mismatch'
    if health.boot_id != candidate.current_boot_id:
        return 'engine_health_boot_mismatch'
    if not 0 <= now - observation.received_s <= freshness_seconds:
        return 'engine_health_stale'
    if health.auth_state != 'ready':
        return 'engine_auth_expired' if health.auth_state == 'expired' else 'engine_auth_unavailable'
    if health.health_state != 'healthy':
        return 'engine_unhealthy'
    if health.quota_state == 'blocked':
        return 'engine_quota_blocked'
    if health.quota_state == 'unknown' and not (manual_target is not None and acknowledged):
        return 'engine_quota_unknown'
    # No watermark proves that the latest remote active count already includes
    # original held/isolated reservations. Count both, including new unsent work.
    if candidate.held_slots + health.active_slots >= min(candidate.capacity_limit, health.capacity):
        return 'engine_capacity_exhausted'
    return None


def explain_engine_candidates(owner_id, family, candidates, *, now, freshness_seconds=120,
                              manual_target=None, acknowledge_unknown_quota=False):
    """Explain trusted original candidates; return proposals without side effects."""
    _identity(owner_id)
    _family(family)
    now = _time(now)
    freshness_seconds = _time(freshness_seconds)
    if not 0 < freshness_seconds <= 3600:
        raise EngineHealthError('invalid_engine_health_freshness')
    if type(candidates) is not tuple or len(candidates) > MAX_CANDIDATES:
        raise EngineHealthError('engine_health_candidate_limit')
    if type(acknowledge_unknown_quota) is not bool or acknowledge_unknown_quota and manual_target is None:
        raise EngineHealthError('invalid_engine_health_manual_selection')
    if manual_target is not None:
        if type(manual_target) is not tuple or len(manual_target) != 2:
            raise EngineHealthError('invalid_engine_health_manual_selection')
        _identity(manual_target[0])
        _match(_ACCOUNT, manual_target[1])
    seen = set()
    proposals, exclusions = [], []
    for candidate in candidates:
        if type(candidate) is not EngineHealthCandidate:
            raise EngineHealthError('invalid_engine_health_candidate')
        identity = (candidate.owner_id, candidate.node_id, candidate.family, candidate.account_ref)
        if identity in seen:
            raise EngineHealthError('duplicate_engine_health_candidate')
        seen.add(identity)
        reason = _assess(owner_id, family, candidate, now, freshness_seconds,
                         manual_target, acknowledge_unknown_quota)
        if reason:
            visible = candidate.owner_id == owner_id
            exclusions.append(EngineHealthExclusion(candidate.node_id if visible else None,
                candidate.account_ref if visible else None, reason))
            continue
        observation = candidate.observation
        health = observation.health
        proposals.append(EngineHealthProposal(candidate.node_id, candidate.account_ref, candidate.family,
            observation.revision, observation.digest, candidate.policy_priority, candidate.held_slots,
            min(candidate.capacity_limit, health.capacity), observation.received_s, health.quota_state,
            health.quota_state == 'unknown'))
    quota_order = {'ok': 0, 'warning': 1, 'unknown': 2}
    proposals.sort(key=lambda item: (item.policy_priority, quota_order[item.quota_state],
        Fraction(item.held_slots, item.capacity), -item.received_s, item.node_id, item.account_ref))
    exclusions.sort(key=lambda item: (item.node_id or '', item.account_ref or '', item.reason_code))
    return EngineHealthExplanation(tuple(proposals), tuple(exclusions))
