"""Bounded runner workers; one independent task context per leased attempt.

A lease claimed just before a control-client consumes capacity stays the same
attempt. Its worker renews that lease while waiting, then rechecks it before
launch. Unknown/expired leases never spawn. At most max_parallel_turns futures
exist, including waiting work; the executor has no unbounded submission queue.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
import copy
from dataclasses import dataclass
import logging
from pathlib import Path
import threading
import time
from typing import Any

from fleet_core.execution_admission import ExecutionAvailability
from tools.runner_config import RunnerConfig
from tools.supervisor.execution_capacity import CapacityError, CapacityKey, CapacityLease, ExecutionCapacity
from tools.supervisor.supervisor import Supervisor

Task = Mapping[str, Any]
TaskExecutor = Callable[..., Any]
Heartbeat = Callable[[RunnerConfig, str, dict[str, Any]], tuple[int, Any]]


@dataclass(frozen=True)
class _Attempt:
    future: Future[Any]
    key: CapacityKey


class RunnerDispatch:
    def __init__(self, cfg: RunnerConfig, run: TaskExecutor, post: Heartbeat) -> None:
        self.cfg, self._run, self._post = cfg, run, post
        self._proof_supervisor = Supervisor(cfg.supervisor_manifest_dir, cfg.machine)
        self.capacity = ExecutionCapacity(Path(cfg.supervisor_manifest_dir) / 'execution-capacity',
            cfg.max_parallel_turns, is_finished=self._proof_supervisor.execution_finished)
        self._workers = ThreadPoolExecutor(max_workers=cfg.max_parallel_turns, thread_name_prefix='runner-turn')
        self._attempts: dict[str, _Attempt] = {}
        self._closed = False
        self.parallel_limit = 1
        self._wait = threading.Event()

    @property
    def active(self) -> int:
        self.reap()
        return len(self._attempts)

    def reap(self) -> None:
        completed = [identifier for identifier, item in self._attempts.items() if item.future.done()]
        for identifier in completed:
            item = self._attempts.pop(identifier)
            try:
                item.future.result()
            except Exception:
                logging.getLogger('agent-fleet.runner').exception('Managed attempt failed: %s', identifier)

    def observe_protocol(self, response: Mapping[str, Any]) -> None:
        schema = response.get('execution_schema')
        self.parallel_limit = self.cfg.max_parallel_turns if type(schema) is int and schema == 1 else 1

    def poll_availability(self) -> ExecutionAvailability | None:
        self.reap()
        if self._closed or len(self._attempts) >= self.parallel_limit:
            return None
        snapshot = self.capacity.snapshot()
        busy = set(snapshot['busy_accounts'])
        native, exclusive = snapshot['native_default_busy'], snapshot['exclusive_busy']
        for item in self._attempts.values():
            if item.key.provider != 'agy':
                exclusive = True
            elif item.key.account_id is None:
                native = True
            else:
                busy.add(item.key.account_id)
        count = len(busy) + native + exclusive
        if exclusive or count >= self.parallel_limit:
            return None
        return ExecutionAvailability(self.cfg.max_parallel_turns, count, tuple(sorted(busy)), native, False)

    def submit(self, task: Task) -> None:
        self.reap()
        if self._closed or len(self._attempts) >= self.parallel_limit:
            raise CapacityError('execution_dispatch_full')
        attempt = task['attempt_id']
        if attempt in self._attempts:
            raise CapacityError('execution_attempt_duplicate')
        key = CapacityKey(self.cfg.machine, task['agent_type'], task.get('provider_account_id'))
        # Transport owns mutable sticky/failure state. Isolate that state per
        # attempt along with Supervisor/capture/heartbeat owned by the runner.
        cfg = copy.copy(self.cfg)
        cfg.transport = copy.copy(self.cfg.transport)
        future = self._workers.submit(self._execute, cfg, dict(task), key, self.parallel_limit)
        self._attempts[attempt] = _Attempt(future, key)

    def _acquire(self, cfg: RunnerConfig, task: Task, key: CapacityKey, limit: int) -> CapacityLease | None:
        lease_budget = task.get('lease_ttl_s', 300)
        if type(lease_budget) is not int or not 1 <= lease_budget <= 86400:
            raise CapacityError('invalid_execution_lease')
        deadline = time.monotonic() + min(lease_budget, 240)
        renew_at = 0.0
        path = '/api/commands/' + task['attempt_id'] + '/heartbeat'
        while time.monotonic() < deadline:
            if time.monotonic() >= renew_at:
                status, _ = self._post(cfg, path, {'nonce': task['nonce'], 'log_lines': []})
                if status != 200:
                    return None
                renew_at = time.monotonic() + min(30, cfg.heartbeat_interval_s)
            lease = self.capacity.try_acquire(key, task['attempt_id'], admission_limit=limit)
            if lease is not None:
                # Final authority check after admission, including a wait or
                # a concurrent cancellation. This never renews another attempt.
                try:
                    status, _ = self._post(cfg, path, {'nonce': task['nonce'], 'log_lines': []})
                except BaseException:
                    lease.release()
                    raise
                if status == 200 and time.monotonic() < deadline:
                    return lease
                lease.release()
                return None
            self._wait.wait(.1)
        return None

    def _execute(self, cfg: RunnerConfig, task: Task, key: CapacityKey, limit: int) -> Any:
        lease = self._acquire(cfg, task, key, limit)
        if lease is None:
            logging.getLogger('agent-fleet.runner').warning('Unstarted attempt retained for lease recovery: %s',
                                                           task['attempt_id'])
            return None
        try:
            supervisor = Supervisor(cfg.supervisor_manifest_dir, cfg.machine)
            return self._run(cfg, task, supervisor, capacity_lease=lease)
        finally:
            lease.release()

    def close(self) -> None:
        self._closed = True
        self._workers.shutdown(wait=True, cancel_futures=False)
        self.reap()
