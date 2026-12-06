"""Best-effort local Google email proof from native authentication logs.

The public Hub directory has labels, not Google identities. Never infer email
from a label, scrape arbitrary logs, open credential files, or use another
node/user/profile. Default CLI evidence is historical and separate from profiles.
Missing proof is unknown, not a reason to start OAuth.
"""
from __future__ import annotations

import codecs
import hashlib
import itertools
import json
import math
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path

from fleet_core.provider_accounts import account_id

_EMAIL = r'[A-Za-z0-9_.+-]{1,64}@[A-Za-z0-9.-]{1,189}\.[A-Za-z]{2,24}'
_SUCCESS = re.compile(r'\bconsumerOAuth: authenticated successfully as\s+(' + _EMAIL + r')(?=\s|$)')
_DEFAULT_SUCCESS = re.compile(
    r'^I\d{4} \d{2}:\d{2}:\d{2}\.\d+\s+\d+ server_oauth\.go:\d+\] '
    r'OAuth: authenticated successfully as (' + _EMAIL + r')\s*$', re.MULTILINE)
_LOG_CHUNK_SIZE = 64 * 1024
_LOG_OVERLAP = 4096


@contextmanager
def _open_bounded(path, limit, *, private=False):
    """Only bounded, regular, owned files; never follow the final symlink."""
    if path.is_symlink():
        raise ValueError()
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
    try:
        with os.fdopen(fd, 'rb') as stream:
            fd = None
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_size > limit
                    or os.name != 'nt' and (info.st_uid != os.getuid() or private and info.st_mode & 0o077)):
                raise ValueError()
            yield stream, info
    finally:
        if fd is not None:
            os.close(fd)


def _read(path, limit, *, private=False):
    with _open_bounded(path, limit, private=private) as (stream, info):
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError()
    return raw, info


def _scan_emails(path, limit, pattern, *, with_info=False):
    """Scan a bounded UTF-8 log without allocating the whole file."""
    decoder = codecs.getincrementaldecoder('utf-8')('strict')
    emails = set()
    tail = ''
    total = 0

    def finish():
        return (emails, info) if with_info else emails

    def collect(window, complete):
        for match in pattern.finditer(window):
            # A `$` at a chunk boundary is provisional: the next byte may
            # invalidate the marker. Keep that suffix in the overlap and let
            # the next chunk (or EOF) decide.
            if not complete and match.end() == len(window):
                continue
            emails.add(match.group(1))

    with _open_bounded(path, limit) as (stream, info):
        while total < limit:
            size = min(_LOG_CHUNK_SIZE, limit - total)
            chunk = stream.read(size)
            if len(chunk) > size:
                raise ValueError()
            if not chunk:
                break
            total += len(chunk)
            text = decoder.decode(chunk, final=False)
            if text:
                window = tail + text
                collect(window, complete=False)
                if len(emails) > 1:
                    return finish()
                tail = window[-_LOG_OVERLAP:]
        if total == limit:
            extra = stream.read(1)
            if len(extra) > 1:
                raise ValueError()
            if extra:
                raise ValueError()
        text = decoder.decode(b'', final=True)
        collect(tail + text, complete=True)
    return finish()


def _json(path):
    raw, _ = _read(path, 16384, private=True)
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError()
    return value


def native_default(root):
    """Read one known CLI log, never tokens or arbitrary conversation logs.

    This is only the last identity recorded in the default CLI namespace. It
    does not prove the current keyring, a running runner's environment or auth.
    """
    try:
        directory = root / 'antigravity-cli'
        log_directory = directory / 'log'
        for path in (root, directory):
            if path.is_symlink() or not path.is_dir():
                return None
            if os.name != 'nt' and path.stat().st_uid != os.getuid():
                return None
        link = directory / 'cli.log'
        link_before = link.lstat()
        target_name, target = None, link
        if stat.S_ISLNK(link_before.st_mode):
            if (log_directory.is_symlink() or not log_directory.is_dir()
                    or os.name != 'nt' and log_directory.stat().st_uid != os.getuid()):
                return None
            target_name = os.readlink(link)
            target_parts = Path(target_name).parts
            if (len(target_parts) != 2 or target_parts[0] != 'log'
                    or re.fullmatch(r'cli-\d{8}_\d{6}\.log', target_parts[1]) is None):
                return None
            target = log_directory / target_parts[1]
        emails, info = _scan_emails(target, 1 << 20, _DEFAULT_SUCCESS, with_info=True)
        if len(emails) != 1:
            return None
        # Refuse a replaced/rewritten log during the read, without caching it.
        link_after = link.lstat()
        current_target_name = os.readlink(link) if stat.S_ISLNK(link_after.st_mode) else None
        current = target.stat()
        if (target_name != current_target_name or link_before.st_ino != link_after.st_ino
                or (info.st_ino, info.st_size, info.st_mtime_ns)
                != (current.st_ino, current.st_size, current.st_mtime_ns)):
            return None
        return {'email': emails.pop(), 'source': 'native_login_log', 'state': 'last_authenticated'}
    except (OSError, ValueError, TypeError):
        return None


def _native_profile_paths(root, identifier):
    """Return the exact private native profile paths for one Fleet account.

    Ordinary AGY is launched with a private HOME under the account directory.
    Keep this resolver deliberately separate from the ACP profile resolver:
    reading ACP logs must never make a native profile look initialized, and a
    caller cannot substitute an arbitrary path for an account id.
    """
    identifier = account_id(identifier)
    root = Path(root)
    if not root.is_absolute():
        raise ValueError()
    directory = root / hashlib.sha256(identifier.encode('ascii')).hexdigest()
    profile = directory / 'profile'
    native_home = profile / 'native-home'
    gemini = native_home / '.gemini'
    return directory, profile, native_home, gemini, gemini / 'antigravity-cli'


def _native_profile(root, row, owner_id):
    """Read historical native identity and state, without auth/token access.

    ``last_authenticated`` means only that a unique success line was found in
    the account's native CLI log.  It does not claim a usable current session;
    the launcher still owns authentication and may require an interactive
    login flow. Owner/state checks prevent another local account
    or an old owner from lending its native identity to this row.
    """
    identifier = account_id(row.get('account_id'))
    directory, profile, native_home, gemini, native_cli = _native_profile_paths(root, identifier)
    root = Path(root)
    directory_identities = {}

    def check_directory(path, *, private=False):
        info = path.lstat()
        if (not stat.S_ISDIR(info.st_mode)
                or getattr(info, 'st_file_attributes', 0) & 0x400
                or os.name != 'nt' and (info.st_uid != os.getuid()
                                        or private and info.st_mode & 0o077)):
            raise ValueError()
        directory_identities[path] = (info.st_dev, info.st_ino)

    for path in (root, directory):
        check_directory(path, private=True)
    state = _json(directory / 'state.json')
    owner = hashlib.sha256(owner_id.encode('utf-8')).hexdigest()
    if (type(state.get('schema')) is not int or state['schema'] != 1
            or type(state.get('generation')) is not int or state['generation'] < 1
            or type(state.get('revision')) is not int or state['revision'] < 1
            or state.get('account_id') != identifier
            or state.get('owner_digest') != owner):
        raise ValueError()
    result = {'native_profile_state': 'uninitialized'}
    # A missing profile or private HOME is a valid, owner-bound first-use
    # state. The private outer directories protect vendor-created inner dirs,
    # which may use ordinary 0755 modes. Never create any while displaying.
    for path in (profile, native_home, gemini, native_cli):
        try:
            check_directory(path, private=path in (profile, native_home))
        except FileNotFoundError:
            break
    else:
        value = native_default(gemini)
        result = ({'native_google_identity': value,
                   'native_profile_state': 'last_authenticated'} if value else
                  {'native_profile_state': 'identity_unconfirmed'})
    # Owner and directory identity are read again after log IO. A rename or
    # concurrent account update cannot lend its predecessor's email to a row.
    if _json(directory / 'state.json') != state:
        raise ValueError()
    for path, previous in tuple(directory_identities.items()):
        check_directory(path, private=path in (root, directory, profile, native_home))
        if directory_identities[path] != previous:
            raise ValueError()
    return result


def native_profile_state(root, row, owner_id):
    """Return the native profile observation state for one owned account.

    The result is deliberately a small display state, never an authorization
    decision: ``last_authenticated`` only describes the last matching local
    log line and does not mean AGY can make a request without interactive auth.
    Invalid or unavailable local state is reported as ``identity_unconfirmed``
    to callers that already know the account/profile exists.
    """
    try:
        return _native_profile(root, row, owner_id)['native_profile_state']
    except (OSError, ValueError, TypeError, RecursionError):
        return 'identity_unconfirmed'


def native_google_identity(root, row, owner_id):
    """Return only the historical native Google identity, if uniquely proven."""
    try:
        return _native_profile(root, row, owner_id).get('native_google_identity')
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def _local_root(config_path, origin, machine):
    import yaml

    from tools.agf import DEFAULT_CONFIG_PATH
    raw, _ = _read((config_path or DEFAULT_CONFIG_PATH).expanduser(), 65536)
    try:
        cfg = yaml.safe_load(raw)
    except yaml.YAMLError:
        raise ValueError() from None
    if (not isinstance(cfg, dict) or cfg.get('machine') != machine
            or not isinstance(cfg.get('hub'), str) or cfg['hub'].rstrip('/') != origin):
        raise ValueError()
    supervisor = cfg.get('supervisor')
    if not isinstance(supervisor, dict) or supervisor.get('enabled') is not True:
        raise ValueError()
    directory = supervisor.get('manifest_dir')
    if not isinstance(directory, str) or not directory:
        raise ValueError()
    root = Path(directory).expanduser() / 'provider-accounts'
    if not root.is_absolute() or root.is_symlink():
        raise ValueError()
    return root


def _identity(root, row, owner_id):
    identifier = account_id(row.get('account_id'))
    directory = root / hashlib.sha256(identifier.encode('ascii')).hexdigest()
    logs = directory / 'profile' / 'antigravity-acp' / 'log'
    for path in (root, directory, directory / 'profile', logs.parent, logs):
        if path.is_symlink() or not path.is_dir():
            raise ValueError()
        info = path.stat()
        if os.name != 'nt' and (info.st_uid != os.getuid() or path in (root, directory) and info.st_mode & 0o077):
            raise ValueError()
    state, operation = _json(directory / 'state.json'), _json(directory / 'operation.json')
    owner = hashlib.sha256(owner_id.encode('utf-8')).hexdigest()
    revision = row.get('revision')
    if (type(revision) is not int or revision < 1 or state.get('schema') != 1
            or state.get('account_id') != identifier or operation.get('account_id') != identifier
            or state.get('owner_digest') != owner or operation.get('owner_digest') != owner
            or state.get('revision') != revision or state.get('last_revision') != revision
            or operation.get('revision') != revision or state.get('logged_in') is not True
            or row.get('state') != 'ready' or state.get('state') != 'ready'
            or operation.get('operation') not in {'login', 'submit_login'}
            or state.get('last_operation') != operation['operation']
            or not row.get('login_command_id')
            or row['login_command_id'] != operation.get('login_command_id', operation.get('command_id'))):
        raise ValueError()
    pid, expires = operation.get('pid'), operation.get('expires_at')
    if (type(pid) is not int or pid <= 0 or type(expires) not in (int, float)
            or not math.isfinite(expires) or expires <= 300):
        raise ValueError()
    # The persisted signed flow supplies PID/deadline. Match its login log,
    # never "the latest" file or a process from a different account/generation.
    emails = set()
    paths = list(itertools.islice(logs.glob(f'acp-login-*-{pid}.log'), 17))
    if len(paths) > 16:
        raise ValueError()
    for path in paths:
        if not re.fullmatch(r'acp-login-\d{8}_\d{6}-' + str(pid) + r'\.log', path.name):
            continue
        found, info = _scan_emails(path, 1 << 20, _SUCCESS, with_info=True)
        if not expires - 300 <= info.st_mtime <= expires:
            continue
        emails.update(found)
        if len(emails) > 1:
            raise ValueError()
    if len(emails) != 1:
        raise ValueError()
    # Re-read after IO so a concurrent login/logout cannot lend its predecessor's
    # identity to the new revision. This command never writes a cache or state.
    if _json(directory / 'state.json') != state or _json(directory / 'operation.json') != operation:
        raise ValueError()
    return {'email': emails.pop(), 'source': 'native_login_log', 'state': 'last_authenticated'}


def enrich(rows, *, config_path, origin, machine, owner_id):
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError()
    result = [{key: value for key, value in row.items() if key not in {
        'google_identity', 'native_google_identity', 'native_profile_state',
        'execution_state'}} for row in rows]
    try:
        root = _local_root(config_path, origin, machine)
    except (OSError, ValueError, TypeError, RecursionError):
        return result
    busy = _busy_accounts(root.parent, machine)
    for row in result:
        if busy is not None and row.get('machine') == machine:
            row['execution_state'] = 'busy' if row.get('account_id') in busy else 'idle'
        if row.get('machine') != machine:
            continue
        # Native profile state is independent of the ACP account lifecycle.
        # It is intentionally best-effort and never turns into a login grant.
        try:
            native = _native_profile(root, row, owner_id)
            row.update(native)
        except (OSError, ValueError, TypeError, RecursionError):
            pass
        if row.get('state') != 'ready':
            continue
        try:
            row['google_identity'] = _identity(root, row, owner_id)
        except (OSError, ValueError, TypeError, RecursionError):
            continue
    return result


def _busy_accounts(root: Path, machine: str) -> set[str] | None:
    """Conservative reservation snapshot; never reconciles locks or launches."""
    from tools.supervisor.execution_capacity import CapacityError, ExecutionCapacity
    try:
        raw, _ = _read(root / 'execution-capacity' / 'capacity.json', 16384, private=True)
        value = json.loads(raw)
        ExecutionCapacity._validate(value)
        if any(row['key']['machine'] != machine for row in value['slots'].values()):
            return None
        return {row['key']['account_id'] for row in value['slots'].values() if row['key']['account_id']}
    except (OSError, ValueError, TypeError, KeyError, RecursionError, CapacityError):
        return None
