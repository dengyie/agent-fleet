"""Pure, opt-in mapping of reviewed Codex app-server capture notifications.

The caller owns native binding validation, public event/message identity,
sequence allocation, deduplication and capture registration.  This mapper has
no transport, persistence, generated identity, lifecycle authority or release
proof.  Never send an original app-server notification to ``RunnerCapture``:
only the returned sanitized event is eligible for an existing capture path.

Assistant text requires an explicit caller attestation that the *complete
logical text* is public.  Per-delta regular expressions cannot establish that
property when a secret or native reference spans multiple deltas.  The local
redactor is defense in depth, not that attestation's implementation.

Reviewed schema: installed Codex CLI 0.160.0 ``app-server generate-json-schema``.
AgentMessageDeltaNotification.json SHA256:
996e6c0ea65e57bed5a00f410b94381fe5ebf804333e5d00c2b6e6d47e5c55f6
ItemStartedNotification.json SHA256:
7574788d2a352747f50d44be3ef649011cb8de8069da4c655faff14d0aee32c4
ItemCompletedNotification.json SHA256:
d04b9153de38cd8302a2a418a44a65e8265d4c7586d46ea2cc801b594c6acf5b
Only agentMessage and commandExecution are reviewed here.  Rejecting unknown
fields is deliberately stricter than the generated schemas' open objects.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any

from fleet_core.session.redact import MAX_REDACT_COUNT, Redactor
from session_schema import SessionValidationError, validate_event

PROTOCOL_VERSION = "0.160.0"
MAX_FRAME_BYTES = 1 << 20
MAX_TEXT_BYTES = 1 << 18
_METHODS = frozenset({"item/agentMessage/delta", "item/started", "item/completed"})
_PUBLIC_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*\Z", re.ASCII)
_AGENT_REQUIRED = frozenset({"id", "text", "type"})
_AGENT_OPTIONAL = frozenset({"delivery", "memoryCitation", "phase", "questions"})
_COMMAND_REQUIRED = frozenset({"id", "type", "command", "commandActions", "cwd", "status"})
_COMMAND_OPTIONAL = frozenset({
    "aggregatedOutput", "durationMs", "exitCode", "pluginId", "processId", "scriptPath", "source",
})


class CodexCaptureError(ValueError):
    """Bounded public failure with no original notification or identity."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True, repr=False)
class CodexCaptureContext:
    """Caller-validated binding references; native fields remain node-private.

    An empty public message/call id permits metadata contexts for the other
    event type, but cannot emit an event requiring that public id.  No id is
    derived, hashed or generated from the expected native references.
    """

    stream_id: str
    machine_id: str
    session_id: str
    sequence: int
    event_id: str
    emitted_at: str
    validated: bool
    expected_thread_id: str
    expected_turn_id: str
    expected_item_id: str
    public_message_id: str = ""
    public_call_id: str = ""
    text_is_public: bool = False
    protocol_version: str = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        _validate_context(self)


def _native_id(value: Any) -> bool:
    return (type(value) is str and 0 < len(value) <= 256
            and all(32 <= ord(char) < 127 for char in value))


def _validate_context(context: CodexCaptureContext) -> None:
    if type(context) is not CodexCaptureContext:
        raise CodexCaptureError("invalid_context")
    if (type(context.validated) is not bool or type(context.text_is_public) is not bool
            or type(context.sequence) is not int or not 1 <= context.sequence < (1 << 63)
            or type(context.protocol_version) is not str
            or context.protocol_version != PROTOCOL_VERSION
            or type(context.emitted_at) is not str or len(context.emitted_at) > 64):
        raise CodexCaptureError("invalid_context")
    native = (context.expected_thread_id, context.expected_turn_id, context.expected_item_id)
    if not all(_native_id(value) for value in native):
        raise CodexCaptureError("invalid_context")
    for name, maximum, required in (
        ("stream_id", 256, True), ("machine_id", 256, True), ("session_id", 256, True),
        ("event_id", 256, True), ("public_message_id", 128, False), ("public_call_id", 128, False),
    ):
        value = getattr(context, name)
        if (type(value) is not str or len(value) > maximum
                or (not value and required) or (value and not _PUBLIC_ID.fullmatch(value))
                or any(reference in value for reference in native)):
            raise CodexCaptureError("invalid_context")
    try:
        # Reuse the authoritative public envelope and opaque-id rules.
        validate_event(_envelope(context, "assistant_message", {
            "text": "", "is_complete": False, "message_id": context.public_message_id,
        }))
        for value in (context.public_message_id, context.public_call_id):
            if value:
                validate_event({**_envelope(context, "assistant_message", {"text": ""}),
                                "event_id": value})
    except SessionValidationError:
        raise CodexCaptureError("invalid_context") from None


def _envelope(context: CodexCaptureContext, kind: str, payload: dict) -> dict:
    return {
        "schema_version": 1, "event_id": context.event_id, "stream_id": context.stream_id,
        "machine_id": context.machine_id, "session_id": context.session_id,
        "sequence": context.sequence, "kind": kind, "capture_quality": "structured",
        "emitted_at": context.emitted_at, "source": "structured_stream", "payload": payload,
    }


def _json_record(value: Any) -> bool:
    """Bound a direct Python input before schema inspection/serialization."""
    pending = [(value, 0)]
    count = 0
    text_bytes = 0
    while pending:
        current, depth = pending.pop()
        count += 1
        if count > 8192 or depth > 16:
            return False
        kind = type(current)
        if kind is dict:
            if (len(current) > 64
                    or any(type(key) is not str or len(key) > 128 for key in current)):
                return False
            try:
                text_bytes += sum(len(key.encode("utf-8")) for key in current)
            except UnicodeError:
                return False
            pending.extend((child, depth + 1) for child in current.values())
        elif kind is list:
            if len(current) > 1024:
                return False
            pending.extend((child, depth + 1) for child in current)
        elif kind is str:
            if len(current) > MAX_FRAME_BYTES:
                return False
            try:
                text_bytes += len(current.encode("utf-8"))
            except UnicodeError:
                return False
        elif kind is float:
            if not math.isfinite(current):
                return False
        elif kind is int:
            if current.bit_length() > 64:
                return False
        elif kind not in (int, bool, type(None)):
            return False
        if text_bytes > MAX_FRAME_BYTES:
            return False
    try:
        return len(json.dumps(value, ensure_ascii=False).encode("utf-8")) <= MAX_FRAME_BYTES
    except (ValueError, OverflowError, UnicodeError):
        return False


def _shape(value: Any, required: frozenset, optional: frozenset = frozenset()) -> None:
    if type(value) is not dict or not required <= value.keys() or value.keys() - required - optional:
        raise CodexCaptureError("invalid_notification")


def _text(value: Any, *, maximum: int = MAX_FRAME_BYTES) -> bool:
    return type(value) is str and len(value.encode("utf-8")) <= maximum


def _integer(value: Any, bits: int = 64, *, unsigned: bool = False) -> bool:
    low = 0 if unsigned else -(1 << (bits - 1))
    high = (1 << bits) if unsigned else (1 << (bits - 1))
    return type(value) is int and low <= value < high


def _agent_item(item: dict) -> None:
    _shape(item, _AGENT_REQUIRED, _AGENT_OPTIONAL)
    valid = _text(item["text"], maximum=MAX_TEXT_BYTES)
    valid &= item.get("delivery") in (None, "async")
    valid &= item.get("phase") in (None, "commentary", "final_answer")
    questions = item.get("questions")
    if questions is not None:
        if type(questions) is not list:
            raise CodexCaptureError("invalid_notification")
        for question in questions:
            _shape(question, frozenset({"title"}), frozenset({"options"}))
            options = question.get("options")
            valid &= _text(question["title"])
            valid &= (options is None or (type(options) is list and all(_text(x) for x in options)))
    citation = item.get("memoryCitation")
    if citation is not None:
        _shape(citation, frozenset({"entries", "threadIds"}))
        if type(citation["entries"]) is not list or type(citation["threadIds"]) is not list:
            raise CodexCaptureError("invalid_notification")
        valid &= all(_text(x) for x in citation["threadIds"])
        for entry in citation["entries"]:
            _shape(entry, frozenset({"lineStart", "lineEnd", "note", "path"}))
            valid &= (_integer(entry["lineStart"], 32, unsigned=True)
                      and _integer(entry["lineEnd"], 32, unsigned=True)
                      and _text(entry["note"]) and _text(entry["path"]))
    if not valid:
        raise CodexCaptureError("invalid_notification")


def _command_item(item: dict, *, completed: bool) -> None:
    _shape(item, _COMMAND_REQUIRED, _COMMAND_OPTIONAL)
    allowed_status = ("completed", "failed", "declined") if completed else ("inProgress",)
    valid = (item["status"] in allowed_status and _text(item["command"])
             and _text(item["cwd"]) and type(item["commandActions"]) is list)
    valid &= item.get("source", "agent") in (
        "agent", "userShell", "unifiedExecStartup", "unifiedExecInteraction",
    )
    for name in ("aggregatedOutput", "pluginId", "processId", "scriptPath"):
        valid &= item.get(name) is None or _text(item[name])
    for name, bits in (("durationMs", 64), ("exitCode", 32)):
        valid &= item.get(name) is None or _integer(item[name], bits)
    if not valid:
        raise CodexCaptureError("invalid_notification")
    for action in item["commandActions"]:
        if type(action) is not dict:
            raise CodexCaptureError("invalid_notification")
        kind = action.get("type")
        required = frozenset({"command", "type"})
        if kind == "read":
            _shape(action, required | {"name", "path"})
        elif kind in ("listFiles", "search"):
            _shape(action, required, frozenset({"path", "query"} if kind == "search" else {"path"}))
        elif kind == "unknown":
            _shape(action, required)
        else:
            raise CodexCaptureError("invalid_notification")
        if not _text(action["command"]) or (kind == "read" and not _text(action["name"])):
            raise CodexCaptureError("invalid_notification")
        for name in ("path", "query"):
            value = action.get(name)
            if (kind == "read" and name == "path" and not _text(value)
                    or value is not None and not _text(value)):
                raise CodexCaptureError("invalid_notification")


def _event(context: CodexCaptureContext, kind: str, payload: dict) -> tuple[dict, ...]:
    native_replacements = 0
    if "text" in payload:
        text = payload["text"]
        references = {context.expected_thread_id, context.expected_turn_id, context.expected_item_id}
        for reference in sorted(references, key=lambda value: (-len(value), value)):
            native_replacements += text.count(reference)
            text = text.replace(reference, "[REDACTED:native_reference]")
        payload = {**payload, "text": text}
    sanitized, _ = Redactor(passthrough=False).redact_event(_envelope(context, kind, payload))
    if native_replacements:
        metadata = sanitized["redaction"]
        metadata["state"] = "redacted"
        metadata["rules"] = sorted(set(metadata["rules"]) | {"native_reference"})
        metadata["replaced"] = min(MAX_REDACT_COUNT, metadata["replaced"] + native_replacements)
    try:
        event = validate_event(sanitized)
    except SessionValidationError as exc:
        code = "event_too_large" if exc.code == "event_too_large" else "invalid_context"
        raise CodexCaptureError(code) from None
    # Even an unusual caller reference colliding with a fixed public label or
    # redaction placeholder must fail closed.  No native reference may occur
    # in any output string, including keys and the public envelope.
    pending = [event]
    native = (context.expected_thread_id, context.expected_turn_id, context.expected_item_id)
    while pending:
        value = pending.pop()
        if type(value) is dict:
            pending.extend(value.keys())
            pending.extend(value.values())
        elif type(value) is list:
            pending.extend(value)
        elif type(value) is str and any(reference in value for reference in native):
            raise CodexCaptureError("invalid_context")
    return (event,)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("invalid_frame")
        result[key] = value
    return result


def _no_constant(_: str) -> None:
    raise ValueError("invalid_frame")


class CodexAppServerCaptureMapper:
    """Stateless mapper: zero or one sanitized event per validated input."""

    __slots__ = ()

    def map_frame(self, frame: bytes | str, *, context: CodexCaptureContext) -> tuple[dict, ...]:
        """Drop malformed/bounded raw frames; never expose parser diagnostics."""
        _validate_context(context)
        try:
            if type(frame) is bytes:
                if len(frame) > MAX_FRAME_BYTES:
                    return ()
                text = frame.decode("utf-8")
            elif type(frame) is str:
                if len(frame) > MAX_FRAME_BYTES or len(frame.encode("utf-8")) > MAX_FRAME_BYTES:
                    return ()
                text = frame
            else:
                return ()
            record = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_no_constant)
        except (ValueError, UnicodeError, RecursionError, OverflowError):
            return ()
        if (type(record) is not dict or record.keys() != {"method", "params"}
                or type(record["method"]) is not str or type(record["params"]) is not dict):
            return ()
        return self.map_notification(record["method"], record["params"], context=context)

    def map_notification(self, method: str, params: dict, *,
                         context: CodexCaptureContext) -> tuple[dict, ...]:
        """Map a reviewed notification; direct schema errors use fixed codes."""
        _validate_context(context)
        if type(method) is not str or method not in _METHODS or not context.validated:
            return ()
        if not _json_record(params):
            raise CodexCaptureError("invalid_notification")
        if method == "item/agentMessage/delta":
            _shape(params, frozenset({"delta", "threadId", "turnId", "itemId"}))
            if not _text(params["delta"], maximum=MAX_TEXT_BYTES):
                raise CodexCaptureError("invalid_notification")
            item_id = params["itemId"]
        else:
            timestamp = "completedAtMs" if method == "item/completed" else "startedAtMs"
            _shape(params, frozenset({"item", "threadId", "turnId", timestamp}))
            if not _integer(params[timestamp]) or type(params["item"]) is not dict:
                raise CodexCaptureError("invalid_notification")
            item_id = params["item"].get("id")
        if not all(_native_id(value) for value in (params["threadId"], params["turnId"], item_id)):
            raise CodexCaptureError("invalid_notification")
        if (params["threadId"] != context.expected_thread_id
                or params["turnId"] != context.expected_turn_id or item_id != context.expected_item_id):
            return ()
        if method == "item/agentMessage/delta":
            return self._assistant(params["delta"], False, context)
        item = params["item"]
        kind = item.get("type")
        if kind == "agentMessage":
            _agent_item(item)
            return (self._assistant(item["text"], True, context)
                    if method == "item/completed" else ())
        if kind == "commandExecution":
            completed = method == "item/completed"
            _command_item(item, completed=completed)
            if not context.public_call_id:
                raise CodexCaptureError("invalid_context")
            return _event(context, "tool_result" if completed else "tool_call", {
                "tool_name": "command_execution", "call_id": context.public_call_id,
                "status": {"inProgress": "running", "completed": "ok", "failed": "error",
                           "declined": "error"}[item["status"]],
                "arguments": "", "result": "", "digest": "",
            })
        raise CodexCaptureError("unsupported_item")

    @staticmethod
    def _assistant(text: str, completed: bool, context: CodexCaptureContext) -> tuple[dict, ...]:
        if not context.text_is_public:
            return ()
        if not context.public_message_id:
            raise CodexCaptureError("invalid_context")
        return _event(context, "assistant_message", {
            "text": text, "is_complete": completed, "message_id": context.public_message_id,
            "content_mode": "snapshot" if completed else "delta",
        })


__all__ = ["CodexAppServerCaptureMapper", "CodexCaptureContext", "CodexCaptureError"]
