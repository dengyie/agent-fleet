"""Strict GET-only receipt transport; never accepts a body or raw token."""
from flask import Blueprint, current_app, g, jsonify, request

from hub.application.errors import ApplicationError
from hub.auth import require_operator
from hub.domain.workbench import WorkbenchError
from hub.http.errors import error_response

bp = Blueprint('workbench_receipts', __name__, url_prefix='/api/workbench')


@bp.after_app_request
def no_store(response):
    # Flask's router-level 405 has no blueprint endpoint. Keep the receipt
    # surface uncached even when authentication or method dispatch rejects it.
    if request.path.startswith('/api/workbench/sessions/') and request.path.endswith('/receipt'):
        response.headers['Cache-Control'] = 'no-store'
    return response


@bp.get('/sessions/<ref>/receipt')
@require_operator
def receipt(ref):
    try:
        keys = {'kind', 'protocol', 'token_digest'}
        if (set(request.args) != keys or any(len(request.args.getlist(key)) != 1 for key in keys)
                or request.content_length not in (None, 0) or request.headers.get('Transfer-Encoding')):
            raise WorkbenchError('invalid_receipt_query')
        service = current_app.extensions['fleet']['services'].get('workbench_receipts')
        if service is None:
            raise WorkbenchError('receipt_unavailable', 503)
        return jsonify(service.get(g.operator, ref, **{key: request.args[key] for key in keys}))
    except (WorkbenchError, ApplicationError) as exc:
        return error_response(ApplicationError(exc.code, '', exc.status))
