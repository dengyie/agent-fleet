"""Bounded fair scanning; reconciliation continues while promotion is frozen."""
from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import threading

logger=logging.getLogger(__name__)


@dataclass(frozen=True)
class TickSummary:
    scanned_sessions: int=0
    promoted: int=0
    reconciled: int=0
    blocked: int=0
    errors: int=0


class PromptQueueDispatcher:
    def __init__(self, service, *, dispatch_enabled=False, batch_size=32):
        if type(batch_size) is not int or not 1<=batch_size<=32:
            raise ValueError('invalid queue batch size')
        self.service=service
        self.dispatch_enabled=bool(dispatch_enabled)
        self.batch_size=batch_size
        self._after=None
        self._lock=threading.Lock()

    def tick(self):
        with self._lock:
            try:
                return self._tick()
            finally:
                self._emit_telemetry()

    def _emit_telemetry(self):
        # Claim on the shared telemetry object, so multiple dispatchers in one
        # Hub cannot multiply summary frequency. No new public metrics route.
        try:
            telemetry = self.service.repository.telemetry
            if not telemetry.claim_summary():
                return
            telemetry.gauges({'pending_count': None, 'oldest_pending_age': None,
                              'unknown_count': None, 'gauges_complete': False})
            try:
                telemetry.gauges(self.service.repository.telemetry_gauges())
            except Exception:
                pass
            logger.info('%s', json.dumps({'event': 'prompt_queue_telemetry', **telemetry.snapshot()},
                                        ensure_ascii=True, separators=(',', ':'), allow_nan=False))
        except Exception:
            pass  # Metrics and log sinks never block reconciliation/promotion.

    def _tick(self):
        repo=self.service.repository
        # Retain operation tokens, receipts and completion ledgers while
        # bounding ciphertext cleanup. This runs even when promotion is
        # frozen, so terminal sessions that no operator opens are maintained.
        try:
            repo.maintain(limit=100)
        except Exception as exc:
            counts = dict(scanned_sessions=0, promoted=0, reconciled=0,
                          blocked=0, errors=1)
            from hub.diagnostics import log_failure
            log_failure(logger,'prompt_queue_maintenance_failed',exc)
            # Continue scanning: cleanup is housekeeping and must not turn a
            # transient retention failure into a promotion outage.
        sessions=repo.dispatch_candidates(self.batch_size,after=self._after)
        if not sessions and self._after is not None:
            self._after=None
            sessions=repo.dispatch_candidates(self.batch_size)
        counts=dict(scanned_sessions=len(sessions),promoted=0,reconciled=0,blocked=0,
                    errors=locals().get('counts',{}).get('errors',0))
        for sid in sessions:
            self._after=sid
            try:
                active=repo.active_binding(sid)
                binding=active or repo.dispatch_binding(sid)
                if binding is None:
                    continue
                scope,evidence=self.service.read_evidence(sid,binding['operator_id'])
                if repo.reconcile(scope,evidence) is not None:
                    counts['reconciled']+=1
                # The next head may have another submitter. Reread its current
                # grant and identity instead of inheriting the last actor.
                head=repo.dispatch_binding(sid)
                if head is not None and head['operator_id']!=scope.actor:
                    scope,evidence=self.service.read_evidence(sid,head['operator_id'])
                if self.dispatch_enabled and repo.promote(scope,evidence,self.service.issue) is not None:
                    counts['promoted']+=1
                if not scope.can_enqueue:
                    counts['blocked']+=1
            except Exception as exc:
                counts['errors']+=1
                from hub.diagnostics import log_failure
                log_failure(logger,'prompt_queue_tick_failed',exc,session_id=sid)
        return TickSummary(**counts)


def start_prompt_queue_dispatcher(dispatcher, *, interval_s=1.0):
    delay=float(interval_s)
    if not 1<=delay<=60:
        raise ValueError('invalid queue interval')
    stop=threading.Event()
    def run():
        while not stop.is_set():
            try:
                dispatcher.tick()
            except Exception as exc:
                from hub.diagnostics import log_failure
                log_failure(logger,'prompt_queue_scan_failed',exc)
            stop.wait(delay)
    thread=threading.Thread(target=run,name='prompt-queue-dispatcher',daemon=True)
    thread.start()
    def shutdown():
        stop.set()
        thread.join(timeout=max(1,delay*2))
    return shutdown
