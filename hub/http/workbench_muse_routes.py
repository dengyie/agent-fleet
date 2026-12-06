"""Strict HTTP transport for the optional Muse Workbench projection."""
import json
import math
import re

from flask import Blueprint, abort, current_app, g, jsonify, make_response, request

from hub.auth import require_operator
from hub.domain.workbench import WorkbenchError
from hub.http.errors import ApplicationError, error_response
from hub.integrations.muse.client import MuseError

bp = Blueprint('workbench_muse', __name__, url_prefix='/api/workbench/muse')
MAX_BODY = 40 * 1024
_LIMIT = re.compile(r'[1-9][0-9]{0,1}\Z')


def service():
    return current_app.extensions['fleet']['services']['workbench_muse']


def _error(code, status=400):
    return ApplicationError(code, '', status)


def _no_store(response):
    response = make_response(response)
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.before_request
def strict_method_boundary():
    # Flask otherwise treats HEAD as GET and would perform source reads.
    if request.method in ('HEAD', 'OPTIONS'):
        abort(405)


def _read_query(allowed):
    if (request.content_length not in (None, 0) or request.headers.get('Transfer-Encoding')
            or request.stream.read(1)):
        raise _error('invalid_muse_query')
    if set(request.args) - allowed:
        raise _error('invalid_muse_query')
    values = {}
    for key in allowed:
        items = request.args.getlist(key)
        if len(items) > 1 or items and len(items[0]) > 2048:
            raise _error('invalid_muse_query')
        if items:
            values[key] = items[0]
    return values


def _read_post():
    if set(request.args):
        raise _error('invalid_muse_query')
    if request.content_length is not None and request.content_length > MAX_BODY:
        raise _error('payload_too_large', 413)
    if not request.is_json:
        raise _error('invalid_json', 415)
    try:
        raw = request.stream.read(MAX_BODY + 1)
    except (OSError, ValueError):
        raise _error('invalid_json') from None
    if len(raw) > MAX_BODY:
        raise _error('payload_too_large', 413)
    try:
        text = raw.decode('utf-8', errors='strict')

        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('duplicate JSON key')
                result[key] = value
            return result

        def reject_constant(_value):
            raise ValueError('non-finite JSON number')

        data = json.loads(text, object_pairs_hook=unique_object, parse_constant=reject_constant)
        if not isinstance(data, dict):
            raise ValueError('JSON root must be object')
        stack = [(data, 1)]
        while stack:
            value, depth = stack.pop()
            if depth > 128:
                raise ValueError('JSON nesting too deep')
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError('non-finite JSON number')
            if isinstance(value, dict):
                stack.extend((child, depth + 1) for child in value.values())
            elif isinstance(value, list):
                stack.extend((child, depth + 1) for child in value)
        return data
    except (UnicodeError, ValueError, RecursionError):
        raise _error('invalid_json') from None


def _invoke(operation):
    try:
        return _no_store(jsonify(operation()))
    except (WorkbenchError, MuseError, ApplicationError) as exc:
        return _no_store(error_response(_error(exc.code, exc.status)))


@bp.errorhandler(ApplicationError)
@bp.errorhandler(WorkbenchError)
@bp.errorhandler(MuseError)
def bounded_error(exc):
    return _no_store(error_response(_error(exc.code, exc.status)))


def _origin_error():
    expected = current_app.config.get('ACCOUNT_ORIGIN') or request.host_url.rstrip('/')
    if request.headers.get('Origin') != expected:
        return _no_store(error_response(_error('invalid_origin', 403)))
    return None


@bp.get('/capabilities')
@require_operator
def capabilities():
    _read_query(set())
    return _invoke(lambda: service().capabilities(g.operator))


@bp.get('/accounts')
@require_operator
def accounts():
    _read_query(set())
    return _invoke(lambda: service().accounts(g.operator))


@bp.get('/catalog')
@require_operator
def catalog():
    query = _read_query({'account_ref', 'limit', 'cursor'})
    account_ref = query.get('account_ref')
    if not account_ref:
        raise _error('invalid_muse_query')
    limit_text = query.get('limit', '50')
    if not _LIMIT.fullmatch(limit_text) or not 1 <= int(limit_text) <= 50:
        raise _error('invalid_muse_query')
    cursor = query.get('cursor')
    if cursor == '':
        raise _error('invalid_muse_query')
    return _invoke(lambda: service().catalog(g.operator, account_ref,
                                             limit=int(limit_text), cursor=cursor))


@bp.post('/catalog/refresh')
@require_operator
def refresh_catalog():
    origin = _origin_error()
    if origin is not None:
        return origin
    raw = _read_post()
    return _invoke(lambda: service().refresh(g.operator, raw))


@bp.get('/sessions/<ref>/open')
@require_operator
def open_session(ref):
    _read_query(set())
    return _invoke(lambda: service().open(g.operator, ref))


@bp.get('/sessions/<ref>/history')
@require_operator
def history(ref):
    query = _read_query({'cursor'})
    cursor = query.get('cursor')
    if cursor == '':
        raise _error('invalid_muse_query')
    return _invoke(lambda: service().history(g.operator, ref, cursor=cursor))


@bp.get('/sessions/<ref>/approvals')
@require_operator
def approvals(ref):
    _read_query(set())
    return _invoke(lambda: service().approvals(g.operator, ref))


def _mutate(ref, protocol):
    origin = _origin_error()
    if origin is not None:
        return origin
    raw = _read_post()
    return _invoke(lambda: service().mutate(g.operator, ref, protocol, raw))


@bp.post('/sessions/<ref>/messages')
@require_operator
def messages(ref):
    return _mutate(ref, 'muse_send_v1')


@bp.post('/sessions/<ref>/cancel')
@require_operator
def cancel(ref):
    return _mutate(ref, 'muse_cancel_v1')


@bp.post('/sessions/<ref>/decisions')
@require_operator
def decisions(ref):
    return _mutate(ref, 'muse_decision_v1')


@bp.get('/sessions/<ref>/receipt')
@require_operator
def receipt(ref):
    query = _read_query({'protocol', 'token_digest', 'payload_digest'})
    expected = {'protocol', 'token_digest', 'payload_digest'}
    if set(query) != expected or any(not query[key] for key in expected):
        raise _error('invalid_muse_query')
    return _invoke(lambda: service().receipt(g.operator, ref, **query))
