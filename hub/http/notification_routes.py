"""Strict owner-scoped transport for durable Workbench notifications."""
from __future__ import annotations

from functools import wraps

from flask import Blueprint, current_app, g, jsonify, request

from hub.application.errors import ApplicationError
from hub.auth import require_operator
from hub.domain.notifications import NotificationError, NotificationPreferences
from hub.http.errors import error_response

bp = Blueprint('workbench_notifications', __name__, url_prefix='/api/workbench')
_PREFERENCE_FIELDS = frozenset({
    'enabled', 'preview', 'notice_classes', 'muted_sources', 'quiet_enabled',
    'quiet_start_minute', 'quiet_end_minute', 'timezone',
})
_MACHINE_HEADERS = (
    'X-Agent-Fleet-Token', 'X-Runner-Credential', 'X-Supervisor-Credential',
    'X-Platform-Node-Credential',
)
_MAX_BODY = 32768


def _service():
    return current_app.extensions['fleet']['services']['notifications']


def _query(allowed=()):
    if (len(request.query_string) > 4096
            or set(request.args) - set(allowed)
            or any(len(request.args.getlist(key)) != 1 for key in request.args)):
        raise NotificationError('invalid_notification_query')


def _body():
    if not request.is_json:
        raise NotificationError('invalid_notification_json', 415)
    if request.content_length is not None and request.content_length > _MAX_BODY:
        raise NotificationError('invalid_notification_json', 413)
    # A missing Content-Length must not turn this bounded endpoint into an
    # unbounded JSON read. No other notification hook consumes this stream.
    raw = request.stream.read(_MAX_BODY + 1)
    if len(raw) > _MAX_BODY:
        raise NotificationError('invalid_notification_json', 413)
    try:
        from hub.infrastructure.notification_codec import parse_json
        value = parse_json(raw.decode('utf-8'))
        stack = [(value, 1)]
        while stack:
            item, depth = stack.pop()
            if depth > 128:
                raise ValueError()
            if type(item) is dict:
                stack.extend((child, depth + 1) for child in item.values())
            elif type(item) is list:
                stack.extend((child, depth + 1) for child in item)
        if type(value) is not dict:
            raise ValueError()
        return value
    except (UnicodeError, ValueError, RecursionError, TypeError):
        raise NotificationError('invalid_notification_json') from None


def _shape(value, fields):
    if type(value) is not dict or set(value) != set(fields):
        raise NotificationError('invalid_notification_request')


def _call(operation):
    try:
        # require_operator has already established the current request actor.
        # This is a stale-browser precondition, never an authority source.
        if request.headers.get('X-Expected-Operator') != g.operator:
            raise NotificationError('notification_identity_changed', 409)
        return jsonify(operation())
    except NotificationError as exc:
        return error_response(ApplicationError(exc.code, '', exc.status))


def _reject_machine(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if any(request.headers.get(header) for header in _MACHINE_HEADERS):
            return error_response(ApplicationError('unauthorized', '', 401))
        return view(*args, **kwargs)
    return wrapper


@bp.after_request
def no_store(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.get('/notification-capabilities')
@_reject_machine
@require_operator
def capabilities():
    def read():
        _query()
        _service()._actor(g.operator)
        worker = current_app.extensions['fleet']['services'].get('notification_worker')
        result = {
            'enabled': True,
            'dispatch_enabled': worker is not None,
            'public_key': worker.transport.public_key if worker is not None else None,
        }
        _service()._actor(g.operator)
        return result
    return _call(read)


@bp.get('/notification-preferences')
@_reject_machine
@require_operator
def get_preferences():
    return _call(lambda: (_query(), _service().read_preferences(g.operator))[1])


@bp.post('/notification-preferences')
@_reject_machine
@require_operator
def save_preferences():
    def write():
        _query()
        body = _body()
        _shape(body, ('client_token', 'expected_revision', 'preferences'))
        _shape(body['preferences'], _PREFERENCE_FIELDS)
        from hub.infrastructure.notification_codec import validate_preferences
        try:
            preferences = NotificationPreferences(g.operator, **{
                key: tuple(body['preferences'][key]) if key in ('notice_classes', 'muted_sources')
                and type(body['preferences'][key]) is list else body['preferences'][key]
                for key in _PREFERENCE_FIELDS
            })
            validate_preferences(preferences)
        except NotificationError:
            raise NotificationError('invalid_notification_preferences') from None
        return _service().save(g.operator, client_token=body['client_token'],
            expected_revision=body['expected_revision'], preferences=preferences)
    return _call(write)


@bp.get('/notification-devices')
@_reject_machine
@require_operator
def get_devices():
    return _call(lambda: (_query(), _service().read_devices(g.operator))[1])


@bp.post('/notification-devices/<device_id>/bind')
@_reject_machine
@require_operator
def bind_device(device_id):
    def write():
        _query()
        body = _body()
        _shape(body, ('client_token', 'expected_revision', 'subscription'))
        return _service().bind(g.operator, device_id,
            client_token=body['client_token'], expected_revision=body['expected_revision'],
            subscription=body['subscription'])
    return _call(write)


@bp.post('/notification-devices/<device_id>/revoke')
@_reject_machine
@require_operator
def revoke_device(device_id):
    def write():
        _query()
        body = _body()
        _shape(body, ('client_token', 'expected_revision'))
        return _service().revoke(g.operator, device_id,
            client_token=body['client_token'], expected_revision=body['expected_revision'])
    return _call(write)


@bp.get('/notification-operations')
@_reject_machine
@require_operator
def lookup_operation():
    def read():
        _query(('client_token',))
        token = request.args.get('client_token')
        if token is None:
            raise NotificationError('invalid_notification_token')
        return _service().lookup(g.operator, token)
    return _call(read)
