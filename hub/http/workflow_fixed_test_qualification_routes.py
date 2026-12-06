"""Authenticated HTTP transport for the reader-23 qualification authority.

The two blueprints are deliberately independent so the root route registry can
register the operator and platform-node authentication domains separately.
"""
from __future__ import annotations

import functools
from urllib.parse import urlsplit

from flask import Blueprint, current_app, g, jsonify, request

from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.json import decode_snapshot
from hub.application.workflow_fixed_test_qualification import (
    WorkflowFixedTestQualificationServiceError,
)
from hub.auth import require_operator, require_platform_node
from hub.http.errors import ApplicationError, error_response
from hub.infrastructure.workflow_fixed_test_qualification_repository import (
    WorkflowFixedTestQualificationRepositoryError,
)
from hub.infrastructure.workflow_repository import WorkflowRepositoryError

_GATE = "PLATFORM_WORKFLOW_FIXED_TEST_QUALIFICATION_ENABLED"
_MACHINE_HEADERS = (
    "X-Agent-Fleet-Token", "X-Runner-Credential", "X-Supervisor-Credential",
    "X-Platform-Node-Credential", "Authorization",
)
_MAX_BODY = 65536

operator_bp = Blueprint(
    "workflow_fixed_test_qualification_operator", __name__,
    url_prefix="/api/platform/v1/workflow-fixed-test-qualifications",
)
node_bp = Blueprint(
    "workflow_fixed_test_qualification_node", __name__,
    url_prefix="/api/platform/v1/nodes",
)


def _origin(value: str):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username or parsed.password or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment):
            return None
        return parsed.scheme, parsed.hostname.lower(), parsed.port or (443 if parsed.scheme == "https" else 80)
    except (TypeError, ValueError):
        return None


def _error(code: str, status: int = 400):
    return error_response(ApplicationError(code, "", status))


def _service():
    service = current_app.extensions.get("fleet", {}).get("services", {}).get(
        "workflow_fixed_test_qualification")
    if service is None:
        raise ApplicationError("workflow_fixed_test_qualification_unavailable", "", 503)
    return service


def _enabled():
    if current_app.config.get(_GATE) is not True:
        return _error("not_found", 404)
    return None


def _body(expected: frozenset[str]):
    if not request.is_json:
        raise ApplicationError("invalid_json", "", 400)
    try:
        raw = request.stream.read(_MAX_BODY + 1)
    except (OSError, ValueError):
        raise ApplicationError("invalid_json", "", 400) from None
    try:
        value = decode_snapshot(raw, max_bytes=_MAX_BODY)
    except WorkflowValidationError as exc:
        status = 413 if exc.code == "json_too_large" else 400
        raise ApplicationError(exc.code, "", status) from None
    if set(value) != expected:
        raise ApplicationError("invalid_workflow_fixed_test_qualification_request", "", 400)
    return value


def _operator_boundary():
    disabled = _enabled()
    if disabled is not None:
        return disabled
    if any(name in request.headers for name in _MACHINE_HEADERS):
        return _error("unauthorized", 401)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        expected = current_app.config.get("ACCOUNT_ORIGIN") or request.host_url
        supplied = request.headers.get("Origin", "")
        if (_origin(supplied) is None or _origin(supplied) != _origin(expected)
                or request.headers.get("Sec-Fetch-Site") == "cross-site"):
            return _error("invalid_origin", 403)
    return None


def _node_boundary():
    disabled = _enabled()
    if disabled is not None:
        return disabled
    # A Node route is its own authentication domain. Operator/machine headers
    # are left to require_platform_node, which never falls back to operator.
    return None


def _invoke(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except ApplicationError as exc:
            return error_response(exc)
        except WorkflowFixedTestQualificationServiceError as exc:
            return error_response(exc)
        except WorkflowFixedTestQualificationRepositoryError as exc:
            code = exc.code
            status = 409 if code.endswith(("_conflict", "_inactive", "_stale", "_missing")) else 503
            if code.startswith("invalid_"):
                status = 400
            return error_response(ApplicationError(code, "", status))
        except WorkflowRepositoryError as exc:
            return error_response(ApplicationError(exc.code, "", 503))
        except WorkflowValidationError as exc:
            return error_response(ApplicationError(exc.code, "", 400))
    return wrapped


@operator_bp.before_request
def operator_boundary():
    return _operator_boundary()


@node_bp.before_request
def node_boundary():
    return _node_boundary()


@operator_bp.after_request
def operator_no_store(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@node_bp.after_request
def node_no_store(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@operator_bp.post("/registrations")
@require_operator
@_invoke
def register():
    return jsonify({"ok": True, "qualification": _service().register(
        g.operator, _body(frozenset({"registration", "qualification_policy", "expected_issuer"}))),
        "execution_authorized": False}), 201


@operator_bp.post("/registrations/<registration_id>/replace")
@require_operator
@_invoke
def replace(registration_id: str):
    return jsonify({"ok": True, "qualification": _service().replace(
        g.operator, registration_id,
        _body(frozenset({"registration", "qualification_policy", "expected_issuer"}))),
        "execution_authorized": False}), 201


@operator_bp.post("/registrations/<registration_id>/revoke")
@require_operator
@_invoke
def revoke(registration_id: str):
    body = _body(frozenset({"workspace_id", "reason"}))
    _service().revoke(g.operator, registration_id, body["workspace_id"], body["reason"])
    return jsonify({"ok": True, "qualification": {
        "registration_id": registration_id,
        "lifecycle": "revoked",
        "execution_authorized": False,
    }, "execution_authorized": False})


@node_bp.post("/fixed-test-qualifications/<registration_id>/observations")
@require_platform_node
@_invoke
def observe(registration_id: str):
    result = _service().observe(
        registration_id=registration_id,
        owner_id=g.platform_node_owner,
        node_id=g.platform_node_id,
        credential_fingerprint=g.platform_node_credential_fingerprint,
        values=_body(frozenset({"registration", "issuer_id", "qualification"})),
    )
    return jsonify({"ok": True, "observation": result, "execution_authorized": False}), 201


__all__ = ["node_bp", "operator_bp"]
