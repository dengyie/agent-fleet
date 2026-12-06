"""W1 transport: parsing and strict serialization only, never source access."""
from flask import Blueprint, current_app, g, jsonify, request

from hub.auth import require_operator
from hub.application.errors import ApplicationError
from hub.domain.workbench import WorkbenchError
from hub.http.errors import error_response

bp = Blueprint('workbench', __name__, url_prefix='/api/workbench')


def _service():
    return current_app.extensions['fleet']['services']['workbench']


def _call(fn):
    try:
        return fn()
    except WorkbenchError as exc:
        return error_response(ApplicationError(exc.code, '', exc.status))


def _query(allowed):
    if set(request.args) - set(allowed) or any(len(request.args.getlist(key)) != 1 for key in request.args):
        raise WorkbenchError('invalid_value')


@bp.get('/capabilities')
@require_operator
def capabilities():
    def read():
        _query(())
        response = jsonify(enabled=True,
            allowed_source_kinds=list(_service().allowed_source_kinds(g.operator)),
            inbox_enabled='workbench_inbox' in current_app.extensions['fleet']['services'])
        response.headers['Cache-Control'] = 'no-store'
        return response
    return _call(read)


@bp.get('/sessions')
@require_operator
def list_sessions():
    def read():
        _query(('kind', 'limit', 'cursor'))
        raw = request.args.get('limit', '50')
        if not raw.isascii() or not raw.isdigit() or len(raw) > 3:
            raise WorkbenchError('invalid_limit')
        return jsonify(_service().list_sessions(g.operator, request.args.get('kind', 'platform'),
            int(raw), request.args.get('cursor')).to_dict())
    return _call(read)


@bp.get('/sessions/<ref>/open')
@require_operator
def open_session(ref):
    def read():
        _query(('kind',))
        return jsonify(_service().open_session(g.operator, request.args.get('kind', 'platform'), ref))
    return _call(read)
