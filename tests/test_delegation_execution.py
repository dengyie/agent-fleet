"""Pure execution evidence is neither source authentication nor a launch permit."""
from __future__ import annotations

from dataclasses import FrozenInstanceError, asdict, replace

import pytest

from fleet_core.delegation import MAX_SAFE_INTEGER, DelegationBudget, DelegationError
from hub.domain import delegation_execution
from hub.domain.delegation_execution import (
    ZERO_USAGE,
    ExecutionBinding,
    ExecutionEvidence,
    ExecutionSettlement,
    SettlementPlan,
    decide_settlement,
)


def binding(**changes):
    value = ExecutionBinding(
        operation_ref='agd_original', owner_id='owner@example.test', workspace_id='workspace-a',
        parent_task_ref='task-parent', source_attempt_ref='source-attempt', child_task_ref='task-child',
        attempt_ref='actual-child-attempt', machine_id='machine-a', adapter_ref='adapter-reviewed',
        adapter_revision=7, implementation_digest='a' * 64)
    return replace(value, **changes)


def evidence(**changes):
    value = ExecutionEvidence(binding(), 'evidence-original', 12, 2, 2001, 'stopped', 'terminal')
    return replace(value, **changes)


def reserved():
    return DelegationBudget(100, 10, 10)


def settled():
    return decide_settlement(binding(), reserved(), evidence()).receipt


def assert_zero_deltas(plan):
    assert plan.held_reduction == ZERO_USAGE
    assert plan.spent_increment == ZERO_USAGE
    assert plan.unused_release == ZERO_USAGE


def test_exact_attempt_evidence_settles_original_reservation_with_integer_ceiling():
    original = binding()
    observation = evidence()
    before = asdict(observation)
    plan = decide_settlement(original, reserved(), observation)
    assert plan.outcome == 'apply' and plan.reason_code == ''
    assert plan.held_reduction == reserved()
    assert plan.spent_increment == DelegationBudget(12, 2, 3)
    assert plan.unused_release == DelegationBudget(88, 8, 7)
    assert type(plan.receipt) is ExecutionSettlement
    assert plan.receipt.binding == original
    assert plan.receipt.evidence_ref == observation.evidence_ref
    assert plan.receipt.evidence_digest == observation.digest
    assert asdict(observation) == before


@pytest.mark.parametrize('changes', [
    {'operation_ref': 'agd-other'}, {'owner_id': 'other@example.test'}, {'workspace_id': 'workspace-b'},
    {'parent_task_ref': 'parent-other'}, {'source_attempt_ref': 'source-other'},
    {'child_task_ref': 'child-other'}, {'attempt_ref': 'attempt-other'}, {'machine_id': 'machine-b'},
    {'adapter_ref': 'adapter-other'}, {'adapter_revision': 8}, {'implementation_digest': 'b' * 64},
])
def test_evidence_must_match_every_original_binding_dimension(changes):
    with pytest.raises(DelegationError, match='delegation_execution_binding_mismatch'):
        decide_settlement(binding(), reserved(), evidence(binding=binding(**changes)))


@pytest.mark.parametrize('field', [
    'operation_ref', 'workspace_id', 'parent_task_ref', 'source_attempt_ref', 'child_task_ref',
    'attempt_ref', 'adapter_ref',
])
@pytest.mark.parametrize('value', [None, True, 1, '', '../bad', '/tmp/path', 'has space', 'x' * 129])
def test_binding_references_are_bounded_and_never_paths(field, value):
    with pytest.raises(DelegationError):
        binding(**{field: value})


@pytest.mark.parametrize('value', [None, True, '', 'has space', '/tmp/path', 'x' * 65])
def test_binding_machine_is_an_exact_bounded_original_machine(value):
    with pytest.raises(DelegationError):
        binding(machine_id=value)


@pytest.mark.parametrize('value', [None, True, 0, ' owner@example.test', 'bad\0owner'])
def test_binding_owner_uses_original_principal_validation(value):
    with pytest.raises(DelegationError):
        binding(owner_id=value)


@pytest.mark.parametrize('value', [None, True, False, 0, -1, 1.0, '1', MAX_SAFE_INTEGER + 1])
def test_adapter_revision_is_an_exact_positive_safe_integer(value):
    with pytest.raises(DelegationError):
        binding(adapter_revision=value)


@pytest.mark.parametrize('value', [None, True, '', 'a' * 63, 'A' * 64, 'g' * 64, 'a' * 65])
def test_implementation_digest_is_exact_and_bounded(value):
    with pytest.raises(DelegationError):
        binding(implementation_digest=value)


@pytest.mark.parametrize('field', ['tokens', 'physical_requests', 'active_milliseconds'])
@pytest.mark.parametrize('value', [True, False, -1, 1.0, '1', MAX_SAFE_INTEGER + 1, 10 ** 400])
def test_usage_counters_never_coerce_invalid_or_overflow_values(field, value):
    with pytest.raises(DelegationError):
        evidence(**{field: value})


@pytest.mark.parametrize('field', ['tokens', 'physical_requests', 'active_milliseconds'])
def test_missing_usage_is_unknown_and_cannot_become_zero(field):
    observation = evidence(**{field: None})
    assert getattr(observation, field) is None
    plan = decide_settlement(binding(), reserved(), observation)
    assert plan.outcome == 'hold' and plan.reason_code == 'delegation_execution_usage_unknown'
    assert plan.receipt is None
    assert_zero_deltas(plan)


@pytest.mark.parametrize('local_state,provider_state,reason', [
    ('unknown', 'terminal', 'delegation_execution_termination_unknown'),
    ('stopped', 'unknown', 'delegation_provider_termination_unknown'),
    ('unknown', 'unknown', 'delegation_execution_termination_unknown'),
])
def test_local_stop_and_remote_provider_termination_are_separate_proofs(local_state, provider_state, reason):
    plan = decide_settlement(binding(), reserved(), evidence(local_state=local_state, provider_state=provider_state))
    assert plan.outcome == 'hold' and plan.reason_code == reason
    assert_zero_deltas(plan)


@pytest.mark.parametrize('field', ['local_state', 'provider_state'])
@pytest.mark.parametrize('value', [None, True, 'accepted', 'cancelled', 'timeout', 'exit_0', ''])
def test_receipts_exit_codes_timeouts_and_cancel_requests_are_not_terminal_proof(field, value):
    with pytest.raises(DelegationError):
        evidence(**{field: value})


@pytest.mark.parametrize('changes', [
    {'tokens': None}, {'tokens': 1}, {'physical_requests': None}, {'physical_requests': 1},
])
def test_no_provider_start_proof_requires_exact_zero_usage(changes):
    value = ExecutionEvidence(binding(), 'no-provider', 0, 0, 12, 'stopped', 'none_started')
    with pytest.raises(DelegationError, match='invalid_delegation_execution_evidence'):
        replace(value, **changes)


@pytest.mark.parametrize('changes', [
    {'active_milliseconds': None}, {'active_milliseconds': 1},
    {'provider_state': 'unknown'}, {'provider_state': 'terminal', 'physical_requests': 1},
])
def test_never_started_proof_cannot_hide_local_time_or_provider_work(changes):
    value = ExecutionEvidence(binding(), 'never-started', 0, 0, 0, 'not_started', 'none_started')
    with pytest.raises(DelegationError, match='invalid_delegation_execution_evidence'):
        replace(value, **changes)


def test_zero_requests_cannot_claim_nonzero_provider_tokens():
    with pytest.raises(DelegationError, match='invalid_delegation_execution_evidence'):
        evidence(tokens=1, physical_requests=0)


def test_terminal_provider_can_still_have_missing_usage_and_must_hold():
    plan = decide_settlement(binding(), reserved(), evidence(tokens=None))
    assert plan.outcome == 'hold' and plan.reason_code == 'delegation_execution_usage_unknown'
    assert_zero_deltas(plan)


@pytest.mark.parametrize('milliseconds,seconds', [(0, 0), (1, 1), (999, 1), (1000, 1), (1001, 2)])
def test_active_time_uses_integer_ceiling_without_float_rounding(milliseconds, seconds):
    plan = decide_settlement(binding(), reserved(), evidence(active_milliseconds=milliseconds))
    assert plan.spent_increment.max_active_seconds == seconds
    assert plan.unused_release.max_active_seconds == 10 - seconds


def test_known_zero_usage_is_distinct_from_missing_usage():
    plan = decide_settlement(binding(), reserved(), evidence(tokens=0, physical_requests=1, active_milliseconds=0))
    assert plan.outcome == 'apply' and plan.spent_increment == DelegationBudget(0, 1, 0)


def test_exact_bound_execution_never_started_proof_releases_all_once():
    observation = ExecutionEvidence(binding(), 'never-started', 0, 0, 0, 'not_started', 'none_started')
    plan = decide_settlement(binding(), reserved(), observation)
    assert plan.outcome == 'apply' and plan.spent_increment == ZERO_USAGE
    assert plan.unused_release == reserved()
    replay = decide_settlement(binding(), reserved(), observation, existing=plan.receipt)
    assert replay.outcome == 'replay' and replay.receipt == plan.receipt
    assert_zero_deltas(replay)


@pytest.mark.parametrize('held', [DelegationBudget(1, 0, 0), DelegationBudget(0, 1, 0), DelegationBudget(0, 0, 1)])
def test_active_descendant_reservation_prevents_any_final_release(held):
    plan = decide_settlement(binding(), reserved(), evidence(), child_held=held)
    assert plan.outcome == 'hold' and plan.reason_code == 'delegation_descendants_unsettled'
    assert_zero_deltas(plan)


def test_settled_descendant_spend_is_combined_with_local_usage_once():
    plan = decide_settlement(binding(), reserved(), evidence(), child_spent=DelegationBudget(10, 1, 2))
    assert plan.outcome == 'apply'
    assert plan.spent_increment == DelegationBudget(22, 3, 5)
    assert plan.unused_release == DelegationBudget(78, 7, 5)
    replay = decide_settlement(binding(), reserved(), evidence(), child_spent=DelegationBudget(10, 1, 2),
                              existing=plan.receipt)
    assert_zero_deltas(replay)


def test_never_started_execution_cannot_have_spent_descendants():
    observation = ExecutionEvidence(binding(), 'never-started', 0, 0, 0, 'not_started', 'none_started')
    plan = decide_settlement(binding(), reserved(), observation, child_spent=DelegationBudget(1, 0, 0))
    assert plan.outcome == 'hold' and plan.reason_code == 'delegation_execution_evidence_conflict'
    assert_zero_deltas(plan)


@pytest.mark.parametrize('changes', [
    {'tokens': 101}, {'physical_requests': 11}, {'active_milliseconds': 10001},
    {'tokens': MAX_SAFE_INTEGER}, {'active_milliseconds': MAX_SAFE_INTEGER},
])
def test_known_overrun_is_retained_as_hold_not_clipped_or_released(changes):
    plan = decide_settlement(binding(), reserved(), evidence(**changes))
    assert plan.outcome == 'hold' and plan.reason_code == 'delegation_usage_exceeds_reservation'
    assert plan.receipt is None
    assert_zero_deltas(plan)


def test_descendant_plus_local_overrun_and_safe_integer_sum_do_not_wrap():
    limit = DelegationBudget(MAX_SAFE_INTEGER, 10, 10)
    plan = decide_settlement(binding(), limit, evidence(tokens=MAX_SAFE_INTEGER),
                             child_spent=DelegationBudget(1, 0, 0))
    assert plan.outcome == 'hold' and plan.reason_code == 'delegation_usage_exceeds_reservation'
    assert_zero_deltas(plan)


def test_safe_integer_boundary_is_preserved_without_float_conversion():
    limit = DelegationBudget(MAX_SAFE_INTEGER, MAX_SAFE_INTEGER, MAX_SAFE_INTEGER)
    observation = evidence(tokens=MAX_SAFE_INTEGER, physical_requests=MAX_SAFE_INTEGER,
                           active_milliseconds=MAX_SAFE_INTEGER)
    plan = decide_settlement(binding(), limit, observation)
    assert plan.outcome == 'apply'
    assert plan.spent_increment.max_tokens == MAX_SAFE_INTEGER
    assert plan.spent_increment.max_model_requests == MAX_SAFE_INTEGER
    assert plan.spent_increment.max_active_seconds == (MAX_SAFE_INTEGER + 999) // 1000


def test_missing_all_evidence_retains_original_hold():
    plan = decide_settlement(binding(), reserved(), None)
    assert plan.outcome == 'hold' and plan.reason_code == 'delegation_execution_evidence_unknown'
    assert_zero_deltas(plan)


def test_existing_original_settlement_replays_without_new_evidence_or_ledger_delta():
    original = settled()
    plan = decide_settlement(binding(), reserved(), None, existing=original)
    assert plan.outcome == 'replay' and plan.reason_code == 'delegation_execution_already_settled'
    assert plan.receipt is original
    assert_zero_deltas(plan)


def test_later_conflicting_usage_cannot_rewrite_original_receipt():
    original = settled()
    late = evidence(tokens=90, physical_requests=9, active_milliseconds=9000, evidence_ref='late-evidence')
    plan = decide_settlement(binding(), reserved(), late, existing=original)
    assert plan.outcome == 'replay' and plan.receipt is original
    assert original.spent == DelegationBudget(12, 2, 3)
    assert_zero_deltas(plan)


@pytest.mark.parametrize('changes', [
    {'attempt_ref': 'another-attempt'}, {'operation_ref': 'agd-other'}, {'adapter_revision': 8},
])
def test_foreign_settlement_is_never_a_replay_credential(changes):
    original = settled()
    with pytest.raises(DelegationError, match='delegation_execution_settlement_conflict'):
        decide_settlement(binding(**changes), reserved(), None, existing=original)


def test_same_binding_with_different_original_reservation_is_not_a_replay():
    with pytest.raises(DelegationError, match='delegation_execution_settlement_conflict'):
        decide_settlement(binding(), DelegationBudget(101, 10, 10), None, existing=settled())


def test_even_a_settled_operation_rejects_foreign_attempt_evidence():
    with pytest.raises(DelegationError, match='delegation_execution_binding_mismatch'):
        decide_settlement(binding(), reserved(), evidence(binding=binding(attempt_ref='foreign')),
                          existing=settled())


@pytest.mark.parametrize('field', ['reserved', 'spent', 'released'])
@pytest.mark.parametrize('value', [None, {}, True, (1, 2, 3)])
def test_settlement_requires_typed_finite_original_budget_values(field, value):
    with pytest.raises(DelegationError):
        replace(settled(), **{field: value})


@pytest.mark.parametrize('field,value', [
    ('spent', DelegationBudget(13, 2, 3)), ('released', DelegationBudget(87, 8, 7)),
    ('evidence_ref', '../body'), ('evidence_digest', 'g' * 64),
])
def test_settlement_receipt_cannot_be_unbalanced_or_unbound(field, value):
    with pytest.raises(DelegationError, match='invalid_delegation_execution_settlement'):
        replace(settled(), **{field: value})


def test_evidence_digest_is_stable_exact_and_includes_original_binding_and_unknowns():
    original = evidence()
    assert original.digest == evidence().digest
    assert len(original.digest) == 64
    assert original.digest != evidence(tokens=None).digest
    assert original.digest != evidence(binding=binding(attempt_ref='other')).digest
    assert original.digest != evidence(evidence_ref='another-evidence').digest
    assert original.digest != evidence(active_milliseconds=2000).digest


def test_settlement_reference_is_operation_stable_and_not_evidence_selected():
    first = settled()
    second = decide_settlement(binding(), reserved(), evidence(evidence_ref='another-evidence')).receipt
    assert first.settlement_ref == second.settlement_ref
    assert first.settlement_ref.startswith('ads_')
    assert len(first.settlement_ref) == 68
    other = binding(operation_ref='agd-other')
    other_plan = decide_settlement(other, reserved(), evidence(binding=other))
    assert first.settlement_ref != other_plan.receipt.settlement_ref


@pytest.mark.parametrize('value', [None, {}, True, 'evidence'])
def test_evidence_requires_internal_exact_binding_type(value):
    with pytest.raises(DelegationError):
        evidence(binding=value)


@pytest.mark.parametrize('field', ['reserved', 'child_held', 'child_spent'])
@pytest.mark.parametrize('value', [None, {}, True, (1, 2, 3)])
def test_decision_rejects_untyped_budget_snapshots(field, value):
    args = {'binding': binding(), 'reserved': reserved(), 'evidence': evidence(), field: value}
    with pytest.raises(DelegationError):
        decide_settlement(**args)


def test_original_reservation_requires_finite_positive_active_time():
    with pytest.raises(DelegationError):
        decide_settlement(binding(), ZERO_USAGE, evidence())


@pytest.mark.parametrize('value,field', [(binding(), 'attempt_ref'), (evidence(), 'tokens')])
def test_binding_and_evidence_are_immutable(value, field):
    with pytest.raises(FrozenInstanceError):
        setattr(value, field, 'changed')


def test_pure_contract_exposes_no_executor_registry_node_parser_or_task_state_mutation():
    for name in ('execute', 'dispatch', 'register_adapter', 'from_node', 'parse_capability', 'ExecutionPermit'):
        assert not hasattr(delegation_execution, name)
    plan = decide_settlement(binding(), reserved(), evidence())
    assert 'state' not in asdict(plan.receipt)
    for value in (binding(), evidence(), plan.receipt, plan):
        assert not hasattr(value, 'task_state')
        assert not hasattr(value, 'nonce')
        assert not hasattr(value, 'client_token')


def forged(value, field, replacement):
    """Simulate an internal frozen snapshot whose constructor is bypassed."""
    object.__setattr__(value, field, replacement)
    return value


def test_forged_frozen_boolean_usage_never_becomes_one_spent_token():
    observation = forged(evidence(), 'tokens', True)
    with pytest.raises(DelegationError, match='invalid_delegation_execution_evidence'):
        decide_settlement(binding(), reserved(), observation)


@pytest.mark.parametrize('field,replacement', [
    ('operation_ref', True), ('owner_id', []), ('workspace_id', '../path'),
    ('parent_task_ref', None), ('source_attempt_ref', 1), ('child_task_ref', ''),
    ('attempt_ref', {}), ('machine_id', 'has space'), ('adapter_ref', '/tmp/path'),
    ('adapter_revision', True), ('implementation_digest', 'g' * 64),
])
@pytest.mark.parametrize('placement', ['argument', 'evidence', 'existing'])
def test_decision_recursively_revalidates_every_binding_field(field, replacement, placement):
    original, observation, receipt = binding(), evidence(), settled()
    target = original if placement == 'argument' else observation.binding if placement == 'evidence' else receipt.binding
    forged(target, field, replacement)
    with pytest.raises(DelegationError):
        decide_settlement(original, reserved(), observation, existing=receipt if placement == 'existing' else None)


@pytest.mark.parametrize('field,replacement', [
    ('binding', {}), ('evidence_ref', '../bad'), ('tokens', True), ('tokens', 1.0),
    ('physical_requests', False), ('active_milliseconds', '1'),
    ('local_state', []), ('provider_state', {}),
    ('provider_state', 'none_started'), ('local_state', 'not_started'),
    ('physical_requests', 0),
])
@pytest.mark.parametrize('replay', [False, True])
def test_forged_evidence_is_rejected_before_apply_or_original_receipt_replay(field, replacement, replay):
    observation = forged(evidence(), field, replacement)
    with pytest.raises(DelegationError):
        decide_settlement(binding(), reserved(), observation, existing=settled() if replay else None)


@pytest.mark.parametrize('placement', ['reserved', 'child_held', 'child_spent', 'receipt_reserved', 'receipt_spent', 'receipt_released'])
@pytest.mark.parametrize('dimension', ['max_tokens', 'max_model_requests', 'max_active_seconds'])
@pytest.mark.parametrize('replacement', [True, 1.0, -1, MAX_SAFE_INTEGER + 1])
def test_all_consumed_nested_budget_dimensions_reject_forged_values(placement, dimension, replacement):
    original, receipt = reserved(), settled()
    args = {'binding': binding(), 'reserved': original, 'evidence': evidence()}
    if placement.startswith('receipt_'):
        forged(getattr(receipt, placement.removeprefix('receipt_')), dimension, replacement)
        args['existing'] = receipt
    elif placement == 'reserved':
        forged(original, dimension, replacement)
    else:
        args[placement] = forged(DelegationBudget(0, 0, 0), dimension, replacement)
    with pytest.raises(DelegationError):
        decide_settlement(**args)


@pytest.mark.parametrize('field,replacement', [
    ('binding', True), ('reserved', None), ('spent', {}), ('released', True),
    ('spent', DelegationBudget(13, 2, 3)), ('released', DelegationBudget(87, 8, 7)),
    ('evidence_ref', 'bad path'), ('evidence_digest', 1),
])
def test_existing_receipt_requires_recursive_exact_balanced_closure(field, replacement):
    receipt = forged(settled(), field, replacement)
    with pytest.raises(DelegationError):
        decide_settlement(binding(), reserved(), evidence(), existing=receipt)


@pytest.mark.parametrize('constructor', [
    lambda bad: ExecutionEvidence(bad, 'evidence', 1, 1, 1, 'stopped', 'terminal'),
    lambda bad: ExecutionSettlement(bad, reserved(), DelegationBudget(12, 2, 3),
        DelegationBudget(88, 8, 7), 'evidence', 'a' * 64),
])
def test_nested_construction_revalidates_frozen_binding(constructor):
    with pytest.raises(DelegationError):
        constructor(forged(binding(), 'adapter_revision', True))


@pytest.mark.parametrize('outcome', ['apply', 'replay'])
def test_direct_plan_construction_revalidates_nested_receipt(outcome):
    bad = forged(settled(), 'spent', DelegationBudget(13, 2, 3))
    with pytest.raises(DelegationError):
        SettlementPlan(outcome, '' if outcome == 'apply' else 'delegation_execution_already_settled', bad)


@pytest.mark.parametrize('field,replacement', [
    ('outcome', True), ('outcome', []), ('reason_code', []), ('reason_code', {}),
    ('receipt', {}), ('receipt', None),
])
@pytest.mark.parametrize('property_name', ['held_reduction', 'spent_increment', 'unused_release'])
def test_plan_delta_consumers_revalidate_forged_direct_fields(field, replacement, property_name):
    plan = forged(decide_settlement(binding(), reserved(), evidence()), field, replacement)
    with pytest.raises(DelegationError):
        getattr(plan, property_name)


@pytest.mark.parametrize('property_name', ['held_reduction', 'spent_increment', 'unused_release'])
def test_plan_delta_consumers_revalidate_forged_nested_budget(property_name):
    plan = decide_settlement(binding(), reserved(), evidence())
    forged(plan.receipt.spent, 'max_tokens', True)
    with pytest.raises(DelegationError):
        getattr(plan, property_name)


@pytest.mark.parametrize('factory,field,consume', [
    (binding, 'owner_id', lambda bad: decide_settlement(bad, reserved(), None)),
    (evidence, 'tokens', lambda bad: decide_settlement(binding(), reserved(), bad)),
    (evidence, 'tokens', lambda bad: bad.digest),
    (settled, 'released', lambda bad: decide_settlement(binding(), reserved(), None, existing=bad)),
    (settled, 'binding', lambda bad: bad.settlement_ref),
    (lambda: decide_settlement(binding(), reserved(), evidence()), 'outcome', lambda bad: bad.held_reduction),
    (reserved, 'max_tokens', lambda bad: decide_settlement(binding(), bad, None)),
])
def test_missing_frozen_fields_raise_only_bounded_domain_errors(factory, field, consume):
    value = factory()
    object.__delattr__(value, field)
    with pytest.raises(DelegationError):
        consume(value)


@pytest.mark.parametrize('outcome,reason', [('hold', []), ([], ''), ('apply', {}), ('replay', True)])
def test_direct_plan_fields_never_leak_raw_type_errors(outcome, reason):
    with pytest.raises(DelegationError):
        SettlementPlan(outcome, reason, settled())


def test_valid_late_usage_still_replays_original_after_recursive_validation():
    receipt = settled()
    plan = decide_settlement(binding(), reserved(), evidence(tokens=90, evidence_ref='valid-late'), existing=receipt)
    assert plan.receipt is receipt and plan.outcome == 'replay'
    assert_zero_deltas(plan)
