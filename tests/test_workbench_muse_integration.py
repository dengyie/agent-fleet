"""Production W5 Muse paths with the real Flask/repository composition.

The source adapter below is deliberately local.  It implements the same
``MuseClient.request`` boundary used by the production service, so no Muse
network, login, model or worker is involved in this acceptance layer.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

import pytest
from werkzeug.serving import WSGIRequestHandler, make_server

from hub.bootstrap import create_app
from hub.domain.workbench_muse import operation_digest
from hub.infrastructure.muse_repository import MuseRepository
from hub.integrations.muse.client import MuseError
from tests.test_workbench_muse_composition import OWNER, PREFIX, config


class ProductionSource:
    """Local source responder injected at the production MuseClient boundary."""

    def __init__(self):
        self.calls = []
        self.sessions = [
            {'session_id': 'native-main', 'title': 'Local main', 'activity_state': 'idle'},
            {'session_id': 'native-side', 'title': 'Local side', 'activity_state': 'running'},
        ]
        self.approvals = [{
            'approval_id': 'native-approval', 'session_id': 'native-main',
            'message_revision': 3, 'status': 'pending',
        }]
        self.fail_post_after_record = False
        self.post_results = []

    def request(self, method, path, params=None, **options):
        self.calls.append({'method': method, 'path': path, 'params': params, 'options': options})
        if method == 'GET' and path == '/api/session/list':
            return {'sessions': list(self.sessions)}
        if method == 'GET' and path == '/approvals':
            return {'pending_approvals': list(self.approvals)}
        if method == 'GET' and path == '/chat/history':
            return {'chat_events': [{'seq': 1, 'role': 'assistant', 'event_name': 'message.assistant',
                'session_id': params['session_id'], 'display_text': 'Local Muse history',
                'private': 'fixture-private-source'}], 'has_more': False}
        if method == 'POST' and path == '/chat/stream':
            self.post_results.append(('send', dict(params or {})))
            if self.fail_post_after_record:
                raise MuseError('muse_transport', 'fixture transport dropped after commit')
            return {'session_id': params['session_id'], 'message_id': 'local-message'}
        if method == 'POST' and path == '/chat/cancel':
            self.post_results.append(('cancel', dict(params or {})))
            return {'cancelled': True}
        if method == 'POST' and path.endswith('/decide'):
            self.post_results.append(('decision', dict(params or {})))
            return {'approval': {'status': 'approved'}}
        raise AssertionError(f'unexpected fake Muse request: {method} {path}')


@dataclass(frozen=True)
class HttpResult:
    status_code: int
    json: object
    headers: dict
    body: bytes

    def get_data(self, *, as_text=False):
        return self.body.decode('utf-8') if as_text else self.body


class QuietRequestHandler(WSGIRequestHandler):
    def log_request(self, code='-', size='-'):
        pass


class ProductionMuseHarness:
    """A real loopback HTTP server reusable by production browser fixtures."""
    def __init__(self, app, source, root):
        self.app, self.source, self.root = app, source, Path(root)
        self.muse = app.extensions['fleet']['services']['muse']
        self.http_calls, self.committed_response_status = [], []
        self.response_committed = threading.Event()
        application = app.wsgi_app

        def observed_wsgi(environ, start_response):
            def observed_start(status, headers, exc_info=None):
                if environ.get('HTTP_X_FIXTURE_DROP_RESPONSE') == '1':
                    # Flask reaches start_response after the real service has
                    # finished its receipt transaction.  The dropping client
                    # waits for this signal and closes without reading bytes.
                    self.committed_response_status.append(status)
                    self.response_committed.set()
                return start_response(status, headers, exc_info)
            return application(environ, observed_start)

        self.server = make_server('127.0.0.1', 0, observed_wsgi,
                                  threaded=True, request_handler=QuietRequestHandler)
        self.base_url = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={'poll_interval': 0.02}, daemon=True)
        self.thread.start()

    def http(self, method, path, body=None, *, headers=None, query_string=None):
        if query_string is not None:
            path += '?' + urlencode(query_string)
        options = dict(headers or {})
        raw = None if body is None else json.dumps(body, ensure_ascii=False).encode('utf-8')
        if method == 'POST':
            options.setdefault('Origin', self.base_url)
            options.setdefault('Content-Type', 'application/json')
        self.http_calls.append((method, path))
        request = Request(self.base_url + path, data=raw, headers=options, method=method)
        try:
            response = urlopen(request, timeout=10)
        except HTTPError as error:
            response = error
        with response:
            received = response.read()
            return HttpResult(response.status, json.loads(received) if received else None,
                              dict(response.headers), received)

    def get(self, path, **kwargs):
        return self.http('GET', path, **kwargs)

    def post(self, path, *, json, headers=None):
        return self.http('POST', path, json, headers=headers)

    def accounts(self):
        return self.get(PREFIX + '/accounts').json

    def refresh(self, account_ref, request_id='browser-refresh'):
        return self.http('POST', PREFIX + '/catalog/refresh', {
            'schema_version': 1, 'request_id': request_id, 'account_ref': account_ref})

    def post_and_drop_response(self, path, body):
        """Commit through production HTTP, then discard every response byte."""
        address = urlsplit(self.base_url)
        connection = http.client.HTTPConnection(address.hostname, address.port, timeout=10)
        self.response_committed.clear()
        self.http_calls.append(('POST', path))
        connection.request('POST', path, json.dumps(body, ensure_ascii=False).encode('utf-8'), {
            'Origin': self.base_url, 'Content-Type': 'application/json', 'X-Fixture-Drop-Response': '1'})
        try:
            assert self.response_committed.wait(5), 'production request did not finish'
        finally:
            # Deliberately do not call getresponse(): the test client receives
            # neither the operation state nor token/proof from this POST.
            connection.close()
        assert self.committed_response_status[-1] == '200 OK'

    def close(self):
        self.server.shutdown()
        self.thread.join(5)
        self.server.server_close()
        self.muse.close()


def start_production(root, *, frontend_dir=None, **config_overrides):
    """Seed two explicit accounts, migrate once and expose only local fakes.

    The browser suite may enable W1/session gates via config_overrides and
    seed its existing mixed platform/native fixtures against harness.app.
    No authentication credential is needed: the standard DEV_OPERATOR is
    OWNER; POSTs require Origin=harness.base_url.
    """
    root = Path(root)
    repository = MuseRepository(root / 'state' / 'muse')
    for account, label in (('a', 'Local A'), ('b', 'Local B')):
        repository.import_login(OWNER, [{'name': 'hatch_sess', 'value': 'fixture-secret-' + account}],
                                account, label)
    settings = {'workbench_muse_enabled': True, 'workbench_muse_migrations_enabled': True,
                'serve_frontend': frontend_dir is not None, **config_overrides}
    if frontend_dir is not None:
        settings['frontend_dir'] = Path(frontend_dir)
    app = create_app(config(root, **settings))
    source = ProductionSource()
    app.extensions['fleet']['services']['muse'].client_factory = lambda _cookies: source
    return ProductionMuseHarness(app, source, root)


@pytest.fixture
def production(tmp_path):
    harness = start_production(tmp_path)
    try:
        yield harness
    finally:
        harness.close()


def _get(client, path, **kwargs):
    response = client.get(PREFIX + path, **kwargs)
    assert response.headers['Cache-Control'] == 'no-store'
    return response


def _post(client, path, body, *, origin=None):
    origin = origin or client.base_url
    response = client.post(PREFIX + path, json=body, headers={'Origin': origin})
    assert response.headers['Cache-Control'] == 'no-store'
    return response


def _account(client):
    response = _get(client, '/accounts')
    assert response.status_code == 200
    return response.json['accounts'][0]['account_ref']


def _refresh_and_catalog(client, account_ref, request_id='refresh-one'):
    refreshed = _post(client, '/catalog/refresh', {
        'schema_version': 1, 'account_ref': account_ref, 'request_id': request_id,
    })
    assert refreshed.status_code == 200
    catalog = _get(client, '/catalog', query_string={'account_ref': account_ref})
    assert catalog.status_code == 200 and len(catalog.json['items']) == 2
    return sorted(catalog.json['items'], key=lambda item: item['display_name'])


def _main_ref(items):
    return next(item['ref']['id'] for item in items if item['display_name'] == 'Local main')


def test_production_refresh_is_one_bounded_source_get_and_account_bound(production):
    source, client = production.source, production
    account_ref = _account(client)
    items = _refresh_and_catalog(client, account_ref)
    assert [call['path'] for call in source.calls] == ['/api/session/list']
    assert source.calls[0]['method'] == 'GET'
    assert source.calls[0]['params'] == {'include_peer_sidechats': True}
    assert source.calls[0]['options']['max_response_bytes'] == 256 * 1024
    assert {item['display_name'] for item in items} == {'Local main', 'Local side'}
    assert all(item['source_status'] == 'partial' for item in items)
    assert all('native-main' not in json.dumps(item) and 'native-side' not in json.dumps(item)
               for item in items)


def test_production_send_drop_is_unknown_and_receipt_get_recovers_without_post_replay(production, monkeypatch):
    source, muse, root, client = production.source, production.muse, production.root, production
    account_ref = _account(client)
    session_ref = _main_ref(_refresh_and_catalog(client, account_ref))
    source.fail_post_after_record = False
    text = 'commit then lose response'
    token = hashlib.sha256(b'send-drop').hexdigest()
    digest = operation_digest(session_ref, 'muse_send_v1', 'send-drop', {'text': text})
    production.post_and_drop_response(f'/api/workbench/muse/sessions/{session_ref}/messages', {
        'schema_version': 1, 'request_id': 'send-drop', 'text': text,
    })
    assert len(source.post_results) == 1 and source.post_results[0][0] == 'send'

    # The remount/recovery path is strict read-only.  No original service
    # status/audit/claim/finish/lease or native client path is allowed here.
    # The recovery GET must use the strict RO path.  Keep the patch scoped to
    # that request so a subsequent ordinary retry can exercise the durable
    # claim/lease path and prove it still does not replay the source POST.
    with monkeypatch.context() as readonly:
        forbidden = ('_connect', 'account', 'audit', 'claim', 'finish', 'account_lease')
        for name in forbidden:
            readonly.setattr(muse.repository, name, lambda *args, _name=name, **kwargs:
                              pytest.fail(f'RO receipt called {_name}'))
        readonly.setattr(muse, '_client', lambda *args, **kwargs: pytest.fail('receipt reached native client'))
        recovered = _get(client, f'/sessions/{session_ref}/receipt', query_string={
            'protocol': 'muse_send_v1', 'token_digest': token, 'payload_digest': digest,
        })
    assert recovered.status_code == 200
    assert recovered.json['state'] == 'confirmed' and recovered.json['recovery_state'] == 'confirmed'
    # A remount/retry can POST through the normal idempotency path, but the
    # original unknown receipt remains authoritative and the business POST
    # count must stay one.
    retried = _post(client, f'/sessions/{session_ref}/messages', {
        'schema_version': 1, 'request_id': 'send-drop', 'text': 'commit then lose response',
    })
    assert retried.status_code == 200 and retried.json['state'] == 'confirmed'
    assert len(source.post_results) == 1
    assert root.joinpath('state', 'muse', 'muse.db').exists()


def test_production_cancel_and_decision_keep_exact_scope_revision_and_native_request_id(production):
    source, root, client = production.source, production.root, production
    account_ref = _account(client)
    session_ref = _main_ref(_refresh_and_catalog(client, account_ref, 'refresh-two'))
    cancel = _post(client, f'/sessions/{session_ref}/cancel', {
        'schema_version': 1, 'request_id': 'cancel-one',
    })
    assert cancel.status_code == 200 and cancel.json['state'] == 'confirmed'
    approvals = _get(client, f'/sessions/{session_ref}/approvals')
    assert approvals.status_code == 200 and len(approvals.json['items']) == 1
    approval_ref = approvals.json['items'][0]['approval_ref']
    decision = _post(client, f'/sessions/{session_ref}/decisions', {
        'schema_version': 1, 'request_id': 'decision-one',
        'approval_ref': approval_ref, 'decision': 'deny',
    })
    assert decision.status_code == 200 and decision.json['state'] == 'confirmed'
    writes = [(row['method'], row['path'], row['params']) for row in source.calls
              if row['method'] == 'POST']
    assert writes[0] == ('POST', '/chat/cancel', {'session_id': 'native-main'})
    assert writes[1][1] == '/approvals/native-approval/decide'
    assert writes[1][2]['expected_message_revision'] == 3
    assert writes[1][2]['decision'] == 'deny'
    with sqlite3.connect(root / 'state' / 'muse' / 'muse.db') as connection:
        receipt_rows = connection.execute(
            'SELECT request_id,action,connection_revision FROM receipts ORDER BY action').fetchall()
    assert ('approval:native-approval:3', 'approval', 1) in receipt_rows
    assert ('w5_' + '0' * 64, 'cancel', 1) not in receipt_rows
    assert all(row[2] == 1 for row in receipt_rows)


def test_production_owner_reimport_rejects_old_account_and_binding_identity(production):
    source, muse, client = production.source, production.muse, production
    account_ref = _account(client)
    session_ref = _main_ref(_refresh_and_catalog(client, account_ref, 'refresh-three'))
    muse.repository.import_login(OWNER, [{'name': 'hatch_sess', 'value': 'new-local-login'}], 'a', 'Reimported')
    assert _get(client, '/catalog', query_string={'account_ref': account_ref}).status_code == 409
    assert _get(client, f'/sessions/{session_ref}/open').status_code == 409
    assert source.calls == [{'method': 'GET', 'path': '/api/session/list', 'params': {'include_peer_sidechats': True},
                             'options': {'max_response_bytes': 256 * 1024}}]


def test_production_receipt_proof_and_tombstone_loss_are_distinct(production):
    source, root, client = production.source, production.root, production
    account_ref = _account(client)
    session_ref = _main_ref(_refresh_and_catalog(client, account_ref, 'refresh-four'))
    sent = _post(client, f'/sessions/{session_ref}/messages', {
        'schema_version': 1, 'request_id': 'send-confirmed', 'text': 'persisted',
    })
    assert sent.status_code == 200 and sent.json['state'] == 'confirmed'
    token, digest = sent.json['token_digest'], sent.json['proof']['digest']
    receipt_path = f'/sessions/{session_ref}/receipt'
    assert _get(client, receipt_path, query_string={
        'protocol': 'muse_send_v1', 'token_digest': token, 'payload_digest': digest,
    }).json['state'] == 'confirmed'
    with sqlite3.connect(root / 'state' / 'muse' / 'muse.db') as connection:
        connection.execute('DELETE FROM receipts')
    lost = _get(client, receipt_path, query_string={
        'protocol': 'muse_send_v1', 'token_digest': token, 'payload_digest': digest,
    })
    assert lost.status_code == 410 and lost.json['error'] == 'muse_receipt_evidence_lost'
    assert not source.post_results or len(source.post_results) == 1


def test_production_missing_key_keeps_local_open_and_receipt_but_live_write_503(production):
    source, root, client = production.source, production.root, production
    account_ref = _account(client)
    session_ref = _main_ref(_refresh_and_catalog(client, account_ref, 'refresh-five'))
    sent = _post(client, f'/sessions/{session_ref}/messages', {
        'schema_version': 1, 'request_id': 'before-key-loss', 'text': 'persisted',
    })
    token, digest = sent.json['token_digest'], sent.json['proof']['digest']
    key = root / 'state' / 'muse' / 'credentials.key'
    key.rename(key.with_name('credentials.key.saved'))
    opened = _get(client, f'/sessions/{session_ref}/open')
    assert opened.status_code == 200
    recovered = _get(client, f'/sessions/{session_ref}/receipt', query_string={
        'protocol': 'muse_send_v1', 'token_digest': token, 'payload_digest': digest,
    })
    assert recovered.status_code == 200 and recovered.json['state'] == 'confirmed'
    live = _post(client, f'/sessions/{session_ref}/messages', {
        'schema_version': 1, 'request_id': 'after-key-loss', 'text': 'must not dispatch',
    })
    assert live.status_code == 503 and not any(item[1] == '/chat/stream' for item in source.post_results[1:])
