"""Real filesystem/SQLite deployment transactions with injected host boundaries."""
import io
import json
import signal
import sqlite3
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from deploy import auto_release as release
from deploy import auto_deploy_ssh as ssh
from deploy.auto_deploy_host import HostHooks
from deploy import auto_deploy_host as host
from deploy import auto_deploy_container as container

OLD, NEW = '1' * 40, '2' * 40


def verify_startup_fixture(tmp_path, monkeypatch, probe):
    (tmp_path / 'RELEASE_ORIGIN').write_text(f'commit: {NEW}\n')
    data = {'mode': 'verify', 'live': str(tmp_path), 'sha': NEW,
            'startup_timeout': 90, 'credentials': {'fixture': True}}
    monkeypatch.setattr(container.sys, 'stdin', io.StringIO(json.dumps(data)))
    monkeypatch.setattr(container, 'verify_runtime_dependencies', lambda: None)
    monkeypatch.setattr(container, 'processes', lambda _: [(1, 'guardian', '1'), (2, 'hub', '2')])
    monkeypatch.setattr(container, 'probe', probe)


def test_receiver_waits_for_slow_healthy_startup(tmp_path, monkeypatch):
    now, authenticated = [0.0], []
    monkeypatch.setattr(container.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(container.time, 'sleep', lambda seconds: now.__setitem__(0, now[0] + seconds))

    def probe(config, credentials=None):
        if now[0] < 58:
            raise ConnectionRefusedError('server is still starting')
        if credentials:
            authenticated.append(now[0])

    verify_startup_fixture(tmp_path, monkeypatch, probe)
    container.main()
    assert authenticated == [58.0]


def test_receiver_rejects_startup_that_never_becomes_healthy(tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(container.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(container.time, 'sleep', lambda seconds: now.__setitem__(0, now[0] + seconds))

    def probe(config, credentials=None):
        assert credentials is None
        raise ConnectionRefusedError('server is not healthy')

    verify_startup_fixture(tmp_path, monkeypatch, probe)
    with pytest.raises(ConnectionRefusedError):
        container.main()
    assert now[0] == 90.0


def test_receiver_rejects_health_response_after_startup_deadline(tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(container.time, 'monotonic', lambda: now[0])

    def probe(config, credentials=None):
        assert credentials is None
        now[0] = 91.0

    verify_startup_fixture(tmp_path, monkeypatch, probe)
    with pytest.raises(RuntimeError, match='startup_health_timeout'):
        container.main()


def test_receiver_outer_timeout_allows_startup_and_account_checks(tmp_path):
    credentials = tmp_path / 'credentials.json'
    credentials.write_text('{}')
    credentials.chmod(0o600)
    hooks = HostHooks.__new__(HostHooks)
    hooks.config = {'container_live': str(tmp_path), 'port': 8790,
                    'public_origin': 'https://example.test', 'account_credentials': str(credentials),
                    'container': 'fixture', 'container_user': 'fixture'}
    observed = []

    def run(argv, *, input, timeout=60):
        observed.append((json.loads(input), timeout))

    hooks.run = run
    hooks.verify(NEW)
    data, timeout = observed[0]
    assert data['startup_timeout'] == 90
    assert timeout >= data['startup_timeout'] + 35


def test_receiver_configured_startup_budget_reaches_container_and_outer_timeout(tmp_path):
    credentials = tmp_path / 'credentials.json'
    credentials.write_text('{}')
    credentials.chmod(0o600)
    hooks = HostHooks.__new__(HostHooks)
    hooks.config = {'container_live': str(tmp_path), 'port': 8790,
                    'public_origin': 'https://example.test', 'account_credentials': str(credentials),
                    'container': 'fixture', 'container_user': 'fixture', 'startup_timeout_seconds': 600}
    observed = []
    hooks.run = lambda argv, *, input, timeout: observed.append((json.loads(input), timeout))
    hooks.verify(NEW)
    assert observed[0][0]['startup_timeout'] == 600
    assert observed[0][1] == 645


class Hooks:
    def __init__(self, live):
        self.live, self.calls = live, []
        self.fail_new = False
        self.fail_old = False

    def preflight(self, backend):
        self.calls.append('preflight')

    def save(self, backup):
        self.calls.append('save')

    def maintenance(self):
        self.calls.append('maintenance')

    def stop(self):
        self.calls.append('stop')

    def idle(self):
        self.calls.append('idle')

    def resume(self):
        self.calls.append('resume')

    def start(self):
        self.calls.append('start')

    def verify(self, sha):
        self.calls.append('verify:' + sha)
        assert 'commit: ' + sha in (self.live / 'RELEASE_ORIGIN').read_text()
        if sha == OLD and (self.live / 'var/compatible.db').exists():
            with sqlite3.connect(self.live / 'var/compatible.db') as db:
                db.execute('SELECT value FROM records').fetchall()
        if (sha == NEW and self.fail_new) or (sha == OLD and self.fail_old):
            # A failed new app may already have committed legitimate user data.
            with sqlite3.connect(self.live / 'var/data.db') as db:
                db.execute('INSERT INTO records(value) VALUES (?)', ('after-start',))
            raise RuntimeError('health_failed')

    def publish(self, path):
        self.calls.append('publish:' + ('old' if path is None else path.name))

    def public_verify(self, sha):
        self.calls.append('public:' + sha)

    def fail_closed(self):
        self.calls.append('fail_closed')


def backend(root, sha, run):
    for name in release.REQUIRED:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('new code ' + sha)
    (root / 'RELEASE_ORIGIN').write_text(f'commit: {sha}\nrun: {run}\nurl: https://example.test\n')


def test_deployment_example_declares_snapshot_and_compatible_databases():
    example = Path(__file__).resolve().parents[1] / 'deploy' / 'auto-deploy.example.json'
    config = json.loads(example.read_text(encoding='utf-8'))
    assert 'var/supervisor/commands.db' in config['databases']
    assert 'state/muse/muse.db' in config['databases']
    assert 'var/sessions/transcripts' in config['databases']
    assert config['rollback_compatible_databases'] == []
    assert config['snapshot_cache_mib'] == 128
    assert config['deployment_timeout_seconds'] == 7200


@pytest.fixture
def deployment(tmp_path):
    live, stage = tmp_path / 'live', tmp_path / 'stage'
    backend(live, OLD, 90)
    backend(stage / 'backend', NEW, 100)
    (stage / 'release.json').write_text(json.dumps({'sha': NEW, 'run': '100'}))
    front = stage / 'frontend'
    front.mkdir()
    (front / 'index.html').write_text('new frontend')
    (front / 'manifest.json').write_text(json.dumps({'version': NEW, 'files': ['index.html']}))
    (stage / 'backend/fleet-gates.conf').write_text('untrusted defaults')
    for name in ('fleet-gates.conf', 'hosts.yaml', '.env', 'credentials/secret', 'state/live.json'):
        path = live / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text('preserve:' + name)
    (live / 'var').mkdir()
    with sqlite3.connect(live / 'var/data.db') as db:
        db.execute('CREATE TABLE records(value TEXT)')
        db.execute("INSERT INTO records VALUES ('before')")
    with sqlite3.connect(live / 'var/compatible.db') as db:
        db.execute('CREATE TABLE records(value TEXT)')
        db.execute("INSERT INTO records VALUES ('before')")
    (live / 'state/muse').mkdir(parents=True)
    with sqlite3.connect(live / 'state/muse/muse.db') as db:
        db.execute('CREATE TABLE accounts(owner TEXT)')
        db.execute("INSERT INTO accounts VALUES ('before')")
    config = {'live': str(live), 'state': str(tmp_path / 'state'),
              'frontend_root': str(tmp_path / 'www'),
              'databases': ['var/data.db', 'state/muse/muse.db'],
              'rollback_compatible_databases': ['var/compatible.db']}
    hooks = Hooks(live)
    return release.Deployment(config, hooks), stage, hooks


def assert_runtime_preserved(live):
    for name in ('fleet-gates.conf', 'hosts.yaml', '.env', 'credentials/secret', 'state/live.json'):
        assert (live / name).read_text() == 'preserve:' + name


def test_deployment_preserves_live_inode_runtime_and_creates_consistent_backup(deployment):
    manager, stage, hooks = deployment
    inode = manager.live.stat().st_ino
    result = manager.apply(stage, NEW, '100')
    assert result['status'] == 'deployed'
    assert manager.live.stat().st_ino == inode
    assert_runtime_preserved(manager.live)
    with sqlite3.connect(Path(result['backup']) / 'databases/var/data.db') as db:
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert db.execute('SELECT value FROM records').fetchall() == [('before',)]
    with sqlite3.connect(Path(result['backup']) / 'databases/state/muse/muse.db') as db:
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert db.execute('SELECT owner FROM accounts').fetchall() == [('before',)]
    assert hooks.calls.index('stop') < hooks.calls.index('start') < hooks.calls.index('publish:' + NEW)
    assert not (manager.state / 'pending.json').exists()
    hooks.calls.clear()
    assert manager.apply(stage, NEW, '100')['status'] == 'already_deployed'
    assert 'stop' not in hooks.calls


def test_configured_snapshot_cache_applies_to_real_backup_and_keeps_full_checks(deployment, monkeypatch):
    manager, stage, _ = deployment
    manager.config['snapshot_cache_mib'] = 64
    run = subprocess.run
    observed = []

    def traced_run(argv, **kwargs):
        observed.append((argv, kwargs))
        return run(argv, **kwargs)

    monkeypatch.setattr(release.subprocess, 'run', traced_run)
    result = manager.apply(stage, NEW, '100')
    assert result['status'] == 'deployed'
    assert len(observed) == 2
    for argv, options in observed:
        assert argv[0] == sys.executable
        assert argv[-1] == '64'
        assert 'PRAGMA integrity_check' in argv[2]
        assert 'PRAGMA foreign_key_check' in argv[2]
        assert options['timeout'] == 600
        assert options['stdout'] == options['stderr'] == subprocess.DEVNULL
    saved = Path(result['backup']) / 'databases/var/data.db'
    with sqlite3.connect(saved) as db:
        assert db.execute('SELECT value FROM records').fetchall() == [('before',)]


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX receiver SIGTERM contract')
def test_blocked_native_check_is_killed_and_reaped_on_receiver_sigterm(tmp_path):
    marker = tmp_path / 'child.pid'
    # Simulate a native SQLite phase that never enters a Python VM callback.
    # Real processes prove cancellation reaches the parent and reaps its child.
    script = '''
import os, pathlib, signal, sys
from deploy import auto_release as release
from deploy.auto_deploy_ssh import interrupted
release.SNAPSHOT_CHECK = 'import os,pathlib,time;pathlib.Path(' + repr(sys.argv[1]) + ').write_text(str(os.getpid()));time.sleep(30)'
signal.signal(signal.SIGTERM, interrupted)
try:
    release.verify_database_backup(pathlib.Path(sys.argv[2]), cache_mib=64)
except release.DeployError as exc:
    print(str(exc), flush=True)
    sys.exit(7)
'''
    child_pid = None
    with subprocess.Popen([sys.executable, '-c', script, str(marker), str(tmp_path / 'snapshot')],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as receiver:
        try:
            deadline = time.monotonic() + 5
            while not marker.exists() and receiver.poll() is None and time.monotonic() < deadline:
                time.sleep(.02)
            assert marker.exists(), receiver.communicate(timeout=1)
            child_pid = int(marker.read_text())
            receiver.send_signal(signal.SIGTERM)
            stdout, stderr = receiver.communicate(timeout=3)
            assert receiver.returncode == 7, stderr
            assert stdout.strip() == b'deployment_interrupted'
            import os
            with pytest.raises(ProcessLookupError):
                os.kill(child_pid, 0)
        finally:
            if receiver.poll() is None:
                receiver.kill()
                receiver.wait(timeout=3)
            if child_pid is not None:
                import os
                try:
                    os.kill(child_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_snapshot_check_timeout_rolls_back_before_publication(deployment, monkeypatch):
    manager, stage, hooks = deployment

    def timeout(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs['timeout'])

    monkeypatch.setattr(release.subprocess, 'run', timeout)
    with pytest.raises(release.DeployError, match='rolled_back'):
        manager.apply(stage, NEW, '100')
    assert OLD in (manager.live / 'RELEASE_ORIGIN').read_text()
    assert 'publish:' + NEW not in hooks.calls
    assert not (manager.state / 'pending.json').exists()


@pytest.mark.parametrize('key', ['snapshot_cache_mib', 'deployment_timeout_seconds', 'startup_timeout_seconds'])
@pytest.mark.parametrize('value', [None, True, '600', 1.5, -1, 0, 7201, 999999])
def test_invalid_receiver_resource_budgets_reject_before_any_host_action(deployment, key, value):
    manager, _, hooks = deployment
    manager.config[key] = value
    with pytest.raises(release.DeployError, match='invalid_deployment_resource_budget'):
        release.Deployment(manager.config, hooks)
    assert hooks.calls == []


def test_large_snapshot_verification_uses_transaction_budget(tmp_path, monkeypatch):
    path = tmp_path / 'snapshot.db'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE records(value TEXT)')
        db.commit()
    observed = {}

    def run(argv, **kwargs):
        observed['argv'] = argv
        observed.update(kwargs)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(release.subprocess, 'run', run)
    assert release.deployment_resource_budgets({'deployment_timeout_seconds': 7200})[
        'deployment_timeout_seconds'] == 7200
    release.verify_database_backup(path, cache_mib=128, timeout_seconds=7200)
    assert observed['timeout'] == 7200


def test_snapshot_capacity_is_rejected_before_maintenance(deployment, monkeypatch):
    manager, stage, hooks = deployment
    monkeypatch.setattr(release.shutil, 'disk_usage',
                        lambda _: SimpleNamespace(free=release.SNAPSHOT_FREE_RESERVE_BYTES))
    with pytest.raises(release.DeployError, match='insufficient_snapshot_disk'):
        manager.apply(stage, NEW, '100')
    assert hooks.calls == ['preflight']


def test_snapshot_capacity_counts_committed_wal_pages_and_checks_destination(tmp_path, monkeypatch):
    live = tmp_path / 'live'
    live.mkdir()
    database = live / 'events.db'
    connection = sqlite3.connect(database)
    connection.execute('PRAGMA journal_mode=WAL')
    connection.execute('CREATE TABLE events(body BLOB)')
    connection.executemany('INSERT INTO events VALUES (?)', [(b'x' * 4000,) for _ in range(64)])
    connection.commit()
    assert database.stat().st_size < 64 * 4000
    main_file_bytes = database.stat().st_size
    pages = connection.execute('PRAGMA page_count').fetchone()[0]
    page_size = connection.execute('PRAGMA page_size').fetchone()[0]
    destination = tmp_path / 'snapshot-destination'
    destination.mkdir()
    observed = []
    monkeypatch.setattr(release.shutil, 'disk_usage',
                        lambda path: observed.append(path) or SimpleNamespace(free=10**12))
    result = release.validate_snapshot_capacity(live, ['events.db'], destination=destination)
    connection.close()
    assert result['required_bytes'] == pages * page_size
    assert result['required_bytes'] > main_file_bytes
    assert observed == [destination]


def test_same_sha_revalidation_does_not_require_another_snapshot(deployment, monkeypatch):
    manager, stage, hooks = deployment
    assert manager.apply(stage, NEW, '100')['status'] == 'deployed'
    hooks.calls.clear()
    monkeypatch.setattr(release.shutil, 'disk_usage', lambda _: SimpleNamespace(free=0))
    assert manager.apply(stage, NEW, '100')['status'] == 'already_deployed'
    assert 'maintenance' not in hooks.calls and 'stop' not in hooks.calls


def test_snapshot_capacity_rechecked_after_admissions_stop(deployment, monkeypatch):
    manager, stage, hooks = deployment
    original_stop = hooks.stop
    def consume_free_space():
        original_stop()
        monkeypatch.setattr(release.shutil, 'disk_usage', lambda _: SimpleNamespace(free=0))
    hooks.stop = consume_free_space
    with pytest.raises(release.DeployError, match='rolled_back'):
        manager.apply(stage, NEW, '100')
    assert not (manager.state / 'pending.json').exists()
    assert OLD in (manager.live / 'RELEASE_ORIGIN').read_text()
    assert not list(manager.state.glob('100-*/databases'))


@pytest.mark.parametrize('startup,stop', [(90, 120), (600, 840)])
def test_receiver_job_uses_root_configured_finite_systemd_budget(tmp_path, monkeypatch, startup, stop):
    import hashlib
    body = b'bounded upload'
    config = tmp_path / 'config.json'
    config.write_text(json.dumps({'state': str(tmp_path / 'state'), 'deployment_timeout_seconds': 7200,
                                 'startup_timeout_seconds': startup}))
    config.chmod(0o600)
    monkeypatch.setattr(ssh, 'CONFIG', config)
    # The test file is intentionally not root owned; only simulate that boundary.
    original_stat = Path.stat
    monkeypatch.setattr(Path, 'stat', lambda p, **kw: SimpleNamespace(st_uid=0, st_mode=0o600)
                        if p == config else original_stat(p, **kw))
    monkeypatch.setattr(ssh.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(ssh.signal, 'signal', lambda *_: None)
    monkeypatch.setattr(ssh.signal, 'alarm', lambda *_: None)
    monkeypatch.setattr(ssh.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(body)))
    monkeypatch.setattr(ssh.sys, 'argv', ['receiver', f'check {NEW} 100 {hashlib.sha256(body).hexdigest()} {len(body)}'])
    observed = []
    monkeypatch.setattr(ssh.subprocess, 'run', lambda argv, **kw: observed.append(argv) or SimpleNamespace(returncode=0))
    ssh.main()
    assert '--property=RuntimeMaxSec=7200' in observed[0]
    assert f'--property=TimeoutStopSec={stop}' in observed[0]


def test_larger_snapshot_cache_still_rejects_foreign_key_errors(deployment):
    manager, stage, hooks = deployment
    manager.config['snapshot_cache_mib'] = 64
    with sqlite3.connect(manager.live / 'var/data.db') as db:
        db.executescript('CREATE TABLE parent(id INTEGER PRIMARY KEY);'
                         'CREATE TABLE child(id INTEGER REFERENCES parent(id));'
                         'INSERT INTO child VALUES(123);')
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert len(db.execute('PRAGMA foreign_key_check').fetchall()) == 1
    with pytest.raises(release.DeployError, match='rolled_back'):
        manager.apply(stage, NEW, '100')
    assert OLD in (manager.live / 'RELEASE_ORIGIN').read_text()
    assert 'publish:' + NEW not in hooks.calls
    assert not (manager.state / 'pending.json').exists()


def test_larger_snapshot_cache_still_rejects_real_corrupt_index(tmp_path):
    live = tmp_path / 'live'
    live.mkdir()
    with sqlite3.connect(live / 'data.db') as db:
        db.executescript('CREATE TABLE records(value TEXT); INSERT INTO records VALUES("row");'
                         'CREATE INDEX first_index ON records(value);'
                         'CREATE INDEX second_index ON records(value);'
                         'PRAGMA writable_schema=ON;'
                         'UPDATE sqlite_master SET rootpage=(SELECT rootpage FROM sqlite_master '
                         'WHERE name="first_index") WHERE name="second_index";')
    with pytest.raises(release.DeployError, match='database_backup_invalid'):
        release.backup_databases(live, tmp_path / 'saved', ['data.db'], cache_mib=64)


@pytest.mark.parametrize('phase', ['backup', 'integrity'])
def test_native_sqlite_interrupt_can_resume_old_release_before_publication(deployment, monkeypatch, phase):
    manager, stage, hooks = deployment
    connect = sqlite3.connect
    with connect(manager.live / 'var/data.db') as db:
        db.executemany('INSERT INTO records VALUES(?)', [('retained',)] * 10000)
    fired = []

    class Interruptible(sqlite3.Connection):
        def backup(self, target, *, pages=-1, progress=None, **kwargs):
            def on_copy(*args):
                progress(*args)
                if phase == 'backup' and not fired:
                    fired.append('backup')
                    ssh.interrupted()
            return super().backup(target, pages=pages, progress=on_copy, **kwargs)

    monkeypatch.setattr(release.sqlite3, 'connect', lambda *a, **kw: connect(*a, factory=Interruptible, **kw))
    if phase == 'integrity':
        def interrupt(*args, **kwargs):
            fired.append('integrity')
            ssh.interrupted()
        monkeypatch.setattr(release.subprocess, 'run', interrupt)
    with pytest.raises(release.DeployError, match='rolled_back'):
        manager.apply(stage, NEW, '100')
    assert fired == [phase]
    assert OLD in (manager.live / 'RELEASE_ORIGIN').read_text()
    assert 'publish:' + NEW not in hooks.calls
    assert not (manager.state / 'pending.json').exists()
    with connect(manager.live / 'var/data.db') as db:
        assert db.execute('SELECT count(*) FROM records').fetchone()[0] == 10001


def test_check_only_never_stops_or_changes_live(deployment):
    manager, stage, hooks = deployment
    before = release.tree_digest(manager.live)
    assert manager.apply(stage, NEW, '100', check_only=True)['status'] == 'checked'
    assert release.tree_digest(manager.live) == before
    assert hooks.calls == ['preflight']
    assert not (manager.state / 'pending.json').exists()


def test_failed_health_rolls_back_code_but_never_restores_old_database(deployment):
    manager, stage, hooks = deployment
    hooks.fail_new = True
    with pytest.raises(release.DeployError, match='rolled_back'):
        manager.apply(stage, NEW, '100')
    assert OLD in (manager.live / 'RELEASE_ORIGIN').read_text()
    assert_runtime_preserved(manager.live)
    with sqlite3.connect(manager.live / 'var/data.db') as db:
        assert db.execute('SELECT value FROM records').fetchall() == [('before',), ('after-start',)]
    assert hooks.calls[-1] == 'publish:old'
    assert not (manager.state / 'pending.json').exists()


def test_schema_change_without_version_bump_restores_backup_and_preserves_failed_copy(deployment):
    manager, stage, hooks = deployment
    original_start = hooks.start

    def start_with_unversioned_migration():
        original_start()
        if NEW in (manager.live / 'RELEASE_ORIGIN').read_text():
            with sqlite3.connect(manager.live / 'var/data.db') as db:
                db.execute('ALTER TABLE records ADD COLUMN added TEXT')
                db.execute("INSERT INTO records(value, added) VALUES ('after-start', 'migrated')")

    hooks.start = start_with_unversioned_migration
    hooks.fail_new = True
    with pytest.raises(release.DeployError, match='rolled_back'):
        manager.apply(stage, NEW, '100')

    with sqlite3.connect(manager.live / 'var/data.db') as db:
        assert db.execute('PRAGMA table_info(records)').fetchall() == [
            (0, 'value', 'TEXT', 0, None, 0)]
        assert db.execute('SELECT value FROM records').fetchall() == [('before',)]
    saved_roots = list(manager.state.glob('100-*'))
    assert len(saved_roots) == 1
    saved = saved_roots[0]
    with sqlite3.connect(saved / 'failed-databases/var/data.db') as db:
        assert db.execute('SELECT value, added FROM records').fetchall() == [
            ('before', None), ('after-start', 'migrated'), ('after-start', None)]
    assert json.loads((saved / 'result.json').read_text())['restored_databases'] == ['var/data.db']


def test_failed_deployment_preserves_compatible_transcript_schema_and_checks_old_release(deployment):
    manager, stage, hooks = deployment
    original_start = hooks.start

    def start_with_compatible_transcript_migration():
        original_start()
        if NEW in (manager.live / 'RELEASE_ORIGIN').read_text():
            with sqlite3.connect(manager.live / 'var/compatible.db') as db:
                db.execute('ALTER TABLE records ADD COLUMN added TEXT')
                db.execute("INSERT INTO records(value, added) VALUES ('after-start', 'retained')")

    hooks.start = start_with_compatible_transcript_migration
    hooks.fail_new = True
    with pytest.raises(release.DeployError, match='rolled_back'):
        manager.apply(stage, NEW, '100')

    with sqlite3.connect(manager.live / 'var/compatible.db') as db:
        assert [row[1] for row in db.execute('PRAGMA table_info(records)')] == ['value', 'added']
        assert db.execute('SELECT value, added FROM records ORDER BY rowid').fetchall() == [
            ('before', None), ('after-start', 'retained')]
    saved = next(manager.state.glob('100-*'))
    record = json.loads((saved / 'result.json').read_text())
    assert record['preserved_compatible_databases'] == ['var/compatible.db']
    assert hooks.calls[-2:] == ['verify:' + OLD, 'publish:old']


@pytest.mark.parametrize(('path', 'error'), [
    ('var/missing.db', 'database_unavailable'),
    ('../outside.db', 'database_path_invalid'),
])
def test_invalid_database_inventory_fails_before_maintenance(deployment, path, error):
    manager, stage, hooks = deployment
    manager.config['rollback_compatible_databases'] = [path]

    with pytest.raises(release.DeployError, match=error):
        manager.apply(stage, NEW, '100')

    assert hooks.calls == ['preflight']
    assert OLD in (manager.live / 'RELEASE_ORIGIN').read_text()


@pytest.mark.parametrize('relative', ['state/muse/muse.db', 'var/sessions/transcripts'])
def test_omitted_existing_domain_database_rejected_before_maintenance(deployment, relative):
    manager, stage, hooks = deployment
    target = manager.live / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        with sqlite3.connect(target) as db:
            db.execute('CREATE TABLE records(value TEXT)')
    manager.config['databases'] = [p for p in manager.config['databases'] if p != relative]
    with pytest.raises(release.DeployError, match='database_inventory_incomplete'):
        manager.apply(stage, NEW, '100')
    assert hooks.calls == ['preflight']


def test_unsnapshotted_transcript_implementation_change_rejected_before_maintenance(deployment):
    manager, stage, hooks = deployment
    transcript = manager.live / 'var/sessions/transcripts'
    transcript.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(transcript) as db:
        db.execute('CREATE TABLE records(value TEXT)')
    manager.config['rollback_compatible_databases'] = ['var/sessions/transcripts']
    for root in (manager.live, stage / 'backend'):
        path = root / 'hub/infrastructure/transcript_repository.py'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('original schema and readers')
    (stage / 'backend/hub/infrastructure/transcript_repository.py').write_text('changed migration')
    with pytest.raises(release.DeployError, match='unsnapshotted_database_code_changed'):
        manager.apply(stage, NEW, '100')
    assert hooks.calls == ['preflight']


@pytest.mark.parametrize('relative', release.TRANSCRIPT_STORAGE_FILES)
def test_each_unsnapshotted_storage_dependency_requires_identical_bytes(tmp_path, relative):
    live, candidate = tmp_path / 'live', tmp_path / 'candidate'
    for name in release.TRANSCRIPT_STORAGE_FILES:
        for root in (live, candidate):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('same code')
    release.validate_unsnapshotted_code(live, candidate, ['var/sessions/transcripts'])
    (candidate / relative).write_text('changed code')
    with pytest.raises(release.DeployError, match='unsnapshotted_database_code_changed'):
        release.validate_unsnapshotted_code(live, candidate, ['var/sessions/transcripts'])
    # A real full-snapshot policy permits storage changes.
    release.validate_unsnapshotted_code(live, candidate, [])


def test_workbench_reader_metadata_change_requires_database_restore(tmp_path):
    path = tmp_path / 'platform.db'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE workbench_schema_meta(singleton INTEGER PRIMARY KEY, schema_version INTEGER, minimum_reader_version INTEGER)')
        db.execute('INSERT INTO workbench_schema_meta VALUES(1,1,1)')
    before = release.database_schema_fingerprint(path)
    with sqlite3.connect(path) as db:
        db.execute('UPDATE workbench_schema_meta SET minimum_reader_version=2')
    assert release.database_schema_fingerprint(path) != before


def test_real_muse_destructive_migration_restores_old_account_and_receipt_schema(deployment):
    from hub.infrastructure.muse_repository import MuseRepository

    manager, stage, hooks = deployment
    path = manager.live / 'state/muse/muse.db'
    with sqlite3.connect(path) as db:
        db.execute('DROP TABLE accounts')
        db.executescript('''
            CREATE TABLE accounts(owner TEXT PRIMARY KEY,login BLOB NOT NULL,
                revision INTEGER NOT NULL,settings TEXT NOT NULL,updated REAL NOT NULL);
            CREATE TABLE receipts(owner TEXT NOT NULL,request_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL,action TEXT NOT NULL,state TEXT NOT NULL,
                result TEXT NOT NULL,created REAL NOT NULL,PRIMARY KEY(owner,request_id));
        ''')
        db.execute('INSERT INTO accounts VALUES (?,?,?,?,?)', ('before', b'opaque', 1, '{}', 1))
        db.execute('INSERT INTO receipts VALUES (?,?,?,?,?,?,?)',
                   ('before', 'request', 'fingerprint', 'send', 'unknown', '{}', 1))
    original_start = hooks.start

    def start_with_muse_migration():
        original_start()
        if NEW in (manager.live / 'RELEASE_ORIGIN').read_text():
            with sqlite3.connect(path) as db:
                MuseRepository._init_schema(db)
                assert 'account_id' in [r[1] for r in db.execute('PRAGMA table_info(accounts)')]

    hooks.start = start_with_muse_migration
    hooks.fail_new = True
    with pytest.raises(release.DeployError, match='rolled_back'):
        manager.apply(stage, NEW, '100')
    with sqlite3.connect(path) as db:
        assert [r[1] for r in db.execute('PRAGMA table_info(accounts)')] == [
            'owner', 'login', 'revision', 'settings', 'updated']
        assert db.execute('SELECT * FROM accounts').fetchall() == [('before', b'opaque', 1, '{}', 1)]
        assert db.execute('SELECT owner,request_id,state FROM receipts').fetchall() == [
            ('before', 'request', 'unknown')]
    saved = next(manager.state.glob('100-*'))
    assert json.loads((saved / 'result.json').read_text())['restored_databases'] == ['state/muse/muse.db']


def test_partial_copy_is_rolled_back(deployment, monkeypatch):
    manager, stage, hooks = deployment
    copy = release.copy_managed

    def fail_copy(src, dst, **kwargs):
        if src == stage / 'backend':
            (dst / 'hub/web.py').write_text('partial update')
            raise OSError('disk_full')
        return copy(src, dst, **kwargs)

    monkeypatch.setattr(release, 'copy_managed', fail_copy)
    with pytest.raises(release.DeployError, match='rolled_back'):
        manager.apply(stage, NEW, '100')
    assert OLD in (manager.live / 'hub/web.py').read_text()
    assert hooks.calls[-1] == 'publish:old'


def test_failed_rollback_blocks_later_deployments(deployment):
    manager, stage, hooks = deployment
    hooks.fail_new = hooks.fail_old = True
    with pytest.raises(release.DeployError, match='rollback_failed'):
        manager.apply(stage, NEW, '100')
    assert (manager.state / 'pending.json').exists()
    assert hooks.calls[-1] == 'fail_closed'
    with pytest.raises(release.DeployError, match='unfinished'):
        manager.apply(stage, NEW, '100')


def test_incompatible_compatible_database_keeps_deployment_fail_closed(deployment):
    manager, stage, hooks = deployment
    original_start = hooks.start

    def migrate_and_start():
        original_start()
        if NEW in (manager.live / 'RELEASE_ORIGIN').read_text():
            with sqlite3.connect(manager.live / 'var/compatible.db') as db:
                db.execute('ALTER TABLE records ADD COLUMN added TEXT')

    hooks.start = migrate_and_start
    hooks.fail_new = hooks.fail_old = True
    with pytest.raises(release.DeployError, match='rollback_failed'):
        manager.apply(stage, NEW, '100')

    assert hooks.calls[-1] == 'fail_closed'
    assert 'publish:old' not in hooks.calls
    assert (manager.state / 'pending.json').exists()


@pytest.mark.parametrize('failure', ['result', 'pending'])
def test_commit_failure_restores_last_success_and_allows_retry(deployment, monkeypatch, failure):
    manager, stage, hooks = deployment
    previous = {'sha': OLD, 'run': '90'}
    last = manager.state / 'last-success.json'
    release.atomic_json(last, previous)
    write, unlink = release.atomic_json, Path.unlink
    failed = False

    def fail_write(path, value):
        nonlocal failed
        if failure == 'result' and path.name == 'result.json' and not failed:
            failed = True
            raise OSError('disk_full')
        return write(path, value)

    def fail_unlink(path, **kwargs):
        nonlocal failed
        if failure == 'pending' and path.name == 'pending.json' and not failed:
            failed = True
            raise OSError('metadata_unavailable')
        return unlink(path, **kwargs)

    monkeypatch.setattr(release, 'atomic_json', fail_write)
    monkeypatch.setattr(Path, 'unlink', fail_unlink)
    with pytest.raises(release.DeployError, match='rolled_back'):
        manager.apply(stage, NEW, '100')
    assert OLD in (manager.live / 'RELEASE_ORIGIN').read_text()
    assert json.loads(last.read_text()) == previous
    assert not (manager.state / 'pending.json').exists()
    assert manager.apply(stage, NEW, '100')['status'] == 'deployed'


def test_failed_rollback_metadata_still_closes_admissions(deployment, monkeypatch):
    manager, stage, hooks = deployment
    hooks.fail_new = hooks.fail_old = True
    write = release.atomic_json

    def fail_write(path, value):
        if value.get('phase') == 'rollback_failed':
            raise OSError('disk_full')
        return write(path, value)

    monkeypatch.setattr(release, 'atomic_json', fail_write)
    with pytest.raises((release.DeployError, OSError)):
        manager.apply(stage, NEW, '100')
    assert hooks.calls[-1] == 'fail_closed'
    assert (manager.state / 'pending.json').exists()


@pytest.mark.parametrize('tamper', ['frontend', 'origin', 'runtime', 'metadata', 'missing'])
def test_invalid_bundles_cannot_enter_host_hooks(deployment, tamper):
    manager, stage, hooks = deployment
    if tamper == 'frontend':
        (stage / 'frontend/index.html').unlink()
    elif tamper == 'origin':
        (stage / 'backend/RELEASE_ORIGIN').write_text(f'commit: {OLD}\nrun: 100\n')
    elif tamper == 'runtime':
        (stage / 'backend/credentials').mkdir()
    elif tamper == 'metadata':
        (stage / 'release.json').write_text(json.dumps({'sha': OLD, 'run': '100'}))
    else:
        (stage / 'backend/hub/web.py').unlink()
    with pytest.raises(release.DeployError):
        manager.apply(stage, NEW, '100')
    assert hooks.calls == []
    assert OLD in (manager.live / 'RELEASE_ORIGIN').read_text()


@pytest.mark.parametrize('name,kind', [('../outside', 'file'), ('/outside', 'file'),
                                     ('hub/link', 'symlink'), ('hub/hard', 'hardlink'),
                                     ('credentials/password', 'file')])
def test_archive_rejects_traversal_links_and_runtime_paths(tmp_path, name, kind):
    archive = tmp_path / 'bad.tar'
    with tarfile.open(archive, 'w') as tar:
        item = tarfile.TarInfo(name)
        if kind == 'symlink':
            item.type, item.linkname = tarfile.SYMTYPE, '/outside'
        elif kind == 'hardlink':
            item.type, item.linkname = tarfile.LNKTYPE, 'hub/web.py'
        tar.addfile(item, io.BytesIO(b''))
    with pytest.raises(release.DeployError):
        release.safe_extract(archive, tmp_path / 'target')
    assert not (tmp_path / 'target').exists()


def test_stale_run_cannot_replace_newer_release(deployment):
    manager, stage, hooks = deployment
    release.atomic_json(manager.state / 'last-success.json', {'sha': OLD, 'run': '101'})
    with pytest.raises(release.DeployError, match='stale'):
        manager.apply(stage, NEW, '100')
    assert hooks.calls == []


def test_task_arriving_before_maintenance_is_not_terminated(deployment):
    manager, stage, hooks = deployment

    def became_busy():
        raise RuntimeError('active_task')

    hooks.idle = became_busy
    with pytest.raises(release.DeployError, match='rolled_back'):
        manager.apply(stage, NEW, '100')
    assert 'stop' not in hooks.calls and 'start' not in hooks.calls
    assert hooks.calls[-1] == 'resume'
    assert OLD in (manager.live / 'RELEASE_ORIGIN').read_text()


@pytest.mark.parametrize('command', [
    'bash', 'deploy; id', '--job /tmp/job.json',
    f'deploy {NEW} 100 ' + 'a' * 64 + ' 9999999999',
    f'deploy {NEW} 0 ' + 'a' * 64 + ' 10',
    f'deploy {NEW} 100 ' + 'a' * 64 + ' 10\nwhoami',
])
def test_ssh_receiver_rejects_shell_and_unbounded_inputs(command):
    with pytest.raises(release.DeployError, match='invalid_ssh_command'):
        ssh.parse_command(command)


def test_upload_checks_length_and_digest(tmp_path):
    import hashlib
    body = b'bounded upload'
    digest = hashlib.sha256(body).hexdigest()
    assert ssh.parse_command(f'check {NEW} 100 {digest} {len(body)}') == ('check', NEW, '100', digest, len(body))
    ssh.receive(io.BytesIO(body), tmp_path / 'good', len(body), digest)
    assert (tmp_path / 'good').read_bytes() == body
    with pytest.raises(release.DeployError, match='digest'):
        ssh.receive(io.BytesIO(body), tmp_path / 'wrong', len(body), '0' * 64)
    with pytest.raises(release.DeployError, match='truncated'):
        ssh.receive(io.BytesIO(body[:-1]), tmp_path / 'short', len(body), digest)


@pytest.mark.parametrize('failure', ['upload', 'missing_result', 'failed_result'])
def test_receiver_failures_never_report_success_or_leave_partial_upload(tmp_path, monkeypatch, capsys, failure, request):
    import hashlib
    # main() owns process signal handlers in production. In-process tests must
    # restore the caller's handlers instead of interrupting later browser tests.
    previous_handlers = {sig: signal.getsignal(sig) for sig in
                         (signal.SIGINT, signal.SIGTERM, signal.SIGALRM)}
    def restore_handlers():
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)
    request.addfinalizer(restore_handlers)
    body = b'bundle'
    config = SimpleNamespace(stat=lambda: SimpleNamespace(st_uid=0, st_mode=0o600),
                             read_text=lambda: json.dumps({'state': str(tmp_path)}))
    monkeypatch.setattr(ssh, 'CONFIG', config)
    monkeypatch.setattr(ssh.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(ssh.sys, 'argv', ['receiver', f'check {NEW} 100 {hashlib.sha256(body).hexdigest()} {len(body)}'])
    monkeypatch.setattr(ssh.sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(b'' if failure == 'upload' else body)))

    def finish(argv, **kwargs):
        if failure == 'failed_result':
            release.atomic_json(Path(argv[-1]).parent / 'result.json', {'status': 'failed'})
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(ssh.subprocess, 'run', finish)
    if failure == 'upload':
        with pytest.raises(release.DeployError, match='truncated'):
            ssh.main()
        assert list((tmp_path / 'incoming').iterdir()) == []
    else:
        assert ssh.main() != 0
        result = json.loads(capsys.readouterr().out)
        assert result['status'] in ('failed', 'unconfirmed')


def test_bundle_roundtrip_keeps_same_run_frontend_and_backend(deployment, tmp_path):
    _, stage, _ = deployment
    archive = tmp_path / 'backend.tgz'
    with tarfile.open(archive, 'w:gz') as tar:
        for path in sorted((stage / 'backend').iterdir()):
            tar.add(path, arcname=path.name)
    bundle = tmp_path / 'bundle.tgz'
    release.build_bundle(archive, stage / 'frontend', bundle, NEW, '100')
    decoded = tmp_path / 'decoded'
    release.safe_extract(bundle, decoded, bundle=True)
    release.validate_stage(decoded, NEW, '100')
    assert release.tree_digest(decoded) == release.tree_digest(stage)


def test_nginx_cutover_and_restore_keep_original_account_proxy_config(tmp_path):
    nginx = tmp_path / 'site.conf'
    original = 'server {\n    root /var/www/previous;\n    location /api/ { proxy_pass http://127.0.0.1:8790; }\n}\n'
    nginx.write_text(original)
    marker = tmp_path / 'maintenance'
    hooks = HostHooks({'nginx_config': str(nginx), 'maintenance_marker': str(marker)})
    calls = []
    hooks.run = lambda command, **kwargs: calls.append(command)
    hooks.maintenance()
    assert marker.exists() and 'return 503;' in nginx.read_text()
    hooks.publish(Path('/var/www') / NEW)
    assert 'root /var/www/' + NEW in nginx.read_text()
    assert 'proxy_pass http://127.0.0.1:8790;' in nginx.read_text()
    hooks.resume()
    assert nginx.read_text() == original and not marker.exists()
    assert calls.count(['nginx', '-t']) == 3


def test_nginx_write_failure_keeps_previous_file_intact(tmp_path, monkeypatch):
    nginx = tmp_path / 'site.conf'
    original = 'server {\n    root /var/www/previous;\n}\n'
    nginx.write_text(original)
    hooks = HostHooks({'nginx_config': str(nginx), 'maintenance_marker': str(tmp_path / 'marker')})
    monkeypatch.setattr(host.os, 'replace', lambda *_: (_ for _ in ()).throw(OSError('disk_full')))
    with pytest.raises(OSError, match='disk_full'):
        hooks.write_nginx(original.replace('previous', 'candidate'))
    assert nginx.read_text() == original
    assert list(tmp_path.glob('.site.conf.*.tmp')) == []


@pytest.mark.parametrize('first_response', ['maintenance', 'old_version'])
def test_public_probe_waits_for_nginx_reload_to_take_effect(tmp_path, first_response):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            status = 503 if len(requests) == 1 and first_response == 'maintenance' else 200
            version = OLD if len(requests) == 1 else NEW
            body = json.dumps({'version': version}).encode()
            self.send_response(status)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    nginx = tmp_path / 'nginx.conf'
    nginx.write_text('server {\n root /var/www/old;\n}\n')
    hooks = HostHooks({'nginx_config': str(nginx), 'maintenance_marker': str(tmp_path / 'marker'),
                       'public_origin': f'http://127.0.0.1:{server.server_port}'})
    try:
        hooks.public_verify(NEW)
        assert requests == ['/manifest.json', '/manifest.json']
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


@pytest.mark.parametrize('response', ['unavailable', 'wrong_version', 'late_success'])
def test_public_probe_has_one_deadline_and_rejects_late_success(tmp_path, monkeypatch, response):
    nginx = tmp_path / 'nginx.conf'
    nginx.write_text('server {\n root /var/www/old;\n}\n')
    hooks = HostHooks({'nginx_config': str(nginx), 'maintenance_marker': str(tmp_path / 'marker'),
                       'public_origin': 'https://example.test'})
    now, calls = [0.0], []
    monkeypatch.setattr(host.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(host.time, 'sleep', lambda seconds: now.__setitem__(0, now[0] + seconds))

    def request(argv, *, timeout):
        calls.append(timeout)
        assert 0 < timeout <= .1 - now[0]
        assert float(argv[argv.index('--max-time') + 1]) == timeout
        now[0] += .2 if response == 'late_success' else .02
        if response == 'unavailable':
            raise release.DeployError('host_command_failed:curl')
        return json.dumps({'version': NEW if response == 'late_success' else OLD}).encode()

    hooks.run = request
    with pytest.raises(release.DeployError, match='public_frontend_not_ready'):
        hooks.public_verify(NEW, timeout=.1)
    assert calls and len(calls) <= 2


def test_ci_deploy_is_main_only_after_tests_and_same_run_packaging():
    workflow = yaml.safe_load((Path(__file__).resolve().parents[1] / '.github/workflows/ci.yml').read_text())
    job = workflow['jobs']['deploy']
    assert set(job['needs']) == {'test', 'linux-live-acceptance', 'package', 'launch-policy-windows', 'agent-adapters-macos'}
    assert "github.ref == 'refs/heads/main'" in job['if']
    assert "github.event_name == 'push'" in job['if']
    assert job['environment'] == 'production'
    assert job['concurrency']['cancel-in-progress'] is False
    assert job['timeout-minutes'] == 120
    downloads = [step['with'] for step in job['steps'] if step.get('uses', '').startswith('actions/download-artifact@')]
    assert {item['name'] for item in downloads} == {'agent-fleet-release', 'agent-fleet-frontend'}
    assert all('run-id' not in item and 'repository' not in item for item in downloads)
    steps = '\n'.join(step.get('run', '') for step in job['steps'])
    assert 'StrictHostKeyChecking=yes' in steps
    assert 'git/ref/heads/main' in steps
    assert 'systemctl' not in steps and 'docker ' not in steps  # Receiver owns privileged operations.
    for name in ('test', 'package', 'launch-policy-windows'):
        assert 'secrets.' not in json.dumps(workflow['jobs'][name])


def test_windows_ci_uses_verified_ntfs_user_temp_for_private_stores():
    workflow = yaml.safe_load((Path(__file__).resolve().parents[1] / '.github/workflows/ci.yml').read_text())
    job = workflow['jobs']['launch-policy-windows']
    assert job['timeout-minutes'] >= 45
    steps = job['steps']
    setup = next(step for step in steps if step.get('name') == 'Prepare private NTFS Windows test temp')
    command = setup['run']
    assert '$env:LOCALAPPDATA' in command and 'GetVolumeInformationW' in command and "'NTFS'" in command
    assert "StartsWith('C:\\'" in command and 'persistent ACLs' in command
    assert all(name in command for name in ('TEMP=', 'TMP=', 'FLEET_WINDOWS_TEST_TEMP=', '$env:GITHUB_ENV'))
    assert all(value in command for value in ('SetAccessRuleProtection($true, $false)',
        "'S-1-5-18'", "'S-1-5-32-544'", 'Get-Acl', 'AreAccessRulesProtected'))
    assert 'from tools.platform.artifact_windows import root_handle' in command
    assert 'with root_handle(path)' in command and '$LASTEXITCODE -ne 0' in command
    tests = next(step for step in steps if step.get('name') == 'Run Windows process and workspace tests')
    assert steps.index(setup) < steps.index(tests)
    assert '--basetemp="$env:FLEET_WINDOWS_TEST_TEMP/pytest"' in tests['run']
    assert 'RUNNER_TEMP/fleet-tests' not in tests['run']


@pytest.mark.parametrize('marker', [
    'workbench_inbox_schema_meta', 'platform_workbench_run_state_meta',
    'workflow_workbench_inbox_meta', 'session_workbench_inbox_meta',
    'supervisor_workbench_inbox_meta',
])
def test_workbench_inbox_reader_metadata_change_requires_database_restore(tmp_path, marker):
    path = tmp_path / 'platform.db'
    with sqlite3.connect(path) as db:
        db.execute(f'CREATE TABLE {marker}(singleton INTEGER PRIMARY KEY, schema_version INTEGER, minimum_reader_version INTEGER)')
        db.execute(f'INSERT INTO {marker} VALUES(1,1,1)')
    before = release.database_schema_fingerprint(path)
    with sqlite3.connect(path) as db:
        db.execute(f'UPDATE {marker} SET minimum_reader_version=2')
    assert release.database_schema_fingerprint(path) != before
