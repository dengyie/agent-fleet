"""Strict, standalone codec and stdio transport for Codex app-server.

The app-server stdio wire is newline-delimited JSON and omits the JSON-RPC
``jsonrpc`` member. This module intentionally does not share ACP's validator.
Pass ``command_argv`` only from trusted node code; it is started without a
shell and is never returned in errors or logs.

This narrow client does not provide interactive approvals, credential refresh,
attestation or dynamic tools. Known approval requests receive only the fixed
0.160.0 cancellation/zero-grant response. Those responses do not prove that a
turn, tool, child process or native writer has stopped.
"""
from __future__ import annotations

import json
import math
import os
import queue
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from fleet_core.process import local_process

MAX_FRAME_BYTES = 1 << 20
MAX_INFLIGHT = 128
# Keep individual writes small. A blocked write may have transferred bytes even
# before returning; ``attempted`` records that uncertainty separately below.
MAX_WRITE_CHUNK = 4096
CLIENT_REQUEST_METHODS = frozenset({
    "initialize", "account/read", "thread/start", "thread/resume", "turn/start",
    "turn/steer", "turn/interrupt",
})
CLIENT_NOTIFICATION_METHODS = frozenset({"initialized"})
_DEFAULT_CLIENT_INFO = {"name": "agent_fleet", "version": "0.1.0"}
_SERVER_REQUEST_ERROR = {"code": -32601, "message": "Method not found"}
_UNSUPPORTED_SERVER_REQUEST_ERROR = {"code": -32004, "message": "Client request unsupported"}
_SERVER_REQUEST_REJECTIONS = {
    "item/commandExecution/requestApproval": {"decision": "cancel"},
    "item/fileChange/requestApproval": {"decision": "cancel"},
    # The response is an explicit grant set, not a request overlay. An empty
    # profile grants nothing; do not echo requested or inherited permissions.
    "item/permissions/requestApproval": {"permissions": {}, "scope": "turn"},
    "execCommandApproval": {"decision": "abort"},
    "applyPatchApproval": {"decision": "abort"},
    "mcpServer/elicitation/request": {"action": "cancel", "content": None},
}
_UNSUPPORTED_SERVER_REQUEST_METHODS = frozenset({
    "item/tool/requestUserInput", "item/tool/call", "account/chatgptAuthTokens/refresh",
    "attestation/generate", "currentTime/read",
})


# Direction guard only; this does not expand CLIENT_REQUEST_METHODS. Frozen
# from codex-cli 0.160.0 generate-json-schema --experimental, by extracting
# oneOf[].properties.method.enum from ClientRequest / ClientNotification.
# Source SHA-256 respectively:
# 4a6fc883c2e84c4721bfabd6756ca5bb6e99675a8938768d8bc9cc67ff984700
# 706cf248d75027c84a3c63348d0ed507182e8eba40069dd17541793de029145a
_CLIENT_ONLY_WIRE_METHODS = frozenset({
    "initialize",
    "server/diagnostics",
    "userVerification/status",
    "userVerification/enroll",
    "userVerification/delete",
    "userVerification/verify",
    "userVerification/cancel",
    "thread/start",
    "thread/resume",
    "thread/fork",
    "thread/archive",
    "thread/delete",
    "thread/unsubscribe",
    "thread/increment_elicitation",
    "thread/decrement_elicitation",
    "thread/name/set",
    "thread/goal/set",
    "thread/goal/get",
    "thread/goal/clear",
    "thread/queue/add",
    "thread/queue/list",
    "thread/queue/update",
    "thread/queue/delete",
    "thread/queue/reorder",
    "thread/queue/start",
    "thread/metadata/update",
    "thread/attachment/add",
    "thread/attachment/list",
    "thread/attachment/remove",
    "thread/section/move",
    "thread/settings/update",
    "thread/memoryMode/set",
    "memory/status",
    "memory/reset",
    "rollout/compress",
    "thread/unarchive",
    "thread/compact/start",
    "thread/shellCommand",
    "thread/approveGuardianDeniedAction",
    "thread/backgroundTerminals/clean",
    "thread/backgroundTerminals/list",
    "thread/backgroundTerminals/terminate",
    "thread/revert",
    "thread/list",
    "project/list",
    "project/read",
    "project/create",
    "project/import",
    "project/update",
    "project/move",
    "project/delete",
    "threadSection/list",
    "threadSection/create",
    "threadSection/update",
    "threadSection/delete",
    "thread/search",
    "thread/searchOccurrences",
    "thread/loaded/list",
    "thread/read",
    "thread/turns/list",
    "thread/items/list",
    "thread/inject_items",
    "skills/list",
    "skills/extraRoots/set",
    "hooks/list",
    "marketplace/add",
    "marketplace/remove",
    "marketplace/upgrade",
    "plugin/list",
    "plugin/search",
    "plugin/installed",
    "plugin/reconcile",
    "plugin/read",
    "plugin/skill/read",
    "plugin/share/save",
    "plugin/share/updateTargets",
    "plugin/share/list",
    "plugin/share/checkout",
    "plugin/share/delete",
    "app/read",
    "app/list",
    "app/installed",
    "fs/readFile",
    "fs/writeFile",
    "fs/createDirectory",
    "fs/getMetadata",
    "fs/readDirectory",
    "fs/remove",
    "fs/copy",
    "fs/watch",
    "fs/unwatch",
    "skills/config/write",
    "plugin/install",
    "plugin/uninstall",
    "turn/start",
    "turn/settings/update",
    "turn/steer",
    "turn/interrupt",
    "thread/realtime/start",
    "thread/realtime/appendAudio",
    "thread/realtime/appendText",
    "thread/realtime/appendSpeech",
    "thread/realtime/stop",
    "thread/timeline/list",
    "thread/realtime/listVoices",
    "review/start",
    "model/list",
    "account/gatewayOAuth/read",
    "account/gatewayOAuth/login",
    "account/gatewayOAuth/cancel",
    "modelProvider/capabilities/read",
    "experimentalFeature/list",
    "permissionProfile/list",
    "experimentalFeature/enablement/set",
    "remoteControl/enable",
    "remoteControl/disable",
    "remoteControl/status/read",
    "remoteControl/pairing/start",
    "remoteControl/pairing/status",
    "remoteControl/client/list",
    "remoteControl/client/revoke",
    "collaborationMode/list",
    "mock/experimentalMethod",
    "environment/add",
    "environment/info",
    "environment/status",
    "mcpServer/oauth/login",
    "config/mcpServer/reload",
    "mcpServerStatus/list",
    "mcpServer/resource/read",
    "mcpServer/event/stream/start",
    "mcpServer/event/stream/stop",
    "mcpServer/tool/call",
    "windowsSandbox/setupStart",
    "windowsSandbox/readiness",
    "account/login/start",
    "account/bedrock/discover",
    "account/bedrock/setup",
    "account/login/cancel",
    "account/logout",
    "account/rateLimits/read",
    "account/rateLimitResetCredit/consume",
    "account/usage/read",
    "account/workspaceMessages/read",
    "account/sendAddCreditsNudgeEmail",
    "feedback/upload",
    "command/exec",
    "command/exec/write",
    "command/exec/terminate",
    "command/exec/resize",
    "process/spawn",
    "process/writeStdin",
    "process/kill",
    "process/resizePty",
    "config/read",
    "externalAgentConfig/detect",
    "externalAgentConfig/import",
    "externalAgentConfig/import/recordHistory",
    "externalAgentConfig/import/readHistories",
    "config/value/write",
    "config/batchWrite",
    "configRequirements/read",
    "account/read",
    "fuzzyFileSearch",
    "fuzzyFileSearch/sessionStart",
    "fuzzyFileSearch/sessionUpdate",
    "fuzzyFileSearch/sessionStop",
    "initialized",
})

class CodexAppServerError(RuntimeError):
    """Redacted protocol/transport error; never includes native IDs or text."""

    def __init__(self, code: str, *, phase: str = "protocol", bytes_written: int = 0):
        self.code = code
        self.phase = phase
        self.bytes_written = max(0, int(bytes_written))
        super().__init__(f"codex_app_server:{code}")


class _InvalidJson(ValueError):
    pass


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidJson("duplicate_key")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise _InvalidJson("non_finite_number")


def _reject_surrogates(value: Any) -> None:
    if isinstance(value, str):
        if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
            raise _InvalidJson("surrogate")
    elif isinstance(value, Mapping):
        for key, child in value.items():
            _reject_surrogates(key)
            _reject_surrogates(child)
    elif isinstance(value, list):
        for child in value:
            _reject_surrogates(child)
    elif isinstance(value, float) and not math.isfinite(value):
        raise _InvalidJson("non_finite_number")


def _text(value: Any, *, field_name: str, maximum: int = 4096) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise CodexAppServerError("invalid_params")
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        raise CodexAppServerError("invalid_params") from None
    return value


def steer_params(thread_id: str, expected_turn_id: str, text: str) -> dict[str, Any]:
    """Build the narrow app-server ``turn/steer`` shape with exact turn CAS."""
    return {
        "threadId": _text(thread_id, field_name="threadId"),
        "expectedTurnId": _text(expected_turn_id, field_name="expectedTurnId"),
        "input": [{"type": "text", "text": _text(text, field_name="text", maximum=MAX_FRAME_BYTES)}],
    }


def interrupt_params(thread_id: str, turn_id: str) -> dict[str, str]:
    """Build the exact app-server ``turn/interrupt`` parameter shape."""
    return {
        "threadId": _text(thread_id, field_name="threadId"),
        "turnId": _text(turn_id, field_name="turnId"),
    }


def _native_id(value: Any) -> str:
    value = _text(value, field_name="native_id")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise CodexAppServerError("invalid_params")
    return value


def _canonical_cwd(value: Any) -> str:
    value = _text(value, field_name="cwd")
    if (any(ord(char) < 32 or ord(char) == 127 for char in value) or
            not os.path.isabs(value) or os.path.normpath(value) != value or
            os.path.realpath(value) != value):
        raise CodexAppServerError("invalid_params")
    return value


def _model_token(value: Any) -> str:
    value = _text(value, field_name="model", maximum=256)
    # Model IDs may be provider-qualified (e.g. vendor/model). They are
    # bounded JSON values, never filesystem paths or shell fragments.
    if (any(not part or not part[0].isascii() or not part[0].isalnum()
            for part in value.split("/")) or ".." in value or
            any(not char.isascii() or not (char.isalnum() or char in "._:-/") for char in value)):
        raise CodexAppServerError("invalid_params")
    return value


def account_read_params() -> dict[str, bool]:
    """Observe current authentication without attempting credential refresh."""
    return {"refreshToken": False}


def thread_start_params(
    cwd: str, approval_policy: str, sandbox: str, *,
    model: str | None = None, model_provider: str | None = None,
) -> dict[str, Any]:
    """Build a node-private recipe, with no config or permission overrides."""
    if (not isinstance(approval_policy, str) or approval_policy not in {"untrusted", "on-request", "never"} or
            not isinstance(sandbox, str) or sandbox not in {"read-only", "workspace-write", "danger-full-access"}):
        raise CodexAppServerError("invalid_params")
    params: dict[str, Any] = {"cwd": _canonical_cwd(cwd), "approvalPolicy": approval_policy, "sandbox": sandbox}
    if model is not None:
        params["model"] = _model_token(model)
    if model_provider is not None:
        params["modelProvider"] = _model_token(model_provider)
    return params


def thread_resume_params(
    thread_id: str, cwd: str, approval_policy: str, sandbox: str, *,
    model: str | None = None, model_provider: str | None = None,
) -> dict[str, Any]:
    """Resume only the exact native ID; path/history can override that ID."""
    return {**thread_start_params(cwd, approval_policy, sandbox, model=model, model_provider=model_provider),
            "threadId": _native_id(thread_id), "excludeTurns": True}


def turn_start_params(thread_id: str, text: str) -> dict[str, Any]:
    """Start text on one exact thread, inheriting the already bound recipe."""
    return {"threadId": _native_id(thread_id),
            "input": [{"type": "text", "text": _text(text, field_name="text", maximum=MAX_FRAME_BYTES)}]}


def _validate_params(method: str, params: Mapping[str, Any]) -> None:
    if method == "initialize":
        if set(params) != {"clientInfo"} or not isinstance(params.get("clientInfo"), Mapping):
            raise CodexAppServerError("invalid_params")
        client_info = params["clientInfo"]
        if set(client_info) not in ({"name", "version"}, {"name", "version", "title"}):
            raise CodexAppServerError("invalid_params")
        _text(client_info.get("name"), field_name="clientInfo.name", maximum=128)
        _text(client_info.get("version"), field_name="clientInfo.version", maximum=128)
        if "title" in client_info and client_info["title"] is not None:
            _text(client_info["title"], field_name="clientInfo.title", maximum=128)
        return
    if method == "account/read":
        if set(params) != {"refreshToken"} or params["refreshToken"] is not False:
            raise CodexAppServerError("invalid_params")
        return
    if method in {"thread/start", "thread/resume"}:
        required = {"cwd", "approvalPolicy", "sandbox"}
        if method == "thread/resume":
            required |= {"threadId", "excludeTurns"}
        if not required <= set(params) or set(params) - required - {"model", "modelProvider"}:
            raise CodexAppServerError("invalid_params")
        if method == "thread/resume":
            _native_id(params["threadId"])
            if params["excludeTurns"] is not True:
                raise CodexAppServerError("invalid_params")
        thread_start_params(params["cwd"], params["approvalPolicy"], params["sandbox"])
        for key in {"model", "modelProvider"} & set(params):
            _model_token(params[key])
        return
    if method in {"turn/steer", "turn/start"}:
        required = {"threadId", "input"} | ({"expectedTurnId"} if method == "turn/steer" else set())
        if set(params) != required:
            raise CodexAppServerError("invalid_params")
        _native_id(params.get("threadId"))
        if method == "turn/steer":
            _text(params.get("expectedTurnId"), field_name="expectedTurnId")
        input_items = params.get("input")
        if (not isinstance(input_items, list) or len(input_items) != 1 or
                not isinstance(input_items[0], Mapping) or
                set(input_items[0]) != {"type", "text"} or
                input_items[0].get("type") != "text"):
            raise CodexAppServerError("invalid_params")
        _text(input_items[0].get("text"), field_name="text", maximum=MAX_FRAME_BYTES)
        return
    if method == "turn/interrupt":
        if set(params) != {"threadId", "turnId"}:
            raise CodexAppServerError("invalid_params")
        _text(params.get("threadId"), field_name="threadId")
        _text(params.get("turnId"), field_name="turnId")
        return
    raise CodexAppServerError("unsupported_method")


def _encode_object(row: Mapping[str, Any]) -> bytes:
    try:
        raw = (json.dumps(
            dict(row), ensure_ascii=False, allow_nan=False,
            separators=(",", ":"), sort_keys=True,
        ) + "\n").encode("utf-8", errors="strict")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError):
        raise CodexAppServerError("invalid_frame") from None
    if len(raw) > MAX_FRAME_BYTES:
        raise CodexAppServerError("frame_too_large")
    return raw


def encode_request(request_id: int, method: str, params: Mapping[str, Any]) -> bytes:
    """Encode one allowlisted client request as compact UTF-8 JSONL."""
    if type(request_id) is not int or request_id <= 0:
        raise CodexAppServerError("invalid_request_id")
    if not isinstance(method, str) or method not in CLIENT_REQUEST_METHODS or not isinstance(params, Mapping):
        raise CodexAppServerError("unsupported_method")
    _validate_params(method, params)
    return _encode_object({"id": request_id, "method": method, "params": params})


def encode_notification(method: str, params: Mapping[str, Any]) -> bytes:
    """Encode the sole client notification currently allowed: initialized."""
    if (not isinstance(method, str) or method not in CLIENT_NOTIFICATION_METHODS or
            not isinstance(params, Mapping) or params):
        raise CodexAppServerError("unsupported_method")
    return _encode_object({"method": method, "params": {}})


def decode_server_frame(frame: bytes) -> dict[str, Any]:
    """Decode exactly one bounded UTF-8 JSONL object with strict JSON rules."""
    if not isinstance(frame, bytes):
        raise CodexAppServerError("invalid_frame")
    if len(frame) > MAX_FRAME_BYTES:
        raise CodexAppServerError("frame_too_large")
    if (not frame.endswith(b"\n") or frame.count(b"\n") != 1 or
            b"\r" in frame or frame.startswith(b"\xef\xbb\xbf")):
        raise CodexAppServerError("invalid_frame")
    try:
        text = frame[:-1].decode("utf-8", errors="strict")
        value = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        _reject_surrogates(value)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise CodexAppServerError("invalid_frame") from None
    if not isinstance(value, dict):
        raise CodexAppServerError("invalid_frame")
    return value


@dataclass(frozen=True, repr=False)
class CodexAuthModeObservation:
    """Sanitized auth mode only, never an account or workspace attestation."""

    auth_mode: str
    requires_openai_auth: bool


@dataclass(frozen=True, repr=False)
class CodexThreadBootstrap:
    """Node-private recipe binding; it grants no live input capability."""

    thread_id: str
    cwd: str
    model: str
    model_provider: str
    approval_policy: str
    sandbox: str
    thread_status: str
    can_accept_direct_input: bool | None


@dataclass(frozen=True, repr=False)
class CodexTurnBootstrap:
    """Node-private turn/start ACK, not terminal or writer-release proof."""

    thread_id: str
    turn_id: str
    status: str
    item_count: int
    items_view: str


def _response_string(value: Any, *, empty: bool = False, maximum: int = 4096) -> bool:
    return (isinstance(value, str) and (empty or bool(value)) and len(value) <= maximum and
            not any(0xD800 <= ord(char) <= 0xDFFF for char in value))


def _int64(value: Any) -> bool:
    return type(value) is int and -(1 << 63) <= value < (1 << 63)


def _auth_observation(result: Mapping[str, Any]) -> CodexAuthModeObservation:
    invalid = CodexAppServerError("unexpected_account_response", phase="unknown")
    if (not {"requiresOpenaiAuth"} <= set(result) or
            set(result) - {"requiresOpenaiAuth", "account", "workspaceRouting"} or
            type(result.get("requiresOpenaiAuth")) is not bool):
        raise invalid
    account = result.get("account")
    mode = "none"
    if account is not None:
        if not isinstance(account, dict):
            raise invalid
        mode = account.get("type")
        if mode == "apiKey":
            if set(account) != {"type"}:
                raise invalid
        elif mode == "chatgpt":
            plan_types = {"free", "go", "plus", "pro", "prolite", "promax", "team", "self_serve_business_prolite",
                          "self_serve_business_usage_based", "business", "ent26", "enterprise_cbp_automation",
                          "enterprise_cbp_usage_based", "enterprise", "edu", "edu_plus", "edu_pro", "unknown"}
            if (set(account) != {"type", "email", "planType"} or
                    account["email"] is not None and not _response_string(account["email"], empty=True) or
                    not isinstance(account["planType"], str) or account["planType"] not in plan_types):
                raise invalid
        elif mode == "amazonBedrock":
            if (set(account) - {"type", "usesCodexManagedCredentials"} or
                    "usesCodexManagedCredentials" in account and type(account["usesCodexManagedCredentials"]) is not bool):
                raise invalid
        else:
            raise invalid
    routing = result.get("workspaceRouting")
    if (routing is not None and
            (not isinstance(routing, dict) or
             set(routing) != {"accountRoutingOverride", "backendOrigin", "chatgptAccountId"} or
             not isinstance(routing.get("accountRoutingOverride"), str) or
             routing["accountRoutingOverride"] not in {"NO_CONSTRAINT", "us", "us_cr"} or
             not all(_response_string(routing.get(key), empty=True) for key in ("backendOrigin", "chatgptAccountId")))):
            raise invalid
    return CodexAuthModeObservation(mode, result["requiresOpenaiAuth"])


def _source_shape(value: Any) -> bool:
    if isinstance(value, str):
        return value in {"cli", "vscode", "exec", "appServer", "unknown"}
    if not isinstance(value, dict) or len(value) != 1:
        return False
    if "custom" in value:
        return _response_string(value["custom"], empty=True)
    sub = value.get("subAgent")
    if isinstance(sub, str):
        return sub in {"review", "compact", "memory_consolidation"}
    if not isinstance(sub, dict) or len(sub) != 1:
        return False
    if "other" in sub:
        return _response_string(sub["other"], empty=True)
    spawn = sub.get("thread_spawn")
    if (not isinstance(spawn, dict) or not {"depth", "parent_thread_id"} <= set(spawn) or
            set(spawn) - {"depth", "parent_thread_id", "agent_nickname", "agent_path", "agent_role"} or
            type(spawn["depth"]) is not int or not -(1 << 31) <= spawn["depth"] < (1 << 31) or
            not _response_string(spawn["parent_thread_id"])):
        return False
    return all(value is None or _response_string(value, empty=True)
               for key, value in spawn.items() if key in {"agent_nickname", "agent_path", "agent_role"})


def _thread_bootstrap(result: Mapping[str, Any], params: Mapping[str, Any]) -> CodexThreadBootstrap:
    invalid = CodexAppServerError("unexpected_thread_response", phase="unknown")
    required = {"approvalPolicy", "approvalsReviewer", "cwd", "model", "modelProvider", "sandbox", "thread"}
    if (not required <= set(result) or result.get("cwd") != params["cwd"] or
            result.get("approvalPolicy") != params["approvalPolicy"] or
            not isinstance(result.get("approvalsReviewer"), str) or
            result["approvalsReviewer"] not in {"user", "auto_review", "guardian_subagent"}):
        raise invalid
    try:
        model = _model_token(result.get("model"))
        provider = _model_token(result.get("modelProvider"))
    except CodexAppServerError:
        raise invalid from None
    if ("model" in params and model != params["model"] or
            "modelProvider" in params and provider != params["modelProvider"]):
        raise invalid
    sandbox = result.get("sandbox")
    kind = {"read-only": "readOnly", "workspace-write": "workspaceWrite", "danger-full-access": "dangerFullAccess"}[params["sandbox"]]
    allowed = {"type"}
    if kind == "readOnly":
        allowed |= {"networkAccess"}
    elif kind == "workspaceWrite":
        allowed |= {"writableRoots", "networkAccess", "excludeTmpdirEnvVar", "excludeSlashTmp"}
    if not isinstance(sandbox, dict) or sandbox.get("type") != kind or set(sandbox) - allowed:
        raise invalid
    for key in {"networkAccess", "excludeTmpdirEnvVar", "excludeSlashTmp"} & set(sandbox):
        if type(sandbox[key]) is not bool or key == "networkAccess" and sandbox[key]:
            raise invalid
    # Workspace mode includes its cwd implicitly. Additional writable roots or
    # network access were never requested by this narrow recipe.
    if sandbox.get("writableRoots", []) not in ([], [params["cwd"]]):
        raise invalid
    if result.get("runtimeWorkspaceRoots", []) not in ([], [params["cwd"]]):
        raise invalid
    thread = result.get("thread")
    thread_required = {"cliVersion", "createdAt", "cwd", "ephemeral", "id", "modelProvider", "preview", "projectId",
                       "sessionId", "source", "status", "turns", "updatedAt"}
    if (not isinstance(thread, dict) or not thread_required <= set(thread) or
            thread.get("cwd") != params["cwd"] or thread.get("modelProvider") != provider or
            not _response_string(thread.get("cliVersion")) or not _int64(thread.get("createdAt")) or
            not _int64(thread.get("updatedAt")) or type(thread.get("ephemeral")) is not bool or
            not _response_string(thread.get("preview"), empty=True, maximum=MAX_FRAME_BYTES) or
            not _response_string(thread.get("sessionId")) or
            thread.get("projectId") is not None and not _response_string(thread["projectId"], empty=True) or
            not _source_shape(thread.get("source")) or thread.get("turns") != []):
        raise invalid
    try:
        thread_id = _native_id(thread.get("id"))
    except CodexAppServerError:
        raise invalid from None
    if "threadId" in params and thread_id != params["threadId"]:
        raise invalid
    if "model" in thread and thread["model"] is not None and thread["model"] != model:
        raise invalid
    direct = thread.get("canAcceptDirectInput")
    if direct is not None and type(direct) is not bool:
        raise invalid
    status = thread.get("status")
    if not isinstance(status, dict) or not isinstance(status.get("type"), str):
        raise invalid
    status_type = status["type"]
    if status_type in {"notLoaded", "idle", "systemError"}:
        if set(status) != {"type"}:
            raise invalid
    elif status_type == "active":
        if (set(status) != {"type", "activeFlags"} or not isinstance(status["activeFlags"], list) or
                any(not isinstance(flag, str) or flag not in {"waitingOnApproval", "waitingOnUserInput"}
                    for flag in status["activeFlags"])):
            raise invalid
    else:
        raise invalid
    return CodexThreadBootstrap(thread_id, params["cwd"], model, provider, params["approvalPolicy"],
                                params["sandbox"], status_type, direct)


def _turn_bootstrap(result: Mapping[str, Any], thread_id: str) -> CodexTurnBootstrap:
    invalid = CodexAppServerError("unexpected_turn_response", phase="unknown")
    if set(result) != {"turn"} or not isinstance(result.get("turn"), dict):
        raise invalid
    turn = result["turn"]
    if (not {"id", "items", "status"} <= set(turn) or
            set(turn) - {"id", "items", "status", "itemsView", "startedAt", "completedAt", "durationMs", "error"} or
            not isinstance(turn.get("status"), str) or turn["status"] not in {"inProgress", "completed", "interrupted", "failed"} or
            not isinstance(turn.get("items"), list) or
            any(not isinstance(item, dict) or not _response_string(item.get("id")) or
                not _response_string(item.get("type")) for item in turn["items"]) or
            not isinstance(turn.get("itemsView", "full"), str) or
            turn.get("itemsView", "full") not in {"full", "notLoaded", "summary"}):
        raise invalid
    try:
        turn_id = _native_id(turn.get("id"))
    except CodexAppServerError:
        raise invalid from None
    if any(turn.get(key) is not None and not _int64(turn[key]) for key in ("startedAt", "completedAt", "durationMs")):
        raise invalid
    error = turn.get("error")
    if error is not None and (not isinstance(error, dict) or not _response_string(error.get("message"), empty=True)):
        raise invalid
    return CodexTurnBootstrap(thread_id, turn_id, turn["status"], len(turn["items"]), turn.get("itemsView", "full"))


@dataclass(repr=False)
class _Write:
    frame: bytes
    done: threading.Event = field(default_factory=threading.Event)
    error: CodexAppServerError | None = None
    bytes_written: int = 0
    attempted: bool = False


@dataclass(repr=False)
class _Pending:
    write: _Write
    done: threading.Event = field(default_factory=threading.Event)
    response: dict[str, Any] | None = None
    error: CodexAppServerError | None = None


class CodexAppServerTransport:
    """Bounded private transport for fixed bootstrap and exact-turn commands.

    The process is spawned with ``shell=False`` and only private stdio pipes.
    ``command_argv`` is trusted startup configuration, never request content.
    ``interrupt`` returns the native RPC result only; an empty ACK is not proof
    that a turn completed or that a writer may be released.
    """

    def __init__(
        self,
        command_argv: Sequence[str],
        *,
        client_info: Mapping[str, Any] | None = None,
        request_timeout: float = 5.0,
        write_timeout: float = 2.0,
        close_timeout: float = 1.0,
        notification_sink: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        if (isinstance(command_argv, (str, bytes)) or not isinstance(command_argv, Sequence) or
                not command_argv or len(command_argv) > 128 or
                any(not isinstance(arg, str) or not arg or "\x00" in arg for arg in command_argv)):
            raise CodexAppServerError("invalid_command")
        self._command_argv = tuple(command_argv)
        if client_info is not None and not isinstance(client_info, Mapping):
            raise CodexAppServerError("invalid_params")
        self._client_info = dict(_DEFAULT_CLIENT_INFO if client_info is None else client_info)
        _validate_params("initialize", {"clientInfo": self._client_info})
        self._request_timeout = self._bounded_timeout(request_timeout)
        self._write_timeout = self._bounded_timeout(write_timeout)
        self._close_timeout = self._bounded_timeout(close_timeout)
        self._lock = threading.Lock()
        self._pending: dict[int, _Pending] = {}
        self._last_request_id = 0
        self._outgoing: queue.Queue[_Write] = queue.Queue(maxsize=MAX_INFLIGHT)
        self._stopped = threading.Event()
        self._process: subprocess.Popen[bytes] | None = None
        self._stdin: Any = None
        self._stdout: Any = None
        self._owned_ops: Any = None
        self._owned_handle: Any = None
        self._owned_lease: Any = None
        self._writer: threading.Thread | None = None
        self._reader: threading.Thread | None = None
        self._active_write: _Write | None = None
        self._started = False
        self._initialized = False
        self._initialized_sent = False
        self._closed = False
        self._failure: CodexAppServerError | None = None
        if notification_sink is not None and not callable(notification_sink):
            raise CodexAppServerError("invalid_notification_sink")
        self._notification_sink = notification_sink
        self._notifications: queue.Queue[tuple[str, dict[str, Any], int]] = queue.Queue(maxsize=MAX_INFLIGHT)
        self._notification_bytes = 0
        self._notification_lock = threading.Lock()
        self._notifier: threading.Thread | None = None

    @property
    def ready(self) -> bool:
        with self._lock:
            return self._initialized and not self._closed and self._failure is None

    def set_notification_sink(self, sink: Callable[[str, Mapping[str, Any]], None]) -> None:
        """Install a private bounded observer before starting this transport.

        Delivery runs on a separate thread, never the reader. Observers must
        only enqueue bounded local evidence; they must not perform RPC waits.
        A blocked/failed observer cannot grow storage or silently drop proof.
        """
        with self._lock:
            if not callable(sink) or self._started or self._notification_sink is not None:
                raise CodexAppServerError("invalid_notification_sink")
            self._notification_sink = sink

    @staticmethod
    def _bounded_timeout(value: float) -> float:
        if (isinstance(value, bool) or not isinstance(value, (int, float)) or
                value < 0.01 or value > 60 or not math.isfinite(value)):
            raise CodexAppServerError("invalid_timeout")
        return float(value)

    def start(self) -> None:
        """Start the stdio child and complete initialize/initialized once."""
        with self._lock:
            if self._started or self._closed:
                raise CodexAppServerError("already_started")
            self._started = True
        try:
            self._process = local_process.popen(
                self._command_argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, bufsize=0, close_fds=True, shell=False,
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            self._fail(CodexAppServerError("spawn_failed", phase="spawn"))
            raise CodexAppServerError("spawn_failed", phase="spawn") from None
        self._start_process(self._process, phase="spawn")

    def start_owned(self, owner_ops: Any, handle: Any) -> None:
        """Attach once to an exact GroupOps RPC lease; never spawn or pump it."""
        from tools.supervisor.group_ops import GroupError, GroupOps

        with self._lock:
            if self._started or self._closed:
                raise CodexAppServerError("already_started")
            self._started = True
        try:
            if not isinstance(owner_ops, GroupOps):
                raise CodexAppServerError("invalid_owned_process", phase="spawn")
            lease = GroupOps.claim_rpc(owner_ops, handle)
            process = lease.process
            if process.stdin is None or process.stdout is None:
                raise CodexAppServerError("invalid_owned_process", phase="spawn")
            self._owned_ops, self._owned_handle, self._owned_lease = owner_ops, handle, lease
            self._process = process
            self._stdin, self._stdout = lease.stdin, lease.stdout
            self._start_process(process, phase="spawn")
        except (CodexAppServerError, GroupError, AttributeError, OSError, TypeError, ValueError) as exc:
            if isinstance(exc, CodexAppServerError):
                error = exc
            else:
                error = CodexAppServerError("invalid_owned_process", phase="spawn")
            self._fail(error)
            self.close()
            raise error from None

    def _start_process(self, process: subprocess.Popen[bytes], *, phase: str) -> None:
        if process.stdin is None or process.stdout is None:
            self._fail(CodexAppServerError("stdio_unavailable", phase=phase))
            raise CodexAppServerError("stdio_unavailable", phase=phase)
        if self._owned_lease is None:
            self._stdin, self._stdout = process.stdin, process.stdout
        self._writer = threading.Thread(target=self._write_loop, name="codex-app-server-stdin", daemon=True)
        self._reader = threading.Thread(target=self._read_loop, name="codex-app-server-stdout", daemon=True)
        self._writer.start()
        self._reader.start()
        if self._notification_sink is not None:
            self._notifier = threading.Thread(target=self._notification_loop,
                name="codex-app-server-notifications", daemon=True)
            self._notifier.start()
        try:
            response = self._request("initialize", {"clientInfo": self._client_info}, internal=True)
            self._validate_initialize_response(response)
            frame = encode_notification("initialized", {})
            self._send_frame(frame, timeout=self._write_timeout)
            with self._lock:
                if self._failure is not None or self._closed:
                    raise self._closed_error_locked()
                if self._initialized_sent:
                    raise CodexAppServerError("duplicate_initialized")
                self._initialized_sent = True
                self._initialized = True
        except CodexAppServerError as exc:
            self._fail(CodexAppServerError(exc.code, phase=exc.phase, bytes_written=exc.bytes_written))
            self.close()
            raise CodexAppServerError(exc.code, phase=exc.phase, bytes_written=exc.bytes_written) from None

    @staticmethod
    def _validate_initialize_response(result: Mapping[str, Any]) -> None:
        required = {"codexHome", "platformFamily", "platformOs", "userAgent"}
        if set(result) != required:
            raise CodexAppServerError("invalid_initialize_response", phase="response")
        for key in required:
            value = result.get(key)
            if not isinstance(value, str) or not value or len(value) > 4096:
                raise CodexAppServerError("invalid_initialize_response", phase="response")
            try:
                value.encode("utf-8", errors="strict")
            except UnicodeEncodeError:
                raise CodexAppServerError("invalid_initialize_response", phase="response") from None

    def account_read(self, *, timeout: float | None = None) -> CodexAuthModeObservation:
        """Read sanitized auth mode; this is not an identity proof or login."""
        return self.begin_account_read(timeout=timeout)()

    def begin_account_read(self, *, timeout: float | None = None) -> Callable[[], CodexAuthModeObservation]:
        return self._bootstrap_waiter("account/read", account_read_params(), _auth_observation, timeout)

    def start_thread(
        self, cwd: str, approval_policy: str, sandbox: str, *,
        model: str | None = None, model_provider: str | None = None, timeout: float | None = None,
    ) -> CodexThreadBootstrap:
        return self.begin_start_thread(cwd, approval_policy, sandbox, model=model,
                                       model_provider=model_provider, timeout=timeout)()

    def begin_start_thread(
        self, cwd: str, approval_policy: str, sandbox: str, *,
        model: str | None = None, model_provider: str | None = None, timeout: float | None = None,
    ) -> Callable[[], CodexThreadBootstrap]:
        params = thread_start_params(cwd, approval_policy, sandbox, model=model, model_provider=model_provider)
        return self._bootstrap_waiter("thread/start", params, lambda result: _thread_bootstrap(result, params), timeout)

    def resume_thread(
        self, thread_id: str, cwd: str, approval_policy: str, sandbox: str, *,
        model: str | None = None, model_provider: str | None = None, timeout: float | None = None,
    ) -> CodexThreadBootstrap:
        return self.begin_resume_thread(thread_id, cwd, approval_policy, sandbox, model=model,
                                        model_provider=model_provider, timeout=timeout)()

    def begin_resume_thread(
        self, thread_id: str, cwd: str, approval_policy: str, sandbox: str, *,
        model: str | None = None, model_provider: str | None = None, timeout: float | None = None,
    ) -> Callable[[], CodexThreadBootstrap]:
        params = thread_resume_params(thread_id, cwd, approval_policy, sandbox, model=model, model_provider=model_provider)
        return self._bootstrap_waiter("thread/resume", params, lambda result: _thread_bootstrap(result, params), timeout)

    def start_turn(self, thread_id: str, text: str, *, timeout: float | None = None) -> CodexTurnBootstrap:
        """Return only one exact-thread ACK, with no terminal interpretation."""
        return self.begin_start_turn(thread_id, text, timeout=timeout)()

    def begin_start_turn(self, thread_id: str, text: str, *, timeout: float | None = None) -> Callable[[], CodexTurnBootstrap]:
        params = turn_start_params(thread_id, text)
        return self._bootstrap_waiter("turn/start", params, lambda result: _turn_bootstrap(result, params["threadId"]), timeout)

    def _bootstrap_waiter(self, method, params, parser, timeout):
        # Only the fixed wrappers above supply these private parsers. Raw
        # responses stay inside the owner; neither repr nor logging emits them.
        waiter = self._begin_request(method, params, timeout=timeout)
        lock = threading.Lock()
        retained: list[tuple[bool, Any]] = []
        def wait():
            with lock:
                if not retained:
                    try:
                        retained.append((True, parser(waiter())))
                    except CodexAppServerError as exc:
                        if exc.code.startswith("unexpected_"):
                            self._fail(exc)
                        retained.append((False, exc))
                successful, value = retained[0]
                if successful:
                    return value
                raise CodexAppServerError(value.code, phase=value.phase, bytes_written=value.bytes_written)
        return wait

    def steer(self, thread_id: str, expected_turn_id: str, text: str, *, timeout: float | None = None) -> dict[str, Any]:
        """Append text to one exact active turn and require its exact turnId ACK."""
        return self.begin_steer(thread_id, expected_turn_id, text, timeout=timeout)()

    def begin_steer(self, thread_id: str, expected_turn_id: str, text: str, *, timeout: float | None = None) -> Callable[[], dict[str, Any]]:
        """Complete the bounded write, then return a read-only RPC waiter."""
        waiter = self._begin_request("turn/steer", steer_params(thread_id, expected_turn_id, text), timeout=timeout)
        def wait():
            result = waiter()
            if set(result) != {"turnId"} or result.get("turnId") != expected_turn_id:
                error = CodexAppServerError("unexpected_steer_response", phase="unknown")
                self._fail(error)
                raise error
            return {"turnId": expected_turn_id}
        return wait

    def interrupt(self, thread_id: str, turn_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        """Request interruption; the returned empty object is only an RPC ACK."""
        return self.begin_interrupt(thread_id, turn_id, timeout=timeout)()

    def begin_interrupt(self, thread_id: str, turn_id: str, *, timeout: float | None = None) -> Callable[[], dict[str, Any]]:
        """Write an exact interrupt; waiting for its ACK proves no completion."""
        waiter = self._begin_request("turn/interrupt", interrupt_params(thread_id, turn_id), timeout=timeout)
        def wait():
            if waiter():
                error = CodexAppServerError("unexpected_interrupt_response", phase="unknown")
                self._fail(error)
                raise error
            return {}
        return wait

    def _request(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        timeout: float | None = None,
        internal: bool = False,
    ) -> dict[str, Any]:
        return self._begin_request(method, params, timeout=timeout, internal=internal)()

    def _begin_request(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        timeout: float | None = None,
        internal: bool = False,
    ) -> Callable[[], dict[str, Any]]:
        limit = self._request_timeout if timeout is None else self._bounded_timeout(timeout)
        deadline = time.monotonic() + limit
        with self._lock:
            if self._failure is not None or self._closed or not self._started:
                raise self._closed_error_locked()
            if (not internal and not self._initialized) or (internal and method != "initialize"):
                raise CodexAppServerError("not_initialized")
            if len(self._pending) >= MAX_INFLIGHT:
                raise CodexAppServerError("inflight_limit", phase="before_write")
            request_id = self._last_request_id + 1
            frame = encode_request(request_id, method, params)
            item = _Write(frame)
            pending = _Pending(item)
            try:
                self._outgoing.put_nowait(item)
            except queue.Full:
                raise CodexAppServerError("write_queue_full", phase="before_write") from None
            self._pending[request_id] = pending
            self._last_request_id = request_id
        write_wait = min(self._write_timeout, max(0.0, deadline - time.monotonic()))
        if not item.done.wait(write_wait):
            error = self._write_error("write_timeout", item)
            self._fail(error)
            self._drop_pending(request_id)
            raise error
        if item.error is not None:
            self._fail(item.error)
            self._drop_pending(request_id)
            raise item.error
        # The lane/mailbox caller may release its short write locks now. This
        # closure only reads the original request; it never writes or retries.
        wait_lock = threading.Lock()
        retained: list[tuple[bool, Any]] = []
        def wait():
            with wait_lock:
                if not retained:
                    try:
                        retained.append((True, self._await_response(request_id, pending, deadline)))
                    except CodexAppServerError as exc:
                        retained.append((False, exc))
                successful, value = retained[0]
                if successful:
                    return dict(value)
                raise CodexAppServerError(value.code, phase=value.phase, bytes_written=value.bytes_written)
        return wait

    def _await_response(self, request_id: int, pending: _Pending, deadline: float) -> dict[str, Any]:
        item = pending.write
        if not pending.done.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not pending.done.wait(remaining):
                error = CodexAppServerError("request_timeout", phase="unknown", bytes_written=item.bytes_written)
                self._fail(error)
                self._drop_pending(request_id)
                raise error
        # Acceptance and removal are atomic with protocol failure. A malformed
        # response invalidates every request still waiting here; receipts that
        # have already returned are never retroactively changed.
        with self._lock:
            self._pending.pop(request_id, None)
            if pending.error is not None and pending.response is None:
                raise pending.error
            if pending.response is None and (self._failure is not None or self._closed):
                raise CodexAppServerError(
                    "transport_closed" if self._failure is None else self._failure.code,
                    phase="unknown", bytes_written=item.bytes_written,
                )
            response = pending.response
        if response is None:
            error = CodexAppServerError("invalid_response", phase="unknown", bytes_written=item.bytes_written)
            self._fail(error)
            raise error
        if "error" in response:
            # Server messages may quote sensitive native identifiers or input.
            raise CodexAppServerError("server_error", phase="response")
        result = response.get("result")
        if not isinstance(result, dict):
            error = CodexAppServerError("invalid_response", phase="unknown")
            self._fail(error)
            raise error
        return result

    def _drop_pending(self, request_id: int) -> None:
        with self._lock:
            self._pending.pop(request_id, None)

    def _send_frame(self, frame: bytes, *, timeout: float) -> None:
        enqueue_error = None
        with self._lock:
            if self._failure is not None or self._closed or not self._started:
                raise self._closed_error_locked()
            item = _Write(frame)
            try:
                self._outgoing.put_nowait(item)
            except queue.Full:
                enqueue_error = CodexAppServerError("write_queue_full", phase="before_write")
        if enqueue_error is not None:
            self._fail(enqueue_error)
            raise enqueue_error
        if not item.done.wait(timeout):
            error = self._write_error("write_timeout", item)
            self._fail(error)
            raise error
        if item.error:
            self._fail(item.error)
            raise item.error

    def _write_loop(self) -> None:
        while not self._stopped.is_set():
            try:
                item = self._outgoing.get(timeout=0.05)
            except queue.Empty:
                continue
            with self._lock:
                self._active_write = item
            try:
                process = self._process
                stream = self._stdin if self._stdin is not None else process.stdin if process is not None else None
                if process is None or stream is None:
                    raise OSError
                descriptor = stream.fileno()
                view = memoryview(item.frame)
                while view and not self._stopped.is_set():
                    item.attempted = True
                    written = os.write(descriptor, view[:MAX_WRITE_CHUNK])
                    if written <= 0:
                        raise OSError
                    item.bytes_written += written
                    view = view[written:]
                if view and self._stopped.is_set():
                    raise OSError
            except (OSError, ValueError):
                if item.error is None:
                    item.error = self._write_error("write_failed", item)
                self._fail(item.error)
            finally:
                with self._lock:
                    if self._active_write is item:
                        self._active_write = None
                item.done.set()
                self._outgoing.task_done()

    def _read_loop(self) -> None:
        process = self._process
        stream = self._stdout if self._stdout is not None else process.stdout if process is not None else None
        if process is None or stream is None:
            self._fail(CodexAppServerError("stdio_unavailable", phase="read"))
            return
        pending = bytearray()
        try:
            while not self._stopped.is_set():
                chunk = stream.read(65536)
                if not chunk:
                    code = "partial_frame" if pending else "disconnected"
                    raise CodexAppServerError(code, phase="unknown")
                start = 0
                while start < len(chunk):
                    newline = chunk.find(b"\n", start)
                    end = newline + 1 if newline >= 0 else len(chunk)
                    if len(pending) + end - start > MAX_FRAME_BYTES:
                        raise CodexAppServerError("frame_too_large", phase="unknown")
                    pending.extend(chunk[start:end])
                    if newline >= 0:
                        row = decode_server_frame(bytes(pending))
                        pending.clear()
                        self._handle_server_message(row)
                        if self._stopped.is_set():
                            return
                    start = end
        except CodexAppServerError as exc:
            self._fail(CodexAppServerError(exc.code, phase="unknown"))
        except (OSError, ValueError, RecursionError):
            self._fail(CodexAppServerError("disconnected", phase="unknown"))

    def _notification_loop(self) -> None:
        while not self._stopped.is_set():
            try:
                method, params, notification_size = self._notifications.get(timeout=.05)
            except queue.Empty:
                continue
            try:
                self._notification_sink(method, params)
            except Exception:  # noqa: BLE001 - isolate arbitrary private observer failures.
                self._fail(CodexAppServerError("notification_delivery_failed", phase="unknown"))
            finally:
                with self._notification_lock:
                    self._notification_bytes = max(0, self._notification_bytes - notification_size)
                self._notifications.task_done()

    def _handle_server_message(self, row: dict[str, Any]) -> None:
        if "method" in row:
            if "id" not in row:
                # 0.160.0 ServerNotification declares an optional int64
                # emission timestamp outside each method's params. It is
                # transport metadata, never account/turn/permission authority.
                if (not {"method", "params"} <= set(row) or
                        set(row) - {"method", "params", "emittedAtMs"} or
                        "emittedAtMs" in row and not _int64(row["emittedAtMs"]) or
                        not isinstance(row.get("method"), str) or
                        not row["method"] or len(row["method"]) > 128 or not isinstance(row.get("params"), dict)):
                    raise CodexAppServerError("invalid_server_message", phase="unknown")
                if (row["method"] in _CLIENT_ONLY_WIRE_METHODS or
                        row["method"] in _SERVER_REQUEST_REJECTIONS or
                        row["method"] in _UNSUPPORTED_SERVER_REQUEST_METHODS):
                    # A notification has no request ID to refuse. Fail closed
                    # rather than treating a control/approval as inert data.
                    raise CodexAppServerError("invalid_server_message", phase="unknown")
                if self._notification_sink is not None:
                    notification_size = len(_encode_object(row))
                    try:
                        with self._notification_lock:
                            if self._notification_bytes + notification_size > MAX_FRAME_BYTES:
                                raise queue.Full
                            self._notifications.put_nowait((row["method"], row["params"], notification_size))
                            self._notification_bytes += notification_size
                    except queue.Full:
                        raise CodexAppServerError("notification_overflow", phase="unknown") from None
                return  # Notifications do not grant permissions or control paths.
            if (set(row) != {"id", "method", "params"} or
                    type(row.get("id")) not in (str, int) or
                    isinstance(row.get("id"), str) and (not row["id"] or len(row["id"]) > 128) or
                    not isinstance(row.get("method"), str) or not row["method"] or len(row["method"]) > 128 or
                    not isinstance(row.get("params"), dict)):
                raise CodexAppServerError("invalid_server_request", phase="unknown")
            method = row["method"]
            if method in _SERVER_REQUEST_REJECTIONS:
                response = {"id": row["id"], "result": _SERVER_REQUEST_REJECTIONS[method]}
            elif method in _UNSUPPORTED_SERVER_REQUEST_METHODS or method in _CLIENT_ONLY_WIRE_METHODS:
                response = {"id": row["id"], "error": _UNSUPPORTED_SERVER_REQUEST_ERROR}
            else:
                response = {"id": row["id"], "error": _SERVER_REQUEST_ERROR}
            self._send_frame(_encode_object(response), timeout=self._write_timeout)
            return

        request_id = row.get("id")
        if (type(request_id) is not int or
                set(row) not in ({"id", "result"}, {"id", "error"}) or
                ("result" in row and not isinstance(row["result"], dict))):
            raise CodexAppServerError("invalid_response", phase="unknown")
        if "error" in row:
            error = row["error"]
            if (not isinstance(error, dict) or not {"code", "message"} <= set(error) or
                    set(error) - {"code", "message", "data"} or type(error.get("code")) is not int or
                    not isinstance(error.get("message"), str) or len(error["message"]) > 4096):
                raise CodexAppServerError("invalid_response", phase="unknown")

        with self._lock:
            pending = self._pending.get(request_id)
            last_request_id = self._last_request_id
            if pending is not None and not pending.done.is_set():
                pending.response = row
                pending.done.set()
                return
        if request_id <= last_request_id:
            raise CodexAppServerError("duplicate_response", phase="unknown")
        raise CodexAppServerError("unknown_response", phase="unknown")

    def _closed_error_locked(self) -> CodexAppServerError:
        if self._failure is not None:
            return CodexAppServerError(self._failure.code, phase="before_write")
        return CodexAppServerError("transport_closed", phase="before_write")

    @staticmethod
    def _write_error(code: str, item: _Write) -> CodexAppServerError:
        if item.bytes_written == len(item.frame):
            phase = "unknown"
        elif item.bytes_written:
            phase = "partial_write"
        else:
            phase = "unknown" if item.attempted else "before_write"
        return CodexAppServerError(code, phase=phase, bytes_written=item.bytes_written)

    def _fail(self, error: CodexAppServerError) -> None:
        with self._lock:
            if self._failure is not None or self._closed:
                return
            self._failure = CodexAppServerError(error.code, phase=error.phase, bytes_written=error.bytes_written)
            self._stopped.set()
            for pending in self._pending.values():
                if pending.response is not None:
                    continue  # A correlated response already observed is stable evidence.
                pending.error = CodexAppServerError(
                    error.code, phase="unknown", bytes_written=pending.write.bytes_written,
                )
                pending.done.set()
            active = self._active_write
            if active is not None and not active.done.is_set():
                if active.error is None:
                    active.error = self._write_error(error.code, active)
                active.done.set()
        while True:
            try:
                item = self._outgoing.get_nowait()
            except queue.Empty:
                break
            item.error = self._write_error(error.code, item)
            item.done.set()
            self._outgoing.task_done()
        process = self._process
        if self._owned_lease is not None:
            try:
                self._owned_lease.terminate()
            except RuntimeError:  # GroupError; retain private evidence, no raw logging.
                pass
        elif process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass

    def close(self) -> None:
        """Close only this child process; it does not infer turn completion."""
        deadline = time.monotonic() + self._close_timeout
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stopped.set()
            for pending in self._pending.values():
                if pending.response is not None:
                    continue
                pending.error = CodexAppServerError(
                    "transport_closed", phase="unknown", bytes_written=pending.write.bytes_written,
                )
                pending.done.set()
            active = self._active_write
            if active is not None and not active.done.is_set():
                active.error = self._write_error("transport_closed", active)
                active.done.set()
        while True:
            try:
                item = self._outgoing.get_nowait()
            except queue.Empty:
                break
            item.error = self._write_error("transport_closed", item)
            item.done.set()
            self._outgoing.task_done()
        process = self._process
        owned_lease = self._owned_lease
        owned_closed = True
        if owned_lease is not None:
            try:
                owned_closed = owned_lease.close(max(0, deadline - time.monotonic())) is True
            except RuntimeError:
                owned_closed = False
        elif process is not None:
            # Terminate the owned child before closing pipes: a writer may be
            # blocked in the OS, and pipe close must not become a join barrier.
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass
            try:
                process.wait(timeout=max(0, (deadline - time.monotonic()) / 2))
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except OSError:
                    pass
                try:
                    process.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    pass
            for pipe in (process.stdin, process.stdout, process.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
        for thread in (self._writer, self._reader, self._notifier):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=max(0, deadline - time.monotonic()))
        if owned_closed:
            self._owned_lease = self._owned_ops = self._owned_handle = None

    def __enter__(self) -> CodexAppServerTransport:  # noqa: PYI034 - retain Python 3.10 support.
        self.start()
        return self

    def __exit__(self, _type, _value, _traceback) -> None:
        self.close()
