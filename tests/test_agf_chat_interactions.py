"""Exact bindings and ambiguous delivery are independent of terminal rendering."""
from dataclasses import replace
import hashlib

import pytest

from tools.provider_accounts_cli import AccountCliError
from tests.test_agf_chat_recovery import store, record

TASK = 't-' + 'a' * 12
SID = 'runner_' + hashlib.sha256(b'mac').hexdigest()[:16] + '_attempt-1'
CID = 'cmd_' + 'b' * 32


def task():
    return {'task_id': TASK, 'machine': 'mac', 'project': 'project', 'requested_by': 'operator',
            'agent_type': 'agy', 'provider_account_id': 'pa_' + 'a' * 32, 'state': 'succeeded', 'session_id': SID}


def session():
    return {'session_id': SID, 'machine_id': 'mac', 'agent_family': 'agy', 'attempt_id': 'attempt-1',
            'managed': True, 'status': 'closed', 'current_state': 'completed',
            'message_delivery': {'available': True}, 'capabilities': ['native_resume'],
            'allowed_actions': ['append_user_turn', 'cancel_attempt', 'answer_native_request']}


class Peer:
    origin = 'https://fleet.example.test'

    def __init__(self):
        self.calls = []
        self.lost = False
        self.task = task()
        self.session = session()
        self.result = None
        self.events = []

    def request(self, path, body=None, **kwargs):
        self.calls.append((path, body))
        if body and path == '/api/tasks':
            if self.lost:
                raise AccountCliError('transport_unknown')
            return {'task': self.task}
        if path == '/api/tasks/' + TASK:
            return {'task': self.task}
        if path == '/api/sessions/' + SID:
            return {'session': self.session}
        if '/events?' in path:
            return {'events': self.events, 'next_cursor': self.events[-1]['cursor'] if self.events else path.split('after_cursor=')[1], 'has_more': False}
        if path.endswith('/interactions'):
            return {'ok': True, 'session_id': SID, 'interactions': []}
        if path.startswith('/api/provider-accounts/'):
            return {'account': {'account_id': 'pa_' + 'a' * 32, 'machine': 'mac', 'state': 'ready', 'enabled': True}}
        if path.endswith('/messages') or path.endswith('/control'):
            if self.lost:
                raise AccountCliError('transport_unknown')
            return {'session_id': SID, 'command_id': CID, 'status': 'pending'}
        if '/receipts/' in path:
            return {'receipt': {'command_id': CID, 'session_id': SID, 'machine_id': 'mac',
                                'status': 'succeeded', 'reason': 'appended'}}
        if '/results/' in path:
            if self.result is None:
                raise AccountCliError('http_404', status=404)
            return {'session_id': SID, 'result': self.result}
        raise AssertionError(path)


def controller(tmp_path, peer, *, started=False):
    from tools.agf_agy_chat import ChatController
    cache = store(tmp_path)
    row = record()
    if started:
        row = replace(row, task_id=TASK, session_id=SID, phase='idle')
    row = cache.save(row, expected_revision=None)
    return ChatController(peer, cache, row, cwd_resolver=lambda *args: '/fixture/worktree')


def test_empty_input_never_submits(tmp_path):
    peer = Peer()
    chat = controller(tmp_path, peer)
    chat.send_text('   ')
    assert not peer.calls and chat.record.task_id is None


def test_response_loss_retains_original_token_and_requires_original_text(tmp_path):
    peer = Peer()
    chat = controller(tmp_path, peer)
    peer.lost = True
    with pytest.raises(AccountCliError, match='transport_unknown'):
        chat.send_text('原始任务')
    pending = chat.store.load(chat.record.record_id).pending
    assert pending['kind'] == 'task'
    assert '原始任务' not in (chat.store.root / chat.store.name).read_text()
    peer.lost = False
    with pytest.raises(AccountCliError, match='chat_original_text_required'):
        chat.send_text('不同任务')
    chat.send_text('原始任务')
    writes = [body for path, body in peer.calls if path == '/api/tasks' and body]
    assert len(writes) == 2 and writes[0] == writes[1]
    assert chat.record.task_id == TASK


@pytest.mark.parametrize('field,value', [('requested_by', 'other'), ('machine', 'other'),
    ('project', 'other'), ('provider_account_id', None), ('task_id', 't-' + 'b' * 12)])
def test_binding_conflict_prevents_followup(tmp_path, field, value):
    peer = Peer()
    chat = controller(tmp_path, peer, started=True)
    peer.task[field] = value
    with pytest.raises(AccountCliError, match='chat_binding_changed'):
        chat.send_text('next')
    assert not any(body for _, body in peer.calls)


def test_delivery_receipt_is_not_turn_completion(tmp_path):
    peer = Peer()
    chat = controller(tmp_path, peer, started=True)
    chat.send_text('继续')
    assert chat.record.turn_command == CID and chat.record.phase == 'active'
    chat.refresh()
    assert chat.record.phase == 'active'
    with pytest.raises(AccountCliError, match='chat_turn_unconfirmed'):
        chat.send_text('不要重复')
    peer.result = {'command_id': CID, 'session_id': SID, 'task_id': TASK, 'execution_state': 'succeeded'}
    chat.refresh()
    assert chat.record.phase == 'idle'


def test_events_validate_entire_page_before_render_and_ack(tmp_path):
    peer = Peer()
    chat = controller(tmp_path, peer, started=True)
    peer.events = [{'session_id': SID, 'cursor': '1', 'kind': 'assistant_message', 'payload': {'text': '你好'}}]
    update = chat.refresh()
    assert chat.record.cursor == '0'
    chat.ack_events(update)
    assert chat.store.load(chat.record.record_id).cursor == '1'
    peer.events.append({**peer.events[0], 'session_id': 'wrong', 'cursor': '2'})
    with pytest.raises(AccountCliError, match='invalid_response'):
        chat.refresh()
    assert chat.record.cursor == '1'


def test_retained_binding_does_not_authorize_missing_worktree(tmp_path):
    peer = Peer()
    chat = controller(tmp_path, peer, started=True)
    chat.refresh()
    assert chat.binding is not None
    chat.cwd_resolver = lambda *args: None
    with pytest.raises(AccountCliError, match='chat_worktree_unverified'):
        chat.send_text('next')
    assert not any(body for _, body in peer.calls)


@pytest.mark.parametrize('status', ['expired', 'failed'])
def test_late_result_resolves_expired_or_failed_delivery(tmp_path, status):
    class LatePeer(Peer):
        def request(self, path, body=None, **kwargs):
            value = super().request(path, body, **kwargs)
            if '/receipts/' in path:
                value['receipt']['status'] = status
            return value

    peer = LatePeer()
    chat = controller(tmp_path, peer, started=True)
    chat.send_text('继续')
    chat.refresh()
    assert chat.record.phase == 'unknown'
    peer.result = {'command_id': CID, 'session_id': SID, 'task_id': TASK, 'execution_state': 'succeeded'}
    chat.refresh()
    assert chat.record.phase == 'idle'
    assert len([body for path, body in peer.calls if path.endswith('/messages')]) == 1
