"""Separate native profile transport; account-mode users remain admin-only."""
from flask import Blueprint, current_app, g, jsonify, request

from hub.application.errors import ApplicationError
from hub.auth import require_operator
from hub.domain.agent_profiles import ProfileError
from hub.http._common import request_json
from hub.http.errors import error_response

bp = Blueprint('workbench_profiles', __name__, url_prefix='/api/workbench')


def _service():
    value = current_app.extensions.get('fleet', {}).get('services', {}).get('workbench_profiles')
    if value is None:
        raise ProfileError('profile_unavailable', 503)
    return value


def _query():
    if request.args:
        raise ProfileError('invalid_profile_query')


def _body():
    if not request.is_json:
        raise ProfileError('invalid_json', 415)
    value = request_json()
    if not isinstance(value, dict):
        raise ProfileError('invalid_json')
    return value


def _call(operation, *, create_status=False):
    try:
        _query()
        result = operation()
        return jsonify(result), 201 if create_status and result.get('created') is True else 200
    except (ProfileError, ApplicationError) as exc:
        return error_response(ApplicationError(exc.code, '', exc.status))


@bp.after_request
def no_store(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.get('/registered-targets')
@require_operator
def targets():
    return _call(lambda: _service().targets(g.operator))


@bp.get('/agent-profile-capabilities')
@require_operator
def capabilities():
    return _call(lambda: _service().capabilities(g.operator))


@bp.get('/agent-profiles')
@require_operator
def list_profiles():
    return _call(lambda: _service().list(g.operator))


@bp.post('/agent-profiles')
@require_operator
def create_profile():
    return _call(lambda: _service().create(g.operator, _body()), create_status=True)


@bp.post('/agent-profiles/<profile_id>/mutations')
@require_operator
def mutate_profile(profile_id):
    return _call(lambda: _service().mutate(g.operator, profile_id, _body()))


@bp.post('/agent-profiles/<profile_id>/launch')
@require_operator
def launch_profile(profile_id):
    return _call(lambda: _service().launch(g.operator, profile_id, _body()), create_status=True)


@bp.get('/agent-profiles/<profile_id>/launch-receipts/<token>')
@require_operator
def launch_receipt(profile_id, token):
    return _call(lambda: _service().launch_receipt(g.operator, profile_id, token))
