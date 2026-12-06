"""Durable account-scoped history observation beside the native AGY terminal.

No terminal reads, Agent invocations or model requests occur here.  Sources are
registered privately; the control-client can continue reading native SQLite
history after the foreground launcher exits.  ACP stores are never imported.
"""
from __future__ import annotations

import copy
import argparse
import hashlib
import json
import math
import os
import re
import signal
import stat
import threading
import time
from collections import OrderedDict
from pathlib import Path

from fleet_core.provider_accounts import account_id as validate_account_id
from tools.private_json_store import PrivateJsonStore
from tools.provider_accounts_cli import AccountCliError

NAMESPACES = frozenset({'antigravity-cli', 'antigravity'})
MAX_SOURCES = 64
MAX_ENTRIES_PER_SCAN = 256
_SCOPE_KEYS = {'version', 'origin', 'machine', 'account_id', 'owner_digest',
               'profile', 'app_data_dir'}
_DIGEST = re.compile(r'[a-f0-9]{64}\Z')
_UUID_DB = re.compile(r'[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}\.db\Z')


def _canonical(path):
    path = Path(path).expanduser().absolute()
    # Resolve only after checking every existing component: an alias must not
    # turn a different account or an ambient credential tree into this source.
    for component in (path, *path.parents):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('agy_source_unsafe')
    return path


def _validate_scope(scope):
    if (not isinstance(scope, dict) or set(scope) != _SCOPE_KEYS
            or type(scope['version']) is not int or scope['version'] != 1):
        raise ValueError('agy_source_scope_invalid')
    validate_account_id(scope['account_id'])
    if (not isinstance(scope['owner_digest'], str) or not _DIGEST.fullmatch(scope['owner_digest'])
            or scope['app_data_dir'] not in NAMESPACES):
        raise ValueError('agy_source_scope_invalid')
    for key, limit in (('origin', 2048), ('machine', 128), ('profile', 4096)):
        if (not isinstance(scope[key], str) or not 1 <= len(scope[key]) <= limit
                or any(ord(c) < 32 for c in scope[key])):
            raise ValueError('agy_source_scope_invalid')
    if not Path(scope['profile']).is_absolute():
        raise ValueError('agy_source_scope_invalid')


class _Registry(PrivateJsonStore):
    def __init__(self, cfg):
        super().__init__(Path(cfg.cache_dir) / 'agy-native', 'sources.json',
            max_bytes=512 * 1024, error_prefix='agy_sources', busy_code='agy_sources_busy')

    def empty(self):
        return {'version': 1, 'sources': []}

    def _validate(self, value):
        if (not isinstance(value, dict) or set(value) != {'version', 'sources'}
                or value['version'] != 1 or not isinstance(value['sources'], list)
                or len(value['sources']) > MAX_SOURCES):
            raise ValueError('agy_sources_invalid')
        seen = set()
        for scope in value['sources']:
            _validate_scope(scope)
            # A source may only belong to one origin/owner.  Never silently
            # redirect a previously registered account when runner.yaml moves.
            key = scope['profile'], scope['app_data_dir']
            if key in seen:
                raise ValueError('agy_sources_invalid')
            seen.add(key)


class _AccountState(PrivateJsonStore):
    def __init__(self, directory):
        super().__init__(directory, 'state.json', max_bytes=8192,
            error_prefix='agy_account', busy_code='agy_account_busy')

    def empty(self):
        raise ValueError('agy_account_missing')

    def _validate(self, value):
        if (not isinstance(value, dict) or value.get('schema') != 1
                or type(value.get('generation')) is not int or value['generation'] < 1
                or type(value.get('revision')) is not int or value['revision'] < 1
                or type(value.get('logged_in')) is not bool):
            raise ValueError('agy_account_invalid')
        validate_account_id(value.get('account_id'))


def validate_scope(cfg, scope):
    """Check origin, machine, local owner and exact profile without mutation."""
    _validate_scope(scope)
    if (scope['origin'] != str(cfg.hub).rstrip('/') or scope['machine'] != cfg.machine
            or cfg.supervisor_manifest_dir is None):
        raise ValueError('agy_source_scope_mismatch')
    directory = _canonical(Path(cfg.supervisor_manifest_dir) / 'provider-accounts' /
                           hashlib.sha256(scope['account_id'].encode('ascii')).hexdigest())
    profile = _canonical(scope['profile'])
    if profile != directory / 'profile' or not profile.is_dir():
        raise ValueError('agy_source_profile_mismatch')
    info = profile.stat()
    if os.name != 'nt' and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError('agy_source_unsafe')
    with _AccountState(directory).reading() as store:
        state = store.read()
    if (state['account_id'] != scope['account_id']
            or state.get('owner_digest') != scope['owner_digest']
            or state.get('state') == 'disabled'):
        raise ValueError('agy_source_owner_mismatch')
    # Reading already-authorized history remains useful after logout.  No
    # login credential, model request, or resume capability is involved here.
    return profile


def source_root(cfg, scope):
    profile = validate_scope(cfg, scope)
    # Ordinary AGY ignores GEMINI_HOME.  Only its HOME/.gemini layout was
    # verified; Fleet's existing profile/antigravity-acp is a separate store.
    return _canonical(profile / 'native-home' / '.gemini' /
                      scope['app_data_dir'] / 'conversations')


def registered_sources(cfg):
    """Bounded owner-validated registrations matching this runner only."""
    try:
        with _Registry(cfg).reading() as store:
            rows = store.read()['sources']
    except (OSError, ValueError, AccountCliError):
        return []
    result = []
    for row in rows:
        try:
            validate_scope(cfg, row)
        except (OSError, ValueError, AccountCliError):
            continue
        result.append(row)
    return result


def register_source(cfg, scope):
    validate_scope(cfg, scope)
    with _Registry(cfg).locked() as store:
        value = store.read()
        key = scope['profile'], scope['app_data_dir']
        for row in value['sources']:
            if (row['profile'], row['app_data_dir']) == key:
                if row != scope:
                    raise ValueError('agy_source_scope_mismatch')
                return
        if len(value['sources']) >= MAX_SOURCES:
            raise ValueError('agy_sources_full')
        value['sources'].append(dict(scope))
        store.write(value)


def _fingerprint(path):
    values = []
    for file in (path, Path(str(path) + '-wal'),
                 path.parent.parent / 'conversation_summaries.db',
                 path.parent.parent / 'conversation_summaries.db-wal'):
        try:
            info = _canonical(file).stat()
            if not stat.S_ISREG(info.st_mode):
                raise ValueError('agy_source_unsafe')
            values.extend((info.st_ino, info.st_size, info.st_mtime_ns))
        except FileNotFoundError:
            values.extend((None, None, None))
    return tuple(values)


def archive_config(cfg):
    """Keep numbered-account spools outside legacy unscoped replay discovery."""
    config = copy.copy(cfg)
    config.cache_dir = _canonical(Path(cfg.cache_dir) / 'agy-native' / 'archive-cache')
    return config


def _scoped_post(scope, cfg, url, body, send, should_stop):
    validate_scope(cfg, scope)
    if should_stop():
        raise RuntimeError('agy_sync_stopped')
    if send is None:
        from tools.session.sync import post
        status, result = post(cfg, url, body, budget_s=5)
    else:
        status, result = send(cfg, url, body)
    if status != 200:
        # The native process owns stderr; retain pending work silently.
        raise RuntimeError('conversation_upload_pending')
    return status, result


def _replay_entries(cfg, send, should_stop):
    """Stream one private replay directory; never consult ambient sources."""
    from tools.runner_source import MAX_RECORD_BYTES, private_read
    from tools.session.agy_archive import recover_receipt
    from tools.session.runner_capture import RunnerCapture, session_prefix, _quiet_native_record
    from tools.session.spool import SpoolBusy
    config = archive_config(cfg)
    root = _canonical(config.cache_dir / 'conversations')
    if not root.is_dir():
        return
    prefix = session_prefix(cfg.machine)
    with os.scandir(root) as entries:
        for entry in entries:
            if should_stop():
                return
            capture = None
            ok = True
            try:
                if entry.name.startswith(prefix) and entry.name.endswith('.json'):
                    record = _canonical(root / entry.name)
                    data = json.loads(private_read(record, MAX_RECORD_BYTES))
                    if (not isinstance(data, dict) or data.get('agent_type') != 'agy'
                            or not isinstance(data.get('attempt_id'), str)
                            or not data['attempt_id'].startswith('native_')
                            or record.stem != prefix + data['attempt_id']
                            or data.get('launch_origin') is not None):
                        raise ValueError('agy_source_scope_invalid')
                    scope = data.get('agy_sync_scope')
                    validate_scope(cfg, scope)
                    if not _quiet_native_record(root, record, data):
                        capture = RunnerCapture(config, data,
                            lambda c, u, b: _scoped_post(scope, c, u, b, send, should_stop),
                            replay=True, preserve_source=False)
                        if (root / (record.stem + '.agy-cursor')).exists():
                            recover_receipt(capture)
                        capture.flush(should_stop=should_stop)
                        ok = capture.fully_acked()
            except SpoolBusy:
                pass  # a live writer owns and uploads this exact spool
            except Exception:
                ok = False
            finally:
                if capture is not None:
                    capture.bridge.close()
            yield ok


def replay_registered(cfg, post=None, *, should_stop=lambda: False):
    """Recover only scoped account uploads, including after native DB removal."""
    complete = True
    for ok in _replay_entries(cfg, post, should_stop):
        complete = complete and ok
    return complete


class RegisteredAgySync:
    """Shared registered-source scanner, also used by the control-client."""
    def __init__(self, cfg, *, send=None, stopping=None, scope=None, budget_s=1):
        self.cfg = cfg
        self.send = send
        self.stopping = stopping if stopping is not None else threading.Event()
        self.scope = scope
        self.budget_s = budget_s
        self.completed = OrderedDict()
        self.last_error = None
        self._paths = None
        self._replay_paths = None
        # A directory iterator can be exhausted in the same scan slice that
        # processes a bounded SQLite page. Retain an incomplete source so the
        # next slice resumes that source instead of merely closing the iterator.
        self._pending_path = None

    def _sources(self):
        if self.scope is not None:
            validate_scope(self.cfg, self.scope)
            return [self.scope]
        return registered_sources(self.cfg)

    def _iter_paths(self):
        for scope in self._sources():
            try:
                root = source_root(self.cfg, scope)
                if not root.is_dir():
                    continue
                # One immediate conversations directory only.  No credentials,
                # settings, skill trees or ACP histories are traversed.
                # Keep scandir streaming even through unrelated/corrupt names.
                # scan_once counts every entry, so such files cannot evade
                # its deadline by starving a UUID-only generator of yields.
                with os.scandir(root) as entries:
                    for entry in entries:
                        yield scope, root, entry.name
            except (OSError, ValueError, AccountCliError):
                self.last_error = 'source_unavailable'

    def _post(self, scope, cfg, url, body):
        return _scoped_post(scope, cfg, url, body, self.send, self.stopping.is_set)

    def _replay_once(self):
        if self._replay_paths is None:
            self._replay_paths = _replay_entries(self.cfg, self.send, self.stopping.is_set)
        deadline = time.monotonic() + self.budget_s
        for _ in range(MAX_ENTRIES_PER_SCAN):
            if self.stopping.is_set():
                return
            try:
                item = next(self._replay_paths, None)
            except (OSError, ValueError, AccountCliError):
                self._replay_paths = None
                self.last_error = 'source_unavailable'
                return
            if item is None:
                self._replay_paths = None
                return
            if not item:
                self.last_error = 'sync_pending'
            if time.monotonic() >= deadline:
                return

    def scan_once(self):
        from tools.session.agy_archive import sync_agy
        from tools.platform.artifact_lock import artifact_io_slot, ArtifactSlotError
        self.last_error = None
        self._replay_once()
        if self._paths is None:
            self._paths = self._iter_paths()
        deadline = time.monotonic() + self.budget_s
        visited = 0
        while not self.stopping.is_set():
            if visited and (visited >= MAX_ENTRIES_PER_SCAN or time.monotonic() >= deadline):
                return
            if self._pending_path is not None:
                item = self._pending_path
                self._pending_path = None
            else:
                try:
                    item = next(self._paths, None)
                except (OSError, ValueError, AccountCliError):
                    self._paths = None
                    self.last_error = 'source_unavailable'
                    return
                if item is None:
                    self._paths = None
                    return
            scope, root, name = item
            visited += 1
            if not _UUID_DB.fullmatch(name):
                continue
            path = root / name
            try:
                # Revalidate for each SQLite page even while continuing an
                # iterator from an earlier scan slice or owner generation.
                if source_root(self.cfg, scope) != root or _canonical(path).parent != root:
                    raise ValueError('agy_source_changed')
                fingerprint = _fingerprint(path)
                if self.completed.get(path) == fingerprint:
                    continue
                # Sidecar + control-client share a nonblocking per-file slot;
                # only one scanner reads/appends/uploads this source at a time.
                key = hashlib.sha256(str(path).encode()).hexdigest()
                with _Registry(self.cfg).reading(create=True) as store:
                    with artifact_io_slot(store.directory, key, 1):
                        complete = sync_agy(archive_config(self.cfg), path,
                            lambda cfg, url, body: self._post(scope, cfg, url, body),
                            should_stop=self.stopping.is_set,
                            task={'provider_account_id': scope['account_id'],
                                  'agy_sync_scope': scope})
                if complete:
                    self.completed[path] = fingerprint
                    self.completed.move_to_end(path)
                    if len(self.completed) > 4096:
                        self.completed.popitem(last=False)
                else:
                    self._pending_path = (scope, root, name)
                    # Yield the slice immediately.  Re-entering the same
                    # source in this call would defeat the bounded page and
                    # let a slow or active conversation consume the entire
                    # scan budget (and starve other registered sources).
                    return
            except ArtifactSlotError:
                continue
            except Exception:
                self.last_error = 'sync_pending'

    def close(self):
        """Close the retained directory iterator on its scanner's thread."""
        self.stopping.set()
        if self._paths is not None:
            self._paths.close()
            self._paths = None
        if self._replay_paths is not None:
            self._replay_paths.close()
            self._replay_paths = None
        self._pending_path = None


class AgyNativeSync(RegisteredAgySync):
    """Asynchronous sidecar.  start/close never wait for Hub availability."""
    def __init__(self, cfg, *, profile, account_id=None, owner_id=None,
                 app_data_dir=None, cwd=None, pid=None, log_path=None,
                 interval=5, send=None):
        if (not isinstance(owner_id, str) or not owner_id or len(owner_id) > 512
                or type(interval) not in (int, float) or not 1 <= interval <= 300):
            raise ValueError('agy_sync_options_invalid')
        config = copy.copy(cfg)
        config.transport = copy.copy(cfg.transport) if cfg.transport is not None else None
        owner_digest = hashlib.sha256(owner_id.encode()).hexdigest()
        scope = {'version': 1, 'origin': str(cfg.hub).rstrip('/'), 'machine': cfg.machine,
                 'account_id': account_id, 'owner_digest': owner_digest,
                 'profile': str(Path(profile).expanduser().absolute()),
                 'app_data_dir': app_data_dir or 'antigravity-cli'}
        _validate_scope(scope)
        super().__init__(config, send=send, scope=scope)
        self.interval = interval
        self.thread = None
        self._registered = False

    def register(self):
        if not self._registered:
            register_source(self.cfg, self.scope)
            self._registered = True

    def scan_once(self):
        try:
            self.register()
            super().scan_once()
        except Exception:
            self.last_error = 'sync_pending'

    def _run(self):
        try:
            # Keep registration even when a very short native process exits
            # before this thread receives its first scan timeslice.
            try:
                self.register()
            except Exception:
                self.last_error = 'sync_pending'
            while not self.stopping.is_set():
                self.scan_once()
                self.stopping.wait(self.interval)
        finally:
            super().close()

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, name='agy-native-sync', daemon=True)
            self.thread.start()
        return self

    def close(self):
        self.stopping.set()
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(timeout=1)
        if self.thread is None or not self.thread.is_alive():
            super().close()


def start_sync(cfg, **kwargs):
    return AgyNativeSync(cfg, **kwargs).start()


def main(argv=None):
    """Independent registered-account scanner for a user service/LaunchAgent."""
    from tools.runner_config import load_config
    from tools.platform.artifact_lock import artifact_io_slot, ArtifactSlotError
    parser = argparse.ArgumentParser(description='后台同步已登记的原生 AGY 账号会话')
    parser.add_argument('--config', required=True)
    parser.add_argument('--once', action='store_true')
    parser.add_argument('--interval', type=float, default=15)
    args = parser.parse_args(argv)
    if not math.isfinite(args.interval) or not 0 < args.interval <= 300:
        parser.error('--interval 必须大于 0 且不超过 300 秒')
    cfg = load_config(args.config)
    stopping = threading.Event()
    previous = {}
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous[signum] = signal.signal(signum, lambda *_: stopping.set())
    scanner = RegisteredAgySync(cfg, stopping=stopping)
    try:
        # The kernel lock is released even on process death. Keep its stable
        # .scanner.slot-0 file; unlinking would allow concurrent instances.
        with _Registry(cfg).reading(create=True) as store:
            with artifact_io_slot(store.directory, 'scanner', 1):
                if args.once:
                    recovered = replay_registered(cfg, should_stop=stopping.is_set)
                    scanner.scan_once()
                    return 0 if recovered and scanner.last_error is None else 1
                while not stopping.is_set():
                    scanner.scan_once()
                    stopping.wait(args.interval)
                return 0
    except ArtifactSlotError as exc:
        return 0 if exc.code == 'transfer_concurrency_limit' else 1
    finally:
        scanner.close()
        for signum, handler in previous.items():
            signal.signal(signum, handler)


if __name__ == '__main__':
    raise SystemExit(main())
