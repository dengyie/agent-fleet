"""Literal stdio peer for Codex app-server protocol tests (stdlib only)."""
from __future__ import annotations

import json
import os
import sys
import time

MAX_FRAME = 1 << 20

# Frozen directly from codex-cli 0.160.0 with:
# codex app-server generate-json-schema --experimental --out <dedicated-dir>
# Extract each root oneOf[].properties.method.enum; preserve schema ordering.
# This independent fixture never imports the codec or its allowlists.
# ClientRequest.json: 4a6fc883c2e84c4721bfabd6756ca5bb6e99675a8938768d8bc9cc67ff984700
# ClientNotification.json: 706cf248d75027c84a3c63348d0ed507182e8eba40069dd17541793de029145a
# ServerRequest.json: 3d7bc481f84dc042984a74420e65c5a8d3c423f37a91b7d5df2365c903a12ac6
# ServerNotification.json: 28a42039eee1c3f45c92b6cf07111bacf6de2716f4d3365ff53ad65507fef00c
PROTOCOL_METHODS = {'client_request': ('initialize',
                    'server/diagnostics',
                    'userVerification/status',
                    'userVerification/enroll',
                    'userVerification/delete',
                    'userVerification/verify',
                    'userVerification/cancel',
                    'thread/start',
                    'thread/resume',
                    'thread/fork',
                    'thread/archive',
                    'thread/delete',
                    'thread/unsubscribe',
                    'thread/increment_elicitation',
                    'thread/decrement_elicitation',
                    'thread/name/set',
                    'thread/goal/set',
                    'thread/goal/get',
                    'thread/goal/clear',
                    'thread/queue/add',
                    'thread/queue/list',
                    'thread/queue/update',
                    'thread/queue/delete',
                    'thread/queue/reorder',
                    'thread/queue/start',
                    'thread/metadata/update',
                    'thread/attachment/add',
                    'thread/attachment/list',
                    'thread/attachment/remove',
                    'thread/section/move',
                    'thread/settings/update',
                    'thread/memoryMode/set',
                    'memory/status',
                    'memory/reset',
                    'rollout/compress',
                    'thread/unarchive',
                    'thread/compact/start',
                    'thread/shellCommand',
                    'thread/approveGuardianDeniedAction',
                    'thread/backgroundTerminals/clean',
                    'thread/backgroundTerminals/list',
                    'thread/backgroundTerminals/terminate',
                    'thread/revert',
                    'thread/list',
                    'project/list',
                    'project/read',
                    'project/create',
                    'project/import',
                    'project/update',
                    'project/move',
                    'project/delete',
                    'threadSection/list',
                    'threadSection/create',
                    'threadSection/update',
                    'threadSection/delete',
                    'thread/search',
                    'thread/searchOccurrences',
                    'thread/loaded/list',
                    'thread/read',
                    'thread/turns/list',
                    'thread/items/list',
                    'thread/inject_items',
                    'skills/list',
                    'skills/extraRoots/set',
                    'hooks/list',
                    'marketplace/add',
                    'marketplace/remove',
                    'marketplace/upgrade',
                    'plugin/list',
                    'plugin/search',
                    'plugin/installed',
                    'plugin/reconcile',
                    'plugin/read',
                    'plugin/skill/read',
                    'plugin/share/save',
                    'plugin/share/updateTargets',
                    'plugin/share/list',
                    'plugin/share/checkout',
                    'plugin/share/delete',
                    'app/read',
                    'app/list',
                    'app/installed',
                    'fs/readFile',
                    'fs/writeFile',
                    'fs/createDirectory',
                    'fs/getMetadata',
                    'fs/readDirectory',
                    'fs/remove',
                    'fs/copy',
                    'fs/watch',
                    'fs/unwatch',
                    'skills/config/write',
                    'plugin/install',
                    'plugin/uninstall',
                    'turn/start',
                    'turn/settings/update',
                    'turn/steer',
                    'turn/interrupt',
                    'thread/realtime/start',
                    'thread/realtime/appendAudio',
                    'thread/realtime/appendText',
                    'thread/realtime/appendSpeech',
                    'thread/realtime/stop',
                    'thread/timeline/list',
                    'thread/realtime/listVoices',
                    'review/start',
                    'model/list',
                    'account/gatewayOAuth/read',
                    'account/gatewayOAuth/login',
                    'account/gatewayOAuth/cancel',
                    'modelProvider/capabilities/read',
                    'experimentalFeature/list',
                    'permissionProfile/list',
                    'experimentalFeature/enablement/set',
                    'remoteControl/enable',
                    'remoteControl/disable',
                    'remoteControl/status/read',
                    'remoteControl/pairing/start',
                    'remoteControl/pairing/status',
                    'remoteControl/client/list',
                    'remoteControl/client/revoke',
                    'collaborationMode/list',
                    'mock/experimentalMethod',
                    'environment/add',
                    'environment/info',
                    'environment/status',
                    'mcpServer/oauth/login',
                    'config/mcpServer/reload',
                    'mcpServerStatus/list',
                    'mcpServer/resource/read',
                    'mcpServer/event/stream/start',
                    'mcpServer/event/stream/stop',
                    'mcpServer/tool/call',
                    'windowsSandbox/setupStart',
                    'windowsSandbox/readiness',
                    'account/login/start',
                    'account/bedrock/discover',
                    'account/bedrock/setup',
                    'account/login/cancel',
                    'account/logout',
                    'account/rateLimits/read',
                    'account/rateLimitResetCredit/consume',
                    'account/usage/read',
                    'account/workspaceMessages/read',
                    'account/sendAddCreditsNudgeEmail',
                    'feedback/upload',
                    'command/exec',
                    'command/exec/write',
                    'command/exec/terminate',
                    'command/exec/resize',
                    'process/spawn',
                    'process/writeStdin',
                    'process/kill',
                    'process/resizePty',
                    'config/read',
                    'externalAgentConfig/detect',
                    'externalAgentConfig/import',
                    'externalAgentConfig/import/recordHistory',
                    'externalAgentConfig/import/readHistories',
                    'config/value/write',
                    'config/batchWrite',
                    'configRequirements/read',
                    'account/read',
                    'fuzzyFileSearch',
                    'fuzzyFileSearch/sessionStart',
                    'fuzzyFileSearch/sessionUpdate',
                    'fuzzyFileSearch/sessionStop'),
 'client_notification': ('initialized',),
 'server_request': ('item/commandExecution/requestApproval',
                    'item/fileChange/requestApproval',
                    'item/tool/requestUserInput',
                    'mcpServer/elicitation/request',
                    'item/permissions/requestApproval',
                    'item/tool/call',
                    'account/chatgptAuthTokens/refresh',
                    'attestation/generate',
                    'currentTime/read',
                    'applyPatchApproval',
                    'execCommandApproval'),
 'server_notification': ('error',
                         'thread/started',
                         'thread/status/changed',
                         'thread/archived',
                         'thread/deleted',
                         'thread/unarchived',
                         'thread/closed',
                         'thread/reverted',
                         'skills/changed',
                         'thread/name/updated',
                         'thread/attachment/updated',
                         'thread/goal/updated',
                         'thread/goal/cleared',
                         'thread/queue/changed',
                         'project/changed',
                         'thread/project/updated',
                         'thread/environment/connected',
                         'thread/environment/disconnected',
                         'thread/settings/updated',
                         'thread/tokenUsage/updated',
                         'turn/started',
                         'hook/started',
                         'turn/completed',
                         'hook/completed',
                         'turn/diff/updated',
                         'turn/plan/updated',
                         'item/started',
                         'item/autoApprovalReview/started',
                         'item/autoApprovalReview/completed',
                         'autoApprovalReview/strictReviewRequired',
                         'item/completed',
                         'item/agentMessage/delta',
                         'item/plan/delta',
                         'command/exec/outputDelta',
                         'process/outputDelta',
                         'process/exited',
                         'item/commandExecution/outputDelta',
                         'item/commandExecution/terminalInteraction',
                         'item/fileChange/outputDelta',
                         'item/fileChange/patchUpdated',
                         'serverRequest/resolved',
                         'item/mcpToolCall/progress',
                         'mcpServer/oauthLogin/completed',
                         'mcpServer/startupStatus/updated',
                         'mcpServer/event/stream/notification',
                         'account/updated',
                         'account/gatewayOAuth/changed',
                         'account/rateLimits/updated',
                         'app/list/updated',
                         'remoteControl/status/changed',
                         'externalAgentConfig/import/progress',
                         'externalAgentConfig/import/completed',
                         'fs/changed',
                         'item/reasoning/summaryTextDelta',
                         'item/reasoning/summaryPartAdded',
                         'item/reasoning/textDelta',
                         'thread/compacted',
                         'model/rerouted',
                         'model/verification',
                         'modelProvider/authRecoveryStarted',
                         'modelProvider/authRecoveryCompleted',
                         'turn/moderationMetadata',
                         'model/safetyBuffering/updated',
                         'warning',
                         'guardianWarning',
                         'deprecationNotice',
                         'configWarning',
                         'fuzzyFileSearch/sessionUpdated',
                         'fuzzyFileSearch/sessionCompleted',
                         'thread/realtime/started',
                         'thread/realtime/itemAdded',
                         'thread/realtime/item/started',
                         'thread/realtime/item/transcript/delta',
                         'thread/realtime/item/completed',
                         'thread/realtime/transcript/delta',
                         'thread/realtime/transcript/done',
                         'thread/realtime/outputAudio/delta',
                         'thread/realtime/sdp',
                         'thread/realtime/error',
                         'thread/realtime/closed',
                         'windows/worldWritableWarning',
                         'windowsSandbox/setupCompleted',
                         'account/login/completed')}


def _read():
    raw = sys.stdin.buffer.readline(MAX_FRAME + 1)
    if not raw or len(raw) > MAX_FRAME or not raw.endswith(b"\n"):
        raise SystemExit(21)
    try:
        row = json.loads(raw[:-1].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise SystemExit(22)
    if not isinstance(row, dict):
        raise SystemExit(23)
    return row


def _write(row):
    raw = json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


def _expect_initialize(mode):
    row = _read()
    if (set(row) != {"id", "method", "params"} or row["id"] != 1 or
            row["method"] != "initialize" or "jsonrpc" in row or
            set(row["params"]) != {"clientInfo"} or
            set(row["params"]["clientInfo"]) != {"name", "version"}):
        raise SystemExit(24)
    response = {"id": row["id"], "result": {
        "codexHome": "/private/test-codex-home",
        "platformFamily": "unix",
        "platformOs": "macos",
        "userAgent": "codex-cli/0.160.0",
    }}
    if mode == "initialize-wrong-id":
        response["id"] = 999
    elif mode == "initialize-missing-field":
        del response["result"]["codexHome"]
    elif mode == "initialize-extra-field":
        response["result"]["extra"] = True
    elif mode == "initialize-non-object":
        response["result"] = []
    elif mode == "initialize-wrong-field-type":
        response["result"]["userAgent"] = 42
    elif mode == "initialize-timeout":
        time.sleep(5)
        return
    _write(response)
    initialized = _read()
    if (set(initialized) != {"method", "params"} or
            initialized != {"method": "initialized", "params": {}} or
            "jsonrpc" in initialized):
        raise SystemExit(25)


def _validate_request(row):
    if "jsonrpc" in row or set(row) != {"id", "method", "params"} or type(row["id"]) is not int:
        raise SystemExit(26)
    params = row["params"]
    if row["method"] == "turn/steer":
        if (set(params) != {"threadId", "expectedTurnId", "input"} or
                not isinstance(params["threadId"], str) or
                not isinstance(params["expectedTurnId"], str) or
                not isinstance(params["input"], list) or len(params["input"]) != 1 or
                not isinstance(params["input"][0], dict) or
                set(params["input"][0]) != {"type", "text"} or
                params["input"][0]["type"] != "text" or
                not isinstance(params["input"][0].get("text"), str)):
            raise SystemExit(27)
        return params["expectedTurnId"]
    if row["method"] == "turn/interrupt":
        if set(params) != {"threadId", "turnId"}:
            raise SystemExit(28)
        return None
    raise SystemExit(29)


def _server_request_case(name):
    """Literal 0.160.0 requests and independently specified safe responses."""
    approval = {"threadId": "private-thread", "turnId": "private-turn",
                "itemId": "private-item", "startedAtMs": 0}
    cases = {
        "command-approval": (
            "item/commandExecution/requestApproval",
            {**approval, "command": "PRIVATE_COMMAND", "cwd": "/private/workspace"},
            {"result": {"decision": "cancel"}},
        ),
        "file-approval": (
            "item/fileChange/requestApproval", approval,
            {"result": {"decision": "cancel"}},
        ),
        "permissions-approval": (
            "item/permissions/requestApproval",
            {**approval, "cwd": "/private/workspace", "permissions": {
                "network": {"enabled": True},
                "fileSystem": {"read": ["/private/read"], "write": ["/private/write"]},
            }},
            {"result": {"permissions": {}, "scope": "turn"}},
        ),
        "legacy-command-approval": (
            "execCommandApproval",
            {"conversationId": "private-thread", "callId": "private-call",
             "command": ["PRIVATE_COMMAND"], "cwd": "/private/workspace", "parsedCmd": []},
            {"result": {"decision": "abort"}},
        ),
        "legacy-file-approval": (
            "applyPatchApproval",
            {"conversationId": "private-thread", "callId": "private-call", "fileChanges": {}},
            {"result": {"decision": "abort"}},
        ),
        "user-input": (
            "item/tool/requestUserInput",
            {"threadId": "private-thread", "turnId": "private-turn", "itemId": "private-item",
             "isBlocking": True, "questions": [{"id": "q", "header": "Approval", "question": "PRIVATE_QUESTION"}]},
            {"error": {"code": -32004, "message": "Client request unsupported"}},
        ),
        "dynamic-tool": (
            "item/tool/call",
            {"threadId": "private-thread", "turnId": "private-turn", "callId": "private-call",
             "tool": "PRIVATE_TOOL", "arguments": {"private": "PRIVATE_ARGUMENTS"}},
            {"error": {"code": -32004, "message": "Client request unsupported"}},
        ),
        "auth-refresh": (
            "account/chatgptAuthTokens/refresh",
            {"reason": "unauthorized", "previousAccountId": "PRIVATE_ACCOUNT"},
            {"error": {"code": -32004, "message": "Client request unsupported"}},
        ),
        "attestation": (
            "attestation/generate", {},
            {"error": {"code": -32004, "message": "Client request unsupported"}},
        ),
        "current-time": (
            "currentTime/read", {"threadId": "private-thread"},
            {"error": {"code": -32004, "message": "Client request unsupported"}},
        ),
    }
    if name.startswith("mcp-"):
        variants = {
            "mcp-form": {"mode": "form", "message": "PRIVATE_FORM", "requestedSchema": {
                "type": "object", "properties": {},
            }},
            "mcp-openai-form": {"mode": "openai/form", "message": "PRIVATE_FORM", "requestedSchema": {}},
            "mcp-openaiForm": {"mode": "openaiForm", "message": "PRIVATE_FORM", "requestedSchema": {}},
            "mcp-url": {"mode": "url", "message": "PRIVATE_URL", "url": "https://example.invalid/private",
                        "elicitationId": "private-elicitation"},
            "mcp-verification": {"mode": "openai/userVerification", "challenge": "PRIVATE_CHALLENGE",
                                 "description": "PRIVATE_DESCRIPTION", "title": "PRIVATE_TITLE"},
        }
        return (
            "mcpServer/elicitation/request",
            {"threadId": "private-thread", "serverName": "PRIVATE_SERVER", **variants[name]},
            {"result": {"action": "cancel", "content": None}},
        )
    return cases[name]


def _bootstrap(mode):
    # Independently specified 0.160.0 literals. No Fleet codec import, native
    # account or model process. These values deliberately contain private data
    # to test that typed observations never expose the response envelope.
    row = _read()
    if set(row) != {"id", "method", "params"} or row["id"] != 2:
        raise SystemExit(61)
    if len(sys.argv) > 2:
        with open(sys.argv[2], "a", encoding="utf-8") as stream:
            stream.write(json.dumps(row) + "\n")
    params = row["params"]
    if mode.startswith("account-"):
        if row["method"] != "account/read" or params != {"refreshToken": False}:
            raise SystemExit(62)
        result = {"requiresOpenaiAuth": True}
        if mode == "account-api":
            result["account"] = {"type": "apiKey"}
        elif mode == "account-bedrock":
            result.update(requiresOpenaiAuth=False, account={"type": "amazonBedrock", "usesCodexManagedCredentials": False})
        elif mode == "account-none":
            result["account"] = None
        elif mode == "account-absent":
            result["requiresOpenaiAuth"] = False
        else:
            result["account"] = {"type": "chatgpt", "email": "PRIVATE_EMAIL@example.invalid", "planType": "pro"}
            result["workspaceRouting"] = {"accountRoutingOverride": "NO_CONSTRAINT", "backendOrigin": "https://PRIVATE_ORIGIN.invalid",
                                          "chatgptAccountId": "PRIVATE_ACCOUNT"}
            if mode == "account-bad-bool":
                result["requiresOpenaiAuth"] = 1
            elif mode == "account-bad-type":
                result["account"]["type"] = "PRIVATE_UNKNOWN"
            elif mode == "account-bad-email":
                result["account"]["email"] = 7
            elif mode == "account-bad-plan":
                result["account"]["planType"] = "PRIVATE_UNKNOWN"
            elif mode == "account-bad-bedrock":
                result["account"] = {"type": "amazonBedrock", "usesCodexManagedCredentials": "PRIVATE_VALUE"}
            elif mode == "account-bad-routing":
                result["workspaceRouting"]["chatgptAccountId"] = 7
    elif mode.startswith("thread-"):
        resume = mode.startswith("thread-resume")
        required = {"cwd", "approvalPolicy", "sandbox"} | ({"threadId", "excludeTurns"} if resume else set())
        if (row["method"] != ("thread/resume" if resume else "thread/start") or
                not required <= set(params) or set(params) - required - {"model", "modelProvider"} or
                resume and (params["threadId"] != "PRIVATE_THREAD" or params["excludeTurns"] is not True)):
            raise SystemExit(63)
        cwd = params["cwd"]
        if (not isinstance(cwd, str) or not os.path.isabs(cwd) or os.path.realpath(cwd) != cwd or
                params["approvalPolicy"] not in {"untrusted", "on-request", "never"} or
                params["sandbox"] not in {"read-only", "workspace-write", "danger-full-access"}):
            raise SystemExit(64)
        sandbox = {"type": {"read-only": "readOnly", "workspace-write": "workspaceWrite", "danger-full-access": "dangerFullAccess"}[params["sandbox"]]}
        if params["sandbox"] == "workspace-write":
            sandbox.update(writableRoots=[], networkAccess=False, excludeSlashTmp=False, excludeTmpdirEnvVar=False)
        elif params["sandbox"] == "read-only":
            sandbox["networkAccess"] = False
        result = {"cwd": cwd, "approvalPolicy": params["approvalPolicy"], "sandbox": sandbox, "approvalsReviewer": "user",
                  "model": params.get("model", "model-1"), "modelProvider": params.get("modelProvider", "provider_1"),
                  "thread": {"cliVersion": "0.160.0", "createdAt": 1, "updatedAt": 2, "cwd": cwd,
                             "ephemeral": False, "id": "PRIVATE_THREAD", "modelProvider": params.get("modelProvider", "provider_1"),
                             "preview": "PRIVATE_PREVIEW", "projectId": None, "sessionId": "PRIVATE_SESSION", "source": "appServer",
                             "status": {"type": "idle"}, "turns": [], "canAcceptDirectInput": True, "path": "/PRIVATE_TRANSCRIPT"}}
        if mode == "thread-resume-old":
            result["thread"].update(cliVersion="0.150.0", source="cli", canAcceptDirectInput=None)
        elif mode == "thread-resume-wrong-id":
            result["thread"]["id"] = "PRIVATE_WRONG_THREAD"
        elif mode.startswith("thread-bad-"):
            fault = mode[len("thread-bad-"):]
            if fault == "cwd":
                result["cwd"] = "/PRIVATE_OTHER_WORKSPACE"
            elif fault == "nested-cwd":
                result["thread"]["cwd"] = "/PRIVATE_OTHER_WORKSPACE"
            elif fault == "approval":
                result["approvalPolicy"] = "never"
            elif fault == "sandbox":
                result["sandbox"] = {"type": "dangerFullAccess"}
            elif fault == "network":
                result["sandbox"]["networkAccess"] = True
            elif fault == "roots":
                result["sandbox"]["writableRoots"] = ["/PRIVATE_EXTRA_ROOT"]
            elif fault == "runtime-roots":
                result["runtimeWorkspaceRoots"] = ["/PRIVATE_EXTRA_ROOT"]
            elif fault == "provider":
                result["modelProvider"] = "PRIVATE_OTHER_PROVIDER"
            elif fault == "nested-provider":
                result["thread"]["modelProvider"] = "PRIVATE_OTHER_PROVIDER"
            elif fault == "model":
                result["model"] = "PRIVATE_OTHER_MODEL"
            elif fault == "missing-id":
                del result["thread"]["id"]
            elif fault == "empty-id":
                result["thread"]["id"] = ""
            elif fault == "thread-type":
                result["thread"] = []
            elif fault == "missing-required":
                del result["thread"]["createdAt"]
            elif fault == "direct-input":
                result["thread"]["canAcceptDirectInput"] = 1
            elif fault == "turns":
                result["thread"]["turns"] = [{"id": "PRIVATE_OLD_TURN", "status": "completed", "items": []}]
            elif fault == "status":
                result["thread"]["status"] = {"type": "active"}
            elif fault == "source":
                result["thread"]["source"] = {"PRIVATE_UNKNOWN": "PRIVATE_VALUE"}
    else:
        if (row["method"] != "turn/start" or set(params) != {"threadId", "input"} or
                params["threadId"] != "PRIVATE_THREAD" or params["input"] != [{"type": "text", "text": "PRIVATE_PROMPT"}]):
            raise SystemExit(65)
        if mode == "disconnect":
            return
        if mode == "turn-delayed":
            time.sleep(.1)
        elif mode == "turn-timeout":
            time.sleep(5)
            return
        if mode == "native-error":
            _write({"id": 2, "error": {"code": -32000, "message": "PRIVATE_THREAD PRIVATE_PROMPT PRIVATE_EMAIL"}})
            time.sleep(5)
            return
        status = mode[len("turn-"):] if mode in {"turn-inProgress", "turn-completed", "turn-interrupted", "turn-failed"} else "inProgress"
        result = {"turn": {"id": "PRIVATE_TURN", "status": status, "items": []}}
        if mode == "turn-early":
            _write({"method": "turn/started", "params": {"threadId": "PRIVATE_THREAD", "turn": result["turn"]}})
            _write({"method": "turn/completed", "params": {"threadId": "PRIVATE_THREAD", "turn": {"id": "PRIVATE_TURN", "status": "completed", "items": []}}})
        elif mode.startswith("turn-bad-"):
            fault = mode[len("turn-bad-"):]
            if fault == "missing-turn":
                result = {}
            elif fault == "empty-id":
                result["turn"]["id"] = ""
            elif fault == "bad-status":
                result["turn"]["status"] = "PRIVATE_UNKNOWN"
            elif fault == "items":
                result["turn"]["items"] = ["PRIVATE_ITEM"]
            elif fault == "items-view":
                result["turn"]["itemsView"] = "PRIVATE_UNKNOWN"
            elif fault == "timestamp":
                result["turn"]["startedAt"] = True
            elif fault == "error":
                result["turn"]["error"] = {"message": 1}
            elif fault == "extra-thread":
                result["threadId"] = "PRIVATE_WRONG_THREAD"
    _write({"id": 2, "result": result})
    if mode == "receipt-disconnect":
        return
    if mode == "receipt-duplicate":
        time.sleep(.1)
        _write({"id": 2, "result": {"turn": {"id": "PRIVATE_OTHER_TURN", "status": "completed", "items": []}}})
    time.sleep(5)


def main():
    mode = sys.argv[1]
    _expect_initialize(mode)

    if mode.startswith("bootstrap-"):
        _bootstrap(mode[len("bootstrap-"):])
        return

    if mode == "timestamped-account-bootstrap":
        _write({"method": "remoteControl/status/changed", "params": {"status": "disabled"},
                "emittedAtMs": 1796500000000})
        row = _read()
        assert row == {"id": 2, "method": "account/read", "params": {"refreshToken": False}}
        _write({"id": 2, "result": {"account": None, "requiresOpenaiAuth": False}})
        time.sleep(5)
        return

    if mode == "duplicate-initialize":
        # Wait for a later request so the handshake is complete and its
        # duplicate poisons a known pending request deterministically.
        _validate_request(_read())
        _write({"id": 1, "result": {
            "codexHome": "/private/test-codex-home", "platformFamily": "unix",
            "platformOs": "macos", "userAgent": "codex-cli/0.160.0",
        }})
        time.sleep(5)
        return

    if mode == "disconnect-before-write":
        time.sleep(0.2)
        return
    if mode == "partial-write":
        os.read(sys.stdin.fileno(), 64)
        time.sleep(5)
        return

    if mode == "oversized-frame":
        row = _read()
        _validate_request(row)
        sys.stdout.buffer.write(b"{" + (b" " * MAX_FRAME) + b"}\n")
        sys.stdout.buffer.flush()
        time.sleep(5)
        return
    if mode in {"bad-utf8", "bom", "duplicate-key", "nonfinite", "partial-frame"}:
        row = _read()
        _validate_request(row)
        if mode == "bad-utf8":
            sys.stdout.buffer.write(b'{"id":2,"result":{"text":"\xff"}}\n')
        elif mode == "bom":
            sys.stdout.buffer.write(b'\xef\xbb\xbf{"id":2,"result":{}}\n')
        elif mode == "duplicate-key":
            sys.stdout.buffer.write(b'{"id":2,"id":2,"result":{}}\n')
        elif mode == "nonfinite":
            sys.stdout.buffer.write(b'{"id":2,"result":{"value":NaN}}\n')
        else:
            sys.stdout.buffer.write(b'{"id":2,"result":{}')
        sys.stdout.buffer.flush()
        return
    if mode == "unknown-response":
        row = _read()
        _validate_request(row)
        _write({"id": 999, "result": {"turnId": "turn-1"}})
        time.sleep(5)
        return
    if mode == "duplicate-response":
        row = _read()
        turn_id = _validate_request(row)
        response = {"id": row["id"], "result": {"turnId": turn_id}}
        _write(response)
        # Force the first receipt to return before poisoning a pending second
        # request. Its acknowledged receipt must remain immutable.
        _validate_request(_read())
        _write(response)
        time.sleep(5)
        return
    if mode == "disconnect-after-read":
        _validate_request(_read())
        return
    if mode == "disconnect-after-ack":
        row = _read()
        turn_id = _validate_request(row)
        _write({"id": row["id"], "result": {"turnId": turn_id}})
        # EOF is emitted after the caller receives its valid acknowledgement.
        _validate_request(_read())
        return
    if mode in {"steer-wrong-turn", "interrupt-nonempty", "native-error"}:
        row = _read()
        _validate_request(row)
        if mode == "steer-wrong-turn":
            _write({"id": row["id"], "result": {"turnId": "unexpected-native-turn"}})
        elif mode == "interrupt-nonempty":
            _write({"id": row["id"], "result": {"completed": True}})
        else:
            _write({"id": row["id"], "error": {
                "code": -32000, "message": "PRIVATE_NATIVE_THREAD PRIVATE_INPUT",
                "data": {"threadId": "PRIVATE_NATIVE_THREAD", "text": "PRIVATE_INPUT"},
            }})
        sys.stderr.write("PRIVATE_STDERR")
        time.sleep(5)
        return
    if mode in {"response-bool-id", "response-both-result-error", "response-jsonrpc", "notification-invalid"}:
        row = _read()
        _validate_request(row)
        if mode == "response-bool-id":
            _write({"id": True, "result": {}})
        elif mode == "response-both-result-error":
            _write({"id": row["id"], "result": {}, "error": {"code": 1, "message": "bad"}})
        elif mode == "response-jsonrpc":
            _write({"id": row["id"], "result": {}, "jsonrpc": "2.0"})
        else:
            _write({"method": "some/event", "params": []})
        time.sleep(5)
        return
    if mode == "timeout":
        _read()
        time.sleep(5)
        return
    if mode == "server-request":
        row = _read()
        turn_id = _validate_request(row)
        _write({"id": "server-request-1", "method": "account/login", "params": {}})
        response = _read()
        if (response != {"id": "server-request-1", "error": {
                "code": -32601, "message": "Method not found"}} or
                "jsonrpc" in response):
            raise SystemExit(30)
        _write({"id": row["id"], "result": {"turnId": turn_id}})
        time.sleep(5)
        return
    if mode == "wrong-direction-client-requests":
        row = _read()
        turn_id = _validate_request(row)
        for method in PROTOCOL_METHODS["client_request"] + PROTOCOL_METHODS["client_notification"]:
            _write({"id": row["id"], "method": method, "params": {
                "private": "PRIVATE_CONTROL", "permissions": {"network": {"enabled": True}},
            }})
            if _read() != {"id": row["id"], "error": {
                    "code": -32004, "message": "Client request unsupported"}}:
                raise SystemExit(32)
        _write({"id": row["id"], "result": {"turnId": turn_id}})
        time.sleep(5)
        return
    if mode.startswith("wrong-direction-notification-"):
        row = _read()
        _validate_request(row)
        index = int(mode[len("wrong-direction-notification-"):])
        methods = PROTOCOL_METHODS["client_request"] + PROTOCOL_METHODS["client_notification"]
        _write({"method": methods[index], "params": {"approved": True}})
        time.sleep(5)
        return
    if mode == "legal-server-notifications":
        row = _read()
        turn_id = _validate_request(row)
        for notification in (
            {"method": "account/updated", "params": {"authMode": None, "planType": None}},
            {"method": "warning", "params": {"message": "PRIVATE_WARNING", "threadId": None}},
            {"method": "serverRequest/resolved", "params": {"threadId": "private-thread", "requestId": "request-1"}},
        ):
            _write(notification)
        _write({"id": row["id"], "result": {"turnId": turn_id}})
        # Any accidental reply to a notification would be read instead of the
        # caller's actual next control RPC, and fail this independent peer.
        next_request = _read()
        _validate_request(next_request)
        if next_request["method"] != "turn/interrupt":
            raise SystemExit(33)
        _write({"id": next_request["id"], "result": {}})
        time.sleep(5)
        return
    if mode.startswith("server-request-"):
        row = _read()
        turn_id = _validate_request(row)
        method, params, expected = _server_request_case(mode[len("server-request-"):])
        # Integer ID deliberately overlaps the client direction. The two
        # request namespaces are independent; reject only this server request.
        _write({"id": row["id"], "method": method, "params": params})
        response = _read()
        if response != {"id": row["id"], **expected} or "jsonrpc" in response:
            raise SystemExit(31)
        _write({"method": "serverRequest/resolved", "params": {
            "threadId": "private-thread", "requestId": row["id"],
        }})
        _write({"id": row["id"], "result": {"turnId": turn_id}})
        # No turn/completed event is sent. A safe denial is not turn proof.
        time.sleep(5)
        return
    if mode == "reorder":
        rows = [_read(), _read()]
        results = [(row, _validate_request(row)) for row in rows]
        for row, turn_id in reversed(results):
            _write({"id": row["id"], "result": {"turnId": turn_id}})
        time.sleep(5)
        return
    if mode == "hold-until-close":
        while _read():
            pass
    while True:
        row = _read()
        turn_id = _validate_request(row)
        if row["method"] == "turn/interrupt":
            _write({"id": row["id"], "result": {}})
        else:
            _write({"id": row["id"], "result": {"turnId": turn_id}})


if __name__ == "__main__":
    main()
