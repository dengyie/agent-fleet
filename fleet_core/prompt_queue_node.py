"""Bounded node observation contract for queued native follow-ups."""
from __future__ import annotations

import re
from collections.abc import Mapping

MAX_QUEUE_OBSERVATIONS = 32
_FIELDS = frozenset({'version', 'machine_id', 'session_id', 'attempt_id', 'process_group_id',
    'provider_account_id', 'workspace_registration_identity', 'native_binding_revision',
    'queued_followup_v1', 'native_identity_state', 'state', 'end_observed',
    'node_boot_id', 'observation_sequence'})
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')
_HEX = re.compile(r'[a-f0-9]{64}\Z')


def validate_queue_observations(raw) -> list[dict]:
    """Reject malformed/duplicate observations; no partial acceptance.

    A received timestamp is deliberately absent: the authenticated Hub assigns
    it. Boot retirement and increasing sequence checks belong to its durable
    repository, never to this syntax validator.
    """
    if not isinstance(raw, list) or len(raw) > MAX_QUEUE_OBSERVATIONS:
        raise ValueError('invalid_queue_observations')
    result, seen = [], set()
    for row in raw:
        if not isinstance(row, Mapping) or set(row) != _FIELDS:
            raise ValueError('invalid_queue_observations')
        if type(row['version']) is not int or row['version'] != 1:
            raise ValueError('invalid_queue_observations')
        if any(not isinstance(row[k], str) or not _ID.fullmatch(row[k]) for k in
                ('machine_id', 'session_id', 'attempt_id', 'process_group_id', 'node_boot_id')):
            raise ValueError('invalid_queue_observations')
        if (not isinstance(row['provider_account_id'], str)
                or not re.fullmatch(r'pa_[a-f0-9]{32}', row['provider_account_id'])
                or any(not isinstance(row[k], str) or not _HEX.fullmatch(row[k]) for k in
                    ('workspace_registration_identity', 'native_binding_revision'))):
            raise ValueError('invalid_queue_observations')
        if (type(row['observation_sequence']) is not int or not 1 <= row['observation_sequence'] < 2**63
                or any(type(row[k]) is not bool for k in ('queued_followup_v1', 'end_observed'))
                or not isinstance(row['state'], str) or row['state'] not in {'busy', 'idle', 'unsupported'}
                or not isinstance(row['native_identity_state'], str)
                or row['native_identity_state'] not in {'verified', 'unbound'}):
            raise ValueError('invalid_queue_observations')
        if (row['queued_followup_v1'] != (row['state'] != 'unsupported')
                or row['end_observed'] != (row['state'] == 'idle')
                or row['native_identity_state'] != ('verified' if row['queued_followup_v1'] else 'unbound')
                or (row['machine_id'], row['session_id']) in seen):
            raise ValueError('invalid_queue_observations')
        seen.add((row['machine_id'], row['session_id']))
        result.append(dict(row))
    return result
