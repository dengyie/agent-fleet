"""Validated CI bundles and an in-place, data-preserving deployment transaction."""
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

MANAGED = (
    'agent_profiles.py', 'README.md', 'requirements.txt', 'requirements-test.txt',
    'report_schema.py', 'session_schema.py', 'platform_schema.py', 'RELEASE_ORIGIN',
    'connectors', 'fleet_core', 'hub', 'tools', 'deploy', 'docs', 'tests',
)
# Live operator config kept by every deploy. Older bundles may still carry
# these at the backend root; they are tolerated but never copied.
RUNTIME_FILES = ('fleet-gates.conf',)
REQUIRED = ('hub/web.py', 'hub/bootstrap.py', 'requirements.txt', 'platform_schema.py', 'RELEASE_ORIGIN')
MAX_ARCHIVE = 128 * 1024 * 1024
MAX_EXPANDED = 512 * 1024 * 1024
# A full database snapshot is written beside the live database during a
# deployment. Keep a finite amount of headroom for SQLite journals, release
# metadata, and the rollback result so a transaction never enters maintenance
# with a nearly full filesystem.
SNAPSHOT_FREE_RESERVE_BYTES = 1024 * 1024 * 1024
# Known domain stores must never silently fall out of the host's policies.
DOMAIN_DATABASES = (
    'state/fleet.db', 'var/platform/platform.db', 'var/accounts/accounts.db',
    'var/sessions/meta.db', 'var/adoptions/meta.db', 'var/supervisor/commands.db',
    'state/muse/muse.db', 'var/sessions/transcripts', 'var/sessions/search.db',
)
# Skipping a transcript snapshot is only safe while its storage implementation
# and initialization dependencies remain unchanged. A changed implementation
# requires the operator to provision a full snapshot, not assert compatibility.
TRANSCRIPT_STORAGE_FILES = (
    'hub/infrastructure/transcript_repository.py', 'hub/infrastructure/sqlite.py',
    'hub/composition/sessions.py', 'hub/composition/control_plane.py',
    'hub/config.py', 'hub/bootstrap.py', 'session_schema.py',
    'fleet_core/session/crypto.py', 'fleet_core/session/redact.py',
)


class DeployError(RuntimeError):
    pass


def deployment_resource_budgets(config):
    """Root-owned, finite budgets; defaults preserve the existing receiver."""
    result = {}
    for name, default, minimum, maximum in (
            ('snapshot_cache_mib', 2, 2, 1024),
            ('deployment_timeout_seconds', 600, 600, 7200),
            ('startup_timeout_seconds', 90, 90, 600)):
        value = config.get(name, default)
        if type(value) is not int or not minimum <= value <= maximum:
            raise DeployError('invalid_deployment_resource_budget')
        result[name] = value
    return result


def identity(sha, run):
    if not re.fullmatch(r'[0-9a-f]{40}', str(sha)) or not re.fullmatch(r'[1-9][0-9]{0,19}', str(run)):
        raise DeployError('invalid_release_identity')


def atomic_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, sort_keys=True) + '\n')
    with temporary.open('rb') as stream:
        os.fsync(stream.fileno())
    temporary.replace(path)


def safe_extract(archive, target, *, bundle=False):
    """Reject every link, duplicate and non-regular member before writing."""
    with tarfile.open(archive, 'r:*') as source:
        members, expanded = [], 0
        seen = set()
        for member in source:
            members.append(member)
            expanded += member.size
            if len(members) > 30000 or expanded > MAX_EXPANDED:
                raise DeployError('archive_too_large')
            path = PurePosixPath(member.name)
            if (path.is_absolute() or '..' in path.parts or '\\' in member.name
                    or not path.parts or path.parts[0] == '.' or member.name in seen
                    or not (member.isfile() or member.isdir())):
                raise DeployError('unsafe_archive_member')
            seen.add(member.name)
            allowed = ('backend', 'frontend', 'release.json') if bundle else (*MANAGED, *RUNTIME_FILES)
            if path.parts[0] not in allowed:
                raise DeployError('unexpected_archive_root')
        for member in members:
            destination = target / member.name
            if member.isdir():
                destination.mkdir(parents=True, exist_ok=True)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            with source.extractfile(member) as src, destination.open('xb') as out:
                shutil.copyfileobj(src, out)
            destination.chmod(0o755 if member.mode & 0o111 else 0o644)


def validate_stage(stage, sha, run):
    identity(sha, run)
    metadata = json.loads((stage / 'release.json').read_text())
    if metadata != {'sha': sha, 'run': str(run)}:
        raise DeployError('bundle_identity_mismatch')
    backend, frontend = stage / 'backend', stage / 'frontend'
    if any(not (backend / path).is_file() for path in REQUIRED):
        raise DeployError('incomplete_backend')
    if {p.name for p in backend.iterdir()} - set((*MANAGED, *RUNTIME_FILES)):
        raise DeployError('runtime_in_backend')
    origin = dict(line.split(': ', 1) for line in (backend / 'RELEASE_ORIGIN').read_text().splitlines())
    if origin.get('commit') != sha or origin.get('run') != str(run):
        raise DeployError('backend_identity_mismatch')
    manifest = json.loads((frontend / 'manifest.json').read_text())
    files = {p.relative_to(frontend).as_posix() for p in frontend.rglob('*') if p.is_file()}
    if (manifest.get('version') != sha or 'index.html' not in files
            or len(manifest.get('files', [])) != len(set(manifest.get('files', [])))
            or set(manifest.get('files', [])) != files - {'manifest.json'}):
        raise DeployError('frontend_identity_mismatch')
    for relative in files:
        parts = PurePosixPath(relative).parts
        if any(p in ('credentials', '.env', '.git') or p.endswith(('.key', '.pem', '.db', '.sqlite')) for p in parts):
            raise DeployError('runtime_in_frontend')


def build_bundle(backend_archive, frontend, output, sha, run):
    identity(sha, run)
    with tempfile.TemporaryDirectory() as directory:
        stage = Path(directory)
        safe_extract(backend_archive, stage / 'backend')
        if any(p.is_symlink() for p in frontend.rglob('*')):
            raise DeployError('frontend_link')
        shutil.copytree(frontend, stage / 'frontend')
        (stage / 'release.json').write_text(json.dumps({'sha': sha, 'run': str(run)}))
        validate_stage(stage, sha, run)
        with tarfile.open(output, 'w:gz') as archive:
            for name in ('backend', 'frontend', 'release.json'):
                archive.add(stage / name, arcname=name)
    if output.stat().st_size > MAX_ARCHIVE:
        raise DeployError('archive_too_large')


def remove(path):
    if path.is_symlink():
        raise DeployError('managed_path_is_symlink')
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()


def copy_managed(source, target, *, uid=None, gid=None):
    for name in MANAGED:
        src, dst = source / name, target / name
        remove(dst)
        if src.is_dir():
            shutil.copytree(src, dst)
        elif src.exists():
            shutil.copy2(src, dst)
        if uid is not None and dst.exists():
            os.chown(dst, uid, gid)
            if dst.is_dir():
                for path in dst.rglob('*'):
                    os.chown(path, uid, gid)


SNAPSHOT_CHECK = '''
from contextlib import closing
from pathlib import Path
import sqlite3, sys
with closing(sqlite3.connect(Path(sys.argv[1]).as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
    db.execute('PRAGMA cache_size=-' + str(int(sys.argv[2]) * 1024))
    if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        sys.exit(1)
    if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
        sys.exit(1)
'''


def verify_database_backup(path, *, cache_mib, timeout_seconds=3600):
    # Native btree integrity checks can spend minutes without a VM progress
    # callback. Keep the receiver in Python so SIGTERM can kill/reap the check
    # and execute rollback, even during those native phases.
    timeout_seconds = deployment_resource_budgets(
        {'deployment_timeout_seconds': timeout_seconds})['deployment_timeout_seconds']
    try:
        result = subprocess.run(
            [sys.executable, '-c', SNAPSHOT_CHECK, str(path), str(cache_mib)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout_seconds)
    except (OSError, subprocess.TimeoutExpired):
        raise DeployError('database_backup_invalid') from None
    if result.returncode:
        raise DeployError('database_backup_invalid')


def backup_databases(live, destination, paths, *, cache_mib=2, timeout_seconds=3600):
    budgets = deployment_resource_budgets({'snapshot_cache_mib': cache_mib,
                                           'deployment_timeout_seconds': timeout_seconds})
    cache_mib = budgets['snapshot_cache_mib']
    timeout_seconds = budgets['deployment_timeout_seconds']
    destination.mkdir()
    for relative in paths:
        path = live / relative
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(live.resolve()):
            raise DeployError('database_unavailable')
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)) as src:
                with closing(sqlite3.connect(target)) as dst, dst:
                    # Enter Python between bounded copy chunks so the receiver
                    # can handle SIGTERM before changing live code or data.
                    src.backup(dst, pages=8192, progress=lambda *_: None)
        except sqlite3.Error:
            raise DeployError('database_backup_invalid') from None
        verify_database_backup(target, cache_mib=cache_mib, timeout_seconds=timeout_seconds)


def validate_database_inventory(live, snapshot_paths, compatible_paths):
    """Validate the complete deployment database inventory before downtime."""
    if not isinstance(snapshot_paths, (list, tuple)) or not isinstance(compatible_paths, (list, tuple)):
        raise DeployError('database_inventory_invalid')
    if any(not isinstance(path, str) for path in (*snapshot_paths, *compatible_paths)):
        raise DeployError('database_inventory_invalid')
    paths = (*snapshot_paths, *compatible_paths)
    if len(paths) != len(set(paths)):
        raise DeployError('database_inventory_duplicate')
    if any((live / relative).exists() and relative not in paths for relative in DOMAIN_DATABASES):
        raise DeployError('database_inventory_incomplete')
    root = live.resolve()
    fingerprints = {}
    for relative in paths:
        candidate = PurePosixPath(relative)
        if (candidate.is_absolute() or not candidate.parts or '..' in candidate.parts
                or '\\' in relative or candidate.as_posix() != relative):
            raise DeployError('database_path_invalid')
        path = live / relative
        if (path.is_symlink() or not path.is_file()
                or not path.resolve().is_relative_to(root)):
            raise DeployError('database_unavailable')
        fingerprint = database_schema_fingerprint(path)
        if fingerprint == ('unreadable', None, None):
            raise DeployError('database_unreadable')
        fingerprints[relative] = fingerprint
    return fingerprints


def validate_snapshot_capacity(live, snapshot_paths, *, destination=None,
                               reserve_bytes=SNAPSHOT_FREE_RESERVE_BYTES):
    """Reject a full-snapshot deployment before maintenance when disk is tight."""
    required = 0
    for relative in snapshot_paths:
        path = live / relative
        try:
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
                page_count = db.execute('PRAGMA page_count').fetchone()[0]
                page_size = db.execute('PRAGMA page_size').fetchone()[0]
            required += page_count * page_size
        except (OSError, sqlite3.Error):
            raise DeployError('database_unavailable') from None
    try:
        available = shutil.disk_usage(destination or live).free
    except OSError:
        raise DeployError('deployment_disk_unavailable') from None
    if available < required + reserve_bytes:
        raise DeployError('insufficient_snapshot_disk')
    return {'available_bytes': available, 'required_bytes': required, 'reserve_bytes': reserve_bytes}


def validate_unsnapshotted_code(live, backend, compatible_paths):
    if 'var/sessions/transcripts' not in compatible_paths:
        return
    for relative in TRANSCRIPT_STORAGE_FILES:
        previous, candidate = live / relative, backend / relative
        if (not previous.is_file() or not candidate.is_file()
                or previous.is_symlink() or candidate.is_symlink()
                or previous.read_bytes() != candidate.read_bytes()):
            raise DeployError('unsnapshotted_database_code_changed')


def database_schema_fingerprint(path):
    """Base and optional domain schema/readers required to reopen the database.

    An unreadable database (e.g. left half-migrated) yields a sentinel that
    never equals a readable version, so rollback treats it as changed.
    """
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
            base = ('user_version', db.execute('PRAGMA user_version').fetchone()[0])
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
                row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                if row is not None:
                    base = ('meta', str(row[0]))
            domains = []
            for table in ('workflow_schema_meta', 'workflow_summary_schema_meta', 'workflow_external_schema_meta',
                          'workflow_integration_schema_meta', 'capability_schema_meta', 'mcp_catalog_meta',
                          'workbench_schema_meta', 'workbench_inbox_schema_meta',
                          'workbench_muse_schema_meta', 'muse_workbench_receipt_meta',
                          'platform_workbench_run_state_meta', 'workflow_workbench_inbox_meta',
                          'session_workbench_inbox_meta', 'supervisor_workbench_inbox_meta'):
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                    rows = db.execute(f'SELECT singleton,schema_version,minimum_reader_version FROM {table} ORDER BY singleton LIMIT 2').fetchall()
                    domains.append((table, tuple(rows)))
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_repository_meta'").fetchone():
                # Profile versions are key/value metadata, unlike platform domains.
                # Operational markers and business rows must not cause data restore.
                rows = db.execute(
                    'SELECT key,value FROM task_repository_meta WHERE key IN (?,?,?) ORDER BY key',
                    ('agent_profile_schema', 'task_profile_snapshot_schema', 'agent_profile_minimum_reader'),
                ).fetchall()
                domains.append(('task_repository_meta', tuple(rows)))
            schema = db.execute(
                "SELECT type,name,tbl_name,sql FROM sqlite_master "
                "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name,tbl_name"
            ).fetchall()
            return base, tuple(domains), tuple(schema)
    except sqlite3.Error:
        return ('unreadable', None, None)


def changed_schema_databases(live, saved, paths):
    """Databases whose live schema differs from the pre-deploy backup copy."""
    return [relative for relative in paths
            if database_schema_fingerprint(live / relative) != database_schema_fingerprint(saved / relative)]


def restore_databases(live, saved, aside, paths, *, uid=None, gid=None):
    """Replace live databases with their backups; keep the replaced files aside.

    Only used when the failed release changed a schema the old code cannot open
    (newer schema_version => unsupported_schema_version).  Rows written by the
    failed release are preserved in ``aside`` for manual recovery.
    """
    for relative in paths:
        path = live / relative
        if path.is_symlink() or not path.resolve().is_relative_to(live.resolve()):
            raise DeployError('database_unavailable')
        temporary = path.with_name(f'.{path.name}.restore')
        shutil.copy2(saved / relative, temporary)
        with temporary.open('rb') as stream:
            os.fsync(stream.fileno())
        target = aside / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        for suffix in ('', '-wal', '-shm', '-journal'):
            sidecar = path.with_name(path.name + suffix)
            if sidecar.exists():
                shutil.move(sidecar, target.with_name(target.name + suffix))
        if uid is not None:
            os.chown(temporary, uid, gid)
        temporary.replace(path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def tree_digest(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


class Deployment:
    def __init__(self, config, hooks):
        deployment_resource_budgets(config)
        self.config, self.hooks = config, hooks
        self.live = Path(config['live'])
        self.state = Path(config['state'])
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)

    @contextmanager
    def lock(self):
        with (self.state / 'deploy.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise DeployError('deployment_busy') from None
            yield

    def apply(self, stage, sha, run, *, check_only=False):
        budgets = deployment_resource_budgets(self.config)
        with self.lock():
            validate_stage(stage, sha, run)
            if self.live.is_symlink() or not self.live.is_dir():
                raise DeployError('live_must_be_directory')
            pending = self.state / 'pending.json'
            if pending.exists():
                raise DeployError('unfinished_deployment_requires_recovery')
            last_path = self.state / 'last-success.json'
            last = json.loads(last_path.read_text()) if last_path.exists() else None
            if last and int(run) < int(last['run']):
                raise DeployError('stale_deployment')
            self.hooks.preflight(stage / 'backend')
            compatible_paths = self.config.get('rollback_compatible_databases', [])
            database_schema_before = validate_database_inventory(
                self.live, self.config['databases'], compatible_paths)
            validate_unsnapshotted_code(self.live, stage / 'backend', compatible_paths)
            compatible_schema_before = {path: database_schema_before[path]
                                        for path in compatible_paths}
            if check_only:
                validate_snapshot_capacity(self.live, self.config['databases'], destination=self.state)
                return {'status': 'checked', 'sha': sha, 'run': str(run)}
            if last and last['sha'] == sha:
                self.hooks.verify(sha)
                self.hooks.public_verify(sha)
                return {'status': 'already_deployed', 'sha': sha, 'run': str(run)}
            validate_snapshot_capacity(self.live, self.config['databases'], destination=self.state)
            backup = Path(tempfile.mkdtemp(prefix=f'{run}-', dir=self.state))
            code = backup / 'code'
            code.mkdir()
            copy_managed(self.live, code)
            old_origin = dict(line.split(': ', 1) for line in (code / 'RELEASE_ORIGIN').read_text().splitlines())
            old_sha = old_origin['commit']
            self.hooks.save(backup)
            record = {'sha': sha, 'run': str(run), 'backup': str(backup), 'phase': 'prepared'}
            atomic_json(pending, record)
            changed = False
            stopping = False
            databases_saved = False
            try:
                self.hooks.maintenance()
                self.hooks.idle()  # Recheck after public admissions have stopped.
                stopping = True
                self.hooks.stop()
                validate_snapshot_capacity(self.live, self.config['databases'], destination=self.state)
                backup_databases(self.live, backup / 'databases', self.config['databases'],
                                 cache_mib=budgets['snapshot_cache_mib'],
                                 timeout_seconds=budgets['deployment_timeout_seconds'])
                databases_saved = True
                record['phase'] = 'copying'
                atomic_json(pending, record)
                changed = True  # Copy failure can leave only part of the new tree.
                copy_managed(stage / 'backend', self.live, uid=self.config.get('uid'), gid=self.config.get('gid'))
                static = Path(self.config['frontend_root']) / sha
                if static.exists():
                    if static.is_symlink() or tree_digest(static) != tree_digest(stage / 'frontend'):
                        raise DeployError('frontend_release_conflict')
                else:
                    shutil.copytree(stage / 'frontend', static)
                self.hooks.start()
                self.hooks.verify(sha)
                self.hooks.publish(static)
                self.hooks.public_verify(sha)
                record.update(phase='succeeded', status='deployed')
                atomic_json(backup / 'result.json', record)
                atomic_json(last_path, record)
                pending.unlink()
                return record
            except BaseException as exc:
                record.update(status='failed', error=type(exc).__name__)
                try:
                    if not stopping:
                        self.hooks.resume()
                    else:
                        self.hooks.maintenance()
                        self.hooks.stop()
                        if changed:
                            copy_managed(code, self.live, uid=self.config.get('uid'), gid=self.config.get('gid'))
                        # 默认保留新版本写入的数据(SOP)；但若新版本已升级 schema，
                        # 旧代码会以 unsupported_schema_version 拒绝启动，只能回到备份。
                        if databases_saved:
                            migrated = changed_schema_databases(
                                self.live, backup / 'databases', self.config['databases'])
                            if migrated:
                                restore_databases(
                                    self.live, backup / 'databases', backup / 'failed-databases',
                                    migrated, uid=self.config.get('uid'), gid=self.config.get('gid'))
                                record['restored_databases'] = migrated
                        database_schema_after = validate_database_inventory(
                            self.live, self.config['databases'], compatible_paths)
                        advanced_compatible = [path for path, before in compatible_schema_before.items()
                                               if database_schema_after[path] != before]
                        if advanced_compatible:
                            record['preserved_compatible_databases'] = advanced_compatible
                        self.hooks.start()
                        self.hooks.verify(old_sha)
                        self.hooks.publish(None)
                    # A failed commit may already have advanced the success record.
                    if last is None:
                        last_path.unlink(missing_ok=True)
                    else:
                        atomic_json(last_path, last)
                    record['phase'] = 'rolled_back'
                    atomic_json(backup / 'result.json', record)
                    pending.unlink()
                except BaseException as rollback_error:
                    record['phase'] = 'rollback_failed'
                    record['rollback_error'] = type(rollback_error).__name__
                    try:
                        atomic_json(pending, record)
                        atomic_json(backup / 'result.json', record)
                    finally:
                        self.hooks.fail_closed()
                raise DeployError(record['phase']) from exc
