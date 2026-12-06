"""Explicit same-owner signed input and a durable immutable first-outcome log.

No process discovery, transport creation, account inference or writer claim is
performed here. The original Supervisor lane and already-running owner are
required. A short permit is checked again by that owner's mailbox dispatch.
"""
from __future__ import annotations

import hashlib
import re
import threading
import time
import secrets
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from fleet_core import control
from fleet_core.identity import ProcessIdentity
from fleet_core.locking import LockBusy, OwnedLock, owner_path
from fleet_core.runtime_input import (
    RUNTIME_INPUT_REASONS,
    InterruptOutcome,
    RuntimeInputError,
    SteeringOutcome,
)
from fleet_core.runtime_input_permit import verify_runtime_input_permit
from tools.providers.runtime_input import RuntimeBinding, RuntimeBindingRegistry
from tools.providers.runtime_input_mailbox import (
    RuntimeInputMailbox,
    _owner_record,
    _private,
    _read,
    _write,
)

_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')
_FILE = re.compile(r'[a-f0-9]{64}\.json\Z')
_MAX_RECORDS = 256
_MAX_PUBLICATION = 32
_EVIDENCE_FIELDS = frozenset({'request_id', 'command_id', 'machine_id', 'session_id',
    'runtime_generation', 'target_digest', 'foreground_ended', 'writer_released',
    'children_released', 'proof_digest'})
_FIELDS = frozenset({'schema_version', 'command_id', 'action', 'request_id',
    'command_digest', 'outcome'})


def _completion_evidence(raw):
    """Node syntax mirror of the Hub's exact opaque proof wire contract."""
    if (not isinstance(raw, Mapping) or set(raw) != _EVIDENCE_FIELDS
            or any(type(raw[key]) is not str or _ID.fullmatch(raw[key]) is None
                for key in ('command_id', 'machine_id', 'session_id'))
            or type(raw['request_id']) is not str
            or re.fullmatch(r'ri_[a-f0-9]{32}', raw['request_id']) is None
            or type(raw['runtime_generation']) is not str
            or re.fullmatch(r'rig_[a-f0-9]{64}', raw['runtime_generation']) is None
            or any(type(raw[key]) is not str or re.fullmatch(r'[a-f0-9]{64}', raw[key]) is None
                for key in ('target_digest', 'proof_digest'))
            or any(type(raw[key]) is not bool for key in
                ('foreground_ended', 'writer_released', 'children_released'))):
        raise RuntimeInputError('invalid_runtime_input_evidence')
    return dict(raw)


def outcome(action, request_id, state, reason):
    if action == 'interrupt_native_turn':
        return InterruptOutcome(request_id, state, reason, False)
    return SteeringOutcome(request_id, state, reason)


def legacy_receipt(value):
    if value['state'] == 'accepted':
        return 'succeeded', 'native_input_accepted'
    if value['state'] == 'unknown':
        return 'failed', 'native_input_unknown'
    return 'rejected', value['reason_code']


class NativeInputOutcomeStore:
    """Bounded private log; dispatching is durable before any possible write.

    The first terminal outcome is immutable. A crash leaving dispatching is
    recovered as unknown and can only be uploaded, never executed again.
    """
    def __init__(self, root):
        self.root = Path(root) if root is not None else None

    @contextmanager
    def _locked(self):
        if self.root is None:
            raise RuntimeInputError('source_unavailable', 503)
        _private(self.root, directory=True, create=True)
        lock_path = self.root / '.outcomes.lock'
        _private(lock_path, create=True)
        sidecar = owner_path(lock_path)
        if sidecar.exists() or sidecar.is_symlink():
            _private(sidecar)
        lock = OwnedLock(lock_path, purpose='native-input-outcomes')
        try:
            lock.acquire(timeout=.1)
        except LockBusy:
            raise RuntimeInputError('writer_busy', 409) from None
        try:
            yield
        finally:
            lock.release()

    def _path(self, command_id):
        if type(command_id) is not str or _ID.fullmatch(command_id) is None:
            raise RuntimeInputError('invalid_runtime_input_command')
        return self.root / (hashlib.sha256(command_id.encode('utf-8')).hexdigest() + '.json')

    def _proof_path(self, command_id):
        if type(command_id) is not str or _ID.fullmatch(command_id) is None:
            raise RuntimeInputError('invalid_runtime_input_command')
        return self.root / (hashlib.sha256(command_id.encode('utf-8')).hexdigest() + '.proof.json')

    def _record(self, path):
        value = _read(path)
        if (set(value) != _FIELDS or type(value['schema_version']) is not int
                or value['schema_version'] != 1 or value['action'] not in control.RUNTIME_INPUT_ACTIONS
                or type(value['request_id']) is not str or _ID.fullmatch(value['request_id']) is None
                or type(value['command_digest']) is not str
                or re.fullmatch(r'[a-f0-9]{64}', value['command_digest']) is None
                or self._path(value['command_id']) != path):
            raise RuntimeInputError('invalid_runtime_input_record', 409)
        if value['outcome'] is not None:
            raw = value['outcome']
            fields = {'request_id', 'state', 'reason_code'}
            if value['action'] == 'interrupt_native_turn':
                fields.add('completion_observed')
            if not isinstance(raw, dict) or set(raw) != fields:
                raise RuntimeInputError('invalid_runtime_input_record', 409)
            parsed = (InterruptOutcome if value['action'] == 'interrupt_native_turn'
                      else SteeringOutcome)(**raw)
            if parsed.request_id != value['request_id']:
                raise RuntimeInputError('invalid_runtime_input_record', 409)
        return value

    def _files(self):
        files = [p for p in self.root.iterdir() if _FILE.fullmatch(p.name)]
        if len(files) > _MAX_RECORDS:
            raise RuntimeInputError('runtime_input_record_limit', 409)
        return sorted(files)

    def begin(self, command):
        clean = control.validated_control_payload(command['action'], command.get('payload'))
        record = {'schema_version': 1, 'command_id': command['command_id'],
            'action': command['action'], 'request_id': clean['request_id'],
            'command_digest': hashlib.sha256(control.payload_bytes(command)).hexdigest(),
            'outcome': None}
        with self._locked():
            path = self._path(command['command_id'])
            if path.exists() or path.is_symlink():
                self._record(path)
                return False
            if len(self._files()) >= _MAX_RECORDS:
                raise RuntimeInputError('runtime_input_record_limit', 409)
            _write(path, record)
            return True

    def _original(self, path, recover=None):
        value = self._record(path)
        if value['outcome'] is None:
            original = recover() if callable(recover) else None
            if original is not None:
                kind = InterruptOutcome if value['action'] == 'interrupt_native_turn' else SteeringOutcome
                result = kind(**original['outcome'])
                if original['action'] != value['action'] or result.request_id != value['request_id']:
                    raise RuntimeInputError('runtime_input_command_conflict', 409)
                value['outcome'] = asdict(result)
            else:
                value['outcome'] = asdict(outcome(value['action'], value['request_id'],
                    'unknown', 'native_input_unknown'))
            _write(path, value)
        return {'command_id': value['command_id'], 'outcome': value['outcome']}

    def lookup(self, command_id, *, recover=None):
        if self.root is None or not self.root.exists():
            return None
        with self._locked():
            path = self._path(command_id)
            try:
                return self._original(path, recover)
            except FileNotFoundError:
                return None

    def finish(self, command, result):
        with self._locked():
            path = self._path(command['command_id'])
            value = self._record(path)
            if (value['command_digest'] != hashlib.sha256(control.payload_bytes(command)).hexdigest()
                    or result.request_id != value['request_id']):
                raise RuntimeInputError('runtime_input_command_conflict', 409)
            if value['outcome'] is None:
                value['outcome'] = asdict(result)
                _write(path, value)
            return {'command_id': value['command_id'], 'outcome': value['outcome']}

    def remember_original(self, command_id, action, original):
        """Import only an original owner mailbox receipt, never a new request."""
        result = (InterruptOutcome if action == 'interrupt_native_turn' else SteeringOutcome)(**original)
        with self._locked():
            path = self._path(command_id)
            if path.exists() or path.is_symlink():
                return self._original(path)
            if len(self._files()) >= _MAX_RECORDS:
                raise RuntimeInputError('runtime_input_record_limit', 409)
            record = {'schema_version': 1, 'command_id': command_id, 'action': action,
                'request_id': result.request_id, 'outcome': asdict(result),
                'command_digest': hashlib.sha256(control.canonical_json_bytes({
                    'command_id': command_id, 'action': action, 'outcome': asdict(result)})).hexdigest()}
            _write(path, record)
            return {'command_id': command_id, 'outcome': record['outcome']}

    def _publication_candidates(self, paths, limit, start):
        if (type(limit) is not int or not 1 <= limit <= _MAX_PUBLICATION
                or type(start) is not int or start < 0):
            raise RuntimeInputError('invalid_runtime_input_operation')
        if not paths:
            return [], 0
        start %= len(paths)
        selected = (paths[start:] + paths[:start])[:limit]
        return selected, (start + len(selected)) % len(paths)

    def scan_outcomes(self, *, recover=None, limit=32, start=0):
        """Scan bounded candidates; corrupt metadata never stalls healthy rows."""
        if self.root is None or not self.root.exists():
            return [], 0
        with self._locked():
            paths, next_cursor = self._publication_candidates(self._files(), limit, start)
            values = []
            for path in paths:
                try:
                    values.append(self._original(path, (lambda path=path: recover(
                        self._record(path)['command_id'])) if callable(recover) else None))
                except Exception:  # noqa: BLE001 - Retain corrupt evidence without inventing an outcome.
                    continue
            return values, next_cursor

    def replay(self, *, recover=None, limit=32, start=0):
        return self.scan_outcomes(recover=recover, limit=limit, start=start)[0]

    def save_proof(self, command_id, evidence):
        """Persist one immutable completion proof without native identifiers."""
        proof = _completion_evidence(evidence)
        if proof['command_id'] != command_id:
            raise RuntimeInputError('runtime_input_evidence_conflict', 409)
        with self._locked():
            original = self._record(self._path(command_id))
            if original['request_id'] != proof['request_id']:
                raise RuntimeInputError('runtime_input_evidence_conflict', 409)
            path = self._proof_path(command_id)
            value = {'schema_version': 1, 'command_id': command_id,
                'evidence': proof}
            if path.exists() or path.is_symlink():
                current = _read(path)
                if current != value:
                    raise RuntimeInputError('runtime_input_evidence_conflict', 409)
                return dict(current['evidence'])
            proofs = [p for p in self.root.iterdir() if p.name.endswith('.proof.json')]
            if len(proofs) >= _MAX_RECORDS:
                raise RuntimeInputError('runtime_input_record_limit', 409)
            _write(path, value)
            return dict(value['evidence'])

    def proof(self, command_id):
        if self.root is None or not self.root.exists():
            return None
        with self._locked():
            path = self._proof_path(command_id)
            try:
                value = _read(path)
            except FileNotFoundError:
                return None
            return self._proof_record(path, value)

    def _proof_record(self, path, value=None):
        value = _read(path) if value is None else value
        if (set(value) != {'schema_version', 'command_id', 'evidence'}
                or type(value['schema_version']) is not int or value['schema_version'] != 1
                or self._proof_path(value['command_id']) != path):
            raise RuntimeInputError('invalid_runtime_input_record', 409)
        proof = _completion_evidence(value['evidence'])
        original = self._record(self._path(value['command_id']))
        if proof['command_id'] != value['command_id'] or proof['request_id'] != original['request_id']:
            raise RuntimeInputError('runtime_input_evidence_conflict', 409)
        return proof

    def scan_proofs(self, *, limit=32, start=0):
        if self.root is None or not self.root.exists():
            return [], 0
        with self._locked():
            values = []
            paths = sorted(p for p in self.root.iterdir() if p.name.endswith('.proof.json'))
            if len(paths) > _MAX_RECORDS:
                raise RuntimeInputError('runtime_input_record_limit', 409)
            paths, next_cursor = self._publication_candidates(paths, limit, start)
            for path in paths:
                try:
                    values.append(self._proof_record(path))
                except Exception:  # noqa: BLE001 - Corrupt local proof is neither authority nor a batch barrier.
                    continue
            return values, next_cursor

    def proofs(self, *, limit=32, start=0):
        return self.scan_proofs(limit=limit, start=start)[0]


class RuntimeInputOwner:
    """A private reference to the original local lane, binding and owner pump."""
    def __init__(self, supervisor, worker):
        self.supervisor, self.worker = supervisor, worker
        self.registry, self.lane, self.binding = worker.registry, worker.lane, worker.binding
        self.mailbox, self.adapter = worker.mailbox, worker.adapter
        self.target_digest = self.lane._target_digest
        self._dispatch = worker.adapter.begin_dispatch
        self._grants, self._lock = {}, threading.RLock()
        state = getattr(supervisor, '_runtime_input_publication_state', None)
        if state is None:
            state = {'owner': ProcessIdentity.current(),
                'boot': 'boot_' + secrets.token_hex(16), 'sequence': 0,
                'lock': threading.RLock()}
            supervisor._runtime_input_publication_state = state
        self._publication_state = state
        self._proofs = {}
        self._proof_cursor = 0

    @classmethod
    def register(cls, supervisor, worker, *, enabled=False):
        from tools.providers.codex_app_server_worker import CodexAppServerWorker
        from tools.supervisor.runtime_input import _SupervisorInputLane
        if type(enabled) is not bool or not enabled:
            raise RuntimeInputError('unsupported_version', 409)
        if (type(worker) is not CodexAppServerWorker
                or type(worker.lane) is not _SupervisorInputLane
                or worker.lane._supervisor is not supervisor
                or type(worker.registry) is not RuntimeBindingRegistry
                or worker.lane.registry is not worker.registry
                or not isinstance(worker.binding, RuntimeBinding)
                or worker.binding.owner != ProcessIdentity.current()
                or worker.registry.owner != ProcessIdentity.current()
                or worker.registry.current(worker.binding.session_id) != worker.binding
                or worker.adapter.registry is not worker.registry
                or worker.adapter.lane is not worker.lane or worker.adapter.binding != worker.binding
                or type(worker.mailbox) is not RuntimeInputMailbox or not worker.enabled
                or not worker.mailbox.enabled or worker.mailbox.session_id != worker.binding.session_id
                or worker._input_controller is not None):
            raise RuntimeInputError('source_unavailable', 409)
        with worker.lane.locked():
            reason = worker.lane.check(worker.binding)
            if reason:
                raise RuntimeInputError(reason, 409)
            if worker.mailbox._owner()['runtime_generation'] != worker.binding.runtime_generation:
                raise RuntimeInputError('stale_runtime_generation', 409)
            owner = cls(supervisor, worker)
            worker._input_controller = owner
            supervisor._runtime_input_owners[worker.binding.session_id] = owner
            return owner

    def _check(self, command):
        binding, worker = self.binding, self.worker
        target = command['target']
        if (binding.owner != ProcessIdentity.current()
                or worker._input_controller is not self or worker.registry is not self.registry
                or worker.lane is not self.lane or worker.binding != binding
                or worker.mailbox is not self.mailbox or worker.adapter is not self.adapter
                or self.adapter.binding != binding or self.adapter.registry is not self.registry
                or self.adapter.lane is not self.lane
                or self.supervisor._runtime_input_owners.get(binding.session_id) is not self):
            return 'source_unavailable'
        if self.registry.check_binding(binding):
            return 'stale_runtime_generation'
        reason = self.lane.check(binding)
        if reason:
            return reason
        entry = self.supervisor._entries.get(binding.session_id)
        if (entry is None or target.get('machine_id') != self.supervisor._machine_id
                or target.get('session_id') != binding.session_id
                or target.get('attempt_id') != entry.manifest.attempt_id
                or self.lane._current_target_digest(binding) != self.target_digest
                or self.lane._target_digest != self.target_digest):
            return 'authorization_revoked'
        if entry.manifest.state != 'running':
            return 'no_active_turn'
        if command['payload']['expected_runtime_generation'] != binding.runtime_generation:
            return 'stale_runtime_generation'
        return None

    def _publication_check(self):
        """Owner/binding gate shared by observation and completion publication."""
        from tools.providers.codex_app_server import CodexAppServerAdapter
        binding, worker = self.binding, self.worker
        entry = self.supervisor._entries.get(binding.session_id)
        if (binding.owner != ProcessIdentity.current() or entry is None
                or self.registry.owner != ProcessIdentity.current()
                or worker._input_controller is not self
                or self.supervisor._runtime_input_owners.get(binding.session_id) is not self
                or getattr(self.supervisor, '_runtime_input_publication_state', None) is not self._publication_state
                or self._publication_state['owner'] != ProcessIdentity.current()
                or worker.registry is not self.registry or worker.binding != binding
                or type(self.adapter) is not CodexAppServerAdapter
                or self.adapter.binding != binding or self.adapter.registry is not self.registry
                or self.adapter.lane is not self.lane or not self.adapter.enabled
                or not worker.enabled or not self.mailbox.enabled
                or worker.lane is not self.lane or worker.adapter is not self.adapter
                or worker.mailbox is not self.mailbox or self.registry.current(binding.session_id) != binding
                or self.registry.check_binding(binding)
                or entry.manifest.session_id != binding.session_id
                or entry.manifest.machine_id != self.supervisor._machine_id
                or entry.manifest.agent != 'codex'
                or self.lane._authority(binding)
                or self.lane._current_target_digest(binding) != self.target_digest
                or self.lane._target_digest != self.target_digest):
            raise RuntimeInputError('source_unavailable', 409)
        if (binding.runtime_protocol != 'codex-app-server'
                or binding.protocol_version != '0.160.0'):
            raise RuntimeInputError('unsupported_version', 409)
        attempt = entry.manifest.attempt_id if entry is not None else None
        if not isinstance(attempt, str) or not attempt:
            raise RuntimeInputError('source_unavailable', 409)
        with self.mailbox._locked():
            if self.mailbox._owner() != _owner_record(binding):
                raise RuntimeInputError('source_unavailable', 409)
        return binding, entry, attempt

    def runtime_observation(self):
        """Return one bounded source-owned observation; never derives authority."""
        with self.lane.locked(), self._lock:
            binding, entry, attempt = self._publication_check()
            if self.lane.check(binding) or entry.manifest.state != 'running':
                raise RuntimeInputError('source_unavailable', 409)
            capabilities = self.adapter.capabilities(binding.session_id)
            if not capabilities:
                raise RuntimeInputError('source_unavailable', 409)
            with self._publication_state['lock']:
                if self._publication_state['sequence'] >= 2**63 - 1:
                    raise RuntimeInputError('runtime_input_record_limit', 409)
                self._publication_state['sequence'] += 1
                sequence = self._publication_state['sequence']
            return {
                'machine_id': self.supervisor._machine_id,
                'session_id': binding.session_id, 'attempt_id': attempt,
                'node_boot_id': self._publication_state['boot'], 'sequence': sequence,
                'runtime_generation': binding.runtime_generation,
                'target_digest': self.target_digest,
                'account_digest': binding.account_digest,
                'workspace_digest': binding.workspace_digest,
                'capabilities': [op for op, native in (
                    ('steer', 'steer_native_turn'), ('interrupt', 'interrupt_native_turn'))
                    if native in capabilities],
                'runtime_protocol': binding.runtime_protocol,
                'protocol_version': binding.protocol_version,
            }

    def completion_proof(self, command_id):
        """Return an immutable proof for the original command, if available."""
        with self.lane.locked(), self._lock:
            if type(command_id) is not str:
                return None
            saved = self._proofs.get(command_id)
            if saved is not None:
                return dict(saved)
            original = self.lookup_original(command_id)
            if original is None or original['outcome']['state'] not in {'accepted', 'unknown'}:
                return None
            binding, entry, _attempt = self._publication_check()
            with self.mailbox._locked():
                record = self.mailbox._record(self.mailbox._record_path(command_id))
                if (self.mailbox._owner() != _owner_record(binding)
                        or record['runtime_generation'] != binding.runtime_generation
                        or record['worker_incarnation'] != binding.worker_incarnation):
                    return None
            request_id = original['outcome']['request_id']
            snapshot = self.adapter.completion_snapshot(binding.session_id, request_id)
            if snapshot is None:
                return None
            evidence = dict(
                request_id=request_id, command_id=command_id,
                machine_id=self.supervisor._machine_id, session_id=binding.session_id,
                runtime_generation=binding.runtime_generation, target_digest=self.target_digest,
                foreground_ended=snapshot['foreground_ended'],
                writer_released=snapshot['writer_released'],
                children_released=snapshot['children_released'],
                proof_digest=snapshot['proof_digest'])
            evidence['proof_digest'] = hashlib.sha256(control.canonical_json_bytes({
                'schema': 'native_completion_v1', **evidence})).hexdigest()
            evidence = _completion_evidence(evidence)
            self._proofs[command_id] = evidence
            return dict(self._proofs[command_id])

    def completion_proofs(self, *, limit=32):
        """Enumerate only accepted original mailbox commands, bounded."""
        with self.lane.locked(), self._lock:
            if type(limit) is not int or not 1 <= limit <= _MAX_PUBLICATION:
                raise RuntimeInputError('invalid_runtime_input_operation')
            try:
                with self.mailbox._locked():
                    records = self.mailbox._records()
            except Exception:
                return []
            if records:
                total = len(records)
                start = self._proof_cursor % total
                records = (records[start:] + records[:start])[:limit]
                self._proof_cursor = (start + len(records)) % total
            result = []
            for record in records:
                if record['state'] not in {'accepted', 'unknown'}:
                    continue
                proof = self.completion_proof(record['command_id'])
                if proof is not None:
                    result.append(proof)
            return result

    def lookup_original(self, command_id):
        """Read the retained original mailbox before any current authority gate."""
        if (self.binding.owner != ProcessIdentity.current()
                or self.worker.mailbox is not self.mailbox):
            raise RuntimeInputError('source_unavailable', 409)
        with self.mailbox._locked():
            try:
                record = self.mailbox._record(self.mailbox._record_path(command_id))
            except FileNotFoundError:
                return None
            original = record['receipt']
            if original is None:
                original = asdict(outcome(record['action'], record['payload']['request_id'],
                    'unknown', 'native_input_unknown' if record['state'] == 'dispatching'
                    else 'source_unavailable'))
            return {'action': record['action'], 'outcome': original}

    def _permit(self, command, permit, public_key):
        return verify_runtime_input_permit(public_key, permit, now=time.time(),
            command_id=command['command_id'], request_id=command['payload']['request_id'],
            action=command['action'], session_id=self.binding.session_id,
            machine_id=self.supervisor._machine_id, target_digest=self.target_digest,
            runtime_generation=self.binding.runtime_generation,
            command_expires_at=control._parse_ts(command['expires_at']))

    def execute(self, command, *, public_key, transport, headers, family_enabled):
        action, payload = command['action'], command['payload']
        reject = lambda reason: outcome(action, payload['request_id'], 'rejected', reason)
        with self.lane.locked():
            reason = self._check(command)
            if reason:
                return reject(reason)
            entry = self.supervisor._entries[self.binding.session_id]
            if entry.manifest.agent != 'codex' or family_enabled.get('codex') is not True:
                return reject('unsupported_version')
        try:
            status, response = transport('/api/supervisor/runtime-input/authorize',
                {'command_id': command['command_id']}, headers)
        except Exception:  # noqa: BLE001 - Transport failure denies authority.
            return reject('authorization_revoked')
        if (status != 200 or not isinstance(response, Mapping)
                or not self._permit(command, response.get('permit'), public_key)):
            return reject('authorization_revoked')
        permit = dict(response['permit'])
        with self.lane.locked(), self._lock:
            reason = self._check(command)
            if reason:
                return reject(reason)
            key = action, payload['request_id']
            if key in self._grants:
                return reject('writer_busy')
            self._grants[key] = (dict(command), permit, public_key)
        try:
            return self.mailbox.submit({'command_id': command['command_id'], 'action': action,
                'session_id': self.binding.session_id,
                'worker_incarnation': self.binding.worker_incarnation, 'payload': payload}, timeout=1.5)
        except Exception:  # noqa: BLE001 - Possible persisted dispatch is unknown.
            # submit may have persisted/started dispatch before an I/O failure.
            return outcome(action, payload['request_id'], 'unknown', 'native_input_unknown')
        finally:
            with self._lock:
                self._grants.pop(key, None)

    def begin_dispatch(self, binding, action, payload):
        """Called under the original mailbox's lane+registry short-write locks."""
        with self._lock:
            grant = self._grants.pop((action, payload['request_id']), None)
        reason = 'authorization_revoked'
        if grant is not None:
            command, permit, public_key = grant
            reason = self._check(command)
            if (reason is None and (binding != self.binding or command['payload'] != payload
                    or not self._permit(command, permit, public_key))):
                reason = 'authorization_revoked'
            if reason is None:
                reason = self.lane.check_staged(binding, action, payload['request_id'])
            if reason is None:
                return self._dispatch(binding, action, payload)
        safe = reason if reason in RUNTIME_INPUT_REASONS else 'source_unavailable'
        return lambda: outcome(action, payload['request_id'], 'rejected', safe)
