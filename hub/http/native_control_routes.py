"""Strict transport for source-authorized input and machine-bound receipts."""
from flask import Blueprint, current_app, g, jsonify, request

from fleet_core.runtime_input import (
    RuntimeInputError, validate_interrupt_payload, validate_steering_payload,
)
from fleet_core.prompt_queue import QueueError
from hub.application.supervisor_service import SupervisorServiceError
from hub.auth import require_operator, require_supervisor
from hub.domain.runtime_input import identifier, validate_request_id, validate_token
from hub.http._common import request_json
from hub.http.errors import ApplicationError, error_payload, error_response, get_request_id


bp = Blueprint('native_control', __name__)


def _service():
    service = current_app.extensions['fleet']['services'].get('runtime_input')
    if service is None:
        raise RuntimeInputError('runtime_input_unavailable', 503)
    return service


def _body():
    # Recovery tokens are POST-body values only; a query can never change
    # native scope or accidentally enter a normal URL/access-log workflow.
    if request.args:
        raise RuntimeInputError('invalid_payload')
    return request_json()


def _submission(operation):
    raw = _body()
    required = {'client_token', 'expected_runtime_generation'}
    if operation == 'steer':
        required.add('text')
    if type(raw) is not dict or set(raw) != required:
        raise RuntimeInputError('invalid_payload')
    validate_token(raw['client_token'])
    payload = {key: value for key, value in raw.items() if key != 'client_token'}
    payload['request_id'] = 'syntax_only'
    (validate_steering_payload if operation == 'steer' else validate_interrupt_payload)(payload)
    return raw


def _respond(call, *, receipt=False, field=None, status=200):
    try:
        value = call()
        result = {'receipt': value} if receipt else {field: value} if field else value
        # The durable ri_ request identity lives inside receipt/permit. This
        # top-level id correlates only this transport attempt.
        return jsonify({**result, 'request_id': get_request_id()}), status
    except (RuntimeInputError, SupervisorServiceError) as exc:
        return error_response(ApplicationError(exc.code, '', exc.status))
    except QueueError as exc:
        value = error_payload(ApplicationError(exc.code, '', exc.status))
        if exc.retry_after is not None:
            value['retry_after'] = exc.retry_after
        response = jsonify(value)
        if exc.retry_after is not None:
            response.headers['Retry-After'] = str(exc.retry_after)
        return response, exc.status
    except ApplicationError as exc:
        return error_response(exc)


@bp.post('/api/sessions/<session_id>/steering')
@require_operator
def steering(session_id):
    def submit():
        raw = _submission('steer')
        return _service().submit(g.operator, session_id, 'steer', raw)
    return _respond(submit, receipt=True, status=202)


@bp.post('/api/sessions/<session_id>/interrupt')
@require_operator
def interrupt(session_id):
    def submit():
        raw = _submission('interrupt')
        return _service().submit(g.operator, session_id, 'interrupt', raw)
    return _respond(submit, receipt=True, status=202)


@bp.post('/api/sessions/<session_id>/runtime-input/operations/lookup')
@require_operator
def lookup(session_id):
    def find():
        raw = _body()
        if type(raw) is not dict or set(raw) != {'client_token'}:
            raise RuntimeInputError('invalid_payload')
        validate_token(raw['client_token'])
        return _service().lookup(g.operator, session_id, raw['client_token'])
    return _respond(find, receipt=True)


def _fallback_body(request_id):
    validate_request_id(request_id)
    raw = _body()
    if type(raw) is not dict or set(raw) != {'client_token'}:
        raise RuntimeInputError('invalid_payload')
    validate_token(raw['client_token'])
    return raw


@bp.post('/api/sessions/<session_id>/runtime-input/<request_id>/queue-fallback')
@require_operator
def queue_fallback(session_id, request_id):
    return _respond(lambda: _service().queue_fallback(g.operator, session_id,
        request_id, _fallback_body(request_id)), status=202)


@bp.post('/api/sessions/<session_id>/runtime-input/<request_id>/queue-fallback/lookup')
@require_operator
def lookup_queue_fallback(session_id, request_id):
    return _respond(lambda: _service().lookup_queue_fallback(g.operator, session_id,
        request_id, _fallback_body(request_id)))


@bp.post('/api/supervisor/runtime-input/observations')
@require_supervisor
def observations():
    return _respond(lambda: _service().ingest_observations(g.supervisor_machine, _body()))


@bp.post('/api/supervisor/runtime-input/authorize')
@require_supervisor
def authorize():
    def permit():
        raw = _body()
        if type(raw) is not dict or set(raw) != {'command_id'} or not identifier(raw['command_id']):
            raise RuntimeInputError('invalid_payload')
        return _service().authorize_dispatch(g.supervisor_machine, raw['command_id'])
    return _respond(permit, field='permit')


@bp.post('/api/supervisor/runtime-input/outcomes')
@require_supervisor
def outcomes():
    return _respond(lambda: _service().record_outcome(g.supervisor_machine, _body()), receipt=True)
