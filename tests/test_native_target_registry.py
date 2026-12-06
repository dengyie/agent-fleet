"""Registered native targets are policy-derived and never permission grants."""
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from hub.application.native_target_registry import NativeTargetRegistry
from hub.application.task_service import TaskHostPolicy
from hub.domain.agent_profiles import ProfileError

OWNER = 'owner@example.test'
OTHER = 'other@example.test'
NOW = 1796173323.0
STAMP = datetime.fromtimestamp(NOW, timezone.utc).isoformat().replace('+00:00', 'Z')


class Observations:
    def __init__(self, value=None):
        self.value = value if value is not None else {
            'reachable': True, 'timestamp': STAMP,
            'agents': {'codex': {'installed': True}, 'agy': {'installed': True}}}
        self.calls = []

    def read_current(self, machine):
        self.calls.append(machine)
        return self.value


def registry(*, whitelist=None, hosts=(), observations=None, authorize=None, poll=10):
    return NativeTargetRegistry(
        TaskHostPolicy(project_whitelist=whitelist, hosts=hosts), observations or Observations(),
        native_authorized=authorize or (lambda actor: actor in {OWNER, OTHER}),
        clock=lambda: NOW, poll_interval_s=poll)


def test_explicit_whitelist_takes_precedence_without_reading_host_paths():
    value = registry(whitelist={'node-a': ['project-a']}, hosts=[{'name': '../bad', 'projects': ['/private/secret']}])
    rows = value.list(OWNER)
    assert len(rows) == 1
    assert rows[0].machine_id == 'node-a' and rows[0].project_name == 'project-a'
    assert '/private/' not in str(value.public_targets(OWNER))


def test_ids_owner_scoped_stable_and_revision_canonical():
    first = registry(whitelist={'node-b': ['project-b'], 'node-a': ['project-z', 'project-a']})
    second = registry(whitelist={'node-a': ['project-a', 'project-z'], 'node-b': ['project-b']})
    assert first.list(OWNER) == second.list(OWNER)
    row = first.list(OWNER)[0]
    assert row.project_id.startswith('rproj_') and len(row.project_id) == 70
    assert first.resolve(OWNER, row.project_id, row.revision) == row
    assert first.list(OTHER)[0].project_id != row.project_id
    with pytest.raises(ProfileError, match='registered_project_not_found'):
        first.resolve(OTHER, row.project_id, row.revision)


def test_policy_reload_removal_or_change_invalidates_reference():
    old = registry(whitelist={'node-a': ['one']}).list(OWNER)[0]
    changed = registry(whitelist={'node-a': ['one', 'two']})
    with pytest.raises(ProfileError, match='registered_project_revision_conflict'):
        changed.resolve(OWNER, old.project_id, old.revision)
    with pytest.raises(ProfileError, match='registered_project_not_found'):
        registry(whitelist={}).resolve(OWNER, old.project_id, old.revision)


def test_effective_policy_frozen_after_construction():
    policy = {'node-a': ['one']}
    value = registry(whitelist=policy)
    before = value.list(OWNER)
    policy['node-a'].append('two')
    assert value.list(OWNER) == before


@pytest.mark.parametrize('whitelist,hosts', [
    ({'../bad': ['one']}, ()), ({'node-a': ['/private/project']}, ()),
    ({'node-a': 'one'}, ()), ({'node-a': ['one', 'one']}, ()),
    (None, [{'name': 'node-a', 'projects': ['one']}, {'name': 'node-a', 'projects': ['two']}]),
    (None, [{'name': 'node-a', 'projects': [1]}]),
])
def test_malformed_or_duplicate_policy_rejected(whitelist, hosts):
    with pytest.raises(ProfileError, match='invalid_native_target_policy'):
        registry(whitelist=whitelist, hosts=hosts)


def test_policy_target_count_is_bounded():
    with pytest.raises(ProfileError, match='invalid_native_target_policy'):
        registry(whitelist={'node-a': ['p' + str(i) for i in range(201)]})


def test_authorization_rechecked_before_lookup_or_observation():
    allowed = [True]
    observations = Observations()
    value = registry(whitelist={'node-a': ['one']}, observations=observations,
                     authorize=lambda actor: allowed[0])
    row = value.list(OWNER)[0]
    allowed[0] = False
    for operation in (lambda: value.list(OWNER), lambda: value.resolve(OWNER, row.project_id, row.revision),
                      lambda: value.assert_installed(row, 'codex')):
        with pytest.raises(ProfileError) as error:
            operation()
        assert error.value.status == 403
    assert observations.calls == []


@pytest.mark.parametrize('changes', [
    {'timestamp': None}, {'timestamp': 'not-a-date'}, {'timestamp': '2026-12-02T01:02:03'},
    {'timestamp': datetime.fromtimestamp(NOW + 1, timezone.utc).isoformat()},
    {'timestamp': datetime.fromtimestamp(NOW - 121, timezone.utc).isoformat()},
    {'timestamp': '2026-12-02T01:02:03+08:00'}, {'reachable': False},
    {'agents': {'codex': {'installed': False}}}, {'agents': {'codex': {'installed': None}}},
    {'agents': {'codex': {'installed': 1}}}, {'agents': {'codex': {'installed': True, 'error': 'secret'}}},
    {'agents': {}},
])
def test_native_freshness_and_true_installation_fail_closed(changes):
    observations = Observations()
    observations.value.update(changes)
    value = registry(whitelist={'node-a': ['one']}, observations=observations)
    row = value.list(OWNER)[0]
    with pytest.raises(ProfileError, match='profile_target_unavailable'):
        value.assert_installed(row, 'codex')


def test_native_installation_and_poll_interval_freshness():
    observations = Observations()
    observations.value['timestamp'] = datetime.fromtimestamp(NOW - 299, timezone.utc).isoformat()
    value = registry(whitelist={'node-a': ['one']}, observations=observations, poll=100)
    row = value.list(OWNER)[0]
    assert value.assert_installed(row, 'codex') == observations.value['timestamp']
    with pytest.raises(ProfileError, match='invalid_profile_family'):
        value.assert_installed(row, 'made-up')


@pytest.mark.parametrize('changes', [{'machine_id': 'node-b'}, {'project_name': 'other'}])
def test_installation_check_rejects_rebound_registration_before_observing(changes):
    observations = Observations()
    value = registry(whitelist={'node-a': ['one']}, observations=observations)
    row = value.list(OWNER)[0]
    with pytest.raises(ProfileError, match='registered_project_revision_conflict'):
        value.assert_installed(replace(row, **changes), 'codex')
    assert observations.calls == []


def test_missing_observation_or_read_error_is_bounded():
    observations = Observations()
    observations.value = None
    value = registry(whitelist={'node-a': ['one']}, observations=observations)
    row = value.list(OWNER)[0]
    with pytest.raises(ProfileError, match='profile_target_unavailable'):
        value.assert_installed(row, 'codex')
    observations.read_current = lambda machine: (_ for _ in ()).throw(OSError('/private/secret'))
    with pytest.raises(ProfileError) as error:
        value.assert_installed(row, 'codex')
    assert '/private/' not in str(error.value)


def test_public_targets_are_bounded_explicit_projection():
    value = registry(whitelist={'node-a': ['one', 'two']})
    result = value.public_targets(OWNER)
    assert result['registry_revision'] == value.list(OWNER)[0].revision
    assert len(result['targets']) == 2
    target = result['targets'][0]
    assert set(target) == {'registered_project_id', 'registered_project_revision', 'registered_project_owner_id',
        'machine_id', 'project_name', 'observed_at', 'families'}
    assert target['families']['codex'] == {'installed': True, 'available': True}
    assert target['families']['pi'] == {'installed': None, 'available': False}
    assert len(value.observations.calls) == 1
