"""Independent W5 security review over real source and proof authorities."""
from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest
from flask import Flask

from hub.domain.workbench import WorkbenchError
from hub.domain.workbench_muse import MUSE_WARNING_CODES
from hub.infrastructure import muse_workbench_receipts
from hub.integrations.muse.client import MuseError
from tests.test_workbench_muse_service import opened, service  # noqa: F401 - shared real-store fixture


def wire_bytes(value):
    app = Flask(__name__)
    with app.app_context():
        return app.json.response(value).get_data()


def stored_facts(private):
    with sqlite3.connect(private.path) as connection:
        return {name: connection.execute(f'SELECT * FROM {name} ORDER BY 1,2,3').fetchall()
                for name in ('receipts', 'receipt_tombstones', 'workbench_muse_receipt_bindings')}


def send(core, ref, request='send-review', text='  public message 🌲\n'):
    return core.mutate('owner', ref, 'muse_send_v1',
                       {'schema_version': 1, 'request_id': request, 'text': text})


def test_canonical_decimal_source_sequence_projects_same_event_as_integer(service):
    core, remote, _, _ = service
    _, ref = opened(service)
    remote.events = [{'seq': '5', 'role': 'assistant', 'display_text': 'five'},
                     {'seq': 6, 'role': 'assistant', 'display_text': 'six'}]
    projected = core.history('owner', ref)
    assert [(row['sequence'], row['text']) for row in projected['events']] == [('5', 'five'), ('6', 'six')]
    assert projected['source_status'] == 'ok'
    remote.events[0]['seq'] = 5
    assert core.history('owner', ref)['events'] == projected['events']


@pytest.mark.parametrize('row', [
    {'visibility': None, 'display_text': 'PRIVATE_HIDDEN'},
    {'payload': {'visibility': 'internal'}, 'display_text': 'PRIVATE_HIDDEN'},
    {'display_text': 'PRIVATE_HIDDEN\x00'},
    {'display_text': 'PRIVATE_HIDDEN\x1b[0m'},
    {'display_text': '\ud800'},
    {'display_text': 'oversized' * 3000},
    {'event_name': 'delta.presentation', 'payload': {'kind': 'browser_task', 'data': {'title': '\ud800'}}},
    {'event_name': 'delta.presentation', 'payload': {'kind': 'browser_task', 'data': {'title': 'x' * 161}}},
    {'role': 'tool', 'display_text': 'PRIVATE_HIDDEN'},
])
def test_invalid_hidden_or_oversized_source_event_is_omitted_as_partial(service, row):
    core, remote, _, _ = service
    _, ref = opened(service)
    remote.events = [{'seq': 1, 'role': 'assistant', **row}]
    result = core.history('owner', ref)
    assert result['events'] == []
    assert result['source_status'] == 'partial' and result['warning_codes'] == ['upstream_item_invalid']
    assert 'PRIVATE_HIDDEN' not in json.dumps(result)


def test_only_public_text_and_exact_browser_card_fields_leave_source(service):
    core, remote, _, _ = service
    _, ref = opened(service)
    remote.events = [
        {'seq': 1, 'role': 'assistant', 'event_name': 'message.assistant', 'payload': {
            'content': [{'type': 'text', 'text': 'public'}, {'type': 'secret', 'text': 'PRIVATE_NESTED'}],
            'session_id': 'PRIVATE_SESSION', 'cookie': 'PRIVATE_COOKIE'}},
        {'seq': 2, 'role': 'assistant', 'event_name': 'delta.presentation', 'payload': {
            'kind': 'browser_task', 'data': {'title': 'Browser', 'status': 'completed', 'step_count': True,
                'current_site': {'url': 'https://example.com/PRIVATE_PATH?token=PRIVATE_COOKIE'},
                'latest_screenshot': {'url': 'sandbox://PRIVATE_IMAGE'}, 'account_id': 'PRIVATE_ACCOUNT'}}},
        {'seq': 3, 'role': 'assistant', 'payload': {'credential': 'PRIVATE_COOKIE', 'raw': 'PRIVATE_NESTED'}},
    ]
    result = core.history('owner', ref)
    assert len(result['events']) == 2 and result['events'][0]['text'] == 'public'
    assert set(result['events'][0]) == {'event_ref', 'sequence', 'role', 'text', 'status', 'cards'}
    assert result['events'][1]['cards'] == [{'type': 'browser_activity', 'title': 'Browser',
        'site_host': 'example.com', 'status': 'completed', 'step_count': None}]
    assert 'PRIVATE_' not in json.dumps(result)


@pytest.mark.parametrize('visibility', ['hidden', 'internal', False, None])
def test_explicit_private_content_or_card_visibility_is_not_public(service, visibility):
    core, remote, _, _ = service
    _, ref = opened(service)
    remote.events = [
        {'seq': 1, 'role': 'assistant', 'event_name': 'message.assistant', 'payload': {
            'content': [{'type': 'text', 'text': 'PRIVATE_CONTENT', 'visibility': visibility}]}},
        {'seq': 2, 'role': 'assistant', 'event_name': 'delta.presentation', 'payload': {
            'kind': 'browser_task', 'data': {'title': 'PRIVATE_CARD', 'visibility': visibility}}},
    ]
    result = core.history('owner', ref)
    assert result['events'] == [] and result['source_status'] == 'partial'
    assert 'PRIVATE_' not in json.dumps(result)


def test_history_cursor_cannot_cross_account_binding_or_accept_account_token(service):
    core, remote, _, _ = service
    account, first = opened(service)
    _, second = opened(service, 1)
    remote.events = [{'seq': 5, 'role': 'assistant', 'display_text': 'five'}]
    cursor = core.history('owner', first)['older_cursor']
    assert cursor is not None
    calls = len(remote.calls)
    for ref, token in [(second, cursor), (first, account)]:
        with pytest.raises(WorkbenchError) as error:
            core.history('owner', ref, cursor=token)
        assert error.value.status == 400
    assert len(remote.calls) == calls
    core.history('owner', first, cursor=cursor)
    assert remote.calls[-1][2]['before_seq'] == 5


def test_approval_token_cannot_cross_account_binding_or_be_replaced_by_history_cursor(service):
    core, remote, private, _ = service
    _, first = opened(service)
    _, second = opened(service, 1)
    approval = core.approvals('owner', first)['items'][0]['approval_ref']
    remote.events = [{'seq': 5, 'role': 'assistant', 'display_text': 'five'}]
    cursor = core.history('owner', first)['older_cursor']
    before = stored_facts(private)
    calls = len(remote.calls)
    for ref, token in [(second, approval), (first, cursor)]:
        with pytest.raises(WorkbenchError) as error:
            core.mutate('owner', ref, 'muse_decision_v1', {'schema_version': 1,
                'request_id': 'decision-review', 'approval_ref': token, 'decision': 'allow_once'})
        assert error.value.status == 400
    assert len(remote.calls) == calls and stored_facts(private) == before


def test_source_warning_merge_never_exceeds_public_ten_code_limit(service, monkeypatch):
    core, _, _, _ = service
    _, ref = opened(service)
    warnings = sorted(MUSE_WARNING_CODES - {'upstream_item_invalid'})
    assert len(warnings) == 9
    monkeypatch.setattr(core.muse, 'workbench_history_page', lambda *args: {
        'chat_events': [{'seq': 1, 'role': 'assistant', 'display_text': '\x00'}],
        'has_more_before': False, 'before_seq': None, 'source_status': 'partial', 'warning_codes': warnings})
    result = core.history('owner', ref)
    assert result['source_status'] == 'partial' and len(result['warning_codes']) <= 10
    assert 'upstream_item_invalid' in result['warning_codes']


def test_public_history_wire_bytes_never_exceed_512_kib(service):
    core, remote, _, _ = service
    _, ref = opened(service)
    remote.events = [{'seq': index + 1, 'role': 'assistant', 'display_text': '界' * 5000} for index in range(25)]
    assert len(json.dumps({'chat_events': remote.events, 'has_more': True}, ensure_ascii=False).encode()) < 512 * 1024
    with pytest.raises(WorkbenchError) as error:
        core.history('owner', ref)
    assert error.value.status == 503


def test_history_aggregate_overflow_rejects_503_and_preserves_operation_evidence(service):
    core, remote, private, _ = service
    _, ref = opened(service)
    operation = send(core, ref)
    before = stored_facts(private)
    # A private source adapter must never make the public adapter emit an
    # aggregate DTO beyond its declared limit, even with 60 individually valid
    # events. No operation receipt is touched by an oversized history page.
    remote.events = [{'seq': index + 1, 'role': 'assistant', 'display_text': 'x' * 16000} for index in range(40)]
    with pytest.raises(WorkbenchError) as error:
        core.history('owner', ref)
    assert error.value.status == 503 and stored_facts(private) == before
    receipt = core.receipt('owner', ref, protocol='muse_send_v1',
        token_digest=operation['token_digest'], payload_digest=operation['proof']['digest'])
    assert receipt['recovery_state'] == 'confirmed'


def test_receipt_cap_is_per_account_and_replays_known_proof_at_capacity(service, monkeypatch):
    core, remote, private, _ = service
    _, first = opened(service)
    _, second = opened(service, 1)
    monkeypatch.setattr(muse_workbench_receipts, 'MAX_PROOFS_PER_ACCOUNT', 1)
    original = send(core, first, 'at-capacity')
    before = stored_facts(private)
    calls = len(remote.calls)
    with pytest.raises(MuseError) as error:
        send(core, first, 'new-token')
    assert error.value.status == 503 and error.value.code == 'muse_receipt_capacity'
    assert len(remote.calls) == calls and stored_facts(private) == before
    assert send(core, first, 'at-capacity') == original
    assert len(remote.calls) == calls
    assert send(core, second, 'other-account')['state'] == 'confirmed'
    assert len(stored_facts(private)['workbench_muse_receipt_bindings']) == 2


def test_receipt_unavailable_keeps_proof_and_can_recover_when_schema_returns(service, monkeypatch):
    core, remote, private, _ = service
    _, ref = opened(service)
    operation = send(core, ref)
    with sqlite3.connect(private.path) as connection:
        connection.execute('UPDATE muse_workbench_receipt_meta SET minimum_reader_version=2')
    before = stored_facts(private)
    calls = len(remote.calls)
    monkeypatch.setattr(private, '_connect', lambda: pytest.fail('recovery entered lazy RW initializer'))
    with pytest.raises(MuseError) as error:
        core.receipt('owner', ref, protocol='muse_send_v1', token_digest=operation['token_digest'],
                     payload_digest=operation['proof']['digest'])
    assert error.value.status == 503
    assert stored_facts(private) == before and len(remote.calls) == calls
    with sqlite3.connect(private.path) as connection:
        connection.execute('UPDATE muse_workbench_receipt_meta SET minimum_reader_version=1')
    assert core.receipt('owner', ref, protocol='muse_send_v1', token_digest=operation['token_digest'],
                        payload_digest=operation['proof']['digest'])['recovery_state'] == 'confirmed'


def test_lost_approval_source_rejects_fresh_external_token_without_second_dispatch(service):
    core, remote, private, _ = service
    _, ref = opened(service)
    approval = core.approvals('owner', ref)['items'][0]['approval_ref']
    raw = {'schema_version': 1, 'request_id': 'approval-original', 'approval_ref': approval, 'decision': 'deny'}
    operation = core.mutate('owner', ref, 'muse_decision_v1', raw)
    with sqlite3.connect(private.path) as connection:
        source = connection.execute('SELECT source_request_id FROM workbench_muse_receipt_bindings').fetchone()[0]
        connection.execute('DELETE FROM receipts WHERE request_id=?', (source,))
        connection.execute('DELETE FROM receipt_tombstones WHERE request_id=?', (source,))
    before = stored_facts(private)
    writes = len([call for call in remote.calls if call[0] == 'POST'])
    with pytest.raises(MuseError) as error:
        core.mutate('owner', ref, 'muse_decision_v1', {**raw, 'request_id': 'approval-fresh'})
    assert error.value.code == 'muse_receipt_evidence_lost' and error.value.status == 410
    assert len([call for call in remote.calls if call[0] == 'POST']) == writes
    assert stored_facts(private) == before
    with pytest.raises(MuseError) as error:
        core.receipt('owner', ref, protocol='muse_decision_v1', token_digest=operation['token_digest'],
                     payload_digest=operation['proof']['digest'])
    assert error.value.status == 410
    with pytest.raises(MuseError) as error:
        core.receipt('owner', ref, protocol='muse_decision_v1',
            token_digest=hashlib.sha256(b'approval-fresh').hexdigest(), payload_digest='a' * 64)
    assert error.value.status == 404
