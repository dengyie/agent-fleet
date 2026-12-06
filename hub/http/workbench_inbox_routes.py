"""Inbox transport grants only read-marker authority, never source control."""
from flask import Blueprint, current_app, g, jsonify, request

from hub.application.errors import ApplicationError
from hub.auth import require_operator
from hub.domain.workbench_inbox import InboxError
from hub.http._common import request_json
from hub.http.errors import error_response

bp = Blueprint('workbench_inbox', __name__, url_prefix='/api/workbench')


def _service():
    return current_app.extensions['fleet']['services']['workbench_inbox']


def _query(allowed=()):
    if set(request.args) - set(allowed) or any(len(request.args.getlist(key)) != 1 for key in request.args):
        raise InboxError('invalid_inbox_query')


def _call(operation):
    try:
        return jsonify(operation())
    except (InboxError, ApplicationError) as exc:
        return error_response(ApplicationError(exc.code, '', exc.status))


@bp.after_request
def no_store(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.get('/inbox-capabilities')
@require_operator
def capabilities():
    def read():
        _query()
        return {'enabled': True, 'allowed_source_kinds': list(_service().allowed_source_kinds(g.operator))}
    return _call(read)


@bp.get('/inbox')
@require_operator
def list_inbox():
    def read():
        _query(('limit', 'cursor'))
        raw = request.args.get('limit', '50')
        if not raw.isascii() or not raw.isdigit() or len(raw) > 3:
            raise InboxError('invalid_inbox_limit')
        return _service().page(g.operator, limit=int(raw), cursor=request.args.get('cursor')).to_dict()
    return _call(read)


@bp.post('/inbox/<item_id>/read')
@require_operator
def mark_read(item_id):
    def write():
        _query()
        if not request.is_json:
            raise InboxError('invalid_json', 415)
        body = request_json()
        if not isinstance(body, dict) or set(body) != {'request_id'}:
            raise InboxError('invalid_inbox_request')
        return _service().mark_read(g.operator, item_id, body['request_id']).to_dict()
    return _call(write)


@bp.get('/inbox/<item_id>/open')
@require_operator
def open_item(item_id):
    def read():
        _query()
        return _service().open_item(g.operator, item_id)
    return _call(read)
