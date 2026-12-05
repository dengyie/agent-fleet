"""Recover cold payloads through the existing signed supervisor read queue."""
from __future__ import annotations

import time
import hashlib

from fleet_core.session.native_history import ACTION, MAX_ITEMS, digest
from hub.application.errors import ApplicationError
from hub.domain.session_ports import TranscriptError


class SessionHistoryService:
    def __init__(self, sessions, transcript, supervisor):
        self.sessions, self.transcript, self.supervisor = sessions, transcript, supervisor

    def request(self, session_id, rows, actor):
        missing = [row for row in rows if row.get('content_state') == 'on_node']
        if not missing:
            return None
        if not actor or self.supervisor is None:
            return {'state': 'unavailable', 'error': 'native_history_unavailable'}
        session = self.sessions.get_session(session_id)
        if session is None:
            return {'state': 'unavailable', 'error': 'native_history_unavailable'}
        items = [{'event_id': row['event_id'], 'ref': row['native_ref']} for row in missing[:MAX_ITEMS]]
        # Persisted queue idempotency coalesces repeated/concurrent page reads.
        # A failed read can be tried again in the next 5-minute window; its
        # receipt is never mistaken for execution of a new control operation.
        key = 'history:' + digest([actor, session_id, items, int(time.time() // 300)])
        try:
            command = self.supervisor.enqueue(session['machine_id'], session_id, session.get('attempt_id'),
                ACTION, 'operator_history', payload={'items': items}, idempotency_key=key)
            receipt = self.supervisor.receipt_status(command['command_id'])
        except Exception:
            return {'state': 'unavailable', 'error': 'native_history_unavailable'}
        if receipt.get('status') in {'failed', 'rejected', 'expired', 'succeeded', 'already_finished'}:
            return {'state': 'unavailable', 'error': next((row['history_error'] for row in missing if row.get('history_error')),
                'native_history_timeout' if receipt.get('status') == 'expired' else 'native_history_unavailable'), 'retry_after_s': 300}
        return {'state': 'pending', 'retry_after_s': 2}

    def report(self, machine, data):
        if (not isinstance(data, dict) or set(data) != {'command_id', 'items'}
                or not isinstance(data['command_id'], str) or len(data['command_id']) > 128
                or not isinstance(data['items'], list) or not 1 <= len(data['items']) <= MAX_ITEMS):
            raise ApplicationError('invalid_history_report', '', 400)
        if self.supervisor is None:
            raise ApplicationError('native_history_unavailable', '', 503)
        try:
            command = self.supervisor.native_history_command(machine, data['command_id'])
        except Exception:
            raise ApplicationError('history_command_unavailable', '', 409) from None
        expected = {item['event_id'] for item in command['payload']['items']}
        actual = [item.get('event_id') for item in data['items'] if isinstance(item, dict)]
        if len(actual) != len(data['items']) or any(not isinstance(eid, str) for eid in actual) or set(actual) != expected or len(actual) != len(expected):
            raise ApplicationError('invalid_history_report', '', 400)
        try:
            restored = self.transcript.restore_native_payloads(command['target']['session_id'], data['items'])
        except TranscriptError as exc:
            raise ApplicationError(exc.code, '', 503 if exc.code == 'native_cache_unavailable' else
                                   409 if exc.code == 'history_content_mismatch' else 400) from None
        except Exception:
            raise ApplicationError('native_history_unavailable', '', 503) from None
        return {'ok': True, 'restored': restored}

    def index(self, machine, data):
        if (not isinstance(data, dict) or set(data) != {'session_id', 'after_cursor', 'matches'}
                or not isinstance(data['session_id'], str) or len(data['session_id']) > 128):
            raise ApplicationError('invalid_history_index', '', 400)
        try:
            session = self.sessions.get_session(data['session_id'])
            prefix = 'runner_' + hashlib.sha256(machine.encode()).hexdigest()[:16] + '_'
            if session is None or session['machine_id'] != machine or not data['session_id'].startswith(prefix):
                raise ApplicationError('session_not_found', '', 404)
            return self.transcript.backfill_native_history(data['session_id'], data['after_cursor'], data['matches'])
        except ApplicationError:
            raise
        except TranscriptError as exc:
            raise ApplicationError(exc.code, '', 503 if exc.code == 'native_cache_unavailable' else
                                   409 if exc.code == 'history_content_mismatch' else 400) from None
        except Exception:
            raise ApplicationError('native_history_unavailable', '', 503) from None
