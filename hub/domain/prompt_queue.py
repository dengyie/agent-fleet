"""Pure queue authority and exact native completion projection.

Callers supply trusted repository records and current policy, never HTTP target
fields. These projections perform no I/O and grant no node-side authority.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import re
from typing import Any, Literal

from agent_profiles import PROFILES, canonical_family
from fleet_core.prompt_queue import canonical_bytes


@dataclass(frozen=True)
class QueueScope:
    actor: str
    session_id: str
    machine_id: str
    attempt_id: str
    target_digest: str
    can_read: bool
    can_enqueue: bool
    reason_code: str
    can_control: bool | None = None


@dataclass(frozen=True)
class CompletionEvidence:
    session_id: str
    command_id: str | None
    attempt_id: str
    execution: Literal['idle', 'running', 'succeeded', 'failed', 'rejected', 'unknown']
    fresh: bool
    target_digest: str
    reason_code: str


def target_digest_from_session(row: Mapping[str, Any]) -> str:
    """Freeze trusted identity facts, not display names or browser fields."""
    identity = {key: row.get(key, '') for key in (
        'machine_id', 'session_id', 'attempt_id', 'workspace_registration_identity',
        'provider_account_id', 'native_binding_revision')}
    return hashlib.sha256(canonical_bytes(identity)).hexdigest()


def queue_scope(row: Mapping[str, Any], *, actor: str, can_read: bool,
                can_control: bool, available: bool = True,
                key_available: bool = True) -> QueueScope:
    session = str(row.get('session_id', ''))
    family = canonical_family(row.get('agent_family'))
    profile = PROFILES.get(family)
    capabilities = row.get('capabilities', [])
    capabilities = capabilities if isinstance(capabilities, (list, tuple, set, frozenset)) else []
    reason, allowed = '', True
    if not can_read or not can_control:
        reason, allowed = 'control_unavailable', False
    elif not available:
        reason, allowed = 'queue_unavailable', False
    elif not key_available:
        reason, allowed = 'queue_key_unavailable', False
    elif (not session.startswith('runner_') or not row.get('managed')
          or row.get('launch_origin') == 'agf'
          or re.fullmatch(r'runner_(?:[a-f0-9]{16}_)?cli_[A-Za-z0-9_-]+', session)
          or 'desktop_bridge' in capabilities or row.get('adoption_status')):
        reason, allowed = 'queue_unsupported', False
    elif (not profile or not profile.native_resume
          or (family == 'agy' and row.get('runtime_protocol') != 'acp')):
        reason, allowed = 'queue_unsupported', False
    elif (row.get('native_identity_state') != 'verified' or not row.get('attempt_id')
          or not row.get('machine_id') or 'native_resume' not in capabilities):
        reason, allowed = 'native_session_unbound', False
    elif 'queued_followup_v1' not in capabilities:
        reason, allowed = 'queue_unsupported', False
    elif row.get('quarantined') or row.get('native_identity_revoked'):
        reason, allowed = 'queue_target_changed', False
    elif row.get('current_state') in {'running', 'thinking', 'tool_running', 'waiting_permission', 'waiting_input'}:
        reason = 'session_busy'
    elif row.get('online') is False or row.get('fresh') is False:
        reason = 'session_stale'
    return QueueScope(actor=actor, session_id=session, machine_id=str(row.get('machine_id', '')),
                      attempt_id=str(row.get('attempt_id') or ''),
                      target_digest=target_digest_from_session(row), can_read=bool(can_read),
                      can_enqueue=allowed, reason_code=reason, can_control=bool(can_control))


def _ended_result_matches(row, command, result):
    completion = result.get('completion')
    if (not isinstance(completion, Mapping) or set(completion) != {
            'version', 'machine_id', 'attempt_id', 'process_group_id',
            'native_binding_revision', 'node_boot_id', 'end_observed'}
            or type(completion.get('version')) is not int or completion['version'] != 1
            or completion.get('end_observed') is not True
            or not result.get('finished_at')
            or result.get('execution_state') not in {'succeeded', 'failed'}
            or result.get('session_id') != row.get('session_id')
            or result.get('command_id') != command.get('command_id')):
        return False
    for field in ('machine_id', 'attempt_id', 'process_group_id', 'native_binding_revision', 'node_boot_id'):
        expected = row.get(field)
        if not isinstance(expected, str) or not expected or completion.get(field) != expected:
            return False
    return (bool(re.fullmatch('[0-9a-f]{64}', completion['native_binding_revision']))
            and command.get('machine_id', command.get('machine')) == completion['machine_id']
            and command.get('attempt_id') == completion['attempt_id'])


def completion_evidence(row: Mapping[str, Any], command: Mapping[str, Any] | None = None,
                        result: Mapping[str, Any] | None = None, *, fresh: bool = False,
                        target_digest: str = '') -> CompletionEvidence:
    """Appended is a launch receipt; only exact ended results release a slot.

    A v1 completion envelope binds the ended process group and native identity
    to the current boot. Legacy finished_at results cannot unlock this queue.
    """
    session, attempt = str(row.get('session_id', '')), str(row.get('attempt_id') or '')
    command_id = str(command.get('command_id', '')) if command else None
    state, reason = 'unknown', 'execution_unproven'
    busy = row.get('current_state') in {'running', 'thinking', 'tool_running', 'waiting_permission', 'waiting_input'}
    if command is None:
        if busy:
            state, reason = 'running', 'session_busy'
        elif row.get('current_state') in {'completed', 'idle'}:
            state, reason = 'idle', ''
    elif (command.get('session_id') != session or command.get('attempt_id') != attempt):
        reason = 'queue_target_changed'
    elif result and _ended_result_matches(row, command, result):
        result_state = result['execution_state']
        receipt = command.get('receipt_status', '')
        contradictory = (receipt == 'rejected' or (receipt == 'failed' and result_state == 'succeeded'))
        if contradictory:
            reason = 'execution_evidence_conflict'
        elif fresh and not busy:
            state, reason = result_state, ''
        elif busy:
            state, reason = 'running', 'session_busy'
        else:
            reason = 'session_stale'
    elif command.get('receipt_status') == 'rejected':
        state, reason = 'rejected', str(command.get('receipt_reason') or 'command_rejected')
    elif command.get('status') == 'expired' and not command.get('dispatched_s'):
        state, reason = 'rejected', 'command_expired_unstarted'
    elif command.get('receipt_status') == 'executing' or (busy and fresh):
        state, reason = 'running', 'session_busy'
    elif command.get('receipt_status') == 'accepted' or command.get('status') in {'queued','delivered'}:
        reason = 'command_pending'
    return CompletionEvidence(session, command_id, attempt, state, bool(fresh),
                              target_digest or target_digest_from_session(row), reason)
