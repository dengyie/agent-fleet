"""Stable POSIX execution fences bound to one initialized journal inode."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


class JournalExecutionFenceError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class JournalExecutionIdentity:
    canonical_path: str
    parent_device: int
    parent_inode: int
    device: int
    inode: int

    def values(self) -> tuple[str, int, int, int, int]:
        return (self.canonical_path, self.parent_device, self.parent_inode,
                self.device, self.inode)


def _supported() -> bool:
    return (os.name == "posix" and (sys.platform.startswith("linux") or sys.platform == "darwin")
            and hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd)


def execution_fence_supported() -> bool:
    """Report whether this runtime exposes the required anchored POSIX APIs."""
    return _supported()


@contextmanager
def _directory_handle(path: Path) -> Iterator[int]:
    """Open a resolved directory without following swapped path components."""
    descriptor = None
    try:
        descriptor = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for component in path.parts[1:]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o022:
            raise JournalExecutionFenceError("journal_execution_identity_unavailable")
        yield descriptor
    except JournalExecutionFenceError:
        raise
    except OSError as exc:
        raise JournalExecutionFenceError("journal_execution_identity_unavailable") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def capture_journal_identity(path: Path) -> JournalExecutionIdentity:
    if not _supported():
        raise JournalExecutionFenceError("journal_execution_fence_unavailable")
    try:
        canonical = Path(path).expanduser().resolve(strict=True)
        if not canonical.is_absolute() or canonical.name in {"", ".", ".."}:
            raise ValueError("invalid journal path")
        with _directory_handle(canonical.parent) as directory:
            descriptor = os.open(canonical.name,
                                 os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                 dir_fd=directory)
            try:
                parent_info, file_info = os.fstat(directory), os.fstat(descriptor)
                if (not stat.S_ISREG(file_info.st_mode) or file_info.st_nlink != 1
                        or file_info.st_uid != os.getuid()
                        or stat.S_IMODE(file_info.st_mode) & 0o022):
                    raise JournalExecutionFenceError("journal_execution_identity_unavailable")
                return JournalExecutionIdentity(str(canonical), parent_info.st_dev,
                    parent_info.st_ino, file_info.st_dev, file_info.st_ino)
            finally:
                os.close(descriptor)
    except JournalExecutionFenceError:
        raise
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        raise JournalExecutionFenceError("journal_execution_identity_unavailable") from exc


def _identity_anchor_name(identity: JournalExecutionIdentity) -> str:
    path_digest = hashlib.sha256(identity.canonical_path.encode("utf-8")).hexdigest()
    return ".journal-identity-" + path_digest + ".json"


def _identity_anchor_bytes(identity: JournalExecutionIdentity) -> bytes:
    return json.dumps({"version": 1, "canonical_path": identity.canonical_path,
        "parent_device": identity.parent_device, "parent_inode": identity.parent_inode,
        "device": identity.device, "inode": identity.inode},
        sort_keys=True, separators=(",", ":")).encode("utf-8")


def bind_journal_identity_anchor(identity: JournalExecutionIdentity) -> bool:
    """Create an anchor once, returning true only to its exclusive creator."""
    if not _supported():
        raise JournalExecutionFenceError("journal_execution_fence_unavailable")
    payload = _identity_anchor_bytes(identity)
    path = Path(identity.canonical_path)
    with _directory_handle(path.parent) as directory:
        try:
            descriptor = os.open(_identity_anchor_name(identity),
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600, dir_fd=directory)
        except FileExistsError:
            # A prior bootstrap may have crashed after creating its anchor.
            # Even matching bytes do not authorize repairing that installation.
            return False
        try:
            if os.write(descriptor, payload) != len(payload):
                raise JournalExecutionFenceError("journal_execution_identity_unavailable")
            info = os.fstat(descriptor)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077):
                raise JournalExecutionFenceError("journal_execution_identity_unavailable")
            os.fsync(descriptor)
            os.fsync(directory)
        finally:
            os.close(descriptor)
        return True


def verify_journal_identity_anchor(identity: JournalExecutionIdentity) -> bool:
    if not _supported():
        return False
    path = Path(identity.canonical_path)
    expected = _identity_anchor_bytes(identity)
    try:
        with _directory_handle(path.parent) as directory:
            descriptor = os.open(_identity_anchor_name(identity),
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            try:
                info = os.fstat(descriptor)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or info.st_uid != os.getuid() or info.st_size != len(expected)
                        or stat.S_IMODE(info.st_mode) & 0o077):
                    return False
                return os.read(descriptor, len(expected) + 1) == expected
            finally:
                os.close(descriptor)
    except (OSError, JournalExecutionFenceError):
        return False


@contextmanager
def journal_execution_fence(path: Path, identity: JournalExecutionIdentity,
                            command_id: str) -> Iterator[None]:
    """Try the stable per-command kernel lock; callers must preserve unknown occupancy.

    Lock files intentionally remain in place. Unlinking one while held could
    allow a second caller to lock a replacement inode and enter concurrently.
    """
    if not _supported() or type(identity) is not JournalExecutionIdentity:
        raise JournalExecutionFenceError("journal_execution_fence_unavailable")
    if not isinstance(command_id, str) or not command_id:
        raise JournalExecutionFenceError("journal_execution_fence_unavailable")
    import fcntl

    try:
        canonical = Path(path).expanduser().resolve(strict=True)
        if str(canonical) != identity.canonical_path:
            raise JournalExecutionFenceError("journal_execution_identity_unavailable")
        if not verify_journal_identity_anchor(identity):
            raise JournalExecutionFenceError("journal_execution_identity_unavailable")
        with _directory_handle(canonical.parent) as directory:
            directory_info = os.fstat(directory)
            if (directory_info.st_dev, directory_info.st_ino) != (
                    identity.parent_device, identity.parent_inode):
                raise JournalExecutionFenceError("journal_execution_identity_unavailable")
            db_descriptor = os.open(canonical.name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            try:
                db_info = os.fstat(db_descriptor)
                if (not stat.S_ISREG(db_info.st_mode) or db_info.st_nlink != 1
                        or db_info.st_uid != os.getuid()
                        or stat.S_IMODE(db_info.st_mode) & 0o022
                        or (db_info.st_dev, db_info.st_ino) != (identity.device, identity.inode)):
                    raise JournalExecutionFenceError("journal_execution_identity_unavailable")
            finally:
                os.close(db_descriptor)

            namespace = hashlib.sha256(
                (identity.canonical_path + "\0" + str(identity.device) + ":" +
                 str(identity.inode) + "\0" + command_id).encode("utf-8")
            ).hexdigest()
            lock_name = ".journal-exec-" + namespace + ".lock"
            descriptor = os.open(lock_name,
                os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600, dir_fd=directory)
            try:
                lock_info = os.fstat(descriptor)
                if (not stat.S_ISREG(lock_info.st_mode) or lock_info.st_nlink != 1
                        or lock_info.st_uid != os.getuid()
                        or stat.S_IMODE(lock_info.st_mode) & 0o077):
                    raise JournalExecutionFenceError("journal_execution_fence_unavailable")
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise JournalExecutionFenceError("journal_execution_fence_busy") from exc
                yield
            finally:
                os.close(descriptor)
    except JournalExecutionFenceError:
        raise
    except OSError as exc:
        raise JournalExecutionFenceError("journal_execution_fence_unavailable") from exc


__all__ = [
    "JournalExecutionFenceError", "JournalExecutionIdentity", "bind_journal_identity_anchor",
    "capture_journal_identity", "execution_fence_supported", "journal_execution_fence",
    "verify_journal_identity_anchor",
]
