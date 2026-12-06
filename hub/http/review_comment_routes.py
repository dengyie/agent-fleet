"""Strict operator transport for saved result review and explicit delivery."""
from __future__ import annotations

import json
import re

from flask import Blueprint, current_app, g, jsonify, request

from fleet_core.prompt_queue import QueueError
from hub.auth import require_operator
from hub.domain.review_comments import (
    CreateComment, DeliverComments, EditComment, ReviewCommentError,
    parse_lookup, validate_comment_id,
)
from hub.http.errors import ApplicationError, error_payload, get_request_id

bp = Blueprint('review_comments', __name__)
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,255}\Z')
_MAX_BODY_BYTES = 32768


@bp.after_request
def private_response(response):
    response.headers['Cache-Control'] = 'no-store'
    return response


def _service():
    service = current_app.extensions['fleet']['services'].get('review_comments')
    if service is None:
        raise ReviewCommentError('review_unavailable', 503)
    return service


def _scope(session_id, command_id):
    if (request.args or _ID.fullmatch(session_id) is None
            or _ID.fullmatch(command_id) is None):
        raise ReviewCommentError('invalid_payload')


def _pairs(values):
    result = {}
    for key, value in values:
        if key in result:
            raise ValueError('duplicate_key')
        result[key] = value
    return result


def _body():
    if not request.is_json:
        raise ReviewCommentError('invalid_payload')
    # Read a bounded stream even if Content-Length is omitted. Tokens stay in
    # the POST body; duplicate keys and JSON extensions never reach a service.
    raw = request.stream.read(_MAX_BODY_BYTES + 1)
    try:
        if len(raw) > _MAX_BODY_BYTES or raw.startswith(b'\xef\xbb\xbf'):
            raise ValueError()
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if type(value) is not dict:
            raise ValueError()
        return value
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ReviewCommentError('invalid_payload') from None


def _respond(session_id, command_id, call, *, status=200):
    try:
        _scope(session_id, command_id)
        return jsonify({**call(), 'request_id': get_request_id()}), status
    except (ReviewCommentError, QueueError, ApplicationError) as exc:
        response = jsonify(error_payload(ApplicationError(exc.code, '', exc.status)))
        retry_after = getattr(exc, 'retry_after', None)
        if retry_after is not None:
            response.headers['Retry-After'] = str(retry_after)
        return response, exc.status


@bp.get('/api/sessions/<session_id>/results/<command_id>/files')
@require_operator
def files(session_id, command_id):
    return _respond(session_id, command_id,
        lambda: _service().files(g.operator, session_id, command_id))


@bp.get('/api/sessions/<session_id>/results/<command_id>/comments')
@require_operator
def comments(session_id, command_id):
    return _respond(session_id, command_id,
        lambda: _service().list(g.operator, session_id, command_id))


@bp.post('/api/sessions/<session_id>/results/<command_id>/comments')
@require_operator
def create(session_id, command_id):
    def invoke():
        raw = _body()
        CreateComment.parse(raw)
        return _service().create(g.operator, session_id, command_id, raw)
    return _respond(session_id, command_id, invoke, status=201)


@bp.post('/api/sessions/<session_id>/results/<command_id>/comments/<comment_id>')
@require_operator
def edit(session_id, command_id, comment_id):
    def invoke():
        validate_comment_id(comment_id)
        raw = _body()
        EditComment.parse(raw)
        return _service().edit(g.operator, session_id, command_id, comment_id, raw)
    return _respond(session_id, command_id, invoke)


@bp.post('/api/sessions/<session_id>/results/<command_id>/comments/deliver')
@require_operator
def deliver(session_id, command_id):
    def invoke():
        raw = _body()
        DeliverComments.parse(raw)
        return _service().deliver(g.operator, session_id, command_id, raw)
    return _respond(session_id, command_id, invoke, status=202)


@bp.post('/api/sessions/<session_id>/results/<command_id>/comments/operations/lookup')
@require_operator
def lookup(session_id, command_id):
    def invoke():
        raw = _body()
        parse_lookup(raw)
        return _service().lookup(g.operator, session_id, command_id, raw)
    return _respond(session_id, command_id, invoke)
