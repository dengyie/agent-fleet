"""FD-relative Linux cgroup v2 process-domain controller.

The controller owns one child cgroup under an administrator-delegated parent.
It deliberately does not provide namespace, seccomp, network, source-tree, or
disk isolation; those authorities belong to the node keeper that composes this
adapter.  Every control operation is relative to retained directory FDs.
"""
from __future__ import annotations

import ctypes
import hashlib
import math
import os
import re
import select
import stat
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

_MAX_READ = 64 * 1024
_MAX_NAME = 64
_MAX_LIMIT = (1 << 63) - 1
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")
_CGROUP2_MAGIC = 0x63677270


class CgroupControllerError(ValueError):
    """Malformed or unavailable cgroup controller input."""

    def __init__(self, code: str, *, retained_controller: LinuxCgroupController | None = None,
                 retained_authority: RetainedCgroupAuthority | None = None) -> None:
        self.code = code
        self.retained_controller = retained_controller
        self.retained_authority = retained_authority
        self.uncertain = retained_controller is not None or retained_authority is not None
        super().__init__(code)


class CgroupClosureUnconfirmed(RuntimeError):
    """The cgroup or one of its descendants may still exist."""

    uncertain = True

    def __init__(self, code: str = "cgroup_closure_unconfirmed") -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class LinuxCgroupLimits:
    memory_bytes: int
    process_count: int
    cpu_quota_us: int
    cpu_period_us: int

    def __post_init__(self) -> None:
        values = (self.memory_bytes, self.process_count, self.cpu_quota_us, self.cpu_period_us)
        if any(type(value) is not int or value < 1 or value > _MAX_LIMIT for value in values):
            raise CgroupControllerError("invalid_cgroup_limits")
        # cgroup v2 accepts periods in microseconds from 1 ms through 1 s and
        # quotas no larger than the period for this one-period adapter.
        if not 1_000 <= self.cpu_period_us <= 1_000_000 or self.cpu_quota_us > self.cpu_period_us:
            raise CgroupControllerError("invalid_cgroup_limits")


@dataclass(frozen=True, slots=True)
class CgroupClosureEvidence:
    scope_id: str
    parent_device: int
    parent_inode: int
    child_device: int
    child_inode: int
    events_digest: str
    processes_digest: str

    def __post_init__(self) -> None:
        if (
            type(self.scope_id) is not str
            or not _NAME.fullmatch(self.scope_id)
            or any(type(value) is not int or value < 0 for value in (
                self.parent_device, self.parent_inode, self.child_device, self.child_inode
            ))
            or any(type(digest) is not str or re.fullmatch(r"[0-9a-f]{64}", digest) is None
                   for digest in (self.events_digest, self.processes_digest))
        ):
            raise CgroupControllerError("invalid_cgroup_closure_evidence")


@dataclass(slots=True)
class RetainedCgroupAuthority:
    """Exact descriptors retained after child creation but before controller init.

    The object is the recovery authority for an initialization failure.  It
    can reacquire a typed controller using the same parent/name binding, or
    close only the duplicated descriptors when an administrator has reconciled
    the cgroup by another authority.  It never removes a cgroup by path.
    """

    parent_fd: int
    child_fd: int | None
    name: str
    parent_identity: tuple[int, int]
    child_identity: tuple[int, int] | None = None
    _consumed: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def recover_controller(
        self,
        limits: LinuxCgroupLimits,
        *,
        closure_timeout_s: float = 2.0,
    ) -> LinuxCgroupController:
        with self._lock:
            return self._recover_controller_locked(limits, closure_timeout_s=closure_timeout_s)

    def _recover_controller_locked(
        self,
        limits: LinuxCgroupLimits,
        *,
        closure_timeout_s: float,
    ) -> LinuxCgroupController:
        if self._consumed:
            raise CgroupClosureUnconfirmed("cgroup_authority_consumed")
        if self.child_identity is None:
            raise CgroupClosureUnconfirmed("cgroup_child_identity_unavailable")
        if type(limits) is not LinuxCgroupLimits:
            raise CgroupControllerError("invalid_cgroup_limits")
        limits.__post_init__()
        if type(closure_timeout_s) not in (int, float) or isinstance(closure_timeout_s, bool) \
                or not math.isfinite(closure_timeout_s) or closure_timeout_s <= 0 or closure_timeout_s > 30:
            raise CgroupControllerError("invalid_cgroup_timeout")
        try:
            parent_identity = _identity(self.parent_fd, code="invalid_cgroup_parent")
        except CgroupControllerError as exc:
            raise CgroupControllerError("cgroup_parent_recovery_failed", retained_authority=self) from exc
        if parent_identity != self.parent_identity:
            raise CgroupClosureUnconfirmed("cgroup_identity_changed")
        child_fd = self.child_fd
        if child_fd is None:
            try:
                child_fd = os.open(
                    self.name,
                    os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
                    dir_fd=self.parent_fd,
                )
            except OSError as exc:
                raise CgroupControllerError("cgroup_child_recovery_failed", retained_authority=self) from exc
            self.child_fd = child_fd
            try:
                os.set_inheritable(child_fd, False)
            except OSError as exc:
                raise CgroupControllerError("cgroup_child_recovery_failed", retained_authority=self) from exc
        try:
            child_identity = _identity(child_fd)
        except CgroupControllerError as exc:
            raise CgroupControllerError("cgroup_child_recovery_failed", retained_authority=self) from exc
        if self.child_identity is not None and child_identity != self.child_identity:
            raise CgroupClosureUnconfirmed("cgroup_identity_changed")
        try:
            if not _is_cgroup2(child_fd) or _read(child_fd, "cgroup.type").strip() != "domain":
                raise CgroupClosureUnconfirmed("cgroup_child_not_domain")
        except CgroupClosureUnconfirmed:
            raise
        except Exception as exc:
            raise CgroupControllerError("cgroup_child_recovery_failed", retained_authority=self) from exc
        self.child_identity = child_identity
        controller = LinuxCgroupController(
            self.parent_fd,
            child_fd,
            self.name,
            limits,
            closure_timeout_s=float(closure_timeout_s),
            parent_identity=self.parent_identity,
            child_identity=child_identity,
        )
        # Transfer descriptor ownership exactly once before validation. If
        # validation fails, the exception carries the controller, never both
        # the controller and this recovery authority.
        self._consumed = True
        controller._uncertain = False
        controller._execution_fenced = False
        try:
            controller._assert_identity()
            for control in ("cgroup.events", "cgroup.procs", "memory.max", "memory.swap.max", "pids.max", "cpu.max"):
                _read(child_fd, control)
            _probe_write(child_fd, "cgroup.kill")
            controller._write_limits()
        except Exception as exc:
            controller._uncertain = True
            controller._execution_fenced = True
            raise CgroupControllerError("cgroup_limits_unavailable", retained_controller=controller) from exc
        return controller

def _open_control(fd: int, name: str, flags: int) -> int:
    """Open one control relative to ``fd`` and require a regular node.

    cgroup v2 pseudo-files report as regular files.  Requiring that type also
    prevents a fixture FIFO or directory from causing an unbounded block or a
    surprising recursive operation.
    """
    try:
        descriptor = os.open(name, flags | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        st = os.fstat(descriptor)
        if not stat.S_ISREG(st.st_mode):
            os.close(descriptor)
            raise OSError("cgroup control is not a regular file")
        return descriptor
    except (OSError, ValueError) as exc:
        raise CgroupControllerError("cgroup_control_unavailable") from exc


def _read(fd: int, name: str, *, limit: int = _MAX_READ) -> str:
    descriptor = _open_control(fd, name, os.O_RDONLY)
    try:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(descriptor, min(16 * 1024, limit + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > limit:
                raise CgroupControllerError("cgroup_control_too_large")
    except CgroupControllerError:
        raise
    except (OSError, ValueError) as exc:
        raise CgroupControllerError("cgroup_control_unavailable") from exc
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass
    raw = b"".join(chunks)
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise CgroupControllerError("cgroup_control_invalid") from exc


def _write(fd: int, name: str, value: str) -> None:
    try:
        payload = value.encode("ascii")
    except UnicodeEncodeError as exc:
        raise CgroupControllerError("cgroup_control_write_failed") from exc
    if not payload or len(payload) > _MAX_READ:
        raise CgroupControllerError("cgroup_control_write_failed")
    descriptor = _open_control(fd, name, os.O_WRONLY)
    try:
        written = os.write(descriptor, payload)
        if written != len(payload):
            # cgroup v2 command files require one complete command in one
            # write; never retry a partial write with a second command.
            raise OSError("short cgroup control write")
    except (OSError, ValueError) as exc:
        raise CgroupControllerError("cgroup_control_write_failed") from exc
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _probe_write(fd: int, name: str) -> None:
    descriptor = _open_control(fd, name, os.O_WRONLY)
    try:
        return
    finally:
        os.close(descriptor)


def _identity(fd: int, *, code: str = "invalid_cgroup_identity") -> tuple[int, int]:
    try:
        st = os.fstat(fd)
    except (OSError, ValueError) as exc:
        raise CgroupControllerError(code) from exc
    if not stat.S_ISDIR(st.st_mode):
        raise CgroupControllerError(code)
    return st.st_dev, st.st_ino


def _is_cgroup2(fd: int) -> bool:
    class _Statfs(ctypes.Structure):
        # Linux statfs has a long f_type followed by flags and fsid.  The
        # trailing bytes are intentionally oversized for both 32/64-bit ABIs.
        _fields_ = [("f_type", ctypes.c_long), ("_padding", ctypes.c_byte * 256)]

    libc = ctypes.CDLL(None, use_errno=True)
    fstatfs = getattr(libc, "fstatfs", None)
    if fstatfs is None:
        raise CgroupControllerError("cgroup_fstatfs_unavailable")
    result = _Statfs()
    if fstatfs(fd, ctypes.byref(result)) != 0:
        raise CgroupControllerError("cgroup_fstatfs_unavailable")
    return int(result.f_type) == _CGROUP2_MAGIC


def _validate_linux_parent(fd: int) -> None:
    """Validate the real kernel boundary.

    Tests using regular temporary directories explicitly monkeypatch this
    private function.  There is no environment-variable production bypass.
    """
    if not (os.name == "posix" and sys.platform.startswith("linux")):
        raise CgroupControllerError("cgroup_linux_required")
    if not _is_cgroup2(fd):
        raise CgroupControllerError("cgroup_parent_not_cgroup2")
    if _read(fd, "cgroup.type").strip() != "domain":
        raise CgroupControllerError("cgroup_parent_not_domain")
    controllers = set(_read(fd, "cgroup.controllers").split())
    enabled = set(_read(fd, "cgroup.subtree_control").split())
    if not {"cpu", "memory", "pids"}.issubset(controllers & enabled):
        raise CgroupControllerError("cgroup_controllers_not_delegated")
    _probe_write(fd, "cgroup.kill")


def _populated(events: str) -> bool:
    populated: str | None = None
    for line in events.splitlines():
        if line.startswith("populated "):
            if populated is not None or line not in ("populated 0", "populated 1"):
                raise CgroupControllerError("cgroup_events_invalid")
            populated = line[-1]
    if populated is None:
        raise CgroupControllerError("cgroup_events_invalid")
    return populated == "1"


def _processes(value: str) -> tuple[int, ...]:
    fields = value.split()
    result: list[int] = []
    for token in fields:
        if not token.isascii() or not token.isdecimal() or (len(token) > 1 and token[0] == "0"):
            raise CgroupControllerError("cgroup_procs_invalid")
        pid = int(token)
        if pid < 1 or pid > _MAX_LIMIT:
            raise CgroupControllerError("cgroup_procs_invalid")
        result.append(pid)
    return tuple(result)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


class LinuxCgroupController:
    """One retained cgroup child under an administrator-delegated parent."""

    def __init__(
        self,
        parent_fd: int,
        child_fd: int,
        name: str,
        limits: LinuxCgroupLimits,
        *,
        closure_timeout_s: float,
        parent_identity: tuple[int, int],
        child_identity: tuple[int, int],
    ) -> None:
        self._parent_fd = parent_fd
        self._child_fd = child_fd
        self._name = name
        self._limits = limits
        self._timeout = closure_timeout_s
        self._parent_identity = parent_identity
        self._child_identity = child_identity
        self._scope_id = "cg-" + uuid.uuid4().hex
        self._uncertain = False
        self._closed = False
        self._evidence: CgroupClosureEvidence | None = None
        self._evidence_key: tuple[str, int, int, int, int, str, str] | None = None
        self._lock = threading.RLock()
        self._execution_fenced = False
        self._spawned: list[subprocess.Popen[bytes]] = []
        self._unclaimed_helpers: list[subprocess.Popen[bytes]] = []
        self._removed = False

    @classmethod
    def open(
        cls,
        parent_fd: int,
        *,
        name: str,
        limits: LinuxCgroupLimits,
        closure_timeout_s: float = 2.0,
    ) -> LinuxCgroupController:
        if type(parent_fd) is not int or parent_fd < 0:
            raise CgroupControllerError("invalid_cgroup_parent")
        if type(name) is not str or not _NAME.fullmatch(name) or len(name) > _MAX_NAME:
            raise CgroupControllerError("invalid_cgroup_name")
        if type(closure_timeout_s) not in (int, float) or isinstance(closure_timeout_s, bool) \
                or not math.isfinite(closure_timeout_s) or closure_timeout_s <= 0 or closure_timeout_s > 30:
            raise CgroupControllerError("invalid_cgroup_timeout")
        if type(limits) is not LinuxCgroupLimits:
            raise CgroupControllerError("invalid_cgroup_limits")
        # Dataclass construction validates values; rerun in case a caller
        # deliberately bypassed it with object.__setattr__.
        limits.__post_init__()

        parent: int | None = None
        child: int | None = None
        created = False
        child_identity: tuple[int, int] | None = None
        try:
            parent = os.dup(parent_fd)
            os.set_inheritable(parent, False)
            parent_identity = _identity(parent, code="invalid_cgroup_parent")
            _validate_linux_parent(parent)
            if _populated(_read(parent, "cgroup.events")) or _processes(_read(parent, "cgroup.procs")):
                raise CgroupControllerError("cgroup_parent_not_empty")
            # cgroup.kill is write-only.  Probe it without reading; all other
            # controls must be readable and regular.
            _probe_write(parent, "cgroup.kill")
            for control in ("cgroup.events", "cgroup.procs", "memory.max", "memory.swap.max", "pids.max", "cpu.max"):
                _read(parent, control)
            # A delegated parent is expected to be dedicated.  Existing child
            # directories would make name reuse and ownership ambiguous.
            try:
                for entry in os.listdir(parent):
                    try:
                        entry_stat = os.stat(entry, dir_fd=parent, follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(entry_stat.st_mode):
                        raise CgroupControllerError("cgroup_parent_not_empty")
            except TypeError:
                # Python implementations without fd-based listdir still have
                # all control operations protected by dir_fd and identity.
                pass
            os.mkdir(name, 0o700, dir_fd=parent)
            created = True
            try:
                child_stat = os.stat(name, dir_fd=parent, follow_symlinks=False)
            except OSError as exc:
                raise CgroupControllerError("cgroup_child_identity_unavailable") from exc
            if not stat.S_ISDIR(child_stat.st_mode):
                raise CgroupControllerError("cgroup_child_identity_unavailable")
            child_identity = (child_stat.st_dev, child_stat.st_ino)
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=parent)
            os.set_inheritable(child, False)
            if _identity(child) != child_identity:
                raise CgroupControllerError("cgroup_child_identity_changed")
            if not _is_cgroup2(child) or _read(child, "cgroup.type").strip() != "domain":
                controller = cls(
                    parent, child, name, limits,
                    closure_timeout_s=float(closure_timeout_s),
                    parent_identity=parent_identity,
                    child_identity=child_identity,
                )
                controller._uncertain = True
                raise CgroupControllerError("cgroup_child_not_domain", retained_controller=controller)
            controller = cls(
                parent, child, name, limits,
                closure_timeout_s=float(closure_timeout_s),
                parent_identity=parent_identity,
                child_identity=child_identity,
            )
            try:
                controller._assert_identity()
                for control in ("cgroup.events", "cgroup.procs", "memory.max", "memory.swap.max", "pids.max", "cpu.max"):
                    _read(child, control)
                _probe_write(child, "cgroup.kill")
                controller._write_limits()
            except Exception as exc:
                controller._uncertain = True
                raise CgroupControllerError("cgroup_limits_unavailable", retained_controller=controller) from exc
            return controller
        except CgroupControllerError as exc:
            # If a controller was created, its exception already retains it.
            # Before that point close duplicate descriptors; leave a created
            # child for an administrator to reconcile rather than silently
            # deleting the authority on an uncertain initialization failure.
            if exc.retained_controller is not None:
                # The controller owns these exact descriptors; callers must
                # retain it for stop/confirm/release reconciliation.
                raise
            if created:
                exc.retained_authority = RetainedCgroupAuthority(
                    parent_fd=parent if parent is not None else -1,
                    child_fd=child,
                    name=name,
                    parent_identity=parent_identity,
                    child_identity=child_identity,
                )
                exc.uncertain = True
                raise
            if child is not None:
                try:
                    os.close(child)
                except OSError:
                    pass
            if parent is not None:
                try:
                    os.close(parent)
                except OSError:
                    pass
            raise
        except (OSError, ValueError) as exc:
            if created:
                raise CgroupControllerError(
                    "cgroup_child_authority_unavailable",
                    retained_authority=RetainedCgroupAuthority(
                        parent_fd=parent if parent is not None else -1,
                        child_fd=child,
                        name=name,
                        parent_identity=parent_identity,
                        child_identity=child_identity,
                    ),
                ) from exc
            if child is not None:
                try:
                    os.close(child)
                except OSError:
                    pass
            if parent is not None:
                try:
                    os.close(parent)
                except OSError:
                    pass
            code = "cgroup_child_unavailable" if created else "cgroup_parent_unavailable"
            raise CgroupControllerError(code) from exc

    @property
    def scope_id(self) -> str:
        return self._scope_id

    @property
    def uncertain(self) -> bool:
        return self._uncertain

    @property
    def closed(self) -> bool:
        return self._closed

    def fileno(self) -> int:
        if self._closed:
            raise CgroupClosureUnconfirmed("cgroup_controller_closed")
        return self._child_fd

    def _assert_identity(self) -> None:
        if _identity(self._parent_fd) != self._parent_identity or _identity(self._child_fd) != self._child_identity:
            raise CgroupClosureUnconfirmed("cgroup_identity_changed")
        try:
            current = os.stat(self._name, dir_fd=self._parent_fd, follow_symlinks=False)
        except OSError as exc:
            raise CgroupClosureUnconfirmed("cgroup_identity_changed") from exc
        if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != self._child_identity:
            raise CgroupClosureUnconfirmed("cgroup_identity_changed")

    def _write_limits(self) -> None:
        self._assert_identity()
        values = {
            "memory.max": f"{self._limits.memory_bytes}\n",
            # cgroup v2 memory and swap are separate limits. Disable swap so
            # workload memory cannot escape the declared memory ceiling.
            "memory.swap.max": "0\n",
            "pids.max": f"{self._limits.process_count}\n",
            "cpu.max": f"{self._limits.cpu_quota_us} {self._limits.cpu_period_us}\n",
        }
        for control, expected in values.items():
            _write(self._child_fd, control, expected)
            actual = " ".join(_read(self._child_fd, control).split())
            if actual != " ".join(expected.split()):
                raise CgroupControllerError("cgroup_limit_readback_failed")

    def spawn(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        pass_fds: tuple[int, ...] = (),
    ) -> subprocess.Popen[bytes]:
        with self._lock:
            if (
                self._uncertain or self._execution_fenced or self._closed
                or type(argv) not in (list, tuple) or not argv or len(argv) > 256
                or any(type(arg) is not str or not arg or len(arg.encode("utf-8")) > 4096 or "\x00" in arg
                       for arg in argv)
                or sum(len(arg.encode("utf-8")) for arg in argv) > 65536
                or not (type(cwd) is str or isinstance(cwd, Path))
                # The retained sandbox permits at most 128 exact runtime
                # objects plus control, source, scratch and the exact null device.
                or type(pass_fds) is not tuple or len(pass_fds) > 132
                or any(type(fd) is not int or fd < 0 or fd > (1 << 20) for fd in pass_fds)
                or len(set(pass_fds)) != len(pass_fds)
                or (env is not None and (not isinstance(env, Mapping) or any(
                    type(key) is not str or type(value) is not str or "\x00" in key or "\x00" in value
                    for key, value in env.items())))
            ):
                raise CgroupClosureUnconfirmed("cgroup_controller_unavailable")
            try:
                modes = [os.fstat(fd).st_mode for fd in pass_fds]
                if ({self._parent_fd, self._child_fd}.intersection(pass_fds)
                        or any(not any(check(mode) for check in
                            (stat.S_ISREG, stat.S_ISCHR, stat.S_ISDIR, stat.S_ISSOCK)) for mode in modes)):
                    raise OSError("invalid inherited descriptor")
            except OSError as exc:
                raise CgroupClosureUnconfirmed("cgroup_pass_fd_invalid") from exc
            self._assert_identity()
            helper = Path(__file__).with_name("linux_cgroup_exec.py")
            read_fd, write_fd = os.pipe()
            os.set_inheritable(read_fd, False)
            os.set_inheritable(write_fd, False)
            try:
                process = subprocess.Popen(
                    [sys.executable, "-I", str(helper), str(self._child_fd), str(os.getpid()), str(write_fd), *argv],
                    cwd=cwd,
                    env=dict(env) if env is not None else None,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    close_fds=True,
                    pass_fds=(self._child_fd, write_fd, *pass_fds),
                    start_new_session=True,
                )
            except Exception:
                os.close(read_fd)
                os.close(write_fd)
                raise
            os.close(write_fd)
            self._spawned.append(process)
            try:
                # A byte is sent only after the trampoline moved and verified
                # itself, before exec. This closes the spawn-vs-stop gap where
                # populated=0 could be observed before a late cgroup.procs write.
                readable, _, _ = select.select([read_fd], [], [], self._timeout)
                ready = os.read(read_fd, 1) if readable else b""
            except (OSError, ValueError):
                self._uncertain = True
                self._execution_fenced = True
                ready = b""
            finally:
                os.close(read_fd)
            if ready != b"1":
                self._uncertain = True
                self._execution_fenced = True
                self._unclaimed_helpers.append(process)
                # No readiness byte means this process has not handed control
                # to the user executable. Reap the trampoline before returning
                # so it cannot attach after a concurrent empty-cgroup check.
                try:
                    process.kill()
                    process.wait(timeout=self._timeout)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                raise CgroupClosureUnconfirmed("cgroup_claim_unconfirmed")
            return process

    def stop(self) -> None:
        with self._lock:
            if self._closed:
                return
            # Fence first. A later spawn is rejected even when stop needs
            # reconciliation after a timeout or a transient control failure.
            self._execution_fenced = True
            try:
                self._stop_unclaimed_helpers()
                self._assert_identity()
                _write(self._child_fd, "cgroup.kill", "1\n")
                deadline = time.monotonic() + self._timeout
                while _populated(_read(self._child_fd, "cgroup.events")):
                    if time.monotonic() >= deadline:
                        raise CgroupClosureUnconfirmed("cgroup_process_stop_unconfirmed")
                    time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))
                self._reap_spawned()
            except CgroupClosureUnconfirmed:
                self._uncertain = True
                raise
            except Exception as exc:
                self._uncertain = True
                raise CgroupClosureUnconfirmed() from exc

    def _reap_spawned(self) -> None:
        pending: list[subprocess.Popen[bytes]] = []
        for process in self._spawned:
            if process.poll() is None:
                try:
                    process.wait(timeout=min(1.0, self._timeout))
                except subprocess.TimeoutExpired:
                    pending.append(process)
        self._spawned = pending
        if pending:
            raise CgroupClosureUnconfirmed("cgroup_child_process_not_reaped")

    def _stop_unclaimed_helpers(self) -> None:
        pending: list[subprocess.Popen[bytes]] = []
        for process in self._unclaimed_helpers:
            try:
                # Repeat kill+wait on every reconciliation attempt. A helper
                # without a readiness handshake cannot be assumed unable to
                # claim the cgroup later.
                process.kill()
            except OSError:
                pass
            try:
                process.wait(timeout=min(1.0, self._timeout))
            except subprocess.TimeoutExpired:
                pending.append(process)
            except OSError:
                pending.append(process)
        self._unclaimed_helpers = pending
        if pending:
            raise CgroupClosureUnconfirmed("cgroup_unclaimed_helper_not_reaped")

    def confirm_closed(self) -> CgroupClosureEvidence:
        with self._lock:
            if self._closed:
                self._assert_evidence_integrity()
                if self._evidence is None:
                    raise CgroupClosureUnconfirmed()
                return self._evidence
            self._execution_fenced = True
            try:
                self._stop_unclaimed_helpers()
                self._assert_identity()
                events = _read(self._child_fd, "cgroup.events")
                processes = _read(self._child_fd, "cgroup.procs")
                if _populated(events) or _processes(processes):
                    raise CgroupClosureUnconfirmed("cgroup_processes_remain")
                evidence = CgroupClosureEvidence(
                    self._scope_id,
                    *self._parent_identity,
                    *self._child_identity,
                    _digest(events),
                    _digest(processes),
                )
                self._evidence = evidence
                self._evidence_key = self._evidence_tuple(evidence)
                self._uncertain = False
                return evidence
            except CgroupClosureUnconfirmed:
                self._uncertain = True
                raise
            except Exception as exc:
                self._uncertain = True
                raise CgroupClosureUnconfirmed() from exc

    @staticmethod
    def _evidence_tuple(evidence: CgroupClosureEvidence) -> tuple[str, int, int, int, int, str, str]:
        return (
            evidence.scope_id, evidence.parent_device, evidence.parent_inode,
            evidence.child_device, evidence.child_inode, evidence.events_digest,
            evidence.processes_digest,
        )

    def _assert_evidence_integrity(self) -> None:
        if self._evidence is None or self._evidence_key != self._evidence_tuple(self._evidence):
            self._uncertain = True
            raise CgroupClosureUnconfirmed("cgroup_closure_evidence_changed")

    def release(self) -> None:
        with self._lock:
            if self._closed:
                self._assert_evidence_integrity()
                return
            if self._evidence is None:
                self._uncertain = True
                raise CgroupClosureUnconfirmed("cgroup_closure_evidence_required")
            self._assert_evidence_integrity()
            try:
                if not self._removed:
                    self._assert_identity()
                    # Closure evidence is historical; independently reread
                    # both files immediately before removal.
                    events = _read(self._child_fd, "cgroup.events")
                    processes = _read(self._child_fd, "cgroup.procs")
                    if _populated(events) or _processes(processes):
                        raise CgroupClosureUnconfirmed("cgroup_processes_remain")
                    current = os.stat(self._name, dir_fd=self._parent_fd, follow_symlinks=False)
                    if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != self._child_identity:
                        raise CgroupClosureUnconfirmed("cgroup_identity_changed")
                    os.rmdir(self._name, dir_fd=self._parent_fd)
                    self._removed = True
                if self._child_fd >= 0:
                    os.close(self._child_fd)
                    self._child_fd = -1
                if self._parent_fd >= 0:
                    os.close(self._parent_fd)
                    self._parent_fd = -1
                self._closed = True
                self._uncertain = False
            except CgroupClosureUnconfirmed:
                self._uncertain = True
                raise
            except Exception as exc:
                self._uncertain = True
                raise CgroupClosureUnconfirmed() from exc

    def close(self) -> CgroupClosureEvidence:
        with self._lock:
            if self._closed:
                self._assert_evidence_integrity()
                if self._evidence is None:
                    raise CgroupClosureUnconfirmed()
                return self._evidence
            if self._evidence is None:
                self.stop()
                self.confirm_closed()
            self.release()
            assert self._evidence is not None
            return self._evidence


__all__ = [
    "CgroupClosureEvidence",
    "CgroupClosureUnconfirmed",
    "CgroupControllerError",
    "LinuxCgroupController",
    "LinuxCgroupLimits",
    "RetainedCgroupAuthority",
]
