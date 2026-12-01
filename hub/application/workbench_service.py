"""Read-only, source-authorized directory projection; no transcript access."""
from __future__ import annotations

from datetime import datetime, timezone
import math
import re
from typing import Callable
from urllib.parse import quote

from hub.domain.workbench import (
    FILTER_DIGEST, WorkbenchCursor, WorkbenchError, WorkbenchPage,
    WorkbenchSessionSummary, WorkbenchTokenCodec, actor_scope,
)

_SAFE_ID = re.compile(r'^[A-Za-z0-9._~-]{1,128}$')


def _safe_id(value):
    return value if isinstance(value, str) and value not in {'.', '..'} and _SAFE_ID.fullmatch(value) else None


def _label(value, fallback='', maximum=160):
    if not isinstance(value, str) or any(ord(c) < 32 or ord(c) == 127 for c in value):
        return fallback
    return value.strip()[:maximum] or fallback


def _timestamp(value):
    try:
        if isinstance(value, (float, int)) and not isinstance(value, bool):
            return datetime.fromtimestamp(value, timezone.utc).isoformat().replace('+00:00', 'Z') if math.isfinite(value) and value > 0 else None
        if isinstance(value, str) and len(value) <= 40:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is not None: return parsed.isoformat().replace('+00:00', 'Z')
    except (OverflowError, ValueError, OSError):
        pass
    return None


def _unavailable(kind):
    return WorkbenchPage((), None, 'unavailable', (kind,))


class PlatformSourceAdapter:
    def __init__(self, repository, codec):
        self.repository, self.codec = repository, codec

    def page(self, *, actor, limit, cursor):
        if self.repository is None: return _unavailable('platform')
        try:
            result = self.repository.list_workbench_conversations(actor, limit=limit,
                snapshot_cursor=int(cursor.snapshot) if cursor else None,
                before_cursor=cursor.before if cursor else None)
            items = []
            partial = result.get('source_status', 'ok') != 'ok' or len(result['items']) > limit
            for row in result['items'][:limit]:
                source_id = _safe_id(row.get('conversation_id'))
                if not source_id:
                    partial = True
                    continue
                ref = self.codec.encode_ref(actor, 'platform', source_id)
                state = row.get('latest_run_state')
                activity = ('running' if state in {'queued', 'running', 'waiting_node', 'waiting_task'}
                            else 'idle' if state in {'succeeded', 'failed', 'cancelled', 'waiting_approval'}
                            else 'unknown')
                items.append(WorkbenchSessionSummary(
                    ref=ref,
                    display_name=_label(row.get('title'), 'Untitled conversation', 120),
                    project_ref=self.codec.opaque_reference(actor, 'platform-project', _safe_id(row.get('workspace_id'))),
                    agent_family=None, node_ref=None, node_display_name=None,
                    activity_at=_timestamp(row.get('latest_run_at')), activity_state=activity,
                    capabilities={'read': True, 'message': row.get('archived_at') is None, 'control': False},
                    waiting_reason='waiting_approval' if state == 'waiting_approval' else None,
                    deep_link='/workbench?kind=platform&ref=' + ref.id, source_status='partial' if partial else 'ok'))
            token = None
            if result.get('has_more') and result.get('next_before_cursor') is not None:
                token = self.codec.encode_cursor(WorkbenchCursor(actor_scope(actor), 'platform', FILTER_DIGEST,
                    str(result['snapshot_cursor']), result['next_before_cursor']))
            return WorkbenchPage(tuple(items), token, 'partial' if partial else 'ok', ('platform',) if partial else ())
        except Exception:
            # The authenticated workbench cursor was already validated. A
            # source rejecting its watermark is unavailable, not a fabricated
            # empty successful snapshot (nor a client tampering allegation).
            return _unavailable('platform')


class NativeSourceAdapter:
    def __init__(self, sessions, codec):
        self.sessions, self.codec = sessions, codec

    def page(self, *, actor, limit, cursor):
        if self.sessions is None: return _unavailable('native')
        try:
            # Existing repository reads limit+1 candidates. 49 keeps its SQL
            # fetch at <=50, including the continuation sentinel, on every page.
            from hub.application.session_service import _decode_directory_cursor, _encode_directory_cursor
            native_cursor = (_encode_directory_cursor(int(cursor.snapshot), cursor.before, None)
                             if cursor else None)
            result = self.sessions.list_session_page(machine=None, limit=min(limit, 49),
                active=False, cursor=native_cursor, capability=None)
            items = []
            # The legacy native service projects capabilities and adoption
            # authority with separate reads (and possibly a separate DB).
            # The directory order is stable, but it is not an atomic source
            # snapshot, so the public page must remain explicitly partial.
            partial = True
            for row in result['sessions'][:49]:
                source_id = _safe_id(row.get('session_id'))
                if not source_id:
                    partial = True
                    continue
                ref = self.codec.encode_ref(actor, 'native', source_id)
                state = row.get('current_state')
                activity = ('running' if state in {'running', 'thinking', 'tool_running'}
                    else 'idle' if state in {'idle', 'completed', 'stopped', 'failed', 'waiting_for_user', 'waiting_for_approval'}
                    else 'unknown')
                actions = row.get('allowed_actions', [])
                items.append(WorkbenchSessionSummary(
                    ref=ref,
                    display_name=_label(row.get('native_title'), _label(row.get('title_preview'), 'Native session')),
                    project_ref=None, agent_family=_safe_id(row.get('agent_family')),
                    node_ref=self.codec.opaque_reference(actor, 'native-node', _safe_id(row.get('machine_id'))),
                    node_display_name=None, activity_at=_timestamp(row.get('updated_at')),
                    activity_state=activity,
                    capabilities={'read': True, 'message': bool(row.get('message_delivery', {}).get('available')),
                                  'control': bool(actions)},
                    waiting_reason=state if state in {'waiting_for_user', 'waiting_for_approval'} else None,
                    deep_link='/workbench?kind=native&ref=' + ref.id, source_status='partial' if partial else 'ok'))
            token = None
            if result.get('next_cursor'):
                snapshot, before = _decode_directory_cursor(result['next_cursor'], None)
                token = self.codec.encode_cursor(WorkbenchCursor(actor_scope(actor), 'native', FILTER_DIGEST, str(snapshot), before))
            return WorkbenchPage(tuple(items), token, 'partial' if partial else 'ok', ('native',) if partial else ())
        except Exception:
            return _unavailable('native')


class WorkbenchService:
    def __init__(self, *, codec: WorkbenchTokenCodec, platform=None, sessions=None,
                 native_authorized: Callable[[str], bool] | None = None,
                 actor_authorized: Callable[[str], bool] | None = None):
        self.codec, self.platform, self.sessions = codec, platform, sessions
        self.native_authorized = native_authorized or (lambda _: False)
        self.actor_authorized = actor_authorized or (lambda _: True)
        self.adapters = {'platform': PlatformSourceAdapter(platform, codec), 'native': NativeSourceAdapter(sessions, codec)}

    def _actor(self, actor):
        actor_scope(actor)
        if not self.actor_authorized(actor): raise WorkbenchError('forbidden', 403)

    def allowed_source_kinds(self, actor):
        self._actor(actor)
        return tuple(kind for kind, allowed in (
            ('platform', self.platform is not None),
            ('native', self.sessions is not None and self.native_authorized(actor))) if allowed)

    def _authorize_kind(self, actor, kind):
        self._actor(actor)
        if kind not in self.adapters: raise WorkbenchError('invalid_kind')
        if kind == 'native' and not self.native_authorized(actor): raise WorkbenchError('forbidden', 403)

    def list_sessions(self, actor, kind, limit=50, cursor=None):
        self._authorize_kind(actor, kind)
        if type(limit) is not int or not 1 <= limit <= 100: raise WorkbenchError('invalid_limit')
        decoded = self.codec.decode_cursor(cursor, actor=actor, kind=kind) if cursor is not None else None
        return self.adapters[kind].page(actor=actor, limit=min(limit, 50) if decoded is None else limit, cursor=decoded)

    def open_session(self, actor, kind, ref):
        self._authorize_kind(actor, kind)
        source_id = self.codec.decode_ref(actor, kind, ref)
        try:
            if kind == 'platform':
                row = self.platform.get_workbench_conversation(actor, source_id) if self.platform else None
            else:
                row = self.sessions.get_session(source_id).get('session') if self.sessions else None
            if not row: raise WorkbenchError('session_not_found', 404)
        except WorkbenchError: raise
        except Exception as exc:
            if getattr(exc, 'code', None) == 'session_not_found': raise WorkbenchError('session_not_found', 404) from None
            raise WorkbenchError('source_unavailable', 503) from None
        return {'deep_link': ('/conversation/' if kind == 'platform' else '/session/') + quote(source_id, safe='') + ('?view=chat' if kind == 'native' else '')}
