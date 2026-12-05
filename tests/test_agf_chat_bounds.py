"""Measured in-process bounds for incremental conversation projection."""
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import gc
import json
import os
import threading
import tracemalloc

import pytest

from tests.test_agf_chat_interactions import Peer, controller, SID, CID, TASK
from tools.provider_accounts_cli import AccountCliError


def test_ten_thousand_events_do_not_accumulate_history(tmp_path):
    peer = Peer()
    chat = controller(tmp_path, peer, started=True)
    tracemalloc.start()
    try:
        for index in range(2500):
            peer.calls.clear()
            peer.events = [{'session_id': SID, 'cursor': str(index * 4 + offset + 1),
                'kind': 'assistant_message', 'payload': {'text': '中' * 1000}} for offset in range(4)]
            update = chat.refresh()
            chat.ack_events(update)
        current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert chat.record.cursor == '10000'
    assert peak < 8 * 1024 * 1024
    assert len(chat.store.list()) == 1
    assert (chat.store.root / chat.store.name).stat().st_size < 1024
    print(json.dumps({'events': 10000, 'current_bytes': current, 'peak_bytes': peak}))


def _handles():
    if os.name != 'nt':
        return len(os.listdir('/dev/fd'))
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    count = wintypes.DWORD()
    assert kernel.GetProcessHandleCount(kernel.GetCurrentProcess(), ctypes.byref(count))
    return count.value


@pytest.mark.parametrize('parallel', [1, 2])
def test_two_hundred_turns_keep_bounded_records_and_reclaim_workers(tmp_path, parallel):
    gc.collect()
    before = _handles()
    threads = set(threading.enumerate())
    peers = [Peer() for _ in range(parallel)]
    chats = [controller(tmp_path / str(i), peer, started=True) for i, peer in enumerate(peers)]

    def run(peer, chat):
        tokens = set()
        for index in range(200 // parallel):
            peer.calls.clear()
            chat.send_text(f'消息 {index}')
            tokens.add(next(body['client_token'] for path, body in peer.calls if path.endswith('/messages')))
            peer.result = {'command_id': CID, 'session_id': SID, 'task_id': TASK, 'execution_state': 'succeeded'}
            chat.refresh()
            assert chat.record.phase == 'idle'
        assert len(chat.store.list()) == 1
        assert chat.record.session_id == SID
        assert (chat.store.root / chat.store.name).stat().st_size < 1024
        return tokens

    tracemalloc.start()
    try:
        with ThreadPoolExecutor(max_workers=parallel, thread_name_prefix='chat-bound-fixture') as executor:
            results = list(executor.map(run, peers, chats))
        current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    gc.collect()
    after = _handles()
    assert len(set.union(*results)) == 200
    assert set(threading.enumerate()) <= threads
    # Windows keeps a small runtime handle cache (and the test runner itself
    # may rotate console/coverage handles); assert a bounded delta rather than
    # treating that platform bookkeeping as a chat leak.
    assert after <= before + (8 if os.name == 'nt' else 2)
    assert peak < 8 * 1024 * 1024
    print(json.dumps({'fixture_turns': 200, 'parallel': parallel, 'current_bytes': current,
        'peak_bytes': peak, 'handles_before': before, 'handles_after': after}))


def test_same_session_two_clients_cannot_submit_concurrently(tmp_path):
    from tools.agf_agy_chat import ChatController
    peer = Peer()
    a = controller(tmp_path, peer, started=True)
    b = ChatController(peer, a.store, replace(a.record), cwd_resolver=lambda *args: '/fixture/worktree')
    a.send_text('first')
    with pytest.raises(AccountCliError, match='chat_record_changed'):
        b.send_text('second')
    assert len([body for path, body in peer.calls if path.endswith('/messages')]) == 1
