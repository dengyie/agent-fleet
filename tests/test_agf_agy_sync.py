"""Native AGY history stays an account-scoped observational side channel."""
import copy
import hashlib
import json
import shutil
import threading
import time

import pytest

from tests.test_agy_native_history import _events, _native, _post, _step
from tests.test_review_node_sync import _cfg, _client

ACCOUNT = 'pa_' + '1' * 32
OTHER = 'pa_' + '2' * 32
OWNER = 'owner@example.test'


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    for key in ('GEMINI_HOME', 'CODEX_HOME', 'CLAUDE_CONFIG_DIR',
                'PI_CODING_AGENT_DIR', 'ZCODE_DATA_BASE_DIR', 'HERMES_HOME'):
        monkeypatch.delenv(key, raising=False)


def _account(tmp_path, identifier=ACCOUNT):
    from tools.providers.agy_accounts import AgyAccounts
    cfg = _cfg(tmp_path)
    cfg.supervisor_manifest_dir = tmp_path / 'manifests'
    accounts = AgyAccounts(cfg.supervisor_manifest_dir / 'provider-accounts')
    owner = hashlib.sha256(OWNER.encode()).hexdigest()
    accounts.apply(identifier, 'create', 1, owner_digest=owner)
    accounts.apply(identifier, 'login', 2, owner_digest=owner)
    accounts.set_state(identifier, 2, 'ready')
    return cfg, accounts, accounts.profile(identifier)


def _history(tmp_path, profile, namespace='antigravity-cli', rows=None):
    original = _native(tmp_path, namespace=namespace, rows=rows)
    source = profile / namespace if namespace == 'antigravity-acp' else (
        profile / 'native-home' / '.gemini' / namespace)
    shutil.copytree(original.parent.parent, source)
    return source / 'conversations' / original.name


def _worker(cfg, profile, client=None, **kwargs):
    from tools.interactive.agy_sync import AgyNativeSync
    return AgyNativeSync(cfg, profile=profile, account_id=ACCOUNT,
        owner_id=OWNER, app_data_dir='antigravity-cli',
        send=kwargs.pop('send', _post(client) if client else None), **kwargs)


def test_selected_profile_syncs_native_history_but_never_old_acp_or_other_account(tmp_path):
    cfg, accounts, profile = _account(tmp_path)
    _, _, other = _account(tmp_path, OTHER)
    path = _history(tmp_path / 'native', profile)
    _history(tmp_path / 'acp', profile, 'antigravity-acp', [(14, 'OLD ACP', 3, None)])
    _history(tmp_path / 'other', other, rows=[(14, 'OTHER ACCOUNT', 3, None)])
    client = _client(tmp_path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    worker = _worker(cfg, profile, client)
    worker.scan_once()
    session, events = _events(client)
    assert session['managed'] is False
    assert any(e['payload'].get('provider_account_id') == ACCOUNT for e in events)
    assert [e['payload']['text'] for e in events if e['kind'] in
            {'user_message', 'assistant_message'}] == ['native user', 'native reply']
    assert 'OLD ACP' not in json.dumps(events) and 'OTHER ACCOUNT' not in json.dumps(events)
    assert not any(e['payload'].get('native_resume') or e['payload'].get('model_takeover') for e in events)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_registered_source_restarts_after_lost_response_without_duplicates(tmp_path):
    from tools.session.sync import NativeArchiveSync
    cfg, _, profile = _account(tmp_path)
    _history(tmp_path / 'native', profile)
    client = _client(tmp_path)
    def lost(config, url, body):
        _post(client)(config, url, body)
        return 0, {}
    from tools.interactive.agy_sync import AgyNativeSync
    worker = AgyNativeSync(cfg, profile=profile, account_id=ACCOUNT,
        owner_id=OWNER, app_data_dir='antigravity-cli', send=lost)
    worker.scan_once()
    original = _events(client)[1]
    assert worker.completed == {}
    restarted = NativeArchiveSync(cfg, send=_post(client))
    restarted.scan_once()
    assert _events(client)[1] == original


def test_owner_changed_never_uploads(tmp_path):
    from tools.providers.agy_accounts import _write
    cfg, accounts, profile = _account(tmp_path)
    _history(tmp_path / 'native', profile)
    client = _client(tmp_path)
    worker = _worker(cfg, profile, client)
    worker.register()
    state = accounts.read(ACCOUNT)
    state['owner_digest'] = 'f' * 64
    _write(accounts._state_path(ACCOUNT), state)
    worker.scan_once()
    assert client.get('/api/sessions').get_json()['sessions'] == []


@pytest.mark.parametrize('state_name', ['signed_out', 'failed'])
def test_native_only_local_state_uploads_real_sqlite_without_acp_login(tmp_path, state_name):
    cfg, accounts, profile = _account(tmp_path)
    _history(tmp_path / 'native', profile)
    from tools.providers.agy_accounts import _write
    state = accounts.read(ACCOUNT)
    state.update(state=state_name, logged_in=False)
    _write(accounts._state_path(ACCOUNT), state)
    client = _client(tmp_path)
    _worker(cfg, profile, client).scan_once()
    _, events = _events(client)
    assert any(e['payload'].get('text') == 'native reply' for e in events)
    assert accounts.read(ACCOUNT) == state


@pytest.mark.parametrize('change', ['owner', 'disabled', 'profile_link'])
def test_pending_replay_revalidates_owner_state_and_profile_path(tmp_path, change):
    cfg, accounts, profile = _account(tmp_path)
    _history(tmp_path / 'native', profile)
    from tools.interactive.agy_sync import AgyNativeSync
    worker = AgyNativeSync(cfg, profile=profile, account_id=ACCOUNT, owner_id=OWNER,
        send=lambda *args: (0, {}))
    worker.scan_once()
    if change == 'profile_link':
        moved = profile.with_name('retained-profile')
        profile.rename(moved)
        profile.symlink_to(moved, target_is_directory=True)
    else:
        from tools.providers.agy_accounts import _write
        state = accounts.read(ACCOUNT)
        state['owner_digest' if change == 'owner' else 'state'] = 'f' * 64 if change == 'owner' else 'disabled'
        _write(accounts._state_path(ACCOUNT), state)
    from tools.interactive.agy_sync import replay_registered
    sent = []
    replay_registered(cfg, lambda *args: sent.append(args) or (200, {}))
    assert sent == []


def test_disabled_registered_source_never_falls_back_to_ambient_home(tmp_path, monkeypatch):
    cfg, accounts, profile = _account(tmp_path)
    _history(tmp_path / 'native', profile)
    worker = _worker(cfg, profile)
    worker.register()
    accounts.apply(ACCOUNT, 'disable', 3, owner_digest=hashlib.sha256(OWNER.encode()).hexdigest())
    monkeypatch.setenv('GEMINI_HOME', str(profile / 'native-home' / '.gemini'))
    from tools.session.sync import NativeArchiveSync
    sent = []
    NativeArchiveSync(cfg, send=lambda *args: sent.append(args) or (200, {})).scan_once()
    assert sent == []


def test_unrelated_directory_entries_yield_with_a_finite_scan_slice(tmp_path, monkeypatch):
    from tools.interactive import agy_sync
    cfg, _, profile = _account(tmp_path)
    native = _worker(cfg, profile)
    native.register()
    root = agy_sync.source_root(cfg, native.scope)
    root.mkdir(parents=True)
    for index in range(80):
        (root / f'unrelated-{index}.txt').write_text('not history', encoding='utf-8')
    monkeypatch.setattr(agy_sync, 'MAX_ENTRIES_PER_SCAN', 16)
    native.scan_once()
    assert native._paths is not None
    for _ in range(5):
        native.scan_once()
    assert native._paths is None
    native.scan_once()
    native.close()
    assert native._paths is None


def test_native_only_logged_out_history_survives_relogin_but_owner_change_cannot(tmp_path):
    cfg, accounts, profile = _account(tmp_path)
    _history(tmp_path / 'native', profile)
    state = accounts.read(ACCOUNT)
    state['state'], state['logged_in'] = 'signed_out', False
    from tools.providers.agy_accounts import _write
    _write(accounts._state_path(ACCOUNT), state)
    worker = _worker(cfg, profile)
    worker.register()
    state['generation'] += 1
    _write(accounts._state_path(ACCOUNT), state)
    from tools.interactive.agy_sync import validate_scope
    assert validate_scope(cfg, worker.scope) == profile
    state['owner_digest'] = 'f' * 64
    _write(accounts._state_path(ACCOUNT), state)
    with pytest.raises(ValueError, match='owner_mismatch'):
        validate_scope(cfg, worker.scope)


def test_symlinked_native_database_is_rejected_before_sqlite_open(tmp_path, monkeypatch):
    cfg, _, profile = _account(tmp_path)
    path = _history(tmp_path / 'native', profile)
    root = path.parent
    linked = root / '22222222-2222-4222-8222-222222222222.db'
    try:
        linked.symlink_to(path)
    except (OSError, NotImplementedError):
        pytest.skip('symlink unavailable')
    client = _client(tmp_path)
    from tools.session import agy_archive
    observed = []
    real = agy_archive.sync_agy
    def sync(config, file, *args, **kwargs):
        observed.append(file)
        return real(config, file, *args, **kwargs)
    monkeypatch.setattr(agy_archive, 'sync_agy', sync)
    worker = _worker(cfg, profile, client)
    worker.scan_once()
    assert observed == [path]
    assert len(client.get('/api/sessions').get_json()['sessions']) == 1


def test_sidecar_and_control_client_file_slot_allows_one_writer(tmp_path, monkeypatch):
    cfg, _, profile = _account(tmp_path)
    _history(tmp_path / 'native', profile)
    from tools.interactive import agy_sync
    entered, release = threading.Event(), threading.Event()
    calls = []
    def fake_sync(config, path, send, *, should_stop, task):
        calls.append(path)
        entered.set()
        release.wait(2)
        return False

    # Patch the imported archive function at its module boundary; both
    # scanner instances still contend on the same kernel slot.
    import tools.session.agy_archive as archive
    monkeypatch.setattr(archive, 'sync_agy', fake_sync)
    first = agy_sync.RegisteredAgySync(cfg, scope=None, budget_s=5)
    second = agy_sync.RegisteredAgySync(cfg, scope=None, budget_s=1)
    # registration is created by the sidecar, while control client discovers it.
    native = _worker(cfg, profile)
    native.register()
    t1 = threading.Thread(target=first.scan_once)
    t2 = threading.Thread(target=second.scan_once)
    t1.start()
    assert entered.wait(1)
    t2.start()
    t2.join(.5)
    assert not t2.is_alive()
    release.set()
    t1.join(2)
    t2.join(2)
    assert len(calls) == 1


@pytest.mark.parametrize('field,value', [('hub', 'https://another-hub.test'), ('machine', 'another-node')])
def test_registered_sources_and_pending_spool_never_cross_config_scope(tmp_path, field, value):
    from tools.interactive.agy_sync import registered_sources
    from tools.interactive.agy_sync import replay_registered
    cfg, _, profile = _account(tmp_path)
    _history(tmp_path / 'native', profile)
    from tools.interactive.agy_sync import AgyNativeSync
    worker = AgyNativeSync(cfg, profile=profile, account_id=ACCOUNT,
        owner_id=OWNER, app_data_dir='antigravity-cli', send=lambda *args: (0, {}))
    worker.scan_once()
    changed = copy.copy(cfg)
    setattr(changed, field, value)
    assert registered_sources(changed) == []
    sent = []
    replay_registered(changed, lambda *args: sent.append(args) or (200, {}))
    assert sent == []


def test_generic_and_live_scanners_share_checkpoint_and_invalidate_wal(tmp_path):
    import sqlite3
    from tools.session.sync import NativeArchiveSync
    cfg, _, profile = _account(tmp_path)
    path = _history(tmp_path / 'native', profile)
    client = _client(tmp_path)
    worker = _worker(cfg, profile, client)
    worker.scan_once()
    original = _events(client)[1]
    generic = NativeArchiveSync(cfg, send=_post(client))
    generic.scan_once()
    assert _events(client)[1] == original
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA journal_mode=WAL')
        payload, metadata = _step(15, 'native follow-up')
        db.execute('INSERT INTO steps VALUES (4,15,3,?,?,0)', (metadata, payload))
        db.commit()
        generic.scan_once()
    assert any(e['payload'].get('text') == 'native follow-up' for e in _events(client)[1])


def test_background_network_block_never_blocks_native_start_or_close(tmp_path):
    from tools.interactive.agy_sync import AgyNativeSync
    cfg, _, profile = _account(tmp_path)
    _history(tmp_path / 'native', profile)
    entered, release = threading.Event(), threading.Event()
    def blocked(*args):
        entered.set()
        release.wait(5)
        return 0, {}
    worker = AgyNativeSync(cfg, profile=profile, account_id=ACCOUNT,
        owner_id=OWNER, app_data_dir='antigravity-cli', send=blocked)
    start = time.monotonic()
    worker.start()
    assert time.monotonic() - start < .5
    assert entered.wait(2)
    start = time.monotonic()
    worker.close()
    assert time.monotonic() - start < 1.2
    release.set()
    worker.thread.join(2)


def test_immediate_close_keeps_registration_for_late_native_history(tmp_path):
    from tools.interactive.agy_sync import registered_sources
    cfg, _, profile = _account(tmp_path)
    worker = _worker(cfg, profile)
    worker.start()
    worker.close()
    assert registered_sources(cfg) == [worker.scope]
    _history(tmp_path / 'native', profile)
    client = _client(tmp_path)
    from tools.session.sync import NativeArchiveSync
    NativeArchiveSync(cfg, send=_post(client)).scan_once()
    assert any(e['payload'].get('text') == 'native reply' for e in _events(client)[1])


def test_rejects_wrong_profile_and_acp_namespace(tmp_path):
    from tools.interactive.agy_sync import AgyNativeSync
    cfg, _, profile = _account(tmp_path)
    with pytest.raises(ValueError):
        AgyNativeSync(cfg, profile=tmp_path, account_id=ACCOUNT, owner_id=OWNER,
                      app_data_dir='antigravity-cli').register()
    with pytest.raises(ValueError):
        AgyNativeSync(cfg, profile=profile, account_id=ACCOUNT, owner_id=OWNER,
                      app_data_dir='antigravity-acp').register()


def test_partial_page_never_marks_file_completed(tmp_path):
    cfg, _, profile = _account(tmp_path)
    _history(tmp_path / 'native', profile,
             rows=[(14, f'row {index}', 3, None) for index in range(40)])
    client = _client(tmp_path)
    worker = _worker(cfg, profile, client)
    worker.scan_once()
    assert not worker.completed
    worker.scan_once()
    messages = [e['payload']['text'] for e in _events(client)[1] if e['kind'] == 'user_message']
    assert messages == [f'row {index}' for index in range(40)]


def test_scoped_spool_is_invisible_to_legacy_replay_and_recovers_without_source(tmp_path):
    from tools.interactive.agy_sync import replay_registered
    from tools.session.runner_capture import replay_pending
    cfg, _, profile = _account(tmp_path)
    path = _history(tmp_path / 'native', profile)
    worker = _worker(cfg, profile, send=lambda *args: (0, {}))
    worker.scan_once()
    root = cfg.cache_dir / 'agy-native' / 'archive-cache' / 'conversations'
    assert list(root.glob('runner_*.json'))
    assert not list((cfg.cache_dir / 'conversations').glob('runner_*.json'))
    sent = []
    replay_pending(cfg, lambda *args: sent.append(args) or (200, {}))
    assert sent == []
    path.unlink()
    # A registry cleanup must not discard an already-authorized durable upload.
    from tools.interactive.agy_sync import _Registry
    with _Registry(cfg).locked() as registry:
        registry.write(registry.empty())
    client = _client(tmp_path)
    replay_registered(cfg, _post(client))
    assert any(e['payload'].get('text') == 'native reply' for e in _events(client)[1])


def test_native_scope_record_read_is_bounded_even_if_it_grows_after_stat(tmp_path, monkeypatch):
    import os
    from pathlib import Path
    from tools.runner_source import MAX_RECORD_BYTES
    from tools.session.runner_capture import RunnerCapture, session_prefix
    cfg = _cfg(tmp_path)
    task = {'attempt_id': 'native_growth', 'agent_type': 'agy', 'task_id': ''}
    root = cfg.cache_dir / 'conversations'
    root.mkdir(parents=True)
    record = root / (session_prefix(cfg.machine) + task['attempt_id'] + '.json')
    record.write_text(json.dumps(task) + ' ' * MAX_RECORD_BYTES)
    original = Path.stat
    def raced_stat(path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if path == record:
            fields = list(info)
            fields[6] = 0
            return os.stat_result(fields)
        return info
    monkeypatch.setattr(Path, 'stat', raced_stat)
    capture = None
    try:
        with pytest.raises(ValueError, match='agy_source_scope_invalid'):
            capture = RunnerCapture(cfg, task, lambda *args: (200, {}))
    finally:
        if capture is not None:
            capture.bridge.close()


def test_scoped_replay_continues_large_directory_across_bounded_slices(tmp_path, monkeypatch):
    from tools.interactive import agy_sync
    cfg, _, _ = _account(tmp_path)
    root = agy_sync.archive_config(cfg).cache_dir / 'conversations'
    root.mkdir(parents=True)
    for index in range(80):
        (root / f'unrelated-{index}.txt').write_text('not a record', encoding='utf-8')
    monkeypatch.setattr(agy_sync, 'MAX_ENTRIES_PER_SCAN', 16)
    worker = agy_sync.RegisteredAgySync(cfg)
    worker.scan_once()
    assert worker._replay_paths is not None
    for _ in range(5):
        worker.scan_once()
    assert worker._replay_paths is None
    worker.scan_once()
    worker.close()
    assert worker._replay_paths is None


def test_registered_cli_once_never_calls_ambient_discovery(tmp_path, monkeypatch):
    from tools.interactive import agy_sync
    from tools import runner_config
    from tools.session import sync
    cfg, _, profile = _account(tmp_path)
    _history(tmp_path / 'native', profile)
    _worker(cfg, profile).register()
    client = _client(tmp_path)
    monkeypatch.setattr(runner_config, 'load_config', lambda _: cfg)
    def forbidden():
        raise AssertionError('ambient source discovery must not run')
    monkeypatch.setattr(sync, 'default_sources', forbidden)
    budgets = []
    def send(config, url, body, *, budget_s):
        budgets.append(budget_s)
        return _post(client)(config, url, body)
    monkeypatch.setattr(sync, 'post', send)
    assert agy_sync.main(['--config', 'fixture', '--once']) == 0
    assert any(e['payload'].get('text') == 'native reply' for e in _events(client)[1])
    assert budgets and set(budgets) == {5}


def test_registered_cli_does_not_start_a_second_instance(tmp_path, monkeypatch):
    from tools.interactive import agy_sync
    from tools import runner_config
    from tools.platform.artifact_lock import artifact_io_slot
    cfg, _, _ = _account(tmp_path)
    monkeypatch.setattr(runner_config, 'load_config', lambda _: cfg)
    def forbidden(*args):
        raise AssertionError('second scanner cannot run')
    monkeypatch.setattr(agy_sync.RegisteredAgySync, 'scan_once', forbidden)
    with agy_sync._Registry(cfg).reading(create=True) as store:
        with artifact_io_slot(store.directory, 'scanner', 1):
            assert agy_sync.main(['--config', 'fixture', '--once']) == 0


@pytest.mark.skipif(__import__('os').name == 'nt', reason='SIGTERM service behavior is POSIX')
def test_registered_cli_sigterm_releases_single_instance_lock(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path
    import yaml
    credential = tmp_path / 'credential'
    credential.write_text('fixture-secret', encoding='utf-8')
    cache = tmp_path / 'service-cache'
    config = tmp_path / 'runner.yaml'
    config.write_text(yaml.safe_dump({
        'hub': 'https://example.invalid', 'machine': 'fixture',
        'credential_file': str(credential), 'cache_dir': str(cache),
        'projects': {'fixture': {'path': str(tmp_path)}},
    }), encoding='utf-8')
    command = [sys.executable, '-m', 'tools.interactive.agy_sync',
               '--config', str(config), '--interval', '0.1']
    cwd = Path(__file__).resolve().parents[1]
    # HOME stays isolated, while dependencies installed in the caller's user
    # site remain available to the real CLI process.
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(str(path) for path in sys.path if path))
    proc = subprocess.Popen(command, cwd=cwd, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 5
        while not (cache / 'agy-native' / '.scanner.slot-0').exists():
            if proc.poll() is not None:
                pytest.fail(proc.communicate(timeout=1)[1].decode())
            assert time.monotonic() < deadline
            time.sleep(.02)
        proc.terminate()
        output, errors = proc.communicate(timeout=3)
        assert proc.returncode == 0, errors.decode()
        assert output == b''
        restarted = subprocess.run(command + ['--once'], cwd=cwd, env=env,
            capture_output=True, timeout=3)
        assert restarted.returncode == 0, restarted.stderr.decode()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=3)
