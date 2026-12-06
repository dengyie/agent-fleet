"""hub/http/supervisor_routes.py — supervisor poll/receipt thin HTTP adapter.

Routes (spec §13):
  POST /api/supervisor/poll       Agent 主动拉取本机签名控制命令
  POST /api/supervisor/receipts   Agent 回传控制执行 receipts

Transport only: supervisor credential auth (machine-bound) → JSON parse →
``SupervisorService`` → unified bounded error shape.  The machine is the
authenticated ``g.supervisor_machine``, never a field from the Agent payload.
No raw exception/path/token ever leaves this module.
"""
from fleet_core.prompt_queue import QueueError
from flask import Blueprint, current_app, g, jsonify

from hub.application.supervisor_service import (
    SupervisorService,
    SupervisorServiceError,
)
from hub.infrastructure.adoption_repository import AdoptionRepositoryError
from hub.auth import require_operator, require_supervisor
from hub.http.errors import ApplicationError, error_response, get_request_id
from hub.http._common import json_object_or_error as _json_object

bp = Blueprint("supervisor", __name__)


@bp.post('/api/supervisor/model-configuration')
@require_supervisor
def model_configuration():
    data, err = _json_object()
    if err:
        return err
    try:
        if (set(data) != {'command_id'} or not isinstance(data['command_id'], str)
                or not 1 <= len(data['command_id']) <= 128):
            raise ApplicationError('invalid_request', '', 400)
        service = current_app.extensions['fleet']['services'].get('session_models')
        if service is None:
            raise ApplicationError('model_configuration_unavailable', '', 503)
        result = service.resolve(g.supervisor_machine, data['command_id'])
        response = jsonify({'configuration': result})
        response.headers['Cache-Control'] = 'no-store'
        return response
    except (ApplicationError, SupervisorServiceError) as exc:
        return error_response(ApplicationError(exc.code, exc.code, exc.status))


def _supervisor() -> SupervisorService:
    fleet = current_app.extensions.get("fleet", {})
    services = fleet.get("services", {})
    service = services.get("supervisor")
    if service is None:
        raise RuntimeError("supervisor service not wired")
    return service


@bp.route("/api/supervisor/poll", methods=["POST"])
@require_supervisor
def poll():
    data, err = _json_object()
    if err:
        return err
    machine = g.get("supervisor_machine", "")
    recovery = None
    try:
        options = {}
        if 'execution' in data:
            execution = data['execution']
            if (not isinstance(execution, dict) or set(execution) != {'schema', 'accept_turns'}
                    or type(execution['schema']) is not int or execution['schema'] != 1
                    or type(execution['accept_turns']) is not bool):
                raise SupervisorServiceError('invalid_execution_admission', '', 400)
            options = {'execution_schema': 1, 'accept_turns': execution['accept_turns']}
        queue = current_app.extensions['fleet']['services'].get('prompt_queue')
        if queue is not None and 'queue_observations' in data:
            queue.ingest_observations(machine, data['queue_observations'])
        if "adoption_recovery_after" in data:
            after = data["adoption_recovery_after"]
            if (not isinstance(after, str) or len(after) > 160
                    or any(not (c.isascii() and (c.isalnum() or c in "_-")) for c in after)):
                return error_response(ApplicationError("invalid_cursor", "", 400))
            adoptions = current_app.extensions["fleet"]["services"].get("adoptions")
            recovery = (adoptions.recover_for_machine(machine, after) if adoptions
                        else {"commands": [], "next_cursor": None})
        # Wait for the client to acknowledge all bindings before leasing
        # controls. A bridge failure must not consume a queued pause/stop.
        commands = [] if recovery and recovery["commands"] else _supervisor().poll(machine, **options)
    except QueueError as exc:
        return error_response(ApplicationError(exc.code, '', exc.status))
    except AdoptionRepositoryError:
        return error_response(ApplicationError("adoption_store", "", 503))
    except SupervisorServiceError as exc:
        return error_response(ApplicationError(
            code=exc.code, detail=exc.detail, status=exc.status))
    return jsonify({
        "ok": True,
        "commands": commands,
        **({'execution_schema': 1} if 'execution' in data else {}),
        **({"adoption_recovery": recovery} if recovery is not None else {}),
        "machine": machine,
        "request_id": get_request_id(),
    })


@bp.route("/api/supervisor/receipts", methods=["POST"])
@require_supervisor
def supervisor_receipts():
    data, err = _json_object()
    if err:
        return err
    machine = g.get("supervisor_machine", "")
    command_id = data.get("command_id") or ""
    status = data.get("status") or ""
    reason = str(data.get("reason") or "")[:120]
    try:
        receipt = _supervisor().receipt(
            command_id, status, reason, machine=machine)
    except SupervisorServiceError as exc:
        return error_response(ApplicationError(
            code=exc.code, detail=exc.detail, status=exc.status))
    return jsonify({
        "ok": True,
        "receipt": receipt,
        "request_id": get_request_id(),
    })


@bp.route("/api/supervisor/receipts/<command_id>", methods=["GET"])
@require_operator
def supervisor_receipt_status(command_id):
    """Operator read path for the receipt of a queued control command."""
    try:
        receipt = _supervisor().receipt_status(command_id)
    except SupervisorServiceError as exc:
        return error_response(ApplicationError(
            code=exc.code, detail=exc.detail, status=exc.status))
    return jsonify({
        "ok": True,
        "receipt": receipt,
        "request_id": get_request_id(),
    })


@bp.route('/api/sessions/<session_id>/control', methods=['POST'])
@require_operator
def api_session_control(session_id):
    from hub.application.session_service import SessionServiceError
    from hub.http._common import request_json
    try:
        sessions = current_app.extensions['fleet']['services'].get('sessions')
        if sessions is None:
            raise ApplicationError('session_unavailable', '', 503)
        data = request_json()
        if (not isinstance(data, dict) or set(data) - {'action', 'reason_code', 'payload', 'client_token'}
                or not isinstance(data.get('action'), str)
                or not isinstance(data.get('reason_code', 'operator_requested'), str)):
            raise ApplicationError('invalid_request', '无效的会话控制请求', 400)
        if 'client_token' in data and not isinstance(data['client_token'], str):
            raise ApplicationError('invalid_client_token', '', 400)
        result = sessions.control(session_id, action=data['action'], actor=g.operator,
            reason_code=data.get('reason_code', 'operator_requested'), payload=data.get('payload'),
            **({'client_token': data['client_token']} if 'client_token' in data else {}))
        return jsonify({**result, 'ok': True, 'action': data['action'], 'request_id': get_request_id()}), 202
    except ApplicationError as exc:
        return error_response(exc)
    except SessionServiceError as exc:
        return error_response(ApplicationError(exc.code, exc.detail, exc.status))
    except SupervisorServiceError as exc:
        return error_response(ApplicationError(exc.code, exc.detail, exc.status))


__all__ = ["bp"]
