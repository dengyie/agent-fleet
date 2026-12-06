"""Literal Pi 1.1.0 JSONL peer; stdlib only, no provider or model calls.

Frozen against the installed @earendil-works/pi-coding-agent 1.1.0:
docs/rpc.md: 37a03d180115460a0a275022f4aeabef1e5345458df6a9b6e8a6de18474de720
docs/rpc-commands.md: 4deeee367852f4633ef594bc079f9e9fb14640a4e3ba8a69b7c89b6f54740838
dist/modes/rpc/rpc-types.d.ts:
68b6dc2e47a3969c09c961a40d0462473407b6786f3bd02715fa035e816e2af1
This peer deliberately does not import the implementation or its validators.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def emit(row):
    sys.stdout.buffer.write(json.dumps(row, ensure_ascii=False).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


def ack(row, *, disposition="queued"):
    reply = {"type": "response", "id": row["id"], "command": row["type"], "success": True}
    if row["type"] == "steer":
        reply["data"] = {"disposition": disposition}
    elif row["type"] == "get_state":
        reply["data"] = {
            "thinkingLevel": "medium", "isStreaming": False, "isCompacting": False,
            "steeringMode": "all", "followUpMode": "one-at-a-time",
            "sessionFile": "/private/native-session.jsonl", "sessionId": "private-session-id",
            "sessionName": "private session name", "autoCompactionEnabled": True,
            "messageCount": 5, "pendingMessageCount": 1,
        }
    return reply


def main():
    mode = sys.argv[1]
    log_path = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    if mode == "disconnect-before-write":
        return
    if mode == "stall-stdin":
        time.sleep(5)
        return
    first = None
    for line in sys.stdin.buffer:
        row = json.loads(line)
        if log_path:
            with log_path.open("ab") as stream:
                stream.write(line)
        assert set(row) == ({"id", "type", "message"} if row["type"] == "steer" else {"id", "type"})
        assert type(row["id"]) is str and row["type"] in {"steer", "abort", "get_state"}
        if mode == "disconnect-after-write":
            return
        if mode == "partial-frame":
            os.write(sys.stdout.fileno(), b'{"type":"response","id":')
            return
        if mode == "oversized-frame":
            os.write(sys.stdout.fileno(), b"{" + b"x" * (1 << 20))
            return
        if mode == "reorder":
            if first is None:
                first = row
                continue
            emit(ack(row))
            emit(ack(first))
            continue
        if mode == "native-error":
            emit({"type": "response", "id": row["id"], "command": row["type"],
                  "success": False, "error": "secret input /private/key private-session-id"})
            continue
        if mode == "events-only":
            emit({"type": "message_end", "id": row["id"], "message": {
                "role": "user", "content": row.get("message", ""),
            }})
            emit({"type": "agent_end", "messages": [], "willRetry": False})
            emit({"type": "agent_settled", "aborted": False})
            continue
        if mode in {"notification-count-overflow", "notification-byte-overflow"}:
            count = 132 if mode == "notification-count-overflow" else 14
            payload = "x" * (100_000 if mode == "notification-byte-overflow" else 1)
            for _ in range(count):
                emit({"type": "message_update", "privatePayload": payload})
        if mode == "events-before-ack":
            emit({"type": "tool_execution_start", "toolCallId": "private-child", "toolName": "bash",
                  "args": {"command": "secret command", "cwd": "/private/folder"}})
            emit({"type": "agent_end", "messages": [], "willRetry": False})
        if mode == "extension-ui":
            emit({"type": "extension_ui_request", "id": "private-dialog", "method": "confirm"})
            continue
        if mode == "late-ack":
            time.sleep(0.18)
        response = ack(row, disposition="handled" if mode == "handled" else "queued")
        if mode == "wrong-command":
            response["command"] = "abort" if row["type"] != "abort" else "steer"
        elif mode == "wrong-id":
            response["id"] = "unrequested-id"
        elif mode == "numeric-id":
            response["id"] = 1
        elif mode == "missing-id":
            response.pop("id")
        elif mode == "invalid-success":
            response["success"] = 1
        elif mode == "missing-disposition":
            response.pop("data", None)
        elif mode == "started-disposition":
            response["data"] = {"disposition": "started"}
        elif mode == "invalid-state":
            response["data"]["pendingMessageCount"] = True
        if mode in {"fragmented", "crlf"}:
            if row["type"] == "get_state":
                response["data"]["sessionName"] = "private\u2028session\u2029name"
            frame = json.dumps(response, ensure_ascii=False).encode("utf-8")
            frame += b"\r\n" if mode == "crlf" else b"\n"
            if mode == "fragmented":
                for byte in frame:
                    os.write(sys.stdout.fileno(), bytes([byte]))
            else:
                os.write(sys.stdout.fileno(), frame)
        else:
            emit(response)
        if mode == "duplicate-response":
            emit({"type": "response", "id": row["id"], "command": row["type"],
                  "success": False, "error": "must not replace first receipt"})
        if mode == "ack-then-disconnect":
            return
        if mode == "abort-queue":
            emit({"type": "queue_update", "steering": ["queued text"], "followUp": []})
            if row["type"] == "abort":
                emit({"type": "agent_end", "messages": [], "willRetry": False})
                emit({"type": "agent_start"})
                emit({"type": "agent_settled", "aborted": True})
                emit({"type": "tool_execution_end", "toolCallId": "late-child", "toolName": "bash",
                      "result": {"content": [{"type": "text", "text": "secret output"}]},
                      "isError": False})
        if mode == "malformed-after-ack":
            os.write(sys.stdout.fileno(), b"not json\n")


if __name__ == "__main__":
    main()
