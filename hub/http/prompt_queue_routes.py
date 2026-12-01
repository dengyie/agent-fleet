"""Thin operator-only queue transport; recovery tokens never enter URLs."""
from flask import Blueprint, current_app, g, jsonify, request

from fleet_core.prompt_queue import QueueError
from hub.auth import require_operator
from hub.http._common import request_json
from hub.http.errors import ApplicationError, error_response, get_request_id

bp=Blueprint('prompt_queue',__name__)


def _service():
    service=current_app.extensions['fleet']['services'].get('prompt_queue')
    if service is None:
        raise QueueError('queue_unavailable',503)
    return service


def _query(allowed, default, maximum):
    if any(key not in allowed or len(request.args.getlist(key))!=1 for key in request.args):
        raise QueueError('invalid_cursor',400)
    value=request.args.get('limit',str(default))
    if (not value.isascii() or not value.isdecimal() or len(value)>3
            or str(int(value))!=value or not 1<=int(value)<=maximum):
        raise QueueError('invalid_cursor',400)
    return int(value)


def _respond(call, status=200):
    try:
        response=jsonify({**call(),'request_id':get_request_id()})
        response.headers['Cache-Control']='no-store'
        return response,status
    except QueueError as exc:
        response,_=error_response(ApplicationError(exc.code,'',exc.status))
        value=response.get_json()
        if exc.receipt is not None:
            value['receipt']=exc.receipt
        if exc.retry_after is not None:
            value['retry_after']=exc.retry_after
            response.headers['Retry-After']=str(exc.retry_after)
        response.set_data(current_app.json.dumps(value))
        response.headers['Cache-Control']='no-store'
        return response,exc.status
    except ApplicationError as exc:
        return error_response(exc)


@bp.get('/api/sessions/<session_id>/prompt-queue')
@require_operator
def snapshot(session_id):
    return _respond(lambda:_service().snapshot(session_id,g.operator))


@bp.post('/api/sessions/<session_id>/prompt-queue/items')
@require_operator
def submit(session_id):
    return _respond(lambda:_service().submit(session_id,request_json(),g.operator),202)


@bp.post('/api/sessions/<session_id>/prompt-queue/mutations')
@require_operator
def mutate(session_id):
    return _respond(lambda:_service().mutate(session_id,request_json(),g.operator))


@bp.post('/api/sessions/<session_id>/prompt-queue/operations/lookup')
@require_operator
def lookup(session_id):
    return _respond(lambda:_service().find_operation(session_id,request_json(),g.operator))


@bp.get('/api/sessions/<session_id>/prompt-queue/history')
@require_operator
def history(session_id):
    return _respond(lambda:_service().history(session_id,g.operator,
        limit=_query({'limit','before'},20,50),before=request.args.get('before')))


@bp.get('/api/sessions/<session_id>/prompt-queue/events')
@require_operator
def events(session_id):
    return _respond(lambda:_service().events(session_id,g.operator,
        limit=_query({'limit','after'},100,100),after=request.args.get('after')))
