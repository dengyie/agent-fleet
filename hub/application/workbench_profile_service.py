"""Owner-scoped native preferences and receipt-first atomic profile launch."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import nullcontext
import hashlib
import re

from agent_profiles import EXECUTABLE_AGENT_TYPES
from hub.application.errors import ApplicationError
from hub.domain.agent_profiles import (
    ProfileError, canonical_json, profile_definition, profile_launch,
    validate_actor, validate_profile_id, validate_revision, validate_snapshot, validate_token,
)

_FIELDS = frozenset({'display_name', 'registered_project_id', 'registered_project_revision', 'family',
    'model_profile_id', 'provider_account_id', 'provider_account_revision', 'enabled'})
_REQUIRED = frozenset({'display_name', 'registered_project_id', 'registered_project_revision', 'family'})
_PROJECT = re.compile(r'rproj_[a-f0-9]{64}\Z')
_REVISION = re.compile(r'[a-f0-9]{64}\Z')
_ACCOUNT = re.compile(r'pa_[a-f0-9]{32}\Z')


def _safe_match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _payload(raw, *, partial=False):
    """Syntax and canonical name normalization happen before receipt lookup."""
    if (not isinstance(raw, Mapping) or set(raw) - _FIELDS or not raw
            or not partial and not _REQUIRED <= set(raw)):
        raise ProfileError('invalid_profile')
    value = dict(raw)
    if value.get('model_profile_id') is not None:
        raise ProfileError('profile_model_unsupported', 409)
    if 'display_name' in value:
        name = value['display_name']
        if (not isinstance(name, str) or not 1 <= len(name) <= 256
                or any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in name)
                or not 1 <= len(name.strip()) <= 80):
            raise ProfileError('invalid_profile_name')
        value['display_name'] = name.strip()
    for field, pattern, code in (
        ('registered_project_id', _PROJECT, 'registered_project_not_found'),
        ('registered_project_revision', _REVISION, 'registered_project_revision_conflict')):
        if field in value and not _safe_match(pattern, value[field]):
            raise ProfileError(code, 404 if field == 'registered_project_id' else 409)
    if 'family' in value and (not isinstance(value['family'], str) or value['family'] not in EXECUTABLE_AGENT_TYPES):
        raise ProfileError('invalid_profile_family')
    if 'enabled' in value and type(value['enabled']) is not bool:
        raise ProfileError('invalid_profile')
    if 'provider_account_id' in value and value['provider_account_id'] is not None:
        if not _safe_match(_ACCOUNT, value['provider_account_id']):
            raise ProfileError('invalid_profile_account')
    if 'provider_account_revision' in value and value['provider_account_revision'] is not None:
        validate_revision(value['provider_account_revision'])
    return value


def _submission_digest(actor, operation, profile_id, expected_revision, payload):
    value = {'actor': actor, 'operation': operation, 'profile_id': profile_id,
             'expected_revision': expected_revision, 'payload': payload}
    return hashlib.sha256(canonical_json(value).encode('utf-8')).hexdigest()


class WorkbenchProfileService:
    def __init__(self, repository, registry, task_service, *, provider_accounts=None, native_authorized=None):
        self.repository, self.registry, self.tasks = repository, registry, task_service
        self.accounts = provider_accounts
        self._authorize = native_authorized

    def _actor(self, actor):
        validate_actor(actor)
        self.registry.authorize(actor)
        if self._authorize is not None:
            try:
                allowed = self._authorize(actor) is True
            except Exception:
                allowed = False
            if not allowed:
                raise ProfileError('forbidden', 403)

    @staticmethod
    def _profile_result(profile, changed):
        return {'ok': True, 'created': changed, 'replayed': not changed, 'profile': profile.to_dict()}

    def targets(self, actor):
        self._actor(actor)
        return self.registry.public_targets(actor)

    def capabilities(self, actor):
        self._actor(actor)
        return {'enabled': True}

    def list(self, actor):
        self._actor(actor)
        return {'ok': True, 'profiles': [profile.to_dict() for profile in self.repository.list(actor, limit=100)]}

    def _account_reference(self, actor, definition):
        if definition.family != 'agy':
            return
        if self.accounts is None or not callable(getattr(self.accounts, 'get', None)):
            raise ProfileError('provider_accounts_unavailable', 409)
        try:
            response = self.accounts.get(definition.provider_account_id, actor)
        except ApplicationError as exc:
            raise ProfileError(exc.code, exc.status) from None
        row = response.get('account') if isinstance(response, Mapping) else None
        if (not isinstance(row, Mapping) or row.get('account_id') != definition.provider_account_id
                or row.get('machine') != definition.registration.machine_id
                or row.get('owner_id', actor) != actor):
            raise ProfileError('provider_account_not_found', 404)
        if (type(row.get('revision')) is not int
                or row['revision'] != definition.provider_account_revision):
            raise ProfileError('provider_account_revision_conflict', 409)

    def _definition(self, actor, payload):
        registration = self.registry.resolve(actor, payload['registered_project_id'],
                                             payload['registered_project_revision'])
        definition = profile_definition(actor, payload, registration)
        self._account_reference(actor, definition)
        return definition

    def create(self, actor, raw):
        self._actor(actor)
        if not isinstance(raw, Mapping) or set(raw) != {'client_token', 'profile'}:
            raise ProfileError('invalid_profile')
        token = validate_token(raw['client_token'])
        payload = _payload(raw['profile'])
        digest = _submission_digest(actor, 'create', None, None, payload)
        prior = self.repository.lookup_profile_mutation(actor, 'create', token, digest)
        if prior is not None:
            return self._profile_result(prior, False)
        definition = self._definition(actor, payload)
        profile, created = self.repository.create(actor, token, definition, submission_digest=digest)
        return self._profile_result(profile, created)

    def mutate(self, actor, profile_id, raw):
        self._actor(actor)
        validate_profile_id(profile_id)
        if not isinstance(raw, Mapping) or set(raw) != {'request_id', 'expected_revision', 'patch'}:
            raise ProfileError('invalid_profile_mutation')
        token = validate_token(raw['request_id'])
        revision = validate_revision(raw['expected_revision'])
        patch = _payload(raw['patch'], partial=True)
        digest = _submission_digest(actor, 'mutate', profile_id, revision, patch)
        prior = self.repository.lookup_profile_mutation(actor, 'mutate', token, digest)
        if prior is not None:
            return self._profile_result(prior, False)
        current = self.repository.get(actor, profile_id)
        if current.revision != revision:
            raise ProfileError('profile_revision_conflict', 409)
        value = {key: val for key, val in current.definition.to_dict().items() if key in _FIELDS}
        definition = self._definition(actor, _payload({**value, **patch}))
        profile, changed = self.repository.mutate(actor, profile_id, token, revision,
            definition, submission_digest=digest)
        return self._profile_result(profile, changed)

    def _launch_admission(self, actor, profile):
        self._actor(actor)
        definition = profile.definition
        if definition.model_profile_id is not None:
            raise ProfileError('profile_model_unsupported', 409)
        if not definition.enabled:
            raise ProfileError('profile_disabled', 409)
        registration = self.registry.resolve(actor, definition.registration.project_id,
                                             definition.registration.revision)
        if registration != definition.registration:
            raise ProfileError('registered_project_revision_conflict', 409)
        self.registry.assert_installed(registration, definition.family)

    def _launch_result(self, actor, receipt):
        try:
            task = self.tasks.task_repo.get_task(receipt['task_id'])
        except Exception:
            raise ProfileError('profile_launch_unavailable', 410) from None
        if not isinstance(task, Mapping) or task.get('requested_by') != actor:
            raise ProfileError('profile_launch_unavailable', 410)
        snapshot = validate_snapshot(receipt['snapshot'])
        return {'ok': True, 'created': receipt['created'], 'task': self.tasks._public_task(task),
                'profile_snapshot': snapshot}

    def launch(self, actor, profile_id, raw):
        self._actor(actor)
        request = profile_launch(profile_id, raw)
        prior = self.repository.lookup_launch(actor, request)
        if prior is not None:
            return self._launch_result(actor, prior)
        profile = self.repository.get(actor, profile_id)
        if profile.revision != request.expected_profile_revision:
            raise ProfileError('profile_revision_conflict', 409)
        self._launch_admission(actor, profile)
        definition = profile.definition
        admission = nullcontext(None)
        if definition.family == 'agy':
            if self.accounts is None or not callable(getattr(self.accounts, 'task_admission', None)):
                raise ProfileError('profile_account_admission_unavailable', 503)
            admission = self.accounts.task_admission(definition.provider_account_id,
                definition.registration.machine_id, actor,
                expected_revision=definition.provider_account_revision)
        try:
            with admission as binding:
                def validate_profile(current):
                    self._launch_admission(actor, current)
                    if current.definition.family == 'agy':
                        expected = {'account_id': current.definition.provider_account_id,
                            'owner_id': actor, 'machine': current.definition.registration.machine_id,
                            'revision': current.definition.provider_account_revision}
                        if not isinstance(binding, Mapping) or dict(binding) != expected:
                            raise ProfileError('provider_account_revision_conflict', 409)
                receipt = self.repository.launch(actor, request,
                    create_task=self.tasks.task_repo.create_task, validate_profile=validate_profile)
        except ApplicationError as exc:
            raise ProfileError(exc.code, exc.status) from None
        if receipt['created']:
            snapshot = receipt['snapshot']
            self.tasks._emit('task_queued', snapshot['machine_id'], receipt['task_id'], 'queued')
        return self._launch_result(actor, receipt)

    def launch_receipt(self, actor, profile_id, token):
        self._actor(actor)
        validate_profile_id(profile_id)
        validate_token(token)
        receipt = self.repository.launch_receipt(actor, profile_id, token)
        if receipt is None:
            raise ProfileError('profile_launch_not_found', 404)
        return self._launch_result(actor, receipt)
