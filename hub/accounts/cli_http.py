"""Fleet CLI authorization HTTP boundary, separate from native provider login."""
from pathlib import Path
import secrets

from flask import Blueprint, Response, current_app, jsonify, request

from hub.accounts.cli_grants import CliGrants
from hub.accounts.http import body, cookie_name, store
from hub.accounts.client_address import client_address
from hub.accounts.store import fail
from hub.http.errors import ApplicationError, error_response

cli_bp = Blueprint('cli_accounts', __name__, url_prefix='/api/accounts/cli')
PUBLIC = {'cli_accounts.authorize', 'cli_accounts.start', 'cli_accounts.options', 'cli_accounts.poll', 'cli_accounts.cancel'}


def public_boundary():
    if any(request.headers.get(h) for h in ('X-Agent-Fleet-Token', 'X-Runner-Credential',
            'X-Supervisor-Credential', 'X-Platform-Node-Credential')):
        fail('unauthorized', '请使用 Fleet 账号登录', 401)
    if request.method == 'POST':
        address = client_address(request, current_app.config['ACCOUNT_TRUSTED_PROXIES'])
        # Limit keys depend only on operation and trusted client IP, never secrets.
        maximum = 10 if request.endpoint == 'cli_accounts.start' else 30 if request.endpoint == 'cli_accounts.approve' else 600
        store().limit('cli:' + address + ':' + request.endpoint, maximum, 900)
    return request.endpoint in PUBLIC


@cli_bp.errorhandler(ApplicationError)
def cli_error(error):
    return error_response(error)


def field(name):
    value = body()
    if set(value) != {name}:
        fail('invalid_arguments', '登录请求字段无效')
    return value[name]


@cli_bp.post('/start')
def start():
    result = CliGrants(store()).start(field('device_secret'))
    result['verification_uri'] = (current_app.config['ACCOUNT_ORIGIN'] +
                                  '/api/accounts/cli/authorize?grant=' + result['grant'])
    return jsonify(result)


@cli_bp.get('/options')
def options():
    grant = request.args.get('grant', '')
    return jsonify(CliGrants(store()).options(grant, request.cookies.get(cookie_name(), '')))


@cli_bp.post('/poll')
def poll():
    return jsonify(CliGrants(store()).poll(field('device_secret')))


@cli_bp.post('/cancel')
def cancel():
    return jsonify(CliGrants(store()).cancel(field('device_secret')))


@cli_bp.post('/approve')
def approve():
    value = body()
    if set(value) not in ({'grant', 'user_id'}, {'user_code', 'user_id'}):
        fail('invalid_arguments', '登录请求字段无效')
    return jsonify(CliGrants(store()).approve(value.get('grant', value.get('user_code')),
                                               request.cookies.get(cookie_name(), ''), value['user_id']))


@cli_bp.get('/authorize')
def authorize():
    nonce = secrets.token_urlsafe(24)
    html = Path(__file__).with_name('cli_authorize.html').read_text(encoding='utf-8').replace('{{nonce}}', nonce)
    response = Response(html, content_type='text/html; charset=utf-8')
    response.headers['Content-Security-Policy'] = ("default-src 'none'; script-src 'nonce-" + nonce +
        "'; style-src 'nonce-" + nonce + "'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response
