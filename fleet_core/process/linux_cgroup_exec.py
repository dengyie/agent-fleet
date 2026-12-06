"""Inherited-FD trampoline for Linux cgroup membership."""
from __future__ import annotations

import ctypes
import os
import stat
import sys

_MAX_PID = (1 << 63) - 1
_MAX_ARG = 4096
_CGROUP2_MAGIC = 0x63677270


class CgroupExecError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _open_procs(fd: int, flags: int) -> int:
    try:
        descriptor = os.open("cgroup.procs", flags | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=fd)
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            os.close(descriptor)
            raise OSError("cgroup.procs is not regular")
        return descriptor
    except (OSError, ValueError) as exc:
        raise CgroupExecError("cgroup_procs_unavailable") from exc


def _read_members(fd: int) -> set[int]:
    descriptor = _open_procs(fd, os.O_RDONLY)
    try:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(descriptor, min(16 * 1024, 65537 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > 65536:
                raise CgroupExecError("cgroup_procs_too_large")
    except CgroupExecError:
        raise
    except (OSError, ValueError) as exc:
        raise CgroupExecError("cgroup_procs_unavailable") from exc
    finally:
        os.close(descriptor)
    try:
        values = b"".join(chunks).decode("ascii").split()
    except UnicodeDecodeError as exc:
        raise CgroupExecError("cgroup_procs_invalid") from exc
    members: set[int] = set()
    for value in values:
        if not value.isascii() or not value.isdecimal() or (len(value) > 1 and value[0] == "0"):
            raise CgroupExecError("cgroup_procs_invalid")
        pid_value = int(value)
        if not 1 <= pid_value <= _MAX_PID:
            raise CgroupExecError("cgroup_procs_invalid")
        members.add(pid_value)
    return members


def _validate_linux_fd(fd: int) -> None:
    if not (os.name == "posix" and sys.platform.startswith("linux")):
        raise CgroupExecError("cgroup_linux_required")
    class _Statfs(ctypes.Structure):
        _fields_ = [("f_type", ctypes.c_long), ("_padding", ctypes.c_byte * 256)]

    libc = ctypes.CDLL(None, use_errno=True)
    fstatfs = getattr(libc, "fstatfs", None)
    result = _Statfs()
    if fstatfs is None or fstatfs(fd, ctypes.byref(result)) != 0 or int(result.f_type) != _CGROUP2_MAGIC:
        raise CgroupExecError("cgroup_not_v2")


def claim_self(cgroup_fd: int, *, pid: int, expected_parent_pid: int) -> None:
    if (
        type(cgroup_fd) is not int or cgroup_fd < 0
        or type(pid) is not int or pid < 1 or pid > _MAX_PID
        or type(expected_parent_pid) is not int or expected_parent_pid < 1 or expected_parent_pid > _MAX_PID
        or pid != os.getpid()
    ):
        raise CgroupExecError("invalid_cgroup_claim")
    _validate_linux_fd(cgroup_fd)
    try:
        if not stat.S_ISDIR(os.fstat(cgroup_fd).st_mode):
            raise CgroupExecError("invalid_cgroup_claim")
        if os.getppid() != expected_parent_pid:
            raise CgroupExecError("cgroup_parent_changed")
        descriptor = _open_procs(cgroup_fd, os.O_WRONLY)
        try:
            payload = f"{pid}\n".encode("ascii")
            written = os.write(descriptor, payload)
            if written != len(payload):
                # cgroup.procs commands are atomic at the write boundary;
                # retrying a short write could apply a different PID command.
                raise OSError("short cgroup claim write")
        finally:
            os.close(descriptor)
        if os.getppid() != expected_parent_pid:
            raise CgroupExecError("cgroup_parent_changed")
        if pid not in _read_members(cgroup_fd):
            raise CgroupExecError("cgroup_claim_unconfirmed")
    except CgroupExecError:
        raise
    except (OSError, ValueError) as exc:
        raise CgroupExecError("cgroup_claim_failed") from exc


def _decimal(value: str) -> int:
    if type(value) is not str or not value or not value.isascii() or not value.isdecimal() or (len(value) > 1 and value[0] == "0"):
        raise ValueError
    result = int(value)
    if result < 0 or result > _MAX_PID:
        raise ValueError
    return result


def _write_ready(fd: int) -> None:
    try:
        if not stat.S_ISFIFO(os.fstat(fd).st_mode):
            raise CgroupExecError("invalid_cgroup_handshake")
        offset = 0
        while offset < 1:
            written = os.write(fd, b"1"[offset:])
            if written <= 0:
                raise OSError("short readiness write")
            offset += written
    except (OSError, ValueError) as exc:
        raise CgroupExecError("cgroup_handshake_failed") from exc


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) < 4 or len(arguments) > 260 or any(
        type(item) is not str or len(item.encode("utf-8")) > _MAX_ARG or "\x00" in item for item in arguments
    ) or sum(len(item.encode("utf-8")) for item in arguments) > 65536:
        return 126
    try:
        cgroup_fd = _decimal(arguments[0])
        parent_pid = _decimal(arguments[1])
        handshake_fd = _decimal(arguments[2])
        if cgroup_fd < 0 or parent_pid < 1 or handshake_fd < 0:
            return 126
    except ValueError:
        return 126
    command = arguments[3:]
    if not command or any(not item for item in command):
        return 126
    try:
        claim_self(cgroup_fd, pid=os.getpid(), expected_parent_pid=parent_pid)
        _write_ready(handshake_fd)
        os.close(handshake_fd)
        # The target command must never retain the cgroup authority.
        os.close(cgroup_fd)
        os.execvpe(command[0], command, os.environ)
    except (CgroupExecError, OSError, ValueError):
        try:
            os.close(cgroup_fd)
        except OSError:
            pass
        try:
            os.close(handshake_fd)
        except OSError:
            pass
        return 126
    return 126


__all__ = ["CgroupExecError", "claim_self", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
