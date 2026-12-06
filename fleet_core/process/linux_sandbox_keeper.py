"""Bounded facts from a retained Linux keeper proc directory.

This is an observation seam, not a sandbox controller. It creates no process,
mount or cgroup, verifies no disk quota or seccomp program, and grants no
execution, qualification, stop, closure or resource-release authority.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import stat
import sys
import threading
import unicodedata
from dataclasses import dataclass

MAX_PROC_READ = 64 * 1024
MAX_MOUNTS = 256
MAX_PATH_BYTES = 4096
MAX_MANIFEST_BYTES = 256 * 1024
_MAX_INTEGER = (1 << 63) - 1
_NAMESPACES = ("user", "mnt", "pid", "net")
_BOOT_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
_PROCFSMAGIC = 0x9FA0
_NSFSMAGIC = 0x6E736673
_NAMESPACE_TYPES = {"user": 0x10000000, "mnt": 0x00020000, "pid": 0x20000000, "net": 0x40000000}


class KeeperObservationError(ValueError):
    """Failure retains the original observation descriptors, if acquired."""

    def __init__(self, code: str, *, retained_observer: RetainedKeeperProcObserver | None = None):
        self.code = code
        self.retained_observer = retained_observer
        self.uncertain = retained_observer is not None
        super().__init__(code)


def _fail(code: str) -> None:
    raise KeeperObservationError(code)


def _integer(value: object, *, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= _MAX_INTEGER:
        _fail("keeper_integer_invalid")
    return value


def _decimal(value: str, *, minimum: int = 0, maximum: int = _MAX_INTEGER, signed: bool = False) -> int:
    pattern = r"(?:0|[1-9][0-9]*)" if not signed else r"(?:0|-?[1-9][0-9]*)"
    if type(value) is not str or re.fullmatch(pattern, value) is None or len(value) > 20:
        _fail("keeper_decimal_invalid")
    number = int(value)
    if not (minimum <= number <= maximum):
        _fail("keeper_decimal_invalid")
    return number


def _text(raw: bytes) -> str:
    if type(raw) is not bytes or not raw or len(raw) > MAX_PROC_READ or not raw.endswith(b"\n"):
        _fail("keeper_proc_input_invalid")
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise KeeperObservationError("keeper_proc_input_invalid") from exc
    if "\x00" in text or "\r" in text:
        _fail("keeper_proc_input_invalid")
    return text


def _canonical(value: object) -> bytes:
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise KeeperObservationError("keeper_snapshot_invalid") from exc


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _path(value: str) -> str:
    if (type(value) is not str or not value.startswith("/") or "\\" in value
            or len(value.encode("utf-8")) > MAX_PATH_BYTES
            or any(unicodedata.category(char) in {"Cc", "Cs"} for char in value)):
        _fail("keeper_path_invalid")
    if value != "/" and (value.endswith("/") or any(part in {"", ".", ".."} for part in value[1:].split("/"))):
        _fail("keeper_path_invalid")
    return value


def _kernel_path(value: str) -> str:
    # mountinfo escapes exactly space, tab, newline and backslash. Decode the
    # kernel grammar first; the canonical-path contract rejects control chars
    # and backslashes, as well as invented slash or traversal escapes.
    escapes = {"040": " ", "011": "\t", "012": "\n", "134": "\\"}
    result: list[str] = []
    index = 0
    while index < len(value):
        if value[index] == "\\":
            code = value[index + 1:index + 4]
            if code not in escapes:
                _fail("keeper_mount_escape_invalid")
            result.append(escapes[code])
            index += 4
        else:
            result.append(value[index])
            index += 1
    return _path("".join(result))


@dataclass(frozen=True, slots=True)
class ProcStat:
    pid: int
    comm: str
    state: str
    start_time: int
    numeric_fields: tuple[int, ...]

    def payload(self) -> list[object]:
        return [self.pid, self.comm, self.state, self.start_time, list(self.numeric_fields)]


def parse_proc_stat(raw: bytes) -> ProcStat:
    text = _text(raw)
    if text.count("\n") != 1:
        _fail("keeper_stat_invalid")
    # comm may itself contain spaces and ')'. The kernel's final ') ' is the
    # only delimiter before the one-letter state and numeric field tail.
    left, right = text.find(" ("), text.rfind(") ")
    if left < 1 or right <= left + 2:
        _fail("keeper_stat_invalid")
    pid = _decimal(text[:left], minimum=1)
    comm = text[left + 2:right]
    tail = text[right + 2:-1].split(" ")
    if (not comm or len(comm.encode("utf-8")) > 4096
            or any(unicodedata.category(char) in {"Cc", "Cs"} for char in comm)
            or len(tail) != 50 or tail[0] not in {"R", "S", "D", "Z", "T", "t", "X", "x", "K", "W", "P", "I"}):
        _fail("keeper_stat_invalid")
    # Kernel stat mixes signed long/int fields with unsigned long/u64 fields.
    # In particular rsslim may be ULONG_MAX, not the signed integer ceiling.
    signed_fields = {4, 5, 6, 7, 8, 16, 17, 18, 19, 20, 21, 24, 38, 39, 44, 52}
    numbers = tuple(_decimal(item, minimum=-(1 << 63) if index in signed_fields else 0,
        maximum=_MAX_INTEGER if index in signed_fields else (1 << 64) - 1,
        signed=index in signed_fields) for index, item in enumerate(tail[1:], start=4))
    _integer(numbers[18], minimum=1)
    return ProcStat(pid, comm, tail[0], numbers[18], numbers)


_STATUS_FIELDS = frozenset({
    "Name", "Umask", "State", "Tgid", "Ngid", "Pid", "PPid", "TracerPid", "Uid", "Gid", "FDSize", "Groups",
    "NStgid", "NSpid", "NSpgid", "NSsid", "Kthread", "VmPeak", "VmSize", "VmLck", "VmPin", "VmHWM", "VmRSS",
    "RssAnon", "RssFile", "RssShmem", "VmData", "VmStk", "VmExe", "VmLib", "VmPTE", "VmSwap", "HugetlbPages",
    "CoreDumping", "THP_enabled", "untag_mask", "Threads", "SigQ", "SigPnd", "ShdPnd", "SigBlk", "SigIgn",
    "SigCgt", "CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb", "NoNewPrivs", "Seccomp", "Seccomp_filters",
    "Speculation_Store_Bypass", "SpeculationIndirectBranch", "Cpus_allowed", "Cpus_allowed_list",
    "Mems_allowed", "Mems_allowed_list", "voluntary_ctxt_switches", "nonvoluntary_ctxt_switches",
    "x86_Thread_features", "x86_Thread_features_locked",
})
_CAPS = ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")


@dataclass(frozen=True, slots=True)
class ProcStatus:
    pid: int
    tgid: int
    uids: tuple[int, ...]
    gids: tuple[int, ...]
    threads: int
    no_new_privs: int
    seccomp: int
    seccomp_filters: int
    capabilities: tuple[int, ...]
    fields: tuple[tuple[str, str], ...]

    def payload(self) -> list[object]:
        return [self.pid, self.tgid, list(self.uids), list(self.gids), self.threads,
                self.no_new_privs, self.seccomp, self.seccomp_filters,
                list(self.capabilities), [list(item) for item in self.fields]]


def parse_proc_status(raw: bytes) -> ProcStatus:
    fields: dict[str, str] = {}
    for line in _text(raw)[:-1].split("\n"):
        if ":" not in line:
            _fail("keeper_status_invalid")
        key, value = line.split(":", 1)
        if key not in _STATUS_FIELDS or key in fields or not value.startswith(("\t", " ")):
            _fail("keeper_status_invalid")
        value = value.strip(" \t")
        if any(unicodedata.category(char) in {"Cc", "Cs"} and char != "\t" for char in value):
            _fail("keeper_status_invalid")
        fields[key] = value
    required = {"Name", "Pid", "Tgid", "TracerPid", "Uid", "Gid", "Threads",
                "NoNewPrivs", "Seccomp", "Seccomp_filters", *_CAPS}
    if not required.issubset(fields):
        _fail("keeper_status_invalid")
    pid, tgid = (_decimal(fields[key], minimum=1) for key in ("Pid", "Tgid"))
    ids = []
    for key in ("Uid", "Gid"):
        values = fields[key].split()
        if len(values) != 4:
            _fail("keeper_status_invalid")
        ids.append(tuple(_decimal(value) for value in values))
    caps = []
    for key in _CAPS:
        if re.fullmatch(r"[0-9a-f]{16}", fields[key]) is None:
            _fail("keeper_status_invalid")
        caps.append(int(fields[key], 16))
    nnp, seccomp, filters, threads = (_decimal(fields[key]) for key in (
        "NoNewPrivs", "Seccomp", "Seccomp_filters", "Threads"))
    if (pid != tgid or _decimal(fields["TracerPid"]) != 0 or nnp != 1 or seccomp != 2
            or filters < 1 or threads < 1 or any(caps)):
        _fail("keeper_security_status_unsafe")
    return ProcStatus(pid, tgid, ids[0], ids[1], threads, nnp, seccomp, filters,
                      tuple(caps), tuple(sorted(fields.items())))


def parse_proc_cgroup(raw: bytes) -> str:
    text = _text(raw)
    if text.count("\n") != 1 or not text.startswith("0::"):
        _fail("keeper_cgroup_invalid")
    return _path(text[3:-1])


def parse_namespace_link(name: str, value: str) -> int:
    if name not in _NAMESPACES or type(value) is not str or len(value) > 128:
        _fail("keeper_namespace_invalid")
    match = re.fullmatch(re.escape(name) + r":\[([1-9][0-9]*)\]", value)
    if match is None:
        _fail("keeper_namespace_invalid")
    return _decimal(match[1], minimum=1)


_FLAGS = frozenset({
    "ro", "rw", "nosuid", "suid", "nodev", "dev", "noexec", "exec", "relatime", "norelatime", "noatime",
    "atime", "strictatime", "nodiratime", "diratime", "lazytime", "nolazytime", "sync", "async", "dirsync",
    "mand", "nomand", "iversion", "noiversion", "silent", "loud", "seclabel", "inode64", "discard", "nodiscard",
    "acl", "noacl", "user_xattr", "nouser_xattr", "barrier", "nobarrier", "data=ordered", "data=writeback",
    "data=journal", "errors=remount-ro", "errors=continue", "errors=panic", "huge=never", "huge=always",
    "huge=within_size", "huge=advise", "noswap",
})
_FILESYSTEMS = frozenset({"tmpfs", "ramfs", "ext4", "xfs", "btrfs", "squashfs", "proc", "sysfs", "devpts", "devtmpfs", "cgroup2"})


def _options(value: str) -> tuple[str, ...]:
    values = value.split(",")
    if not values or len(values) > 64 or len(set(values)) != len(values):
        _fail("keeper_mount_options_invalid")
    for item in values:
        if item in _FLAGS:
            continue
        if re.fullmatch(r"(?:size|nr_inodes)=(?:0|[1-9][0-9]*)(?:[kKmMgG%])?", item):
            continue
        if re.fullmatch(r"(?:uid|gid|commit|barrier|max|max_read|ptmxmode|mode)=[0-9]{1,20}", item):
            continue
        _fail("keeper_mount_options_invalid")
    if ("ro" in values) == ("rw" in values):
        _fail("keeper_mount_options_invalid")
    for yes, no in (("suid", "nosuid"), ("dev", "nodev"), ("exec", "noexec"), ("sync", "async")):
        if yes in values and no in values:
            _fail("keeper_mount_options_invalid")
    return tuple(sorted(values))


@dataclass(frozen=True, slots=True)
class MountInfo:
    mount_id: int
    parent_id: int
    device_major: int
    device_minor: int
    root: str
    target: str
    options: tuple[str, ...]
    optional_fields: tuple[str, ...]
    filesystem: str
    source: str
    super_options: tuple[str, ...]

    @property
    def writable(self) -> bool:
        return "rw" in self.options

    def __post_init__(self) -> None:
        for value in (self.mount_id, self.parent_id):
            _integer(value, minimum=1)
        for value in (self.device_major, self.device_minor):
            _integer(value)
        _path(self.root)
        _path(self.target)
        if (type(self.options) is not tuple or type(self.super_options) is not tuple
                or _options(",".join(self.options)) != self.options
                or _options(",".join(self.super_options)) != self.super_options
                or type(self.optional_fields) is not tuple
                or any(type(item) is not str or not (
                    item == "unbindable" or re.fullmatch(r"(?:shared|master|propagate_from):[1-9][0-9]*", item)
                ) for item in self.optional_fields)
                or self.filesystem not in _FILESYSTEMS or type(self.source) is not str
                or not self.source or len(self.source.encode("utf-8")) > MAX_PATH_BYTES
                or any(unicodedata.category(char) in {"Cc", "Cs"} for char in self.source)):
            _fail("keeper_mount_invalid")

    def payload(self) -> list[object]:
        self.__post_init__()
        return [self.mount_id, self.parent_id, self.device_major, self.device_minor,
                self.root, self.target, list(self.options), list(self.optional_fields),
                self.filesystem, self.source, list(self.super_options)]


def parse_mountinfo(raw: bytes) -> tuple[MountInfo, ...]:
    lines = _text(raw)[:-1].split("\n")
    if len(lines) > MAX_MOUNTS:
        _fail("keeper_mount_limit")
    mounts = []
    for line in lines:
        fields = line.split(" ")
        if fields.count("-") != 1 or any(not value for value in fields):
            _fail("keeper_mount_invalid")
        separator = fields.index("-")
        if separator < 6 or len(fields) != separator + 4:
            _fail("keeper_mount_invalid")
        device = fields[2].split(":")
        if len(device) != 2:
            _fail("keeper_mount_invalid")
        source = fields[-2]
        if source.startswith("/"):
            source = _kernel_path(source)
        elif "\\" in source:
            _fail("keeper_mount_escape_invalid")
        mounts.append(MountInfo(_decimal(fields[0], minimum=1), _decimal(fields[1], minimum=1),
            _decimal(device[0]), _decimal(device[1]), _kernel_path(fields[3]), _kernel_path(fields[4]),
            _options(fields[5]), tuple(fields[6:separator]), fields[-3], source, _options(fields[-1])))
    _unique_mounts(tuple(mounts))
    return tuple(sorted(mounts, key=lambda item: item.mount_id))


def _unique_mounts(mounts: tuple[MountInfo, ...]) -> None:
    if not mounts or len(mounts) > MAX_MOUNTS or any(type(item) is not MountInfo for item in mounts):
        _fail("keeper_mount_invalid")
    for item in mounts:
        item.__post_init__()
    if len({item.mount_id for item in mounts}) != len(mounts) or len({item.target for item in mounts}) != len(mounts):
        _fail("keeper_mount_duplicate")
    by_id = {item.mount_id: item for item in mounts}
    roots = [item for item in mounts if item.target == "/"]
    if len(roots) != 1 or roots[0].parent_id in by_id:
        _fail("keeper_mount_parent_invalid")
    root = roots[0]
    for item in mounts:
        seen = set()
        current = item
        while current != root:
            if current.mount_id in seen or current.parent_id not in by_id:
                _fail("keeper_mount_parent_invalid")
            seen.add(current.mount_id)
            parent = by_id[current.parent_id]
            if parent.target != "/" and not current.target.startswith(parent.target + "/"):
                _fail("keeper_mount_parent_invalid")
            current = parent


@dataclass(frozen=True, slots=True)
class ExpectedMount:
    mount: MountInfo
    role: str
    writable_bytes: int | None = None

    def __post_init__(self) -> None:
        if type(self.mount) is not MountInfo:
            _fail("keeper_mount_manifest_invalid")
        self.mount.__post_init__()
        if self.role not in {"base", "source", "runtime", "home", "temp", "cache", "junit", "report", "null-device"}:
            _fail("keeper_mount_manifest_invalid")
        if self.role == "null-device" and (self.mount.target != "/dev/null" or self.mount.writable):
            _fail("keeper_mount_manifest_invalid")
        if self.mount.writable:
            if self.role not in {"home", "temp", "cache", "junit", "report"}:
                _fail("keeper_protected_mount_writable")
            _integer(self.writable_bytes, minimum=1)
        elif self.writable_bytes is not None:
            _fail("keeper_mount_manifest_invalid")

    def payload(self) -> list[object]:
        self.__post_init__()
        return [self.mount.payload(), self.role, self.writable_bytes]


def _overlap(first: str, second: str) -> bool:
    return first == second or first == "/" or second == "/" or first.startswith(second + "/") or second.startswith(first + "/")


@dataclass(frozen=True, slots=True)
class KeeperMountManifest:
    """Exact observed mount policy; declared write budgets do not enforce quota."""

    mounts: tuple[ExpectedMount, ...]

    def __post_init__(self) -> None:
        if type(self.mounts) is not tuple or any(type(item) is not ExpectedMount for item in self.mounts):
            _fail("keeper_mount_manifest_invalid")
        for item in self.mounts:
            item.__post_init__()
        _unique_mounts(tuple(item.mount for item in self.mounts))
        if sum(item.role == "source" for item in self.mounts) != 1 or not any(item.role == "runtime" for item in self.mounts):
            _fail("keeper_mount_manifest_incomplete")
        protected = [item.mount for item in self.mounts if item.role in {"source", "runtime"}]
        writable = [item.mount for item in self.mounts if item.mount.writable]
        for write in writable:
            for other in [*protected, *(item for item in writable if item is not write)]:
                if ((write.device_major, write.device_minor) == (other.device_major, other.device_minor)
                        and _overlap(write.root, other.root)):
                    _fail("keeper_mount_writable_alias")
            if any(_overlap(write.target, other.target) and (
                    write.target == other.target or other.target.startswith(write.target + "/") or write.target == "/")
                   for other in protected):
                _fail("keeper_mount_writable_alias")
        if len(_canonical(self.payload())) > MAX_MANIFEST_BYTES:
            _fail("keeper_mount_manifest_limit")

    def payload(self) -> list[object]:
        return [item.payload() for item in sorted(self.mounts, key=lambda item: item.mount.mount_id)]

    @property
    def digest(self) -> str:
        self.__post_init__()
        return _digest(["keeper-mount-manifest-v1", self.payload()])

    def validate(self, actual: tuple[MountInfo, ...]) -> None:
        self.__post_init__()
        if type(actual) is not tuple:
            _fail("keeper_mount_manifest_conflict")
        _unique_mounts(actual)
        if tuple(sorted(actual, key=lambda item: item.mount_id)) != tuple(
                item.mount for item in sorted(self.mounts, key=lambda item: item.mount.mount_id)):
            _fail("keeper_mount_manifest_conflict")


@dataclass(frozen=True, slots=True)
class NamespaceIdentity:
    name: str
    device: int
    inode: int

    def __post_init__(self) -> None:
        if self.name not in _NAMESPACES:
            _fail("keeper_namespace_invalid")
        _integer(self.device)
        _integer(self.inode, minimum=1)

    def payload(self) -> list[object]:
        self.__post_init__()
        return [self.name, self.device, self.inode]


@dataclass(frozen=True, slots=True)
class KeeperProcObservation:
    boot_id: str
    process: ProcStat
    status: ProcStatus
    namespaces: tuple[NamespaceIdentity, ...]
    observer_namespaces: tuple[NamespaceIdentity, ...]
    cgroup: str
    mounts: tuple[MountInfo, ...]
    mount_manifest_digest: str

    @property
    def execution_authorized(self) -> bool:
        return False

    @property
    def physical_qualified(self) -> bool:
        return False

    @property
    def closure_confirmed(self) -> bool:
        return False

    @property
    def release_authorized(self) -> bool:
        return False

    def payload(self) -> dict[str, object]:
        return {"boot_id": self.boot_id, "process": self.process.payload(), "status": self.status.payload(),
                "namespaces": [item.payload() for item in self.namespaces],
                "observer_namespaces": [item.payload() for item in self.observer_namespaces],
                "cgroup": self.cgroup, "mounts": [item.payload() for item in self.mounts],
                "mount_manifest_digest": self.mount_manifest_digest,
                "execution_authorized": False, "physical_qualified": False,
                "closure_confirmed": False, "release_authorized": False}

    @property
    def digest(self) -> str:
        return _digest(["keeper-proc-observation-v1", self.payload()])


def _require_filesystem(fd: int, magic: int) -> None:
    if not (os.name == "posix" and sys.platform.startswith("linux")):
        _fail("keeper_linux_required")

    class Statfs(ctypes.Structure):
        _fields_ = [("f_type", ctypes.c_long), ("_padding", ctypes.c_byte * 256)]

    library = ctypes.CDLL(None, use_errno=True)
    fstatfs = getattr(library, "fstatfs", None)
    result = Statfs()
    if fstatfs is None or fstatfs(fd, ctypes.byref(result)) != 0 or result.f_type != magic:
        _fail("keeper_filesystem_invalid")


def _require_procfs(fd: int) -> None:
    _require_filesystem(fd, _PROCFSMAGIC)


def _require_nsfs(fd: int) -> None:
    _require_filesystem(fd, _NSFSMAGIC)


def _require_namespace_kind(fd: int, name: str) -> None:
    # NS_GET_NSTYPE returns the CLONE_NEW* flag for the namespace FD. A valid
    # nsfs object alone does not establish which namespace kind was retained.
    import fcntl

    if name not in _NAMESPACE_TYPES or fcntl.ioctl(fd, 0xB703) != _NAMESPACE_TYPES[name]:
        _fail("keeper_namespace_kind_invalid")


def _fd_identity(fd: int, *, directory: bool = False) -> tuple[int, int]:
    result = os.fstat(fd)
    if directory and not stat.S_ISDIR(result.st_mode):
        _fail("keeper_directory_invalid")
    return result.st_dev, result.st_ino


def _read_at(fd: int, name: str) -> bytes:
    descriptor = os.open(name, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            _fail("keeper_proc_file_invalid")
        chunks = []
        total = 0
        while True:
            chunk = os.read(descriptor, min(16384, MAX_PROC_READ + 1 - total))
            if not chunk:
                return b"".join(chunks)
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_PROC_READ:
                _fail("keeper_proc_read_limit")
    finally:
        os.close(descriptor)


def _read_boot_id() -> str:
    fd = os.open("/proc/sys/kernel/random", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        _require_procfs(fd)
        value = _text(_read_at(fd, "boot_id"))[:-1]
        if _BOOT_ID.fullmatch(value) is None:
            _fail("keeper_boot_id_invalid")
        return value
    finally:
        os.close(fd)


def _read_namespace_link(fd: int, name: str) -> str:
    return os.readlink(name, dir_fd=fd)


def _open_namespace(fd: int, name: str) -> tuple[int, NamespaceIdentity]:
    inode = parse_namespace_link(name, _read_namespace_link(fd, name))
    # These are real kernel magic links. Following is intentional and is
    # followed by an nsfs check plus before/after link and FD identity checks.
    descriptor = os.open(name, os.O_RDONLY | os.O_CLOEXEC, dir_fd=fd)
    try:
        _require_nsfs(descriptor)
        _require_namespace_kind(descriptor, name)
        device, observed_inode = _fd_identity(descriptor)
        if observed_inode != inode or parse_namespace_link(name, _read_namespace_link(fd, name)) != inode:
            _fail("keeper_namespace_identity_changed")
        return descriptor, NamespaceIdentity(name, device, inode)
    except BaseException:
        os.close(descriptor)
        raise


def _observer_namespaces() -> tuple[NamespaceIdentity, ...]:
    # /proc/self is used exclusively for the Node observer comparison, never
    # as the keeper's identity or as physical qualification.
    proc_fd = os.open("/proc/self", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    namespace_fd = None
    try:
        _require_procfs(proc_fd)
        namespace_fd = os.open("ns", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=proc_fd)
        values = []
        for name in _NAMESPACES:
            descriptor, identity = _open_namespace(namespace_fd, name)
            os.close(descriptor)
            values.append(identity)
        return tuple(values)
    finally:
        if namespace_fd is not None:
            os.close(namespace_fd)
        os.close(proc_fd)


class RetainedKeeperProcObserver:
    """Retain observation FDs for a trusted PID; no process/resource control.

    The caller owns the actual keeper, cgroup and mount domain. Closing this
    object's duplicate descriptors never proves their stop, detachment or
    closure. Failed observations retain this same object for reconciliation.
    """

    def __init__(self) -> None:
        self._proc_fd: int | None = None
        self._namespace_dir_fd: int | None = None
        self._namespace_fds: dict[str, int] = {}
        self._lock = threading.RLock()
        self._closed = False
        self._uncertain = False

    @classmethod
    def open(cls, proc_directory_fd: int, *, expected_pid: int, expected_start_time: int,
             mount_manifest: KeeperMountManifest, expected_cgroup: str) -> RetainedKeeperProcObserver:
        _integer(proc_directory_fd)
        _integer(expected_pid, minimum=1)
        _integer(expected_start_time, minimum=1)
        if type(mount_manifest) is not KeeperMountManifest:
            _fail("keeper_mount_manifest_invalid")
        mount_manifest.__post_init__()
        _path(expected_cgroup)
        result = cls()
        try:
            result._proc_fd = os.dup(proc_directory_fd)
            os.set_inheritable(result._proc_fd, False)
            result._proc_identity = _fd_identity(result._proc_fd, directory=True)
            _require_procfs(result._proc_fd)
            result._expected_process = (expected_pid, expected_start_time)
            result._manifest = mount_manifest
            result._manifest_digest = mount_manifest.digest
            result._expected_cgroup = expected_cgroup
            result._assert_process(parse_proc_stat(_read_at(result._proc_fd, "stat")))
            result._boot_id = _read_boot_id()
            result._observer = _observer_namespaces()
            result._namespace_dir_fd = os.open("ns", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW,
                                               dir_fd=result._proc_fd)
            result._namespace_dir_identity = _fd_identity(result._namespace_dir_fd, directory=True)
            namespaces = []
            for name in _NAMESPACES:
                descriptor, identity = _open_namespace(result._namespace_dir_fd, name)
                result._namespace_fds[name] = descriptor
                namespaces.append(identity)
            result._namespaces = tuple(namespaces)
            result.observe()
            return result
        except (KeeperObservationError, OSError, ValueError, TypeError, AttributeError) as exc:
            result._retain_error(exc)

    def _retain_error(self, exc: Exception) -> None:
        self._uncertain = True
        retained = self if self._proc_fd is not None else None
        code = exc.code if isinstance(exc, KeeperObservationError) else "keeper_proc_unavailable"
        raise KeeperObservationError(code, retained_observer=retained) from exc

    def fileno(self) -> int:
        if self._closed or self._proc_fd is None:
            _fail("keeper_observer_closed")
        return self._proc_fd

    @property
    def uncertain(self) -> bool:
        return self._uncertain

    def _assert_process(self, process: ProcStat) -> None:
        if (process.pid, process.start_time) != self._expected_process:
            _fail("keeper_process_identity_changed")
        if process.state in {"Z", "X", "x"}:
            _fail("keeper_process_not_live")

    def _assert_namespaces(self) -> None:
        observed = os.stat("ns", dir_fd=self._proc_fd, follow_symlinks=False)
        if (not stat.S_ISDIR(observed.st_mode)
                or (observed.st_dev, observed.st_ino) != self._namespace_dir_identity
                or _fd_identity(self._namespace_dir_fd, directory=True) != self._namespace_dir_identity):
            _fail("keeper_namespace_identity_changed")
        for identity in self._namespaces:
            retained = self._namespace_fds[identity.name]
            _require_nsfs(retained)
            _require_namespace_kind(retained, identity.name)
            if _fd_identity(retained) != (identity.device, identity.inode):
                _fail("keeper_namespace_identity_changed")
            descriptor, current = _open_namespace(self._namespace_dir_fd, identity.name)
            try:
                if current != identity:
                    _fail("keeper_namespace_identity_changed")
            finally:
                os.close(descriptor)
        node = _observer_namespaces()
        if node != self._observer:
            _fail("keeper_observer_namespace_changed")
        if any((current.device, current.inode) == (other.device, other.inode)
               for current, other in zip(self._namespaces, node)):
            _fail("keeper_namespace_not_isolated")

    def observe(self) -> KeeperProcObservation:
        with self._lock:
            try:
                proc_fd = self.fileno()
                if _fd_identity(proc_fd, directory=True) != self._proc_identity:
                    _fail("keeper_proc_directory_changed")
                _require_procfs(proc_fd)
                before = parse_proc_stat(_read_at(proc_fd, "stat"))
                self._assert_process(before)
                self._assert_namespaces()
                if _read_boot_id() != self._boot_id or self._manifest.digest != self._manifest_digest:
                    _fail("keeper_identity_changed")
                status = parse_proc_status(_read_at(proc_fd, "status"))
                cgroup = parse_proc_cgroup(_read_at(proc_fd, "cgroup"))
                mounts = parse_mountinfo(_read_at(proc_fd, "mountinfo"))
                self._manifest.validate(mounts)
                if cgroup != self._expected_cgroup or status.pid != self._expected_process[0]:
                    _fail("keeper_process_scope_changed")
                self._assert_namespaces()
                after = parse_proc_stat(_read_at(proc_fd, "stat"))
                self._assert_process(after)
                if _read_boot_id() != self._boot_id:
                    _fail("keeper_identity_changed")
                return KeeperProcObservation(self._boot_id, after, status, self._namespaces,
                    self._observer, cgroup, mounts, self._manifest_digest)
            except (KeeperObservationError, OSError, ValueError, TypeError, AttributeError) as exc:
                self._retain_error(exc)

    def close_observation_handles(self) -> None:
        """Close only duplicate observation FDs; never release the resource domain."""
        with self._lock:
            errors = []
            for name, descriptor in list(self._namespace_fds.items()):
                try:
                    os.close(descriptor)
                    del self._namespace_fds[name]
                except OSError as exc:
                    errors.append(exc)
            for name in ("_namespace_dir_fd", "_proc_fd"):
                descriptor = getattr(self, name)
                if descriptor is not None:
                    try:
                        os.close(descriptor)
                        setattr(self, name, None)
                    except OSError as exc:
                        errors.append(exc)
            if errors:
                self._retain_error(errors[0])
            self._closed = True


__all__ = [
    "ExpectedMount", "KeeperMountManifest", "KeeperObservationError", "KeeperProcObservation",
    "MountInfo", "NamespaceIdentity", "ProcStat", "ProcStatus", "RetainedKeeperProcObserver",
    "parse_mountinfo", "parse_namespace_link", "parse_proc_cgroup", "parse_proc_stat", "parse_proc_status",
]
