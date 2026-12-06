"""Pure strict health facts and explanations; no providers or routing writes."""
import json
from dataclasses import asdict, replace
from itertools import permutations

import pytest

from fleet_core.engine_health import (
    EngineAccountBinding,
    EngineHealthCandidate,
    EngineHealthError,
    EngineHealthObservation,
    explain_engine_candidates,
    parse_engine_account_health,
)


def payload(**changes):
    value = {'schema_version': 1, 'family': 'codex', 'account_ref': 'account_a',
             'observed_at': '2026-12-02T00:00:00Z', 'boot_id': 'boot_a',
             'auth_state': 'ready', 'health_state': 'healthy', 'quota_state': 'ok',
             'active_slots': 0, 'capacity': 2}
    value.update(changes)
    return value


def candidate(node_id='node_a', **changes):
    value = {'owner_id': 'owner', 'node_id': node_id, 'family': 'codex', 'account_ref': 'account_a',
             'current_boot_id': 'boot_a', 'policy_priority': 0, 'held_slots': 0, 'capacity_limit': 2,
             'account_ready': True,
             'observation': EngineHealthObservation(parse_engine_account_health(payload()), '1', 100.)}
    value.update(changes)
    return EngineHealthCandidate(**value)


def report(node=None, **changes):
    node = node or candidate()
    return replace(node, observation=replace(node.observation,
        health=replace(node.observation.health, **changes)))


def explain(*nodes, **changes):
    return explain_engine_candidates('owner', 'codex', tuple(nodes), now=changes.pop('now', 100), **changes)


def reason(node, **changes):
    result = explain(node, **changes)
    assert result.selected is None and not result.proposals
    assert len(result.exclusions) == 1
    return result.exclusions[0].reason_code


def test_v1_roundtrip_digest_and_optional_reset_are_explicit():
    raw = payload()
    value = parse_engine_account_health(raw)
    assert value.payload() == raw and len(value.digest) == 64
    assert parse_engine_account_health(dict(reversed(list(raw.items())))).digest == value.digest
    assert replace(value, quota_state='warning').digest != value.digest
    reset = '2026-12-03T00:00:00.123456Z'
    assert parse_engine_account_health(payload(reset_at=reset)).payload()['reset_at'] == reset
    observed = EngineHealthObservation(value, '1', 100)
    assert observed.digest != replace(observed, revision='2').digest
    assert observed.digest != replace(observed, received_s=101).digest


def test_utc_parsing_preserves_python310_zero_offset_compatibility(monkeypatch):
    import fleet_core.engine_health as module

    original = module.datetime
    seen = []

    class Python310Datetime:
        @staticmethod
        def fromisoformat(value):
            # Python 3.10 rejects the trailing-Z extension accepted by 3.11+.
            assert not value.endswith('Z'), 'UTC was not converted for Python 3.10'
            seen.append(value)
            return original.fromisoformat(value)

    monkeypatch.setattr(module, 'datetime', Python310Datetime)
    parse_engine_account_health(payload(reset_at='2026-12-03T00:00:00.123456Z'))
    assert seen == ['2026-12-02T00:00:00+00:00', '2026-12-03T00:00:00.123456+00:00']


@pytest.mark.parametrize('extra', ['token', 'email', 'url', 'owner_id', 'policy_priority',
                                   'revision', 'received_s', 'balance', 'probe_url'])
def test_node_wire_cannot_supply_secrets_authority_or_hub_metadata(extra):
    with pytest.raises(EngineHealthError, match='invalid_engine_health_fields'):
        parse_engine_account_health(payload(**{extra: 'private'}))


@pytest.mark.parametrize('changes', [
    {'schema_version': True}, {'schema_version': 2}, {'family': 'claude'}, {'family': 'future'},
    {'account_ref': 'a@example.com'}, {'account_ref': 'https://example.com'}, {'account_ref': '/tmp/account'},
    {'account_ref': 'a' * 129}, {'account_ref': ''}, {'account_ref': 'a\x00'},
    {'boot_id': 'file:///tmp/boot'}, {'boot_id': ''},
    {'observed_at': '2026-12-02T00:00:00+00:00'}, {'observed_at': '2026-02-30T00:00:00Z'},
    {'observed_at': '2026-12-02'}, {'observed_at': '2026-12-02T24:00:00Z'},
    {'reset_at': None}, {'reset_at': 100}, {'reset_at': '2026-12-02T00:00:00+08:00'},
    {'auth_state': 'enabled'}, {'health_state': 'up'}, {'quota_state': 'unlimited'},
    {'active_slots': True}, {'active_slots': -1}, {'active_slots': 1025},
    {'capacity': 1.0}, {'capacity': False}, {'capacity': -1}, {'capacity': 1025},
])
def test_v1_rejects_malformed_or_unbounded_values(changes):
    with pytest.raises(EngineHealthError):
        parse_engine_account_health(payload(**changes))


def test_missing_fields_and_non_object_are_not_legacy_ready_defaults():
    raw = payload()
    raw.pop('quota_state')
    for value in (raw, None, [], '{}'):
        with pytest.raises(EngineHealthError, match='invalid_engine_health_fields'):
            parse_engine_account_health(value)
    assert reason(candidate(observation=None)) == 'engine_health_missing'


@pytest.mark.parametrize('revision', ['0', '01', '-1', '9007199254740992', 1, True])
def test_observation_revision_is_canonical_safe_decimal(revision):
    with pytest.raises(EngineHealthError, match='invalid_engine_health_revision'):
        EngineHealthObservation(parse_engine_account_health(payload()), revision, 100)


@pytest.mark.parametrize('received', [True, -1, float('nan'), float('inf'), '100', 10**1000])
def test_observation_receipt_is_strict_finite_time(received):
    with pytest.raises(EngineHealthError, match='invalid_engine_health_time'):
        EngineHealthObservation(parse_engine_account_health(payload()), '1', received)


def test_original_authority_exclusions_remain_authoritative():
    for code in ('workspace_forbidden', 'template_forbidden', 'residency_forbidden',
                 'capability_unavailable', 'offer_stale', 'policy_forbidden'):
        assert reason(candidate(base_reason_code=code)) == code
    with pytest.raises(EngineHealthError, match='invalid_engine_health_reason'):
        candidate(base_reason_code='private email or exception text')


def test_foreign_owner_is_hidden_before_account_or_health_explanations():
    result = explain(report(candidate('secret_node', owner_id='foreign', account_ref='secret_account'),
                            account_ref='secret_account', auth_state='expired'))
    assert result.exclusions[0].node_id is result.exclusions[0].account_ref is None
    wire = json.dumps(asdict(result))
    assert 'owner_forbidden' in wire
    assert 'secret_node' not in wire and 'secret_account' not in wire and 'expired' not in wire


def test_account_ready_is_independent_of_reported_authentication():
    assert reason(candidate(account_ready=False)) == 'engine_account_not_ready'
    assert reason(report(auth_state='expired')) == 'engine_auth_expired'
    assert reason(report(auth_state='unknown')) == 'engine_auth_unavailable'
    assert reason(report(auth_state='signed_out')) == 'engine_auth_unavailable'
    assert reason(report(health_state='degraded')) == 'engine_unhealthy'


def test_health_identity_boot_and_hub_receipt_are_fenced():
    assert reason(report(family='pi')) == 'engine_family_mismatch'
    assert reason(report(account_ref='other_account')) == 'engine_account_mismatch'
    assert reason(candidate(family='pi')) == 'engine_family_mismatch'
    assert reason(report(boot_id='previous_boot')) == 'engine_health_boot_mismatch'
    assert explain(candidate(), now=220).selected is not None
    assert reason(candidate(), now=220.001) == 'engine_health_stale'
    assert reason(candidate(), now=99) == 'engine_health_stale'
    # Node wall-clock data cannot extend Hub receipt freshness.
    future = report(observed_at='9999-12-31T23:59:59Z')
    assert reason(future, now=221) == 'engine_health_stale'


def test_quota_reset_never_auto_recovers_blocked_or_unknown():
    old_reset = '2000-01-01T00:00:00Z'
    assert reason(report(quota_state='blocked', reset_at=old_reset)) == 'engine_quota_blocked'
    assert reason(report(quota_state='unknown', reset_at=old_reset)) == 'engine_quota_unknown'
    assert reason(report(quota_state='blocked'), manual_target=('node_a', 'account_a'),
                  acknowledge_unknown_quota=True) == 'engine_quota_blocked'


def test_unknown_quota_requires_exact_manual_target_and_explicit_ack():
    unknown = report(quota_state='unknown')
    assert reason(unknown, manual_target=('node_a', 'account_a')) == 'engine_quota_unknown'
    assert reason(unknown, manual_target=('node_a', 'other_account'),
                  acknowledge_unknown_quota=True) == 'engine_manual_target_mismatch'
    selected = explain(unknown, manual_target=('node_a', 'account_a'),
                       acknowledge_unknown_quota=True).selected
    assert selected.quota_state == 'unknown' and selected.unknown_quota_acknowledged is True
    with pytest.raises(EngineHealthError, match='invalid_engine_health_manual_selection'):
        explain(unknown, acknowledge_unknown_quota=True)


def test_effective_capacity_keeps_original_limit_and_reported_load():
    assert reason(candidate(capacity_limit=0)) == 'engine_capacity_exhausted'
    assert reason(report(capacity=0)) == 'engine_capacity_exhausted'
    assert reason(candidate(held_slots=2)) == 'engine_capacity_exhausted'
    assert reason(report(active_slots=2)) == 'engine_capacity_exhausted'
    assert reason(report(active_slots=3, capacity=2)) == 'engine_capacity_exhausted'
    assert reason(report(candidate(capacity_limit=1), capacity=20, active_slots=1)) == 'engine_capacity_exhausted'
    # No same-batch watermark proves overlap; a new reservation must count.
    assert reason(report(candidate(held_slots=1), active_slots=1)) == 'engine_capacity_exhausted'
    selected = explain(report(candidate(held_slots=1, capacity_limit=3), capacity=3, active_slots=1)).selected
    assert selected.held_slots == 1 and selected.capacity == 3


@pytest.mark.parametrize(('field', 'value'), [
    ('owner_id', ''), ('node_id', 'bad\nnode'), ('family', 'future'),
    ('account_ref', 'person@example.test'), ('revision', '01'), ('revision', str(2**53)),
    ('binding_digest', 'F' * 64),
])
def test_account_binding_is_strict_independent_authority(field, value):
    binding = EngineAccountBinding('owner@example.test', 'node', 'codex', 'account_a', '1', 'b' * 64)
    with pytest.raises(EngineHealthError):
        replace(binding, **{field: value})


def test_priority_precedes_quota_and_exact_occupancy_ratio():
    priority = report(candidate('priority', policy_priority=-1, held_slots=1), quota_state='warning')
    assert explain(candidate(), priority).selected.node_id == 'priority'
    warning = report(candidate('a_warning'), quota_state='warning')
    assert explain(candidate('z_ok', held_slots=1), warning).selected.node_id == 'z_ok'
    lower_ratio = report(candidate('z_lower', held_slots=1, capacity_limit=3), capacity=3)
    higher_ratio = candidate('a_higher', held_slots=1)
    assert explain(higher_ratio, lower_ratio).selected.node_id == 'z_lower'


def test_freshness_node_and_account_complete_stable_order():
    old = candidate('a_old')
    fresh = candidate('z_fresh', observation=replace(old.observation, received_s=101))
    assert explain(old, fresh, now=101).selected.node_id == 'z_fresh'
    assert explain(candidate('z'), candidate('a')).selected.node_id == 'a'
    other = report(candidate('a', account_ref='account_b'), account_ref='account_b')
    assert explain(other, candidate('a')).selected.account_ref == 'account_a'
    nodes = (candidate('z'), candidate('a'), report(candidate('no_quota'), quota_state='unknown'),
             candidate('foreign', owner_id='foreign'))
    expected = explain(*nodes)
    for arrangement in permutations(nodes):
        assert explain(*arrangement) == expected


def test_proposal_freezes_original_observation_revision_and_digest():
    node = candidate()
    result = explain(node)
    assert result.selected is result.proposals[0] and not result.exclusions
    assert result.selected.observation_revision == node.observation.revision
    assert result.selected.observation_digest == node.observation.digest
    assert result.selected.unknown_quota_acknowledged is False


def test_candidate_and_selection_boundaries_do_not_accept_implicit_authority():
    for changes in ({'account_ready': 1}, {'held_slots': True}, {'capacity_limit': 1025},
                    {'policy_priority': True}, {'owner_id': 'bad\x00owner'}, {'observation': {}}):
        with pytest.raises(EngineHealthError):
            candidate(**changes)
    for nodes in ([candidate()], tuple(candidate(str(index)) for index in range(257)),
                  (candidate(), candidate())):
        with pytest.raises(EngineHealthError):
            explain_engine_candidates('owner', 'codex', nodes, now=100)
    for changes in ({'freshness_seconds': 0}, {'freshness_seconds': 3601},
                    {'manual_target': ['node_a', 'account_a']}, {'acknowledge_unknown_quota': 1}):
        with pytest.raises(EngineHealthError):
            explain(candidate(), **changes)
    assert explain().selected is None


def test_health_explanation_has_no_ambient_io_or_clock(monkeypatch):
    import builtins
    import socket
    import sqlite3
    import time

    def forbidden(*_args, **_kwargs):
        pytest.fail('pure health explanation performed ambient I/O or read the clock')

    monkeypatch.setattr(builtins, 'open', forbidden)
    monkeypatch.setattr(socket, 'create_connection', forbidden)
    monkeypatch.setattr(sqlite3, 'connect', forbidden)
    monkeypatch.setattr(time, 'time', forbidden)
    assert explain(candidate()).selected.node_id == 'node_a'
