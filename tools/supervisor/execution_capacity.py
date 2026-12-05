"""Bounded, cross-process execution admission shared by runner and control.

Kernel locks identify live holders; a durable armed record survives holder death.
Before spawning, the holder binds the exact Supervisor incarnation. Only its
confirmed terminal proof can release an armed record. No time-based eviction or
PID-only reclamation is allowed. Locks protect metadata, never provider work.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import secrets
import stat
import threading
from types import TracebackType
from typing import Any

from fleet_core.identity import ProcessIdentity
from fleet_core.locking import LockBusy, OwnedLock
from tools.runner_source import SourceUploadError, atomic_private_json, private_read

_MAX_SLOTS = 8
_MAX_BYTES = 16384
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')
_ACCOUNT = re.compile(r'pa_[0-9a-f]{32}\Z')
_NONCE = re.compile(r'[0-9a-f]{32}\Z')
CompletionProof = Callable[[str, str], bool]


class CapacityError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class CapacityKey:
    machine: str
    provider: str
    account_id: str | None

    def __post_init__(self) -> None:
        if (not isinstance(self.machine, str) or not _ID.fullmatch(self.machine)
                or not isinstance(self.provider, str) or not _ID.fullmatch(self.provider)
                or self.account_id is not None and (self.provider != 'agy'
                    or not isinstance(self.account_id, str) or not _ACCOUNT.fullmatch(self.account_id))):
            raise CapacityError('invalid_execution_key')


def _valid_id(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


class CapacityLease:
    """One operation's ownership; release is idempotent and incarnation-fenced."""

    def __init__(self, pool: ExecutionCapacity, slot: str, nonce: str, lock: OwnedLock) -> None:
        self._pool, self._slot, self._nonce, self._lock = pool, slot, nonce, lock
        self._released = False
        self._confirmed = False
        self._lifecycle = threading.RLock()

    def arm(self, session_id: str, execution_id: str) -> None:
        """Persist this BEFORE creating a process, including native resume."""
        with self._lifecycle:
            self._arm(session_id, execution_id)

    def _arm(self, session_id: str, execution_id: str) -> None:
        if self._released or not _valid_id(session_id) or not _valid_id(execution_id):
            raise CapacityError('invalid_execution_binding')
        with self._pool._guard():
            state = self._pool._read()
            row = state['slots'].get(self._slot)
            if row is None or row['nonce'] != self._nonce or row['phase'] != 'reserved':
                raise CapacityError('execution_lease_conflict')
            row.update(phase='armed', session_id=session_id, execution_id=execution_id)
            self._pool._write(state)

    def release(self) -> bool:
        """False retains an unconfirmed spawn; never suppress storage failures."""
        with self._lifecycle:
            return self._release()

    def _release(self) -> bool:
        if self._released:
            return self._confirmed
        try:
            with self._pool._guard():
                row = self._pool._read()['slots'].get(self._slot)
            if row is None or row['nonce'] != self._nonce:
                raise CapacityError('execution_lease_conflict')
            confirmed = row['phase'] == 'reserved' or self._pool._finished(row)
            with self._pool._guard():
                state = self._pool._read()
                current = state['slots'].get(self._slot)
                if current != row:
                    raise CapacityError('execution_lease_conflict')
                if confirmed:
                    del state['slots'][self._slot]
                    self._pool._write(state)
            self._confirmed = confirmed
            return confirmed
        finally:
            self._released = True
            self._lock.release()

    def __enter__(self) -> CapacityLease:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None,
                 trace: TracebackType | None) -> bool:
        self.release()
        return False


class ExecutionCapacity:
    def __init__(self, root: Path, limit: int, *, is_finished: CompletionProof | None = None) -> None:
        if type(limit) is not int or not 1 <= limit <= _MAX_SLOTS:
            raise CapacityError('invalid_execution_capacity')
        self.root = Path(root).expanduser().absolute()
        self.limit = limit
        self._proof = is_finished
        self._prepare_directory()

    def _prepare_directory(self) -> None:
        try:
            if os.name == 'nt':
                from tools.platform.artifact_windows import root_handle
                with root_handle(self.root, create_private=True):
                    return
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = self.root.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077):
                raise CapacityError('execution_capacity_store')
        except (OSError, ValueError) as exc:
            raise CapacityError('execution_capacity_store') from exc

    def _lock(self, name: str, *, timeout: float = 0) -> OwnedLock:
        path = self.root / name
        try:
            # Stable lock files are never removed/replaced. The directory is
            # private; reject existing links before OwnedLock opens the file.
            flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
            if path.is_symlink():
                raise CapacityError('execution_capacity_store')
            descriptor = os.open(path, flags, 0o600)
            try:
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise CapacityError('execution_capacity_store')
                if os.name != 'nt' and (info.st_uid != os.getuid() or info.st_mode & 0o077):
                    raise CapacityError('execution_capacity_store')
            finally:
                os.close(descriptor)
            return OwnedLock(path, 'execution-capacity').acquire(timeout=timeout)
        except OSError as exc:
            raise CapacityError('execution_capacity_store') from exc

    @contextmanager
    def _guard(self) -> Iterator[None]:
        # Bounded metadata wait only; callers treat contention as temporary.
        try:
            lock = self._lock('admission.lock', timeout=1)
        except LockBusy as exc:
            raise CapacityError('execution_capacity_busy') from exc
        try:
            yield
        finally:
            lock.release()

    def _read(self) -> dict[str, Any]:
        try:
            raw = private_read(self.root / 'capacity.json', _MAX_BYTES)
        except FileNotFoundError:
            if any((self.root / f'slot-{index}.lock').exists() for index in range(_MAX_SLOTS)):
                raise CapacityError('execution_capacity_store') from None
            return {'schema': 1, 'limit': self.limit, 'slots': {}}
        except (OSError, SourceUploadError) as exc:
            raise CapacityError('execution_capacity_store') from exc
        try:
            state = json.loads(raw)
            self._validate(state)
            return state
        except (CapacityError, ValueError, TypeError, KeyError, RecursionError) as exc:
            raise CapacityError('execution_capacity_store') from exc

    @staticmethod
    def _validate(state: Any) -> None:
        if (not isinstance(state, dict) or set(state) != {'schema', 'limit', 'slots'}
                or type(state['schema']) is not int or state['schema'] != 1
                or type(state['limit']) is not int or not 1 <= state['limit'] <= _MAX_SLOTS
                or not isinstance(state['slots'], dict) or len(state['slots']) > state['limit']):
            raise ValueError('invalid capacity state')
        operations, keys = set(), set()
        valid_slots = {str(index) for index in range(state['limit'])}
        for slot, row in state['slots'].items():
            if slot not in valid_slots or not isinstance(row, dict):
                raise ValueError('invalid slot')
            if set(row) != {'key', 'operation_id', 'nonce', 'owner', 'phase', 'session_id', 'execution_id'}:
                raise ValueError('invalid slot fields')
            key = CapacityKey(**row['key'])
            identity = ProcessIdentity.from_dict(row['owner'])
            if (not _valid_id(row['operation_id']) or not isinstance(row['nonce'], str)
                    or not _NONCE.fullmatch(row['nonce']) or identity is None or not identity.start_marker
                    or row['phase'] not in {'reserved', 'armed'}
                    or row['operation_id'] in operations or key in keys):
                raise ValueError('invalid slot identity')
            if row['phase'] == 'armed' and not all(_valid_id(row[field]) for field in ('session_id', 'execution_id')):
                raise ValueError('invalid armed binding')
            if row['phase'] == 'reserved' and (row['session_id'] is not None or row['execution_id'] is not None):
                raise ValueError('invalid reservation')
            operations.add(row['operation_id'])
            keys.add(key)

    def _write(self, state: dict[str, Any]) -> None:
        try:
            self._validate(state)
            if len(json.dumps(state).encode('utf-8')) > _MAX_BYTES:
                raise ValueError('capacity store limit')
            atomic_private_json(self.root / 'capacity.json', state)
        except (OSError, SourceUploadError, ValueError, TypeError) as exc:
            raise CapacityError('execution_capacity_store') from exc

    def _finished(self, row: dict[str, Any]) -> bool:
        return self._proof is not None and self._proof(row['session_id'], row['execution_id']) is True

    def _free_holder(self, slot: str) -> OwnedLock | None:
        try:
            return self._lock('slot-' + slot + '.lock')
        except LockBusy:
            return None

    def _reconcile(self) -> None:
        with self._guard():
            candidates = self._read()['slots']
        for slot, row in candidates.items():
            holder = self._free_holder(slot)
            if holder is None:
                continue
            try:
                # Probe process ownership outside the metadata lock. Holding
                # this fixed slot's kernel lock fences reuse during the probe.
                if row['phase'] == 'armed' and not self._finished(row):
                    continue
                with self._guard():
                    state = self._read()
                    if state['slots'].get(slot) == row:
                        del state['slots'][slot]
                        self._write(state)
            finally:
                holder.release()

    def _state(self) -> dict[str, Any]:
        state = self._read()
        if state['limit'] != self.limit:
            if state['slots']:
                raise CapacityError('execution_capacity_mismatch')
            state['limit'] = self.limit
        return state

    def try_acquire(self, key: CapacityKey, operation_id: str, *,
                    admission_limit: int | None = None) -> CapacityLease | None:
        if not isinstance(key, CapacityKey) or not _valid_id(operation_id):
            raise CapacityError('invalid_execution_key')
        effective = self.limit if admission_limit is None else admission_limit
        if type(effective) is not int or not 1 <= effective <= self.limit:
            raise CapacityError('invalid_execution_capacity')
        try:
            return self._acquire(key, operation_id, effective)
        except CapacityError as exc:
            if exc.code == 'execution_capacity_busy':
                return None
            raise

    def _acquire(self, key: CapacityKey, operation_id: str, effective: int) -> CapacityLease | None:
        self._reconcile()
        identity = ProcessIdentity.current()
        if not identity.start_marker:
            raise CapacityError('execution_owner_unknown')
        with self._guard():
            state = self._state()
            rows = state['slots']
            if len(rows) >= effective:
                return None
            public_key = asdict(key)
            if any(row['key'] == public_key or row['operation_id'] == operation_id
                   or row['key']['provider'] != 'agy' or key.provider != 'agy' for row in rows.values()):
                return None
            slot = next(str(i) for i in range(self.limit) if str(i) not in rows)
            holder = self._free_holder(slot)
            if holder is None:
                return None
            nonce = secrets.token_hex(16)
            try:
                rows[slot] = {'key': public_key, 'operation_id': operation_id, 'nonce': nonce,
                    'owner': identity.to_dict(), 'phase': 'reserved', 'session_id': None, 'execution_id': None}
                self._write(state)
            except BaseException:
                holder.release()
                raise
            return CapacityLease(self, slot, nonce, holder)

    def snapshot(self) -> dict[str, Any]:
        self._reconcile()
        with self._guard():
            state = self._state()
            rows = state['slots']
            unconfirmed = 0
            for slot, row in rows.items():
                holder = self._free_holder(slot)
                if holder is not None:
                    holder.release()
                    unconfirmed += int(row['phase'] == 'armed')
            return {'limit': self.limit, 'active': len(rows), 'available': self.limit - len(rows),
                'busy_accounts': [row['key']['account_id'] for row in rows.values() if row['key']['account_id']],
                'native_default_busy': any(row['key']['provider'] == 'agy' and row['key']['account_id'] is None
                                           for row in rows.values()),
                'exclusive_busy': any(row['key']['provider'] != 'agy' for row in rows.values()),
                'unconfirmed': unconfirmed}
