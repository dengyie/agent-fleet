"""Strict operator-only discovery over the original Workflow services."""
from __future__ import annotations

import asyncio
import functools

from flask import Blueprint, current_app, g, jsonify, request

from hub.auth import require_operator
from hub.domain.collaboration_workbench import CollaborationWorkbenchError
from hub.domain.workflow_contract import parse_input_references
from hub.domain.workflow_operator import WorkflowCreateRequest
from hub.http.errors import ApplicationError, error_response
from hub.http.workflow_routes import (
    _MACHINE_HEADERS, _body, _invoke as workflow_invoke, _number, _origin, _query,
)
from hub.infrastructure.collaboration_workbench_reader import CollaborationReaderError


bp = Blueprint('platform_collaboration', __name__, url_prefix='/api/platform/v1/collaboration')


@bp.before_request
def boundary():
    if (current_app.config.get('PLATFORM_COLLABORATION_ENABLED') is not True
            or current_app.config.get('PLATFORM_WORKFLOWS_ENABLED') is not True):
        return error_response(ApplicationError('not_found', '接口不存在', 404))
    if any(name in request.headers for name in _MACHINE_HEADERS):
        return error_response(ApplicationError('unauthorized', 'operator identity required', 401))
    if request.method in ('GET', 'HEAD', 'OPTIONS'):
        return None
    supplied = _origin(request.headers.get('Origin', ''))
    if (supplied is None or supplied != _origin(current_app.config.get('ACCOUNT_ORIGIN') or request.host_url)
            or request.headers.get('Sec-Fetch-Site') == 'cross-site'):
        return error_response(ApplicationError('invalid_origin', '请求来源无效', 403))
    if not request.is_json:
        return error_response(ApplicationError('invalid_json', '请求体必须是 JSON 对象', 400))
    return None


@bp.after_request
def no_store(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


def _service():
    value = current_app.extensions.get('fleet', {}).get('services', {}).get('collaboration')
    if value is None:
        raise ApplicationError('collaboration_unavailable', '协作服务不可用', 503)
    return value


def _invoke(view):
    original = workflow_invoke(view)

    @functools.wraps(view)
    def handle(*args, **kwargs):
        try:
            return original(*args, **kwargs)
        except (CollaborationWorkbenchError, CollaborationReaderError) as exc:
            code, status = exc.code, exc.status
            if status == 404:
                code = 'not_found'
            return error_response(ApplicationError(code, '协作请求不合法' if status < 500 else '协作服务不可用', status))
    return handle


@bp.get('/capabilities')
@require_operator
@_invoke
def capabilities():
    _query(set())
    _service()
    return jsonify({'ok': True, 'capabilities': {'enabled': True,
        'can_create': True, 'can_control': True, 'can_accept': True}})


@bp.get('/templates')
@require_operator
@_invoke
def templates():
    query = _query({'workspace_id'})
    return jsonify({'ok': True, **_service().templates(g.operator, query.get('workspace_id'))})


@bp.get('/workflows')
@require_operator
@_invoke
def workflows():
    query = _query({'workspace_id', 'limit', 'cursor'})
    return jsonify({'ok': True, **asyncio.run(_service().list(g.operator,
        workspace_id=query.get('workspace_id'), cursor=query.get('cursor'),
        limit=_number(query.get('limit', '50'), minimum=1, maximum=50)))})


@bp.get('/workflows/<workflow_id>')
@require_operator
@_invoke
def detail(workflow_id):
    _query(set())
    return jsonify({'ok': True, 'workflow': asyncio.run(_service().detail(g.operator, workflow_id))})


@bp.post('/workflows')
@require_operator
@_invoke
def create():
    body = _body({'template_id', 'revision', 'workspace_id', 'input_refs', 'client_token', 'expected_policy_revision'})
    value = WorkflowCreateRequest(g.operator, body['workspace_id'], body['template_id'], body['revision'],
        parse_input_references(body['input_refs']), body['client_token'], body['expected_policy_revision'])
    return jsonify({'ok': True, 'workflow': asyncio.run(_service().create(value))}), 201


@bp.get('/operations/lookup')
@require_operator
@_invoke
def lookup():
    query = _query({'client_token'})
    return jsonify({'ok': True, 'operation': asyncio.run(_service().lookup(g.operator, query.get('client_token')))})
