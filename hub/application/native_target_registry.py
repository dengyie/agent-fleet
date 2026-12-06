"""Owner-scoped native registrations derived from the effective task policy.

This is a read-only adapter over deployment configuration and observation
facts. It never exposes a runner path and never grants execution authority.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import math
import re
import time

from agent_profiles import EXECUTABLE_AGENT_TYPES
from hub.domain.agent_profiles import NativeProjectRegistration, ProfileError, canonical_json, validate_actor
from hub.domain.task import MACHINE_RE, PROJECT_RE

MAX_NATIVE_TARGETS = 200
_PROJECT_ID = re.compile(r'rproj_[a-f0-9]{64}\Z')
_REVISION = re.compile(r'[a-f0-9]{64}\Z')


def _digest(value):
    return hashlib.sha256(canonical_json(value).encode('utf-8')).hexdigest()


class NativeTargetRegistry:
    def __init__(self, host_policy, observation_repo, *, native_authorized=None,
                 clock=time.time, poll_interval_s=10):
        self.observations = observation_repo
        self._authorize = native_authorized or (lambda _: False)
        self._clock = clock
        if (isinstance(poll_interval_s, bool) or not isinstance(poll_interval_s, (float, int))
                or not math.isfinite(poll_interval_s) or poll_interval_s <= 0):
            raise ProfileError('invalid_native_target_policy', 503)
        self._freshness_s = max(120, 3 * poll_interval_s)
        self._pairs = self._freeze_policy(host_policy)
        self.revision = _digest(['native-policy-v1', self._pairs, sorted(EXECUTABLE_AGENT_TYPES)])

    @staticmethod
    def _freeze_policy(policy):
        whitelist = getattr(policy, '_whitelist', None)
        hosts = getattr(policy, '_hosts', ())
        if whitelist is not None:
            if not isinstance(whitelist, Mapping):
                raise ProfileError('invalid_native_target_policy', 503)
            rows = whitelist.items()
        else:
            if not isinstance(hosts, (tuple, list)):
                raise ProfileError('invalid_native_target_policy', 503)
            if any(not isinstance(host, Mapping) for host in hosts):
                raise ProfileError('invalid_native_target_policy', 503)
            rows = ((host.get('name'), host.get('projects', ())) for host in hosts)
        pairs, machines = set(), set()
        for machine, projects in rows:
            if (not isinstance(machine, str) or not MACHINE_RE.fullmatch(machine)
                    or machine in machines or not isinstance(projects, (tuple, list))
                    or len(machines) >= MAX_NATIVE_TARGETS):
                raise ProfileError('invalid_native_target_policy', 503)
            machines.add(machine)
            for project in projects:
                if (not isinstance(project, str) or not PROJECT_RE.fullmatch(project)
                        or (machine, project) in pairs or len(pairs) >= MAX_NATIVE_TARGETS):
                    raise ProfileError('invalid_native_target_policy', 503)
                pairs.add((machine, project))
        return tuple(sorted(pairs))

    def authorize(self, actor):
        validate_actor(actor)
        try:
            allowed = self._authorize(actor) is True
        except Exception:
            allowed = False
        if not allowed:
            raise ProfileError('forbidden', 403)

    def list(self, actor):
        self.authorize(actor)
        return tuple(NativeProjectRegistration(
            'rproj_' + _digest(['native-target-v1', actor, machine, project]), actor,
            self.revision, machine, project) for machine, project in self._pairs)

    def resolve(self, actor, project_id, expected_revision):
        self.authorize(actor)
        if not isinstance(project_id, str) or not _PROJECT_ID.fullmatch(project_id):
            raise ProfileError('registered_project_not_found', 404)
        match = next((row for row in self.list(actor) if row.project_id == project_id), None)
        if match is None:
            raise ProfileError('registered_project_not_found', 404)
        if (not isinstance(expected_revision, str) or not _REVISION.fullmatch(expected_revision)
                or match.revision != expected_revision):
            raise ProfileError('registered_project_revision_conflict', 409)
        return match

    def _snapshot(self, machine):
        try:
            snapshot = self.observations.read_current(machine)
            if not isinstance(snapshot, Mapping) or snapshot.get('reachable') is not True:
                raise ValueError()
            stamp = snapshot.get('timestamp')
            if not isinstance(stamp, str) or len(stamp) > 40:
                raise ValueError()
            parsed = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
            if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
                raise ValueError()
            now = self._clock()
            if isinstance(now, bool) or not isinstance(now, (float, int)) or not math.isfinite(now):
                raise ValueError()
            age = now - parsed.timestamp()
            if not 0 <= age <= self._freshness_s:
                raise ValueError()
            return snapshot, stamp
        except Exception:
            raise ProfileError('profile_target_unavailable', 409) from None

    @staticmethod
    def _installed(snapshot, family):
        agents = snapshot.get('agents')
        state = agents.get(family) if isinstance(agents, Mapping) else None
        if not isinstance(state, Mapping) or state.get('error'):
            return None
        value = state.get('installed')
        return value if type(value) is bool else None

    def assert_installed(self, registration, family):
        if not isinstance(registration, NativeProjectRegistration):
            raise ProfileError('invalid_registration')
        self.authorize(registration.owner_id)
        resolved = self.resolve(registration.owner_id, registration.project_id, registration.revision)
        if resolved != registration:
            raise ProfileError('registered_project_revision_conflict', 409)
        if not isinstance(family, str) or family not in EXECUTABLE_AGENT_TYPES:
            raise ProfileError('invalid_profile_family')
        snapshot, stamp = self._snapshot(registration.machine_id)
        if self._installed(snapshot, family) is not True:
            raise ProfileError('profile_target_unavailable', 409)
        return stamp

    def public_targets(self, actor):
        rows = self.list(actor)
        observations, result = {}, []
        for row in rows:
            if row.machine_id not in observations:
                try:
                    observations[row.machine_id] = self._snapshot(row.machine_id)
                except ProfileError:
                    observations[row.machine_id] = ({}, None)
            snapshot, stamp = observations[row.machine_id]
            result.append({'registered_project_id': row.project_id,
                'registered_project_revision': row.revision,
                'registered_project_owner_id': row.owner_id,
                'machine_id': row.machine_id, 'project_name': row.project_name,
                'observed_at': stamp,
                'families': {family: {'installed': self._installed(snapshot, family),
                    'available': self._installed(snapshot, family) is True}
                    for family in sorted(EXECUTABLE_AGENT_TYPES)}})
        return {'ok': True, 'registry_revision': self.revision, 'targets': result}
