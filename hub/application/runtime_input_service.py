"""Source-authorized native input admission; no protocol or process I/O.

A machine observation proves freshness, never actor/account authority. The
independent binding reader must use the original launch's credential/workspace
provenance. Without that reader and an explicit version allowlist, live input
stays unavailable. Recovery uses source-owned read-only metadata and the
original operation; it never asks the command issuer to replay a request.
"""
from __future__ import annotations

import math
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, fields, replace

from fleet_core.runtime_input import (
    InterruptOutcome,
    RuntimeInputError,
    SteeringOutcome,
    runtime_target_digest,
    validate_interrupt_payload,
    validate_steering_payload,
)
from fleet_core.runtime_input_permit import RuntimeInputPermit, RuntimeInputPermitError
from hub.domain.runtime_input import (
    MAX_OBSERVATIONS,
    OPERATIONS,
    RuntimeCompletionEvidence,
    RuntimeInputScope,
    RuntimeObservation,
    digest,
    generation,
    identifier,
    validate_request_id,
    validate_token,
)


@dataclass(frozen=True, repr=False)
class RuntimeInputBinding:
    """Attested original launch scope, supplied by a source-owned reader.

    This is an internal port value, never an HTTP body. Its construction does
    not itself prove provenance; composition must install a trusted reader.
    """
    session_id: str
    machine_id: str
    attempt_id: str
    target_digest: str
    account_digest: str
    workspace_digest: str
    authority_revision: str
    can_control: bool
    # Older internal fixture readers may supply only the original scope. The
    # production Codex source adapter always supplies this complete identity.
    runtime_generation: str = ''
    turn_digest: str = ''
    runtime_protocol: str = ''
    protocol_version: str = ''
    attachment_identity: str = ''

    def __post_init__(self):
        if (any(not identifier(getattr(self, key)) for key in
                ('session_id', 'machine_id', 'attempt_id'))
                or any(not digest(getattr(self, key)) for key in
                       ('target_digest', 'account_digest', 'workspace_digest'))
                or type(self.can_control) is not bool
                or type(self.authority_revision) is not str
                or not re.fullmatch(r'[1-9][0-9]{0,15}', self.authority_revision)
                or int(self.authority_revision) >= 2**53):
            raise RuntimeInputError('invalid_runtime_input_binding')
        details = (self.runtime_generation, self.turn_digest, self.runtime_protocol,
                   self.protocol_version, self.attachment_identity)
        if any(value != '' for value in details) and (
                not generation(self.runtime_generation) or not digest(self.turn_digest)
                or not digest(self.attachment_identity)
                or not identifier(self.runtime_protocol) or not identifier(self.protocol_version)):
            raise RuntimeInputError('invalid_runtime_input_binding')
        if self.target_digest != runtime_target_digest(machine_id=self.machine_id,
                session_id=self.session_id, attempt_id=self.attempt_id,
                account_digest=self.account_digest, workspace_digest=self.workspace_digest):
            raise RuntimeInputError('invalid_runtime_input_binding')


class RuntimeInputService:
    def __init__(self, repository, sessions, supervisor, *, authorize=None,
                 binding_reader=None, protocol_versions=frozenset(), clock=time.time,
                 prompt_queue=None):
        if (type(protocol_versions) is not frozenset or any(
                type(value) is not tuple or len(value) != 3
                or any(type(part) is not str or not 1 <= len(part) <= 128 for part in value)
                for value in protocol_versions)):
            raise RuntimeInputError('invalid_runtime_input_policy')
        self.repository, self.sessions, self.supervisor = repository, sessions, supervisor
        self.authorize = authorize or (lambda _actor: False)
        self.binding_reader = binding_reader
        self.protocol_versions = protocol_versions
        self.clock = clock
        self.prompt_queue = prompt_queue

    def _now(self):
        try:
            value = self.clock()
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value < 2**53:
                raise ValueError()
            return float(value)
        except (ValueError, TypeError, OverflowError):
            raise RuntimeInputError('runtime_input_unavailable', 503) from None

    def _read(self, actor, session_id):
        # Validate actor using the same exact domain contract as storage.
        RuntimeInputScope(actor, session_id, '', '', False, False, '', '')
        try:
            if self.authorize(actor) is not True:
                raise RuntimeInputError('runtime_input_not_found', 404)
            row = self.sessions.inbox_read_context(session_id, actor)
            if (not isinstance(row, Mapping) or row.get('session_id') != session_id
                    or self.authorize(actor) is not True):
                raise RuntimeInputError('runtime_input_not_found', 404)
            return dict(row)
        except RuntimeInputError:
            raise
        except Exception as exc:
            status = 404 if getattr(exc, 'status', 503) in {403, 404, 409} else 503
            raise RuntimeInputError('runtime_input_not_found' if status == 404
                                    else 'runtime_input_unavailable', status) from None

    @staticmethod
    def _empty(actor, row, reason):
        return RuntimeInputScope(actor, row['session_id'], row.get('machine_id') or '',
            row.get('attempt_id') or '', True, False, '', '', reason_code=reason)

    def _context(self, actor, session_id):
        row = self._read(actor, session_id)
        if (not (type(row.get('managed')) in (bool, int) and row['managed'] == 1)
                or not session_id.startswith('runner_')
                or row.get('adoption_status') or row.get('launch_origin') == 'agf'
                or row.get('quarantined') or row.get('native_identity_revoked')
                or row.get('native_identity_state') != 'verified'
                or row.get('status') in {'closed', 'failed'}
                or row.get('current_state') not in {'running', 'thinking', 'tool_running',
                                                   'waiting_permission', 'waiting_input'}):
            return self._empty(actor, row, 'control_unavailable'), None
        if self.binding_reader is None:
            return self._empty(actor, row, 'account_binding_unverified'), None
        try:
            binding = self.binding_reader(row, actor)
            if type(binding) is not RuntimeInputBinding:
                return self._empty(actor, row, 'account_binding_unverified'), None
            binding.__post_init__()
            if any(getattr(binding, key) != row.get(key) for key in
                   ('session_id', 'machine_id', 'attempt_id')):
                return self._empty(actor, row, 'account_binding_unverified'), None
            if self.authorize(actor) is not True:
                raise RuntimeInputError('runtime_input_not_found', 404)
            scope = RuntimeInputScope(actor, binding.session_id, binding.machine_id,
                binding.attempt_id, True, binding.can_control, '', binding.target_digest,
                account_digest=binding.account_digest, workspace_digest=binding.workspace_digest)
            observation = self.repository.observation(scope)
            if observation is None:
                return replace(scope, can_control=False, reason_code='source_unavailable'), binding
            if binding.runtime_generation and (
                    binding.runtime_generation != observation['runtime_generation']
                    or binding.runtime_protocol != observation['runtime_protocol']
                    or binding.protocol_version != observation['protocol_version']):
                return replace(scope, can_control=False, reason_code='account_binding_unverified'), binding
            if (row.get('agent_family'), observation['runtime_protocol'],
                    observation['protocol_version']) not in self.protocol_versions:
                return replace(scope, can_control=False, reason_code='unsupported_version'), binding
            actions = self.supervisor.available_actions()
            capabilities = tuple(op for op in OPERATIONS if op in observation['capabilities']
                                 and OPERATIONS[op] in actions)
            reason = 'native_ack' if capabilities and binding.can_control else 'control_unavailable'
            return replace(scope, runtime_generation=observation['runtime_generation'],
                capabilities=capabilities, reason_code=reason), binding
        except RuntimeInputError:
            raise
        except Exception:
            raise RuntimeInputError('runtime_input_unavailable', 503) from None

    def capability(self, actor, session_id):
        try:
            scope, _binding = self._context(actor, session_id)
            if self.repository.lane_status(scope) is not None:
                return {'available': False, 'capabilities': [], 'runtime_generation': None,
                        'reason_code': 'writer_busy'}
            available = scope.can_control and bool(scope.capabilities)
            return {'available': available,
                'capabilities': list(scope.capabilities) if available else [],
                'runtime_generation': scope.runtime_generation if available else None,
                'reason_code': scope.reason_code}
        except RuntimeInputError as exc:
            return {'available': False, 'capabilities': [], 'runtime_generation': None,
                    'reason_code': 'source_unavailable' if exc.status == 503 else 'control_unavailable'}

    @staticmethod
    def _submission(operation, raw):
        if type(operation) is not str or operation not in OPERATIONS:
            raise RuntimeInputError('invalid_runtime_input_operation')
        expected = {'client_token', 'expected_runtime_generation'}
        if operation == 'steer':
            expected.add('text')
        if not isinstance(raw, Mapping) or set(raw) != expected:
            raise RuntimeInputError('invalid_payload')
        validate_token(raw['client_token'])
        payload = {key: value for key, value in raw.items() if key != 'client_token'}
        payload['request_id'] = 'syntax_only'
        (validate_steering_payload if operation == 'steer' else validate_interrupt_payload)(payload)
        return dict(raw)

    def submit(self, actor, session_id, operation, raw):
        value = self._submission(operation, raw)
        scope, original_binding = self._context(actor, session_id)

        def enqueue(conn, target, op, payload, request_id):
            # Re-read actor/source/account policy inside original outbox writer
            # admission. Remote revocation still has an explicit permit lease.
            fresh, binding = self._context(actor, session_id)
            if (not fresh.can_control or binding is None or fresh != target
                    or binding != original_binding):
                raise RuntimeInputError('authorization_revoked', 403)
            return self.supervisor.enqueue_runtime_input(target, op, payload, request_id,
                                                         connection=conn)

        return self.repository.submit(scope, operation, value['client_token'], value.get('text'),
            value['expected_runtime_generation'], enqueue)

    def lookup(self, actor, session_id, client_token):
        validate_token(client_token)
        row = self._read(actor, session_id)
        scope = self._empty(actor, row, 'control_unavailable')
        value = self.repository.lookup(scope, client_token)
        if value is None:
            raise RuntimeInputError('runtime_input_not_found', 404)
        return value

    @staticmethod
    def _fallback_submission(request_id, raw):
        validate_request_id(request_id)
        if not isinstance(raw, Mapping) or set(raw) != {'client_token'}:
            raise RuntimeInputError('invalid_payload')
        return validate_token(raw['client_token'])

    def queue_fallback(self, actor, session_id, request_id, raw):
        token = self._fallback_submission(request_id, raw)
        row = self._read(actor, session_id)
        scope = self._empty(actor, row, 'control_unavailable')
        if self.prompt_queue is None:
            from fleet_core.prompt_queue import QueueError
            raise QueueError('queue_unavailable', 503)

        def admission(conn):
            # The native operation's original account/workspace binding and
            # the current queue authority must both still authorize the handoff.
            # Fresh native generations/protocols do not authorize queue writes.
            current = self._read(actor, session_id)
            if (self.binding_reader is None or current.get('quarantined')
                    or current.get('native_identity_revoked')
                    or not (type(current.get('managed')) in (bool, int) and current['managed'] == 1)
                    or not session_id.startswith('runner_')
                    or current.get('adoption_status') or current.get('launch_origin') == 'agf'
                    or current.get('native_identity_state') != 'verified'):
                raise RuntimeInputError('authorization_revoked', 403)
            binding = self.binding_reader(current, actor)
            if type(binding) is not RuntimeInputBinding:
                raise RuntimeInputError('account_binding_unverified', 403)
            binding.__post_init__()
            if any(getattr(binding, key) != current.get(key) for key in
                   ('session_id', 'machine_id', 'attempt_id')):
                raise RuntimeInputError('authorization_revoked', 403)
            _row, target = self.prompt_queue.read_context(session_id, actor, connection=conn)
            if self.authorize(actor) is not True:
                raise RuntimeInputError('authorization_revoked', 403)
            original = RuntimeInputScope(actor, binding.session_id, binding.machine_id,
                binding.attempt_id, True, binding.can_control, '', binding.target_digest,
                account_digest=binding.account_digest, workspace_digest=binding.workspace_digest)
            return original, target

        return self.repository.queue_fallback(scope, request_id, token,
                                              self.prompt_queue.repository, admission)

    def lookup_queue_fallback(self, actor, session_id, request_id, raw):
        token = self._fallback_submission(request_id, raw)
        row = self._read(actor, session_id)
        return self.repository.lookup_queue_fallback(
            self._empty(actor, row, 'control_unavailable'), request_id, token)

    def authorize_dispatch(self, machine_id, command_id):
        command = self.repository.command_binding(machine_id, command_id)
        if command is None:
            raise RuntimeInputError('runtime_input_not_found', 404)
        now = self._now()
        if (command['status'] != 'delivered' or command['dispatched_s'] <= 0
                or not command['issued_s'] <= now < command['expires_s']
                or command['receipt_status'] not in (None, '', 'accepted', 'executing')):
            raise RuntimeInputError('authorization_revoked', 403)
        scope, binding = self._context(command['actor_id'], command['session_id'])
        if (not scope.can_control or command['operation'] not in scope.capabilities or binding is None
                or any(command[key] != getattr(scope, key) for key in
                    ('session_id', 'machine_id', 'attempt_id', 'runtime_generation',
                     'target_digest', 'account_digest', 'workspace_digest'))):
            raise RuntimeInputError('authorization_revoked', 403)
        now = self._now()
        if not command['issued_s'] <= now < command['expires_s']:
            raise RuntimeInputError('authorization_revoked', 403)
        kwargs = {key: command[key] for key in ('command_id', 'request_id', 'action',
            'session_id', 'machine_id', 'target_digest', 'runtime_generation')}
        kwargs.update(authority_revision=binding.authority_revision,
            issued_at=now, command_expires_at=command['expires_s'])
        try:
            raw = self.supervisor.issue_runtime_input_permit(**kwargs)
            permit = RuntimeInputPermit.from_wire(raw)
            if (any(getattr(permit, key) != value for key, value in kwargs.items()
                    if key != 'command_expires_at') or permit.expires_at > command['expires_s']):
                raise RuntimeInputPermitError('invalid_runtime_input_permit')
            self.supervisor.audit_runtime_input_permit(command_id=command_id,
                request_id=command['request_id'], machine_id=machine_id,
                authority_revision=binding.authority_revision,
                issued_at=permit.issued_at, expires_at=permit.expires_at)
            return permit.wire()
        except Exception:
            raise RuntimeInputError('runtime_input_unavailable', 503) from None

    def ingest_observations(self, machine_id, raw):
        if type(raw) is not list or len(raw) > MAX_OBSERVATIONS:
            raise RuntimeInputError('invalid_runtime_input_observation')
        required = {field.name for field in fields(RuntimeObservation)}
        values = []
        for value in raw:
            if (not isinstance(value, Mapping) or set(value) != required
                    or value.get('machine_id') != machine_id or type(value.get('capabilities')) is not list):
                raise RuntimeInputError('invalid_runtime_input_observation')
            values.append(RuntimeObservation(**{**value, 'capabilities': tuple(value['capabilities'])}))
        return {'accepted': self.repository.observe(machine_id, tuple(values))}

    def record_outcome(self, machine_id, raw):
        if (not isinstance(raw, Mapping) or set(raw) not in
                ({'command_id', 'outcome'}, {'command_id', 'outcome', 'evidence'})):
            raise RuntimeInputError('invalid_runtime_input_outcome')
        command = self.repository.command_binding(machine_id, raw['command_id'])
        if command is None:
            raise RuntimeInputError('runtime_input_not_found', 404)
        value = raw['outcome']
        kind = InterruptOutcome if command['operation'] == 'interrupt' else SteeringOutcome
        if not isinstance(value, Mapping) or set(value) != {field.name for field in fields(kind)}:
            raise RuntimeInputError('invalid_runtime_input_outcome')
        outcome = kind(**value)
        if outcome.request_id != command['request_id'] or command['dispatched_s'] <= 0:
            raise RuntimeInputError('invalid_runtime_input_outcome')
        evidence = None
        if 'evidence' in raw:
            proof = raw['evidence']
            if not isinstance(proof, Mapping) or set(proof) != {field.name for field in fields(RuntimeCompletionEvidence)}:
                raise RuntimeInputError('invalid_runtime_input_evidence')
            evidence = RuntimeCompletionEvidence(**proof)
            if any(getattr(evidence, key) != command[key] for key in
                    ('command_id', 'request_id', 'machine_id', 'session_id', 'runtime_generation', 'target_digest')):
                raise RuntimeInputError('invalid_runtime_input_evidence')
        result = self.repository.record_outcome(machine_id, command['command_id'], outcome)
        if evidence is not None:
            # Immutable outcome and exact proof are separately retryable. An
            # error preserves the first receipt; a retry never reissues input.
            self.repository.append_evidence(machine_id, evidence)
            # Read the actual lane decision through the immutable replay path.
            result = self.repository.record_outcome(machine_id, command['command_id'], outcome)
        return result
