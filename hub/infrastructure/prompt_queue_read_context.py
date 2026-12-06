"""Strict read-only native queue admission shared by observers and receipts.

Callers provide source-authorized native session metadata and an existing
mode=ro, query_only command-store transaction. This helper never opens a
repository connection, invokes maintenance or decodes a command/queue body.
"""
from __future__ import annotations

from collections.abc import Mapping
import json
import math

from fleet_core.prompt_queue import FRESHNESS_S, QueueError
from fleet_core.prompt_queue_node import validate_queue_observations
from hub.domain.prompt_queue import queue_scope


def read_context(connection, queue, native, actor):
    """Reuse queue authority without its writable repository/maintenance reads.

    SessionService has already read native metadata through its source access
    boundary. The same command-store snapshot owns boot retirement, authenticated
    observations and the separate read-only personal-account admission check.
    No transcript or signed command envelope is decoded here.
    """
    session_id = native['session_id']
    observed = connection.execute('SELECT o.machine_id,o.node_boot_id,o.observation_sequence,o.received_s,'
        'length(o.observation_json) AS payload_size,'
        'CASE WHEN length(o.observation_json)<=8192 THEN o.observation_json ELSE NULL END AS payload '
        'FROM native_followup_observations o JOIN native_followup_boots b '
        'ON b.machine_id=o.machine_id AND b.node_boot_id=o.node_boot_id '
        'WHERE o.session_id=? AND b.retired=0', (session_id,)).fetchone()
    if observed is None:
        raise QueueError('queue_operation_not_found', 404)
    if (not isinstance(observed['payload_size'], int) or not 1 <= observed['payload_size'] <= 8192
            or not isinstance(observed['payload'], str)
            or not isinstance(observed['received_s'], (float, int))
            or not math.isfinite(observed['received_s']) or observed['received_s'] < 0):
        raise QueueError('queue_unavailable', 503)
    try:
        value = validate_queue_observations([json.loads(observed['payload'])])[0]
    except (ValueError, TypeError, RecursionError):
        raise QueueError('queue_unavailable', 503) from None
    if any(value[key] != observed[key] for key in ('machine_id', 'node_boot_id', 'observation_sequence')):
        raise QueueError('queue_unavailable', 503)
    if any(value[key] != native.get(key) for key in ('session_id', 'machine_id', 'attempt_id', 'process_group_id')):
        raise QueueError('queue_operation_not_found', 404)
    capabilities = set(native.get('capabilities', [])) - {'queued_followup_v1'}
    if value['queued_followup_v1']:
        capabilities.add('queued_followup_v1')
    age = queue.clock() - observed['received_s']
    if not math.isfinite(age):
        raise QueueError('queue_unavailable', 503)
    row = {**native, **{key: value[key] for key in ('workspace_registration_identity',
        'provider_account_id', 'native_binding_revision', 'node_boot_id', 'native_identity_state')},
        'capabilities': sorted(capabilities), 'fresh': 0 <= age <= FRESHNESS_S,
        'current_state': 'running' if value['state'] == 'busy' else
                         'completed' if value['state'] == 'idle' and value['end_observed'] else 'unknown'}
    # Reuse current source policy and the explicit read-only task/account
    # callback; control admission may hydrate task bodies or negotiate WAL.
    allowed = queue.authorize(actor)
    if allowed is not True:
        raise QueueError('queue_operation_not_found', 404)
    scope = queue_scope(row, actor=actor, can_read=True, can_control=True,
        available='append_user_turn' in queue.supervisor.available_actions())
    if row.get('agent_family') == 'agy':
        admission = getattr(queue.sessions, 'readonly_account_admission', None)
        if not callable(admission):
            raise QueueError('queue_unavailable', 503)
        binding = admission(row, actor)
        if (not isinstance(binding, Mapping) or binding.get('owner_id') != actor
                or any(binding.get(key) != row.get(key)
                       for key in ('machine_id', 'session_id', 'attempt_id'))
                or binding.get('provider_account_id') != value['provider_account_id']):
            raise QueueError('queue_operation_not_found', 404)
    lane = connection.execute('SELECT target_digest FROM prompt_queue_sessions WHERE session_id=?',
                              (session_id,)).fetchone()
    if lane is None or lane['target_digest'] != scope.target_digest:
        raise QueueError('queue_operation_not_found', 404)
    return scope
