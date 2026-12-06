"""Fixed, bounded executor for commands received by an execution Node."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from fleet_core.artifact_export import EXPORT_ACTION, ArtifactExportError
from fleet_core.artifact_receive import RECEIVE_ACTION, ArtifactReceiveError
from fleet_core.backends.base import ToolReceipt
from fleet_core.browser_policy import BROWSER_TOOLS, BrowserBackendError
from fleet_core.capability import CapabilityError
from fleet_core.capability_execution import CAPABILITY_ARGUMENT
from fleet_core.node_action_contract import (
    BROWSER_SESSION_CAPABILITY,
    NODE_TOOLS,
    POSTCHECK_ACTION,
    POSTCHECK_ACTIONS,
    SERVICE_COMMAND_ACTIONS,
    SERVICE_LOG_ACTION,
    SERVICE_LOGS_POSTCHECK_ACTION,
    SERVICE_NODE_ACTIONS,
    SERVICE_POSTCHECK_ACTION,
)
from fleet_core.platform_command import MAX_COMMAND_RESULT_BYTES, canonical_command_bytes
from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION, RemoteTestError
from fleet_core.workflow.dag_fixed_test_codec import parse_dag_fixed_test_request
from fleet_core.workflow.dag_fixed_test_stopped import parse_dag_fixed_test_outcome
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json
from fleet_core.web_agent_contract import WEB_AGENT_TOOLS, MuseBridgeError

from .browser_backend import BrowserExecutionError
from .services.logs import ServiceLogReaderError


class NodeToolExecutor:
    """Translate the signed wire action into an existing backend call.

    ``argv`` goes to the configured backend, which owns the direct-VM or sandbox
    execution policy. It is never assembled into a shell command here.
    """

    controlled_actions = frozenset({'tool.workspace.exec', REMOTE_TEST_ACTION})

    def __init__(self, backend, *, allowed_tools: frozenset[str] | set[str] | None = None,
                 service_executor=None, log_reader=None, browser_backend=None,
                 browser_enabled: bool = False, web_agent_executor=None,
                 plugin_executor=None,
                 artifact_receiver=None, artifact_exporter=None,
                 capability_prepare=None,
                 workflow_test_executor=None,
                 allowed_service_actions: frozenset[str] | set[str] = frozenset(),
                 workspace_id: str | None = None, workspace_backends: Mapping[str, Any] | None = None,
                 allowed_postcheck_actions: frozenset[str] | set[str] | None = None):
        self.backend = backend
        self.workspace_backends = dict(workspace_backends or {})
        if any(not isinstance(resource_id, str) or not resource_id or candidate is None
                for resource_id, candidate in self.workspace_backends.items()):
            raise ValueError("invalid workspace binding")
        if workspace_id is not None:
            if not isinstance(workspace_id, str) or not workspace_id or backend is None or workspace_id in self.workspace_backends:
                raise ValueError("invalid workspace binding")
            self.workspace_backends[workspace_id] = backend
        self.web_agent_executor = web_agent_executor
        self.plugin_executor = plugin_executor
        self.artifact_receiver = artifact_receiver
        self.artifact_exporter = artifact_exporter
        self.capability_prepare = capability_prepare
        self.workflow_test_executor = workflow_test_executor
        self.browser_backend = browser_backend
        self.browser_enabled = bool(browser_enabled)
        self.allowed_tools = frozenset(NODE_TOOLS if allowed_tools is None else allowed_tools)
        self.service_executor = service_executor
        self.allowed_service_actions = frozenset(allowed_service_actions) & SERVICE_NODE_ACTIONS
        self.log_reader = log_reader
        self.allowed_postcheck_actions = frozenset(
            POSTCHECK_ACTIONS if allowed_postcheck_actions is None
            else allowed_postcheck_actions
        )

    @staticmethod
    def _bound_receipt(wire: dict[str, Any], field: str, *, nested_truncated=False) -> dict[str, Any]:
        """Fit display data before journaling, using the Hub's JSON encoding.

        Only a text prefix or complete directory entries may be omitted. Keep
        command identity, execution state, error and exit code unchanged.
        """
        def fits():
            return len(json.dumps(wire, sort_keys=True, separators=(',', ':'),
                                  ensure_ascii=True, allow_nan=False).encode('utf-8')) <= MAX_COMMAND_RESULT_BYTES

        if fits():
            return wire
        payload = wire['result']
        original = payload[field]
        (payload if nested_truncated else wire)['truncated'] = True
        payload[field] = original[:0]
        if not fits():
            raise ValueError('receipt_metadata_too_large')
        low, high = 0, len(original)
        while low < high:
            middle = (low + high + 1) // 2
            payload[field] = original[:middle]
            if fits():
                low = middle
            else:
                high = middle - 1
        payload[field] = original[:low]
        return wire

    @staticmethod
    def _wire(command_id: str, receipt: ToolReceipt) -> dict[str, Any]:
        wire = {
            "state": receipt.state if receipt.state in {"succeeded", "failed", "unknown"} else "failed",
            "result": dict(receipt.result or {}),
            "error_code": receipt.error_code,
            "truncated": bool(receipt.truncated),
            "command_id": command_id,
        }
        for field in ('output', 'content', 'entries'):
            if isinstance(wire['result'].get(field), (str, list)):
                return NodeToolExecutor._bound_receipt(wire, field)
        return wire

    def execute_controlled(self, command: Mapping[str, Any], *, should_cancel,
                           fixed_test_claim=None):
        return self(command, should_cancel=should_cancel, fixed_test_claim=fixed_test_claim)

    @staticmethod
    def _dag_test_candidate(command: Mapping[str, Any], arguments: object) -> bool:
        """Route schema-2/unknown DAG markers to its validating consumer.

        A run-id-less fixed-test command is only valid under schema 2. Treat it
        as a candidate even when malformed so it cannot reach the v1 parser.
        """
        if command.get("action") != REMOTE_TEST_ACTION:
            return False
        if command.get("run_id") is None:
            return True
        if not isinstance(arguments, Mapping):
            return False
        return (
            "protocol" in arguments
            or ("schema_version" in arguments and (
                type(arguments["schema_version"]) is not int or arguments["schema_version"] != 1
            ))
            or "context_digest" in arguments
            or "qualification_digest" in arguments
        )

    def __call__(self, command: Mapping[str, Any], *, should_cancel=None,
                 fixed_test_claim=None) -> dict[str, Any]:
        if not isinstance(command, Mapping):
            return {"state": "failed", "result": {}, "error_code": "invalid_command"}
        command_id = command.get("command_id")
        action = command.get("action")
        if not isinstance(command_id, str) or not command_id or not isinstance(action, str):
            return {"state": "failed", "result": {}, "error_code": "invalid_command"}
        if should_cancel is not None and should_cancel():
            return {'state': 'failed', 'result': {}, 'error_code': 'cancelled', 'command_id': command_id}
        arguments = command.get("arguments")
        signed_command = command
        if action == REMOTE_TEST_ACTION and (not isinstance(arguments, Mapping) or CAPABILITY_ARGUMENT not in arguments):
            return {"state": "failed", "result": {}, "error_code": "capability_unavailable", "command_id": command_id}
        if isinstance(arguments, Mapping) and CAPABILITY_ARGUMENT in arguments:
            if self.capability_prepare is None:
                return {"state": "failed", "result": {}, "error_code": "capability_unavailable", "command_id": command_id}
            try:
                command = self.capability_prepare(command)
            except CapabilityError as exc:
                return {"state": "failed", "result": {}, "error_code": exc.code, "command_id": command_id}
        if action == REMOTE_TEST_ACTION:
            if self.workflow_test_executor is None:
                return {"state": "failed", "result": {}, "error_code": "capability_unavailable", "command_id": command_id}
            dag_candidate = self._dag_test_candidate(signed_command, arguments)
            if not dag_candidate and not self.workflow_test_executor.available:
                return {"state": "failed", "result": {}, "error_code": "capability_unavailable", "command_id": command_id}
            try:
                execute_kwargs = ({'should_cancel': should_cancel} if should_cancel is not None else {})
                if dag_candidate and fixed_test_claim is not None:
                    execute_kwargs['fixed_test_claim'] = fixed_test_claim
                result = self.workflow_test_executor.execute(signed_command, **execute_kwargs)
                if dag_candidate:
                    # Check the result independently against the original
                    # signed request, including the complete command digest.
                    if not isinstance(result, Mapping) or result.get("protocol") not in {"dag-fixed-test", "dag-fixed-test-stopped"}:
                        return {"state": "failed", "result": {},
                            "error_code": "dag_fixed_test_execution_unavailable", "command_id": command_id}
                    try:
                        payload = dict(signed_command["arguments"])
                        payload.pop(CAPABILITY_ARGUMENT)
                        request = parse_dag_fixed_test_request(canonical_json(payload))
                        checked = parse_dag_fixed_test_outcome(canonical_json(dict(result)), request=request)
                        if (checked.terminal_proof.command_digest, checked.terminal_proof.args_hash) != (
                                hashlib.sha256(canonical_command_bytes(signed_command)).hexdigest(),
                                signed_command["args_hash"]):
                            raise RemoteTestError("dag_fixed_test_result_command_conflict", uncertain=True)
                        result = checked.payload()
                    except (WorkflowValidationError, TypeError, ValueError, KeyError) as exc:
                        raise RemoteTestError("invalid_dag_fixed_test_result", uncertain=True) from exc
                return {"state": "succeeded", "result": result, "command_id": command_id}
            except RemoteTestError as exc:
                return {"state": "unknown" if exc.uncertain else "failed", "result": {},
                    "error_code": exc.code, "command_id": command_id}
        if action.startswith('plugin.'):
            if self.plugin_executor is None:
                return {'state': 'failed', 'result': {}, 'error_code': 'plugin_not_installed', 'command_id': command_id}
            return self.plugin_executor.execute(command)
        if action == RECEIVE_ACTION:
            if self.artifact_receiver is None or not self.artifact_receiver.available:
                return {"state": "failed", "result": {}, "error_code": "capability_unavailable", "command_id": command_id}
            try:
                result = self.artifact_receiver.receive(command)
                return {"state": "succeeded", "result": result, "command_id": command_id}
            except ArtifactReceiveError as exc:
                return {"state": "unknown" if exc.uncertain else "failed", "result": {},
                    "error_code": exc.code, "command_id": command_id}
        if action == EXPORT_ACTION:
            if self.artifact_exporter is None or not self.artifact_exporter.available:
                return {"state": "failed", "result": {}, "error_code": "capability_unavailable", "command_id": command_id}
            try:
                result = self.artifact_exporter.export(command)
                return {"state": "succeeded", "result": result, "command_id": command_id}
            except ArtifactExportError as exc:
                return {"state": "unknown" if exc.uncertain else "failed", "result": {},
                    "error_code": exc.code, "command_id": command_id,
                    "deferred": self.artifact_exporter.deferred(command_id)}
        if action in POSTCHECK_ACTIONS and action not in self.allowed_postcheck_actions:
            return {"state": "failed", "result": {},
                    "error_code": "capability_unavailable", "command_id": command_id}
        if action == POSTCHECK_ACTION:
            arguments = command.get("arguments")
            if not isinstance(arguments, Mapping) or set(arguments) != {"path"} or not isinstance(arguments.get("path"), str):
                return {"state": "failed", "result": {}, "error_code": "invalid_arguments", "command_id": command_id}
            resource_id = command.get("resource_id")
            backend = self.workspace_backends.get(resource_id) if isinstance(resource_id, str) else None
            if backend is None:
                return {"state": "failed", "result": {}, "error_code": "workspace_unavailable", "command_id": command_id}
            try:
                receipt = backend.digest(arguments["path"])
            except Exception:
                raise
            if not isinstance(receipt, ToolReceipt):
                return {"state": "failed", "result": {}, "error_code": "invalid_backend_receipt", "command_id": command_id}
            return self._wire(command_id, receipt)

        if action in SERVICE_COMMAND_ACTIONS and (
                action not in self.allowed_service_actions or self.service_executor is None):
            return {"state": "failed", "result": {},
                    "error_code": "capability_unavailable", "command_id": command_id}
        if action == SERVICE_POSTCHECK_ACTION or action in SERVICE_COMMAND_ACTIONS:
            arguments = command.get("arguments")
            required = {"adapter", "target_alias", "service_version", "action"}
            expected_action = "restart" if action == "service.restart" else "inspect"
            if (self.service_executor is None or not isinstance(arguments, Mapping)
                    or set(arguments) != required or arguments.get("action") != expected_action
                    or command.get("resource_id") is None
                    or (action == "service.restart" and not command.get("grant_id"))):
                return {"state": "failed", "result": {}, "error_code": "invalid_arguments", "command_id": command_id}
            try:
                version = int(arguments.get("service_version"))
            except (TypeError, ValueError):
                return {"state": "failed", "result": {}, "error_code": "invalid_arguments", "command_id": command_id}
            if version < 1:
                return {"state": "failed", "result": {}, "error_code": "invalid_arguments", "command_id": command_id}
            try:
                result = self.service_executor(command)
            except Exception:
                raise
            if not isinstance(result, Mapping):
                return {"state": "failed", "result": {}, "error_code": "invalid_backend_receipt", "command_id": command_id}
            state = result.get("state")
            if state in {"healthy", "unhealthy", "degraded", "unsupported"}:
                wire_state = "succeeded"
            elif state == "succeeded":
                wire_state = "succeeded"
            else:
                wire_state = "failed"
            safe = {key: result[key] for key in ("state", "returncode", "duration_s")
                    if key in result and isinstance(result[key], (str, int, float, bool))}
            if isinstance(result.get("error_code"), str):
                safe["error_code"] = result["error_code"][:80]
            return {"state": wire_state,
                    "result": safe, "error_code": result.get("error_code"),
                    "command_id": command_id}
        if action == SERVICE_LOG_ACTION and (
                action not in self.allowed_service_actions or self.log_reader is None):
            return {"state": "failed", "result": {},
                    "error_code": "capability_unavailable", "command_id": command_id}
        if action in {SERVICE_LOGS_POSTCHECK_ACTION, SERVICE_LOG_ACTION}:
            arguments = command.get("arguments")
            required = {"adapter", "target_alias", "service_version", "action", "window_s", "max_bytes"}
            if (self.log_reader is None or not isinstance(arguments, Mapping)
                    or set(arguments) != required or arguments.get("action") != "logs"
                    or command.get("resource_id") is None):
                return {"state": "failed", "result": {}, "error_code": "invalid_arguments", "command_id": command_id}
            try:
                version = int(arguments.get("service_version"))
                window_s = float(arguments.get("window_s"))
                max_bytes = int(arguments.get("max_bytes"))
            except (TypeError, ValueError):
                return {"state": "failed", "result": {}, "error_code": "invalid_arguments", "command_id": command_id}
            if version < 1 or not (0 < window_s <= 3600) or not (0 < max_bytes <= 64 * 1024):
                return {"state": "failed", "result": {}, "error_code": "invalid_arguments", "command_id": command_id}
            try:
                raw = self.log_reader(command)
                if isinstance(raw, Mapping):
                    text, truncated, observed_at = raw.get("text", ""), bool(raw.get("truncated", False)), raw.get("observed_at")
                else:
                    text, truncated, observed_at = raw, False, None
                if isinstance(text, bytes):
                    text = text.decode("utf-8", errors="replace")
                if not isinstance(text, str):
                    return {"state": "failed", "result": {}, "error_code": "invalid_log_result", "command_id": command_id}
                from fleet_core.session.redact import Redactor
                sanitized, report = Redactor(passthrough=False).redact_event({"payload": {"text": text}})
                safe_text = str(((sanitized.get("payload") or {}).get("text")) or "")
                encoded = safe_text.encode("utf-8", errors="replace")
                if len(encoded) > max_bytes:
                    safe_text = encoded[:max_bytes].decode("utf-8", errors="ignore")
                    truncated = True
                safe = {"text": safe_text, "truncated": bool(truncated),
                        "redaction": {"replaced": int(report.replaced),
                                      "categories": list(report.categories)[:32],
                                      "uncertain": bool(report.uncertain)}}
                if isinstance(observed_at, (int, float)):
                    safe["observed_at"] = float(observed_at)
                return self._bound_receipt({"state": "succeeded", "result": safe,
                        "command_id": command_id}, 'text', nested_truncated=True)
            except ServiceLogReaderError as exc:
                return {"state": "failed", "result": {}, "error_code": exc.code, "command_id": command_id}
        if not action.startswith("tool."):
            return {"state": "failed", "result": {}, "error_code": "unknown_tool", "command_id": command_id}
        tool = action[5:]
        if tool in WEB_AGENT_TOOLS:
            if tool not in self.allowed_tools or self.web_agent_executor is None:
                return {"state": "failed", "result": {}, "error_code": "capability_unavailable", "command_id": command_id}
            try:
                result = self.web_agent_executor.execute(tool, command.get("arguments"), resource_id=command.get("resource_id"))
                return {"state": "succeeded", "result": result, "command_id": command_id}
            except MuseBridgeError as exc:
                return {"state": "failed", "result": {}, "error_code": exc.code, "command_id": command_id}
        if tool in BROWSER_TOOLS:
            if not self.browser_enabled:
                return {"state": "failed", "result": {}, "error_code": "browser_disabled", "command_id": command_id}
            if self.browser_backend is None or not getattr(self.browser_backend, "available", True):
                return {"state": "failed", "result": {}, "error_code": "backend_unavailable", "command_id": command_id}
            if tool not in self.allowed_tools:
                return {"state": "failed", "result": {}, "error_code": "capability_unavailable", "command_id": command_id}
            arguments = command.get("arguments")
            run_id = command.get("run_id")
            if not isinstance(run_id, str) or not run_id:
                return {"state": "failed", "result": {}, "error_code": "invalid_arguments", "command_id": command_id}
            if not isinstance(arguments, Mapping):
                return {"state": "failed", "result": {}, "error_code": "invalid_arguments", "command_id": command_id}
            bounded = dict(arguments)
            approval_options = {}
            if tool == "browser.submit":
                approval_options["approval_id"] = bounded.pop("approval_id", None)
            try:
                receipt = self.browser_backend.execute(
                    tool, bounded, run_id=run_id, **approval_options,
                )
            except BrowserExecutionError:
                raise
            except BrowserBackendError as exc:
                return {"state": "failed", "result": {},
                        "error_code": exc.code, "command_id": command_id}
            if not isinstance(receipt, Mapping):
                return {"state": "failed", "result": {}, "error_code": "invalid_backend_receipt", "command_id": command_id}
            return {"state": "succeeded", "result": dict(receipt), "command_id": command_id}
        if tool not in self.allowed_tools:
            return {"state": "failed", "result": {}, "error_code": "unknown_tool", "command_id": command_id}
        arguments = command.get("arguments")
        if not isinstance(arguments, Mapping):
            return {"state": "failed", "result": {}, "error_code": "invalid_arguments", "command_id": command_id}
        resource_id = command.get("resource_id")
        backend = self.workspace_backends.get(resource_id) if isinstance(resource_id, str) else None
        if backend is None:
            return {"state": "failed", "result": {}, "error_code": "workspace_unavailable", "command_id": command_id}
        try:
            if tool == "workspace.list":
                if set(arguments) - {"path"} or not isinstance(arguments.get("path", ""), str):
                    return {"state": "failed", "result": {}, "error_code": "invalid_arguments", "command_id": command_id}
                receipt = backend.list(arguments.get("path", ""))
            elif tool == "workspace.read":
                if set(arguments) - {"path"} or not isinstance(arguments.get("path"), str):
                    return {"state": "failed", "result": {}, "error_code": "invalid_arguments", "command_id": command_id}
                receipt = backend.read(arguments.get("path"))
            elif tool == "workspace.write":
                if set(arguments) - {"path", "content"} or not isinstance(arguments.get("path"), str) or not isinstance(arguments.get("content"), str):
                    return {"state": "failed", "result": {}, "error_code": "invalid_arguments", "command_id": command_id}
                if len(arguments["content"].encode("utf-8")) > 64 * 1024:
                    return {"state": "failed", "result": {}, "error_code": "content_too_large", "command_id": command_id}
                receipt = backend.write(arguments["path"], arguments["content"].encode("utf-8"))
            elif tool == "workspace.exec":
                if set(arguments) - {"argv", "timeout_s"} or not isinstance(arguments.get("argv"), list):
                    return {"state": "failed", "result": {}, "error_code": "invalid_arguments", "command_id": command_id}
                receipt = backend.execute(command_id, arguments["argv"], timeout_s=arguments.get("timeout_s", 30),
                    **({'should_cancel': should_cancel} if should_cancel is not None else {}))
            else:
                return {"state": "failed", "result": {}, "error_code": "unknown_tool", "command_id": command_id}
            if not isinstance(receipt, ToolReceipt):
                return {"state": "failed", "result": {}, "error_code": "invalid_backend_receipt", "command_id": command_id}
            return self._wire(command_id, receipt)
        except Exception:
            # An executor/backend interruption does not prove that no side
            # effect occurred.  Let NodeClient journal it as ``unknown`` so a
            # later reconcile step, rather than an automatic retry, decides.
            raise


    def execute_claimed(self, command: Mapping[str, Any], *, claim,
                        should_cancel=None) -> dict[str, Any]:
        """Execute a schema-2 command only with its opaque journal claim."""
        return self(command, should_cancel=should_cancel, fixed_test_claim=claim)


__all__ = [
    "BROWSER_TOOLS", "BROWSER_SESSION_CAPABILITY", "NODE_TOOLS", "POSTCHECK_ACTION", "SERVICE_POSTCHECK_ACTION",
    "SERVICE_LOGS_POSTCHECK_ACTION", "POSTCHECK_ACTIONS", "NodeToolExecutor",
]
