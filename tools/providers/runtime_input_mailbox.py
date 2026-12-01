"""Private cross-process input ledger; no transport or node capability is enabled.

The caller of submit must first verify the original signed command and current
authority, then construct the exact internal envelope accepted here.  The
runtime owner alone may call process_pending.  Its dispatch callback performs
only the bounded native write and returns a waiter; RPC waits run without lane
or mailbox locks.  A retained dispatching record is never dispatched again.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import time

from fleet_core.control import RUNTIME_INPUT_ACTIONS, canonical_json_bytes
from fleet_core.identity import ProcessIdentity
from fleet_core.locking import LockBusy, OwnedLock, owner_path
from fleet_core.process.process_group import process_start_identity
from fleet_core.runtime_input import (
    InterruptOutcome, RuntimeInputError, SteeringOutcome,
    validate_interrupt_payload, validate_steering_payload,
)
from tools.providers.runtime_input import RuntimeBinding
from tools.runner_source import SourceUploadError, atomic_private_json, private_directory, private_read

MAX_RECORD_BYTES = 16384
MAX_COMMANDS = 256
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')
_HEX = re.compile(r'[a-f0-9]{64}\Z')
_INCARNATION = re.compile(r'[a-f0-9]{32}\Z')
_RECORD_NAME = re.compile(r'[a-f0-9]{64}\.json\Z')
_ENVELOPE = frozenset({'command_id', 'action', 'session_id', 'worker_incarnation', 'payload'})
_OWNER = frozenset({'schema_version', 'session_id', 'runtime_generation', 'worker_incarnation',
    'pid', 'start_identity', 'native_identity_digest', 'active_turn_digest', 'account_digest',
    'workspace_digest', 'epoch', 'runtime_protocol', 'protocol_version', 'state'})
_RECORD = frozenset({'schema_version', 'command_id', 'command_digest', 'owner_digest',
    'session_id', 'worker_incarnation', 'runtime_generation', 'action', 'payload',
    'deadline_ns', 'state', 'receipt', 'late_receipt'})


def _match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _digest(value):
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _unsafe():
    return RuntimeInputError('unsafe_runtime_input_mailbox', 409)


def _safe_components(path):
    if not path.is_absolute() or '..' in path.parts:
        raise _unsafe()
    for component in (path, *path.parents):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise _unsafe()


def _private(path, *, directory=False, create=False):
    _safe_components(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if not create:
            raise
        if directory:
            private_directory(path)
        else:
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), 0o600)
            os.close(descriptor)
        info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or not directory and info.st_nlink != 1
            or os.name != 'nt' and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600))):
        raise _unsafe()
    return info


def _pairs(values):
    result = {}
    for key, value in values:
        if key in result:
            raise ValueError('duplicate_key')
        result[key] = value
    return result


def _read(path):
    raw = None
    for attempt in range(3):
        before = _private(path)
        try:
            raw = private_read(path, MAX_RECORD_BYTES)
            break
        except SourceUploadError:
            # An atomic replace can unlink the reader's already-open inode
            # before private_read checks nlink. Retry only proven replacement,
            # never an unchanged unsafe file or malformed bytes.
            after = _private(path)
            if attempt == 2 or (before.st_dev, before.st_ino) == (after.st_dev, after.st_ino):
                raise RuntimeInputError('invalid_runtime_input_record', 409) from None
    try:
        if raw.startswith(b'\xef\xbb\xbf'):
            raise ValueError('bom')
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite')))
        if not isinstance(value, dict) or canonical_json_bytes(value) != raw:
            raise ValueError('noncanonical')
        return value
    except (SourceUploadError, UnicodeError, ValueError, TypeError, RecursionError):
        raise RuntimeInputError('invalid_runtime_input_record', 409) from None


def _write(path, value):
    _private(path.parent, directory=True)
    _safe_components(path)
    if path.exists() or path.is_symlink():
        _private(path)
    try:
        if len(canonical_json_bytes(value)) > MAX_RECORD_BYTES:
            raise RuntimeInputError('runtime_input_record_limit', 409)
        atomic_private_json(path, value)
        _private(path)
    except RuntimeInputError:
        raise
    except (OSError, SourceUploadError, ValueError, TypeError):
        raise RuntimeInputError('runtime_input_storage_unavailable', 503) from None


def _owner_record(binding):
    return {'schema_version': 1, **binding.reference(), 'pid': binding.owner.pid,
        'start_identity': binding.owner.start_marker, 'native_identity_digest': _digest(binding.native_identity),
        'active_turn_digest': _digest(binding.native_turn) if binding.native_turn is not None else None,
        'account_digest': binding.account_digest, 'workspace_digest': binding.workspace_digest,
        'epoch': binding.epoch, 'runtime_protocol': binding.runtime_protocol,
        'protocol_version': binding.protocol_version, 'state': 'active'}


def _outcome(action, payload, state, reason):
    args = (payload['request_id'], state, reason)
    return InterruptOutcome(*args, False) if action == 'interrupt_native_turn' else SteeringOutcome(*args)


def _stored_payload(action, payload):
    result = dict(payload)
    if action == 'steer_native_turn':
        result['text_b64'] = base64.b64encode(result.pop('text').encode('utf-8')).decode('ascii')
    return result


def _payload(action, payload):
    try:
        result = dict(payload)
        if action == 'steer_native_turn':
            if set(result) != {'request_id', 'expected_runtime_generation', 'text_b64'}:
                raise ValueError()
            encoded = result.pop('text_b64')
            if not isinstance(encoded, str) or len(encoded) > 10668:
                raise ValueError()
            raw = base64.b64decode(encoded, validate=True)
            if base64.b64encode(raw).decode('ascii') != encoded:
                raise ValueError()
            result['text'] = raw.decode('utf-8')
            return validate_steering_payload(result)
        return validate_interrupt_payload(result)
    except (ValueError, TypeError, UnicodeError):
        raise RuntimeInputError('invalid_runtime_input_record', 409) from None


def _command(raw):
    if (not isinstance(raw, dict) or set(raw) != _ENVELOPE
            or not _match(_ID, raw.get('command_id')) or not _match(_ID, raw.get('session_id'))
            or not _match(_INCARNATION, raw.get('worker_incarnation'))
            or not isinstance(raw.get('action'), str) or raw['action'] not in RUNTIME_INPUT_ACTIONS):
        raise RuntimeInputError('invalid_runtime_input_command')
    validator = validate_steering_payload if raw['action'] == 'steer_native_turn' else validate_interrupt_payload
    return {**raw, 'payload': validator(raw['payload'])}


class RuntimeInputMailbox:
    def __init__(self, root, *, session_id, enabled=False):
        if type(enabled) is not bool or not _match(_ID, session_id):
            raise RuntimeInputError('invalid_runtime_input_command')
        self.root, self.session_id, self.enabled = Path(root), session_id, enabled

    def _gate(self):
        if not self.enabled:
            raise RuntimeInputError('unsupported_version', 409)

    def _directories(self, *, create=False):
        _private(self.root, directory=True, create=create)
        _private(self.root / 'commands', directory=True, create=create)

    @contextmanager
    def _locked(self, *, create=False):
        self._directories(create=create)
        path = self.root / '.mailbox.lock'
        _private(path, create=create)
        sidecar = owner_path(path)
        if sidecar.exists() or sidecar.is_symlink():
            _private(sidecar)
        lock = OwnedLock(path, purpose='native-input-mailbox')
        try:
            lock.acquire(timeout=.1)
        except LockBusy:
            raise RuntimeInputError('writer_busy', 409) from None
        try:
            self._directories()
            _private(path)
            if sidecar.exists() or sidecar.is_symlink():
                _private(sidecar)
            yield
        finally:
            lock.release()

    @classmethod
    def begin(cls, root, binding, *, enabled=False):
        if not isinstance(binding, RuntimeBinding):
            raise RuntimeInputError('invalid_runtime_binding')
        mailbox = cls(root, session_id=binding.session_id, enabled=enabled)
        mailbox._gate()
        if binding.owner != ProcessIdentity.current() or binding.owner.alive() is not True:
            raise RuntimeInputError('source_unavailable', 409)
        with mailbox._locked(create=True):
            path = mailbox.root / 'owner.json'
            if path.exists() or path.is_symlink():
                previous = mailbox._owner(require_live=False)
                if previous == _owner_record(binding):
                    return mailbox
                if mailbox._live(previous):
                    raise RuntimeInputError('writer_busy', 409)
                # An accepted steer is not completion/release evidence either.
                # Replacing a dead owner never clears its possible live writer.
                if any(row['state'] != 'rejected' for row in mailbox._records()):
                    raise RuntimeInputError('runtime_input_recovery_required', 409)
            _write(path, _owner_record(binding))
        return mailbox

    def advance_turn(self, registry, lane, previous, replacement):
        """Owner-only durable generation transition over the original writer."""
        self._gate()
        with lane.locked(), registry.locked(replacement), self._locked():
            if (previous.owner != ProcessIdentity.current()
                    or self._owner() != _owner_record(previous)):
                raise RuntimeInputError('stale_runtime_generation', 409)
            if any(self._blocked(row) for row in self._records()):
                raise RuntimeInputError('writer_busy', 409)
            lane.advance_turn(previous, replacement,
                persist=lambda: _write(self.root / 'owner.json', _owner_record(replacement)))

    @staticmethod
    def _live(owner):
        return (process_start_identity(owner['pid']) == owner['start_identity']
                and ProcessIdentity(owner['pid'], owner['start_identity']).alive() is True)

    def _owner(self, *, require_live=True):
        value = _read(self.root / 'owner.json')
        if (set(value) != _OWNER or type(value['schema_version']) is not int or value['schema_version'] != 1
                or value['session_id'] != self.session_id or not _match(_ID, value['session_id'])
                or not _match(_INCARNATION, value['worker_incarnation'])
                or type(value['pid']) is not int or not 0 < value['pid'] <= 2**31
                or not isinstance(value['start_identity'], str) or not 1 <= len(value['start_identity']) <= 128
                or type(value['epoch']) is not int or not 0 <= value['epoch'] <= 2**53
                or value['state'] != 'active'
                or any(not _match(_HEX, value[key]) for key in ('native_identity_digest', 'account_digest', 'workspace_digest'))
                or value['active_turn_digest'] is not None and not _match(_HEX, value['active_turn_digest'])):
            raise RuntimeInputError('invalid_runtime_input_record', 409)
        # Reuse the exact public generation/protocol syntax without inferring support.
        from fleet_core.runtime_input import RuntimeInputCapability
        RuntimeInputCapability(False, False, value['runtime_protocol'], value['protocol_version'], value['runtime_generation'])
        if require_live and not self._live(value):
            raise RuntimeInputError('source_unavailable', 409)
        return value

    def _record_path(self, command_id):
        if not _match(_ID, command_id):
            raise RuntimeInputError('invalid_runtime_input_command')
        return self.root / 'commands' / (hashlib.sha256(command_id.encode('ascii')).hexdigest() + '.json')

    def _record(self, path):
        value = _read(path)
        if (set(value) != _RECORD or type(value['schema_version']) is not int or value['schema_version'] != 1
                or not isinstance(value['action'], str) or value['action'] not in RUNTIME_INPUT_ACTIONS
                or type(value['deadline_ns']) is not int or not 0 < value['deadline_ns'] <= 2**63
                or value['session_id'] != self.session_id or not _match(_INCARNATION, value['worker_incarnation'])
                or not _match(_HEX, value['command_digest']) or not _match(_HEX, value['owner_digest'])
                or not isinstance(value['state'], str)
                or value['state'] not in {'staged', 'dispatching', 'accepted', 'rejected', 'unknown'}):
            raise RuntimeInputError('invalid_runtime_input_record', 409)
        payload = _payload(value['action'], value['payload'])
        command = _command({key: value[key] for key in _ENVELOPE - {'payload'}} | {'payload': payload})
        if (self._record_path(value['command_id']) != path or _digest(command) != value['command_digest']
                or payload['expected_runtime_generation'] != value['runtime_generation']):
            raise RuntimeInputError('invalid_runtime_input_record', 409)
        for field in ('receipt', 'late_receipt'):
            receipt = value[field]
            if receipt is not None:
                cls = InterruptOutcome if value['action'] == 'interrupt_native_turn' else SteeringOutcome
                fields = {'request_id', 'state', 'reason_code'} | ({'completion_observed'} if cls is InterruptOutcome else set())
                if not isinstance(receipt, dict) or set(receipt) != fields:
                    raise RuntimeInputError('invalid_runtime_input_record', 409)
                outcome = cls(**receipt)
                if outcome.request_id != payload['request_id']:
                    raise RuntimeInputError('invalid_runtime_input_record', 409)
        if ((value['state'] in {'staged', 'dispatching'}) != (value['receipt'] is None)
                or value['receipt'] is not None and value['receipt']['state'] != value['state']):
            raise RuntimeInputError('invalid_runtime_input_record', 409)
        return value

    def _records(self):
        self._directories()
        names = list((self.root / 'commands').iterdir())
        if len(names) > MAX_COMMANDS or any(not _RECORD_NAME.fullmatch(path.name) for path in names):
            raise RuntimeInputError('runtime_input_record_limit', 409)
        return [self._record(path) for path in sorted(names)]

    @staticmethod
    def _blocked(record):
        return record['state'] in {'staged', 'dispatching', 'unknown'} or (
            record['action'] == 'interrupt_native_turn' and record['state'] == 'accepted')

    def lookup(self, command_id):
        """Read original receipt, or conservative unknown; never stage/replay.

        A dispatching projection is uncertainty, not a persisted native ack.
        A later ack is retained as evidence by the owner, not a second write.
        """
        self._gate()
        self._directories()
        path = self._record_path(command_id)
        try:
            record = self._record(path)
        except FileNotFoundError:
            return None
        if record['receipt'] is not None:
            return dict(record['receipt'])
        return asdict(_outcome(record['action'], _payload(record['action'], record['payload']),
            'unknown', 'native_input_unknown' if record['state'] == 'dispatching' else 'source_unavailable'))

    def submit(self, command, *, timeout=2.0):
        self._gate()
        command = _command(command)
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 <= timeout <= 5:
            raise RuntimeInputError('invalid_runtime_input_timeout')
        path = self._record_path(command['command_id'])
        deadline = time.monotonic_ns() + max(1, int(timeout * 1_000_000_000))
        with self._locked():
            records = self._records()
            previous = next((row for row in records if row['command_id'] == command['command_id']), None)
            if previous is not None:
                if previous['command_digest'] != _digest(command):
                    raise RuntimeInputError('runtime_input_command_conflict', 409)
                if previous['receipt'] is not None:
                    return self._receipt_outcome(previous)
            else:
                owner = self._owner()
                payload = command['payload']
                if (command['session_id'] != owner['session_id']
                        or command['worker_incarnation'] != owner['worker_incarnation']
                        or payload['expected_runtime_generation'] != owner['runtime_generation']):
                    raise RuntimeInputError('stale_runtime_generation', 409)
                if any(row['payload']['request_id'] == payload['request_id'] for row in records):
                    raise RuntimeInputError('runtime_input_request_conflict', 409)
                blocked = [row for row in records if self._blocked(row)]
                safe_interrupt = (command['action'] == 'interrupt_native_turn' and owner['active_turn_digest'] is not None
                    and len(blocked) == 1 and blocked[0]['action'] == 'steer_native_turn'
                    and blocked[0]['state'] == 'unknown' and blocked[0]['owner_digest'] == _digest(owner))
                if blocked and not safe_interrupt or len(records) >= MAX_COMMANDS:
                    raise RuntimeInputError('writer_busy', 409)
                _write(path, {'schema_version': 1, **{key: command[key] for key in _ENVELOPE - {'payload'}},
                    'command_digest': _digest(command), 'owner_digest': _digest(owner),
                    'runtime_generation': payload['expected_runtime_generation'],
                    'payload': _stored_payload(command['action'], payload), 'deadline_ns': deadline,
                    'state': 'staged', 'receipt': None, 'late_receipt': None})
        while time.monotonic_ns() < deadline:
            record = self._record(path)
            if record['receipt'] is not None:
                return self._receipt_outcome(record)
            time.sleep(.005)
        try:
            with self._locked():
                record = self._record(path)
                if record['receipt'] is not None:
                    return self._receipt_outcome(record)
                result = _outcome(record['action'], _payload(record['action'], record['payload']),
                    'unknown' if record['state'] == 'dispatching' else 'rejected',
                    'native_input_unknown' if record['state'] == 'dispatching' else 'source_unavailable')
                try:
                    _write(path, {**record, 'state': result.state, 'receipt': asdict(result)})
                except RuntimeInputError:
                    pass  # Retained dispatching stays unknown; expired staged cannot write.
                return result
        except RuntimeInputError as exc:
            if exc.code != 'writer_busy':
                raise
            return _outcome(command['action'], command['payload'], 'unknown', 'native_input_unknown')

    @staticmethod
    def _receipt_outcome(record):
        cls = InterruptOutcome if record['action'] == 'interrupt_native_turn' else SteeringOutcome
        return cls(**record['receipt'])

    def process_pending(self, registry, lane, dispatch):
        """Owner-only two-phase dispatch; returned waiter may perform RPC wait."""
        try:
            return self._process_pending(registry, lane, dispatch)
        except RuntimeInputError as exc:
            if exc.code == 'writer_busy':
                return 0
            raise

    def _process_pending(self, registry, lane, dispatch):
        self._gate()
        with lane.locked():
            binding = registry.current(self.session_id)
            if binding is None or binding.owner != ProcessIdentity.current():
                raise RuntimeInputError('source_unavailable', 409)
            with registry.locked(binding), self._locked():
                owner = self._owner()
                if owner != _owner_record(binding):
                    raise RuntimeInputError('stale_runtime_generation', 409)
                records = self._records()
                record = next((row for row in records if row['state'] == 'staged'), None)
                if record is None:
                    return 0
                path = self._record_path(record['command_id'])
                payload = _payload(record['action'], record['payload'])
                if record['owner_digest'] != _digest(owner):
                    reason = 'stale_runtime_generation'
                elif time.monotonic_ns() >= record['deadline_ns']:
                    reason = 'source_unavailable'
                else:
                    reason = lane.stage(binding, record['action'], payload['request_id'])
                if reason:
                    rejected = _outcome(record['action'], payload, 'rejected', reason)
                    _write(path, {**record, 'state': rejected.state, 'receipt': asdict(rejected)})
                    return 1
                dispatching = {**record, 'state': 'dispatching'}
                try:
                    _write(path, dispatching)
                except RuntimeInputError:
                    lane.abort_before_write(binding, record['action'], payload['request_id'])
                    raise
                # Both exact binding and lane remain pinned through only the
                # native write. A callback must return promptly with a waiter.
                try:
                    waiter = dispatch(binding, record['action'], payload)
                    if not callable(waiter):
                        raise ValueError('invalid_waiter')
                except Exception:
                    waiter = lambda: _outcome(record['action'], payload, 'unknown', 'native_input_unknown')
        try:
            result = waiter()
            cls = InterruptOutcome if record['action'] == 'interrupt_native_turn' else SteeringOutcome
            if not isinstance(result, cls) or result.request_id != payload['request_id']:
                raise ValueError('invalid_receipt')
        except Exception:
            result = _outcome(record['action'], payload, 'unknown', 'native_input_unknown')
        with lane.locked():
            try:
                with self._locked():
                    current = self._record(path)
                    if current['receipt'] is not None:
                        if current['receipt'] != asdict(result):
                            _write(path, {**current, 'late_receipt': asdict(result)})
                        result = self._receipt_outcome(current)
                    elif time.monotonic_ns() >= current['deadline_ns']:
                        # The client may already have returned uncertainty even
                        # if its own receipt write failed or the short-write
                        # mailbox lock was busy. Deadline CAS makes that first
                        # outcome stable without relying on the client process.
                        unknown = _outcome(record['action'], payload, 'unknown', 'native_input_unknown')
                        _write(path, {**current, 'state': 'unknown', 'receipt': asdict(unknown),
                            'late_receipt': asdict(result) if result != unknown else None})
                        result = unknown
                    else:
                        _write(path, {**current, 'state': result.state, 'receipt': asdict(result)})
            except RuntimeInputError:
                result = _outcome(record['action'], payload, 'unknown', 'native_input_unknown')
            lane.finish(binding, record['action'], result)
        return 1
