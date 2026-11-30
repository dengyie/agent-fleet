"""Origin-scoped private Fleet CLI credentials; no provider or runner secrets."""
from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time

from tools.provider_accounts_cli import AccountCliError

_SECRET = re.compile(r'[A-Za-z0-9_-]{43}\Z')
MAX_ACCOUNTS = 16
MAX_BYTES = 32768


def public_user(value):
    """A scalar-only identity projection shared by login and status."""
    if not isinstance(value, dict) or value.get('role') not in ('admin', 'user'):
        raise ValueError('invalid_user')
    for key, size in (('id', 128), ('email', 254), ('name', 80)):
        field = value.get(key, '' if key == 'name' else None)
        if not isinstance(field, str) or len(field) > size or (key != 'name' and not field):
            raise ValueError('invalid_user')
    return {key: value.get(key, '') for key in ('id', 'email', 'name', 'role')}


def auth_root():
    return Path(os.environ.get('AGF_AUTH_DIR') or Path.home() / '.config' / 'agent-fleet' / 'cli-auth').absolute()


class AuthStore:
    def __init__(self, origin, root=None):
        self.origin = origin
        self.root = Path(root) if root is not None else auth_root()
        self.name = hashlib.sha256(origin.encode('utf-8')).hexdigest() + '.json'
        self.directory = None
        self._missing = False

    @contextmanager
    def reading(self, *, create=False):
        from fleet_core.artifact_receive import ArtifactReceiveError
        try:
            if os.name == 'nt':
                from tools.platform.artifact_windows import root_handle
                manager = root_handle(self.root, create_private=create)
            else:
                if create:
                    self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
                manager = self._posix_root()
            with ExitStack() as stack:
                try:
                    self.directory = stack.enter_context(manager)
                except (FileNotFoundError, ArtifactReceiveError) as exc:
                    # Windows wraps missing native path errors; only absence
                    # is an empty store. Unsafe paths and ACLs still fail.
                    missing = isinstance(exc, FileNotFoundError) or isinstance(exc.__cause__, FileNotFoundError)
                    if create or not missing:
                        raise
                    self._missing = True
                try:
                    yield self
                finally:
                    self.directory = None
                    self._missing = False
        except (OSError, ValueError, ArtifactReceiveError):
            raise AccountCliError('fleet_auth_store_unsafe') from None

    @contextmanager
    def locked(self):
        from tools.platform.artifact_lock import artifact_io_slot, ArtifactSlotError
        with self.reading(create=True):
            try:
                with artifact_io_slot(self.directory, self.name, 1):
                    yield self
            except ArtifactSlotError:
                raise AccountCliError('fleet_login_busy') from None

    @contextmanager
    def _posix_root(self):
        descriptor = os.open(self.root.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in self.root.parts[1:]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            info = os.fstat(descriptor)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise ValueError()
            yield descriptor
        finally:
            os.close(descriptor)

    def _open(self, name, *, write=False):
        if self.directory is None:
            raise AccountCliError('fleet_auth_store_unlocked')
        if os.name == 'nt':
            from tools.platform.artifact_windows import open_child
            descriptor = open_child(self.directory, name, writable=write, create=write, exclusive=write)
            try:
                _private_windows_file(descriptor)
                return descriptor
            except BaseException:
                os.close(descriptor)
                raise
        flags = os.O_NOFOLLOW | os.O_NONBLOCK
        flags |= os.O_WRONLY | os.O_CREAT | os.O_EXCL if write else os.O_RDONLY
        return os.open(name, flags, 0o600, dir_fd=self.directory)

    def read(self):
        if self._missing:
            return {'schema': 1, 'origin': self.origin}
        try:
            descriptor = self._open(self.name)
        except FileNotFoundError:
            return {'schema': 1, 'origin': self.origin}
        with os.fdopen(descriptor, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_BYTES:
                raise AccountCliError('fleet_auth_store_invalid')
            if os.name != 'nt' and (info.st_uid != os.getuid() or info.st_mode & 0o077):
                raise AccountCliError('fleet_auth_store_unsafe')
            raw = stream.read(MAX_BYTES + 1)
        try:
            value = json.loads(raw)
            self._validate(value)
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise AccountCliError('fleet_auth_store_invalid') from None
        return value

    def _validate(self, value):
        if (not isinstance(value, dict) or type(value.get('schema')) is not int
                or value['schema'] not in (1, 2) or value.get('origin') != self.origin
                or set(value) - {'schema', 'origin', 'token', 'pending', 'accounts'}):
            raise ValueError()
        for key in ('token', 'pending'):
            if key in value and (not isinstance(value[key], str) or not _SECRET.fullmatch(value[key])):
                raise ValueError()
        if value['schema'] == 1:
            if 'accounts' in value:
                raise ValueError()
            return
        entries = value.get('accounts')
        if not isinstance(entries, list) or len(entries) > MAX_ACCOUNTS:
            raise ValueError()
        ids, tokens = set(), set()
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {'token', 'user'}:
                raise ValueError()
            token = entry['token']
            if not isinstance(token, str) or not _SECRET.fullmatch(token) or token in tokens:
                raise ValueError()
            user = public_user(entry['user'])
            if entry['user'] != user or user['id'] in ids:
                raise ValueError()
            ids.add(user['id'])
            tokens.add(token)
        if value.get('token') and value['token'] not in tokens:
            raise ValueError()

    def write(self, value):
        self._validate(value)
        raw = json.dumps(value, sort_keys=True).encode('utf-8')
        if len(raw) > MAX_BYTES:
            raise AccountCliError('fleet_auth_store_invalid')
        stage = '.' + self.name + '.' + secrets.token_hex(8) + '.tmp'
        published = False
        created = False
        try:
            descriptor = self._open(stage, write=True)
            created = True
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            # Windows parent handles pin the directory against rename/reparse races;
            # files are created by open_child with an explicit private DACL.
            if os.name == 'nt':
                for attempt in range(6):
                    try:
                        os.replace(self.root / stage, self.root / self.name)
                        break
                    except OSError as exc:
                        if getattr(exc, 'winerror', None) not in {5, 32, 33} or attempt == 5:
                            raise
                        time.sleep(.02 * (attempt + 1))
            else:
                os.replace(stage, self.name, src_dir_fd=self.directory, dst_dir_fd=self.directory)
                os.fsync(self.directory)
            published = True
        finally:
            if created and not published:
                try:
                    if os.name == 'nt':
                        (self.root / stage).unlink()
                    else:
                        os.unlink(stage, dir_fd=self.directory)
                except OSError:
                    pass


def _private_windows_file(descriptor):
    """Artifacts permit readers; bearer credentials require a private read ACL."""
    import ctypes as C
    from tools.platform.artifact_windows import _native, _handle, HANDLE, _ACLSize
    native = _native()
    owner, acl, security = HANDLE(), HANDLE(), HANDLE()
    error = native.security.GetSecurityInfo(_handle(descriptor), 1, 5, C.byref(owner), None,
                                           C.byref(acl), None, C.byref(security))
    if error:
        raise OSError('private_acl_failed')
    try:
        if not acl.value:
            raise ValueError()
        trusted = {native.current_user(), 'S-1-5-18', 'S-1-5-32-544', 'S-1-3-4'}
        size = _ACLSize()
        native.checked(native.security.GetAclInformation(acl, C.byref(size), C.sizeof(size), 2))
        if size.AceCount > 256:
            raise ValueError()
        for index in range(size.AceCount):
            kind, flags, mask, sid = native._validate_ace(acl.value, index, trusted)
            if kind == 0 and not flags & 8 and mask and sid not in trusted:
                raise ValueError()
    finally:
        native.kernel.LocalFree(security)
