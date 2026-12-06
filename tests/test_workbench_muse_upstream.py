"""W5 source reads: one bounded gateway request, exact account and no replay."""
from __future__ import annotations

import json
import threading
from contextlib import contextmanager

import pytest
from test_muse_native import responder_handshake

from hub.application.muse_service import MuseService
from hub.infrastructure.muse_repository import MuseRepository
from hub.integrations.muse import client as client_module
from hub.integrations.muse.client import MuseClient, MuseError
from hub.integrations.muse.protocol import (
    MAX_BODY,
    Cipher,
    FrameDecoder,
    decode,
    field,
    one,
)

LOGIN = [{'name': 'hatch_sess', 'value': 'test-source-only', 'domain': 'muse.ai'}]
CATALOG_BYTES = 256 * 1024
HISTORY_BYTES = 512 * 1024


class Source:
    def __init__(self, result):
        self.result, self.calls = result, []
        self.callback = None

    def request(self, method, path, params=None, **kwargs):
        self.calls.append((method, path, params, kwargs))
        if self.callback:
            self.callback()
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class Accounts:
    def __init__(self):
        self.account_value = {'account_id': 'bound-account', 'revision': 7, 'cookies': LOGIN}
        self.leases, self.inside = [], False

    def account(self, owner, account_id):
        assert owner == 'owner' and account_id == 'bound-account'
        return self.account_value

    @contextmanager
    def account_lease(self, owner, account_id, expected_revision):
        assert owner == 'owner' and account_id == 'bound-account' and str(expected_revision) == '7'
        self.leases.append((owner, account_id, expected_revision))
        self.inside = True
        try:
            yield self.account_value
        finally:
            self.inside = False


def source_service(result, *, enabled=lambda owner: True):
    source, accounts = Source(result), Accounts()
    service = MuseService(accounts, lambda cookies: source, owner_enabled=enabled)
    source.callback = lambda: accounts.inside or pytest.fail('upstream request escaped original account lease')
    return service, accounts, source


class Gateway:
    """Independent Noise responder with chunked real service frames."""
    def __init__(self, body):
        self.body, self.phase, self.queue, self.closed = body, 0, [], False
        self.received, self.requests = 0, []
        self.decoder = FrameDecoder()

    def send_binary(self, data):
        if self.phase == 0:
            second, self.finish = responder_handshake(data)
            self.queue.append(second)
        elif self.phase == 1:
            request_key, response_key = self.finish(data)
            self.request_cipher, self.response_cipher = Cipher(request_key), Cipher(response_key)
        else:
            assembled = self.decoder.feed(self.request_cipher.decrypt(data))
            if assembled is None:
                return
            frame = decode(one(decode(assembled), 2))
            request = decode(one(frame, 2))
            self.requests.append((one(request, 1), one(request, 2)))
            first = field(1, 200)
            blocks = [(3, first)]
            for offset in range(0, len(self.body), 32000):
                blocks.append((4, field(1, self.body[offset:offset + 32000])
                    + field(2, int(offset + 32000 >= len(self.body)))))
            for sequence, (kind, payload) in enumerate(blocks, 1):
                service = field(1, field(1, 1) + field(kind, payload))
                self.queue.append(self.response_cipher.encrypt(field(1, sequence) + field(3, 1) + field(4, service)))
        self.phase += 1

    def recv(self):
        self.received += 1
        return self.queue.pop(0)

    def settimeout(self, timeout):
        pass

    def close(self, **kwargs):
        self.closed = True


def gateway_client(body):
    gateway = Gateway(body)
    client = MuseClient(LOGIN, connector=lambda *args, **kwargs: gateway)
    client.credentials = lambda: ('vm-fixture', {'token': 'private-token'})
    return client, gateway


@pytest.mark.parametrize('budget', [False, True, 0, -1, 1.0, '256', None, MAX_BODY + 1])
def test_gateway_rejects_invalid_budget_before_credentials(budget):
    client = MuseClient(LOGIN)
    client.credentials = lambda: pytest.fail('invalid budget acquired credentials')
    with pytest.raises(ValueError, match='response budget'):
        client.request('GET', '/api/session/list', max_response_bytes=budget)


def test_gateway_smaller_budget_bounds_accumulator_before_growth_and_preserves_default(monkeypatch):
    extensions = []

    class RecordedBuffer(bytearray):
        def extend(self, data):
            extensions.append(len(self) + len(data))
            super().extend(data)

    monkeypatch.setattr(client_module, 'bytearray', RecordedBuffer, raising=False)
    raw = json.dumps({'sessions': [], 'private': 'x' * CATALOG_BYTES}).encode()
    client, gateway = gateway_client(raw)
    with pytest.raises(MuseError) as error:
        client.request('GET', '/api/session/list', {'include_peer_sidechats': True}, max_response_bytes=CATALOG_BYTES)
    assert error.value.code == 'muse_response_bounded'
    assert gateway.requests == [(b'GET', b'/api/session/list?include_peer_sidechats=true')]
    assert gateway.closed and max(extensions) <= CATALOG_BYTES
    extensions.clear()
    legacy, gateway = gateway_client(raw)
    assert legacy.request('GET', '/api/session/list')['sessions'] == []
    assert max(extensions) > CATALOG_BYTES and gateway.closed


def test_gateway_exact_positive_budget_and_subscription_use_same_cap():
    raw = b'{"sessions":[]}'
    client, _ = gateway_client(raw)
    assert client.request('GET', '/api/session/list', max_response_bytes=len(raw)) == {'sessions': []}
    client, _ = gateway_client(raw)
    with pytest.raises(MuseError) as error:
        client.request('POST', '/chat/stream', {}, subscription=True, max_response_bytes=len(raw) - 1)
    assert error.value.code == 'muse_response_bounded'


@pytest.mark.parametrize('rows', [[], [{'session_id': 'main', 'title': 'Muse title'}]])
def test_catalog_success_is_never_complete_and_never_invents_upstream_paging(rows):
    service, accounts, source = source_service({'sessions': rows, 'complete': True, 'next_cursor': 'untrusted'})
    page = service.workbench_catalog_page('owner', 'bound-account', '7')
    assert set(page) == {'items', 'source_status', 'warning_codes', 'observed_at', 'complete'}
    assert page['source_status'] == 'partial' and page['complete'] is False
    assert page['warning_codes'] == ['upstream_pagination_unverified']
    assert page['observed_at'].endswith('Z')
    assert len(accounts.leases) == 1
    assert source.calls == [('GET', '/api/session/list', {'include_peer_sidechats': True}, {'max_response_bytes': CATALOG_BYTES})]
    assert service.worker is None
    if rows:
        assert page['items'] == [{'upstream_session_id': 'main', 'display_name': 'Muse title',
            'activity_at': None, 'activity_state': 'unknown'}]


def test_catalog_candidate_budget_omits_invalid_duplicate_rows_and_private_fields():
    rows = [{'session_id': 'same', 'title': '<img src=x onerror=alert(1)>', 'status': 'completed',
        'cookies': 'PRIVATE', 'body': 'PRIVATE', 'account_id': 'PRIVATE'},
        {'session_id': 'same', 'title': 'duplicate'}, {'session_id': 'bad/id'},
        {'session_id': '..'}, {'session_id': 'safe', 'title': 'x' * 1000,
         'activity_at': '2026-12-02T00:00:00Z', 'activity_state': 'running'}]
    rows.extend({'session_id': f'session-{index}', 'title': 'bounded'} for index in range(210))
    service, _, source = source_service({'sessions': rows})
    page = service.workbench_catalog_page('owner', 'bound-account', '7')
    assert len(page['items']) == 197
    assert len(source.calls) == 1 and page['complete'] is False
    assert set(page['warning_codes']) == {'upstream_pagination_unverified', 'upstream_items_bounded', 'upstream_item_invalid'}
    assert len({row['upstream_session_id'] for row in page['items']}) == len(page['items'])
    assert all(set(row) == {'upstream_session_id', 'display_name', 'activity_at', 'activity_state'} for row in page['items'])
    assert 'PRIVATE' not in json.dumps(page)
    safe = next(row for row in page['items'] if row['upstream_session_id'] == 'safe')
    assert len(safe['display_name']) <= 120 and len(safe['display_name'].encode()) <= 512
    assert safe['activity_state'] == 'running'
    assert page['items'][0]['activity_state'] == 'unknown', 'historical completed does not prove current idle'


@pytest.mark.parametrize('result,warning', [
    ({}, 'upstream_item_invalid'), ({'sessions': {}}, 'upstream_item_invalid'),
    (MuseError('muse_response_bounded', 'PRIVATE'), 'upstream_response_bounded'),
    (MuseError('muse_transport', 'PRIVATE'), 'upstream_unavailable'),
])
def test_catalog_failure_does_not_become_empty_success(result, warning):
    service, _, source = source_service(result)
    page = service.workbench_catalog_page('owner', 'bound-account', '7')
    assert page['items'] == [] and page['source_status'] == 'unavailable'
    assert page['complete'] is False and page['observed_at'] is None
    assert warning in page['warning_codes'] and len(source.calls) == 1
    assert 'PRIVATE' not in json.dumps(page)


def test_source_read_rechecks_owner_after_network_and_requires_explicit_account_revision():
    active = [True]
    service, _, source = source_service({'sessions': []}, enabled=lambda owner: active[0])
    source.callback = lambda: active.__setitem__(0, False)
    with pytest.raises(MuseError) as error:
        service.workbench_catalog_page('owner', 'bound-account', '7')
    assert error.value.status == 403 and len(source.calls) == 1
    for account, revision in [(None, '7'), ('bound-account', None), ('bound-account', True),
        ('bound-account', '07'), ('bound-account', 7.0)]:
        active[0] = True
        with pytest.raises(MuseError):
            service.workbench_catalog_page('owner', account, revision)
    assert len(source.calls) == 1
    active[0] = False
    with pytest.raises(MuseError):
        service.workbench_catalog_page('owner', 'bound-account', '7')
    assert len(source.calls) == 1


def test_history_reads_one_exact_page_and_exposes_only_valid_decreasing_sequences():
    result = {'chat_events': [
        {'seq': 6, 'role': 'assistant', 'display_text': 'six'},
        {'seq': '5', 'role': 'user', 'display_text': 'five'},
        {'seq': 5, 'display_text': 'duplicate'}, {'seq': True}, {'seq': '04'},
        {'seq': 10}, {'seq': -1}, {'seq': 2**53}], 'has_more': True}
    service, accounts, source = source_service(result)
    page = service.workbench_history_page('owner', 'main', 8, 'bound-account', '7')
    assert page['chat_events'] == result['chat_events'][:2]
    assert page['has_more_before'] is True and page['before_seq'] == 5
    assert page['source_status'] == 'partial' and page['warning_codes'] == ['upstream_item_invalid']
    assert source.calls == [('GET', '/chat/history', {'session_id': 'main', 'limit': 60,
        'transcript_mode': 'messages', 'before_seq': 8}, {'max_response_bytes': HISTORY_BYTES})]
    assert len(accounts.leases) == 1
    for cursor in [False, True, 0, -1, 1.0, '8', 2**53]:
        with pytest.raises(MuseError):
            service.workbench_history_page('owner', 'main', cursor, 'bound-account', '7')
    assert len(source.calls) == 1


def test_history_over_return_uses_60_candidate_budget_and_never_drains_after_pages():
    service, _, source = source_service({'chat_events': [{'seq': index} for index in range(70)], 'has_more': True})
    page = service.workbench_history_page('owner', 'main', None, 'bound-account', '7')
    assert len(page['chat_events']) == 60 and len(source.calls) == 1
    assert page['before_seq'] == 0 and page['has_more_before'] is False
    assert page['source_status'] == 'partial' and 'upstream_items_bounded' in page['warning_codes']
    assert 'after' not in source.calls[0][2] and 'continuation' not in source.calls[0][2]


def test_history_explicit_source_scope_cannot_cross_the_bound_session():
    events = [{'seq': 1, 'session_id': 'main'}, {'seq': 2, 'session_id': 'other'},
        {'seq': 3, 'session_id': 'main', 'scope': {'thread_id': 'other'}},
        {'seq': 4, 'scope': None}, {'seq': 5, 'display_text': 'request-scoped event'}]
    service, _, _ = source_service({'chat_events': events, 'has_more': False})
    page = service.workbench_history_page('owner', 'main', None, 'bound-account', '7')
    assert page['chat_events'] == [events[0], events[-1]]
    assert page['source_status'] == 'partial' and page['warning_codes'] == ['upstream_item_invalid']


def test_approvals_require_exact_consistent_native_scope_pending_status_and_revision():
    approvals = [
        {'approval_id': 'a1', 'status': 'pending', 'message_revision': 0, 'session_id': 'main', 'display': {'private': 'PRIVATE'}},
        {'approval_id': 'a2', 'status': 'pending', 'message_revision': 2, 'scope': {'runtime_request_trace': {'thread_id': 'main'}}},
        {'approval_id': 'a3', 'status': 'pending', 'message_revision': 3, 'session_id': 'main', 'scope': {'thread_id': 'other'}},
        {'approval_id': 'a4', 'status': 'pending', 'message_revision': 4},
        {'approval_id': 'a5', 'status': 'approved', 'message_revision': 5, 'thread_id': 'main'},
        {'approval_id': 'a6', 'status': 'pending', 'message_revision': True, 'session_id': 'main'},
        {'approval_id': 'a7', 'message_revision': 7, 'session_id': 'main'},
        {'approval_id': 'a8', 'status': 'pending', 'message_revision': 8, 'session_id': 'main', 'scope': {'thread_id': None}},
        {'approval_id': 'a9', 'status': 'pending', 'message_revision': 9, 'scope': 'invalid'},
    ]
    service, _, source = source_service({'pending_approvals': approvals})
    page = service.workbench_approvals_page('owner', 'main', 'bound-account', '7')
    assert page['pending_approvals'] == [
        {'approval_id': 'a1', 'message_revision': 0, 'session_id': 'main', 'status': 'pending'},
        {'approval_id': 'a2', 'message_revision': 2, 'session_id': 'main', 'status': 'pending'}]
    assert page['source_status'] == 'partial' and page['warning_codes'] == ['upstream_item_invalid']
    assert 'PRIVATE' not in json.dumps(page)
    assert source.calls == [('GET', '/approvals', None, {'service': 1, 'max_response_bytes': CATALOG_BYTES})]


def test_approval_page_is_bounded_and_duplicate_identity_is_ambiguous():
    rows = [{'approval_id': f'a{index}', 'status': 'pending', 'message_revision': index,
        'thread_id': 'main'} for index in range(110)]
    rows[1] = {**rows[0], 'message_revision': 2}
    service, _, source = source_service({'pending_approvals': rows})
    page = service.workbench_approvals_page('owner', 'main', 'bound-account', '7')
    assert len(page['pending_approvals']) == 98 and len(source.calls) == 1
    assert not any(row['approval_id'] == 'a0' for row in page['pending_approvals'])
    assert set(page['warning_codes']) == {'upstream_items_bounded', 'upstream_item_invalid'}


def test_approval_identity_repeated_with_another_scope_is_not_actionable():
    rows = [{'approval_id': 'duplicate', 'status': 'pending', 'message_revision': 1, 'session_id': 'main'},
        {'approval_id': 'duplicate', 'status': 'pending', 'message_revision': 2, 'session_id': 'other'}]
    service, _, _ = source_service({'pending_approvals': rows})
    page = service.workbench_approvals_page('owner', 'main', 'bound-account', '7')
    assert page['pending_approvals'] == [] and page['source_status'] == 'partial'


@pytest.mark.parametrize('method,result', [
    ('history', {'chat_events': [], 'has_more': False}),
    ('approvals', {'pending_approvals': []}),
])
def test_history_and_approvals_empty_valid_pages_and_transport_failure_stay_distinct(method, result):
    service, _, source = source_service(result)
    read = (lambda: service.workbench_history_page('owner', 'main', None, 'bound-account', '7')) if method == 'history' else (
        lambda: service.workbench_approvals_page('owner', 'main', 'bound-account', '7'))
    assert read()['source_status'] == 'ok'
    source.result = MuseError('muse_response_bounded', 'PRIVATE')
    page = read()
    assert page['source_status'] == 'unavailable' and page['warning_codes'] == ['upstream_response_bounded']
    assert 'PRIVATE' not in json.dumps(page) and len(source.calls) == 2


@pytest.mark.parametrize('kind', ['catalog', 'history'])
def test_real_account_change_waits_for_bounded_read_lease_and_old_revision_has_no_fallback(tmp_path, kind):
    first, second = MuseRepository(tmp_path / 'muse'), MuseRepository(tmp_path / 'muse')
    first.import_login('owner', LOGIN, 'bound-account', 'fixture')
    revision = first.account('owner', 'bound-account')['revision']
    entered, release, changed, started = (threading.Event() for _ in range(4))
    source = Source({'sessions': [], 'chat_events': [], 'has_more': False})
    source.callback = lambda: (entered.set(), release.wait(5))
    service = MuseService(first, lambda cookies: source)
    errors = []

    def read():
        try:
            if kind == 'catalog':
                service.workbench_catalog_page('owner', 'bound-account', str(revision))
            else:
                service.workbench_history_page('owner', 'main', None, 'bound-account', str(revision))
        except Exception as error:  # noqa: BLE001 - thread failures must be asserted by the parent test
            errors.append(error)

    def replace():
        started.set()
        with second.account_change('owner', 'bound-account'):
            second.import_login('owner', [{**LOGIN[0], 'value': 'replacement'}], 'bound-account', 'replacement')
        changed.set()

    reader, changer = threading.Thread(target=read), threading.Thread(target=replace)
    reader.start()
    try:
        assert entered.wait(3)
        changer.start(); assert started.wait(3)
        assert not changed.wait(.1), 'reimport cannot bypass the active source account lease'
    finally:
        release.set(); reader.join(5)
        if changer.ident is not None:
            changer.join(5)
        service.close()
    assert changed.is_set() and errors == []
    assert second.account('owner', 'bound-account')['revision'] != revision
    with pytest.raises(MuseError) as error:
        service.workbench_catalog_page('owner', 'bound-account', str(revision))
    assert error.value.code == 'muse_connection_changed' and len(source.calls) == 1
