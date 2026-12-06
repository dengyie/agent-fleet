"""Application-layer task service.

``TaskService`` owns the task creation/lifecycle business logic that
previously lived in the HTTP blueprint:

- input validation (delegated to the pure domain validators)
- machine reachability check ("online" = last observation is reachable)
- project whitelist check
- create / list / get / cancel / retry use cases
- task event emission (``task_queued`` / ``task_cancelled``)
- public task DTO serialization

Constructor-injected task repository, observation repository, event
publisher, and host policy keep this module free of Flask, request state, and
module-level path lookups. The service returns public/domain dictionaries and
raises :class:`ApplicationError` for stable application errors; it never
returns an HTTP response.
"""
from __future__ import annotations

import hashlib
import inspect
import logging
import threading
import time
from collections.abc import Mapping
from itertools import islice
from typing import Any

from hub.application.errors import ApplicationError
from hub.application.event_emit import safe_emit
from hub.domain.handoff import HandoffConflict

from hub.domain.task import (
    DEFAULT_AGENT_TYPES,
    DomainError,
    MACHINE_RE,
    TaskStopObservation,
    public_task,
    validate_task_input,
)
from fleet_core.task_result import PATCH_TRUNCATION_SUFFIX
from session_schema import is_valid_session_id
from fleet_core.result_files import (
    MAX_BYTES_PER_WINDOW,
    PathRejected,
    READ_WINDOW_S,
    normalize_path,
    public_file,
    public_file_meta,
    redact_patch,
)

logger = logging.getLogger(__name__)

#: Allowed task states for the list filter (mirrors the repository states).
TASK_STATES = (
    "queued", "leased", "running", "paused",
    "succeeded", "failed", "cancelled", "expired",
)

class TaskHostPolicy:
    """Deployment policy for the task project whitelist.

    Mirrors the legacy precedence: an explicit ``project_whitelist`` mapping
    (machine -> project list) wins; otherwise the whitelist is derived from
    ``hosts.yaml`` rows' ``projects`` fields, matching the old route helper.
    """

    def __init__(self, *, project_whitelist=None, hosts=()) -> None:
        self._whitelist = project_whitelist
        self._hosts = list(hosts or ())

    def project_allowed(self, machine: str, project: str) -> bool:
        return project in self.projects_for(machine)

    def projects_for(self, machine: str) -> list[str]:
        """Project identifiers only; runner paths stay on the target machine."""
        if self._whitelist is not None:
            return list(self._whitelist.get(machine) or [])
        for host in self._hosts:
            if host.get("name") == machine:
                return list(host.get("projects") or [])
        return []

    def handoff_targets(self, project: str) -> list[dict[str, Any]]:
        """Registered same-project targets, bounded for the operator picker."""
        rows = (self._whitelist.items() if self._whitelist is not None else
                ((host.get("name"), host.get("projects") or []) for host in self._hosts))
        matches = (machine for machine, projects in rows if project in (projects or ()))
        return [{"machine": machine, "project": project, "agents": list(DEFAULT_AGENT_TYPES)}
                for machine in islice(matches, 200)]


class TaskService:
    """Application service for the operator-facing task lifecycle."""

    #: Optional cancel->control router (Task 10).  ``None`` keeps the cancel
    #: behaviour byte-identical to the pre-Task-10 surface; wired additively in
    #: bootstrap only when supervisor/session control is enabled.
    cancel_router = None
    provider_accounts = None

    def __init__(self, task_repo, observation_repo, event_publisher,
                 host_policy: TaskHostPolicy, session_repo=None) -> None:
        self.task_repo = task_repo
        self.observation_repo = observation_repo
        self.publisher = event_publisher
        self.hosts = host_policy
        # Optional Phase 3 projection only. None = omit session_id (byte-identical
        # to the pre-Phase-3 public task DTO). Never creates bindings.
        self.session_repo = session_repo
        self._file_bytes: dict[str, list[tuple[float, int]]] = {}
        self._file_read_lock = threading.Lock()

    # -- helpers ------------------------------------------------------------

    def _online_snapshot(self, machine: str):
        """Reachable observation snapshot of ``machine``, or ``None``."""
        current = self.observation_repo.read_current(machine)
        return current if current and current.get("reachable", True) else None

    @staticmethod
    def _agent_installation(snapshot, agent_type: str) -> bool | None:
        """Share installation evidence between discovery and task admission."""
        agents = snapshot.get("agents") if isinstance(snapshot, dict) else None
        if not isinstance(agents, dict) or not agents:
            return None
        state = agents.get(agent_type)
        if state is None:
            return False
        if not isinstance(state, dict) or state.get("error"):
            return None
        installed = state.get("installed")
        return installed if type(installed) is bool else None

    @classmethod
    def _agent_reported_unavailable(cls, snapshot, agent_type: str) -> bool:
        """Only explicit absence rejects dispatch; missing/error reports are unknown."""
        return cls._agent_installation(snapshot, agent_type) is False

    def _emit(self, event: str, machine=None, task_id=None, state=None) -> None:
        # 提交后副作用：统一走 safe_emit（记日志、绝不抛出）。
        safe_emit(self.publisher, event, machine=machine, task_id=task_id,
                  state=state)

    def _task_op(self, fn, *args, **kwargs):
        """Run a task-repository operation, converting infra failures to 503.

        Task-storage failures must degrade the task API (503 ``tasks_unavailable``)
        without disabling the observation/status routes. Application errors
        already raised by the repository are stable and re-raised untouched;
        unexpected infrastructure exceptions are bloomed into a bounded
        ``tasks_unavailable`` error and logged.
        """
        try:
            return fn(*args, **kwargs)
        except DomainError as exc:
            if exc.code in {"workflow_control_required", "idempotency_conflict"}:
                raise ApplicationError(exc.code, exc.detail, 409) from exc
            raise
        except (ApplicationError, HandoffConflict):
            raise
        except Exception as exc:
            logger.exception("task repository operation failed: %r", exc)
            raise ApplicationError(
                "tasks_unavailable",
                "任务存储不可用，观测链路不受影响",
                503,
            ) from None

    # -- write use case ------------------------------------------------------

    def create(self, data: Any, actor: str, *, handoff: dict | None = None, legacy_origin: dict | None = None) -> dict:
        """Validate, apply policy, persist, and announce a new task.

        Returns ``{"ok": True, "created": bool, "task": <public>}``. Raises
        :class:`ApplicationError` for ``machine_offline`` /
        ``project_not_allowed`` and ``DomainError`` for malformed input.
        """
        validated = validate_task_input(
            data, agent_types=DEFAULT_AGENT_TYPES)
        submission = {**validated, "requested_by": actor}
        if handoff is not None:
            submission["handoff"] = handoff
        if legacy_origin is not None:
            submission["legacy_origin"] = legacy_origin
        if validated.get("client_token"):
            existing = self._task_op(self.task_repo.find_task_submission, **submission)
            if existing is not None:
                return {"ok": True, "created": False, "task": self._public_task(existing)}
        machine = validated["machine"]
        project = validated["project"]
        snapshot = self._online_snapshot(machine)
        if snapshot is None:
            raise ApplicationError("machine_offline", f"{machine} 不在线")
        if self._agent_reported_unavailable(snapshot, validated["agent_type"]):
            raise ApplicationError(
                "agent_unavailable",
                f"{machine} 最近一次上报未包含可用的 {validated['agent_type']}")
        if not self.hosts.project_allowed(machine, project):
            raise ApplicationError(
                "project_not_allowed", f"{machine} 未注册项目 {project}")
        self._assert_provider_account(submission, actor)
        task, created = self._task_op(self.task_repo.create_task, **submission)
        if created:
            self._emit("task_queued", task["machine"], task["task_id"], "queued")
        return {"ok": True, "created": created, "task": self._public_task(task)}

    def _assert_provider_account(self, task, actor, *, connection=None, require_connection=False):
        if not task.get("provider_account_id"):
            return
        if task.get("requested_by") != actor:
            raise ApplicationError("forbidden", "", 403)
        if self.provider_accounts is None:
            raise ApplicationError("provider_accounts_unavailable", "", 409)
        if require_connection and connection is None:
            # A Task fence must never acquire a fresh Supervisor writer. The
            # original queue owner already holds S before entering T.
            raise ApplicationError('tasks_unavailable', '', 503)
        if connection is None:
            self.provider_accounts.assert_ready(task["provider_account_id"], task["machine"], actor)
        else:
            try:
                supports_connection = 'connection' in inspect.signature(
                    self.provider_accounts.assert_ready).parameters
            except TypeError:
                supports_connection = False
            except ValueError:
                supports_connection = False
            if supports_connection:
                self.provider_accounts.assert_ready(task["provider_account_id"], task["machine"], actor,
                                                    connection=connection)
            else:
                if require_connection:
                    raise ApplicationError('tasks_unavailable', '', 503)
                # Compatibility for injected legacy test doubles; production
                # ProviderAccountService supports the connection keyword.
                self.provider_accounts.assert_ready(task["provider_account_id"], task["machine"], actor)

    def _assert_existing_provider_account(self, task_id, actor):
        task = self._task_op(self.task_repo.get_task, task_id)
        if task is not None:
            self._assert_provider_account(task, actor)

    def assert_session_account(self, session, actor, *, connection=None,
                               task_connection=None, supervisor_connection=None):
        """Admit personal AGY use from the exact original Runner task only.

        Session metadata is observational, so it cannot grant access to a
        Google profile. Retained attempts resolve through the existing lease
        and result indexes; task owner/account bindings are immutable.

        Legacy ``connection`` is a Supervisor/account handle, never Task. A
        source-fenced caller passes the distinct Task/Supervisor arguments and
        reuses its Task snapshot rather than opening another Task connection.
        """
        if connection is not None and supervisor_connection is not None:
            raise ApplicationError('tasks_unavailable', '', 503)
        provider_connection = supervisor_connection if supervisor_connection is not None else connection
        if task_connection is not None and provider_connection is task_connection:
            raise ApplicationError('tasks_unavailable', '', 503)
        machine = session.get('machine_id')
        attempt = session.get('attempt_id')
        if not isinstance(machine, str) or not machine or not isinstance(attempt, str) or not attempt:
            raise ApplicationError('native_session_unbound', '', 409)
        expected = 'runner_' + hashlib.sha256(machine.encode('utf-8')).hexdigest()[:16] + '_' + attempt
        if session.get('session_id') != expected:
            raise ApplicationError('native_session_unbound', '', 409)
        if task_connection is not None:
            task = self._task_op(self.task_repo.get_session_account_binding, attempt, machine,
                                 connection=task_connection)
        else:
            binding = self._task_op(self.task_repo.get_task_for_attempt, attempt)
            task = self._task_op(self.task_repo.get_task, binding['task_id']) if binding else None
        if (not task or task.get('machine') != machine or task.get('agent_type') != 'agy'
                or session.get('agent_family') != 'agy'):
            raise ApplicationError('native_session_unbound', '', 409)
        if not actor or task.get('requested_by') != actor:
            raise ApplicationError('provider_account_forbidden', '', 403)
        self._assert_provider_account(task, actor, connection=provider_connection,
                                      require_connection=task_connection is not None)
        return {
            'machine_id': machine,
            'session_id': session['session_id'],
            'attempt_id': attempt,
            'owner_id': task['requested_by'],
            'provider_account_id': task.get('provider_account_id'),
        }

    def assert_session_account_readonly(self, session, actor):
        """Observer admission from exact task metadata, with no task/result hydration."""
        machine, attempt = session.get('machine_id'), session.get('attempt_id')
        if not isinstance(machine, str) or not machine or not isinstance(attempt, str) or not attempt:
            raise ApplicationError('native_session_unbound', '', 409)
        expected = 'runner_' + hashlib.sha256(machine.encode('utf-8')).hexdigest()[:16] + '_' + attempt
        if session.get('session_id') != expected or session.get('agent_family') != 'agy':
            raise ApplicationError('native_session_unbound', '', 409)
        task = self._task_op(self.task_repo.get_session_account_binding, attempt, machine)
        if not task or task.get('machine') != machine or task.get('agent_type') != 'agy':
            raise ApplicationError('native_session_unbound', '', 409)
        if not actor or task.get('requested_by') != actor:
            raise ApplicationError('provider_account_forbidden', '', 403)
        identifier = task.get('provider_account_id')
        if identifier:
            if self.provider_accounts is None:
                raise ApplicationError('provider_accounts_unavailable', '', 503)
            self.provider_accounts.assert_ready_readonly(identifier, machine, actor)
        return {'machine_id': machine, 'session_id': session['session_id'], 'attempt_id': attempt,
                'owner_id': task['requested_by'], 'provider_account_id': identifier}

    # -- read use cases ------------------------------------------------------

    def targets(self, machine: str) -> dict:
        """Discover dispatch policy and observed installation, not CLI health."""
        if not isinstance(machine, str) or not MACHINE_RE.fullmatch(machine):
            raise ApplicationError('invalid_machine', 'machine 名不合法', 400)
        snapshot = self.observation_repo.read_current(machine)
        return {'machine': machine, 'projects': self.hosts.projects_for(machine),
                'observed_at': snapshot.get('timestamp') if snapshot else None,
                'agents': {family: {'installed': self._agent_installation(snapshot, family)}
                           for family in DEFAULT_AGENT_TYPES}}

    def get(self, task_id: str, *, wait_seconds: int = 0) -> dict:
        """Public detail of one task, with its result when available."""
        if type(wait_seconds) is not int or not 0 <= wait_seconds <= 30:
            raise ApplicationError('invalid_arguments', 'wait_seconds 必须在 0 到 30 秒之间', 400)
        task = self._task_op(self.task_repo.get_task, task_id)
        if not task:
            raise ApplicationError("not_found", "任务不存在", 404)
        state = task['state']
        deadline = time.monotonic() + wait_seconds
        while state in {'queued', 'leased', 'running'} and task['state'] == state:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.5, remaining))
            task = self._task_op(self.task_repo.get_task, task_id)
            if not task:
                raise ApplicationError('not_found', '任务不存在', 404)
        return {"ok": True, "task": self._public_task(task, with_result=True)}

    def list(self, machine=None, state=None, limit=50) -> dict:
        """List tasks (optionally filtered), returning public DTOs."""
        if state is not None and state not in TASK_STATES:
            raise ApplicationError("invalid_state", "state 不合法")
        tasks = self._task_op(
            self.task_repo.list_tasks,
            machine=machine or None, state=state or None,
            limit=min(200, max(1, int(limit))))
        return {"ok": True, "tasks": self._public_tasks(tasks)}

    def list_files(self, task_id: str) -> dict:
        """Hub-local snapshot listing (no bodies). Missing task → 404."""
        task = self._task_op(self.task_repo.get_task, task_id)
        if not task:
            raise ApplicationError("not_found", "任务不存在", 404)
        rows = self._task_op(self.task_repo.list_result_files, task_id)
        return {
            "ok": True,
            "task_id": task_id,
            "files": [public_file_meta(row) for row in (rows or ())],
        }

    def get_file(self, task_id: str, relpath: str, actor: str) -> dict:
        """Hub-local snapshot body. Operator-auth, rate-limited, audited."""
        try:
            path = normalize_path(relpath)
        except PathRejected:
            raise ApplicationError("invalid_path", "路径不合法", 400) from None
        task = self._task_op(self.task_repo.get_task, task_id)
        if not task:
            raise ApplicationError("not_found", "任务不存在", 404)
        row = self._task_op(self.task_repo.get_result_file, task_id, path)
        if not row:
            raise ApplicationError("not_found", "文件不存在", 404)
        self._enforce_file_rate(actor or "operator", int(row.get("bytes") or 0))
        try:
            self.task_repo.audit_action(
                actor or "operator", "read_task_file", task_id,
                {"path": path, "bytes": int(row.get("bytes") or 0)})
        except (TypeError, ValueError, RuntimeError):
            logger.debug("read_task_file audit skipped", exc_info=True)
        return {"ok": True, **public_file(row)}

    def _enforce_file_rate(self, actor: str, file_bytes: int) -> None:
        now = time.time()
        key = str(actor or "operator")[:128]
        with self._file_read_lock:
            entries = [(ts, sz) for ts, sz in self._file_bytes.get(key, [])
                      if now - ts < READ_WINDOW_S]
            total_bytes = sum(sz for _, sz in entries)
            if total_bytes + file_bytes > MAX_BYTES_PER_WINDOW:
                self._file_bytes[key] = entries
                raise ApplicationError("rate_limited", "读取流量超限，请稍后重试", 429)
            entries.append((now, file_bytes))
            self._file_bytes[key] = entries

    # -- lifecycle mutations --------------------------------------------------

    def cancel_submission(self, client_token: str, actor: str, *, now: float) -> TaskStopObservation:
        try:
            task = self.task_repo.fence_submission(client_token, actor, now=now)
            if task is not None:
                self.cancel(task["task_id"], actor)
            result = self.task_repo.submission_stop(client_token, actor)
        except (DomainError, ApplicationError):
            raise
        except Exception as exc:
            raise ApplicationError("tasks_unavailable", "取消存储不可用", 503) from exc
        if result is None:
            raise ApplicationError("tasks_unavailable", "取消记录不可用", 503)
        return result


    def cancel(self, task_id: str, actor: str) -> dict:
        """Cancel a queued/leased/running task; emit ``task_cancelled``.

        When a Task 10 control router is wired, a MANAGED active attempt is
        additionally routed through ``cancel_attempt``.  The router is invoked
        AFTER the repository transition is accepted and its success/failure can
        never alter the already-committed task state (bounded
        ``control_pending``/``control_failed`` audit is recorded by the router
        instead).  Unmanaged/queued/terminal cancels are runtime-identical.
        """
        row, changed = self._task_op(self.task_repo.cancel_task, task_id, actor)
        if row is None:
            raise ApplicationError("not_found", "任务不存在", 404)
        if changed:
            self._emit("task_cancelled", row["machine"], task_id, "cancelled")
            router = getattr(self, "cancel_router", None)
            if router is not None:
                try:
                    router.enqueue_cancel_attempt(
                        task_id=task_id,
                        attempt_id=row.get("attempt_id") or "",
                        operator=actor,
                        reason_code="operator_requested")
                except (TypeError, ValueError, RuntimeError):
                    # The router records its own bounded audit; the committed
                    # cancel transition is never rolled back or re-driven here.
                    logger.debug("cancel control enqueue skipped", exc_info=True)
        result = {"ok": True, "changed": changed, "task": self._public_task(row)}
        intents = row.get("delegation_cancel_intents")
        if intents:
            result["delegation_fanout"] = self._drain_delegation_cancels(
                task_id, row.get("requested_by") or actor, actor, intents)
        return result

    def _drain_delegation_cancels(self, parent_task_ref, owner_id, actor, intents):
        """Drain at most sixteen original direct-child intents after parent T commits.

        Child Task state remains the only cancellation authority. A command
        enqueue failure is resumable observation and never releases budget.
        """
        if type(intents) is not tuple or len(intents) > 16:
            return {"parent_task_ref": parent_task_ref, "parent_cancelled": True,
                    "child_results": [], "partial": True}
        children = []
        partial = False
        router = getattr(self, "cancel_router", None)
        for intent in intents:
            child_ref = intent["child_task_ref"]
            try:
                if intent["child_cancel_event_pending"]:
                    emitted = safe_emit(self.publisher, "task_cancelled",
                        machine=intent["machine_id"], task_id=child_ref, state="cancelled")
                    if emitted is not None:
                        self._task_op(self.task_repo.acknowledge_delegation_cancel_event,
                            operation_ref=intent["operation_ref"], owner_id=owner_id)
                actual = intent["actual_attempt_ref"]
                command = None
                if intent["control_required"]:
                    if router is None:
                        state = "unsupported_control"
                    else:
                        command = router.enqueue_cancel_attempt(
                            task_id=child_ref, attempt_id=actual, operator=actor,
                            reason_code="parent_cancelled",
                            idempotency_key=intent["control_token"])
                        state = "control_pending" if command else "termination_unknown"
                else:
                    state = self._task_op(self.task_repo.delegation_child_cancel_observation,
                        operation_ref=intent["operation_ref"], owner_id=owner_id)
                self._task_op(self.task_repo.finish_delegation_cancel_intent,
                    operation_ref=intent["operation_ref"], owner_id=owner_id,
                    state=state, command_ref=command)
            except (ApplicationError, TypeError, ValueError, RuntimeError):
                state, command = "control_failed", None
                try:
                    self._task_op(self.task_repo.finish_delegation_cancel_intent,
                        operation_ref=intent["operation_ref"], owner_id=owner_id,
                        state=state, command_ref=None)
                except ApplicationError:
                    pass
            partial = partial or state != "child_cancelled"
            children.append({"operation_ref": intent["operation_ref"],
                "child_task_ref": child_ref, "actual_attempt_ref": intent["actual_attempt_ref"],
                "state": state, "command_ref": command})
        return {"parent_task_ref": parent_task_ref, "parent_cancelled": True,
                "child_results": children, "partial": partial}

    def retry(self, task_id: str, actor: str) -> dict:
        """Requeue a terminal task; emit ``task_queued``."""
        self._assert_existing_provider_account(task_id, actor)
        row, changed = self._task_op(self.task_repo.retry_task, task_id, actor)
        if row is None:
            raise ApplicationError("not_found", "任务不存在", 404)
        if changed:
            self._emit("task_queued", row["machine"], task_id, "queued")
        return {"ok": True, "changed": changed, "task": self._public_task(row)}

    def pause(self, task_id: str, actor: str) -> dict:
        row, changed = self._task_op(self.task_repo.pause_task, task_id, actor)
        if row is None:
            raise ApplicationError("not_found", "任务不存在", 404)
        if not changed and row["state"] != "paused":
            raise ApplicationError("conflict", "当前状态不可暂停", 409)
        if changed:
            self._emit("task_paused", row["machine"], task_id, "paused")
        return {"ok": True, "changed": changed, "task": self._public_task(row)}

    def continue_task(self, task_id: str, actor: str) -> dict:
        self._assert_existing_provider_account(task_id, actor)
        row, changed = self._task_op(self.task_repo.continue_task, task_id, actor)
        if row is None:
            raise ApplicationError("not_found", "任务不存在", 404)
        if not changed:
            raise ApplicationError("conflict", "当前状态不可继续", 409)
        self._emit("task_queued", row["machine"], task_id, "queued")
        return {"ok": True, "changed": True, "task": self._public_task(row)}

    def confirm(self, task_id: str, actor: str) -> dict:
        self._assert_existing_provider_account(task_id, actor)
        row, changed = self._task_op(self.task_repo.confirm_task, task_id, actor)
        if row is None:
            raise ApplicationError("not_found", "任务不存在", 404)
        if not changed:
            raise ApplicationError("not_found", "没有待确认的闸", 404)
        return {"ok": True, "changed": True, "task": self._public_task(row)}

    def reject(self, task_id: str, actor: str) -> dict:
        row, changed = self._task_op(self.task_repo.reject_task, task_id, actor)
        if row is None:
            raise ApplicationError("not_found", "任务不存在", 404)
        if not changed:
            raise ApplicationError("not_found", "没有待确认的闸", 404)
        self._emit("task_cancelled", row["machine"], task_id, "cancelled")
        return {"ok": True, "changed": True, "task": self._public_task(row)}

    def get_diff(self, task_id: str, actor: str) -> dict:
        task = self._task_op(self.task_repo.get_task, task_id)
        if not task:
            raise ApplicationError("not_found", "任务不存在", 404)
        result = task.get("result") or {}
        patch = result.get("diff_patch")
        if not isinstance(patch, str) or not patch:
            raise ApplicationError("not_found", "没有 patch", 404)
        body, _ = redact_patch(patch)
        truncated = body.endswith(PATCH_TRUNCATION_SUFFIX)
        try:
            self.task_repo.audit_action(
                actor or "operator", "read_task_diff", task_id,
                {"bytes": len(body.encode("utf-8"))})
        except (TypeError, ValueError, RuntimeError):
            logger.debug("read_task_diff audit skipped", exc_info=True)
        return {
            "ok": True,
            "task_id": task_id,
            "diff_patch": body,
            "truncated": truncated,
        }

    # -- Phase 3 deep-link projection ----------------------------------------

    def _public_task(self, task: Mapping[str, Any] | None,
                     with_result: bool = False) -> dict[str, Any]:
        """Public task DTO plus optional session_id when a binding already exists."""
        if not isinstance(task, Mapping):
            return {}
        out = public_task(task, with_result=with_result)
        session_id = self._lookup_session_id(task)
        if session_id:
            out["session_id"] = session_id
        if with_result and "result" in out and isinstance(out["result"], dict):
            # Keep list/detail DTO free of full patch bodies; expose a flag.
            patch = out["result"].pop("diff_patch", None)
            if isinstance(patch, str) and patch:
                out["result"]["has_diff_patch"] = True
                out["result"]["diff_patch_bytes"] = len(patch.encode("utf-8"))
        return out

    def _public_tasks(self, tasks) -> list[dict[str, Any]]:
        if not tasks:
            return []
        index = self._session_index_for(tasks)
        out = []
        for task in tasks:
            if not isinstance(task, Mapping):
                continue
            row = public_task(task)
            session_id = index.get((task.get("machine"), task.get("attempt_id")))
            if session_id:
                row["session_id"] = session_id
            out.append(row)
        return out

    def _lookup_session_id(self, task: Mapping[str, Any]) -> str:
        machine = task.get("machine")
        attempt = task.get("attempt_id")
        if not isinstance(machine, str) or not machine:
            return ""
        if not isinstance(attempt, str) or not attempt:
            return ""
        return self._session_index_for([task]).get((machine, attempt), "")

    def _session_index_for(self, tasks) -> dict[tuple, str]:
        """Map (machine, attempt_id) → session_id from existing session rows.

        Fail-closed: missing repo, scan errors, or invalid ids omit the field.
        Does not create, write, or invent bindings. One exact lookup per machine.
        """
        index: dict[tuple, str] = {}
        if self.session_repo is None:
            return index
        machines: dict[str, set[str]] = {}
        for task in tasks:
            if not isinstance(task, Mapping):
                continue
            machine = task.get("machine")
            attempt = task.get('attempt_id')
            if isinstance(machine, str) and machine and isinstance(attempt, str) and attempt:
                machines.setdefault(machine, set()).add(attempt)
        for machine, attempts in machines.items():
            try:
                rows = self.session_repo.sessions_for_attempts(machine, sorted(attempts))
            except (TypeError, ValueError, RuntimeError):
                continue
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                attempt = row.get("attempt_id")
                session_id = row.get("session_id")
                if not isinstance(attempt, str) or not attempt:
                    continue
                if not isinstance(session_id, str) or not is_valid_session_id(session_id):
                    continue
                key = (machine, attempt)
                if key not in index:
                    index[key] = session_id
        return index
