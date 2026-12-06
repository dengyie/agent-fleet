"""Retained, fixed-recipe Linux sandbox; qualification stays external.

The helper creates the namespace. This original controller independently
checks procfs, namespace, mount, network and cgroup facts before executing,
then keeps every resource authority until closure has been established.
"""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
import select
import socket
import stat
import struct
import subprocess
import sys
import threading
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fleet_core.process import linux_sandbox_keeper as keeper
from fleet_core.process.linux_cgroup_controller import (
    CgroupControllerError,
    LinuxCgroupController,
    LinuxCgroupLimits,
)
from fleet_core.process.linux_sandbox_keeper import (
    ExpectedMount,
    KeeperMountManifest,
    RetainedKeeperProcObserver,
)
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestResourceLimits

_RECIPE = "coding-delivery-tests@1"
_FIXED_ARGV = (sys.executable, "-m", "pytest", "-q", "--junitxml=.fleet-workflow-results.xml")
_MAX_OUTPUT = 8 * 1024
_MAX_JUNIT = 32 * 1024
_MAX_PACKET = 64 * 1024
_MAX_SOURCE_BYTES = 512 * 1024 * 1024
_MAX_TREE_ENTRIES = 100_000
_TMPFS_MAGIC = 0x01021994
_CREDENTIALS = struct.Struct("3i")


class SandboxControllerError(RuntimeError):
    """A bounded failure that keeps the exact cleanup authority when uncertain."""

    def __init__(self, code: str, *, retained_controller: LinuxSandboxController | None = None,
                 retained_authority: object | None = None):
        self.code = code
        self.retained_controller = retained_controller
        self.retained_authority = retained_authority
        self.uncertain = retained_controller is not None or retained_authority is not None
        super().__init__(code)


def _fail(code: str) -> None:
    raise SandboxControllerError(code)


def _canonical(value: object) -> bytes:
    try:
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                         allow_nan=False).encode("ascii")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise SandboxControllerError("sandbox_protocol_invalid") from exc
    if len(raw) > _MAX_PACKET:
        _fail("sandbox_protocol_too_large")
    return raw


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _fd_identity(descriptor: int) -> tuple[int, int, int, int]:
    value = os.fstat(descriptor)
    return value.st_dev, value.st_ino, stat.S_IFMT(value.st_mode), value.st_mode & 0o7777


def _read_file_at(directory_fd: int, name: str, limit: int = 64 * 1024) -> bytes:
    descriptor = os.open(name, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=directory_fd)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            _fail("sandbox_file_type_invalid")
        chunks = bytearray()
        while len(chunks) <= limit:
            part = os.read(descriptor, min(16 * 1024, limit + 1 - len(chunks)))
            if not part:
                return bytes(chunks)
            chunks.extend(part)
        _fail("sandbox_file_limit")
    finally:
        os.close(descriptor)


def _tree_digest(root_fd: int, *, content: bool, sandbox_root: str = "/fleet/source",
                 allowed_roots: tuple[str, ...] = ("/fleet/source",)) -> tuple[str, int]:
    """Hash a bounded tree without following links or trusting path reopens."""
    digest = hashlib.sha256()
    total = 0
    entries = 0

    def walk(directory_fd: int, prefix: bytes) -> None:
        nonlocal total, entries
        with os.scandir(directory_fd) as iterator:
            names = sorted((entry.name for entry in iterator), key=os.fsencode)
        for name in names:
            raw_name = os.fsencode(name)
            if not raw_name or b"\x00" in raw_name or b"/" in raw_name:
                _fail("sandbox_source_entry_invalid")
            path = prefix + b"/" + raw_name
            info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            entries += 1
            if entries > _MAX_TREE_ENTRIES:
                _fail("sandbox_tree_entry_limit")
            digest.update(b"D\x00" + path + b"\x00" if stat.S_ISDIR(info.st_mode) else b"F\x00" + path + b"\x00")
            digest.update(f"{info.st_dev}:{info.st_ino}:{info.st_mode}:{info.st_nlink}:{info.st_size}".encode())
            if stat.S_ISDIR(info.st_mode):
                child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
                                   dir_fd=directory_fd)
                try:
                    current = os.fstat(child_fd)
                    if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                        _fail("sandbox_source_changed")
                    walk(child_fd, path)
                finally:
                    os.close(child_fd)
            elif stat.S_ISREG(info.st_mode):
                if info.st_nlink != 1:
                    _fail("sandbox_source_hardlink")
                if content:
                    file_fd = os.open(name, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
                                      dir_fd=directory_fd)
                    try:
                        opened = os.fstat(file_fd)
                        if (opened.st_dev, opened.st_ino, opened.st_size) != (info.st_dev, info.st_ino, info.st_size):
                            _fail("sandbox_source_changed")
                        while True:
                            block = os.read(file_fd, min(128 * 1024, _MAX_SOURCE_BYTES + 1 - total))
                            if not block:
                                break
                            total += len(block)
                            if total > _MAX_SOURCE_BYTES:
                                _fail("sandbox_tree_byte_limit")
                            digest.update(block)
                        after = os.fstat(file_fd)
                        if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                                info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns):
                            _fail("sandbox_source_changed")
                    finally:
                        os.close(file_fd)
            elif stat.S_ISLNK(info.st_mode):
                link = os.readlink(name, dir_fd=directory_fd)
                raw_link = os.fsencode(link)
                if not raw_link or len(raw_link) > 4096 or b"\x00" in raw_link:
                    _fail("sandbox_source_symlink_invalid")
                # Parent steps may precede ordinary components. A parent step
                # after a component could traverse a different symlink first,
                # making lexical containment disagree with kernel resolution.
                components = [part for part in link.split("/") if part not in {"", "."}]
                named = False
                for component in components:
                    if component == ".." and named:
                        _fail("sandbox_symlink_escape")
                    named = named or component != ".."
                target = posixpath.normpath(posixpath.join(sandbox_root,
                    posixpath.dirname(os.fsdecode(path.lstrip(b"/"))), link)) if not link.startswith("/") else posixpath.normpath(link)
                if not any(target == root or target.startswith(root.rstrip("/") + "/") for root in allowed_roots):
                    _fail("sandbox_symlink_escape")
                digest.update(b"L\x00" + raw_link)
            else:
                _fail("sandbox_source_special_file")
            digest.update(b"\xff")

    walk(root_fd, b"")
    return digest.hexdigest(), entries


def _runtime_content_digest(descriptor: int, *, target: str,
                            allowed_roots: tuple[str, ...]) -> str:
    """Hash the retained runtime object without moving a shared file offset."""
    before = os.fstat(descriptor)
    if stat.S_ISDIR(before.st_mode):
        return _tree_digest(descriptor, content=True, sandbox_root=target,
                            allowed_roots=allowed_roots)[0]
    if not stat.S_ISREG(before.st_mode):
        _fail("sandbox_runtime_type_invalid")
    if before.st_nlink != 1:
        _fail("sandbox_source_hardlink")
    if not 0 <= before.st_size <= _MAX_SOURCE_BYTES:
        _fail("sandbox_tree_byte_limit")

    def version(info: os.stat_result) -> tuple[int, ...]:
        return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
                info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    digest = hashlib.sha256()
    digest.update(_canonical(list(version(before))))
    offset = 0
    while offset < before.st_size:
        block = os.pread(descriptor, min(128 * 1024, before.st_size - offset), offset)
        if not block:
            _fail("sandbox_runtime_changed")
        digest.update(block)
        offset += len(block)
    if os.pread(descriptor, 1, offset) or version(os.fstat(descriptor)) != version(before):
        _fail("sandbox_runtime_changed")
    return digest.hexdigest()


def _recv_packet(channel: socket.socket, timeout: float) -> tuple[bytes, tuple[int, int, int]]:
    readable, _, _ = select.select([channel], [], [], timeout)
    if not readable:
        _fail("sandbox_protocol_timeout")
    payload, ancillary, flags, _address = channel.recvmsg(_MAX_PACKET + 1,
        socket.CMSG_SPACE(_CREDENTIALS.size) + socket.CMSG_SPACE(128))
    credentials = []
    received_fds = []
    ancillary_invalid = False
    for level, kind, data in ancillary:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
            received_fds.extend(received_fd for (received_fd,) in
                struct.iter_unpack("i", data[:len(data) - len(data) % struct.calcsize("i")]))
            continue
        if level != socket.SOL_SOCKET or kind != socket.SCM_CREDENTIALS or len(data) != _CREDENTIALS.size:
            ancillary_invalid = True
        else:
            credentials.append(_CREDENTIALS.unpack(data))
    for received_fd in received_fds:
        try:
            os.close(received_fd)
        except OSError:
            pass
    if received_fds:
        _fail("sandbox_protocol_unexpected_fd")
    if ancillary_invalid:
        _fail("sandbox_protocol_ancillary_invalid")
    if not payload and not ancillary and not flags:
        _fail("sandbox_protocol_eof")
    if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or not payload or len(payload) > _MAX_PACKET:
        _fail("sandbox_protocol_packet_invalid")
    if len(credentials) != 1:
        _fail("sandbox_protocol_credentials_missing")
    if credentials[0][1] != os.getuid():
        _fail("sandbox_protocol_sender_uid_invalid")
    return payload, credentials[0]


def _json_packet(raw: bytes, *, expected_type: str | None = None) -> dict[str, object]:
    try:
        value = json.loads(raw.decode("ascii"))
    except (UnicodeError, ValueError) as exc:
        raise SandboxControllerError("sandbox_protocol_invalid") from exc
    if type(value) is not dict or _canonical(value) != raw or (expected_type and value.get("type") != expected_type):
        _fail("sandbox_protocol_invalid")
    return value


def _require_no_ipv6_routes(raw: bytes) -> None:
    """Accept only Linux's unreachable null routes in an empty net namespace."""
    try:
        lines = raw.decode("ascii", "strict").splitlines()
    except UnicodeError as exc:
        raise SandboxControllerError("sandbox_network_route_invalid") from exc
    if len(lines) > 2:
        _fail("sandbox_network_route_present")
    for line in lines:
        fields = line.split()
        # Linux 6.1 emits two all-zero null routes even while lo is DOWN.
        # 0x00200200 is NONEXTHOP|REJECT, without UP; these cannot forward.
        if (len(fields) != 10 or fields[:6] != ["0" * 32, "00", "0" * 32,
                "00", "0" * 32, "ffffffff"] or fields[8:] != ["00200200", "lo"]
                or any(len(value) != 8 or any(char not in "0123456789abcdef" for char in value)
                       for value in fields[6:8])):
            _fail("sandbox_network_route_present")


def _raise_keeper_error(packet: dict[str, object], code: str) -> None:
    if set(packet) == {"type", "code"} and packet.get("type") == "error":
        reported = packet["code"]
        if (type(reported) is not str or not 1 <= len(reported) <= 128
                or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789_" for char in reported)):
            _fail("sandbox_keeper_error_invalid")
        raise SandboxControllerError(code) from SandboxControllerError(reported)


@dataclass(frozen=True, slots=True)
class FixedTestControllerProfile:
    limits: DagFixedTestResourceLimits

    def __post_init__(self) -> None:
        if type(self.limits) is not DagFixedTestResourceLimits:
            _fail("invalid_sandbox_limits")
        self.limits.__post_init__()
        if self.limits.process_count < 4 or self.limits.disk_bytes < 8 * 1024 * 1024:
            _fail("sandbox_resource_budget_unavailable")
        if self.root_bytes + sum(value for _name, value in self.writable_budgets) > self.limits.disk_bytes:
            _fail("sandbox_disk_budget_invalid")

    @property
    def recipe(self) -> str:
        return _RECIPE

    @property
    def argv(self) -> tuple[str, ...]:
        return _FIXED_ARGV

    @property
    def root_bytes(self) -> int:
        return 1 * 1024 * 1024

    @property
    def writable_budgets(self) -> tuple[tuple[str, int], ...]:
        each = max(1 * 1024 * 1024, self.limits.disk_bytes // 16)
        return (("home", each), ("temp", each), ("cache", each), ("junit", each))

    @property
    def environment(self) -> dict[str, str]:
        return {"PATH": str(Path(sys.prefix) / "bin") + os.pathsep + "/usr/bin:/bin",
                "HOME": "/fleet/home", "TMPDIR": "/fleet/tmp",
                "PYTHONDONTWRITEBYTECODE": "1", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}

    @property
    def digest(self) -> str:
        return _digest(["fixed-linux-controller-v1", self.recipe, list(self.argv),
                        self.limits.payload(), self.environment, self.root_bytes, self.writable_budgets])


@dataclass(frozen=True, slots=True)
class FixedTestProcessResult:
    returncode: int
    stdout: bytes
    stderr: bytes
    junit: bytes

    def __post_init__(self) -> None:
        if type(self.returncode) is not int or not -(1 << 31) <= self.returncode <= (1 << 31) - 1:
            _fail("sandbox_result_invalid")
        for value, limit in ((self.stdout, _MAX_OUTPUT), (self.stderr, _MAX_OUTPUT), (self.junit, _MAX_JUNIT)):
            if type(value) is not bytes or len(value) > limit:
                _fail("sandbox_result_too_large")


@dataclass(frozen=True, slots=True)
class SandboxClosureEvidence:
    scope_id: str
    cgroup_digest: str
    observation_digest: str
    process_digest: str
    resource_digest: str

    def __post_init__(self) -> None:
        if type(self.scope_id) is not str or not self.scope_id:
            _fail("sandbox_closure_invalid")
        if any(type(value) is not str or len(value) != 64 or any(char not in "0123456789abcdef" for char in value)
               for value in (self.cgroup_digest, self.observation_digest, self.process_digest, self.resource_digest)):
            _fail("sandbox_closure_invalid")


@dataclass(frozen=True, slots=True)
class StoppedExecutionEvidence:
    """Read-only facts; only the issuing controller retains their authority."""

    reason: str
    scope_id: str
    closure: SandboxClosureEvidence


@dataclass(frozen=True, slots=True)
class LinuxSandboxSlotFacts:
    """Current facts emitted by one exact retained Linux controller.

    This value is a read-only observation.  It is intentionally produced by
    :meth:`LinuxSandboxController.slot_facts` after the controller has
    re-observed its own cgroup, keeper, mount, source and runtime handles; a
    caller-created copy of this dataclass cannot be used as controller
    authority by itself.
    """

    scope_id: str
    boot_id: str
    namespace_identity_digest: str
    launcher_digest: str
    profile_digest: str
    runtime_digest: str
    control_domain_digest: str
    resource_limits: DagFixedTestResourceLimits

    def __post_init__(self) -> None:
        if type(self.scope_id) is not str or not self.scope_id:
            _fail("sandbox_slot_facts_invalid")
        if type(self.boot_id) is not str or not self.boot_id:
            _fail("sandbox_slot_facts_invalid")
        for value in (self.namespace_identity_digest, self.launcher_digest,
                      self.profile_digest, self.runtime_digest,
                      self.control_domain_digest):
            if (type(value) is not str or len(value) != 64
                    or any(char not in "0123456789abcdef" for char in value)):
                _fail("sandbox_slot_facts_invalid")
        if type(self.resource_limits) is not DagFixedTestResourceLimits:
            _fail("sandbox_slot_facts_invalid")
        self.resource_limits.__post_init__()


@dataclass(frozen=True, slots=True)
class LinuxSandboxRetainedSlotSnapshot:
    """Stable controller-owned snapshot used by the slot authority adapter.

    The snapshot is created while the controller lifecycle lock is held.  It
    carries the exact retained root object and the controller descriptor
    identity alongside facts observed twice by that same controller.  It is a
    read-only observation and grants no execution or closure authority.
    """

    root_authority: object
    root_identity: object
    controller_fd_identity: tuple[int, int, int, int]
    facts: LinuxSandboxSlotFacts

    def __post_init__(self) -> None:
        if type(self.facts) is not LinuxSandboxSlotFacts:
            _fail("sandbox_slot_snapshot_invalid")
        self.facts.__post_init__()
        if (type(self.controller_fd_identity) is not tuple
                or len(self.controller_fd_identity) != 4
                or any(type(value) is not int or value < 0
                       for value in self.controller_fd_identity)):
            _fail("sandbox_slot_snapshot_invalid")


class SourceMaterializationHandle:
    """One descriptor-scoped window for post-pin source materialization.

    The handle is deliberately capability-like and instance-bound.  It does
    not contain a path, recipe, command or execution permission; the caller
    must use the descriptor only to populate the already retained source root
    and then pass this exact handle to ``seal_source``.
    """

    __slots__ = ("_descriptor", "_identity", "_closed", "__weakref__")

    def __init__(self, descriptor: int,
                 identity: tuple[int, int, int, int]):
        self._descriptor = descriptor
        self._identity = identity
        self._closed = False

    def fileno(self) -> int:
        return _materialization_authority(self)._materialization_fileno(self)

    def close(self) -> None:
        if self._closed:
            _fail("sandbox_materialization_handle_invalid")
        _materialization_authority(self)._close_materialization(self)

    def __enter__(self) -> SourceMaterializationHandle:
        return self

    def __exit__(self, _type: object, _value: object, _traceback: object) -> None:
        self.close()


_MATERIALIZATION_AUTHORITIES: weakref.WeakKeyDictionary[
    SourceMaterializationHandle, LinuxSandboxController
] = weakref.WeakKeyDictionary()
_MATERIALIZATION_REGISTRY_LOCK = threading.RLock()


def _materialization_authority(handle: SourceMaterializationHandle) -> LinuxSandboxController:
    with _MATERIALIZATION_REGISTRY_LOCK:
        authority = _MATERIALIZATION_AUTHORITIES.get(handle)
    if authority is None:
        _fail("sandbox_materialization_handle_invalid")
    return authority


class LinuxSandboxController:
    """One retained fixed-test domain; no method accepts caller code or paths."""

    def __init__(self, profile: FixedTestControllerProfile):
        self.profile = profile
        self._state_lock = threading.RLock()
        # Retained descriptors and the closure/release authorities form one
        # lifecycle.  Keep their ownership transitions serialized separately
        # from the result socket lock: stop() must still be able to kill the
        # cgroup while an execute call is blocked in that socket.
        self._lifecycle_lock = threading.RLock()
        self._control_lock = threading.Lock()
        self._cgroup: Any = None
        self._cgroup_attempted = False
        self._launch_attempted = False
        self._cgroup_recovery: object | None = None
        self._helper: subprocess.Popen[bytes] | None = None
        self._control: socket.socket | None = None
        self._keeper_pid: int | None = None
        self._credential_pid: int | None = None
        self._broker_start_time: int | None = None
        self._kernel_proc_fd: int | None = None
        self._kernel_start_time: int | None = None
        self._pidfd: int | None = None
        self._root: object | None = None
        self._root_fd: int | None = None
        self._parent_fd: int | None = None
        self._scratch_fd: int | None = None
        self._source_fd: int | None = None
        self._null_fd: int | None = None
        self._null_identity: tuple[int, int, int, int] | None = None
        self._source_identity: tuple[int, int, int, int] | None = None
        self._source_digest: str | None = None
        self._source_entries = 0
        self._runtime: list[tuple[str, int, tuple[int, int, int, int], str]] = []
        # A usr-merged host may expose /lib as a symlink into /usr/lib.  The
        # sandbox mounts canonical runtime roots once and recreates these
        # lexical aliases as symlinks inside the private root.  Binding the
        # alias as a directory changes the meaning of parent-relative links.
        self._runtime_aliases: tuple[tuple[str, str], ...] = ()
        self._runtime_digest: str | None = None
        self._observer: RetainedKeeperProcObserver | None = None
        self._manifest: KeeperMountManifest | None = None
        self._observation: keeper.KeeperProcObservation | None = None
        self._observation_digest: str | None = None
        self._control_digest: str | None = None
        self._scratch_name: str | None = None
        self._scratch_path: str | None = None
        self._scratch_identity: tuple[int, int] | None = None
        self._attempted = False
        self._execution_active = False
        self._execute_sent = False
        self._stop_reason: str | None = None
        self._stop_request_completed = False
        self._stopped_interruption = False
        self._stopped_evidence: StoppedExecutionEvidence | None = None
        self._stopped_snapshot: tuple[object, ...] | None = None
        self._fenced = False
        self._uncertain = False
        self._closed = False
        self._closure: SandboxClosureEvidence | None = None
        self._closure_snapshot: tuple[object, ...] | None = None
        self._closure_identity: SandboxClosureEvidence | None = None
        self._closure_facts: tuple[object, ...] | None = None
        self._scope_id = "linux-sandbox-" + os.urandom(12).hex()
        self._launcher_digest: str | None = None
        # Deferred source mode lets an administrator qualify/pin the retained
        # domain before authenticated source bytes are materialized.  The
        # legacy acquire path remains source-ready and seals at acquisition.
        self._defer_materialization = False
        self._source_sealed = False
        self._materialization_open: SourceMaterializationHandle | None = None
        self._materialization_descriptor: int | None = None
        self._materialization_identity: tuple[int, int, int, int] | None = None
        self._materialization_attempted = False

    @classmethod
    def acquire(cls, root: object, *, delegated_parent_fd: int,
                limits: DagFixedTestResourceLimits,
                defer_materialization: bool = False) -> LinuxSandboxController:
        if type(delegated_parent_fd) is not int or delegated_parent_fd < 0:
            _fail("invalid_delegated_cgroup")
        controller = cls(FixedTestControllerProfile(limits))
        if type(defer_materialization) is not bool:
            _fail("sandbox_materialization_mode_invalid")
        controller._defer_materialization = defer_materialization
        controller._root = root
        try:
            if not callable(getattr(root, "assert_current", None)):
                _fail("sandbox_root_authority_required")
            controller._acquire_kernel(root, delegated_parent_fd)
            controller._source_sealed = not defer_materialization
            controller._observe_kernel()
            return controller
        except CgroupControllerError as exc:
            controller._cgroup = exc.retained_controller
            controller._cgroup_recovery = exc.retained_authority
            controller._uncertain = controller._has_authority()
            if controller._uncertain:
                raise SandboxControllerError("sandbox_acquire_uncertain", retained_controller=controller,
                    retained_authority=controller._cgroup_recovery) from exc
            raise SandboxControllerError("sandbox_acquire_failed") from exc
        except SandboxControllerError as exc:
            if exc.retained_controller is controller:
                raise
            controller._uncertain = controller._has_authority()
            if controller._uncertain:
                raise SandboxControllerError(exc.code, retained_controller=controller,
                    retained_authority=controller._cgroup_recovery) from exc
            raise
        except Exception as exc:
            controller._uncertain = controller._has_authority()
            if controller._uncertain:
                raise SandboxControllerError("sandbox_acquire_uncertain", retained_controller=controller,
                    retained_authority=controller._cgroup_recovery) from exc
            raise SandboxControllerError("sandbox_acquire_failed") from exc

    def _has_authority(self) -> bool:
        return any((self._cgroup, self._cgroup_recovery, self._helper, self._control,
                    self._root_fd, self._parent_fd, self._scratch_fd, self._source_fd,
                    self._observer, self._pidfd, self._runtime, self._null_fd))

    @staticmethod
    def _root_path(root: object) -> str:
        identity = getattr(root, "identity", None)
        path = getattr(identity, "canonical_root", None)
        if type(path) is not str or not os.path.isabs(path) or path == "/" or "\x00" in path:
            _fail("sandbox_root_identity_invalid")
        return path

    def _cgroup_limits(self) -> LinuxCgroupLimits:
        return LinuxCgroupLimits(self.profile.limits.memory_bytes, self.profile.limits.process_count,
            max(1_000, min(self.profile.limits.cpu_seconds * 1_000, 1_000_000)), 1_000_000)

    def _recover_cgroup(self) -> None:
        # stop() deliberately bypasses the lifecycle/socket locks, so it can
        # race another stop or closure after a partial acquisition. Transfer
        # the single-use recovery authority under the common state lock;
        # subsequent callers must use the same recovered controller.
        with self._state_lock:
            if self._cgroup is None and self._cgroup_recovery is not None:
                authority = self._cgroup_recovery
                try:
                    self._cgroup = authority.recover_controller(self._cgroup_limits())
                except CgroupControllerError as exc:
                    if exc.retained_controller is not None:
                        self._cgroup = exc.retained_controller
                        self._cgroup_recovery = None
                    elif exc.retained_authority is not None and exc.retained_authority is not authority:
                        _fail("sandbox_recovery_authority_changed")
                    raise
                self._cgroup_recovery = None

    @staticmethod
    def _runtime_mount_targets(path: Path) -> tuple[str, ...]:
        """Return lexical and canonical mount aliases for one runtime root.

        Linux distributions commonly expose ``/lib`` and ``/lib64`` as
        symlinks into a usr-merged tree.  The controller mounts descriptors
        by FD, so retaining only the canonical path would make an ELF
        interpreter's absolute loader path disappear inside the isolated root.
        Retaining only the lexical path would make an absolute symlink target
        such as ``/usr/lib/...`` disappear instead.  Both aliases are therefore
        explicit mount targets, while the descriptor remains opened from the
        canonical path.

        This helper is deliberately lexical and bounded.  The caller still
        resolves the path, opens it with ``O_NOFOLLOW`` and compares the
        descriptor's procfs target before retaining it.
        """
        raw = os.fspath(path)
        if type(raw) is not str or not raw.startswith("/") or "\x00" in raw:
            _fail("sandbox_runtime_target_invalid")
        raw_parts = raw[1:].split("/")
        if any(part in {"", ".", ".."} for part in raw_parts):
            _fail("sandbox_runtime_target_invalid")
        lexical = os.path.abspath(raw)
        if (lexical in {"/", "/fleet", "/.old-root"}
                or lexical.startswith(("/fleet/", "/.old-root/"))):
            _fail("sandbox_runtime_target_invalid")
        try:
            canonical = os.path.normpath(os.path.realpath(lexical, strict=True))
        except (OSError, RuntimeError, TypeError):
            return ()
        if (not canonical.startswith("/") or canonical == "/"
                or any(part in {"", ".", ".."} for part in canonical[1:].split("/"))
                or canonical in {"/fleet", "/.old-root"}
                or canonical.startswith(("/fleet/", "/.old-root/"))):
            _fail("sandbox_runtime_target_invalid")
        return tuple(dict.fromkeys((lexical, canonical)))

    @staticmethod
    def _open_runtime_descriptor(canonical: str, *, directory: bool = True) -> int:
        """Retain one canonical runtime object and reject parent rebinding."""
        descriptor = os.open(canonical, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
                             | (os.O_DIRECTORY if directory else os.O_NONBLOCK))
        try:
            info = os.fstat(descriptor)
            if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
                _fail("sandbox_runtime_target_invalid")
            if not directory and info.st_nlink != 1:
                _fail("sandbox_source_hardlink")
            # ``O_NOFOLLOW`` protects the final component only.  Compare the
            # kernel's descriptor target so a concurrent parent symlink swap
            # cannot turn the path resolution into a different runtime tree.
            observed = os.path.normpath(os.path.realpath(f"/proc/self/fd/{descriptor}"))
            if observed != canonical:
                _fail("sandbox_runtime_target_changed")
            return descriptor
        except Exception:
            os.close(descriptor)
            raise

    @staticmethod
    def _runtime_dependencies(*, executable: str, prefix: str) -> tuple[tuple[str, str], ...]:
        from fleet_core.process.linux_runtime_inventory import discover_runtime_dependencies

        return discover_runtime_dependencies(executable=executable, prefix=prefix)

    def _open_runtime_roots(self) -> None:
        # Only a bounded portable installation is retained as a directory.
        # Native loader/library dependencies outside it are individual files.
        broad = {"/", "/usr", "/usr/local", "/lib", "/lib64", "/usr/lib", "/usr/lib64",
                 "/bin", "/sbin", "/usr/bin", "/usr/sbin", "/opt", "/home", "/root", "/var"}
        directories: list[str] = []
        aliases: list[tuple[str, str]] = []
        for prefix in dict.fromkeys((sys.prefix, sys.base_prefix)):
            if os.path.normpath(prefix) in broad:
                _fail("sandbox_portable_runtime_required")
            discovered = self._runtime_mount_targets(Path(prefix))
            if not discovered:
                _fail("sandbox_runtime_unavailable")
            lexical, canonical = discovered[0], discovered[-1]
            if canonical in broad:
                _fail("sandbox_portable_runtime_required")
            if lexical != canonical:
                aliases.append((lexical, canonical))
            directories.append(canonical)
        directories = sorted(set(directories), key=lambda value: (len(Path(value).parts), value))
        roots: list[str] = []
        for target in directories:
            if not any(target.startswith(parent + "/") for parent in roots):
                roots.append(target)

        def inside_directory(path: str) -> bool:
            return any(path == root or path.startswith(root + "/") for root in roots)

        files: set[str] = set()
        for prefix in directories:
            dependencies = self._runtime_dependencies(executable=sys.executable, prefix=prefix)
            for lexical, canonical in dependencies:
                discovered = self._runtime_mount_targets(Path(lexical))
                if not discovered or discovered[0] != lexical or discovered[-1] != canonical:
                    _fail("sandbox_runtime_target_changed")
                if not inside_directory(canonical):
                    files.add(canonical)
                if lexical != canonical and not inside_directory(lexical):
                    # Prefix aliases already expose their own internal links.
                    if not any(lexical.startswith(alias + "/") for alias, _target in aliases):
                        aliases.append((lexical, canonical))
        aliases = list(dict.fromkeys((alias, target) for alias, target in aliases
                                    if not inside_directory(alias)))
        if (len(roots) + len(files) > 128 or len(aliases) > 128
                or len({alias for alias, _target in aliases}) != len(aliases)):
            _fail("sandbox_runtime_inventory_limit")
        targets = roots + sorted(files)
        if any(first.startswith(second + "/") for first in targets for second in targets if first != second):
            _fail("sandbox_runtime_target_invalid")
        if any((target not in targets and not inside_directory(target))
               or alias in {"/", "/fleet", "/.old-root"}
               or alias.startswith(("/fleet/", "/.old-root/"))
               or any(alias == mount or alias.startswith(mount + "/") or mount.startswith(alias + "/")
                      for mount in targets)
               or any(alias.startswith(other + "/") or other.startswith(alias + "/")
                      for other, _target in aliases if other != alias)
               for alias, target in aliases):
            _fail("sandbox_runtime_alias_invalid")
        for entrypoint in (sys.executable, os.path.realpath(sys.executable)):
            if not (inside_directory(entrypoint) or any(
                    entrypoint == alias or entrypoint.startswith(alias + "/") for alias, _target in aliases)):
                _fail("sandbox_interpreter_outside_runtime")
        self._runtime_aliases = tuple(aliases)
        for target in targets:
            descriptor = self._open_runtime_descriptor(target, directory=target in roots)
            # Store ownership immediately; acquisition recovery closes every FD.
            try:
                identity = _fd_identity(descriptor)
            except BaseException:
                os.close(descriptor)
                raise
            self._runtime.append((target, descriptor, identity, ""))
        if not self._runtime:
            _fail("sandbox_runtime_unavailable")
        for index, (target, descriptor, identity, _old_digest) in enumerate(self._runtime):
            content_digest = _runtime_content_digest(descriptor,
                target=target, allowed_roots=self._runtime_allowed_roots())
            self._runtime[index] = (target, descriptor, identity, content_digest)
        self._runtime_digest = _digest({
            "mounts": [[target, list(identity), digest]
                       for target, _fd, identity, digest in self._runtime],
            "aliases": [list(item) for item in self._runtime_aliases],
        })

    def _runtime_allowed_roots(self) -> tuple[str, ...]:
        """Canonical mounts plus validated lexical usr-merge aliases."""
        return tuple(item[0] for item in self._runtime) + tuple(
            alias for alias, _target in self._runtime_aliases)

    def _validate_materialization_handle(self, handle: SourceMaterializationHandle) -> int:
        """Validate the exact controller-issued handle and descriptor.

        The handle is a Python object, so a caller can shallow-copy it or use
        ``object.__setattr__`` to alter its private attributes.  The
        controller retains the independent descriptor and identity snapshot;
        those values are the authority for every operation below.
        """
        with self._lifecycle_lock:
            if (self._materialization_open is not handle
                    or self._materialization_descriptor is None
                    or self._materialization_identity is None
                    or getattr(handle, "_descriptor", None) != self._materialization_descriptor
                    or getattr(handle, "_identity", None) != self._materialization_identity):
                _fail("sandbox_materialization_handle_invalid")
            try:
                if _fd_identity(self._materialization_descriptor) != self._materialization_identity:
                    _fail("sandbox_materialization_handle_changed")
            except OSError as exc:
                raise SandboxControllerError("sandbox_materialization_handle_changed") from exc
            return self._materialization_descriptor

    def _materialization_fileno(self, handle: SourceMaterializationHandle) -> int:
        with self._lifecycle_lock:
            if getattr(handle, "_closed", False):
                _fail("sandbox_materialization_handle_closed")
            return self._validate_materialization_handle(handle)

    def _close_materialization(self, handle: SourceMaterializationHandle) -> None:
        with self._lifecycle_lock:
            descriptor = self._validate_materialization_handle(handle)
            try:
                os.close(descriptor)
            except OSError as exc:
                raise SandboxControllerError("sandbox_materialization_handle_close_failed") from exc
            self._materialization_open = None
            self._materialization_descriptor = None
            self._materialization_identity = None
            with _MATERIALIZATION_REGISTRY_LOCK:
                _MATERIALIZATION_AUTHORITIES.pop(handle, None)
            object.__setattr__(handle, "_closed", True)

    def open_source_materialization(self) -> SourceMaterializationHandle:
        """Open the retained source root after qualification/pin.

        This is available only for the explicit deferred acquisition mode.
        The caller receives a duplicate descriptor for authenticated extraction
        and must close it before sealing.  No path is returned and no execution
        authority is implied.  The controller rechecks the pre-materialization
        tree so an unsealed mutation cannot be mistaken for a fresh domain.
        """
        with self._lifecycle_lock:
            with self._state_lock:
                if self._closed or self._fenced or self._uncertain or not self._defer_materialization:
                    _fail("sandbox_materialization_unavailable")
                if self._source_sealed or self._attempted or self._materialization_open is not None or self._materialization_attempted:
                    _fail("sandbox_materialization_already_attempted")
            if self._source_fd is None or self._source_identity is None:
                _fail("sandbox_source_authority_missing")
            if _fd_identity(self._source_fd) != self._source_identity:
                _fail("sandbox_source_identity_changed")
            digest, entries = _tree_digest(self._source_fd, content=True)
            if digest != self._source_digest or entries != self._source_entries:
                _fail("sandbox_source_changed")
            descriptor = os.dup(self._source_fd)
            os.set_inheritable(descriptor, False)
            handle = SourceMaterializationHandle(descriptor, _fd_identity(descriptor))
            self._materialization_open = handle
            self._materialization_descriptor = descriptor
            self._materialization_identity = _fd_identity(descriptor)
            with _MATERIALIZATION_REGISTRY_LOCK:
                _MATERIALIZATION_AUTHORITIES[handle] = self
            self._materialization_attempted = True
            return handle

    def seal_source(self) -> None:
        """Seal the populated retained source tree before fixed execution."""
        with self._lifecycle_lock:
            with self._state_lock:
                if self._closed or self._fenced or self._uncertain or not self._defer_materialization:
                    _fail("sandbox_materialization_unavailable")
                if self._source_sealed:
                    return
                if self._materialization_open is not None:
                    _fail("sandbox_materialization_handle_open")
            if self._source_fd is None or self._source_identity is None:
                _fail("sandbox_source_authority_missing")
            if _fd_identity(self._source_fd) != self._source_identity:
                _fail("sandbox_source_identity_changed")
            digest, entries = _tree_digest(self._source_fd, content=True)
            if entries <= 2:
                _fail("sandbox_source_materialization_empty")
            previous_digest, previous_entries = self._source_digest, self._source_entries
            try:
                self._source_digest, self._source_entries = digest, entries
                self._source_sealed = True
                self._control_digest = _digest([self.profile.digest, self._source_digest, self._runtime_digest,
                                                self._scope_id, self._scratch_identity])
                self._observe_kernel()
            except Exception as exc:
                # A seal is an authority transition. If the post-materialization
                # observation cannot be completed, keep the retained domain
                # occupied and fence execution; do not leave a seemingly sealed
                # source available to a later caller.
                self._source_digest, self._source_entries = previous_digest, previous_entries
                self._source_sealed = False
                with self._state_lock:
                    self._fenced = True
                    self._uncertain = True
                raise SandboxControllerError("sandbox_materialization_observation_uncertain",
                    retained_controller=self) from exc

    def _check_source_precondition(self, source_fd: int) -> None:
        cache_fd = os.open(".pytest_cache", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
                           dir_fd=source_fd)
        try:
            if next(os.scandir(cache_fd), None) is not None:
                _fail("sandbox_cache_stub_not_empty")
        finally:
            os.close(cache_fd)
        report = os.open(".fleet-workflow-results.xml", os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=source_fd)
        try:
            info = os.fstat(report)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != 0:
                _fail("sandbox_junit_stub_invalid")
        finally:
            os.close(report)

    def _prepare_source_stubs(self, source_fd: int) -> None:
        """Create only the two reserved objects required by the fixed recipe.

        Deferred mode starts with an empty retained source root.  These
        controller-owned placeholders make the helper mount layout stable
        while qualification and pinning happen; authenticated materialization
        may add source entries through ``open_source_materialization`` and
        ``seal_source`` records the final tree afterwards.
        """
        try:
            os.mkdir(".pytest_cache", mode=0o700, dir_fd=source_fd)
        except FileExistsError:
            pass
        cache = os.open(".pytest_cache", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
                        dir_fd=source_fd)
        try:
            if next(os.scandir(cache), None) is not None:
                _fail("sandbox_cache_stub_not_empty")
        finally:
            os.close(cache)
        try:
            descriptor = os.open(".fleet-workflow-results.xml",
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
                0o600, dir_fd=source_fd)
        except FileExistsError:
            descriptor = os.open(".fleet-workflow-results.xml",
                os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=source_fd)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != 0:
                _fail("sandbox_junit_stub_invalid")
        finally:
            os.close(descriptor)
        with os.scandir(source_fd) as entries:
            if sorted((entry.name for entry in entries), key=os.fsencode) != [
                    ".fleet-workflow-results.xml", ".pytest_cache"]:
                _fail("sandbox_source_materialization_not_empty")

    def _acquire_kernel(self, root: object, delegated_parent_fd: int) -> None:
        if not (os.name == "posix" and sys.platform.startswith("linux")):
            _fail("sandbox_linux_required")
        root.assert_current()
        self._root_fd = os.dup(root.fileno())
        os.set_inheritable(self._root_fd, False)
        if not stat.S_ISDIR(os.fstat(self._root_fd).st_mode):
            _fail("sandbox_root_descriptor_invalid")
        source_fd = os.dup(self._root_fd)
        os.set_inheritable(source_fd, False)
        self._source_fd = source_fd
        os.set_inheritable(source_fd, False)
        self._source_identity = _fd_identity(source_fd)
        if self._defer_materialization:
            self._prepare_source_stubs(source_fd)
        else:
            self._check_source_precondition(source_fd)
        self._source_digest, self._source_entries = _tree_digest(source_fd, content=True)

        # Make an exact private sibling scratch mountpoint relative to the
        # retained source root. The parent FD is retained for inode-checked
        # removal even if the canonical path later becomes unavailable.
        source_path = self._root_path(root)
        self._parent_fd = os.open("..", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC,
                                  dir_fd=self._root_fd)
        source_name = os.path.basename(source_path)
        current = os.stat(source_name, dir_fd=self._parent_fd, follow_symlinks=False)
        root_info = os.fstat(self._root_fd)
        if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != (root_info.st_dev, root_info.st_ino):
            _fail("sandbox_root_lineage_changed")
        self._scratch_name = ".fleet-scratch-" + os.urandom(12).hex()
        os.mkdir(self._scratch_name, mode=0o700, dir_fd=self._parent_fd)
        scratch_info = os.stat(self._scratch_name, dir_fd=self._parent_fd, follow_symlinks=False)
        self._scratch_identity = (scratch_info.st_dev, scratch_info.st_ino)
        self._scratch_fd = os.open(self._scratch_name, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
                                   dir_fd=self._parent_fd)
        if _fd_identity(self._scratch_fd)[:2] != self._scratch_identity:
            _fail("sandbox_scratch_identity_changed")
        parent_path = os.readlink(f"/proc/self/fd/{self._parent_fd}")
        self._scratch_path = os.path.join(parent_path, self._scratch_name)

        self._open_runtime_roots()
        self._null_fd = os.open("/dev/null", os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        null = os.fstat(self._null_fd)
        if not stat.S_ISCHR(null.st_mode) or null.st_rdev != os.makedev(1, 3):
            _fail("sandbox_null_device_invalid")
        self._null_identity = _fd_identity(self._null_fd)
        self._cgroup_attempted = True
        self._cgroup = LinuxCgroupController.open(delegated_parent_fd, name=self._scope_id[:60], limits=self._cgroup_limits())
        helper = Path(__file__).with_name("linux_sandbox_keeper_exec.py")
        try:
            launcher_bytes = helper.read_bytes()
            if not 1 <= len(launcher_bytes) <= _MAX_PACKET * 16:
                _fail("sandbox_launcher_invalid")
            self._launcher_digest = hashlib.sha256(launcher_bytes).hexdigest()
        except SandboxControllerError:
            raise
        except (OSError, ValueError) as exc:
            raise SandboxControllerError("sandbox_launcher_unavailable") from exc
        parent_control, helper_control = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self._control = parent_control
        try:
            parent_control.set_inheritable(False)
            helper_control.set_inheritable(True)
            parent_control.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
            self._launch_attempted = True
            self._helper = self._cgroup.spawn((sys.executable, "-I", str(helper), "--control-fd",
                                               str(helper_control.fileno())),
                cwd=Path("/"), env=self.profile.environment,
                pass_fds=(helper_control.fileno(), self._source_fd, self._scratch_fd, self._null_fd,
                          *(item[1] for item in self._runtime)))
        finally:
            helper_control.close()

        config = {"op": "configure", "profile_digest": self.profile.digest,
                  "source_fd": self._source_fd, "scratch_fd": self._scratch_fd, "null_fd": self._null_fd,
                  "scratch_path": self._scratch_path,
                  "runtime_mounts": [{"fd": descriptor, "target": target}
                                     for target, descriptor, _identity, _digest_value in self._runtime],
                  "runtime_aliases": [{"path": alias, "target": target}
                                      for alias, target in self._runtime_aliases],
                  "budgets": dict(self.profile.writable_budgets), "root_bytes": self.profile.root_bytes,
                  "cpu_seconds": self.profile.limits.cpu_seconds,
                  "timeout_seconds": self.profile.limits.timeout_seconds}
        self._control_digest = _digest([self.profile.digest, self._source_digest, self._runtime_digest,
                                        self._scope_id, self._scratch_identity])
        self._control.send(_canonical(config))
        ready_raw, credentials = _recv_packet(self._control, self.profile.limits.timeout_seconds)
        ready = _json_packet(ready_raw)
        _raise_keeper_error(ready, "sandbox_keeper_setup_failed")
        if ready != {"type": "ready", "profile_digest": self.profile.digest}:
            _fail("sandbox_keeper_ready_invalid")
        self._resolve_keeper_identity(credentials[0])
        self._credential_pid = credentials[0]

    def _cgroup_path(self) -> str:
        if self._cgroup is None:
            _fail("sandbox_cgroup_missing")
        parent_path = os.readlink(f"/proc/self/fd/{self._cgroup._parent_fd}")
        if not parent_path.startswith("/") or " (deleted)" in parent_path:
            _fail("sandbox_cgroup_identity_invalid")
        proc_fd = os.open("/proc/self", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            raw_mounts = _read_file_at(proc_fd, "mountinfo")
        finally:
            os.close(proc_fd)
        candidates = []
        for line in raw_mounts.decode("utf-8", "strict").splitlines():
            fields = line.split(" ")
            if fields.count("-") != 1:
                _fail("sandbox_cgroup_mount_invalid")
            split = fields.index("-")
            if split < 6 or len(fields) != split + 4:
                _fail("sandbox_cgroup_mount_invalid")
            if fields[split + 1] != "cgroup2":
                continue
            target = keeper._kernel_path(fields[4])
            mount_root = keeper._kernel_path(fields[3])
            try:
                relative = Path(parent_path).relative_to(Path(target))
            except ValueError:
                continue
            prefix = mount_root.rstrip("/")
            suffix = "" if str(relative) == "." else "/" + str(relative)
            expected_parent = (prefix + suffix) or "/"
            candidates.append(expected_parent.rstrip("/") + "/" + self._cgroup._name)
        if len(candidates) != 1:
            _fail("sandbox_cgroup_mount_ambiguous")
        return candidates[0]

    def _resolve_keeper_identity(self, credential_pid: int) -> None:
        if self._cgroup is None or self._helper is None:
            _fail("sandbox_keeper_identity_missing")
        values = self._read_cgroup_control("cgroup.procs").split()
        if (not values or any(not item.isascii() or not item.isdecimal() or item.startswith("0") for item in values)
                or len(values) > self.profile.limits.process_count):
            _fail("sandbox_cgroup_processes_invalid")
        pids = tuple(int(item) for item in values)
        if len(set(pids)) != len(pids) or self._helper.pid not in pids:
            _fail("sandbox_keeper_cgroup_membership_invalid")
        candidates = [pid for pid in pids if pid != self._helper.pid]
        if len(candidates) != 1:
            _fail("sandbox_keeper_cgroup_membership_invalid")
        candidate = candidates[0]
        proc_fd = os.open(f"/proc/{candidate}", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            status = keeper.parse_proc_status(_read_file_at(proc_fd, "status"))
            process = keeper.parse_proc_stat(_read_file_at(proc_fd, "stat"))
            fields = dict(status.fields)
            nspid = fields.get("NSpid", "").split()
            parent_pid = fields.get("PPid", "")
            if (status.pid != candidate or process.pid != candidate or process.state in {"Z", "X", "x"}
                    or not parent_pid.isdecimal() or int(parent_pid) != self._helper.pid
                    or not nspid or any(not item.isdecimal() for item in nspid) or int(nspid[-1]) != 1):
                _fail("sandbox_keeper_not_pid1")
            # SCM_CREDENTIALS PID namespace translation varies by caller.
            # It corroborates the handshake; cgroup membership, PPid and
            # NSpid independently identify the host-visible namespace PID 1.
            if credential_pid not in {candidate, 1, self._helper.pid}:
                _fail("sandbox_keeper_credentials_mismatch")
            self._keeper_pid = candidate
            self._kernel_proc_fd = os.dup(proc_fd)
            os.set_inheritable(self._kernel_proc_fd, False)
            self._kernel_start_time = process.start_time
        finally:
            os.close(proc_fd)
        broker_fd = os.open(f"/proc/{self._helper.pid}", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            self._broker_start_time = keeper.parse_proc_stat(_read_file_at(broker_fd, "stat")).start_time
        finally:
            os.close(broker_fd)
        if hasattr(os, "pidfd_open"):
            self._pidfd = os.pidfd_open(candidate, 0)
            os.set_inheritable(self._pidfd, False)
        self._open_observer()

    def _open_observer(self) -> None:
        if self._keeper_pid is None:
            _fail("sandbox_keeper_identity_missing")
        proc_fd = os.open(f"/proc/{self._keeper_pid}", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            keeper._require_procfs(proc_fd)
            process = keeper.parse_proc_stat(_read_file_at(proc_fd, "stat"))
            try:
                self._observer = RetainedKeeperProcObserver.open(proc_fd, expected_pid=self._keeper_pid,
                    expected_start_time=process.start_time, mount_manifest=self._read_mount_manifest(proc_fd),
                    expected_cgroup=self._cgroup_path())
            except keeper.KeeperObservationError as exc:
                self._observer = exc.retained_observer
                raise
        finally:
            os.close(proc_fd)

    def _read_mount_manifest(self, proc_fd: int) -> KeeperMountManifest:
        mounts = keeper.parse_mountinfo(_read_file_at(proc_fd, "mountinfo"))
        expected_targets = {"/", "/fleet/source", "/fleet/home", "/fleet/tmp",
                            "/fleet/source/.pytest_cache", "/fleet/source/.fleet-workflow-results.xml"}
        expected_targets.update(target for target, _fd, _identity, _digest_value in self._runtime)
        if self._null_fd is not None:
            expected_targets.add("/dev/null")
        if len(expected_targets) > keeper.MAX_MOUNTS:
            _fail("sandbox_mount_limit")
        by_target: dict[str, keeper.MountInfo] = {}
        for mount in mounts:
            if mount.target in by_target:
                _fail("sandbox_mount_alias")
            by_target[mount.target] = mount
        if set(by_target) != expected_targets:
            _fail("sandbox_mount_inventory_invalid")
        manifest = []
        runtime_targets = {target for target, _fd, _identity, _digest_value in self._runtime}
        for mount in mounts:
            if mount.optional_fields:
                _fail("sandbox_mount_propagation_invalid")
            if mount.target == "/":
                role = "base"
            elif mount.target == "/fleet/source":
                role = "source"
            elif mount.target in runtime_targets:
                role = "runtime"
            elif mount.target == "/dev/null" and self._null_fd is not None:
                role = "null-device"
            elif mount.target == "/fleet/home":
                role = "home"
            elif mount.target == "/fleet/tmp":
                role = "temp"
            elif mount.target == "/fleet/source/.pytest_cache":
                role = "cache"
            elif mount.target == "/fleet/source/.fleet-workflow-results.xml":
                role = "report"
            else:
                _fail("sandbox_mount_inventory_invalid")
            if role in {"base", "source", "runtime", "null-device"} and mount.writable:
                _fail("sandbox_protected_mount_writable")
            if role in {"home", "temp", "cache", "report"} and not mount.writable:
                _fail("sandbox_writable_mount_readonly")
            if role in {"home", "temp", "cache", "report"} and mount.filesystem != "tmpfs":
                _fail("sandbox_writable_mount_filesystem_invalid")
            flags = set(mount.options)
            expected_access = "rw" if role in {"home", "temp", "cache", "report"} else "ro"
            required_flags = {expected_access, "nosuid", "nodev"}
            if role == "null-device":
                required_flags.remove("nodev")
                if "nodev" in flags:
                    _fail("sandbox_mount_flags_invalid")
            if role != "runtime":
                required_flags.add("noexec")
            if not required_flags.issubset(flags) or (role == "runtime" and "noexec" in flags):
                _fail("sandbox_mount_flags_invalid")
            budget = dict(self.profile.writable_budgets).get("junit" if role == "report" else role)
            manifest.append(ExpectedMount(mount, role, budget if mount.writable else None))
        return KeeperMountManifest(tuple(manifest))

    def _open_keeper_path(self, relative: str, *, directory: bool = True) -> int:
        if self._observer is None:
            _fail("sandbox_observer_missing")
        target = "root/." if relative == "/" else f"root/{relative.lstrip('/')}"
        descriptor = os.open(target, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
            | (os.O_DIRECTORY if directory else os.O_NONBLOCK), dir_fd=self._observer.fileno())
        if directory and not stat.S_ISDIR(os.fstat(descriptor).st_mode):
            os.close(descriptor)
            _fail("sandbox_mount_object_invalid")
        return descriptor

    def _check_mount_objects(self) -> None:
        if self._source_fd is None or self._source_identity is None:
            _fail("sandbox_source_authority_missing")
        actual_source = self._open_keeper_path("/fleet/source")
        try:
            if _fd_identity(actual_source)[:2] != self._source_identity[:2]:
                _fail("sandbox_source_mount_mismatch")
        finally:
            os.close(actual_source)
        for target, descriptor, identity, _digest_value in self._runtime:
            actual = self._open_keeper_path(target, directory=stat.S_ISDIR(identity[2]))
            try:
                if _fd_identity(actual) != identity or _fd_identity(descriptor) != identity:
                    _fail("sandbox_runtime_mount_mismatch")
            finally:
                os.close(actual)
        self._check_runtime_alias_objects()
        if self._null_fd is not None:
            actual = self._open_keeper_path("/dev/null", directory=False)
            try:
                info = os.fstat(actual)
                if (not stat.S_ISCHR(info.st_mode) or info.st_rdev != os.makedev(1, 3)
                        or _fd_identity(actual) != self._null_identity
                        or _fd_identity(self._null_fd) != self._null_identity):
                    _fail("sandbox_null_device_changed")
            finally:
                os.close(actual)
        for target, budget in (("/", self.profile.root_bytes),
                               ("/fleet/home", dict(self.profile.writable_budgets)["home"]),
                               ("/fleet/tmp", dict(self.profile.writable_budgets)["temp"]),
                               ("/fleet/source/.pytest_cache", dict(self.profile.writable_budgets)["cache"]),
                               ("/fleet/source/.fleet-workflow-results.xml", dict(self.profile.writable_budgets)["junit"])):
            fd = self._open_keeper_path(target, directory=target != "/fleet/source/.fleet-workflow-results.xml")
            try:
                self._check_tmpfs(fd, budget)
            finally:
                os.close(fd)

    def _check_runtime_alias_objects(self) -> None:
        if not self._runtime_aliases:
            return
        if self._observer is None:
            _fail("sandbox_observer_missing")
        for alias, expected in self._runtime_aliases:
            try:
                observed = os.readlink(f"root/{alias.lstrip('/')}", dir_fd=self._observer.fileno())
            except OSError as exc:
                raise SandboxControllerError("sandbox_runtime_alias_changed") from exc
            if observed != expected:
                _fail("sandbox_runtime_alias_changed")

    @staticmethod
    def _check_tmpfs(descriptor: int, budget: int) -> None:
        keeper._require_filesystem(descriptor, _TMPFS_MAGIC)
        observed = os.fstatvfs(descriptor)
        # tmpfs rounds to page-sized blocks. The configured quota must be
        # exactly the rounded bound, and inode exhaustion must be finite.
        if (observed.f_frsize < 1 or observed.f_blocks < 1
                or observed.f_frsize * observed.f_blocks != (
                    (budget + observed.f_frsize - 1) // observed.f_frsize) * observed.f_frsize
                or not 1 <= observed.f_files <= 1024):
            _fail("sandbox_tmpfs_capacity_or_inode_invalid")

    def _check_security_and_network(self, observation: keeper.KeeperProcObservation) -> None:
        if observation.status.no_new_privs != 1 or observation.status.seccomp != 2 or observation.status.seccomp_filters < 1:
            _fail("sandbox_security_status_invalid")
        proc_fd = self._observer.fileno()
        net_fd = os.open("net", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=proc_fd)
        try:
            dev = _read_file_at(net_fd, "dev")
            lines = dev.decode("ascii", "strict").splitlines()
            names = [line.split(":", 1)[0].strip() for line in lines[2:] if ":" in line]
            if names != ["lo"]:
                _fail("sandbox_network_interface_invalid")
            if len(_read_file_at(net_fd, "route").splitlines()) > 1:
                _fail("sandbox_network_route_present")
            _require_no_ipv6_routes(_read_file_at(net_fd, "ipv6_route"))
        finally:
            os.close(net_fd)

    def _read_cgroup_control(self, name: str) -> str:
        descriptor = os.open(name, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=self._cgroup.fileno())
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                _fail("sandbox_cgroup_control_invalid")
            raw = os.read(descriptor, 64 * 1024 + 1)
            if len(raw) > 64 * 1024:
                _fail("sandbox_cgroup_control_large")
            return raw.decode("ascii", "strict")
        finally:
            os.close(descriptor)

    def _check_cgroup_limits(self) -> None:
        expected = {"memory.max": str(self.profile.limits.memory_bytes), "memory.swap.max": "0",
                    "pids.max": str(self.profile.limits.process_count),
                    "cpu.max": f"{max(1_000, min(self.profile.limits.cpu_seconds * 1_000, 1_000_000))} 1000000"}
        for name, value in expected.items():
            if self._read_cgroup_control(name).strip() != value:
                _fail("sandbox_cgroup_limit_changed")

    def _observe_kernel(self) -> keeper.KeeperProcObservation:
        if self._helper is None or self._helper.poll() is not None or self._observer is None:
            _fail("sandbox_keeper_not_ready")
        if self._cgroup is None or self._cgroup.uncertain:
            _fail("sandbox_cgroup_uncertain")
        if self._root is None or self._root_fd is None:
            _fail("sandbox_root_authority_missing")
        self._root.assert_current()
        if self._source_fd is None or _fd_identity(self._source_fd) != self._source_identity:
            _fail("sandbox_source_identity_changed")
        source_digest, source_entries = _tree_digest(self._source_fd, content=True)
        if source_digest != self._source_digest or source_entries != self._source_entries:
            _fail("sandbox_source_changed")
        runtime_facts = []
        for target, descriptor, identity, expected_digest in self._runtime:
            if _fd_identity(descriptor) != identity:
                _fail("sandbox_runtime_identity_changed")
            digest_value = _runtime_content_digest(descriptor,
                target=target, allowed_roots=self._runtime_allowed_roots())
            if digest_value != expected_digest:
                _fail("sandbox_runtime_changed")
            runtime_facts.append([target, list(identity), digest_value])
        if _digest({"mounts": runtime_facts,
                    "aliases": [list(item) for item in self._runtime_aliases]}) != self._runtime_digest:
            _fail("sandbox_runtime_changed")
        self._check_cgroup_limits()
        observation = self._observer.observe()
        self._check_mount_objects()
        self._check_security_and_network(observation)
        self._observation = observation
        self._observation_digest = observation.digest
        return observation

    def fileno(self) -> int:
        with self._lifecycle_lock:
            if self._closed or self._cgroup is None:
                _fail("sandbox_controller_closed")
            return self._cgroup.fileno()

    @property
    def scope_id(self) -> str:
        return self._scope_id

    @property
    def root_authority(self) -> object:
        """Return the exact root authority retained at acquisition time.

        The object identity is part of the controller boundary.  Consumers
        must compare this value with their caller-owned root object and may not
        reconstruct a root from its path or serialized identity.
        """
        with self._lifecycle_lock:
            with self._state_lock:
                if self._closed:
                    _fail("sandbox_controller_closed")
                if self._fenced or self._uncertain:
                    _fail("sandbox_root_authority_unavailable")
            if self._root is None:
                _fail("sandbox_root_authority_missing")
            return self._root

    @property
    def uncertain(self) -> bool:
        return self._uncertain

    def observe(self) -> object:
        with self._lifecycle_lock:
            with self._state_lock:
                if self._closed:
                    _fail("sandbox_controller_closed")
            try:
                return self._observe_kernel()
            except Exception as exc:
                with self._state_lock:
                    self._uncertain = True
                    self._fenced = True
                raise SandboxControllerError("sandbox_observation_uncertain", retained_controller=self) from exc

    def _slot_facts_locked(self) -> LinuxSandboxSlotFacts:
        """Build facts while the lifecycle lock is held by the caller."""
        with self._state_lock:
            if self._closed:
                _fail("sandbox_controller_closed")
            if self._fenced or self._uncertain:
                _fail("sandbox_slot_facts_unavailable")
        if (self._root is None or self._root_fd is None or self._source_fd is None
                or self._observer is None or self._helper is None
                or self._cgroup is None or self._cgroup.uncertain
                or not self._runtime or self._control is None):
            _fail("sandbox_slot_facts_unavailable")
        if self._helper.poll() is not None:
            _fail("sandbox_slot_facts_unavailable")
        if (self._launcher_digest is None or self._runtime_digest is None
                or self._control_digest is None or self._source_digest is None
                or self._source_identity is None):
            _fail("sandbox_slot_facts_unavailable")
        try:
            observation = self._observe_kernel()
            if self._root is None:
                _fail("sandbox_root_authority_missing")
            namespace_digest = _digest([
                "linux-sandbox-namespace-v1",
                observation.boot_id,
                [item.payload() for item in observation.namespaces],
                [item.payload() for item in observation.observer_namespaces],
            ])
            facts = LinuxSandboxSlotFacts(
                self._scope_id, observation.boot_id, namespace_digest,
                self._launcher_digest, self.profile.digest,
                self._runtime_digest, self._control_digest,
                self.profile.limits,
            )
            with self._state_lock:
                if self._closed or self._fenced or self._uncertain:
                    _fail("sandbox_slot_facts_unavailable")
            return facts
        except SandboxControllerError:
            raise
        except Exception as exc:
            with self._state_lock:
                self._uncertain = True
                self._fenced = True
            raise SandboxControllerError("sandbox_slot_facts_unavailable",
                retained_controller=self) from exc

    def slot_facts(self) -> LinuxSandboxSlotFacts:
        """Re-observe and return the fixed-test slot facts owned by this controller.

        This method deliberately does not accept a path, digest, or DTO from a
        caller.  It is the only source used by the Node slot adapter for the
        boot, namespace, launcher, runtime, control-domain and resource-limit
        fields.  A controller that has not completed its real Linux setup is
        rejected before any slot observation can be constructed.
        """
        with self._lifecycle_lock:
            return self._slot_facts_locked()

    def retained_slot_snapshot(self) -> LinuxSandboxRetainedSlotSnapshot:
        """Return a stable two-observation snapshot under one lifecycle lock."""
        with self._lifecycle_lock:
            with self._state_lock:
                if self._closed or self._fenced or self._uncertain:
                    _fail("sandbox_slot_facts_unavailable")
            root = self._root
            if root is None:
                _fail("sandbox_root_authority_missing")
            root.assert_current()
            root_identity = root.identity
            descriptor_identity = _fd_identity(self.fileno())
            first = self._slot_facts_locked()
            second = self._slot_facts_locked()
            root.assert_current()
            if (first != second or self._root is not root
                    or root.identity != root_identity
                    or _fd_identity(self.fileno()) != descriptor_identity):
                _fail("sandbox_slot_authority_changed")
            return LinuxSandboxRetainedSlotSnapshot(
                root, root_identity, descriptor_identity, first)

    def _execute_kernel(self) -> FixedTestProcessResult:
        if self._control is None:
            _fail("sandbox_control_unavailable")
        with self._control_lock:
            command = _canonical({"op": "execute", "profile_digest": self.profile.digest})
            # Serialize explicit stop requests with the send boundary. A stop
            # before this point cannot claim that a recipe was started.
            with self._state_lock:
                if self._fenced or self._uncertain:
                    _fail("sandbox_execution_fenced")
                if self._control.send(command) != len(command):
                    _fail("sandbox_execution_send_incomplete")
                self._execute_sent = True
            raw, credentials = _recv_packet(self._control, self.profile.limits.timeout_seconds + 2)
            if credentials[0] != self._credential_pid:
                _fail("sandbox_execution_sender_invalid")
            header = _json_packet(raw)
            _raise_keeper_error(header, "sandbox_keeper_execution_failed")
            required = {"type", "returncode", "lengths", "sha256", "profile_digest"}
            if set(header) != required or header["type"] != "result" or header["profile_digest"] != self.profile.digest:
                _fail("sandbox_execution_receipt_invalid")
            if type(header["returncode"]) is not int or not -(1 << 31) <= header["returncode"] <= (1 << 31) - 1:
                _fail("sandbox_execution_receipt_invalid")
            lengths = header["lengths"]
            hashes = header["sha256"]
            if (type(lengths) is not list or len(lengths) != 3 or type(hashes) is not list or len(hashes) != 3
                    or any(type(length) is not int for length in lengths)
                    or not 0 <= lengths[0] <= _MAX_OUTPUT or not 0 <= lengths[1] <= _MAX_OUTPUT
                    or not 1 <= lengths[2] <= _MAX_JUNIT
                    or any(type(value) is not str or len(value) != 64 for value in hashes)):
                _fail("sandbox_execution_receipt_invalid")
            parts: list[bytes] = []
            for index, length in enumerate(lengths):
                packet, credentials = _recv_packet(self._control, 5)
                if credentials[0] != self._credential_pid or len(packet) != length + 1 or packet[:1] != bytes([index]):
                    _fail("sandbox_execution_part_invalid")
                payload = packet[1:]
                if hashlib.sha256(payload).hexdigest() != hashes[index]:
                    _fail("sandbox_execution_digest_invalid")
                parts.append(payload)
            return FixedTestProcessResult(header["returncode"], parts[0], parts[1], parts[2])

    def execute(self) -> FixedTestProcessResult:
        # Hold the lifecycle lock while the helper uses retained descriptors;
        # confirm/release therefore cannot close or replace them underneath an
        # in-flight execution.  stop() deliberately does not take this lock.
        with self._lifecycle_lock:
            with self._state_lock:
                if self._closed or self._fenced or self._uncertain:
                    _fail("sandbox_execution_unavailable")
                if not self._source_sealed:
                    _fail("sandbox_source_not_sealed")
                if self._attempted:
                    _fail("sandbox_execution_already_attempted")
                self._attempted = True
                self._execution_active = True
            awaiting_result = False
            try:
                self._observe_kernel()
                with self._state_lock:
                    if self._fenced or self._uncertain:
                        _fail("sandbox_execution_fenced")
                awaiting_result = True
                result = self._execute_kernel()
                awaiting_result = False
                self._observe_kernel()
                with self._state_lock:
                    if self._fenced or self._uncertain or self._stop_reason is not None:
                        _fail("sandbox_execution_fenced")
                    self._execution_active = False
                    return result
            except Exception as exc:
                with self._state_lock:
                    # Only loss of the original control stream after our
                    # explicit request is a candidate interruption. Malformed
                    # packets, wrong senders/digests and unrelated observation
                    # errors remain unknown even if cancellation races them.
                    self._stopped_interruption = bool(
                        awaiting_result and self._stop_reason is not None and self._execute_sent
                        and isinstance(exc, SandboxControllerError)
                        and exc.code == "sandbox_protocol_eof")
                    self._uncertain = True
                    self._fenced = True
                raise SandboxControllerError("sandbox_execution_uncertain", retained_controller=self) from exc
            finally:
                with self._state_lock:
                    self._execution_active = False

    def request_stop(self, reason: str) -> None:
        """Stop this in-flight recipe through its original cgroup authority."""
        with self._state_lock:
            if (type(reason) is not str or reason not in {"cancel", "timeout"}
                    or self._closed or self._uncertain or self._fenced
                    or not self._execution_active or not self._execute_sent
                    or self._stop_reason is not None):
                _fail("sandbox_stop_request_unavailable")
            self._stop_reason = reason
        self.stop()
        with self._state_lock:
            self._stop_request_completed = True

    def confirm_stopped_execution(self) -> StoppedExecutionEvidence:
        """Issue once, after execution unwinds and original kernel closure."""
        with self._lifecycle_lock:
            with self._state_lock:
                if (self._closed or self._execution_active or not self._execute_sent
                        or not self._stop_request_completed or not self._stopped_interruption
                        or self._stop_reason not in {"cancel", "timeout"}):
                    _fail("sandbox_stopped_execution_unavailable")
            closure = self.confirm_closed()
            if self._stopped_evidence is None:
                evidence = StoppedExecutionEvidence(self._stop_reason, self._scope_id, closure)
                self._stopped_evidence = evidence
                self._stopped_snapshot = (evidence.reason, evidence.scope_id,
                    self._snapshot(closure))
            self.validate_stopped_execution(self._stopped_evidence)
            return self._stopped_evidence

    def validate_stopped_execution(self, evidence: StoppedExecutionEvidence) -> None:
        with self._lifecycle_lock:
            if (self._closed or type(evidence) is not StoppedExecutionEvidence
                    or evidence is not self._stopped_evidence
                    or evidence.closure is not self._closure_identity
                    or evidence.closure is not self._closure
                    or self._stopped_snapshot != (evidence.reason, evidence.scope_id,
                        self._snapshot(evidence.closure))
                    or self._closure_snapshot != self._snapshot(evidence.closure)):
                _fail("sandbox_stopped_execution_evidence_invalid")

    def stop(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            # A retained materialization descriptor is an outstanding write
            # capability into the owned source root.  Stopping the keeper
            # cannot make that capability disappear, so closure must wait for
            # the exact caller-owned handle to close first.  Failing before
            # fencing keeps the original domain recoverable by that handle.
            if self._materialization_open is not None:
                _fail("sandbox_materialization_handle_open")
            self._fenced = True
        try:
            self._recover_cgroup()
            # Kill through the original cgroup authority before any socket
            # serialization. A runner may hold the result lock indefinitely.
            if self._cgroup is not None:
                self._cgroup.stop()
            elif self._cgroup_recovery is not None or self._launch_attempted:
                _fail("sandbox_cgroup_missing")
            with self._state_lock:
                self._uncertain = False
        except Exception as exc:
            with self._state_lock:
                self._uncertain = True
            raise SandboxControllerError("sandbox_stop_unconfirmed", retained_controller=self) from exc

    def _confirm_kernel_closed(self) -> tuple[object, ...]:
        self._recover_cgroup()
        cgroup_key: object = ["no-cgroup-created"]
        if self._cgroup is not None:
            cgroup_evidence = self._cgroup.confirm_closed()
            cgroup_key = self._cgroup._evidence_tuple(cgroup_evidence)
        elif self._cgroup_recovery is not None or self._launch_attempted:
            _fail("sandbox_closure_authority_missing")
        if self._keeper_pid is not None:
            if self._pidfd is None and self._closure_facts is None:
                # pidfd acquisition itself can fail after a keeper exists.
                # The retained proc-directory FD is an independent identity
                # reference: disappearance or the same process's zombie
                # state is checked only after full cgroup closure/reaping.
                if self._kernel_proc_fd is None or self._kernel_start_time is None:
                    _fail("sandbox_pidfd_unavailable")
                try:
                    process = keeper.parse_proc_stat(_read_file_at(self._kernel_proc_fd, "stat"))
                except FileNotFoundError:
                    process = None
                if process is not None and ((process.pid, process.start_time) != (
                        self._keeper_pid, self._kernel_start_time) or process.state not in {"Z", "X", "x"}):
                    _fail("sandbox_keeper_survives")
            if self._pidfd is not None and not select.select([self._pidfd], [], [], 0)[0]:
                _fail("sandbox_keeper_survives")
        if self._helper is not None:
            try:
                self._helper.wait(timeout=0)
            except subprocess.TimeoutExpired as exc:
                raise SandboxControllerError("sandbox_helper_survives") from exc
            if self._helper.poll() is None:
                _fail("sandbox_closure_unconfirmed")
        if self._closure_facts is None:
            if self._root is not None:
                self._root.assert_current()
            if self._source_fd is not None and self._source_digest is not None:
                source_digest, entries = _tree_digest(self._source_fd, content=True)
                if source_digest != self._source_digest or entries != self._source_entries:
                    _fail("sandbox_source_changed")
            if self._null_fd is not None:
                null = os.fstat(self._null_fd)
                if (not stat.S_ISCHR(null.st_mode) or null.st_rdev != os.makedev(1, 3)
                        or _fd_identity(self._null_fd) != self._null_identity):
                    _fail("sandbox_null_device_changed")
            runtime_facts = []
            for target, descriptor, identity, expected_digest in self._runtime:
                if _fd_identity(descriptor) != identity:
                    _fail("sandbox_runtime_changed")
                if expected_digest:
                    digest_value = _runtime_content_digest(descriptor,
                        target=target, allowed_roots=self._runtime_allowed_roots())
                    if digest_value != expected_digest:
                        _fail("sandbox_runtime_changed")
                runtime_facts.append([target, list(identity), expected_digest])
            if self._runtime_digest is not None and self._runtime and _digest({
                    "mounts": runtime_facts,
                    "aliases": [list(item) for item in self._runtime_aliases],
            }) != self._runtime_digest:
                _fail("sandbox_runtime_changed")
            process_digest = _digest([self._keeper_pid, self._helper.pid if self._helper else None,
                self._observation.process.payload() if self._observation else None,
                [item.payload() for item in self._observation.namespaces] if self._observation else []])
            resource_digest = _digest([self._control_digest, self._source_digest, self._source_identity,
                self._runtime_digest, runtime_facts, self._scratch_identity, self._null_identity])
            self._closure_facts = (_digest(cgroup_key), process_digest, resource_digest)
        # No process remains. Drop all retained namespace/root references;
        # each successful close updates ownership before proceeding.
        if self._observer is not None:
            self._observer.close_observation_handles()
            self._observer = None
        self._close_owned_observation_fds()
        if self._control is not None:
            self._control.close()
            self._control = None
        if self._helper is not None:
            for stream in (self._helper.stdin, self._helper.stdout, self._helper.stderr):
                if stream is not None:
                    stream.close()
        return self._closure_facts

    def _close_owned_observation_fds(self) -> None:
        for attr in ("_source_fd", "_root_fd", "_pidfd", "_kernel_proc_fd", "_null_fd"):
            descriptor = getattr(self, attr)
            if descriptor is not None:
                os.close(descriptor)
                setattr(self, attr, None)
        while self._runtime:
            os.close(self._runtime[0][1])
            self._runtime.pop(0)

    def confirm_closed(self) -> SandboxClosureEvidence:
        with self._lifecycle_lock:
            with self._state_lock:
                if self._materialization_open is not None:
                    _fail("sandbox_materialization_handle_open")
                if self._closure is not None:
                    if self._closure is not self._closure_identity or self._closure_snapshot != self._snapshot(self._closure):
                        _fail("sandbox_closure_evidence_changed")
                    return self._closure
                if not self._fenced:
                    _fail("sandbox_closure_required")
            try:
                cgroup_digest, process_digest, resource_digest = self._confirm_kernel_closed()
                evidence = SandboxClosureEvidence(self._scope_id, cgroup_digest,
                    self._observation_digest or _digest(["no-execution-observation"]), process_digest, resource_digest)
                with self._state_lock:
                    self._closure = evidence
                    self._closure_identity = evidence
                    self._closure_snapshot = self._snapshot(evidence)
                    self._uncertain = False
                return evidence
            except Exception as exc:
                with self._state_lock:
                    self._uncertain = True
                raise SandboxControllerError("sandbox_closure_unconfirmed", retained_controller=self) from exc

    @staticmethod
    def _snapshot(evidence: SandboxClosureEvidence) -> tuple[object, ...]:
        return (evidence.scope_id, evidence.cgroup_digest, evidence.observation_digest,
                evidence.process_digest, evidence.resource_digest)

    def _release_kernel(self) -> None:
        if self._scratch_fd is not None:
            os.close(self._scratch_fd)
            self._scratch_fd = None
        if self._scratch_name is not None:
            current = os.stat(self._scratch_name, dir_fd=self._parent_fd, follow_symlinks=False)
            if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != self._scratch_identity:
                _fail("sandbox_scratch_identity_changed")
            os.rmdir(self._scratch_name, dir_fd=self._parent_fd)
            self._scratch_name = None
        if self._control is not None:
            self._control.close()
            self._control = None
        if self._parent_fd is not None:
            os.close(self._parent_fd)
            self._parent_fd = None

    def release(self) -> None:
        with self._lifecycle_lock:
            with self._state_lock:
                if self._closed:
                    return
                if self._materialization_open is not None:
                    _fail("sandbox_materialization_handle_open")
                evidence = self._closure
                if evidence is None or evidence is not self._closure_identity or self._closure_snapshot != self._snapshot(evidence):
                    _fail("sandbox_closure_required")
            try:
                self._release_kernel()
                if self._cgroup is not None:
                    self._cgroup.release()
                with self._state_lock:
                    self._closed = True
                    self._uncertain = False
            except Exception as exc:
                with self._state_lock:
                    self._uncertain = True
                raise SandboxControllerError("sandbox_release_unconfirmed", retained_controller=self,
                    retained_authority=self._cgroup_recovery) from exc


__all__ = ["FixedTestControllerProfile", "FixedTestProcessResult", "LinuxSandboxController",
           "LinuxSandboxRetainedSlotSnapshot", "LinuxSandboxSlotFacts", "SandboxClosureEvidence", "SandboxControllerError",
           "SourceMaterializationHandle", "StoppedExecutionEvidence"]
