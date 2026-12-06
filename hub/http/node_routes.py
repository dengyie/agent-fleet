"""Authenticated platform execution-node transport endpoints."""
from __future__ import annotations

import base64
import binascii
import hashlib
import re
from datetime import datetime, timezone
from typing import Any

from flask import Blueprint, current_app, g, jsonify, request

from hub.application.browser_artifact_service import (
    MAX_SCREENSHOT_BYTES,
    BrowserArtifactService,
    check_session_command,
    validate_screenshot_payload,
)
from hub.auth import require_platform_node
from hub.domain.capability import CapabilityError, CapabilityStoreError
from hub.http._common import json_object_or_empty as _body
from hub.http.errors import ApplicationError, error_response
from hub.infrastructure.browser_repository import BrowserRepositoryError
from hub.infrastructure.platform_db import PlatformRepositoryError
from hub.platform.artifacts import ArtifactError

bp = Blueprint("platform_nodes", __name__, url_prefix="/api/platform/v1/nodes")
_CLOSURE_PUBLICATION_FIELDS = frozenset({
    "closure_bytes", "closure_digest", "closure_size",
    "source_receipt_digest", "publication_state",
})
_CLOSURE_MAX_BYTES = 16384
_CLOSURE_MAX_BASE64_CHARS = ((_CLOSURE_MAX_BYTES + 2) // 3) * 4
_LOWER_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_EXECUTION_WITNESS_FIELDS = frozenset({
    "witness_bytes", "witness_digest", "witness_size", "receipt_digest",
})
_EXECUTION_WITNESS_MAX_BYTES = 24576
_EXECUTION_WITNESS_MAX_BASE64_CHARS = ((_EXECUTION_WITNESS_MAX_BYTES + 2) // 3) * 4


def _repo():
    repo = current_app.extensions.get("fleet", {}).get("platform_repository")
    if repo is None:
        raise ApplicationError("platform_store", "平台存储不可用", 503)
    return repo


def _delivery():
    service = current_app.extensions.get("fleet", {}).get("services", {}).get("platform_delivery")
    if service is None:
        raise ApplicationError("platform_store", "平台投递不可用", 503)
    return service


def _health():
    service = current_app.extensions.get("fleet", {}).get("services", {}).get("service_health")
    if service is None:
        raise ApplicationError("service_monitoring_unavailable", "服务监控不可用", 503)
    return service


def _browser_repo():
    repository = current_app.extensions.get("fleet", {}).get("repositories", {}).get("browser")
    if repository is None or not current_app.config.get("PLATFORM_BROWSER_ENABLED"):
        raise ApplicationError("browser_disabled", "浏览器能力未启用", 404)
    return repository


def _artifact_store():
    store = current_app.extensions.get("fleet", {}).get("services", {}).get("platform_artifacts")
    if store is None:
        raise ApplicationError("artifact_store", "文件存储不可用", 503)
    return store


def _bounded_number(value, name, *, default, minimum, maximum, integer=False):
    if value is None:
        return default
    try:
        parsed = int(value) if integer else float(value)
    except (TypeError, ValueError):
        raise ApplicationError("invalid_" + name, f"{name} 不合法", 400) from None
    if parsed < minimum or parsed > maximum:
        raise ApplicationError("invalid_" + name, f"{name} 不合法", 400)
    return parsed


def _closure_publication_kwargs(body: dict[str, Any]) -> dict[str, Any]:
    """Validate the optional wire envelope and return repository-shaped fields."""
    if "closure_publication" not in body:
        return {}
    envelope = body["closure_publication"]
    if type(envelope) is not dict or set(envelope) != _CLOSURE_PUBLICATION_FIELDS:
        raise ApplicationError("invalid_closure_publication", "closure_publication 字段不合法", 400)

    encoded = envelope["closure_bytes"]
    if type(encoded) is not str or not encoded or len(encoded) > _CLOSURE_MAX_BASE64_CHARS:
        raise ApplicationError("invalid_closure_publication", "closure_publication 字段不合法", 400)
    try:
        closure_bytes = base64.b64decode(encoded, validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError):
        raise ApplicationError("invalid_closure_publication", "closure_publication 字段不合法", 400) from None
    if (not 1 <= len(closure_bytes) <= _CLOSURE_MAX_BYTES
            or base64.b64encode(closure_bytes).decode("ascii") != encoded):
        raise ApplicationError("invalid_closure_publication", "closure_publication 字段不合法", 400)

    closure_digest = envelope["closure_digest"]
    source_receipt_digest = envelope["source_receipt_digest"]
    closure_size = envelope["closure_size"]
    publication_state = envelope["publication_state"]
    if (type(closure_digest) is not str or _LOWER_SHA256.fullmatch(closure_digest) is None
            or hashlib.sha256(closure_bytes).hexdigest() != closure_digest
            or type(source_receipt_digest) is not str
            or _LOWER_SHA256.fullmatch(source_receipt_digest) is None
            or type(closure_size) is not int or type(closure_size) is bool
            or not 1 <= closure_size <= _CLOSURE_MAX_BYTES or closure_size != len(closure_bytes)
            or type(publication_state) is not str
            or publication_state not in {"published", "unknown"}):
        raise ApplicationError("invalid_closure_publication", "closure_publication 字段不合法", 400)
    return {
        "closure_bytes": closure_bytes,
        "closure_digest": closure_digest,
        "closure_size": closure_size,
        "source_receipt_digest": source_receipt_digest,
        "publication_state": publication_state,
    }


def _execution_witness_kwargs(body: dict[str, Any]) -> dict[str, Any]:
    """Validate the fixed-test execution witness transport envelope.

    The envelope is deliberately transport-only.  The authenticated receipt
    writer re-parses the canonical bytes and binds them to the terminal
    journal receipt inside its original ``BEGIN IMMEDIATE`` transaction.
    """
    if "execution_witness" not in body:
        return {}
    envelope = body["execution_witness"]
    if type(envelope) is not dict or set(envelope) != _EXECUTION_WITNESS_FIELDS:
        raise ApplicationError("invalid_execution_witness", "execution_witness 字段不合法", 400)
    encoded = envelope["witness_bytes"]
    if (type(encoded) is not str or not encoded
            or len(encoded) > _EXECUTION_WITNESS_MAX_BASE64_CHARS):
        raise ApplicationError("invalid_execution_witness", "execution_witness 字段不合法", 400)
    try:
        witness_bytes = base64.b64decode(encoded, validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError):
        raise ApplicationError("invalid_execution_witness", "execution_witness 字段不合法", 400) from None
    if (not 1 <= len(witness_bytes) <= _EXECUTION_WITNESS_MAX_BYTES
            or base64.b64encode(witness_bytes).decode("ascii") != encoded):
        raise ApplicationError("invalid_execution_witness", "execution_witness 字段不合法", 400)
    witness_digest = envelope["witness_digest"]
    receipt_digest = envelope["receipt_digest"]
    witness_size = envelope["witness_size"]
    if (type(witness_digest) is not str or _LOWER_SHA256.fullmatch(witness_digest) is None
            or hashlib.sha256(witness_bytes).hexdigest() != witness_digest
            or type(receipt_digest) is not str or _LOWER_SHA256.fullmatch(receipt_digest) is None
            or type(witness_size) is not int or type(witness_size) is bool
            or not 1 <= witness_size <= _EXECUTION_WITNESS_MAX_BYTES
            or witness_size != len(witness_bytes)):
        raise ApplicationError("invalid_execution_witness", "execution_witness 字段不合法", 400)
    return {
        "execution_witness_bytes": witness_bytes,
        "execution_witness_digest": witness_digest,
        "execution_witness_size": witness_size,
        "execution_witness_receipt_digest": receipt_digest,
    }


def _call(fn):
    try:
        return fn()
    except ApplicationError as exc:
        return error_response(exc)
    except CapabilityError as exc:
        return error_response(ApplicationError(exc.code, "能力报告不合法", 400))
    except CapabilityStoreError as exc:
        status = {"credential_revoked": 409, "offer_revision_conflict": 409,
                  "report_clock_regressed": 409, "node_unregistered": 404}.get(exc.code, 503)
        return error_response(ApplicationError(exc.code, "能力目录不可用或报告冲突", status))
    except (PlatformRepositoryError, BrowserRepositoryError, ArtifactError) as exc:
        status = {
            "invalid_node_status": 400, "node_not_found": 404,
            "artifact_ticket_invalid": 403, "artifact_ticket_scope": 403,
            "artifact_ticket_expired": 409, "artifact_upload_in_progress": 409,
            "artifact_idempotency_conflict": 409, "artifact_ticket_state": 409,
            "artifact_lease_mismatch": 409, "artifact_lease_expired": 409,
            "artifact_command_expired": 409,
            "invalid_content_type": 415, "invalid_png": 415, "artifact_too_large": 413,
            "session_scope": 409, "frame_scope": 409, "frame_dimensions": 415,
            "invalid_hash": 400, "invalid_size": 400,
        }.get(exc.code, 503)
        detail = {
            "invalid_node_status": "节点状态不合法", "node_not_found": "节点不存在",
            "artifact_ticket_invalid": "上传票据无效", "artifact_ticket_scope": "上传票据作用域不匹配",
            "artifact_ticket_expired": "上传票据已过期", "artifact_upload_in_progress": "上传正在进行",
            "artifact_idempotency_conflict": "上传幂等键冲突", "artifact_ticket_state": "上传票据状态不合法",
            "artifact_lease_mismatch": "命令租约不匹配", "artifact_lease_expired": "命令租约已过期",
            "artifact_command_expired": "命令已过期",
            "invalid_content_type": "文件类型不合法", "invalid_png": "PNG 图像头不合法",
            "artifact_too_large": "文件超出大小限制", "session_scope": "浏览器会话作用域不匹配",
            "frame_scope": "画面事件作用域不匹配", "frame_dimensions": "画面尺寸超出限制",
            "invalid_hash": "文件校验值不合法", "invalid_size": "文件大小不合法",
        }.get(exc.code, "平台存储不可用")
        return error_response(ApplicationError(exc.code, detail, status))


@bp.post("/poll")
@require_platform_node
def poll():
    def _poll():
        body = _body()
        worker_id = body.get("worker_id") or g.platform_node_id
        if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 128:
            raise ApplicationError("invalid_worker", "worker_id 不合法", 400)
        limit = _bounded_number(body.get("limit"), "limit", default=20, minimum=1, maximum=100, integer=True)
        lease_s = _bounded_number(body.get("lease_s"), "lease_s", default=60.0, minimum=1.0, maximum=3600.0)
        rows = _delivery().poll(
            g.platform_node_id, worker_id, owner_id=g.platform_node_owner,
            limit=limit, lease_s=lease_s,
            credential_fingerprint=g.platform_node_credential_fingerprint,
        )
        safe = []
        for row in rows:
            safe.append({key: row.get(key) for key in (
                "command_id", "target_node", "action", "resource_id",
                "arguments", "retry_class", "expires_at", "args_hash",
                "run_id", "grant_id", "signature",
            )})
        return jsonify({"ok": True, "node_id": g.platform_node_id, "commands": safe,
                        "command_control_version": 1})
    return _call(_poll)


@bp.post('/commands/control')
@require_platform_node
def command_control():
    def _control():
        body = _body()
        command_id, worker_id = body.get('command_id'), body.get('worker_id')
        if not isinstance(command_id, str) or not command_id or len(command_id) > 128:
            raise ApplicationError('invalid_command', '命令标识不合法', 400)
        if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 128:
            raise ApplicationError('invalid_worker', 'worker_id 不合法', 400)
        lease_s = _bounded_number(body.get('lease_s'), 'lease_s', default=15.0, minimum=1.0, maximum=3600.0)
        control = _delivery().renew_command(command_id, worker_id, owner_id=g.platform_node_owner,
            node_id=g.platform_node_id, lease_s=lease_s,
            credential_fingerprint=g.platform_node_credential_fingerprint)
        return jsonify({'ok': True, 'control': control})
    return _call(_control)


@bp.post("/receipts")
@require_platform_node
def receipt():
    def _receipt():
        body = _body()
        command_id = body.get("command_id")
        status = body.get("status")
        if not isinstance(command_id, str) or not command_id or not isinstance(status, str):
            raise ApplicationError("invalid_receipt", "回执字段不完整", 400)
        result = body.get("result")
        if result is not None and not isinstance(result, dict):
            raise ApplicationError("invalid_receipt", "result 必须是对象", 400)
        journal_receipt = body.get("journal_receipt")
        if journal_receipt is not None and not isinstance(journal_receipt, dict):
            raise ApplicationError("invalid_receipt", "journal_receipt 必须是对象", 400)
        closure_publication = _closure_publication_kwargs(body)
        execution_witness = _execution_witness_kwargs(body)
        worker_id = body.get("worker_id")
        if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 128:
            raise ApplicationError("invalid_worker", "worker_id 不合法", 400)
        row = _delivery().receipt(
            command_id, status, result=result or {}, worker_id=worker_id,
            owner_id=g.platform_node_owner, node_id=g.platform_node_id,
            credential_fingerprint=g.platform_node_credential_fingerprint,
            credential_digest=getattr(g, "platform_node_credential_digest", None),
            journal_receipt=journal_receipt,
            **execution_witness,
            **closure_publication,
        )
        current_app.extensions['fleet']['services']['plugins'].record_receipt(
            g.platform_node_owner, g.platform_node_id, row,
            credential_fingerprint=g.platform_node_credential_fingerprint)
        return jsonify({"ok": True, "receipt": {
            "command_id": row["command_id"], "status": row["status"],
            "result": row.get("result"),
        }})
    return _call(_receipt)


@bp.post('/plugins')
@require_platform_node
def report_plugins():
    from hub.http.plugin_routes import invoke, service
    def call():
        body = _body()
        service().report(g.platform_node_owner, g.platform_node_id, body.get('plugins'),
                         credential_fingerprint=g.platform_node_credential_fingerprint)
        return jsonify(ok=True)
    return invoke(call)


def _browser_session_command(command_id, worker_id, action, session_id=None):
    if not isinstance(command_id, str) or not command_id:
        raise ApplicationError("invalid_command", "command_id 不合法", 400)
    if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 128:
        raise ApplicationError("invalid_worker", "worker_id 不合法", 400)
    return check_session_command(
        _delivery().repository.get(command_id), owner_id=g.platform_node_owner,
        node_id=g.platform_node_id, worker_id=worker_id, action=action,
        session_id=session_id,
    )


@bp.post("/browser-sessions")
@require_platform_node
def register_browser_session():
    def _register():
        _browser_repo()
        body = _body()
        session_id = body.get("session_id")
        backend = body.get("backend", "cdp_local")
        if not isinstance(session_id, str) or not 16 <= len(session_id) <= 128:
            raise ApplicationError("invalid_session", "session_id 不合法", 400)
        if backend != "cdp_local":
            raise ApplicationError("invalid_backend", "浏览器 backend 不合法", 400)
        command = _browser_session_command(
            body.get("command_id"), body.get("worker_id"), "tool.browser.open")
        workspace_id = command.get("resource_id")
        run_id = command.get("run_id")
        if not isinstance(workspace_id, str) or not isinstance(run_id, str):
            raise ApplicationError("browser_session_scope", "会话作用域不可用", 409)
        repo = _browser_repo()
        existing = repo.get_session(g.platform_node_owner, session_id)
        if existing is not None:
            if (existing["workspace_id"], existing["run_id"], existing["node_id"], existing["backend"]) != (
                    workspace_id, run_id, g.platform_node_id, backend):
                raise ApplicationError("browser_session_scope", "会话作用域不匹配", 409)
            if existing["state"] != "open":
                raise ApplicationError("browser_session_terminal", "浏览器会话已结束", 409)
            return jsonify({"ok": True, "session": existing})
        session = repo.create_session(
            g.platform_node_owner, workspace_id=workspace_id, run_id=run_id,
            node_id=g.platform_node_id, profile_id="ephemeral", backend=backend,
            session_id=session_id,
        )
        return jsonify({"ok": True, "session": session})
    return _call(_register)


@bp.post("/browser-sessions/<session_id>/close")
@require_platform_node
def close_browser_session(session_id):
    def _close():
        _browser_repo()
        body = _body()
        command = _browser_session_command(
            body.get("command_id"), body.get("worker_id"), "tool.browser.close", session_id)
        session = _browser_repo().get_session(g.platform_node_owner, session_id)
        if session is None:
            raise ApplicationError("session_not_found", "浏览器会话不存在", 404)
        if session["node_id"] != g.platform_node_id or session["run_id"] != command.get("run_id"):
            raise ApplicationError("browser_session_scope", "会话作用域不匹配", 409)
        closed = _browser_repo().close_session(g.platform_node_owner, session_id)
        return jsonify({"ok": True, "session": closed})
    return _call(_close)


@bp.post("/browser-artifact-tickets")
@require_platform_node
def issue_browser_artifact_ticket():
    def _issue():
        body = _body()
        command_id = body.get("command_id")
        idempotency_key = body.get("idempotency_key")
        worker_id = body.get("worker_id")
        if not isinstance(command_id, str) or not command_id:
            raise ApplicationError("invalid_command", "command_id 不合法", 400)
        if not isinstance(idempotency_key, str) or not idempotency_key:
            raise ApplicationError("invalid_idempotency_key", "幂等键不合法", 400)
        if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 128:
            raise ApplicationError("invalid_worker", "worker_id 不合法", 400)
        command = _delivery().repository.get(command_id)
        if not command or command.get("owner_id") != g.platform_node_owner:
            raise ApplicationError("command_not_found", "命令不存在", 404)
        if command.get("target_node") != g.platform_node_id:
            raise ApplicationError("node_mismatch", "命令不属于该节点", 403)
        if command.get("action") != "tool.browser.screenshot":
            raise ApplicationError("artifact_command_required", "仅允许 screenshot 命令上传", 400)
        now = __import__("time").time()
        if command.get("status") not in {"leased", "accepted", "running"}:
            raise ApplicationError("artifact_command_state", "命令不在可上传状态", 409)
        if command.get("lease_owner") != worker_id:
            raise ApplicationError("artifact_lease_mismatch", "命令租约不匹配", 409)
        if not command.get("lease_until") or float(command["lease_until"]) <= now:
            raise ApplicationError("artifact_lease_expired", "命令租约已过期", 409)
        if not command.get("expires_at") or float(command["expires_at"]) <= now:
            raise ApplicationError("artifact_command_expired", "命令已过期", 409)
        run_id = command.get("run_id")
        arguments = command.get("arguments") or {}
        session_id = arguments.get("session_id") if isinstance(arguments, dict) else None
        if not isinstance(session_id, str) or not session_id:
            raise ApplicationError("artifact_scope_unavailable", "浏览器会话作用域不可用", 409)
        workspace_id = command.get("resource_id")
        if not isinstance(run_id, str) or not isinstance(workspace_id, str):
            raise ApplicationError("artifact_scope_unavailable", "命令作用域不可用", 409)
        expires_at = min(float(command.get("expires_at") or 0), __import__("time").time() + 300.0)
        ticket = _browser_repo().issue_artifact_ticket(
            g.platform_node_owner, workspace_id=workspace_id, run_id=run_id,
            node_id=g.platform_node_id, command_id=command_id,
            expires_at=expires_at, idempotency_key=idempotency_key,
            session_id=session_id,
            capture_frame=(current_app.extensions.get("fleet", {}).get(
                "repositories", {}).get("execution_windows") is not None),
        )
        if ticket.get("state") == "consumed" and ticket.get("artifact_id"):
            artifact = _artifact_store().get(
                g.platform_node_owner, workspace_id, ticket["artifact_id"])
            if artifact is None:
                raise ArtifactError("artifact_not_found")
            ticket = dict(ticket)
            ticket["artifact"] = artifact
        return jsonify({"ok": True, "ticket": ticket})
    return _call(_issue)


@bp.post("/browser-artifact-tickets/<ticket_id>/content")
@require_platform_node
def upload_browser_artifact(ticket_id):
    def _upload():
        # 传输层：上传头、Content-Length 与有界读取；业务编排在 BrowserArtifactService。
        token = request.headers.get("X-Platform-Artifact-Upload-Token", "")
        command_id = request.headers.get("X-Platform-Command-ID", "")
        worker_id = request.headers.get("X-Platform-Worker-ID", "")
        idempotency_key = request.headers.get("X-Platform-Artifact-Idempotency-Key", "")
        if not token or not command_id or not worker_id or not idempotency_key:
            raise ApplicationError("invalid_upload_headers", "上传凭据不完整", 400)
        content_length = request.content_length
        if content_length is not None and content_length > MAX_SCREENSHOT_BYTES:
            raise ApplicationError("artifact_too_large", "文件超出大小限制", 413)
        raw = request.stream.read(MAX_SCREENSHOT_BYTES + 1)
        if not isinstance(raw, bytes):
            raise ApplicationError("invalid_upload", "上传内容不合法", 400)
        validate_screenshot_payload(request.headers.get("Content-Type", ""), raw)
        service = BrowserArtifactService(
            browser_repository=_browser_repo(),
            command_repository=_delivery().repository,
            artifact_store=_artifact_store(),
            execution_windows=current_app.extensions.get("fleet", {}).get(
                "repositories", {}).get("execution_windows"),
        )
        artifact = service.upload_screenshot(
            ticket_id, owner_id=g.platform_node_owner, node_id=g.platform_node_id,
            token=token, command_id=command_id, worker_id=worker_id,
            idempotency_key=idempotency_key, raw=raw,
        )
        return jsonify({"ok": True, "artifact": artifact})
    return _call(_upload)


@bp.post("/heartbeat")
@require_platform_node
def heartbeat():
    def _heartbeat():
        body = _body()
        status = body.get("status", "online")
        row = _repo().record_node_heartbeat(
            g.platform_node_owner, g.platform_node_id, status=status,
        )
        return jsonify({"ok": True, "node": {
            "node_id": row["node_id"], "status": row["status"],
            "last_seen_at": row["last_seen_at"],
        }})
    return _call(_heartbeat)


@bp.post("/health-evidence")
@require_platform_node
def health_evidence():
    def _ingest():
        body = _body()
        return jsonify(_health().node_evidence(g.platform_node_owner, g.platform_node_id, body))
    return _call(_ingest)


__all__ = ["bp"]


@bp.post("/capability-offers")
@require_platform_node
def capability_offer() -> Any:
    def _report() -> Any:
        fleet = current_app.extensions.get("fleet", {})
        repository = fleet.get("repositories", {}).get("capabilities")
        if not current_app.config.get("PLATFORM_CAPABILITY_ROUTING_ENABLED") or repository is None:
            raise ApplicationError("capability_disabled", "能力目录未启用", 404)
        if not request.is_json:
            raise ApplicationError("invalid_json", "请求体必须是 JSON 对象", 400)
        if request.content_length is not None and request.content_length > 65536:
            raise ApplicationError("offer_too_large", "能力报告超出大小限制", 413)
        raw = request.stream.read(65537)
        if len(raw) > 65536:
            raise ApplicationError("offer_too_large", "能力报告超出大小限制", 413)
        offer = repository.record_offer(g.platform_node_owner, g.platform_node_id, raw,
            credential_fingerprint=g.platform_node_credential_fingerprint, now=fleet["capability_clock"]())
        receipt: dict[str, str | int] = {"node_id": g.platform_node_id, "offer_revision": offer.offer_revision,
            "received_at": datetime.fromtimestamp(offer.received_at, timezone.utc).isoformat().replace("+00:00", "Z")}
        return jsonify({"ok": True, "offer": receipt})
    return _call(_report)
