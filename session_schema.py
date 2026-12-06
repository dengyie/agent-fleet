"""Shared session-event wire contract for the agent-fleet supervision surface.

This module is intentionally dependency-light: it imports only the standard
library so both the Hub (``hub/domain/session.py``) and standalone ``tools/``
scripts can use the same envelope allowlist and size bounds without importing
Flask or Hub application state.  It is a pure data contract - no persistence,
no network, no filesystem access, no CLI packages, no credentials.

The envelope, identity fields, quality model, and size bounds mirror the frozen
agent-session-supervision design (v5):

- event kinds including complete ``source_record`` chunks;
- three ``CAPTURE_QUALITIES`` (``exact > structured > best_effort``);
- single-event and batch size limits;
- ``validate_event`` / ``validate_batch`` that remove unknown top-level fields,
  reject unknown kinds, invalid/missing identity fields, invalid quality, and
  oversized payloads;
- ``partition_batch`` / ``try_validate_event`` that reject malformed events
  without losing the valid ones (per-event classification for later ingest);
- ``public_session_dto`` builds a bounded public session row that never leaks a
  raw path, PID, token, or raw collector output.

Design rules enforced here:

- Public identifiers must never be derived from raw PIDs, filesystem paths,
  tokens, or secrets; the DTO sanitizes path/secret-shaped identifiers.
- Raw collector output must never be passed through: every event kind has an
  explicit payload allowlist, and kinds without one (process_spawn,
  session_metadata, policy_signal, ...) drop every key outside the allowlist.
- ``emitted_at`` must be an RFC3339 timestamp.
- A ``capture_quality_changed`` event carries an explicit old/new quality pair
  and is the only legal downward quality-switch signal.
- ``best_effort`` sources may never upgrade to ``exact``/``structured``.
- A ``capture_gap`` always represents degradation: its ``payload.quality`` must
  be strictly lower than the event's own ``capture_quality`` (never equal or
  elevated), and it must carry ``start_sequence``, ``end_sequence``, and the
  degraded ``quality``.
"""

import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

EVENT_KINDS = frozenset({
    'source_record',
    'session_start',
    'session_metadata',
    'user_message',
    'assistant_message',
    'tool_call',
    'tool_result',
    'process_spawn',
    'process_exit',
    'step_start',
    'step_end',
    'session_close',
    'capture_quality_changed',
    'capture_gap',
    'policy_signal',
    'supervisor_state_changed',
    'agent_state_changed',
    'interaction_request',
    'interaction_response',
})

CAPTURE_QUALITIES = ('exact', 'structured', 'best_effort')

AGENT_STATES = (
    'running', 'waiting_for_user', 'waiting_for_approval', 'idle',
    'completed', 'failed', 'stopped', 'unknown',
)
AGENT_STATE_SOURCES = (
    'hook', 'structured_stream', 'native_transcript', 'pty', 'supervisor',
)
AGENT_STATE_CONFIDENCES = ('high', 'medium', 'low')
INTERACTION_QUESTION_TYPES = ('single', 'multi', 'text', 'confirm')

MAX_INTERACTION_OPTIONS = 32
MAX_INTERACTION_OPTION_LABEL = 256
MAX_INTERACTION_PROMPT = 2000
MAX_INTERACTION_TEXT = 2000
MAX_INTERACTION_TOOL_NAME = 128
MAX_INTERACTION_REASON = 128
MAX_INTERACTION_SELECTED = 32

SCHEMA_VERSION = 1

MAX_EVENT_BYTES = 65536          # 64 KiB per event (post-redaction)
MAX_BATCH_EVENTS = 100
MAX_BATCH_BYTES = 262144         # 256 KiB per batch

_MAX_OPAQUE_ID = 256
_MAX_TEXT = 262144
_MAX_NOTE = 200
_MAX_TOOL_FIELD = 262144

# Every event must carry these identity/envelope fields.  ``attempt_id`` and
# ``process_group_id`` are optional on the envelope (standalone sessions may
# omit ``attempt_id``); managed-session binding is a session-level concern
# enforced by ``hub/domain/session.py``.
_REQUIRED_FIELDS = (
    'schema_version',
    'event_id',
    'stream_id',
    'machine_id',
    'session_id',
    'sequence',
    'kind',
    'capture_quality',
    'emitted_at',
)

_TEXT_PAYLOAD_KINDS = frozenset({'user_message', 'assistant_message', 'source_record'})
_TOOL_PAYLOAD_KINDS = frozenset({'tool_call', 'tool_result'})
_QUALITY_CHANGE_KIND = 'capture_quality_changed'
_CAPTURE_GAP_KIND = 'capture_gap'

# Payload keys that must never survive validation for any event kind.  These
# are defense in depth: every kind also has its own explicit allowlist, so a
# value arriving under one of these names can never reach the public envelope.
_FORBIDDEN_PAYLOAD_KEYS = frozenset({
    'pid', 'process_id', 'path', 'proc_path', 'cwd', 'raw', 'raw_output',
    'collector_output', 'collector', 'command', 'argv', 'command_line',
    'args', 'env', 'environment', 'token', 'secret', 'private_key',
    'credential', 'password', 'api_key', 'access_token', 'bearer',
})

# Explicit payload allowlists per generic event kind.  Fields are deliberately
# whitelisted, so a process_spawn may carry ``process_family``/``owner`` and a
# ``process_group_id`` binding but never ``cmd``/``argv``/``env``/``cwd``/``pid``.
_GENERIC_PAYLOAD_FIELDS: dict[str, tuple[str, ...]] = {
    'session_start': ('agent_family', 'adapter', 'cli_version', 'client_version',
                      'model', 'provider', 'native_started_at', 'interactive_questions', 'runtime_protocol',
                      'launch_origin', 'terminal_kind', 'native_identity_state'),
    'session_metadata': ('agent_family', 'adapter', 'task_id', 'agent_ref', 'provider_account_id',
                         'title', 'model', 'provider', 'client_version',
                         'native_started_at', 'interactive_questions', 'native_resume',
                         'resumed', 'desktop_bridge', 'model_takeover', 'runtime_protocol', 'fill_missing',
                         'launch_origin', 'terminal_kind', 'native_identity_state', 'queued_followup_v1',
                         'workspace_registration_identity', 'native_binding_revision'),
    'process_spawn': ('process_family', 'owner', 'group_binding',
                      'process_group_id'),
    'process_exit': ('exit_code', 'duration_s', 'reason'),
    'step_start': ('step_id', 'step_name'),
    'step_end': ('step_id', 'step_name', 'status', 'duration_s'),
    'session_close': ('reason', 'status', 'exit_code'),
    'policy_signal': ('severity', 'policy', 'reason', 'detail'),
    'supervisor_state_changed': ('old_state', 'new_state', 'reason'),
}

_AGENT_STATE_PAYLOAD_FIELDS = frozenset({
    'state', 'source', 'confidence', 'reason',
})
_INTERACTION_REQUEST_PAYLOAD_FIELDS = frozenset({
    'request_id', 'question_type', 'prompt', 'options', 'allow_custom',
    'tool_name', 'delivery',
})
_INTERACTION_RESPONSE_PAYLOAD_FIELDS = frozenset({
    'request_id', 'selected', 'text',
})

# Opaque identifiers must never encode a path separator or a secret marker.
# ``key`` is restored so 'api_key', 'private', etc. never shape an opaque ID.
_FORBIDDEN_ID_MARKERS = ('/', '\\', 'token', 'key', 'secret', 'private',
                         'password')

_RFC3339_RE = re.compile(
    r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$'
)


class SessionValidationError(ValueError):
    """Stable, bounded validation error with a machine-readable code.

    ``code`` is a short stable token (for example ``invalid_event_kind``) that
    adapters can match on; ``detail`` is a bounded human-readable explanation
    that never embeds raw input values, secrets, paths, or tracebacks.
    ``str(error)`` is always equal to ``code``, so a plain-text consumer can
    never extract raw input from the exception.
    """

    def __init__(self, code: str, detail: str = ''):
        self.code = code
        self.detail = detail[:200]
        super().__init__(code)


# ---------------------------------------------------------------------------
# Quality transitions
# ---------------------------------------------------------------------------

def validate_quality_transition(old_quality: str, new_quality: str) -> str:
    """Validate a capture-quality transition.

    Quality is ordered ``exact > structured > best_effort``.  A transition may
    only stay equal or degrade; ``best_effort`` may never upgrade.  Returns the
    new quality on success and raises :class:`SessionValidationError`
    otherwise, with a stable ``invalid_capture_quality`` /
    ``illegal_quality_upgrade`` code.
    """
    if old_quality not in CAPTURE_QUALITIES:
        raise SessionValidationError('invalid_capture_quality',
                                     'unknown capture quality')
    if new_quality not in CAPTURE_QUALITIES:
        raise SessionValidationError('invalid_capture_quality',
                                     'unknown capture quality')
    old_index = CAPTURE_QUALITIES.index(old_quality)
    new_index = CAPTURE_QUALITIES.index(new_quality)
    if new_index < old_index:
        raise SessionValidationError('illegal_quality_upgrade',
                                     'illegal capture-quality upgrade')
    return new_quality


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _is_opaque_shape(value: str) -> bool:
    lowered = value.lower()
    return not any(marker in lowered for marker in _FORBIDDEN_ID_MARKERS)


def _opaque(value: Any, name: str) -> str:
    """Validate an opaque identifier: string, bounded, not a path/secret."""
    if not isinstance(value, str) or not value:
        raise SessionValidationError('invalid_opaque_id',
                                     f'{name} must be a non-empty opaque id')
    if len(value) > _MAX_OPAQUE_ID:
        raise SessionValidationError('invalid_opaque_id',
                                     f'{name} is too long')
    if not _is_opaque_shape(value):
        raise SessionValidationError('invalid_opaque_id',
                                     f'{name} must not encode a path or secret')
    return value


def _public_id(value: Any) -> str:
    """Return a safe opaque id for a public DTO, or '' if it is not one.

    Path separators and secret markers mean the value cannot be an opaque id
    and must not reach a public surface; redact it to an empty string instead
    of leaking the raw text.
    """
    if not isinstance(value, str) or not value:
        return ''
    if len(value) > _MAX_OPAQUE_ID:
        return ''
    if not _is_opaque_shape(value):
        return ''
    return value


def is_valid_session_id(value: Any) -> bool:
    """Single session-id boundary rule shared by every repository.

    A session id must be a non-empty, bounded opaque string: no path
    separators, no path/DB-shaped fragments (``..``, ``.json``, ``.db``),
    and no secret markers.  Both :mod:`hub.infrastructure.session_repository`
    and :mod:`hub.infrastructure.transcript_repository` gate ingestion AND
    queries through this predicate so an id accepted on the write path can
    never be rejected on the read path (and vice versa).
    """
    if not isinstance(value, str) or not value:
        return False
    if len(value) > _MAX_OPAQUE_ID:
        return False
    if not _is_opaque_shape(value):
        return False
    lowered = value.lower()
    return not any(f in lowered for f in ('..', '.json', '.db'))


def _is_rfc3339(value: str) -> bool:
    """True when ``value`` is a valid RFC3339 timestamp."""
    if not isinstance(value, str) or not _RFC3339_RE.fullmatch(value):
        return False
    try:
        datetime.fromisoformat(value.replace('Z', '+00:00'))
        return True
    except ValueError:
        return False


def _json_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=True))


def _bounded_text(value: Any, limit: int) -> str:
    if value is None:
        return ''
    return str(value)[:limit]


def _payload_text(value: Any, name: str, limit: int) -> str:
    """Bounded text for a payload/event field; rejects nested containers.

    A dict/list/tuple/set value in a payload field would otherwise be
    stringified by ``str()`` and could retain a nested token, path, credential,
    or raw collector output directly inside the public event.  Instead the
    event is rejected with a stable ``invalid_payload_type`` code so an ingest
    pipeline can classify the failure without ever exposing the raw value.
    """
    if isinstance(value, (dict, list, tuple, set)):
        raise SessionValidationError('invalid_payload_type',
                                     f'{name} must be a primitive value')
    if value is None:
        return ''
    return str(value)[:limit]


def normalize_managed(value: Any) -> bool:
    """Strict ``managed`` normalization for session rows and specs.

    Only an actual boolean ``True`` — or the integer ``1`` that JSON
    transports naturally when a spec explicitly writes ``"managed": 1`` — is
    managed.  Every other value, including the strings ``'false'``, ``'0'``,
    ``'no'``, ``'False'``, and ``'true'``, renders the session unmanaged: the
    DTO then reports ``capture_quality='best_effort'`` with
    ``control_capability='unavailable'`` and ``validate_session_spec`` treats
    it as an unmanaged best-effort session.
    """
    if value is True:
        return True
    if isinstance(value, int) and not isinstance(value, bool) and value == 1:
        return True
    return False


def _payload(event: Mapping[str, Any]) -> dict[str, Any]:
    payload = event.get('payload')
    if payload is None:
        return {}
    if not isinstance(payload, Mapping):
        raise SessionValidationError('invalid_payload_type',
                                     'payload must be an object')
    return dict(payload)


def _tool_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a tool_call/tool_result payload to the allowlist."""
    return {
        'tool_name': _payload_text(payload.get('tool_name'), 'tool_name', 128),
        'call_id': _payload_text(payload.get('call_id'), 'call_id', 128),
        'status': _payload_text(payload.get('status'), 'status', 64),
        'arguments': _payload_text(payload.get('arguments'), 'arguments',
                                   _MAX_TOOL_FIELD),
        'result': _payload_text(payload.get('result'), 'result',
                                _MAX_TOOL_FIELD),
        'digest': _payload_text(payload.get('digest'), 'digest', 128),
    }


def _reject_unknown_payload_fields(
    payload: Mapping[str, Any], allowed: frozenset[str],
) -> None:
    if any(field not in allowed for field in payload):
        raise SessionValidationError('unknown_payload_field',
                                     'payload contains an unknown field')


def _enum_payload(value: Any, allowed: tuple[str, ...], name: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise SessionValidationError('invalid_payload_value',
                                     f'{name} is not an allowed value')
    return value


def _agent_state_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the candidate lifecycle state emitted by a capture source."""
    payload = {key: value for key, value in payload.items()
               if key in _AGENT_STATE_PAYLOAD_FIELDS}
    clean = {
        'state': _enum_payload(payload.get('state'), AGENT_STATES, 'state'),
        'source': _enum_payload(payload.get('source'), AGENT_STATE_SOURCES,
                                'source'),
        'confidence': _enum_payload(payload.get('confidence'),
                                    AGENT_STATE_CONFIDENCES, 'confidence'),
        'reason': _payload_text(payload.get('reason'), 'reason',
                                MAX_INTERACTION_REASON),
    }
    reasons = ('session_started', 'user_prompt_submitted', 'tool_started', 'tool_finished',
               'session_ended', 'agent_stopped', 'approval_required', 'user_input_required',
               'prompt_required', 'explicit_state', 'source_disconnected', 'source_unavailable',
               'unmanaged_source', 'unstructured_source', 'supervisor_state', 'process_exited')
    _enum_payload(clean['reason'], reasons, 'reason')
    if clean['source'] == 'pty' and (clean['state'] not in ('unknown', 'idle') or clean['confidence'] != 'low'):
        raise SessionValidationError('invalid_payload_value', 'PTY state is best effort')
    return clean


def _interaction_options(value: Any) -> list[dict[str, str]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise SessionValidationError('invalid_payload_type',
                                     'options must be a list')
    if len(value) > MAX_INTERACTION_OPTIONS:
        raise SessionValidationError('options_too_many',
                                     'options exceed the maximum count')

    clean: list[dict[str, str]] = []
    seen: set[str] = set()
    for option in value:
        if not isinstance(option, Mapping):
            raise SessionValidationError('invalid_payload_type',
                                         'option must be an object')
        if set(option) != {'id', 'label'}:
            raise SessionValidationError('unknown_payload_field',
                                         'option fields are not allowed')
        option_id = _opaque(option.get('id'), 'option_id')
        if option_id in seen:
            raise SessionValidationError('duplicate_option_id',
                                         'option ids must be unique')
        seen.add(option_id)
        label = _payload_text(option.get('label'), 'option_label',
                              MAX_INTERACTION_OPTION_LABEL)
        if not label:
            raise SessionValidationError('invalid_payload_value',
                                         'option label must not be empty')
        clean.append({'id': option_id, 'label': label})
    return clean


def _interaction_request_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    _reject_unknown_payload_fields(payload, _INTERACTION_REQUEST_PAYLOAD_FIELDS)
    request_id = _opaque(payload.get('request_id'), 'request_id')
    question_type = _enum_payload(payload.get('question_type'),
                                  INTERACTION_QUESTION_TYPES, 'question_type')
    prompt = _payload_text(payload.get('prompt'), 'prompt',
                           MAX_INTERACTION_PROMPT)
    if not prompt:
        raise SessionValidationError('invalid_payload_value',
                                     'prompt must not be empty')
    allow_custom = payload.get('allow_custom', False)
    if not isinstance(allow_custom, bool):
        raise SessionValidationError('invalid_payload_type',
                                     'allow_custom must be boolean')
    clean: dict[str, Any] = {
        'request_id': request_id,
        'question_type': question_type,
        'prompt': prompt,
        'options': _interaction_options(payload.get('options')),
        'allow_custom': allow_custom,
    }
    if 'delivery' in payload:
        clean['delivery'] = _enum_payload(payload['delivery'], ('native_permission',), 'delivery')
        if question_type not in ('single', 'confirm') or allow_custom or not clean['options']:
            raise SessionValidationError('invalid_payload_value', 'native permission requires one offered option')
    if len(prompt) + sum(len(option['label']) for option in clean['options']) > MAX_INTERACTION_PROMPT:
        raise SessionValidationError('payload_too_large', 'question text exceeds limit')
    if 'tool_name' in payload:
        tool_name = _payload_text(payload.get('tool_name'), 'tool_name',
                                  MAX_INTERACTION_TOOL_NAME)
        if not tool_name:
            raise SessionValidationError('invalid_payload_value',
                                         'tool_name must not be empty')
        clean['tool_name'] = tool_name
    return clean


def _selected_values(value: Any) -> Any:
    if isinstance(value, str):
        return _opaque(value, 'selected')
    if not isinstance(value, list):
        raise SessionValidationError('invalid_payload_type',
                                     'selected must be an id or list of ids')
    if len(value) > MAX_INTERACTION_SELECTED:
        raise SessionValidationError('selected_too_many',
                                     'selected values exceed the maximum count')
    selected: list[str] = []
    seen: set[str] = set()
    for item in value:
        item_id = _opaque(item, 'selected')
        if item_id in seen:
            raise SessionValidationError('duplicate_selected_id',
                                         'selected ids must be unique')
        seen.add(item_id)
        selected.append(item_id)
    return selected


def _interaction_response_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    _reject_unknown_payload_fields(payload, _INTERACTION_RESPONSE_PAYLOAD_FIELDS)
    clean: dict[str, Any] = {
        'request_id': _opaque(payload.get('request_id'), 'request_id'),
    }
    if 'selected' in payload:
        clean['selected'] = _selected_values(payload['selected'])
    if 'text' in payload:
        clean['text'] = _payload_text(payload.get('text'), 'text',
                                      MAX_INTERACTION_TEXT)
    return clean


def _sane_redaction(redaction: Mapping[str, Any]) -> dict[str, Any]:
    """Allowlist the redaction metadata to bounded public values."""
    state = redaction.get('state')
    if not isinstance(state, str) or state not in ('none', 'redacted', 'partial'):
        state = 'none'
    clean: dict[str, Any] = {
        'state': state,
        'uncertain': bool(redaction.get('uncertain', False)),
    }
    rules = redaction.get('rules')
    if isinstance(rules, list):
        rule_values: list[str] = []
        for rule in rules[:64]:
            if isinstance(rule, (dict, list, tuple, set)):
                rule_values.append('')
            else:
                rule_values.append(str(rule)[:64])
        clean['rules'] = rule_values
    else:
        clean['rules'] = []
    return clean


def _generic_payload(payload: Mapping[str, Any], kind: str) -> dict[str, Any]:
    """Keep only the allowlisted public fields for a generic event kind.

    The per-kind allowlist already restricts the output; as defense in depth,
    any key that names a PID, command/argv/env/cwd, raw collector output,
    credential, or filesystem path is dropped even if it were ever allowlisted.
    Numeric allowlisted fields are preserved; other values are bounded.
    """
    allowed = _GENERIC_PAYLOAD_FIELDS.get(kind, ())
    clean: dict[str, Any] = {}
    for field in allowed:
        if field in _FORBIDDEN_PAYLOAD_KEYS:
            continue
        if field in payload:
            value = payload[field]
            if field in {'interactive_questions', 'native_resume', 'resumed', 'desktop_bridge', 'fill_missing', 'queued_followup_v1'}:
                if not isinstance(value, bool):
                    raise SessionValidationError('invalid_payload_type', 'metadata flag must be boolean')
                clean[field] = value
                continue
            if isinstance(value, (bool, int, float)):
                clean[field] = value
            else:
                clean[field] = _payload_text(value, field, 200)
    return clean


def _session_metadata_payload(payload: Mapping[str, Any], kind: str) -> dict[str, Any]:
    """Keep bounded, explicitly observed session metadata only."""
    clean = _generic_payload(payload, kind)
    for field in ('workspace_registration_identity', 'native_binding_revision'):
        if field in clean and (not isinstance(clean[field], str)
                or not re.fullmatch(r'[a-f0-9]{64}', clean[field])):
            raise SessionValidationError('invalid_payload_type', 'queue identity must be a digest')
    if 'provider_account_id' in clean:
        value = clean['provider_account_id']
        if not isinstance(value, str) or not re.fullmatch(r'pa_[a-f0-9]{32}', value):
            clean.pop('provider_account_id', None)
    if 'runtime_protocol' in payload:
        clean['runtime_protocol'] = _enum_payload(payload['runtime_protocol'],
            ('acp', 'cli_json', 'native_transcript', 'desktop_bridge', 'unknown'), 'runtime_protocol')
    for field, choices in (
        ('launch_origin', ('agf', 'runner', 'native_sync')),
        ('terminal_kind', ('pty', 'conpty')),
        ('native_identity_state', ('pending', 'verified', 'unbound')),
    ):
        if field in payload:
            clean[field] = _enum_payload(payload[field], choices, field)
    for field, maximum in (('title', 160), ('model', 160), ('provider', 96),
                           ('client_version', 96), ('cli_version', 96),
                           ('adapter', 64), ('agent_family', 64),
                           ('native_started_at', 40)):
        if field not in clean:
            continue
        if not isinstance(clean[field], str):
            clean.pop(field, None)
            continue
        value = clean[field].strip()
        if not value or any(ord(char) < 32 or ord(char) == 127 for char in value):
            clean.pop(field, None)
            continue
        clean[field] = value[:maximum]
    native_started_at = clean.get('native_started_at')
    if native_started_at and not _is_rfc3339(native_started_at):
        clean.pop('native_started_at', None)
    return clean


# ---------------------------------------------------------------------------
# Event validation
# ---------------------------------------------------------------------------

def validate_event(event: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one normalized session event.

    Returns the sanitized event as a plain ``dict`` with unknown top-level
    fields dropped.  Raises :class:`ValueError` for unknown event kinds,
    invalid/missing identity fields, invalid capture quality, non-positive or
    non-integer sequences, non-RFC3339 ``emitted_at``, payloads that exceed the
    single-event byte cap, or impossible capture-quality transitions.
    """
    if not isinstance(event, Mapping):
        raise SessionValidationError('invalid_event', 'event must be an object')

    schema_version = event.get('schema_version')
    if schema_version != SCHEMA_VERSION:
        raise SessionValidationError('unsupported_schema_version',
                                     'unsupported schema version')

    for field in _REQUIRED_FIELDS:
        if field not in event:
            raise SessionValidationError('missing_field',
                                         f'missing required field: {field}')

    kind = event['kind']
    if kind not in EVENT_KINDS:
        raise SessionValidationError('invalid_event_kind',
                                     'unknown event kind')

    quality = event['capture_quality']
    if quality not in CAPTURE_QUALITIES:
        raise SessionValidationError('invalid_capture_quality',
                                     'unknown capture quality')

    _opaque(event['event_id'], 'event_id')
    _opaque(event['stream_id'], 'stream_id')
    _opaque(event['machine_id'], 'machine_id')
    _opaque(event['session_id'], 'session_id')

    attempt_id = event.get('attempt_id')
    if attempt_id is not None:
        clean_attempt = _opaque(attempt_id, 'attempt_id')
    else:
        clean_attempt = None

    process_group_id = event.get('process_group_id')
    if process_group_id is not None:
        clean_group = _opaque(process_group_id, 'process_group_id')
    else:
        clean_group = None

    sequence = event['sequence']
    if not isinstance(sequence, int) or isinstance(sequence, bool):
        raise SessionValidationError('invalid_sequence',
                                     'sequence must be an integer')
    if sequence < 1:
        raise SessionValidationError('invalid_sequence',
                                     'sequence must be positive')

    emitted_at = event['emitted_at']
    if not _is_rfc3339(emitted_at):
        raise SessionValidationError('invalid_emitted_at',
                                     'emitted_at must be an RFC3339 timestamp')

    source = event.get('source')
    if source is not None and (not isinstance(source, str) or not source):
        raise SessionValidationError('invalid_source',
                                     'source must be a non-empty string')

    plain_payload = _payload(event)

    # ---- kind-specific payload normalization ------------------------------
    if kind in _TEXT_PAYLOAD_KINDS:
        if 'text' not in plain_payload:
            raise SessionValidationError('missing_payload_text',
                                         'event requires payload.text')
        clean_payload: dict[str, Any] = {
            'text': _payload_text(plain_payload.get('text'), 'text',
                                  _MAX_TEXT),
            'is_complete': bool(plain_payload.get('is_complete', True)),
        }
        if plain_payload.get('message_id') is not None:
            message_id = _payload_text(plain_payload.get('message_id'),
                                       'message_id', 128)
            if message_id and _is_opaque_shape(message_id):
                clean_payload['message_id'] = message_id
        content_mode = plain_payload.get('content_mode')
        if content_mode is not None:
            if content_mode not in ('delta', 'snapshot'):
                raise SessionValidationError('invalid_content_mode',
                                             'unknown message update mode')
            clean_payload['content_mode'] = content_mode
    elif kind in _TOOL_PAYLOAD_KINDS:
        clean_payload = _tool_payload(plain_payload)
    elif kind == _QUALITY_CHANGE_KIND:
        if 'old_quality' not in plain_payload or 'new_quality' not in plain_payload:
            raise SessionValidationError(
                'missing_quality_fields',
                'capture_quality_changed requires old/new quality')
        old_quality_raw = plain_payload.get('old_quality')
        new_quality_raw = plain_payload.get('new_quality')
        if not isinstance(old_quality_raw, str) or not isinstance(new_quality_raw, str):
            raise SessionValidationError('invalid_payload_type',
                                         'quality fields must be strings')
        validate_quality_transition(old_quality_raw, new_quality_raw)
        clean_payload = {
            'old_quality': old_quality_raw,
            'new_quality': new_quality_raw,
            'reason': _payload_text(plain_payload.get('reason'), 'reason',
                                    _MAX_NOTE),
        }
    elif kind == _CAPTURE_GAP_KIND:
        for field in ('start_sequence', 'end_sequence', 'quality'):
            if field not in plain_payload:
                raise SessionValidationError('missing_gap_field',
                                         f'capture_gap requires payload.{field}')
        start = plain_payload['start_sequence']
        end = plain_payload['end_sequence']
        if not (isinstance(start, int) and isinstance(end, int)
                and not isinstance(start, bool) and not isinstance(end, bool)):
            raise SessionValidationError('invalid_gap_sequence',
                                     'capture_gap sequences must be integers')
        if end < start:
            raise SessionValidationError('invalid_gap_sequence',
                                     'capture_gap end before start')
        gap_quality = plain_payload['quality']
        if not isinstance(gap_quality, str):
            raise SessionValidationError('invalid_payload_type',
                                     'gap quality must be a string')
        if gap_quality not in CAPTURE_QUALITIES:
            raise SessionValidationError('invalid_capture_quality',
                                     'unknown capture quality')
        gap_index = CAPTURE_QUALITIES.index(gap_quality)
        event_index = CAPTURE_QUALITIES.index(quality)
        if gap_index <= event_index:
            raise SessionValidationError(
                'gap_must_degrade',
                'capture_gap must represent quality degradation')
        clean_payload = {
            'start_sequence': start,
            'end_sequence': end,
            'reason': _payload_text(plain_payload.get('reason'), 'reason',
                                    _MAX_NOTE),
            'quality': gap_quality,
        }
    elif kind == 'agent_state_changed':
        clean_payload = _agent_state_payload(plain_payload)
    elif kind == 'interaction_request':
        clean_payload = _interaction_request_payload(plain_payload)
    elif kind == 'interaction_response':
        clean_payload = _interaction_response_payload(plain_payload)
    elif kind in ('session_start', 'session_metadata'):
        clean_payload = _session_metadata_payload(plain_payload, kind)
    else:
        # Generic kinds (session_start, session_metadata, process_spawn,
        # process_exit, step_start, step_end, session_close, policy_signal,
        # supervisor_state_changed) only keep their allowlisted payload fields.
        # Non-allowlisted fields - PIDs, paths, commands, credentials, raw
        # collector output - are dropped here.
        clean_payload = _generic_payload(plain_payload, kind)

    # ---- single-event size bound (after redaction) ----------------------
    probe_event = dict(event)
    if 'payload' in event:
        probe_event['payload'] = clean_payload
    if _json_bytes(probe_event) > MAX_EVENT_BYTES:
        raise SessionValidationError('event_too_large',
                                     'event exceeds max bytes')

    redaction = event.get('redaction')
    if redaction is not None and not isinstance(redaction, Mapping):
        raise SessionValidationError('invalid_redaction',
                                     'redaction must be an object')

    clean: dict[str, Any] = {
        'schema_version': SCHEMA_VERSION,
        'event_id': event['event_id'],
        'stream_id': event['stream_id'],
        'machine_id': event['machine_id'],
        'session_id': event['session_id'],
        'sequence': sequence,
        'kind': kind,
        'capture_quality': quality,
        'emitted_at': emitted_at,
    }
    if clean_attempt is not None:
        clean['attempt_id'] = clean_attempt
    if clean_group is not None:
        clean['process_group_id'] = clean_group
    if source is not None:
        clean['source'] = _bounded_text(source, 64)
    if clean_payload:
        clean['payload'] = clean_payload
    if redaction is not None:
        clean['redaction'] = _sane_redaction(redaction)
    if 'native_ref' in event:
        from fleet_core.session.native_history import KINDS, locator
        try:
            if kind not in KINDS:
                raise ValueError('invalid_native_ref')
            clean['native_ref'] = locator(event['native_ref'])
        except ValueError:
            raise SessionValidationError('invalid_native_ref', 'invalid native history reference') from None
    return clean


def validate_batch(events: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Validate an event batch against the fixed upper limits.

    Enforces ``MAX_BATCH_EVENTS`` (count) and ``MAX_BATCH_BYTES`` (serialized
    bytes) across the whole validated batch.  Raises :class:`ValueError` on
    any violation so an adapter can reject the request before persisting
    anything.
    """
    if not isinstance(events, Sequence) or isinstance(events, (str, bytes)):
        raise SessionValidationError('invalid_batch', 'batch must be a list')
    if len(events) > MAX_BATCH_EVENTS:
        raise SessionValidationError('batch_too_many',
                                     'batch exceeds max event count')

    validated = [validate_event(event) for event in events]
    total = _json_bytes(validated)
    if total > MAX_BATCH_BYTES:
        raise SessionValidationError('batch_too_large',
                                     'batch exceeds max bytes')
    return validated


def try_validate_event(event: Mapping[str, Any]) -> tuple[bool, Any]:
    """Validate a single event without raising.

    Returns ``(True, clean_event)`` on success or ``(False, error_code)`` on
    failure.  ``error_code`` is always a stable, bounded non-secret code such
    as ``invalid_event_kind`` - never ``str(exc)``, never a raw input value,
    path, credential, or traceback.  This is the per-event primitive used by
    :func:`partition_batch` so an ingest pipeline can keep valid events even
    when other events in the batch are malformed.
    """
    try:
        clean = validate_event(event)
    except SessionValidationError as exc:
        return False, exc.code
    except (ValueError, TypeError):
        return False, 'invalid_event'
    return True, clean


def partition_batch(
    events: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Partition an event batch into valid and rejected events.

    Returns ``(valid, rejected)``.  ``valid`` preserves the original order of
    events that passed validation; ``rejected`` is a list of ``{"index": int,
    "code": str}`` entries for malformed events, where ``code`` is a stable,
    bounded, non-secret token (never raw exception text or raw input values).
    This is the preserve-valid-events path for later ingest: a malformed event
    is rejected without dropping the legitimate ones around it.

    Raises :class:`ValueError` only when the whole argument is not a list of
    events at all.
    """
    if not isinstance(events, Sequence) or isinstance(events, (str, bytes)):
        raise SessionValidationError('invalid_batch', 'batch must be a list')

    valid: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for index, event in enumerate(events):
        ok, result = try_validate_event(event)
        if ok:
            valid.append(result)
        else:
            rejected.append({'index': index, 'code': result})
    return valid, rejected


# ---------------------------------------------------------------------------
# Public session DTO
# ---------------------------------------------------------------------------

def public_session_dto(session: Mapping[str, Any]) -> dict[str, Any]:
    """Build a bounded public session row for operator/UI display.

    Only allowlisted, non-secret fields are returned.  Raw filesystem paths,
    process PIDs, raw collector output, tokens, and secrets are never
    included.  Opaque identifiers (machine_id, session_id, attempt_id,
    process_group_id) plus surface strings (agent_family, status,
    capabilities) are checked for path/secret shapes and redacted/omitted when
    unsafe.  ``capture_quality`` is clamped to the permitted set, and
    unmanaged sessions always emit ``capture_quality='best_effort'`` even when
    the stored value claims ``exact``/``structured``.  ``started_at`` and
    ``updated_at`` are emitted only when they are valid RFC3339 timestamps;
    otherwise they are omitted.
    """
    if not isinstance(session, Mapping):
        return {}

    managed = normalize_managed(session.get('managed', False))
    quality = str(session.get('capture_quality', ''))
    if quality not in CAPTURE_QUALITIES or not managed:
        quality = 'best_effort'

    dto: dict[str, Any] = {
        'machine_id': _public_id(session.get('machine_id')),
        'session_id': _public_id(session.get('session_id')),
        'managed': managed,
        'capture_quality': quality,
        'control_capability': 'available' if managed else 'unavailable',
    }
    current_state = session.get('current_state')
    state_source = session.get('state_source')
    state_confidence = session.get('state_confidence')
    if not managed:
        current_state = 'unknown'
        state_source = 'unknown'
        state_confidence = 'low'
    else:
        if current_state not in AGENT_STATES:
            current_state = 'unknown'
        if state_source not in AGENT_STATE_SOURCES:
            state_source = 'unknown'
        if state_confidence not in AGENT_STATE_CONFIDENCES:
            state_confidence = 'low'
    dto['current_state'] = current_state
    dto['state_source'] = state_source
    dto['state_confidence'] = state_confidence
    if managed:
        attempt = _public_id(session.get('attempt_id'))
        if attempt:
            dto['attempt_id'] = attempt
    group = _public_id(session.get('process_group_id'))
    if group:
        dto['process_group_id'] = group

    for field in ('agent_family', 'status'):
        value = _public_id(session.get(field))
        if value:
            dto[field] = value[:64]
    for field, allowed in (
        ('launch_origin', {'agf', 'runner', 'native_sync'}),
        ('terminal_kind', {'pty', 'conpty'}),
        ('native_identity_state', {'pending', 'verified', 'unbound'}),
    ):
        value = session.get(field)
        if managed and isinstance(value, str) and value in allowed:
            dto[field] = value
    for field, maximum in (('native_title', 160), ('title_preview', 160), ('model', 160),
                           ('provider', 96), ('client_version', 96),
                           ('adapter', 64)):
        value = session.get(field)
        if (isinstance(value, str) and value.strip()
                and not any(ord(char) < 32 or ord(char) == 127 for char in value)):
            dto[field] = value.strip()[:maximum]
    for field in ('started_at', 'updated_at', 'finished_at'):
        value = session.get(field)
        if _is_rfc3339(value):
            dto[field] = value
    native_started_at = session.get('native_started_at')
    if _is_rfc3339(native_started_at):
        dto['native_started_at'] = native_started_at

    capabilities = session.get('capabilities')
    if isinstance(capabilities, list):
        surfaced = []
        for capability in capabilities[:64]:
            safe = _public_id(capability)
            if safe:
                surfaced.append(safe[:64])
        if surfaced:
            dto['capabilities'] = surfaced
    return dto


__all__ = [
    'AGENT_STATE_CONFIDENCES',
    'AGENT_STATE_SOURCES',
    'AGENT_STATES',
    'CAPTURE_QUALITIES',
    'EVENT_KINDS',
    'INTERACTION_QUESTION_TYPES',
    'MAX_INTERACTION_OPTIONS',
    'SCHEMA_VERSION',
    'SessionValidationError',
    'MAX_BATCH_BYTES',
    'MAX_BATCH_EVENTS',
    'MAX_EVENT_BYTES',
    'is_valid_session_id',
    'normalize_managed',
    'partition_batch',
    'public_session_dto',
    'try_validate_event',
    'validate_batch',
    'validate_event',
    'validate_quality_transition',
]
