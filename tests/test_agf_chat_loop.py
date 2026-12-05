"""Recoverable input errors keep the console open without implicit writes."""
from concurrent.futures import Future

import pytest

from tests.test_agf_chat_interactions import Peer, controller
from tools.provider_accounts_cli import AccountCliError


class ImmediateExecutor:
    def __init__(self, **kwargs):
        self.calls = []

    def submit(self, fn, *args):
        result = Future()
        try:
            result.set_result(fn(*args))
        except Exception as exc:
            result.set_exception(exc)
        return result

    def shutdown(self, **kwargs):
        return None


class Input:
    def __init__(self, *items):
        self.items = iter(items)

    def poll(self, timeout):
        item = next(self.items)
        if isinstance(item, BaseException):
            raise item
        return item

    def reset_input(self):
        self.reset = True


@pytest.mark.parametrize('kind', ['too_long', 'busy', 'lost_write'])
def test_correctable_errors_do_not_close_or_repeat_input(tmp_path, monkeypatch, kind):
    from tools import agf_agy_chat as module
    monkeypatch.setattr(module, 'ThreadPoolExecutor', ImmediateExecutor)
    peer = Peer()
    chat = controller(tmp_path, peer, started=True)
    if kind == 'too_long':
        inputs = Input(AccountCliError('chat_input_too_long'), '/status', '/exit')
    else:
        if kind == 'busy':
            peer.task['state'] = 'running'
        else:
            peer.lost = True
        inputs = Input('我的输入', '/status', '/exit')
    assert module._loop(chat, inputs) == 0
    assert len([body for path, body in peer.calls if path.endswith('/messages')]) == (kind == 'lost_write')
    if kind == 'lost_write':
        assert chat.record.pending['kind'] == 'message'


def test_recover_during_poll_is_deferred_once(tmp_path, monkeypatch):
    from tools import agf_agy_chat as module
    monkeypatch.setattr(module, 'ThreadPoolExecutor', ImmediateExecutor)
    peer = Peer()
    chat = controller(tmp_path, peer, started=True)
    recovered = []
    monkeypatch.setattr(chat, 'recover_answer', lambda: recovered.append(True))
    assert module._loop(chat, Input('/recover', '/status', '/exit')) == 0
    assert recovered == [True]


def test_cancel_discards_partial_terminal_input(tmp_path, monkeypatch):
    from tools import agf_agy_chat as module
    monkeypatch.setattr(module, 'ThreadPoolExecutor', ImmediateExecutor)
    peer = Peer()
    chat = controller(tmp_path, peer, started=True)
    peer.task['state'] = 'running'
    inputs = Input(None, KeyboardInterrupt(), '/exit')
    assert module._loop(chat, inputs) == 0
    assert getattr(inputs, 'reset', False)
    assert len([body for path, body in peer.calls if path.endswith('/control')]) == 1
