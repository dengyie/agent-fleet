"""Shared descriptor-pinned private JSON publication for local CLI state."""
from contextlib import contextmanager, ExitStack
import errno
import json
import os
from pathlib import Path
import secrets
import stat
import time

from tools.provider_accounts_cli import AccountCliError


class PrivateJsonStore:
    def __init__(self, root, name, *, max_bytes, error_prefix, busy_code):
        self.root, self.name = Path(root).absolute(), name
        self.max_bytes, self.error_prefix, self.busy_code = max_bytes, error_prefix, busy_code
        self.directory = None
        self._missing = False

    def empty(self):
        raise NotImplementedError('store_schema_required')

    def _validate(self, value):
        raise NotImplementedError('store_schema_required')

    @contextmanager
    def reading(self, *, create=False):
        from fleet_core.artifact_receive import ArtifactReceiveError
        try:
            if os.name == 'nt':
                from tools.platform.artifact_windows import root_handle
                manager = root_handle(self.root, create_private=create)
            else:
                manager = self._posix_root(create=create)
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
            raise AccountCliError(self.error_prefix + '_unsafe') from None

    @contextmanager
    def locked(self):
        from tools.platform.artifact_lock import artifact_io_slot, ArtifactSlotError
        with self.reading(create=True):
            try:
                with artifact_io_slot(self.directory, self.name, 1):
                    yield self
            except ArtifactSlotError:
                raise AccountCliError(self.busy_code) from None

    @contextmanager
    def _posix_root(self, *, create=False):
        descriptor = os.open(self.root.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in self.root.parts[1:]:
                try:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=descriptor)
                    except OSError as exc:
                        if exc.errno != errno.EEXIST:
                            raise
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
            raise AccountCliError(self.error_prefix + '_unlocked')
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
            return self.empty()
        try:
            descriptor = self._open(self.name)
        except FileNotFoundError:
            return self.empty()
        with os.fdopen(descriptor, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > self.max_bytes:
                raise AccountCliError(self.error_prefix + '_invalid')
            if os.name != 'nt' and (info.st_uid != os.getuid() or info.st_mode & 0o077):
                raise AccountCliError(self.error_prefix + '_unsafe')
            raw = stream.read(self.max_bytes + 1)
        try:
            value = json.loads(raw)
            if len(raw) > self.max_bytes:
                raise ValueError()
            self._validate(value)
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise AccountCliError(self.error_prefix + '_invalid') from None
        return value

    def write(self, value):
        self._validate(value)
        raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        if len(raw) > self.max_bytes:
            raise AccountCliError(self.error_prefix + '_invalid')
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
