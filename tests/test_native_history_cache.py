"""Node-backed payload eviction preserves the Hub's original event identity."""
import json
import os
import sqlite3

import pytest

from test_review_node_sync import _cfg, _client, _line


def capture(tmp_path):
    from tools.session.sync import sync_file
    cfg, client = _cfg(tmp_path), _client(tmp_path)
    cfg.supervisor_enabled = True
    cfg.supervisor_credential = 'supervisor-test'
    cfg.supervisor_public_key = b'x' * 32
    native = tmp_path / 'native.jsonl'
    native.write_text(_line('你好 old context') + _line('latest context'), encoding='utf-8')
    def send(config, path, body):
        response = client.post(path, json=body, headers={'X-Runner-Credential': 'pxed:secret'})
        return response.status_code, response.get_json()
    sync_file(cfg, 'codex', native, send)
    fleet = client.application.extensions['fleet']
    repo = fleet['repositories']['transcript']
    sid = client.get('/api/sessions').get_json()['sessions'][0]['session_id']
    return cfg, client, repo, sid, native


def test_native_jsonl_can_evict_and_restore_without_changing_cursor_or_ack(tmp_path):
    from tools.session.native_history import NativeHistoryReader
    cfg, client, repo, sid, native = capture(tmp_path)
    original = repo.read_redacted(sid)
    ack = repo.contiguous_sequence(sid)
    removed = repo.evict_native_payloads(now=10**10, keep_events=0)
    assert removed >= 4
    evicted = repo.read_redacted(sid)
    refs = [{'event_id': e['event_id'], 'ref': e['native_ref']} for e in evicted if e.get('content_state') == 'on_node']
    restored = NativeHistoryReader(cfg).read(sid, refs)
    assert repo.restore_native_payloads(sid, restored) == len(refs)
    assert repo.read_redacted(sid) == original
    assert repo.contiguous_sequence(sid) == ack
    assert native.read_text(encoding='utf-8') == _line('你好 old context') + _line('latest context')


def test_legacy_payload_without_native_locator_is_not_evicted(tmp_path):
    cfg, client, repo, sid, _ = capture(tmp_path)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('DELETE FROM native_cache')
    before = repo.read_redacted(sid)
    assert repo.evict_native_payloads(now=10**10, keep_events=0) == 0
    assert repo.read_redacted(sid) == before


def test_changed_native_source_never_restores_different_content(tmp_path):
    from tools.session.native_history import NativeHistoryReader
    cfg, client, repo, sid, path = capture(tmp_path)
    repo.evict_native_payloads(now=10**10, keep_events=0)
    refs = [{'event_id': e['event_id'], 'ref': e['native_ref']} for e in repo.read_redacted(sid) if e.get('native_ref')]
    path.write_text(_line('WRONG CONTENT'), encoding='utf-8')
    result = NativeHistoryReader(cfg).read(sid, refs)
    assert all(row.get('error') == 'native_source_changed' for row in result)
    assert repo.restore_native_payloads(sid, result) == 0


def wire_supervisor(tmp_path, client):
    if os.name == 'nt':
        pytest.skip('Hub command storage uses POSIX ownership; node signed-read coverage runs on Windows')
    from fleet_core.control import generate_ed25519_keypair
    from hub.application.supervisor_service import SupervisorService
    from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
    private, public = generate_ed25519_keypair()
    service = SupervisorService(signing_key=private, append_user_turn_enabled=True,
        command_repository=SupervisorCommandRepository(tmp_path / 'commands' / 'commands.db'))
    fleet = client.application.extensions['fleet']
    fleet['services']['sessions'].supervisor = service
    fleet['services']['supervisor'] = service
    client.application.config['SUPERVISOR_CREDENTIALS'] = {'pxed': 'supervisor-test', 'other': 'other-test'}
    return service, public


def test_http_lost_report_reply_retries_original_page_with_identical_events(tmp_path):
    from tools.session.native_history import NativeHistoryReader
    from tools.supervisor.control_client import ControlClient, NonceStore
    cfg, client, repo, sid, _ = capture(tmp_path)
    supervisor, public = wire_supervisor(tmp_path, client)
    url = '/api/sessions/' + sid + '/events?tail=1&limit=10'
    original = client.get(url).get_json()
    repo.evict_native_payloads(now=10**10, keep_events=0)
    response = client.get(url)
    assert response.status_code == 503
    assert response.get_json()['error'] == 'native_history_pending'
    assert response.headers['Retry-After'] == '2'
    assert 'events' not in response.get_json()
    assert client.get(url).status_code == 503
    commands = supervisor.poll('pxed')
    assert len(commands) == 1
    assert commands[0]['action'] == 'read_native_history'
    def transport(path, data, headers):
        reply = client.post(path, json=data, headers=headers)
        if path.endswith('/report'):
            assert reply.status_code == 200
            raise OSError('simulated lost HTTP response')
        return reply.status_code, reply.get_json()
    # A history query must never touch process-control methods or a manifest.
    control = ControlClient(hub_url='http://localhost', machine_id='pxed', credential='supervisor-test',
        hub_public_key=public, public_supervisor=object(), transport=transport,
        nonce_store=NonceStore(tmp_path / 'nonces'), native_history=NativeHistoryReader(cfg))
    control._handle_command(commands[0])
    restored = client.get(url)
    assert restored.status_code == 200
    assert restored.get_json() == original
    encoded = restored.get_data(as_text=True)
    assert 'native_ref' not in encoded and str(tmp_path) not in encoded


def test_concurrent_page_requests_coalesce_one_command_and_one_restore(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from tools.session.native_history import NativeHistoryReader
    cfg, client, repo, sid, _ = capture(tmp_path)
    supervisor, _ = wire_supervisor(tmp_path, client)
    repo.evict_native_payloads(now=10**10, keep_events=0)
    service = client.application.extensions['fleet']['services']['sessions']
    with ThreadPoolExecutor(max_workers=8) as pool:
        replies = list(pool.map(lambda _: service.session_events(sid, actor='same-operator'), range(8)))
    assert all(r['history']['state'] == 'pending' for r in replies)
    commands = supervisor.poll('pxed')
    assert len(commands) == 1
    items = NativeHistoryReader(cfg).read(sid, commands[0]['payload']['items'])
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: repo.restore_native_payloads(sid, items), range(4)))
    with sqlite3.connect(repo.db_path) as db:
        actual = db.execute('SELECT SUM(cached_bytes),COUNT(*) FROM native_cache WHERE cached_bytes>0').fetchone()
        totals = db.execute("SELECT bytes,count FROM native_cache_totals WHERE session_id='' ").fetchone()
    assert actual == totals


def test_machine_credentials_cannot_query_and_wrong_node_cannot_report(tmp_path):
    cfg, client, repo, sid, _ = capture(tmp_path)
    supervisor, _ = wire_supervisor(tmp_path, client)
    repo.evict_native_payloads(now=10**10, keep_events=0)
    url = '/api/sessions/' + sid + '/events'
    for headers in ({'X-Runner-Credential': 'pxed:secret'}, {'X-Supervisor-Credential': 'pxed:supervisor-test'},
                    {'X-Agent-Fleet-Token': 'ingest-test'}, {'X-Platform-Node-Credential': 'node:secret'}):
        assert client.get(url, headers=headers).status_code in {401, 403}
    assert supervisor.poll('pxed') == []
    assert client.get(url).status_code == 503
    command = supervisor.poll('pxed')[0]
    body = {'command_id': command['command_id'], 'items': [{'event_id': item['event_id'], 'error': 'native_source_missing'} for item in command['payload']['items']]}
    response = client.post('/api/supervisor/native-history/report', json=body,
                           headers={'X-Supervisor-Credential': 'other:other-test'})
    assert response.status_code == 409
    assert command['command_id'] not in response.get_data(as_text=True)
    client.application.config['DEV_OPERATOR'] = ''
    assert client.get(url).status_code in {401, 403}


def test_history_reads_cannot_hide_pending_termination(tmp_path):
    from hub.application.supervisor_service import SupervisorServiceError
    cfg, client, repo, sid, _ = capture(tmp_path)
    supervisor, _ = wire_supervisor(tmp_path, client)
    attempt = client.application.extensions['fleet']['services']['sessions'].session_repo.get_session(sid)['attempt_id']
    supervisor.enqueue('pxed', sid, attempt, 'terminate_session', 'operator_requested')
    repo.evict_native_payloads(now=10**10, keep_events=0)
    assert client.get('/api/sessions/' + sid + '/events').status_code == 503
    with pytest.raises(SupervisorServiceError, match='resume_superseded'):
        supervisor.enqueue('pxed', sid, attempt, 'append_user_turn', 'operator_requested', payload={'text': 'must not run'})


def test_missing_source_and_unknown_reference_are_bounded(tmp_path):
    from tools.session.native_history import NativeHistoryReader
    cfg, client, repo, sid, path = capture(tmp_path)
    refs = [{'event_id': row['event_id'], 'ref': row['native_ref']} for row in repo.read_redacted(sid) if row.get('native_ref')]
    path.rename(path.with_suffix('.moved'))
    replies = NativeHistoryReader(cfg).read(sid, refs)
    assert {item['error'] for item in replies} == {'native_source_missing'}
    refs[0]['ref']['path'] = str(tmp_path / 'credentials')
    with pytest.raises(ValueError, match='invalid_native_ref'):
        NativeHistoryReader(cfg).read(sid, refs)


def test_restore_digest_mismatch_rolls_back_entire_page(tmp_path):
    from tools.session.native_history import NativeHistoryReader
    from hub.domain.session_ports import TranscriptError
    cfg, client, repo, sid, _ = capture(tmp_path)
    repo.evict_native_payloads(now=10**10, keep_events=0)
    before = repo.read_redacted(sid)
    refs = [{'event_id': row['event_id'], 'ref': row['native_ref']} for row in before if row.get('native_ref')]
    items = NativeHistoryReader(cfg).read(sid, refs)
    items[-1]['payload']['text'] = 'changed'
    with pytest.raises(TranscriptError, match='history_content_mismatch'):
        repo.restore_native_payloads(sid, items)
    assert repo.read_redacted(sid) == before


def test_old_schema_migration_is_atomic_and_rejects_future_or_partial_schema(tmp_path):
    from hub.infrastructure.transcript_cache import initialize
    path = tmp_path / 'old.db'
    with sqlite3.connect(path, isolation_level=None) as conn:
        conn.execute('CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)')
        conn.execute('CREATE TABLE redacted_events(session_id TEXT,event_id TEXT,PRIMARY KEY(session_id,event_id))')
        initialize(conn)
        initialize(conn)
        conn.execute("UPDATE meta SET value='999' WHERE key='native_cache_schema'")
        before = list(conn.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name'))
        with pytest.raises(ValueError, match='native_cache_schema'):
            initialize(conn)
        assert list(conn.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name')) == before
    partial = tmp_path / 'partial.db'
    with sqlite3.connect(partial, isolation_level=None) as conn:
        conn.execute('CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)')
        conn.execute('CREATE TABLE native_cache(broken TEXT)')
        with pytest.raises(ValueError, match='native_cache_schema'):
            initialize(conn)
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='native_cache_totals'").fetchone() is None


def test_budget_eviction_keeps_latest_payloads_and_bounds_global_cache(tmp_path):
    cfg, client, repo, sid, _ = capture(tmp_path)
    originals = [row for row in repo.read_redacted(sid) if row.get('native_ref')]
    assert repo.evict_native_payloads(now=0, keep_events=2) == len(originals) - 2
    latest = [row['event_id'] for row in repo.read_redacted(sid) if row.get('native_ref') and row.get('content_state') != 'on_node']
    assert latest == [row['event_id'] for row in originals[-2:]]
    assert repo.evict_native_payloads(now=0, total_bytes=1) == 2
    with sqlite3.connect(repo.db_path) as db:
        assert db.execute("SELECT bytes FROM native_cache_totals WHERE session_id='' ").fetchone()[0] == 0


def test_public_history_retention_keeps_native_cursor_index(tmp_path):
    from hub.infrastructure.platform_retention import PlatformRetention
    cfg, client, repo, sid, _ = capture(tmp_path)
    expected = [(row['event_id'], row['cursor']) for row in repo.read_redacted(sid) if row.get('native_ref')]
    ack = repo.contiguous_sequence(sid)
    repo.evict_native_payloads(now=10**10, keep_events=0)
    PlatformRetention(tmp_path / 'platform.db', transcript_db=repo.db_path).run(now=10**10)
    actual = [(row['event_id'], row['cursor']) for row in repo.read_redacted(sid) if row.get('native_ref')]
    assert actual == expected
    assert repo.contiguous_sequence(sid) == ack


def test_legacy_backfill_uses_native_file_without_reimporting_history(tmp_path):
    from tools.session.sync import sync_file
    from tools.session.native_history import NativeHistoryReader
    cfg, client, repo, sid, native = capture(tmp_path)
    record = cfg.cache_dir / 'conversations' / (sid + '.json')
    meta = json.loads(record.read_text())
    meta.pop('native_history_indexed', None)
    record.write_text(json.dumps(meta), encoding='utf-8')
    with sqlite3.connect(repo.db_path) as db:
        db.execute('DELETE FROM native_cache')
        rows = db.execute('SELECT rowid,redacted_json FROM redacted_events').fetchall()
        for rowid, raw in rows:
            event = json.loads(raw)
            event.pop('native_ref', None)
            db.execute('UPDATE redacted_events SET redacted_json=? WHERE rowid=?', (json.dumps(event), rowid))
    before = repo.read_redacted(sid)
    checkpoint = record.with_suffix('.cursor').read_bytes()
    calls = []
    def send(config, path, body):
        calls.append((path, body))
        response = client.post(path, json=body, headers={'X-Runner-Credential': 'pxed:secret'})
        return response.status_code, response.get_json()
    assert sync_file(cfg, 'codex', native, send) == 0
    indexed = repo.read_redacted(sid)
    assert len(indexed) == len(before)
    assert [{k: v for k, v in r.items() if k != 'native_ref'} for r in indexed] == before
    assert sum(bool(row.get('native_ref')) for row in indexed) >= 4
    assert record.with_suffix('.cursor').read_bytes() == checkpoint
    assert any(path == '/api/runner-native-history/index' for path, _ in calls)
    assert not record.with_suffix('.history-index.db').exists()
    repo.evict_native_payloads(now=10**10, keep_events=0)
    refs = [{'event_id': row['event_id'], 'ref': row['native_ref']} for row in indexed if row.get('native_ref')]
    repo.restore_native_payloads(sid, NativeHistoryReader(cfg).read(sid, refs))
    assert repo.read_redacted(sid) == indexed


def test_legacy_index_digest_mismatch_does_not_mark_payload_recoverable(tmp_path):
    from hub.domain.session_ports import TranscriptError
    cfg, client, repo, sid, _ = capture(tmp_path)
    event = next(row for row in repo.read_redacted(sid) if row.get('native_ref'))
    with sqlite3.connect(repo.db_path) as db:
        db.execute('DELETE FROM native_cache')
    ref = dict(event['native_ref'], payload_hash='f' * 64)
    with pytest.raises(TranscriptError, match='history_content_mismatch'):
        repo.backfill_native_history(sid, 0, [{'event_id': event['event_id'], 'ref': ref}])
    assert repo.evict_native_payloads(now=10**10, keep_events=0) == 0


def test_new_reader_redacts_secrets_before_projection(tmp_path):
    from tools.session.native_history import project_record
    secret = 'sk-' + 'x' * 48
    projections = project_record({'type': 'event_msg', 'payload': {'type': 'user_message', 'message': secret}}, 'codex')
    assert secret not in json.dumps(projections)
    assert projections


def test_signed_node_history_read_unicode_path_without_any_process_manifest(tmp_path):
    from types import SimpleNamespace
    from datetime import datetime, timezone, timedelta
    from fleet_core import control
    from tools.session.native_history import NativeHistoryReader, register_source, references
    from tools.session.runner_capture import session_prefix
    from tools.supervisor.control_client import ControlClient, NonceStore
    cfg = _cfg(tmp_path)
    cfg.supervisor_enabled, cfg.supervisor_credential = True, 'node-secret'
    private, public = control.generate_ed25519_keypair()
    cfg.supervisor_public_key = public
    sid = session_prefix(cfg.machine) + 'native_history_test'
    root = cfg.cache_dir / 'conversations'
    root.mkdir(parents=True)
    record = root / (sid + '.json')
    record.write_text('{}', encoding='utf-8')
    capture_row = SimpleNamespace(cfg=cfg, record=record, session_id=sid)
    path = tmp_path / '中文 source.jsonl'
    raw = {'type': 'event_msg', 'payload': {'type': 'user_message', 'message': '你好 😀'}}
    data = (json.dumps(raw, ensure_ascii=False) + '\n').encode()
    path.write_bytes(data)
    source = register_source(capture_row, 'codex', path)
    ref = next(iter(references(raw, 'codex', source, 0, len(data)).values()))
    now = datetime.now(timezone.utc)
    command = {'command_id': 'cmd_' + 'a' * 32, 'action': 'read_native_history',
        'target': {'machine_id': cfg.machine, 'session_id': sid, 'attempt_id': None},
        'issued_at': now.isoformat(), 'expires_at': (now + timedelta(seconds=60)).isoformat(),
        'nonce': 'f' * 32, 'reason_code': 'operator_history', 'payload': {'items': [{'event_id': 'evt_one', 'ref': ref}]}}
    command['signature'] = control.sign_payload(private, control.canonical_json_bytes(command))
    observed = []
    def transport(url, body, headers):
        observed.append((url, body))
        return 200, {'ok': True}
    client = ControlClient(hub_url='http://localhost', machine_id=cfg.machine, credential=cfg.supervisor_credential,
        hub_public_key=public, public_supervisor=object(), nonce_store=NonceStore(tmp_path / 'nonce'),
        native_history=NativeHistoryReader(cfg), transport=transport)
    client._handle_command(command)
    assert observed[0][0] == '/api/supervisor/native-history/report'
    assert '你好' in str(observed[0][1])
    assert [url for url, _ in observed] == [
        '/api/supervisor/native-history/report', '/api/supervisor/receipts']
    assert observed[-1][1]['status'] == 'succeeded'
    client._handle_command(command)
    assert sum(url.endswith('/report') for url, _ in observed) == 1
    assert observed[-1][1]['status'] == 'succeeded'
    assert path.read_bytes() == data


def test_fetched_page_is_pinned_while_cache_budget_is_exceeded(tmp_path):
    from tools.session.native_history import NativeHistoryReader
    cfg, client, repo, sid, _ = capture(tmp_path)
    repo.evict_native_payloads(now=10**10, keep_events=0)
    refs = [{'event_id': row['event_id'], 'ref': row['native_ref']} for row in repo.read_redacted(sid) if row.get('native_ref')]
    repo.restore_native_payloads(sid, NativeHistoryReader(cfg).read(sid, refs))
    assert repo.evict_native_payloads(keep_events=0, total_bytes=1) == 0
    assert all(row.get('content_state') != 'on_node' for row in repo.read_redacted(sid))
    assert repo.evict_native_payloads(now=10**10, keep_events=0) == len(refs)


def test_evicted_event_delivery_alias_still_advances_ack(tmp_path):
    cfg, client, repo, sid, _ = capture(tmp_path)
    with sqlite3.connect(repo.db_path) as db:
        event = json.loads(db.execute("SELECT redacted_json FROM redacted_events JOIN native_cache USING(session_id,event_id) WHERE kind='source_record' LIMIT 1").fetchone()[0])
    ack = repo.contiguous_sequence(sid)
    repo.evict_native_payloads(now=10**10, keep_events=0)
    event['sequence'] = ack + 1
    event.pop('native_ref')  # an older producer can replay without the locator
    assert repo.ingest(event).status == 'duplicate'
    assert repo.contiguous_sequence(sid) == ack + 1


def test_native_refs_require_configured_read_channel(tmp_path):
    from types import SimpleNamespace
    from tools.session.native_history import register_source
    cfg = _cfg(tmp_path)
    assert not cfg.supervisor_enabled
    assert register_source(SimpleNamespace(cfg=cfg), 'codex', tmp_path / 'does-not-exist.jsonl') is None
