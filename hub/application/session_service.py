"""Application-layer session ingress and operator query service (Task 6).

``SessionService`` composes the Task 5 repositories behind one bounded
transport-facing surface:

- ``ingest_events`` validates a bounded event batch, durably persists valid
  events (per-event classification, never a lost valid event because a sibling
  is malformed), upserts session metadata, computes a contiguous ACK prefix,
  and returns the ``accepted_through`` / ``next_cursor`` / per-event
  rejects the Session Bridge uploader consumes;
- ``list_sessions`` / ``get_session`` / ``session_events`` /
  ``policy_signals`` form the operator query surface against the same
  repositories;
- a transcript repository failure is isolated as a bounded
  ``session_unavailable`` error - it can never break the legacy observation
  ingest route.

Constructor-injected repositories keep this module free of Flask, request
state, credentials, and module-level path lookups.  The public DTOs are the
shared ``public_session_dto`` / event allowlists, so nothing raw ever leaves
the service.
"""

from __future__ import annotations

import base64
import json
import secrets
import sqlite3
import inspect
import hashlib
from collections.abc import Mapping, Sequence

from session_schema import (
    MAX_BATCH_BYTES,
    MAX_BATCH_EVENTS,
    try_validate_event,
)

from hub.domain.session_ports import (
    SessionError, TranscriptError, AdoptionRepositoryError, SessionStore, TranscriptStore,
)
from hub.domain.interaction import normalize_answer, validate_answer_ids
from hub.domain.session_access import AdoptionAccess, project_session_access
from hub.application.adoption_service import AdoptionServiceError
from hub.application.errors import ApplicationError
from fleet_core.session.redact import Redactor
from fleet_core.control import canonical_json_bytes, validated_control_payload

DEFAULT_QUERY_LIMIT = 100
_MAX_QUERY_LIMIT = 1000
_MAX_SQLITE_SEQUENCE = (1 << 63) - 1


class SessionServiceError(RuntimeError):
    """Bounded session-service error: stable ``code``/``detail``/``status``.

    ``str(err)`` and ``code`` carry only a stable short token - never paths,
    exception text, raw input, or key material.
    """

    _STATUS_OVERRIDES = {
        "session_not_found": 404,
        "session_unavailable": 503,
        "session_not_managed": 409,
        "control_unavailable": 503,
        "invalid_batch": 400,
        "batch_too_many": 400,
        "batch_too_large": 400,
        "invalid_json": 400,
        "interaction_expired": 409,
        "interaction_answered": 409,
        "interaction_pending": 409,
        "interaction_unavailable": 503,
        "feature_unavailable": 503,
        "adoption_unavailable": 503,
        "adoption_store": 503,
        "unknown_session": 404,
        "adoption_revoked": 409,
        "invalid_status_transition": 409,
        "session_action_unavailable": 409,
        "session_busy": 409,
        "native_session_unbound": 409,
        "unsupported_action": 409,
        "invalid_client_token": 400,
        "invalid_message": 400,
        "idempotency_conflict": 409,
        "session_message_unavailable": 503,
        "invalid_cursor": 400,
    }

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = str(detail)[:200] or ""
        self.status = self._STATUS_OVERRIDES.get(code, 400)
        super().__init__(code)

    def __str__(self) -> str:
        return self.code


def _json_bytes(value) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=True))
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise SessionServiceError("invalid_batch", "批次包含不可序列化内容") from exc


def _bounded_limit(value, default: int = DEFAULT_QUERY_LIMIT) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(n, _MAX_QUERY_LIMIT))


def _directory_filter_digest(machine: str | None, capability: str | None = None) -> str:
    # Preserve all existing unfiltered cursors. New predicates bind their own
    # cursor so switching tabs cannot skip the preceding part of the directory.
    value = machine or ""
    if capability:
        value = json.dumps([value, capability], separators=(",", ":"))
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _encode_directory_cursor(snapshot: int, before: int, machine: str | None,
                             capability: str | None = None) -> str:
    value = {"before": before, "filter": _directory_filter_digest(machine, capability),
             "snapshot": snapshot, "version": 1}
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(encoded).rstrip(b"=").decode("ascii")


def _decode_directory_cursor(value: str, machine: str | None,
                             capability: str | None = None) -> tuple[int, int]:
    if not isinstance(value, str) or not 1 <= len(value) <= 256:
        raise SessionServiceError("invalid_cursor")
    try:
        raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
        decoded = json.loads(raw)
    except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
        raise SessionServiceError("invalid_cursor") from None
    if (not isinstance(decoded, dict)
            or set(decoded) != {"before", "filter", "snapshot", "version"}
            or type(decoded.get("version")) is not int or decoded["version"] != 1
            or type(decoded.get("snapshot")) is not int
            or type(decoded.get("before")) is not int
            or decoded.get("filter") != _directory_filter_digest(machine, capability)
            or decoded["snapshot"] < 0 or decoded["before"] < 1
            or decoded["snapshot"] > _MAX_SQLITE_SEQUENCE
            or decoded["before"] > _MAX_SQLITE_SEQUENCE
            or _encode_directory_cursor(decoded["snapshot"], decoded["before"], machine, capability) != value):
        raise SessionServiceError("invalid_cursor")
    return decoded["snapshot"], decoded["before"]


class SessionService:
    """Application service owning the session ingest + operator query use cases."""

    def __init__(self, session_repo: SessionStore, transcript_repo: TranscriptStore, event_publisher=None,
                 search_service=None) -> None:
        self.session_repo = session_repo
        self.transcript_repo = transcript_repo
        self.event_publisher = event_publisher
        self.search_service = search_service
        self.supervisor = None
        self.adoptions = None
        self.account_admission = None
        self.readonly_account_admission = None
        self.prompt_queue = None
        self.runtime_input = None
        self.inbox_authorize = lambda actor: False

    @staticmethod
    def _inbox_page(*, watermark='native:0', warning='source_unavailable'):
        from hub.domain.workbench_inbox import InboxObservationPage
        return InboxObservationPage((), (), None, watermark, 'partial', warning)

    def _inbox_operator(self, actor):
        from hub.domain.workbench_inbox import InboxError, validate_actor
        validate_actor(actor)
        try:
            allowed = self.inbox_authorize(actor)
        except Exception:
            raise InboxError('inbox_source_unavailable', 503) from None
        if allowed is not True:
            raise InboxError('inbox_item_not_found', 404)

    def _inbox_read_context(self, session_id, actor, connection):
        """Fresh existing session access, excluding queue/transcript projection."""
        from hub.domain.workbench_inbox import InboxError
        from hub.infrastructure.native_session_inbox import session_metadata
        self._inbox_operator(actor)
        try:
            row = session_metadata(connection, session_id)
            if row is None:
                raise InboxError('inbox_item_not_found', 404)
            adoption = self._adoption_rows([session_id], read_only=True).get(session_id)
            if adoption is not None and adoption.machine_id != row['machine_id']:
                raise InboxError('inbox_item_not_found', 404)
            snapshot = None if adoption is None else AdoptionAccess(
                machine_id=adoption.machine_id, agent_family=adoption.agent_family,
                status=adoption.status, native_file_path=adoption.native_file_path)
            dto = project_session_access(row, snapshot, self._available_actions(),
                                         adoption_available=self.adoptions is not None)
            if (dto.get('control_capability') != 'available' or row.get('quarantined')
                    or row.get('native_identity_revoked')):
                raise InboxError('inbox_item_not_found', 404)
            if row.get('agent_family') == 'agy':
                # This callback owns read-only task/account metadata snapshots.
                # The control callback can hydrate task bodies and negotiate WAL.
                admission = self.readonly_account_admission
                if not callable(admission):
                    raise InboxError('inbox_source_unavailable', 503)
                binding = admission(row, actor)
                if (not isinstance(binding, Mapping) or binding.get('owner_id') != actor
                        or any(binding.get(key) != row.get(key) for key in
                               ('machine_id', 'session_id', 'attempt_id'))):
                    raise InboxError('inbox_item_not_found', 404)
            # Recheck after every authority read so a revoked callback cannot
            # preserve a grant captured at the start of this request.
            self._inbox_operator(actor)
            return row
        except InboxError:
            raise
        except (SessionServiceError, ApplicationError) as exc:
            if exc.status in {403, 404, 409}:
                raise InboxError('inbox_item_not_found', 404) from None
            raise InboxError('inbox_source_unavailable', 503) from None
        except Exception:
            raise InboxError('inbox_source_unavailable', 503) from None

    def inbox_read_context(self, session_id, actor):
        """Internal metadata admission for read-only receipts and inbox links."""
        from contextlib import closing
        from hub.domain.workbench_inbox import InboxError
        from hub.infrastructure.native_session_inbox import _connect
        # Receipts are independent of the optional inbox schema, but require
        # its explicitly installed live operator callback.
        try:
            with closing(_connect(self.session_repo.db_path, read_only=True)) as connection:
                connection.execute('BEGIN')
                try:
                    return self._inbox_read_context(session_id, actor, connection)
                finally:
                    if connection.in_transaction:
                        connection.rollback()
        except InboxError:
            raise
        except Exception:
            raise InboxError('inbox_source_unavailable', 503) from None

    def _inbox_grant(self, actor, candidate, connection):
        from hub.domain.workbench_inbox import InboxError
        try:
            row = self._inbox_read_context(candidate.session_id, actor, connection)
            return bool(candidate.occurrence.owner_id == actor and all(
                row.get(key) == getattr(candidate, key) for key in
                ('session_id', 'machine_id', 'attempt_id', 'process_group_id')))
        except InboxError as exc:
            if exc.status == 404:
                return False
            raise

    def observe_inbox(self, actor, *, after_cursor=None, limit=32):
        from hub.domain.workbench_inbox import InboxError, InboxObservationPage, validate_actor
        validate_actor(actor)
        if type(limit) is not int or not 1 <= limit <= 32:
            raise InboxError('invalid_inbox_limit')
        try:
            self._inbox_operator(actor)
            with self.session_repo.inbox_read() as connection:
                batch = self.session_repo.observe_inbox(actor, after_cursor=after_cursor,
                                                       limit=limit, connection=connection)
                occurrences, warning = [], batch.warning_code
                partial = batch.source_status != 'ok'
                for candidate in batch.candidates:
                    if self._inbox_grant(actor, candidate, connection):
                        occurrences.append(candidate.occurrence)
                    else:
                        partial = True
                        warning = warning or 'authorization_unavailable'
                self._inbox_operator(actor)
                return InboxObservationPage(tuple(occurrences), (), batch.next_scan_cursor,
                    batch.snapshot_watermark, 'partial' if partial else 'ok', warning)
        except InboxError as exc:
            if exc.code in {'invalid_inbox_actor', 'invalid_inbox_limit', 'invalid_inbox_cursor'}:
                raise
            return self._inbox_page(warning='authorization_unavailable' if exc.status == 404 else 'source_unavailable')
        except Exception:
            return self._inbox_page(warning='source_unavailable')

    def authorize_inbox_item(self, actor, occurrence):
        from hub.domain.workbench_inbox import InboxError
        try:
            self._inbox_operator(actor)
            with self.session_repo.inbox_read() as connection:
                inspected = self.session_repo.inspect_inbox(actor, occurrence, connection=connection)
                if inspected.source_status != 'ok':
                    raise InboxError('inbox_source_unavailable', 503)
                return bool(inspected.candidate is not None
                            and self._inbox_grant(actor, inspected.candidate, connection))
        except InboxError as exc:
            if exc.status == 404:
                return False
            raise
        except Exception:
            raise InboxError('inbox_source_unavailable', 503) from None

    def inspect_inbox_occurrence(self, actor, occurrence):
        from hub.domain.workbench_inbox import InboxError, InboxObservationPage
        try:
            self._inbox_operator(actor)
            with self.session_repo.inbox_read() as connection:
                inspected = self.session_repo.inspect_inbox(actor, occurrence, connection=connection)
                if inspected.source_status != 'ok':
                    return self._inbox_page(watermark=inspected.snapshot_watermark,
                                            warning=inspected.warning_code or 'evidence_unavailable')
                if inspected.candidate is None:
                    return InboxObservationPage((), (), None, inspected.snapshot_watermark, 'ok', None)
                if not self._inbox_grant(actor, inspected.candidate, connection):
                    return self._inbox_page(watermark=inspected.snapshot_watermark, warning='authorization_unavailable')
                resolutions = (inspected.resolution,) if inspected.resolution is not None else ()
                occurrences = () if resolutions else (inspected.candidate.occurrence,)
                self._inbox_operator(actor)
                return InboxObservationPage(occurrences, resolutions, None,
                                            inspected.snapshot_watermark, 'ok', None)
        except InboxError as exc:
            return self._inbox_page(warning='authorization_unavailable' if exc.status == 404 else 'source_unavailable')
        except Exception:
            return self._inbox_page(warning='source_unavailable')

    observe = observe_inbox
    authorize_item = authorize_inbox_item
    inspect_occurrence = inspect_inbox_occurrence

    # -- write use case -----------------------------------------------------

    def ingest_events(self, events) -> dict:
        """Validate, isolate, persist, and ack one bounded event batch.

        Malformed events are rejected per-event (bounded ``{"index", "code"}``)
        and never drop legitimate events around them.  Returns the
        ``accepted_through`` / ``next_cursor`` / ``rejected`` shape the
        uploader consumes.  Raises :class:`SessionServiceError` for
        whole-request bounds or an isolated transcript-store failure.
        """
        if not isinstance(events, Sequence) or isinstance(events, (str, bytes)):
            raise SessionServiceError("invalid_batch", "批次必须是事件列表")
        if len(events) > MAX_BATCH_EVENTS:
            raise SessionServiceError(
                "batch_too_many", f"批次超过 {MAX_BATCH_EVENTS} 条上限")
        if _json_bytes(events) > MAX_BATCH_BYTES:
            raise SessionServiceError("batch_too_large", "批次超过字节上限")

        accepted_through = 0
        stream_id: str | None = None
        batch_key: tuple[str, str] | None = None
        rejected: list[dict] = []
        accepted_sequences: dict[str, set[int]] = {}
        search_events: dict[str, list[str]] = {}
        projected_events: dict[str, list[str]] = {}
        search_diagnostic = None
        stored_count = 0
        # 批内合并会话侧写入：同一 spec 只 upsert 一次、流状态只初始化一次，
        # 观测游标与摘要推送在批末各一次（原先每个事件各开 4 个连接、3 次提交）。
        bound_specs: dict[tuple, dict] = {}
        noted_sequences: dict[str, int] = {}
        last_noted_event: dict[str, tuple[str, str]] = {}
        publish_event: Mapping | None = None
        loop_completed = False

        try:
            for index, raw in enumerate(events):
                if not isinstance(raw, Mapping):
                    rejected.append({"index": index, "code": "invalid_event"})
                    continue
                ok, clean = try_validate_event(raw)
                if not ok:
                    rejected.append({"index": index, "code": clean})
                    continue

                # Exact is a source capability claim, not an event-controlled
                # quality value. Until a signed source grant is wired here,
                # reject it before creating session or transcript rows.
                if clean["capture_quality"] == "exact":
                    rejected.append({
                        "index": index,
                        "code": "capture_source_unverified",
                    })
                    continue

                session_id = clean["session_id"]
                current_key = (session_id, clean["stream_id"])
                if batch_key is None:
                    batch_key = current_key
                    stream_id = clean.get("stream_id")
                elif current_key != batch_key:
                    rejected.append({"index": index, "code": "mixed_stream"})
                    continue
                sequence = int(clean["sequence"])
                try:
                    spec = self._session_spec_from_event(clean)
                    spec_key = tuple(sorted(spec.items()))
                    bound_session = bound_specs.get(spec_key)
                    if bound_session is None:
                        bound_session = self.session_repo.upsert_session(spec)
                        bound_specs[spec_key] = bound_session
                    if clean.get("kind") == "agent_state_changed" and not bound_session.get("managed"):
                        clean["capture_quality"] = "best_effort"
                        clean["payload"].update(state="unknown", confidence="low", reason="unmanaged_source")
                    if session_id not in noted_sequences:
                        self.session_repo.init_stream(session_id)
                        noted_sequences[session_id] = sequence
                    elif sequence > noted_sequences[session_id]:
                        noted_sequences[session_id] = sequence
                    last_noted_event[session_id] = (clean["event_id"], clean["kind"])
                except (SessionError, ValueError, TypeError):
                    # Session-binding failures are per-event; the request continues.
                    rejected.append({"index": index, "code": "invalid_session_binding"})
                    continue
                except (sqlite3.Error, OSError) as exc:
                    # Session-store unavailability (locked / read-only / corrupt)
                    # is a bounded store failure, isolated from the legacy
                    # observation ingest route — never an unhandled 500.
                    raise SessionServiceError(
                        "session_unavailable", "会话存储不可用，观测链路不受影响") from exc

                try:
                    result = self.transcript_repo.ingest(clean)
                except Exception as exc:
                    # Transcript persistence failure is a bounded session error,
                    # isolated from the legacy observation ingest route.
                    raise SessionServiceError(
                        "session_unavailable", "会话存储不可用，观测链路不受影响") from exc

                stored = result.status in ("accepted", "duplicate", "gap")
                if stored:
                    stored_count += 1
                    accepted_sequences.setdefault(session_id, set()).add(sequence)
                    if self.search_service is not None and clean.get("kind") in {
                        "user_message", "assistant_message", "tool_call", "tool_result"
                    }:
                        search_events.setdefault(session_id, []).append(clean["event_id"])
                    if clean.get("kind") in {"agent_state_changed", "interaction_request",
                            "interaction_response", "session_start", "session_metadata",
                            "session_close", "user_message", "assistant_message", "tool_call",
                            "tool_result", "capture_gap", "capture_quality_changed"}:
                        projected_events.setdefault(session_id, []).append(clean["event_id"])
                    if result.status != "duplicate":
                        publish_event = clean
                else:
                    rejected.append({"index": index,
                                     "code": result.reason or "rejected"})
            loop_completed = True
        finally:
            # 批末一次推进观测游标（取批内最大序号）；即使批中途因存储故障
            # 中止，也补记已登记的事件，与旧的逐事件 note_event 行为一致。
            loop_failed = not loop_completed
            for noted_session_id, max_sequence in noted_sequences.items():
                event_id, kind = last_noted_event[noted_session_id]
                try:
                    self.session_repo.note_event(
                        noted_session_id, event_id, max_sequence, kind)
                except (SessionError, sqlite3.Error, OSError, ValueError,
                        TypeError) as exc:
                    if loop_failed:
                        continue
                    raise SessionServiceError(
                        "session_unavailable", "会话存储不可用，观测链路不受影响") from exc

        for projected_session_id, ids in projected_events.items():
            self._project_events(projected_session_id, ids)

        # 摘要推送按批合并：只推最后一条新存储事件（前端按最大游标取值）。
        if publish_event is not None:
            self._publish_session_summary(publish_event)


        if self.search_service is not None:
            for search_session_id, event_ids in search_events.items():
                outcome = self.search_service.index_accepted(
                    self.transcript_repo, self.session_repo, search_session_id, event_ids)
                if outcome and outcome.get("code"):
                    search_diagnostic = "search_unavailable"

        if batch_key is not None and accepted_sequences:
            session_id, _ = batch_key
            cursor_reader = getattr(self.session_repo, "ack_cursor", None)
            try:
                cursor = int(cursor_reader(session_id)) if callable(cursor_reader) else 0
            except (SessionError, sqlite3.Error, OSError) as exc:
                raise SessionServiceError(
                    "session_unavailable", "会话存储不可用，ACK 未提交") from exc
            except (TypeError, ValueError) as exc:
                raise SessionServiceError(
                    "session_unavailable", "会话游标无效，ACK 未提交") from exc
            contiguous_reader = getattr(self.transcript_repo,
                                        "contiguous_sequence", None)
            if callable(contiguous_reader):
                try:
                    cursor = int(contiguous_reader(session_id, cursor))
                except (TranscriptError, sqlite3.Error, OSError) as exc:
                    raise SessionServiceError(
                        "session_unavailable", "会话存储不可用，ACK 未提交") from exc
                except (TypeError, ValueError) as exc:
                    raise SessionServiceError(
                        "session_unavailable", "会话游标无效，ACK 未提交") from exc
            else:
                for sequence in sorted(accepted_sequences.get(session_id, ())):
                    if sequence == cursor + 1:
                        cursor = sequence
                    elif sequence > cursor + 1:
                        break
            accepted_through = cursor
            try:
                self.session_repo.acknowledge(session_id, accepted_through)
            except (SessionError, sqlite3.Error, OSError) as exc:
                raise SessionServiceError(
                    "session_unavailable", "会话存储不可用，ACK 未提交") from exc

        if not rejected and stored_count > 0:
            status = "accepted"
        elif stored_count > 0 or accepted_through > 0:
            status = "partial"
        else:
            status = "rejected"

        diagnostics = {}
        if search_diagnostic:
            diagnostics["search_diagnostic"] = search_diagnostic
        if getattr(self.session_repo, "management_available", True) is False:
            diagnostics["management_diagnostic"] = "feature_unavailable"
        return {
            **diagnostics,
            "ok": True,
            "status": status,
            "stream_id": stream_id or "",
            "accepted_through": accepted_through,
            "next_cursor": secrets.token_hex(16),
            "rejected": rejected,
        }

    def _apply_agent_state(self, event: Mapping) -> None:
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            return
        updater = getattr(self.session_repo, "update_agent_state", None)
        if not callable(updater):
            return
        try:
            updater(
                event["session_id"],
                payload.get("state"),
                payload.get("source"),
                payload.get("confidence"),
                int(event["sequence"]),
            )
        except (SessionError, sqlite3.Error, OSError) as exc:
            raise SessionServiceError(
                "session_unavailable", "会话状态存储不可用") from exc

    def _project_events(self, session_id: str, event_ids: list[str]) -> None:
        """Use stored content, including replay, rather than caller duplicate payloads."""
        reader = getattr(self.transcript_repo, "read_redacted_events", None)
        if not callable(reader) or getattr(self.session_repo, "management_available", True) is False:
            return
        try:
            rows = reader(session_id, event_ids)
            observe = getattr(self.session_repo, 'observe_events', None)
            if callable(observe):
                observe(session_id, rows)
            for event in sorted(rows, key=lambda row: row["cursor"]):
                kind, payload = event["kind"], event.get("payload") or {}
                if kind == "user_message":
                    project_preview = getattr(self.session_repo,
                                              "update_title_preview", None)
                    if (callable(project_preview) and isinstance(payload, Mapping)
                            and isinstance(payload.get("text"), str)):
                        project_preview(session_id, int(event["cursor"]),
                                        payload["text"])
                elif kind == "agent_state_changed":
                    self._apply_agent_state(event)
                elif kind in ("session_start", "session_metadata"):
                    project_metadata = getattr(self.session_repo,
                                               "update_session_metadata", None)
                    if callable(project_metadata) and isinstance(payload, Mapping):
                        project_metadata(session_id, int(event["cursor"]), payload)
                    if any(key in payload for key in ('interactive_questions', 'native_resume', 'desktop_bridge', 'model_takeover')):
                        caps = set(self.session_repo.get_capabilities(session_id))
                        for key in ('interactive_questions', 'native_resume', 'desktop_bridge', 'model_takeover'):
                            if key in payload:
                                caps.discard(key)
                                if payload[key] is True:
                                    caps.add(key)
                        self.session_repo.set_capabilities(session_id, sorted(caps), sequence=event['sequence'])
                    if payload.get('resumed') is True:
                        self.session_repo.reopen_session(session_id, event['sequence'])
                elif kind in ("interaction_request", "interaction_response", "session_close"):
                    clean = Redactor(passthrough=False).redact_event(event)[0]
                    self.session_repo.project_interaction(session_id, event["sequence"], kind, clean["payload"])
                    if kind == "session_close":
                        self._close_session_from_event(event)
        except (SessionError, TranscriptError, sqlite3.Error, OSError, ValueError) as exc:
            raise SessionServiceError("session_unavailable") from exc

    def _publish_session_summary(self, event: Mapping) -> None:
        publisher = self.event_publisher
        if publisher is None:
            return
        payload = event.get("payload")
        status = "running"
        if event.get("kind") == "session_close":
            status = self._close_status(payload)
        try:
            current = self.session_repo.get_session(event["session_id"])
            if isinstance(current, Mapping) and current.get("status"):
                status = str(current["status"])
        except Exception:
            pass
        try:
            publisher.emit(
                "session_update",
                machine=event.get("machine_id"),
                changes=["session"],
                session_id=event.get("session_id"),
                sequence=int(event.get("sequence") or 0),
                cursor=int(event.get("sequence") or 0),
                kind=event.get("kind"),
                capture_quality=event.get("capture_quality"),
                status=status,
            )
        except Exception:
            # Optional observation fan-out cannot make transcript ingest fail.
            return

    @staticmethod
    def _close_status(payload) -> str:
        if isinstance(payload, Mapping):
            raw_status = str(payload.get("status") or "").lower()
            if raw_status in {"failed", "error", "cancelled", "aborted"}:
                return "failed"
            try:
                if int(payload.get("exit_code")) != 0:
                    return "failed"
            except (TypeError, ValueError):
                pass
        return "closed"

    def _close_session_from_event(self, event: Mapping) -> None:
        close = getattr(self.session_repo, "close_session", None)
        if not callable(close):
            return
        try:
            close(event["session_id"], self._close_status(event.get("payload")),
                  event["emitted_at"], sequence=event["sequence"])
        except (SessionError, sqlite3.Error, OSError) as exc:
            raise SessionServiceError(
                "session_unavailable", "会话存储不可用，会话状态未更新") from exc

    @staticmethod
    def _session_spec_from_event(event: dict) -> dict:
        """Derive a SessionRepository spec from a validated session event.

        A managed event carries its own ``process_group_id``; a best-effort
        event without one degrades to an unmanaged row.
        """
        spec: dict = {
            "session_id": event["session_id"],
            "machine_id": event["machine_id"],
            "capture_quality": event.get("capture_quality", "best_effort"),
        }
        group = event.get("process_group_id")
        attempt = event.get("attempt_id")
        if group:
            spec["process_group_id"] = group
            spec["managed"] = True
        else:
            spec["managed"] = False
        if attempt:
            spec["attempt_id"] = attempt
        payload = event.get("payload")
        family = payload.get("agent_family") if isinstance(payload, Mapping) else None
        if isinstance(family, str) and family:
            spec["agent_family"] = family[:64]
        return spec

    # -- bounded DTO helpers ---------------------------------------------------

    @staticmethod
    def _public_event_row(row: Mapping) -> dict:
        """Build a bounded public event DTO from a redacted repo row.

        The row is short-circuited through the shared validator so the public
        surface is exactly the session event allowlist; a corrupt row degrades
        to a bounded skeleton that never leaks a payload.
        """
        sequence = row.get("sequence")
        if (not isinstance(sequence, int) or isinstance(sequence, bool)
                or not 1 <= sequence <= _MAX_SQLITE_SEQUENCE):
            sequence = 0
        candidate: dict = {
            "schema_version": 1,
            "event_id": str(row.get("event_id") or ""),
            "stream_id": row.get("stream_id"),
            "machine_id": row.get("machine_id"),
            "session_id": str(row.get("session_id") or ""),
            "sequence": sequence,
            "kind": str(row.get("kind") or ""),
            "capture_quality": str(row.get("capture_quality") or ""),
            "emitted_at": str(row.get("emitted_at") or ""),
        }
        payload = row.get("payload")
        if payload is not None:
            candidate["payload"] = payload
        ok, clean = try_validate_event(candidate)
        if ok:
            if clean["kind"] in ("interaction_request", "interaction_response"):
                clean = Redactor(passthrough=False).redact_event(clean)[0]
            if sequence > (1 << 53) - 1:
                clean["sequence"] = str(sequence)
            return clean
        return {
            "event_id": candidate["event_id"],
            "session_id": candidate["session_id"],
            "sequence": str(sequence) if sequence > (1 << 53) - 1 else sequence,
            "kind": candidate["kind"],
            "capture_quality": candidate["capture_quality"],
            "emitted_at": candidate["emitted_at"],
        }

    # -- operator query use cases ----------------------------------------------

    def _adoption_rows(self, session_ids, *, read_only=False):
        ids = [sid for sid in session_ids if sid.startswith('adopt_')]
        if not ids or self.adoptions is None:
            return {}
        try:
            repository = self.adoptions.adoption_repo
            return (repository.get_access_readonly(ids) if read_only else repository.get_many(ids))
        except AdoptionRepositoryError as exc:
            raise SessionServiceError(exc.code) from exc

    def _live_session(self, row, adoption, actions):
        snapshot = None if adoption is None else AdoptionAccess(
            machine_id=adoption.machine_id, agent_family=adoption.agent_family,
            status=adoption.status, native_file_path=adoption.native_file_path)
        dto = project_session_access(row, snapshot, actions,
                                     adoption_available=self.adoptions is not None)
        if self.prompt_queue is not None:
            dto['input_capabilities'] = {'queue': self.prompt_queue.project_capability(row)}
        return dto

    def _available_actions(self):
        return self.supervisor.available_actions() if self.supervisor is not None else frozenset()

    def list_sessions(self, machine=None,
                      limit: int = DEFAULT_QUERY_LIMIT,
                      active: bool = False) -> dict:
        """List session metadata as bounded public DTOs."""
        try:
            kwargs = {
                "machine_id": machine or None,
                "limit": _bounded_limit(limit),
            }
            if active:
                kwargs["active_only"] = True
            rows = self.session_repo.list_sessions(**kwargs)
        except SessionError as exc:
            raise SessionServiceError(exc.code) from None
        except Exception:
            raise SessionServiceError("session_unavailable") from None
        rows = [r for r in rows if isinstance(r, Mapping)]
        try:
            capabilities = self.session_repo.get_capabilities_many([r['session_id'] for r in rows])
        except Exception:
            raise SessionServiceError('session_unavailable') from None
        rows = [{**r, 'capabilities': capabilities.get(r['session_id'], [])} for r in rows]
        adoptions = self._adoption_rows([r['session_id'] for r in rows])
        actions = self._available_actions()
        return {"sessions": [self._live_session(r, adoptions.get(r['session_id']), actions) for r in rows]}

    def list_session_page(self, machine=None, limit: int = DEFAULT_QUERY_LIMIT,
                          active: bool = False, cursor: str | None = None,
                          capability: str | None = None) -> dict:
        """Read a stable snapshot page; active-only remains a live legacy slice."""
        if capability not in (None, "message", "control", "read"):
            raise SessionServiceError("invalid_cursor")
        if active:
            if cursor is not None or capability is not None:
                raise SessionServiceError("invalid_cursor")
            return self.list_sessions(machine=machine, limit=limit, active=True)
        if getattr(self.session_repo, "management_available", True) is False:
            raise SessionServiceError("feature_unavailable")
        snapshot = before = None
        if cursor is not None:
            snapshot, before = _decode_directory_cursor(cursor, machine, capability)
        try:
            page = self.session_repo.list_sessions_page(
                machine_id=machine or None, limit=_bounded_limit(limit),
                snapshot_cursor=snapshot, before_cursor=before)
            rows = [row for row in page["sessions"] if isinstance(row, Mapping)]
            capabilities = self.session_repo.get_capabilities_many(
                [row["session_id"] for row in rows])
        except SessionError as exc:
            raise SessionServiceError("invalid_cursor" if exc.code == "invalid_cursor"
                                      else "session_unavailable") from None
        except Exception:
            raise SessionServiceError("session_unavailable") from None
        rows = [{**row, "capabilities": capabilities.get(row["session_id"], [])}
                for row in rows]
        adoptions = self._adoption_rows([row["session_id"] for row in rows])
        actions = self._available_actions()
        result = {
            "sessions": [self._live_session(row, adoptions.get(row["session_id"]), actions)
                         for row in rows],
            "has_more": bool(page["has_more"]),
            "next_cursor": None,
        }
        if capability:
            # Filter the bounded candidate page using the SAME live authority
            # projection as detail and admission, never managed/family guesses.
            # Empty matching pages still advance through the immutable snapshot.
            result["sessions"] = [row for row in result["sessions"] if (
                bool(row["message_delivery"]["available"]) if capability == "message"
                else bool(row["allowed_actions"]) if capability == "control"
                else not row["allowed_actions"])]
        if page["has_more"] and page["next_before_cursor"] is not None:
            result["next_cursor"] = _encode_directory_cursor(
                page["snapshot_cursor"], page["next_before_cursor"], machine, capability)
        return result

    def get_session(self, session_id: str, *, actor=None) -> dict:
        """Return a single bounded session DTO or ``session_not_found``."""
        try:
            row = self.session_repo.get_session(session_id)
        except SessionError as exc:
            raise SessionServiceError(exc.code) from None
        except Exception:
            raise SessionServiceError("session_unavailable") from None
        adoption = self._adoption_rows([session_id]).get(session_id)
        if not row:
            if adoption is None:
                raise SessionServiceError("session_not_found")
            row = {'session_id': session_id, 'managed': False,
                   'started_at': adoption.created_at, 'updated_at': adoption.updated_at}
        else:
            try:
                row["capabilities"] = self.session_repo.get_capabilities(session_id)
            except Exception:
                raise SessionServiceError("session_unavailable") from None
        dto = self._live_session(row, adoption, self._available_actions())
        if self.runtime_input is not None and actor is not None:
            # This service reads source metadata through inbox_read_context;
            # it never calls get_session and cannot recurse into projection.
            dto['runtime_input'] = self.runtime_input.capability(actor, session_id)
        return {"session": dto}

    def _check_control_authority(self, session):
        state = session.get('adoption_status')
        if state and state != 'adopted':
            code = {'revoked': 'adoption_revoked', 'pending': 'invalid_status_transition',
                    'missing': 'unknown_session', 'unavailable': 'adoption_unavailable'}[state]
            raise SessionServiceError(code)
        if not state and not session.get('managed'):
            raise SessionServiceError('session_not_managed')
        if self.supervisor is None:
            raise SessionServiceError('control_unavailable')

    def _check_action(self, session, action):
        self._check_control_authority(session)
        if action == 'append_user_turn' and session.get('message_delivery', {}).get('reason') == 'native_resume_unsupported':
            raise SessionServiceError('unsupported_action')
        if action == 'append_user_turn' and session.get('message_delivery', {}).get('reason') == 'session_busy':
            raise SessionServiceError('session_busy')
        if (action == 'append_user_turn' and session.get('launch_origin') == 'agf'
                and session.get('message_delivery', {}).get('reason') == 'native_session_unbound'):
            raise SessionServiceError('native_session_unbound')
        if action not in session['allowed_actions']:
            raise SessionServiceError('session_action_unavailable')

    def control(self, session_id, *, action, actor, payload=None,
                reason_code='operator_requested', idempotency_key=None,
                message_binding=None, client_token=None):
        # Native answers must first consume their durable question reservation.
        # The public control endpoint cannot dispatch a raw answer command.
        if action == 'answer_native_request':
            raise SessionServiceError('session_action_unavailable')
        if client_token is not None:
            from fleet_core.provider_accounts import client_token as validate_token
            try:
                validate_token(client_token)
            except ValueError as exc:
                raise SessionServiceError('invalid_client_token') from exc
            if action != 'cancel_attempt' or payload is not None or reason_code != 'operator_requested':
                raise SessionServiceError('unsupported_action')
            idempotency_key = 'session-cancel:' + hashlib.sha256(
                canonical_json_bytes([actor, session_id, client_token])).hexdigest()
        return self._control(session_id, action=action, actor=actor, payload=payload,
            reason_code=reason_code, idempotency_key=idempotency_key,
            message_binding=message_binding)

    def _control(self, session_id, *, action, actor, payload=None,
                 reason_code='operator_requested', idempotency_key=None,
                 message_binding=None):
        """All session callers use the same admission path; reads confer no grant."""
        if getattr(self.session_repo, "management_available", True) is False:
            raise SessionServiceError("feature_unavailable")
        session = self.get_session(session_id)['session']
        self._check_action(session, action)
        if action in {'append_user_turn', 'answer_native_request'}:
            self._check_personal_account(session, actor)
        if action == 'configure_model' and (not isinstance(payload, dict) or payload.get('owner_id') != actor):
            raise SessionServiceError('session_action_unavailable')
        if session.get('adoption_status'):
            try:
                # Rechecks state under the same lock as revocation.
                return self.adoptions.control(session_id, action=action, actor=actor,
                    reason_code=reason_code, payload=payload, idempotency_key=idempotency_key,
                    message_binding=message_binding)
            except AdoptionServiceError as exc:
                raise SessionServiceError(exc.code) from exc
        kwargs = {'payload': payload}
        if idempotency_key is not None:
            kwargs['idempotency_key'] = idempotency_key
        if message_binding is not None:
            kwargs['message_binding'] = message_binding
        command = self.supervisor.enqueue(session['machine_id'], session_id,
            session.get('attempt_id'), action, reason_code, **kwargs)
        return {'session_id': session_id, 'command_id': command['command_id'], 'status': 'pending'}

    def _check_personal_account(self, session, actor, *, connection=None):
        if session.get('agent_family') != 'agy':
            return
        if self.account_admission is None:
            raise SessionServiceError('native_session_unbound')
        try:
            admission = self.account_admission
            if connection is not None:
                try:
                    return admission(session, actor, connection=connection)
                except TypeError as exc:
                    # Legacy injected fixtures still expose the old two-arg
                    # callback. Inspect before falling back so real callback
                    # TypeErrors are never hidden.
                    try:
                        supports = 'connection' in inspect.signature(admission).parameters
                    except (TypeError, ValueError):
                        supports = False
                    if supports:
                        raise
                    return admission(session, actor)
            return admission(session, actor)
        except ApplicationError as exc:
            # Only the bounded application code crosses this boundary. Never
            # propagate task instructions, account identifiers or store paths.
            error = SessionServiceError(exc.code)
            error.status = exc.status
            raise error from None

    def pending_interactions(self, session_id: str, *, actor: str) -> dict:
        session = self.get_session(session_id)['session']
        self._check_control_authority(session)
        self._check_personal_account(session, actor)
        if session.get('status') in {'closed', 'failed'}:
            return {'ok': True, 'session_id': session_id, 'interactions': []}
        try:
            rows = self.session_repo.pending_interactions(session_id)
            # Revalidate the public projection; never return answer reservations,
            # client tokens or the native provider's permission identifiers.
            from session_schema import _interaction_request_payload
            return {'ok': True, 'session_id': session_id,
                    'interactions': [_interaction_request_payload(row) for row in rows]}
        except (SessionError, sqlite3.Error, OSError, ValueError) as exc:
            raise SessionServiceError('interaction_unavailable') from exc

    def answer_interaction(self, session_id: str, data: Mapping, *, actor: str = '') -> dict:
        """Reserve one answer; native requests use their own fixed signed action."""
        session = self.get_session(session_id)["session"]
        if getattr(self.session_repo, "management_available", True) is False:
            raise SessionServiceError("feature_unavailable")
        self._check_control_authority(session)
        if "interactive_questions" not in session.get("capabilities", []):
            raise SessionServiceError("interaction_unavailable")
        if session.get("status") in ("closed", "failed") or session.get("current_state") in ("completed", "failed", "stopped"):
            raise SessionServiceError("interaction_expired")
        enqueue = self.supervisor.enqueue
        try:
            supports_idempotency = "idempotency_key" in inspect.signature(enqueue).parameters
        except (TypeError, ValueError):
            supports_idempotency = False
        try:
            request_id, token = validate_answer_ids(data)
            command_key = "interaction:" + hashlib.sha256(
                f"{session_id}\0{request_id}\0{token}".encode("utf-8")).hexdigest()
            question = self.session_repo.get_interaction(session_id, request_id)
            if question is None:
                raise SessionServiceError("interaction_expired")
            native = question.get('delivery') == 'native_permission'
            action = 'answer_native_request' if native else 'append_user_turn'
            self._check_action(session, action)
            answer, text = normalize_answer(question, data)
            self._check_personal_account(session, actor)
            if native:
                if len(answer['selected']) != 1 or answer['text']:
                    raise ValueError('invalid_interaction_answer')
                # Retain caller binding with the durable reservation without
                # exposing native RPC or option identities to the Hub.
                answer = {**answer, 'operator_id': actor}
            receipt = self.session_repo.reserve_interaction(session_id, request_id, token, answer)
            if receipt is not None:
                return receipt
        except ValueError as exc:
            raise SessionServiceError("invalid_interaction_answer") from exc
        except SessionError as exc:
            if exc.code == "interaction_pending":
                existing = None
                find_idempotency = getattr(self.supervisor, "find_idempotency", None)
                if callable(find_idempotency):
                    try:
                        existing = find_idempotency(command_key)
                    except Exception as reconcile_exc:
                        raise SessionServiceError("interaction_unavailable") from reconcile_exc
                if existing and existing.get("command_id"):
                    try:
                        self.session_repo.finish_interaction(
                            session_id, request_id, existing["command_id"])
                    except SessionError as reconcile_exc:
                        if reconcile_exc.code != "interaction_pending":
                            raise SessionServiceError(reconcile_exc.code) from reconcile_exc
                    return {"session_id": session_id,
                            "command_id": existing["command_id"], "status": "queued"}
                # A crash can occur after reserving the answer but before
                # inserting its command. Retry is safe only when the outbox
                # can deduplicate the stable key.
                if not supports_idempotency or not callable(find_idempotency):
                    raise SessionServiceError(exc.code) from exc
            else:
                raise SessionServiceError(exc.code) from exc
        except (sqlite3.Error, OSError) as exc:
            raise SessionServiceError("interaction_unavailable") from exc
        try:
            payload = ({'request_id': request_id, 'selected': answer['selected'][0]}
                       if native else {'text': text})
            enqueue_kwargs = {"payload": payload, 'actor': actor}
            if supports_idempotency:
                enqueue_kwargs["idempotency_key"] = command_key
            dispatch = self._control if native else self.control
            command = dispatch(session_id, action=action, **enqueue_kwargs)
        except SessionServiceError:
            raise
        except Exception as exc:
            # Keep the durable reservation in ``dispatching``. A retry looks
            # up the stable command key first, then safely enqueues if the
            # previous attempt never committed a command.
            raise SessionServiceError("interaction_unavailable") from exc
        try:
            self.session_repo.finish_interaction(session_id, request_id, command["command_id"])
        except (sqlite3.Error, OSError, SessionError) as exc:
            try:
                persisted_command_id = self.session_repo.interaction_command(
                    session_id, request_id)
            except (sqlite3.Error, OSError, SessionError):
                persisted_command_id = None
            if persisted_command_id == command["command_id"]:
                return {"session_id": session_id,
                        "command_id": command["command_id"], "status": "queued"}
            raise SessionServiceError("interaction_pending") from exc
        return {"session_id": session_id, "command_id": command["command_id"], "status": "queued"}

    def send_message(self, session_id: str, text: str, *, actor: str = '',
                     client_token: str | None = None) -> dict:
        """Queue or recover a follow-up through the signed control outbox."""
        try:
            payload = validated_control_payload('append_user_turn', {'text': text})
        except (TypeError, ValueError):
            raise SessionServiceError('invalid_message') from None
        if client_token is None:
            return self.control(session_id, action='append_user_turn', actor=actor,
                                payload=payload)
        if (type(client_token) is not str or not 1 <= len(client_token) <= 128
                or client_token.strip() != client_token
                or any(ord(char) < 0x20 or ord(char) == 0x7f for char in client_token)):
            raise SessionServiceError('invalid_client_token')
        if not isinstance(actor, str) or not actor or len(actor) > 128:
            raise SessionServiceError('session_action_unavailable')

        token_digest = hashlib.sha256(client_token.encode('utf-8')).hexdigest()
        content_digest = hashlib.sha256(canonical_json_bytes(payload)).hexdigest()
        binding = {
            'token_digest': token_digest,
            'operator_id': actor,
            'session_id': session_id,
            'operation': 'append_user_turn',
            'content_digest': content_digest,
        }
        try:
            prior = self.supervisor.find_session_message(token_digest)
        except Exception as exc:
            from hub.application.supervisor_service import SupervisorServiceError
            if isinstance(exc, SupervisorServiceError):
                raise SessionServiceError('session_message_unavailable') from exc
            raise SessionServiceError('session_message_unavailable') from exc
        if prior is not None:
            if any(prior.get(key) != value for key, value in binding.items()):
                raise SessionServiceError('idempotency_conflict')
            return {'session_id': session_id, 'command_id': prior['command_id'],
                    'status': prior['status']}

        try:
            self.control(session_id, action='append_user_turn', actor=actor,
                payload=payload, idempotency_key='session-message:' + token_digest,
                message_binding=binding)
            stored = self.supervisor.find_session_message(token_digest)
        except Exception as exc:
            from hub.application.supervisor_service import SupervisorServiceError
            if isinstance(exc, SupervisorServiceError) and exc.code == 'idempotency_conflict':
                raise SessionServiceError('idempotency_conflict') from exc
            if isinstance(exc, SessionServiceError):
                raise
            if isinstance(exc, SupervisorServiceError):
                raise
            raise SessionServiceError('session_message_unavailable') from exc
        if stored is None or any(stored.get(key) != value for key, value in binding.items()):
            raise SessionServiceError('session_message_unavailable')
        return {'session_id': session_id, 'command_id': stored['command_id'],
                'status': stored['status']}

    def session_events(self, session_id: str,
                       limit: int = DEFAULT_QUERY_LIMIT, after_cursor: int = 0,
                       at_sequence: int | None = None, include_source: bool = True,
                       before_cursor: int | None = None, tail: bool = False,
                       actor: str = '') -> dict:
        """Page by stable Hub ingestion order, independent of source sequences."""
        limit = _bounded_limit(limit)
        try:
            if before_cursor is not None and (tail or after_cursor != 0):
                raise SessionServiceError('invalid_cursor')
            if tail and after_cursor != 0:
                raise SessionServiceError('invalid_cursor')
            if at_sequence is not None:
                after_cursor = self.transcript_repo.event_cursor_before_sequence(session_id, at_sequence)
            rows = self.transcript_repo.read_redacted(
                session_id, limit=limit + 1, after_cursor=after_cursor,
                before_cursor=before_cursor, tail=tail,
                **({'include_source': False} if not include_source else {}))
        except TranscriptError as exc:
            raise SessionServiceError(exc.code) from None
        except SessionServiceError:
            raise
        except Exception:
            raise SessionServiceError("session_unavailable") from None
        reverse_page = tail or before_cursor is not None
        has_more = len(rows) > limit
        page_rows = rows[-limit:] if reverse_page else rows[:limit]
        from hub.application.session_history_service import SessionHistoryService
        history = SessionHistoryService(self.session_repo, self.transcript_repo, self.supervisor).request(
            session_id, page_rows, actor)
        events = [{**self._public_event_row(row), 'cursor': str(row['cursor'])}
                  for row in page_rows]
        for event, row in zip(events, page_rows):
            if row.get('content_state') == 'on_node':
                event['content_state'] = 'on_node'
        if events:
            next_cursor = events[-1]['cursor']
            page_before_cursor = events[0]['cursor']
        elif tail:
            # Keep the empty-tail checkpoint at the request's starting cursor.
            # Reading a separate high-water mark here could skip an event
            # ingested after the empty page query but before this response.
            next_cursor = str(after_cursor)
            page_before_cursor = next_cursor
        else:
            next_cursor = str(before_cursor if before_cursor is not None else after_cursor)
            page_before_cursor = next_cursor
        return {'events': events, 'after_cursor': str(after_cursor),
                'next_cursor': next_cursor, 'before_cursor': page_before_cursor,
                'has_more': has_more, **({'history': history} if history else {})}

    def policy_signals(self, session_id: str) -> dict:
        """Return the bounded policy-signal index for one session."""
        try:
            rows = self.transcript_repo.read_policy_signals(session_id)
        except TranscriptError as exc:
            raise SessionServiceError(exc.code) from None
        except Exception:
            raise SessionServiceError("session_unavailable") from None
        bounded = []
        for r in rows:
            if not isinstance(r, Mapping):
                continue
            bounded.append({
                "session_id": str(r.get("session_id") or ""),
                "emitted_at": str(r.get("emitted_at") or ""),
                "severity": str(r.get("severity") or "")[:64],
                "reason": str(r.get("reason") or "")[:200],
            })
        return {"signals": bounded, "scope": "latest", "limit": 1000}


__all__ = [
    "DEFAULT_QUERY_LIMIT",
    "SessionService",
    "SessionServiceError",
]
