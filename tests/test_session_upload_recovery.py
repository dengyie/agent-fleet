"""Finite upload passes preserve concurrent output and stop between requests."""
import threading
import json
import os

import pytest

from tests.test_session_uploader import _evt, make_spool
from tests.test_review_node_runner_capture import _cfg, _task, _Hub
from tools.session.runner_capture import RunnerCapture, replay_pending
from tools.session.uploader import SessionUploader


def test_idle_native_replay_skips_reopen_but_pending_ack_and_sweep_recover(tmp_path, monkeypatch):
    from tools.session import runner_capture as module
    cfg = _cfg(tmp_path)
    task = {**_task(), 'attempt_id': module.NATIVE_PREFIX + 'fixture'}
    capture = RunnerCapture(cfg, task, _Hub())
    capture.flush()
    record = capture.record
    root, sid = capture.root, capture.session_id
    capture.bridge.close()
    opened = []
    original = module.RunnerCapture

    def counted(*args, **kwargs):
        opened.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, 'RunnerCapture', counted)
    replay_pending(cfg, _Hub(), refresh_quiet=False)
    assert not opened
    replay_pending(cfg, _Hub(), refresh_quiet=True)
    assert len(opened) == 1
    cursor = root / (sid + '.agy-cursor')
    cursor.write_text(json.dumps({'pending': {'event_id': 'pending'}}))
    replay_pending(cfg, _Hub(), refresh_quiet=False)
    assert len(opened) == 2
    cursor.write_text('{}')
    checkpoint = root / sid / 'checkpoints' / (sid + '.json')
    data = json.loads(checkpoint.read_text())
    data['last_sequence'] += 1
    checkpoint.write_text(json.dumps(data))
    replay_pending(cfg, _Hub(), refresh_quiet=False)
    assert len(opened) == 3
    assert record.exists()


@pytest.mark.parametrize('endpoint', ['/api/session-events', '/api/runner-session-events'])
def test_session_ingest_budget_does_not_expand_poll_or_explicit_deadline(tmp_path, endpoint):
    from tests.test_provider_account_binding import load_runner
    from tools.session import sync
    from tools.supervisor.control_client_cli import _make_session_events_post
    from unittest.mock import patch
    from types import SimpleNamespace
    calls = []
    transport = SimpleNamespace(post_json=lambda *args, **kwargs: calls.append(kwargs) or (200, {}))
    cfg = SimpleNamespace(transport=transport, hub='https://fixture.invalid', machine='m', credential='fixture')
    runner = load_runner()
    runner.post_json(cfg, endpoint, [])
    assert calls[-1]['timeout'] == 60
    runner.post_json(cfg, '/api/commands/poll', {})
    assert calls[-1]['timeout'] == 15
    sync.post(cfg, endpoint, [], budget_s=.1)
    assert calls[-1]['timeout'] == 60 and 'deadline' in calls[-1]
    sync.post(cfg, endpoint, [])
    assert calls[-1]['timeout'] == 60
    with patch('tools.supervisor.control_client_cli._OutboundTransport', return_value=transport):
        _make_session_events_post(cfg.hub, 'fixture')([])
    assert calls[-1]['timeout'] == 60


@pytest.mark.skipif(os.name == 'nt', reason='POSIX open-file snapshot; Windows readers briefly deny replacement')
def test_continuation_record_updates_never_truncate_concurrent_reader(tmp_path):
    cfg = _cfg(tmp_path)
    capture = RunnerCapture(cfg, _task(), _Hub(), execution_cwd=tmp_path)
    try:
        capture._mark_closed(resumable=True)
        with capture.record.open('rb') as snapshot:
            before = snapshot.read()
            snapshot.seek(0)
            capture.begin_turn('next')
            assert snapshot.read() == before
        with capture.record.open('rb') as snapshot:
            before = snapshot.read()
            snapshot.seek(0)
            capture._mark_closed(resumable=True)
            assert snapshot.read() == before
    finally:
        capture.bridge.close()


def test_private_record_publication_retries_transient_windows_reader(tmp_path, monkeypatch):
    from tools import runner_source as module
    target = tmp_path / 'record.json'
    module.atomic_private_json(target, {'old': True})
    replace = module.os.replace
    attempts = []
    def busy(source, destination):
        attempts.append(source)
        if len(attempts) <= 2:
            error = PermissionError('fixture reader denies deletion')
            error.winerror = 32
            raise error
        replace(source, destination)
    monkeypatch.setattr(module.os, 'replace', busy)
    module.atomic_private_json(target, {'new': True})
    assert len(attempts) == 3 and len(set(attempts)) == 1
    assert json.loads(target.read_text()) == {'new': True}


@pytest.mark.parametrize('persistence_failure', [False, True])
def test_desktop_tool_cursor_skips_unshaped_records_but_never_failed_writes(tmp_path, monkeypatch, persistence_failure):
    from tools.session.sync import _sync_zcode_native_tool_events
    from tools.session import native_storage
    cfg = _cfg(tmp_path)
    capture = RunnerCapture(cfg, {**_task(), 'agent_type': 'zcode'}, _Hub())
    checkpoint = tmp_path / 'desktop.json'
    state = {'native_cursor': 0}
    monkeypatch.setattr(native_storage, 'read_events', lambda *args, **kwargs:
        ([{'kind': 'tool_result', 'payload': {}}], 1))
    # No normalized event is produced for this unsupported native shape;
    # any real spool rejection must still keep the cursor for retry.
    if persistence_failure:
        def reject(*args, **kwargs):
            raise RuntimeError('event_not_persisted')
        monkeypatch.setattr(capture.bridge, 'ingest_one', reject)
    else:
        monkeypatch.setattr(capture.bridge, '_normalize', lambda *args: [])
        monkeypatch.setattr(capture.bridge, '_state_event_from_raw', lambda *args: None)
        monkeypatch.setattr(capture.bridge, '_states_from_events', lambda *args: [])
    try:
        if persistence_failure:
            with pytest.raises(RuntimeError, match='event_not_persisted'):
                _sync_zcode_native_tool_events(capture, state, checkpoint, 'fixture')
            assert state['native_cursor'] == 0 and not checkpoint.exists()
        else:
            _sync_zcode_native_tool_events(capture, state, checkpoint, 'fixture')
            assert state['native_cursor'] == 1
            assert json.loads(checkpoint.read_text())['native_cursor'] == 1
    finally:
        capture.bridge.close()


def test_close_releases_fully_acked_final_segment_and_keeps_sequence(tmp_path):
    spool = make_spool(tmp_path)
    spool.append(_evt(1))
    spool.ack(1)
    assert spool.status()['machine_bytes'] > 0  # active tail cannot be removed yet
    spool.close()
    assert spool.status()['machine_bytes'] == 0
    recovered = make_spool(tmp_path)
    try:
        assert recovered.status()['next_sequence'] == 2
        assert recovered.status()['ack_sequence'] == 1
        recovered.append(_evt(2))
        assert [r['sequence'] for r in recovered.read_after(1, 10, 65536)] == [2]
    finally:
        recovered.close()


def test_close_never_compacts_an_ack_whose_checkpoint_failed(tmp_path, monkeypatch):
    from tools.session.spool import SpoolError
    spool = make_spool(tmp_path)
    spool.append(_evt(1))
    def failed():
        spool._checkpoint_dirty = True
        raise SpoolError('fixture_checkpoint')
    monkeypatch.setattr(spool, '_persist_checkpoint', failed)
    with pytest.raises(SpoolError):
        spool.ack(1)
    spool.close()
    assert spool.status()['machine_bytes'] > 0
    recovered = make_spool(tmp_path)
    try:
        assert recovered.status()['ack_sequence'] == 0
        assert [r['sequence'] for r in recovered.read_after(0, 10, 65536)] == [1]
    finally:
        recovered.close()


@pytest.mark.parametrize('batch_events', [1, 3])
def test_flush_pass_does_not_chase_concurrently_appended_events(tmp_path, batch_events):
    spool = make_spool(tmp_path)
    sent = []
    producing = True
    for sequence in range(1, 5):
        spool.append(_evt(sequence))

    def post(payload):
        batch = payload['events']
        sent.append([row['sequence'] for row in batch])
        # A live producer keeps filling the spool during every HTTP request.
        # Bound the broken implementation's loop so failure never hangs CI.
        if producing and len(sent) <= 4:
            spool.append(_evt(spool.status()['next_sequence']))
        return {'accepted_through': batch[-1]['sequence']}

    try:
        uploader = SessionUploader(post, spool=spool, batch_events=batch_events)
        assert uploader.flush_once() == 4
        assert sent == ([[1], [2], [3], [4]] if batch_events == 1 else [[1, 2, 3], [4]])
        expected = list(range(5, 5 + len(sent)))
        assert [row['sequence'] for row in spool.read_after(0, 100, 262144)] == expected
        producing = False
        assert uploader.flush_once() == len(expected)
        assert [sequence for batch in sent for sequence in batch] == list(range(1, 5)) + expected
    finally:
        spool.close()


@pytest.mark.parametrize('stop_before_request', [False, True])
def test_stop_keeps_unsubmitted_events_and_commits_inflight_ack(tmp_path, stop_before_request):
    spool = make_spool(tmp_path)
    stop = threading.Event()
    sent = []
    for sequence in range(1, 4):
        spool.append(_evt(sequence))
    if stop_before_request:
        stop.set()

    def post(payload):
        sent.append([row['sequence'] for row in payload['events']])
        stop.set()
        return {'accepted_through': payload['events'][-1]['sequence']}

    try:
        uploader = SessionUploader(post, spool=spool, batch_events=1)
        assert uploader.flush_once(should_stop=stop.is_set) == (0 if stop_before_request else 1)
        assert sent == ([] if stop_before_request else [[1]])
        assert spool.status()['ack_sequence'] == (0 if stop_before_request else 1)
    finally:
        spool.close()
    # Durable ACK and retained events survive reconstruction, not just memory.
    spool = make_spool(tmp_path)
    try:
        expected = [1, 2, 3] if stop_before_request else [2, 3]
        assert [row['sequence'] for row in spool.read_after(0, 100, 262144)] == expected
        recovered = []

        def recover(payload):
            recovered.extend(row['sequence'] for row in payload['events'])
            return {'accepted_through': payload['events'][-1]['sequence']}

        assert SessionUploader(recover, spool=spool).flush_once() == len(expected)
        assert recovered == expected
    finally:
        spool.close()


def test_capture_background_stop_finishes_only_the_inflight_batch(tmp_path):
    sent = []
    capture = None

    def post(cfg, path, events):
        sent.append([row['sequence'] for row in events])
        capture.stopping.set()
        return 200, {'accepted_through': events[-1]['sequence']}

    capture = RunnerCapture(_cfg(tmp_path), _task(), post)
    try:
        capture.bridge.uploader._batch_events = 1
        before = capture.bridge.spool.status()['last_sequence']
        assert before >= 2
        capture.start_upload()
        capture.worker.join(5)
        assert not capture.worker.is_alive()
        assert sent == [[1]]
        assert capture.bridge.spool.status()['ack_sequence'] == 1
        assert capture.bridge.spool.status()['last_sequence'] == before
        # finish() must still upload close events after background stop.
        capture.finish(0, resumable=True)
        assert capture.fully_acked()
    finally:
        capture.stop_upload()
        capture.bridge.close()


def test_history_replay_stop_releases_owner_and_preserves_remaining_events(tmp_path):
    cfg = _cfg(tmp_path)
    capture = RunnerCapture(cfg, _task(), _Hub(status=503))
    session_id = capture.session_id
    capture.finish(0, resumable=True)
    stop = threading.Event()
    sent = []

    def post(cfg, path, events):
        sent.append([row['sequence'] for row in events])
        stop.set()
        # Only part of the current request was accepted. The rest must wait.
        return 200, {'accepted_through': events[0]['sequence']}

    replay_pending(cfg, post, should_stop=stop.is_set)
    assert len(sent) == 1
    fresh = RunnerCapture(cfg, _task(), _Hub(), replay=True)
    try:
        assert fresh.session_id == session_id
        assert fresh.bridge.spool.status()['ack_sequence'] == 1
        assert fresh.bridge.spool.read_after(0, 100, 262144)
    finally:
        fresh.bridge.close()


def test_stop_after_spool_read_does_not_start_another_request(tmp_path, monkeypatch):
    spool = make_spool(tmp_path)
    stop = threading.Event()
    sent = []
    spool.append(_evt(1))
    read = spool.read_after

    def stop_after_read(*args):
        rows = read(*args)
        stop.set()
        return rows

    monkeypatch.setattr(spool, 'read_after', stop_after_read)
    try:
        uploader = SessionUploader(lambda payload: sent.append(payload), spool=spool)
        assert uploader.flush_once(should_stop=stop.is_set) == 0
        assert sent == []
        assert spool.status()['ack_sequence'] == 0
        assert len(read(0, 100, 262144)) == 1
    finally:
        spool.close()


def test_http_response_loss_and_stop_recover_original_events_after_restart(tmp_path):
    from tests.test_review_node_sync import _client

    cfg, client = _cfg(tmp_path), _client(tmp_path)
    stop = threading.Event()
    attempts = []
    lost = True

    def post(cfg, path, events):
        nonlocal lost
        attempts.append([row['event_id'] for row in events])
        response = client.post(path, json=events,
            headers={'X-Runner-Credential': 'pxed:secret'})
        assert response.status_code == 200
        if lost:
            lost = False
            stop.set()
            raise ConnectionError('accepted response was lost')
        return response.status_code, response.get_json()

    capture = RunnerCapture(cfg, _task(), post, process_group_id='group-task')
    session_id = capture.session_id
    capture.line('{"type":"item.completed","item":{"type":"agent_message","text":"retained reply"}}', strict=True)
    expected = [row['event_id'] for row in capture.bridge.spool.read_after(0, 100, 262144)]
    try:
        assert capture.flush(should_stop=stop.is_set) == 0
        assert capture.bridge.spool.status()['ack_sequence'] == 0
    finally:
        capture.bridge.close()
    fresh = RunnerCapture(cfg, _task(), post, replay=True)
    try:
        assert fresh.flush(should_stop=stop.is_set) == 0
        assert len(attempts) == 1
        stop.clear()
        assert fresh.flush(should_stop=stop.is_set) == len(expected)
        assert attempts == [expected, expected]
        assert fresh.fully_acked()
        events = client.get('/api/sessions/' + session_id + '/events?tail=1').get_json()['events']
        assert [row['event_id'] for row in events] == expected
        assert len({row['cursor'] for row in events}) == len(expected)
        assert [row['payload']['text'] for row in events if row['kind'] == 'assistant_message'] == ['retained reply']
    finally:
        fresh.bridge.close()
