"""Bounded recovery of existing Task cancellation effects, after the Task writer.

No leases, retries, reservations or Task transitions are written here. Duplicate
workers and publication-before-ack crashes repeat the original event or the same
Supervisor outbox key. A command observation is never physical-stop evidence.
"""
from __future__ import annotations

import logging
import math
import sqlite3
import threading
from dataclasses import dataclass

from hub.application.event_emit import safe_emit

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CancelRecoverySummary:
    scanned: int = 0
    events_accepted: int = 0
    controls_observed: int = 0
    held: int = 0
    stale: int = 0
    errors: int = 0


class TaskCancelRecoveryWorker:
    def __init__(self, task_repository, *, publisher, cancel_router=None, batch_size=16):
        if type(batch_size) is not int or not 1 <= batch_size <= 16:
            raise ValueError('invalid cancel recovery batch size')
        self.repository = task_repository
        self.publisher = publisher
        self.cancel_router = cancel_router
        self.batch_size = batch_size
        self._after = None
        self._lock = threading.Lock()

    def tick(self):
        with self._lock:
            candidates = self.repository.delegation_cancel_recovery_candidates(
                limit=self.batch_size, after=self._after)
            # Empty tail resets the next tick. Each tick issues only one scan,
            # so continuous unknown observations cannot starve later keys.
            if not candidates:
                self._after = None
                return CancelRecoverySummary()
            counts = {'scanned': len(candidates), 'events_accepted': 0,
                'controls_observed': 0, 'held': 0, 'stale': 0, 'errors': 0}
            for candidate in candidates:
                self._after = candidate['operation_ref']
                counts['held'] += int(candidate['state'] != 'child_cancelled')
                try:
                    self._recover(candidate, counts)
                except (OSError, sqlite3.Error, RuntimeError, TypeError, ValueError) as exc:
                    counts['errors'] += 1
                    # No paths, intent tokens, Task identities or exception body.
                    logger.warning('task_cancel_recovery_failed error=%s', type(exc).__name__)
            return CancelRecoverySummary(**counts)

    def _recover(self, candidate, counts):
        intent = self.repository.revalidate_delegation_cancel_recovery(candidate)
        if intent is None:
            counts['stale'] += 1
            return
        event_failed = False
        if intent['child_cancel_event_pending']:
            emitted = safe_emit(self.publisher, 'task_cancelled',
                machine=intent['machine_id'], task_id=intent['child_task_ref'], state='cancelled')
            # EventPublisher can return an ephemeral live-only event after a
            # persistence failure. It has not accepted durable publication.
            if isinstance(emitted, dict) and emitted.get('durable') is not False:
                if not self.repository.complete_delegation_cancel_recovery(
                        intent, event_accepted=True):
                    counts['stale'] += 1
                    return
                counts['events_accepted'] += 1
                intent['child_cancel_event_pending'] = 0
            else:
                event_failed = True
        if not intent['control_required']:
            counts['errors'] += int(event_failed)
            return
        # The writer closes again before Supervisor I/O. The original Task
        # retry lifetime fence prevents a new attempt during outbox publication.
        intent = self.repository.revalidate_delegation_cancel_recovery(intent)
        if intent is None:
            counts['stale'] += 1
            counts['errors'] += int(event_failed)
            return
        command = None
        control_failed = False
        if self.cancel_router is None:
            state = 'unsupported_control'
        else:
            try:
                command = self.cancel_router.enqueue_cancel_attempt(
                    task_id=intent['child_task_ref'], attempt_id=intent['actual_attempt_ref'],
                    operator=intent['requested_by'], reason_code='parent_cancelled',
                    idempotency_key=intent['control_token'])
                state = 'control_pending' if command else 'termination_unknown'
            except (OSError, sqlite3.Error, RuntimeError, TypeError, ValueError) as exc:
                state = 'control_failed'
                control_failed = True
                logger.warning('task_cancel_control_recovery_failed error=%s', type(exc).__name__)
        accepted = self.repository.complete_delegation_cancel_recovery(
            intent, state=state, command_ref=command)
        if accepted:
            counts['controls_observed'] += int(command is not None)
        else:
            counts['stale'] += 1
        counts['errors'] += int(event_failed or control_failed)


def start_task_cancel_recovery_worker(worker, *, interval_s=1.0):
    """Explicit process lifecycle hook; constructing a worker starts nothing."""
    if type(interval_s) not in (int, float) or not math.isfinite(interval_s) or not 1 <= interval_s <= 60:
        raise ValueError('invalid cancel recovery interval')
    stop = threading.Event()

    def run():
        while not stop.is_set():
            try:
                worker.tick()
            except (OSError, sqlite3.Error, RuntimeError, TypeError, ValueError) as exc:
                logger.warning('task_cancel_recovery_scan_failed error=%s', type(exc).__name__)
            stop.wait(interval_s)

    thread = threading.Thread(target=run, name='task-cancel-recovery', daemon=True)
    thread.start()

    def shutdown():
        stop.set()
        thread.join(timeout=5)

    return shutdown
