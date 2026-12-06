"""Fixed-cardinality, process-lifetime queue measurements.

These measurements are operational observations, not a durable audit. In
particular, zero duplicate commands means this process has not observed one;
it does not prove that the entire command store has been audited.
"""
from __future__ import annotations

import math
import threading
import time


_COUNTERS = ('mutation_conflict', 'recovered_operation', 'duplicate_command_created')
_BUCKETS = (1, 5, 30, 120, 600, 3600, 86400)
_MAX_COUNT = 9223372036854775807
_MAX_SECONDS = 9007199254740991.0
SUMMARY_INTERVAL_S = 30.0


def record(telemetry, method, *args):
    """Telemetry must never become an admission or commit dependency."""
    try:
        getattr(telemetry, method)(*args)
    except Exception:
        pass


class PromptQueueTelemetry:
    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._counters = dict.fromkeys(_COUNTERS, 0)
        self._gauges = {'pending_count': None, 'oldest_pending_age': None,
                        'unknown_count': None, 'gauges_complete': False}
        self._latency_count = 0
        self._latency_sum = 0.0
        self._latency_max = 0.0
        self._latency_buckets = [0] * (len(_BUCKETS) + 1)
        self._last_summary = None

    def increment(self, name):
        if name not in _COUNTERS:
            raise ValueError('invalid queue counter')
        with self._lock:
            self._counters[name] = min(_MAX_COUNT, self._counters[name] + 1)

    def promoted(self, latency_s):
        if (type(latency_s) not in (int, float) or not math.isfinite(latency_s)
                or not 0 <= latency_s <= _MAX_SECONDS):
            raise ValueError('invalid queue latency')
        with self._lock:
            self._latency_count = min(_MAX_COUNT, self._latency_count + 1)
            self._latency_sum = min(_MAX_SECONDS, self._latency_sum + latency_s)
            self._latency_max = max(self._latency_max, latency_s)
            # Cumulative fixed buckets, matching ordinary histogram semantics.
            for index, bound in enumerate((*_BUCKETS, math.inf)):
                if latency_s <= bound:
                    self._latency_buckets[index] = min(_MAX_COUNT, self._latency_buckets[index] + 1)

    def gauges(self, values):
        if not isinstance(values, dict) or set(values) != set(self._gauges):
            raise ValueError('invalid queue gauges')
        for name in ('pending_count', 'unknown_count'):
            if values[name] is not None and (type(values[name]) is not int or not 0 <= values[name] <= _MAX_COUNT):
                raise ValueError('invalid queue gauge')
        age = values['oldest_pending_age']
        if age is not None and (type(age) not in (int, float) or not math.isfinite(age)
                                or not 0 <= age <= _MAX_SECONDS):
            raise ValueError('invalid queue gauge')
        if type(values['gauges_complete']) is not bool:
            raise ValueError('invalid queue gauge')
        with self._lock:
            self._gauges = dict(values)

    def claim_summary(self):
        now = float(self._clock())
        if not math.isfinite(now) or now < 0:
            return False
        with self._lock:
            if self._last_summary is not None and now - self._last_summary < SUMMARY_INTERVAL_S:
                return False
            self._last_summary = now
            return True

    def snapshot(self):
        with self._lock:
            return {'schema_version': 1, 'process_lifetime': True,
                    'duplicate_command_audit_complete': False,
                    **self._gauges, **self._counters,
                    'promotion_latency': {
                        'count': self._latency_count, 'sum_s': self._latency_sum,
                        'max_s': self._latency_max,
                        'buckets': dict(zip((*map(str, _BUCKETS), '+Inf'), self._latency_buckets)),
                    }}
