"""User-initiated AGY account CLI; public operator HTTP only, no local CLI/RPC.

Fleet password, session cookie and Google response live only in this process.
No import, read/status command or client lifecycle hook starts provider login.
"""
from __future__ import annotations

import getpass
import hashlib
import http.client
from http.cookies import CookieError, SimpleCookie
import json
import re
import secrets
import sys
import time
from urllib.error import URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request
import warnings

from fleet_core.http_transport import open_http
from fleet_core.provider_accounts import account_id, authorization_url, client_token, login_response

_MAX_BYTES = 128 * 1024
_MAX_PROJECTION_BYTES = 2 * 1024 * 1024
_COMMAND = re.compile(r'cmd_[a-f0-9]{32}\Z')
_MACHINE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
_ACCOUNT_FIELDS = frozenset({'account_id', 'machine', 'name', 'provider', 'revision', 'state',
    'enabled', 'created_at', 'updated_at', 'login_command_id', 'expires_at', 'error'})
_OPERATION_FIELDS = frozenset({'command_id', 'account_id', 'revision', 'operation', 'state',
    'status', 'created_at', 'expires_at'})


class AccountCliError(Exception):
    """Stable, bounded diagnostic; never include upstream bodies or exceptions."""

    def __init__(self, code, *, status=None):
        self.status = status
        super().__init__(code)


def private_input(prompt):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            return getpass.getpass(prompt)
    except getpass.GetPassWarning:
        raise AccountCliError('private_terminal_required') from None


class ProviderAccountClient:
    def __init__(self, origin, *, persistent=False):
        try:
            if not isinstance(origin, str) or len(origin) > 2048:
                raise ValueError()
            p = urlsplit(origin)
            if (not p.hostname or p.username or p.password or p.path not in ('', '/')
                    or p.query or p.fragment or '\\' in origin or any(c.isspace() or ord(c) < 32 for c in origin)
                    or p.port == 0 or ('#' in origin or '?' in origin)
                    or (p.scheme != 'https' and not (p.scheme == 'http' and p.hostname in ('127.0.0.1', 'localhost', '::1')))):
                raise ValueError()
        except (ValueError, TypeError):
            raise AccountCliError('invalid_hub_origin') from None
        host = '[' + p.hostname.lower() + ']' if ':' in p.hostname else p.hostname.lower()
        port = p.port if p.port != (443 if p.scheme == 'https' else 80) else None
        self.origin = p.scheme.lower() + '://' + host + (':' + str(port) if port else '')
        self.cookie = None
        self.persistent = persistent

    def request(self, path, body=None, *, deadline=None, projection=False):
        # Four 64 KiB transcript DTOs may expand under JSON ASCII escaping.
        # Keep account/OAuth responses at the stricter existing 128 KiB limit.
        projection = bool(projection and body is None and path.startswith('/api/sessions/')
                          and '/events?' in path)
        limit = _MAX_PROJECTION_BYTES if projection else _MAX_BYTES
        timeout = min(15.0, deadline - time.monotonic()) if deadline is not None else 15.0
        if timeout <= 0:
            raise AccountCliError('provider_wait_timeout')
        headers = {'User-Agent': 'agent-fleet/1.0', 'Origin': self.origin,
                   'Content-Type': 'application/json', 'Accept': 'application/json'}
        if self.cookie:
            headers['Cookie'] = self.cookie
        request = Request(self.origin + path, data=json.dumps(body).encode('utf-8') if body is not None else None,
                          headers=headers, method='GET' if body is None else 'POST')
        try:
            with open_http(request, timeout_s=timeout) as response:
                # Redirects never dispatch, and even error bodies are not displayed.
                if response.status not in (200, 201, 202):
                    raise AccountCliError(f'http_{response.status}', status=response.status)
                raw = response.read(limit + 1)
                if len(raw) > limit:
                    raise AccountCliError('response_too_large')
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise ValueError()
                if path == '/api/accounts/login':
                    cookies = SimpleCookie()
                    for header in response.headers.get_all('Set-Cookie', []):
                        cookies.load(header)
                    name = '__Host-fleet_session' if self.origin.startswith('https:') else 'fleet_session'
                    if name not in cookies or not cookies[name].value:
                        raise AccountCliError('operator_session_missing')
                    self.cookie = name + '=' + cookies[name].value
                elif path == '/api/operator/session':
                    if value.get('authenticated') is not True or not isinstance(value.get('user'), dict):
                        raise AccountCliError('invalid_response')
                elif body is None and re.fullmatch(r'/api/machines/[A-Za-z0-9._-]+', path):
                    if 'current' not in value:
                        raise AccountCliError('invalid_response')
                elif re.fullmatch(r'/api/sessions/[A-Za-z0-9_.-]+(?:/messages)?', path):
                    # Legacy SessionService responses predate the ok envelope.
                    if ('ok' in value and value['ok'] is not True) or not (
                            isinstance(value.get('session'), dict) if body is None
                            else isinstance(value.get('command_id'), str) and isinstance(value.get('session_id'), str)):
                        raise AccountCliError('invalid_response')
                elif (value.get('ok') is not True
                      and not (projection and body is None and 'ok' not in value)):
                    raise AccountCliError('invalid_response')
                return value
        except (OSError, URLError, http.client.HTTPException):
            raise AccountCliError('transport_unknown') from None
        except (ValueError, TypeError, CookieError, UnicodeError, RecursionError):
            raise AccountCliError('invalid_response') from None

    def authenticate(self, operator, password):
        result = self.request('/api/accounts/login', {'email': operator, 'password': password})
        user = result.get('user')
        if result.get('authenticated') is not True or not isinstance(user, dict) or user.get('role') != 'admin':
            raise AccountCliError('administrator_required')

    def close(self):
        if self.cookie and not self.persistent:
            try:
                self.request('/api/accounts/logout', {})
            except AccountCliError:
                print('[provider-accounts] operator_logout_unconfirmed', file=sys.stderr)
            finally:
                self.cookie = None


def emit_accounts(value):
    """Project only public account/receipt fields; never print auth responses."""
    result = {}
    if 'accounts' in value:
        result['accounts'] = [{k: v for k, v in a.items() if k in _ACCOUNT_FIELDS} for a in value['accounts']]
    if 'account' in value:
        result['account'] = {k: v for k, v in value['account'].items() if k in _ACCOUNT_FIELDS}
    if 'operation' in value:
        result['operation'] = {k: v for k, v in value['operation'].items() if k in _OPERATION_FIELDS}
    if 'created' in value:
        result['created'] = value['created']
    print(json.dumps(result, ensure_ascii=False, indent=2))


def _token(args):
    token = args.client_token or 'fleet-' + secrets.token_hex(16)
    client_token(token)
    # Print before the write so an uncertain outcome is always recoverable.
    print('client_token=' + token, file=sys.stderr)
    return token


def get_account(client, identifier, *, deadline):
    value = client.request('/api/provider-accounts/' + identifier, deadline=deadline)
    row = value.get('account')
    if not isinstance(row, dict) or row.get('account_id') != identifier:
        raise AccountCliError('invalid_response')
    return row


def _wait(client, identifier, flow_id, deadline, *, allow_waiting):
    while True:
        row = get_account(client, identifier, deadline=deadline)
        if row.get('login_command_id') != flow_id:
            raise AccountCliError('provider_login_replaced')
        state = row.get('state')
        if state == 'ready':
            if row.get('enabled') is not True:
                raise AccountCliError('provider_login_failed')
            return row
        if state == 'waiting' and allow_waiting:
            try:
                authorization_url(row.get('authorization_url'))
                expires = row['expires_at']
                if type(expires) not in (int, float) or not time.time() < expires <= time.time() + 301:
                    raise ValueError()
            except (KeyError, ValueError):
                raise AccountCliError('provider_login_expired_or_invalid') from None
            return row
        if state not in {'starting', 'waiting', 'verifying'}:
            raise AccountCliError('provider_login_failed')
        if time.monotonic() >= deadline:
            raise AccountCliError('provider_wait_timeout')
        time.sleep(min(1, max(0, deadline - time.monotonic())))


def login_account(client, args, token, *, emit=True, interactive_stream=None):
    identifier = args.account
    path = '/api/provider-accounts/' + identifier + '/operations'
    result = client.request(path, {'operation': 'login', 'client_token': token})
    operation = result.get('operation', {})
    cid = operation.get('command_id')
    if operation.get('account_id') != identifier or not isinstance(cid, str) or not _COMMAND.fullmatch(cid):
        raise AccountCliError('invalid_response')
    print('login_command_id=' + cid, file=sys.stderr)
    # Replays never renew the Hub flow. Reads remain bounded after interrupted verification.
    deadline = time.monotonic() + 310
    row = _wait(client, identifier, cid, deadline, allow_waiting=True)
    if row['state'] == 'waiting':
        stream = interactive_stream or sys.stdout
        print('请手动打开 Google 授权页面，选择本次要添加的账号：', file=stream)
        print(row['authorization_url'], file=stream, flush=True)
        print('剩余授权时间（秒）：' + str(max(0, int(row['expires_at'] - time.time()))), file=stream, flush=True)
        response = private_input('Google 授权码或完整回调 URL（隐藏输入）: ')
        try:
            response = login_response(row['authorization_url'], response)
        except ValueError:
            raise AccountCliError('invalid_login_response') from None
        if time.time() >= row['expires_at']:
            raise AccountCliError('provider_login_expired_or_invalid')
        response_token = 'fleet-answer-' + hashlib.sha256((identifier + ':' + token).encode()).hexdigest()
        print('submit_client_token=' + response_token, file=sys.stderr)
        try:
            client.request(path, {'operation': 'submit_login', 'client_token': response_token,
                                 'login_command_id': cid, 'response': response})
        finally:
            response = None
        row = _wait(client, identifier, cid, deadline, allow_waiting=False)
    if emit:
        emit_accounts({'account': row})
    return row


def run(args):
    client = None
    try:
        # Validate all local arguments before prompting or sending operator credentials.
        if hasattr(args, 'machine') and not _MACHINE.fullmatch(args.machine):
            raise ValueError('invalid_machine')
        if hasattr(args, 'account'):
            account_id(args.account)
        if hasattr(args, 'login_command_id') and not _COMMAND.fullmatch(args.login_command_id):
            raise ValueError('invalid_command_id')
        if hasattr(args, 'name') and (not 1 <= len(args.name.strip()) <= 80
                or any(ord(c) < 32 or ord(c) == 127 for c in args.name)):
            raise ValueError('invalid_provider_account_name')
        if getattr(args, 'client_token', None):
            client_token(args.client_token)
        client = ProviderAccountClient(args.hub)
        password = private_input('Fleet 管理员密码（隐藏输入）: ')
        try:
            client.authenticate(args.operator, password)
        finally:
            password = None
        action = args.account_action
        if action == 'list':
            emit_accounts(client.request('/api/machines/' + quote(args.machine, safe='') + '/provider-accounts'))
        elif action == 'show':
            emit_accounts(client.request('/api/provider-accounts/' + args.account))
        elif action == 'create':
            emit_accounts(client.request('/api/machines/' + quote(args.machine, safe='') + '/provider-accounts',
                                {'name': args.name.strip(), 'client_token': _token(args)}))
        elif action == 'login':
            login_account(client, args, _token(args))
        elif action == 'cancel-login':
            emit_accounts(client.request('/api/provider-accounts/' + args.account + '/operations',
                {'operation': 'cancel_login', 'client_token': _token(args), 'login_command_id': args.login_command_id}))
        return 0
    except (KeyboardInterrupt, EOFError):
        print('[provider-accounts] 本地等待已中断；远端授权按原期限过期。可用原 token 恢复，或显式 cancel-login。', file=sys.stderr)
        return 130
    except (AccountCliError, ValueError) as exc:
        # ValueErrors only come from our local shared validators, not HTTP bodies.
        code = str(exc) if isinstance(exc, AccountCliError) else 'invalid_arguments'
        print('[provider-accounts] ' + code, file=sys.stderr)
        print('结果未知时，用完全相同参数和 client_token 重试；不要换 token 新开登录。', file=sys.stderr)
        return 1
    finally:
        if client:
            client.close()


def add_parser(subparsers):
    parser = subparsers.add_parser('provider-accounts', help='用户主动管理 AGY 独立 Google 账号')
    parser.add_argument('--hub', required=True, help='Fleet HTTPS origin，例如 https://fleet.example.com')
    parser.add_argument('--operator', required=True, help='Fleet 管理员用户名或邮箱；不是 Google 账号')
    actions = parser.add_subparsers(dest='account_action', required=True)
    for name in ('list', 'create', 'show', 'login', 'cancel-login'):
        action = actions.add_parser(name)
        if name in ('list', 'create'):
            action.add_argument('--machine', required=True)
        else:
            action.add_argument('--account', required=True, help='pa_...')
        if name == 'create':
            action.add_argument('--name', required=True)
        if name in ('create', 'login', 'cancel-login'):
            action.add_argument('--client-token', help='恢复原操作时使用完全相同的 token')
        if name == 'cancel-login':
            action.add_argument('--login-command-id', required=True, help='原始 cmd_... 流程 ID')
        action.set_defaults(func=run)
