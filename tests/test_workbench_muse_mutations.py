"""W5 writes retain original Muse leases, builders and receipt authority."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import replace

import pytest

from hub.application.muse_service import MuseService
from hub.infrastructure.muse_repository import MuseRepository
from hub.infrastructure.muse_workbench_receipts import MuseReceiptBinding
from hub.integrations.muse.client import MuseError

LOGIN = [{'name': 'hatch_sess', 'value': 'fixture-only'}]
ACCOUNT = 'bound-account'
SESSION = 'bound-session'


def proof(protocol='muse_send_v1', token='token'):
    return MuseReceiptBinding('wmb_' + 'a' * 32, protocol,
        hashlib.sha256(token.encode()).hexdigest(), hashlib.sha256(('payload:' + token).encode()).hexdigest())


class Source:
    def __init__(self, events=None):
        self.events = events if events is not None else []
        self.calls = []
        self.approvals = [{'approval_id': 'native', 'session_id': SESSION, 'message_revision': 3, 'status': 'pending'}]
        self.error = None
        self.on_read = None

    def request(self, method, path, params=None, **options):
        self.events.append(('source', method, path))
        self.calls.append((method, path, params, options))
        if method == 'GET':
            if self.on_read is not None:
                self.on_read()
            return {'pending_approvals': self.approvals}
        if self.error is not None:
            raise self.error
        return {'private_result': 'kept only by original Muse receipts'}


class OrderedRepository:
    def __init__(self, events):
        self.events = events
        self.inside = False
        self.claims = []
        self.account_value = {'account_id': ACCOUNT, 'revision': 7, 'cookies': LOGIN}

    def account(self, owner, account_id):
        assert owner == 'owner' and account_id == ACCOUNT
        return self.account_value

    @contextmanager
    def account_lease(self, owner, account_id, expected_revision):
        assert not self.inside, 'nested Muse account lease'
        assert (owner, account_id, expected_revision) == ('owner', ACCOUNT, '7')
        self.events.append('lease_enter')
        self.inside = True
        try:
            yield self.account_value
        finally:
            self.inside = False
            self.events.append('lease_exit')
    def claim(self, *args, **kwargs):
        assert self.inside
        self.events.append('claim')
        self.claims.append((args, kwargs))
        return None  # noqa: RET501, PLR1711 - a new source receipt must dispatch.

    def finish(self, owner, request_id, state, result, account_id, expected_revision):
        assert self.inside
        self.events.append('finish')
        return {'request_id': request_id, 'state': state, 'result': result}


def ordered_service(*, allowed=True, enabled=True, reject_recheck=False):
    events = []
    repository = OrderedRepository(events)
    source = Source(events)

    @contextmanager
    def operation(owner):
        assert owner == 'owner'
        events.append('owner_enter')
        try:
            yield allowed
        finally:
            events.append('owner_exit')
    def owner_enabled(owner):
        assert repository.inside
        events.append('owner_check')
        return enabled

    def recheck():
        assert repository.inside
        events.append('binding_check')
        if reject_recheck:
            raise MuseError('muse_connection_changed', 'binding changed', 409)

    service = MuseService(repository, lambda cookies: source,
                          owner_enabled=owner_enabled, owner_operation=operation)
    return service, repository, source, events, recheck


def dispatch(service, kind, revision='7', *, recheck=lambda: None, bound_proof=None):
    protocol = {'send': 'muse_send_v1', 'cancel': 'muse_cancel_v1', 'decision': 'muse_decision_v1'}[kind]
    bound_proof = bound_proof or proof(protocol)
    if kind == 'send':
        return service.workbench_send('owner', SESSION, 'hello', 'w5_request', ACCOUNT, revision, bound_proof, recheck)
    if kind == 'cancel':
        return service.workbench_cancel('owner', SESSION, 'w5_request', ACCOUNT, revision, bound_proof, recheck)
    return service.workbench_decide('owner', SESSION, 'native', 'deny', 3,
                                    ACCOUNT, revision, bound_proof, recheck)


@pytest.mark.parametrize('kind', ['send', 'cancel', 'decision'])
def test_workbench_writes_owner_operation_original_lease_and_binding_recheck(kind):
    service, repository, source, events, recheck = ordered_service()
    result = dispatch(service, kind, recheck=recheck)
    assert result['state'] == 'confirmed'
    assert events[:4] == ['owner_enter', 'lease_enter', 'owner_check', 'binding_check']
    assert events[-2:] == ['lease_exit', 'owner_exit']
    assert events.count('lease_enter') == 1 and events.count('claim') == 1
    args, kwargs = repository.claims[0]
    assert kwargs == {'workbench_receipt_binding': proof({
        'send': 'muse_send_v1', 'cancel': 'muse_cancel_v1', 'decision': 'muse_decision_v1'}[kind])}
    assert args[4:6] == (ACCOUNT, 7)
    assert args[1] == ('approval:native:3' if kind == 'decision' else 'w5_request')
    assert args[2] == ('approval' if kind == 'decision' else kind)
    writes = [call for call in source.calls if call[0] == 'POST']
    assert len(writes) == 1
    if kind == 'decision':
        assert source.calls[0] == ('GET', '/approvals', None, {'service': 1, 'max_response_bytes': 256 * 1024})
        assert events.index('claim') > events.index(('source', 'GET', '/approvals'))
        assert events.count('binding_check') == 2 and events.count('owner_check') == 2
        assert writes[0][1:] == ('/approvals/native/decide', {'decision': 'deny',
            'expected_message_revision': 3, 'notification_channel': 'ui', 'reason': 'Agent Fleet 手动审批'}, {'service': 1})
    elif kind == 'send':
        assert writes[0][1] == '/chat/stream' and writes[0][3] == {'subscription': True}
    else:
        assert writes[0][1:] == ('/chat/cancel', {'session_id': SESSION}, {})


@pytest.mark.parametrize('kind', ['send', 'cancel', 'decision'])
@pytest.mark.parametrize('failure', ['operation', 'owner', 'binding'])
def test_workbench_revocation_never_claims_or_dispatches(kind, failure):
    service, repository, source, events, recheck = ordered_service(
        allowed=failure != 'operation', enabled=failure != 'owner', reject_recheck=failure == 'binding')
    with pytest.raises(MuseError) as error:
        dispatch(service, kind, recheck=recheck)
    assert error.value.status == (409 if failure == 'binding' else 403)
    assert not repository.claims and not source.calls
    if failure == 'operation':
        assert events == ['owner_enter', 'owner_exit']


@pytest.mark.parametrize('revision', [None, 7, True, '0', '07', '-1', '9007199254740992'])
def test_workbench_requires_explicit_canonical_account_revision_before_lease(revision):
    service, repository, source, events, recheck = ordered_service()
    with pytest.raises(MuseError) as error:
        dispatch(service, 'send', revision, recheck=recheck)
    assert error.value.status == 400
    assert not repository.claims and not source.calls and not events


@pytest.mark.parametrize('rows', [
    [],
    [{'approval_id': 'native', 'session_id': 'foreign', 'message_revision': 3, 'status': 'pending'}],
    [{'approval_id': 'native', 'session_id': SESSION, 'message_revision': 4, 'status': 'pending'}],
    [{'approval_id': 'native', 'session_id': SESSION, 'message_revision': 3, 'status': 'resolved'}],
    [{'approval_id': 'native', 'message_revision': 3, 'status': 'pending'}],
    [{'approval_id': 'native', 'session_id': SESSION, 'thread_id': 'foreign', 'message_revision': 3, 'status': 'pending'}],
    [{'approval_id': 'native', 'session_id': SESSION, 'message_revision': 3, 'status': 'pending'},
     {'approval_id': 'native', 'session_id': 'foreign', 'message_revision': 4, 'status': 'resolved'}],
])
def test_workbench_decision_requires_live_unambiguous_pending_scope_and_revision(rows):
    service, repository, source, _, recheck = ordered_service()
    source.approvals = rows
    with pytest.raises(MuseError) as error:
        dispatch(service, 'decision', recheck=recheck)
    assert error.value.status == 409
    assert not repository.claims and len(source.calls) == 1 and source.calls[0][0] == 'GET'


def test_workbench_decision_rechecks_binding_after_live_read():
    service, repository, source, events, recheck = ordered_service()
    source.on_read = lambda: events.append('binding_revoked')

    def changing_recheck():
        recheck()
        if 'binding_revoked' in events:
            raise MuseError('muse_connection_changed', 'binding changed', 409)

    with pytest.raises(MuseError) as error:
        dispatch(service, 'decision', recheck=changing_recheck)
    assert error.value.status == 409 and not repository.claims
    assert [row[0] for row in source.calls] == ['GET']


@pytest.fixture
def real_service(tmp_path):
    repository = MuseRepository(tmp_path / 'muse')
    repository.import_login('owner', LOGIN, ACCOUNT, 'Bound account')
    repository.migrate_workbench_receipts(enabled=True, backup_root=tmp_path / 'backup')
    source = Source()
    service = MuseService(repository, lambda cookies: source)
    return service, repository, source


@pytest.mark.parametrize('kind', ['send', 'cancel'])
@pytest.mark.parametrize('error_code,expected', [(None, 'confirmed'), ('muse_transport', 'unknown')])
def test_workbench_duplicate_uses_original_source_receipt_without_replay(real_service, kind, error_code, expected):
    service, repository, source = real_service
    if error_code:
        source.error = MuseError(error_code, 'fixture uncertain delivery')
    first = dispatch(service, kind, '1')
    restarted = MuseService(repository, lambda cookies: source)
    second = dispatch(restarted, kind, '1')
    assert first == second and first['state'] == expected
    assert len(source.calls) == 1 and source.calls[0][0] == 'POST'
    with sqlite3.connect(repository.path) as conn:
        assert conn.execute('SELECT count(*) FROM receipts').fetchone()[0] == 1
        assert conn.execute('SELECT count(*) FROM workbench_muse_receipt_bindings').fetchone()[0] == 1
    bound = proof('muse_send_v1' if kind == 'send' else 'muse_cancel_v1')
    assert repository.workbench_receipt_readonly('owner', ACCOUNT, '1', bound.binding_id,
        bound.protocol, bound.token_digest, bound.payload_digest)['state'] == expected


def test_workbench_send_and_original_send_share_identical_values_and_fingerprint(real_service):
    service, repository, source = real_service
    dispatch(service, 'send', '1')
    service.send('owner', SESSION, 'hello', 'old-send', account_id=ACCOUNT, expected_revision='1')
    assert source.calls[0] == source.calls[1]
    with sqlite3.connect(repository.path) as conn:
        rows = conn.execute('SELECT request_id,fingerprint FROM receipts ORDER BY request_id').fetchall()
    assert len(rows) == 2 and rows[0][1] == rows[1][1]
    expected = hashlib.sha256(json.dumps(['send', source.calls[0][2]], sort_keys=True,
                                        ensure_ascii=False).encode()).hexdigest()
    assert rows[0][1] == expected


def test_workbench_changed_payload_conflicts_before_second_business_post(real_service):
    service, _, source = real_service
    dispatch(service, 'send', '1')
    with pytest.raises(MuseError) as error:
        service.workbench_send('owner', SESSION, 'changed', 'w5_request', ACCOUNT, '1', proof(), lambda: None)
    assert error.value.code == 'muse_request_conflict' and len(source.calls) == 1


def test_original_account_reimport_waits_for_w5_business_write_lease(real_service):
    service, repository, source = real_service
    dispatch_started, release_dispatch = threading.Event(), threading.Event()
    original = source.request

    def blocked(method, path, params=None, **options):
        if method == 'POST':
            with sqlite3.connect(repository.path) as conn:
                assert conn.execute('SELECT count(*) FROM account_leases WHERE owner=? AND account_id=?',
                                    ('owner', ACCOUNT)).fetchone()[0] == 1
            dispatch_started.set()
            assert release_dispatch.wait(5)
        return original(method, path, params, **options)

    source.request = blocked
    writes = []
    sending = threading.Thread(target=lambda: writes.append(dispatch(service, 'send', '1')))
    sending.start()
    assert dispatch_started.wait(5)
    replaced, failures = [], []

    def reimport():
        try:
            replaced.append(service.import_login('owner',
                {'cookies': [{'name': 'hatch_sess', 'value': 'replacement', 'domain': 'muse.ai'}]}, ACCOUNT))
        except Exception as error:  # noqa: BLE001 - test captures thread failures
            failures.append(error)

    changing = threading.Thread(target=reimport)
    changing.start()
    time.sleep(0.15)
    assert changing.is_alive() and repository.account('owner', ACCOUNT)['revision'] == 1
    release_dispatch.set()
    sending.join(5)
    changing.join(5)
    assert not sending.is_alive() and not changing.is_alive() and not failures
    assert writes[0]['state'] == 'confirmed'
    assert repository.account('owner', ACCOUNT)['revision'] == 2


def test_workbench_native_decision_two_external_proofs_fan_into_one_original_receipt(real_service):
    service, repository, source = real_service
    first = proof('muse_decision_v1')
    second = replace(first, token_digest='b' * 64, payload_digest='c' * 64)
    assert dispatch(service, 'decision', '1', bound_proof=first)['state'] == 'confirmed'
    assert dispatch(service, 'decision', '1', bound_proof=second)['state'] == 'confirmed'
    assert [row[0] for row in source.calls] == ['GET', 'POST', 'GET']
    with sqlite3.connect(repository.path) as conn:
        assert conn.execute('SELECT request_id,action FROM receipts').fetchall() == [('approval:native:3', 'approval')]
        assert conn.execute('SELECT count(*) FROM workbench_muse_receipt_bindings').fetchone()[0] == 2


def test_legacy_mutate_does_not_pass_new_keyword_when_proof_is_absent():
    class LegacyRepository:
        def claim(self, owner, request_id, action, values, account_id, expected_revision,
                  required_auto_session, expected_settings_revision, required_auto_approve_all):
            return {'request_id': request_id, 'state': 'confirmed', 'result': {}}

    service = MuseService(LegacyRepository())
    assert service._mutate('owner', 'legacy', 'send', {}, lambda: pytest.fail('duplicate write'))['state'] == 'confirmed'


def test_legacy_send_cancel_and_manual_decision_preserve_protocol_and_no_new_kw():
    class LegacyRepository(OrderedRepository):
        def claim(self, *args):
            assert self.inside
            self.events.append('claim')
            self.claims.append((args, {}))
            return None  # noqa: RET501, PLR1711 - a new source receipt must dispatch.

    events = []
    repository = LegacyRepository(events)
    source = Source(events)
    service = MuseService(repository, lambda cookies: source)
    service.send('owner', SESSION, 'hello', 'legacy-send', account_id=ACCOUNT, expected_revision='7')
    service.cancel('owner', SESSION, 'legacy-cancel', account_id=ACCOUNT, expected_revision='7')
    service.decide('owner', 'native', 'deny', 3, account_id=ACCOUNT, expected_revision='7')
    assert [call[1] for call in source.calls] == ['/chat/stream', '/chat/cancel', '/approvals/native/decide']
    assert [entry[0][1] for entry in repository.claims] == ['legacy-send', 'legacy-cancel', 'approval:native:3']
    assert [entry[0][2] for entry in repository.claims] == ['send', 'cancel', 'approval']
    assert all(not kwargs for _, kwargs in repository.claims)


def test_automatic_approval_keeps_owner_operation_and_settings_authority():
    events = []
    repository = OrderedRepository(events)
    source = Source(events)

    @contextmanager
    def operation(owner):
        events.append('owner_enter')
        yield True
        events.append('owner_exit')

    service = MuseService(repository, lambda cookies: source, owner_operation=operation)
    service.decide('owner', 'native', 'allow_once', 3, automatic=True,
        account_id=ACCOUNT, expected_revision='7', required_auto_session=SESSION,
        expected_settings_revision=8)
    args, kwargs = repository.claims[0]
    assert args[1:4] == ('approval:native:3', 'auto_approve', {
        'decision': 'allow_once', 'expected_message_revision': 3, 'notification_channel': 'ui',
        'reason': 'Agent Fleet 自动审批'})
    assert args[6:8] == (SESSION, 8) and not kwargs
    assert events.index('lease_enter') < events.index('owner_enter') < events.index('claim') < events.index('owner_exit')
