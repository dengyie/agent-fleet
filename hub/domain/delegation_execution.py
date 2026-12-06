"""Pure original-attempt evidence and budget-settlement decisions.

Construction authenticates nobody. Original-store readers must supply these
snapshots after original credential, retained attempt and concrete adapter
verification. This module parses no node capability, executes no adapter,
issues no permit, changes no Task state and applies no database ledger delta.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from fleet_core.delegation import (
    DelegationBudget,
    DelegationError,
    exact_integer,
    opaque_reference,
    principal_reference,
)
from fleet_core.workflow.identity import canonical_digest

ZERO_USAGE = DelegationBudget(0, 0, 0)
_DIMENSIONS = ('max_tokens', 'max_model_requests', 'max_active_seconds')
_DIGEST = re.compile(r'[a-f0-9]{64}\Z')
_MACHINE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
_HOLD_REASONS = frozenset({
    'delegation_execution_evidence_unknown', 'delegation_execution_termination_unknown',
    'delegation_provider_termination_unknown', 'delegation_execution_usage_unknown',
    'delegation_descendants_unsettled', 'delegation_execution_evidence_conflict',
    'delegation_usage_exceeds_reservation',
})


def _reference(value, code):
    try:
        opaque_reference(value)
    except DelegationError:
        raise DelegationError(code) from None


def _digest(value, code):
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise DelegationError(code)


def _fields(value, kind, fields, code):
    """Read exact internal snapshots without trusting past construction."""
    if type(value) is not kind:
        raise DelegationError(code)
    try:
        return tuple(getattr(value, field) for field in fields)
    except AttributeError:
        raise DelegationError(code) from None


def _budget(value, *, positive_time=False, code='invalid_delegation_execution_budget'):
    values = _fields(value, DelegationBudget, _DIMENSIONS, code)
    for item in values:
        exact_integer(item, code=code)
    if positive_time and values[2] == 0:
        raise DelegationError(code)
    return values


def _binding(value):
    code = 'invalid_delegation_execution_binding'
    references = ('operation_ref', 'workspace_id', 'parent_task_ref', 'source_attempt_ref',
        'child_task_ref', 'attempt_ref', 'adapter_ref')
    values = _fields(value, ExecutionBinding,
        (*references, 'owner_id', 'machine_id', 'adapter_revision', 'implementation_digest'), code)
    for reference in values[:len(references)]:
        _reference(reference, code)
    owner, machine, revision, digest = values[len(references):]
    principal_reference(owner)
    if type(machine) is not str or _MACHINE.fullmatch(machine) is None:
        raise DelegationError(code)
    exact_integer(revision, minimum=1, code=code)
    _digest(digest, code)


def _evidence(value):
    code = 'invalid_delegation_execution_evidence'
    binding, reference, tokens, requests, milliseconds, local, provider = _fields(value, ExecutionEvidence,
        ('binding', 'evidence_ref', 'tokens', 'physical_requests', 'active_milliseconds',
         'local_state', 'provider_state'), code)
    _binding(binding)
    _reference(reference, code)
    for count in (tokens, requests, milliseconds):
        if count is not None:
            exact_integer(count, code=code)
    if (type(local) is not str or local not in {'not_started', 'stopped', 'unknown'}
            or type(provider) is not str or provider not in {'none_started', 'terminal', 'unknown'}):
        raise DelegationError(code)
    if provider == 'none_started' and (tokens, requests) != (0, 0):
        raise DelegationError(code)
    if local == 'not_started' and (provider != 'none_started' or milliseconds != 0):
        raise DelegationError(code)
    if requests == 0 and (tokens not in (None, 0) or provider == 'terminal'):
        raise DelegationError(code)


def _settlement(value):
    code = 'invalid_delegation_execution_settlement'
    binding, reserved, spent, released, reference, digest = _fields(value, ExecutionSettlement,
        ('binding', 'reserved', 'spent', 'released', 'evidence_ref', 'evidence_digest'), code)
    _binding(binding)
    held_values = _budget(reserved, positive_time=True, code=code)
    spent_values, released_values = _budget(spent, code=code), _budget(released, code=code)
    if any(used + unused != held for used, unused, held in zip(spent_values, released_values, held_values)):
        raise DelegationError(code)
    _reference(reference, code)
    _digest(digest, code)


def _plan(value):
    code = 'invalid_delegation_execution_settlement_plan'
    outcome, reason, receipt = _fields(value, SettlementPlan, ('outcome', 'reason_code', 'receipt'), code)
    if type(outcome) is not str or type(reason) is not str:
        raise DelegationError(code)
    if receipt is not None:
        _settlement(receipt)
    valid = (
        outcome == 'hold' and reason in _HOLD_REASONS and receipt is None
        or outcome == 'apply' and reason == '' and receipt is not None
        or outcome == 'replay' and reason == 'delegation_execution_already_settled' and receipt is not None)
    if not valid:
        raise DelegationError(code)


@dataclass(frozen=True, slots=True)
class ExecutionBinding:
    """Frozen source and actual child attempt, not a caller-created authority."""

    operation_ref: str
    owner_id: str
    workspace_id: str
    parent_task_ref: str
    source_attempt_ref: str
    child_task_ref: str
    attempt_ref: str
    machine_id: str
    adapter_ref: str
    adapter_revision: int
    implementation_digest: str

    def __post_init__(self):
        _binding(self)


@dataclass(frozen=True, slots=True)
class ExecutionEvidence:
    """Source-owned aggregate; None preserves a missing exact measurement.

    A future reader must reconcile every original physical-request start and
    trusted terminal disposition before producing provider_state='terminal'.
    Neither a node summary flag nor local process exit proves that coverage.
    """

    binding: ExecutionBinding
    evidence_ref: str
    tokens: int | None
    physical_requests: int | None
    active_milliseconds: int | None
    local_state: str
    provider_state: str

    def __post_init__(self):
        _evidence(self)

    @property
    def digest(self):
        _evidence(self)
        return canonical_digest({'schema_version': 1, **asdict(self)})


@dataclass(frozen=True, slots=True)
class LegacyReleaseReceipt:
    """Original proved-unstarted release, explicitly not measured usage."""

    operation_ref: str
    parent_task_ref: str
    child_task_ref: str
    child_attempt_ref: str
    evidence_ref: str

    def __post_init__(self):
        for value in (self.operation_ref, self.parent_task_ref, self.child_task_ref,
                      self.child_attempt_ref, self.evidence_ref):
            _reference(value, 'invalid_legacy_release_receipt')
        expected = 'task_cancelled_unstarted:' + self.child_task_ref + ':' + self.child_attempt_ref
        if self.evidence_ref != expected or self.parent_task_ref == self.child_task_ref:
            raise DelegationError('invalid_legacy_release_receipt')


@dataclass(frozen=True, slots=True)
class ExecutionSettlement:
    """Immutable balanced receipt; datastore uniqueness is still required."""

    binding: ExecutionBinding
    reserved: DelegationBudget
    spent: DelegationBudget
    released: DelegationBudget
    evidence_ref: str
    evidence_digest: str

    def __post_init__(self):
        _settlement(self)

    @property
    def settlement_ref(self):
        _settlement(self)
        return 'ads_' + canonical_digest({'owner_id': self.binding.owner_id,
            'operation_ref': self.binding.operation_ref})


@dataclass(frozen=True, slots=True)
class SettlementPlan:
    """Proposed original-writer delta; replay/hold always has zero delta."""

    outcome: str
    reason_code: str
    receipt: ExecutionSettlement | None = None

    def __post_init__(self):
        _plan(self)

    @property
    def held_reduction(self):
        _plan(self)
        return self.receipt.reserved if self.outcome == 'apply' else ZERO_USAGE

    @property
    def spent_increment(self):
        _plan(self)
        return self.receipt.spent if self.outcome == 'apply' else ZERO_USAGE

    @property
    def unused_release(self):
        _plan(self)
        return self.receipt.released if self.outcome == 'apply' else ZERO_USAGE


def decide_settlement(binding: ExecutionBinding, reserved: DelegationBudget,
                      evidence: ExecutionEvidence | None, *, child_held: DelegationBudget = ZERO_USAGE,
                      child_spent: DelegationBudget = ZERO_USAGE,
                      existing: ExecutionSettlement | None = None) -> SettlementPlan:
    """Retain unknown evidence or balance one original operation exactly.

    The original T owner must append evidence before calling this function,
    retain overrun/conflict incidents, and commit a unique operation receipt
    with conditional ledger writes. A later fact never rewrites an existing
    receipt. This pure decision neither proves a ledger commit nor settles an
    unknown physical request on the strength of a local stop observation.
    """
    _binding(binding)
    reserved_values = _budget(reserved, positive_time=True)
    held_values, descendant_values = _budget(child_held), _budget(child_spent)
    if evidence is not None:
        _evidence(evidence)
        if evidence.binding != binding:
            raise DelegationError('delegation_execution_binding_mismatch')
    if existing is not None:
        _settlement(existing)
        if existing.binding != binding or existing.reserved != reserved:
            raise DelegationError('delegation_execution_settlement_conflict')
        return SettlementPlan('replay', 'delegation_execution_already_settled', existing)
    if evidence is None:
        return SettlementPlan('hold', 'delegation_execution_evidence_unknown')
    if any(held_values):
        return SettlementPlan('hold', 'delegation_descendants_unsettled')
    if evidence.local_state == 'unknown':
        return SettlementPlan('hold', 'delegation_execution_termination_unknown')
    if evidence.provider_state == 'unknown':
        return SettlementPlan('hold', 'delegation_provider_termination_unknown')
    if any(value is None for value in (evidence.tokens, evidence.physical_requests, evidence.active_milliseconds)):
        return SettlementPlan('hold', 'delegation_execution_usage_unknown')
    if evidence.local_state == 'not_started' and any(descendant_values):
        return SettlementPlan('hold', 'delegation_execution_evidence_conflict')
    local_values = (evidence.tokens, evidence.physical_requests, (evidence.active_milliseconds + 999) // 1000)
    spent_values = tuple(local + descendant for local, descendant in zip(local_values, descendant_values))
    if any(spent > held for spent, held in zip(spent_values, reserved_values)):
        return SettlementPlan('hold', 'delegation_usage_exceeds_reservation')
    released_values = tuple(held - spent for held, spent in zip(reserved_values, spent_values))
    receipt = ExecutionSettlement(binding, reserved, DelegationBudget(*spent_values),
        DelegationBudget(*released_values), evidence.evidence_ref, evidence.digest)
    return SettlementPlan('apply', '', receipt)
