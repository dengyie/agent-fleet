"""Trusted isolated-Python helper for one fixed Linux pytest domain.

All configuration arrives through an inherited private seqpacket socket. The
helper claims no qualification: the original parent independently observes the
keeper, retained mounts, cgroup and resource closure.
"""
from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import platform
import resource
import select
import socket
import stat
import struct
import subprocess
import sys
import time
from pathlib import Path

MAX_MESSAGE = 65536
MAX_OUTPUT = 8192
MAX_JUNIT = 32768
_NAMESPACE_FLAGS = (0x10000000, 0x00020000, 0x20000000, 0x40000000, 0x08000000, 0x04000000, 0x02000000)
_MS_BIND = 4096
_MS_REMOUNT = 32
_MS_RDONLY = 1
_MS_NOSUID = 2
_MS_NODEV = 4
_MS_NOEXEC = 8
_LIBC = None


class KeeperExecError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _error_code(error: BaseException) -> str:
    """Retain bounded native diagnostics without paths or exception payloads."""
    if isinstance(error, KeeperExecError):
        return error.code
    if isinstance(error, OSError) and type(error.errno) is int and 0 < error.errno < 4096:
        operation = error.strerror if error.strerror in {
            "mount", "unshare", "prctl", "pivot_root", "detach old root",
            "unmount report directory", "PR_CAPBSET_DROP",
        } else "io"
        return "keeper_" + operation.lower().replace(" ", "_") + "_errno_" + str(error.errno)
    return "keeper_setup_or_execution_failed"


def _fail(code: str) -> None:
    raise KeeperExecError(code)


def _canonical(value: object) -> bytes:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    if len(raw) > MAX_MESSAGE:
        _fail("keeper_protocol_too_large")
    return raw


def _receive(channel: socket.socket) -> dict:
    raw, ancillary, flags, _address = channel.recvmsg(MAX_MESSAGE, socket.CMSG_SPACE(256 * 4))
    received_fds = []
    ancillary_invalid = False
    for level, kind, data in ancillary:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
            width = struct.calcsize("i")
            received_fds.extend(descriptor for (descriptor,) in
                struct.iter_unpack("i", data[:len(data) - len(data) % width]))
        else:
            ancillary_invalid = True
    for descriptor in received_fds:
        try:
            os.close(descriptor)
        except OSError:
            pass
    if received_fds or ancillary_invalid:
        _fail("keeper_protocol_ancillary_invalid")
    if flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) or not raw:
        _fail("keeper_protocol_lost")
    value = json.loads(raw)
    if type(value) is not dict or _canonical(value) != raw:
        _fail("keeper_protocol_invalid")
    return value


def _integer(value: object, minimum=0, maximum=(1 << 63) - 1) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        _fail("keeper_integer_invalid")
    return value


def _libc() -> ctypes.CDLL:
    global _LIBC
    if _LIBC is None:
        _LIBC = ctypes.CDLL(None, use_errno=True)
        _LIBC.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p]
        _LIBC.mount.restype = ctypes.c_int
        _LIBC.umount2.argtypes = [ctypes.c_char_p, ctypes.c_int]
        _LIBC.umount2.restype = ctypes.c_int
    return _LIBC


def _mount(source: str | None, target: str, filesystem: str | None, flags: int, options: str | None = None) -> None:
    args = [value.encode() if value is not None else None for value in (source, target, filesystem)]
    if _libc().mount(*args, flags, options.encode() if options is not None else None) != 0:
        _fail(f"keeper_mount_flags_{flags}_errno_{ctypes.get_errno()}")


def _prctl(option: int, value: int) -> None:
    if _libc().prctl(ctypes.c_int(option), ctypes.c_ulong(value), ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0)) != 0:
        raise OSError(ctypes.get_errno(), "prctl")


def _unshare(flags: int) -> None:
    if _libc().unshare(ctypes.c_int(flags)) != 0:
        raise OSError(ctypes.get_errno(), "unshare")


def _write_control(name: str, raw: bytes) -> None:
    descriptor = os.open(name, os.O_WRONLY | os.O_CLOEXEC)
    try:
        if os.write(descriptor, raw) != len(raw):
            _fail("keeper_map_short_write")
    finally:
        os.close(descriptor)


def _map_user_namespace() -> None:
    uid, gid = os.getuid(), os.getgid()
    _unshare(0x10000000)
    _write_control("/proc/self/setgroups", b"deny\n")
    _write_control("/proc/self/uid_map", f"0 {uid} 1\n".encode())
    _write_control("/proc/self/gid_map", f"0 {gid} 1\n".encode())


def _drop_capabilities() -> None:
    # Lock NOROOT and NO_SETUID_FIXUP before dropping the final capabilities.
    _prctl(28, 15)
    for capability in range(64):
        if _libc().prctl(24, capability, 0, 0, 0) != 0 and ctypes.get_errno() != errno.EINVAL:
            raise OSError(ctypes.get_errno(), "PR_CAPBSET_DROP")

    class Header(ctypes.Structure):
        _fields_ = [("version", ctypes.c_uint32), ("pid", ctypes.c_int)]

    class Data(ctypes.Structure):
        _fields_ = [("effective", ctypes.c_uint32), ("permitted", ctypes.c_uint32), ("inheritable", ctypes.c_uint32)]

    header = Header(0x20080522, 0)
    data = (Data * 2)()
    if _libc().capset(ctypes.byref(header), ctypes.byref(data)) != 0:
        raise OSError(ctypes.get_errno(), "capset")
    _prctl(38, 1)  # no-new-privs, inherited by every runner descendant
    _prctl(4, 1)   # same-uid ancestor can independently read keeper procfs


def _seccomp_library():
    library = ctypes.CDLL("libseccomp.so.2", use_errno=True)
    library.seccomp_init.argtypes = [ctypes.c_uint32]
    library.seccomp_init.restype = ctypes.c_void_p
    library.seccomp_release.argtypes = [ctypes.c_void_p]
    library.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    library.seccomp_syscall_resolve_name.restype = ctypes.c_int
    library.seccomp_rule_add.restype = ctypes.c_int
    library.seccomp_load.argtypes = [ctypes.c_void_p]
    library.seccomp_load.restype = ctypes.c_int
    return library


_DENIED = (
    "socket", "socketpair", "connect", "bind", "listen", "accept", "accept4",
    "mount", "umount2", "pivot_root", "chroot", "unshare", "setns", "open_tree", "move_mount",
    "fsopen", "fsconfig", "fsmount", "fspick", "mount_setattr", "ptrace", "process_vm_readv",
    "process_vm_writev", "pidfd_getfd", "bpf", "perf_event_open", "io_uring_setup", "io_uring_enter",
    "io_uring_register", "userfaultfd", "kexec_load", "kexec_file_load", "init_module", "finit_module",
    "delete_module", "reboot", "swapon", "swapoff", "keyctl", "add_key", "request_key", "mknod", "mknodat",
)


def _install_seccomp(library) -> None:
    context = library.seccomp_init(0x7FFF0000)
    if not context:
        _fail("keeper_seccomp_unavailable")
    try:
        for name in _DENIED:
            number = library.seccomp_syscall_resolve_name(name.encode())
            if number >= 0 and library.seccomp_rule_add(ctypes.c_void_p(context), ctypes.c_uint32(0x00050000 | errno.EPERM),
                                                       ctypes.c_int(number), ctypes.c_uint(0)) != 0:
                _fail("keeper_seccomp_rule_failed")
        # clone3's argument struct cannot be filtered here. Return ENOSYS so
        # libc can fall back to clone; clone may never create a new namespace.
        clone3 = library.seccomp_syscall_resolve_name(b"clone3")
        if clone3 >= 0 and library.seccomp_rule_add(ctypes.c_void_p(context), ctypes.c_uint32(0x00050000 | errno.ENOSYS),
                                                  ctypes.c_int(clone3), ctypes.c_uint(0)) != 0:
            _fail("keeper_seccomp_rule_failed")

        class ArgCmp(ctypes.Structure):
            _fields_ = [("arg", ctypes.c_uint), ("op", ctypes.c_uint), ("datum_a", ctypes.c_uint64), ("datum_b", ctypes.c_uint64)]

        clone = library.seccomp_syscall_resolve_name(b"clone")
        if clone < 0:
            _fail("keeper_seccomp_clone_unavailable")
        for flag in _NAMESPACE_FLAGS:
            compare = ArgCmp(0, 7, flag, flag)  # SCMP_CMP_MASKED_EQ
            if library.seccomp_rule_add(ctypes.c_void_p(context), ctypes.c_uint32(0x00050000 | errno.EPERM),
                                        ctypes.c_int(clone), ctypes.c_uint(1), compare) != 0:
                _fail("keeper_seccomp_rule_failed")
        if library.seccomp_load(context) != 0:
            _fail("keeper_seccomp_load_failed")
    finally:
        library.seccomp_release(context)


def _validate_config(value: dict, control_fd: int) -> None:
    expected = {"op", "profile_digest", "source_fd", "scratch_fd", "null_fd", "scratch_path", "runtime_mounts",
                "runtime_aliases", "budgets", "root_bytes", "cpu_seconds", "timeout_seconds"}
    if set(value) != expected or value["op"] != "configure":
        _fail("keeper_config_invalid")
    if (type(value["profile_digest"]) is not str or len(value["profile_digest"]) != 64
            or any(char not in "0123456789abcdef" for char in value["profile_digest"])):
        _fail("keeper_config_invalid")
    for name in ("source_fd", "scratch_fd"):
        _integer(value[name], 3, 1 << 20)
        if not stat.S_ISDIR(os.fstat(value[name]).st_mode):
            _fail("keeper_fd_invalid")
    if type(value["runtime_mounts"]) is not list or not 1 <= len(value["runtime_mounts"]) <= 128:
        _fail("keeper_runtime_invalid")
    _integer(value["null_fd"], 3, 1 << 20)
    null = os.fstat(value["null_fd"])
    if not stat.S_ISCHR(null.st_mode) or null.st_rdev != os.makedev(1, 3):
        _fail("keeper_null_device_invalid")
    descriptors = [control_fd, value["source_fd"], value["scratch_fd"], value["null_fd"]]
    targets = []
    directories = []
    for item in value["runtime_mounts"]:
        if type(item) is not dict or set(item) != {"fd", "target"}:
            _fail("keeper_runtime_invalid")
        _integer(item["fd"], 3, 1 << 20)
        info = os.fstat(item["fd"])
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
            _fail("keeper_fd_invalid")
        if (type(item["target"]) is not str or not item["target"].startswith("/")
                or item["target"] in {"/", "/fleet", "/.old-root"}
                or item["target"].startswith(("/fleet/", "/.old-root/"))
                or any(part in {"", ".", ".."} for part in item["target"][1:].split("/"))
                or len(item["target"].encode()) > 4096):
            _fail("keeper_runtime_invalid")
        descriptors.append(item["fd"])
        targets.append(item["target"])
        if stat.S_ISDIR(info.st_mode):
            directories.append(item["target"])
    if len(descriptors) != len(set(descriptors)) or len(targets) != len(set(targets)):
        _fail("keeper_fd_invalid")
    if any(first.startswith(second + "/") for first in targets for second in targets if first != second):
        _fail("keeper_runtime_overlap")
    _validate_runtime_aliases(value["runtime_aliases"], targets, directory_targets=directories)
    if type(value["budgets"]) is not dict or set(value["budgets"]) != {"home", "temp", "cache", "junit"}:
        _fail("keeper_budget_invalid")
    for budget in value["budgets"].values():
        _integer(budget, 1 << 20, 1 << 40)
    _integer(value["root_bytes"], 1 << 20, 1 << 20)
    _integer(value["cpu_seconds"], 1, 300)
    _integer(value["timeout_seconds"], 1, 30)
    if (type(value["scratch_path"]) is not str or not value["scratch_path"].startswith("/")
            or len(value["scratch_path"].encode()) > 4096):
        _fail("keeper_scratch_invalid")
    scratch = os.stat(value["scratch_path"], follow_symlinks=False)
    retained = os.fstat(value["scratch_fd"])
    if (scratch.st_dev, scratch.st_ino) != (retained.st_dev, retained.st_ino):
        _fail("keeper_scratch_replaced")


def _validate_runtime_aliases(value: object, runtime_targets: list[str] | tuple[str, ...], *,
                              directory_targets: list[str] | tuple[str, ...] | None = None) -> None:
    """Validate lexical usr-merge aliases before creating private symlinks."""
    if type(value) is not list or len(value) > 128:
        _fail("keeper_runtime_alias_invalid")
    mounts = tuple(runtime_targets)
    directories = mounts if directory_targets is None else tuple(directory_targets)
    if any(type(item) is not str or not item.startswith("/") for item in mounts):
        _fail("keeper_runtime_invalid")
    aliases: list[tuple[str, str]] = []
    for item in value:
        if type(item) is not dict or set(item) != {"path", "target"}:
            _fail("keeper_runtime_alias_invalid")
        alias, target = item["path"], item["target"]
        if (type(alias) is not str or type(target) is not str
                or not alias.startswith("/") or not target.startswith("/")
                or len(alias.encode("utf-8")) > 4096 or len(target.encode("utf-8")) > 4096
                or alias in {"/", "/fleet", "/fleet/source", "/.old-root"}
                or alias.startswith(("/fleet/", "/.old-root/"))
                or target in {"/", "/fleet", "/fleet/source", "/.old-root"}
                or target.startswith(("/fleet/", "/.old-root/"))
                or alias == target
                or any(part in {"", ".", ".."} for part in alias[1:].split("/"))
                or any(part in {"", ".", ".."} for part in target[1:].split("/"))):
            _fail("keeper_runtime_alias_invalid")
        if target not in mounts and not any(target.startswith(root.rstrip("/") + "/") for root in directories):
            _fail("keeper_runtime_alias_invalid")
        aliases.append((alias, target))
    if len({alias for alias, _target in aliases}) != len(aliases):
        _fail("keeper_runtime_alias_invalid")
    for index, (alias, _target) in enumerate(aliases):
        if any(alias == root or alias.startswith(root.rstrip("/") + "/")
               or root.startswith(alias.rstrip("/") + "/") for root in mounts):
            _fail("keeper_runtime_alias_invalid")
        if any(alias == other or alias.startswith(other.rstrip("/") + "/")
               or other.startswith(alias.rstrip("/") + "/")
               for other, _target in aliases[index + 1:]):
            _fail("keeper_runtime_alias_invalid")


def _setup_runtime_aliases(root: str, aliases: list[dict[str, str]]) -> None:
    for item in aliases:
        alias = root + item["path"]
        _mkdir_chain(root, os.path.dirname(item["path"]))
        if os.path.lexists(alias):
            _fail("keeper_runtime_alias_invalid")
        os.symlink(item["target"], alias)


def _mkdir_chain(root: str, target: str) -> None:
    current = Path(root)
    for component in target.lstrip("/").split("/"):
        current = current / component
        current.mkdir(mode=0o700, exist_ok=True)
        if not current.is_dir() or current.is_symlink():
            _fail("keeper_mount_target_invalid")


def _prepare_runtime_target(root: str, target: str, descriptor: int) -> None:
    """Create one private mount target matching the inherited descriptor type."""
    if (type(target) is not str or not target.startswith("/") or target == "/"
            or any(part in {"", ".", ".."} for part in target[1:].split("/"))):
        _fail("keeper_mount_target_invalid")
    info = os.fstat(descriptor)
    if stat.S_ISDIR(info.st_mode):
        _mkdir_chain(root, target)
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        _fail("keeper_fd_invalid")
    _mkdir_chain(root, os.path.dirname(target))
    placeholder = os.open(root + target, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                          | os.O_CLOEXEC | os.O_NOFOLLOW, 0o400)
    os.close(placeholder)


def _tmpfs(target: str, budget: int) -> None:
    _mount("tmpfs", target, "tmpfs", _MS_NOSUID | _MS_NODEV | _MS_NOEXEC,
           f"size={budget},nr_inodes=1024,mode=0700")


def _mount_source_in_namespace(original_fd: int, *, null_device: bool = False) -> int:
    """Reopen the same retained object in the keeper's new mount namespace.

    An inherited FD still references its parent's vfsmount; Linux rejects
    MS_BIND from that mount after unshare(CLONE_NEWNS). Walk the canonical
    descriptor path from this namespace's root, without following any symlink,
    and require the original descriptor's exact object/version before use.
    """
    descriptor = None
    try:
        path = os.readlink(f"/proc/self/fd/{original_fd}")
        parts = path[1:].split("/")
        if (not path.startswith("/") or path.endswith(" (deleted)")
                or len(path.encode()) > 4096 or len(parts) > 128
                or any(part in {"", ".", ".."} for part in parts)):
            _fail("keeper_mount_source_invalid")
        original = os.fstat(original_fd)
        directory = stat.S_ISDIR(original.st_mode)
        exact_null = (null_device and path == "/dev/null" and stat.S_ISCHR(original.st_mode)
                      and original.st_rdev == os.makedev(1, 3))
        if (null_device and not exact_null) or (not null_device
                and not (directory or stat.S_ISREG(original.st_mode) and original.st_nlink == 1)):
            _fail("keeper_mount_source_invalid")
        flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
        descriptor = os.open("/", flags | os.O_DIRECTORY)
        for index, part in enumerate(parts):
            next_fd = os.open(part, flags | (os.O_DIRECTORY if index < len(parts) - 1 or directory else 0),
                              dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_fd

        def identity(value):
            return (value.st_dev, value.st_ino, value.st_mode, value.st_nlink, value.st_rdev,
                    value.st_size, value.st_mtime_ns, value.st_ctime_ns)

        if identity(os.fstat(descriptor)) != identity(original) or identity(os.fstat(original_fd)) != identity(original):
            _fail("keeper_mount_source_changed")
        result, descriptor = descriptor, None
        return result
    except (OSError, ValueError) as exc:
        raise KeeperExecError("keeper_mount_source_unavailable") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _bind_ro(fd: int, target: str, *, noexec=False) -> None:
    current_fd = _mount_source_in_namespace(fd)
    try:
        _mount(f"/proc/self/fd/{current_fd}", target, None, _MS_BIND)
        _mount(None, target, None, _MS_BIND | _MS_REMOUNT | _MS_RDONLY | _MS_NOSUID | _MS_NODEV | (_MS_NOEXEC if noexec else 0))
    finally:
        os.close(current_fd)


def _setup_mounts(config: dict) -> None:
    root = config["scratch_path"]
    _mount(None, "/", None, (1 << 18) | (1 << 14))  # recursively private
    _tmpfs(root, config["root_bytes"])
    _mkdir_chain(root, "/fleet/source")
    for item in sorted(config["runtime_mounts"], key=lambda item: (len(Path(item["target"]).parts), item["target"])):
        _prepare_runtime_target(root, item["target"], item["fd"])
        _bind_ro(item["fd"], root + item["target"])
    _setup_runtime_aliases(root, config["runtime_aliases"])
    _mkdir_chain(root, "/dev")
    placeholder = os.open(root + "/dev/null", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    os.close(placeholder)
    null_fd = _mount_source_in_namespace(config["null_fd"], null_device=True)
    try:
        _mount(f"/proc/self/fd/{null_fd}", root + "/dev/null", None, _MS_BIND)
        _mount(None, root + "/dev/null", None, _MS_BIND | _MS_REMOUNT | _MS_RDONLY | _MS_NOSUID | _MS_NOEXEC)
    finally:
        os.close(null_fd)
    _bind_ro(config["source_fd"], root + "/fleet/source", noexec=True)
    for role, target in (("home", "/fleet/home"), ("temp", "/fleet/tmp")):
        _mkdir_chain(root, target)
        _tmpfs(root + target, config["budgets"][role])
    _tmpfs(root + "/fleet/source/.pytest_cache", config["budgets"]["cache"])
    _mkdir_chain(root, "/fleet/junit")
    _tmpfs(root + "/fleet/junit", config["budgets"]["junit"])
    junit = root + "/fleet/junit/result.xml"
    descriptor = os.open(junit, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    os.close(descriptor)
    target = root + "/fleet/source/.fleet-workflow-results.xml"
    _mount(junit, target, None, _MS_BIND)
    _mount(None, target, None, _MS_BIND | _MS_REMOUNT | _MS_NOSUID | _MS_NODEV | _MS_NOEXEC)
    # Keep only the report-file bind, so there is no writable directory alias.
    if _libc().umount2((root + "/fleet/junit").encode(), 0) != 0:
        raise OSError(ctypes.get_errno(), "unmount report directory")
    _mkdir_chain(root, "/.old-root")
    _mount(None, root, None, _MS_REMOUNT | _MS_RDONLY | _MS_NOSUID | _MS_NODEV | _MS_NOEXEC)
    os.chdir(root)
    # glibc does not expose pivot_root on all supported distributions.
    number = {"x86_64": 155, "aarch64": 41}.get(platform.machine())
    if number is None:
        _fail("keeper_architecture_unsupported")
    if _libc().syscall(ctypes.c_long(number), ctypes.c_char_p(b"."), ctypes.c_char_p(b".old-root")) != 0:
        raise OSError(ctypes.get_errno(), "pivot_root")
    os.chdir("/")
    if _libc().umount2(b"/.old-root", 2) != 0:
        raise OSError(ctypes.get_errno(), "detach old root")


def _close_except(keep: set[int]) -> None:
    # Before pivot, procfs enumerates every inherited descriptor. After pivot
    # no host proc is mounted; every host directory FD must already be gone.
    for name in os.listdir("/proc/self/fd"):
        try:
            descriptor = int(name)
            if descriptor > 2 and descriptor not in keep:
                os.close(descriptor)
        except OSError:
            continue


def _run_once(config: dict) -> tuple[int, bytes, bytes, bytes]:
    environment = {"PATH": str(Path(sys.prefix) / "bin") + os.pathsep + "/usr/bin:/bin", "HOME": "/fleet/home", "TMPDIR": "/fleet/tmp",
                   "PYTHONDONTWRITEBYTECODE": "1", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    process = subprocess.Popen([sys.executable, "-m", "pytest", "-q", "--junitxml=.fleet-workflow-results.xml"],
        cwd="/fleet/source", env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        close_fds=True, start_new_session=True)
    process.stdin.close()
    streams = {process.stdout.fileno(): bytearray(), process.stderr.fileno(): bytearray()}
    original = dict(streams)
    for descriptor in streams:
        os.set_blocking(descriptor, False)
    deadline = time.monotonic() + config["timeout_seconds"]
    while streams:
        if time.monotonic() >= deadline:
            _fail("keeper_runner_timeout")
        readable, _, _ = select.select(list(streams), [], [], min(0.1, max(0, deadline - time.monotonic())))
        for descriptor in readable:
            raw = os.read(descriptor, MAX_OUTPUT + 1)
            if raw:
                streams[descriptor].extend(raw)
                if len(streams[descriptor]) > MAX_OUTPUT:
                    _fail("keeper_output_too_large")
            else:
                del streams[descriptor]
    returncode = process.wait(timeout=max(0.001, deadline - time.monotonic()))
    stdout, stderr = (bytes(original[stream.fileno()]) for stream in (process.stdout, process.stderr))
    process.stdout.close()
    process.stderr.close()
    descriptor = os.open("/fleet/source/.fleet-workflow-results.xml", os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        result = os.fstat(descriptor)
        if not stat.S_ISREG(result.st_mode) or result.st_nlink != 1 or not 1 <= result.st_size <= MAX_JUNIT:
            # Preserve a bounded diagnostic on the private helper stderr pipe.
            # This is not a result packet and cannot authenticate execution.
            diagnostic = f"keeper_fixed_recipe_failed returncode={returncode}\n".encode() + stderr[-3900:]
            try:
                os.write(2, diagnostic[:4096])
            except OSError:
                pass
            _fail("keeper_junit_invalid")
        junit = os.read(descriptor, MAX_JUNIT + 1)
        if len(junit) != result.st_size:
            _fail("keeper_junit_invalid")
    finally:
        os.close(descriptor)
    # Reap exited orphan descendants; surviving descendants stay in cgroup
    # and require the parent's full-domain stop before closure.
    while True:
        try:
            if os.waitpid(-1, os.WNOHANG)[0] == 0:
                break
        except ChildProcessError:
            break
    return returncode, stdout, stderr, junit


def _keeper(config: dict, channel: socket.socket, seccomp) -> int:
    _unshare(0x00020000 | 0x40000000 | 0x08000000 | 0x04000000)  # mount/net/IPC/UTS
    _setup_mounts(config)
    # All source/runtime/scratch host FDs close after mounting. The keeper's
    # sole retained non-stdio FD is its private control channel.
    for descriptor in [config["source_fd"], config["scratch_fd"], config["null_fd"], *(item["fd"] for item in config["runtime_mounts"])]:
        os.close(descriptor)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (config["cpu_seconds"], config["cpu_seconds"]))
    _drop_capabilities()
    _install_seccomp(seccomp)
    channel.send(_canonical({"type": "ready", "profile_digest": config["profile_digest"]}))
    executed = False
    while True:
        value = _receive(channel)
        if value == {"op": "stop", "profile_digest": config["profile_digest"]}:
            return 0
        if value != {"op": "execute", "profile_digest": config["profile_digest"]} or executed:
            _fail("keeper_operation_invalid")
        executed = True
        returncode, stdout, stderr, junit = _run_once(config)
        parts = (stdout, stderr, junit)
        channel.send(_canonical({"type": "result", "returncode": returncode, "lengths": [len(item) for item in parts],
            "sha256": [hashlib.sha256(item).hexdigest() for item in parts], "profile_digest": config["profile_digest"]}))
        for index, raw in enumerate(parts):
            channel.send(bytes([index]) + raw)


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    channel = None
    try:
        if (len(arguments) != 2 or arguments[0] != "--control-fd" or not sys.platform.startswith("linux")
                or not arguments[1].isascii() or not arguments[1].isdecimal()):
            return 126
        descriptor = _integer(int(arguments[1]), 3, 1 << 20)
        channel = socket.socket(fileno=descriptor)
        if channel.family != socket.AF_UNIX or channel.type != socket.SOCK_SEQPACKET:
            _fail("keeper_control_invalid")
        os.set_inheritable(descriptor, False)
        config = _receive(channel)
        _validate_config(config, descriptor)
        _close_except({descriptor, config["source_fd"], config["scratch_fd"], config["null_fd"], *(item["fd"] for item in config["runtime_mounts"])})
        seccomp = _seccomp_library()  # load trusted native code before pivot
        _map_user_namespace()
        _unshare(0x20000000)  # CLONE_NEWPID: the next child is namespace PID 1
        child = os.fork()
        if child:
            channel.close()
            for value in [config["source_fd"], config["scratch_fd"], config["null_fd"], *(item["fd"] for item in config["runtime_mounts"])]:
                os.close(value)
            _, status = os.waitpid(child, 0)
            return os.waitstatus_to_exitcode(status)
        return _keeper(config, channel, seccomp)
    except (KeeperExecError, OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired) as exc:
        if channel is not None:
            try:
                channel.send(_canonical({"type": "error", "code": _error_code(exc)}))
            except OSError:
                pass
        return 126
    finally:
        if channel is not None:
            channel.close()


if __name__ == "__main__":
    raise SystemExit(main())
