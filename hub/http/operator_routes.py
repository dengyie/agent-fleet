"""Validate the edge-authenticated operator independently of feature gates."""
import hashlib
import hmac
import re
import secrets

from flask import Blueprint, g, jsonify, request

from hub.auth import require_operator

bp = Blueprint('operator', __name__)
_NONCE = re.compile(r'[A-Za-z0-9_-]{43}')
_CONTEXT_LIFETIME_S = 12 * 60 * 60


def _edge_context():
    # This browser-scoped nonce is not a credential. It makes the comparison
    # hint opaque without disclosing or durably storing the edge actor. Using
    # the browser nonce also keeps the hint stable across Hub workers/restarts.
    secure = request.is_secure
    name = '__Host-fleet_identity_context' if secure else 'fleet_identity_context'
    nonce = request.cookies.get(name, '')
    fresh = _NONCE.fullmatch(nonce) is None
    if fresh:
        nonce = secrets.token_urlsafe(32)
    message = b'agent-fleet/operator-context/v1\0' + g.operator.encode('utf-8')
    context = 'oc1_' + hmac.new(nonce.encode('ascii'), message, hashlib.sha256).hexdigest()
    return context, (name, nonce, secure) if fresh else None


@bp.get('/api/operator/session')
@require_operator
def session():
    pending_cookie = None
    if g.get('account'):
        value = {'user': g.account}
    else:
        context, pending_cookie = _edge_context()
        value = {'auth_context': context}
    response = jsonify(authenticated=True, **value)
    response.headers['Cache-Control'] = 'no-store'
    if pending_cookie:
        name, nonce, secure = pending_cookie
        response.set_cookie(name, nonce, max_age=_CONTEXT_LIFETIME_S, secure=secure,
                            httponly=True, samesite='Lax', path='/')
    return response
