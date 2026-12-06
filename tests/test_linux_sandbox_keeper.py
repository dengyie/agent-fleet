"""Bounded observer fixtures; these tests are not Linux qualification evidence."""
from __future__ import annotations

import os
import sys
from dataclasses import FrozenInstanceError, replace

import pytest

from fleet_core.process import linux_sandbox_keeper as keeper


def proc_stat(pid=431, start=12345, comm="keeper (fixed) tests"):
    values = ["0"] * 49
    values[18] = str(start)
    return f"{pid} ({comm}) S {' '.join(values)}\n".encode()


def proc_status(pid=431):
    return (f"Name:\tkeeper\nPid:\t{pid}\nTgid:\t{pid}\nTracerPid:\t0\n"
            "Uid:\t0\t0\t0\t0\nGid:\t0\t0\t0\t0\nThreads:\t1\n"
            "CapInh:\t0000000000000000\nCapPrm:\t0000000000000000\n"
            "CapEff:\t0000000000000000\nCapBnd:\t0000000000000000\n"
            "CapAmb:\t0000000000000000\nNoNewPrivs:\t1\nSeccomp:\t2\n"
            "Seccomp_filters:\t1\n").encode()


MOUNTS = (b"1 9 0:1 / / ro,nosuid,nodev - tmpfs tmpfs ro,size=4096\n"
          b"2 1 8:1 /source /source ro,nosuid,nodev - ext4 /dev/disk rw\n"
          b"3 1 8:1 /runtime /runtime ro,nosuid,nodev - ext4 /dev/disk rw\n"
          b"4 1 0:2 / /home rw,nosuid,nodev,noexec - tmpfs tmpfs rw,size=4096\n")


def manifest(raw=MOUNTS):
    mounts = keeper.parse_mountinfo(raw)
    return keeper.KeeperMountManifest(tuple(keeper.ExpectedMount(
        item, role={2: "source", 3: "runtime", 4: "home"}.get(item.mount_id, "base"),
        writable_bytes=4096 if item.writable else None) for item in mounts))


def test_stat_handles_spaces_and_parentheses_and_exact_start_field():
    value = keeper.parse_proc_stat(proc_stat())
    assert (value.pid, value.start_time, value.comm, value.state) == (431, 12345, "keeper (fixed) tests", "S")
    with pytest.raises(FrozenInstanceError):
        value.pid = 7


@pytest.mark.parametrize("raw", [b"", b"431 (bad) S 0\n", proc_stat()[:-1],
    proc_stat().replace(b"431 (", b"0431 ("), proc_stat() + b"\n", b"x" * 65537,
    proc_stat().replace(b"keeper", b"\xff")])
def test_stat_rejects_malformed_truncated_large_input(raw):
    with pytest.raises(keeper.KeeperObservationError):
        keeper.parse_proc_stat(raw)


def test_status_parses_security_fields_without_authority():
    value = keeper.parse_proc_status(proc_status())
    assert (value.pid, value.no_new_privs, value.seccomp, value.seccomp_filters) == (431, 1, 2, 1)
    assert value.capabilities == (0, 0, 0, 0, 0)


@pytest.mark.parametrize("raw", [proc_status() + b"Pid:\t431\n", proc_status() + b"Unknown:\t1\n",
    proc_status().replace(b"NoNewPrivs:\t1", b"NoNewPrivs:\t0"),
    proc_status().replace(b"Seccomp:\t2", b"Seccomp:\t1"),
    proc_status().replace(b"Seccomp_filters:\t1", b"Seccomp_filters:\t0"),
    proc_status().replace(b"CapEff:\t0000000000000000", b"CapEff:\t0000000000000001"),
    proc_status().replace(b"TracerPid:\t0", b"TracerPid:\t1"),
    proc_status().replace(b"CapAmb:\t0000000000000000\n", b"")])
def test_status_rejects_duplicate_unknown_and_unsafe_security_fields(raw):
    with pytest.raises(keeper.KeeperObservationError):
        keeper.parse_proc_status(raw)


def test_namespace_and_cgroup_exact_parsers():
    assert keeper.parse_namespace_link("mnt", "mnt:[4026532000]") == 4026532000
    assert keeper.parse_proc_cgroup(b"0::/fleet/slot-1\n") == "/fleet/slot-1"


@pytest.mark.parametrize(("name", "value"), [("mnt", "mnt:[01]"), ("mnt", "net:[2]"),
    ("pid", "pid:[1] pid:[2]"), ("uts", "uts:[2]"), ("user", "user:[0]")])
def test_namespace_parser_rejects_ambiguous_links(name, value):
    with pytest.raises(keeper.KeeperObservationError):
        keeper.parse_namespace_link(name, value)


@pytest.mark.parametrize("raw", [b"1:memory:/fleet\n", b"0::/fleet\n0::/other\n", b"0::/a/../b\n",
    b"0:://fleet\n", b"0::/fleet", b"0::/fleet\\escape\n", b"0::" + b"/a" * 2049 + b"\n"])
def test_cgroup_parser_rejects_non_v2_and_unsafe_paths(raw):
    with pytest.raises(keeper.KeeperObservationError):
        keeper.parse_proc_cgroup(raw)


def test_mount_manifest_matches_exact_mounts_and_canonical_digest():
    expected = manifest()
    actual = keeper.parse_mountinfo(MOUNTS)
    expected.validate(actual)
    assert expected.digest == manifest().digest
    changed = replace(actual[-1], source="different")
    different = keeper.KeeperMountManifest(expected.mounts[:-1] + (
        keeper.ExpectedMount(changed, role="home", writable_bytes=4096),))
    assert different.digest != expected.digest
    with pytest.raises(keeper.KeeperObservationError):
        expected.validate(actual[:-1])


@pytest.mark.parametrize("raw", [MOUNTS.replace(b"2 1 8:1", b"1 1 8:1"),
    MOUNTS.replace(b" /runtime ro", b" /source ro"), MOUNTS.replace(b" /source ro", b" /../source ro"),
    MOUNTS.replace(b"ro,nosuid,nodev -", b"ro,mystery -", 1),
    MOUNTS.replace(b" /source ro", b" /source\\057escape ro"), MOUNTS[:-1],
    (b"1 9 0:1 / / ro - tmpfs tmpfs ro\n" * 257)])
def test_mount_parser_rejects_ids_targets_escape_unknown_options_and_bounds(raw):
    with pytest.raises(keeper.KeeperObservationError):
        keeper.parse_mountinfo(raw)


def test_mount_parser_decodes_kernel_space_escape_and_rejects_aliases():
    parsed = keeper.parse_mountinfo(MOUNTS.replace(b"/home rw", b"/home\\040space rw"))
    assert parsed[-1].target == "/home space"
    # The alias binds a parent of the source's filesystem root writable.
    alias = MOUNTS + b"5 1 8:1 / /alias rw - ext4 /dev/disk rw\n"
    with pytest.raises(keeper.KeeperObservationError, match="writable_alias"):
        keeper.KeeperMountManifest(manifest().mounts + (keeper.ExpectedMount(
            keeper.parse_mountinfo(alias)[-1], role="temp", writable_bytes=4096),))
    with pytest.raises(keeper.KeeperObservationError):
        manifest(MOUNTS.replace(b" /source ro,", b" /source rw,"))


def test_unlisted_writable_mount_and_bool_budget_fail_closed():
    extra = keeper.parse_mountinfo(MOUNTS + b"5 1 0:3 / /extra rw - tmpfs tmpfs rw\n")
    with pytest.raises(keeper.KeeperObservationError):
        manifest().validate(extra)
    with pytest.raises(keeper.KeeperObservationError):
        keeper.ExpectedMount(extra[-1], role="temp", writable_bytes=True)


@pytest.fixture
def proc_fixture(tmp_path, monkeypatch):
    path = tmp_path / "431"
    path.mkdir()
    (path / "ns").mkdir()
    (path / "stat").write_bytes(proc_stat())
    (path / "status").write_bytes(proc_status())
    (path / "mountinfo").write_bytes(MOUNTS)
    (path / "cgroup").write_bytes(b"0::/fleet/slot-1\n")
    for name in ("user", "mnt", "pid", "net"):
        (path / "ns" / name).write_bytes(b"")
    monkeypatch.setattr(keeper, "_require_procfs", lambda _fd: None)
    monkeypatch.setattr(keeper, "_require_nsfs", lambda _fd: None)
    monkeypatch.setattr(keeper, "_require_namespace_kind", lambda _fd, _name: None)
    monkeypatch.setattr(keeper, "_read_boot_id", lambda: "12345678-1234-1234-1234-123456789abc")
    monkeypatch.setattr(keeper, "_read_namespace_link", lambda fd, name:
        f"{name}:[{os.stat(name, dir_fd=fd).st_ino}]")
    monkeypatch.setattr(keeper, "_observer_namespaces", lambda: tuple(
        keeper.NamespaceIdentity(name, 9000, 100 + index) for index, name in enumerate(("user", "mnt", "pid", "net"))))
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    observers = []

    def acquire():
        try:
            observer = keeper.RetainedKeeperProcObserver.open(fd, expected_pid=431,
                expected_start_time=12345, mount_manifest=manifest(), expected_cgroup="/fleet/slot-1")
            observers.append(observer)
            return observer
        except keeper.KeeperObservationError as exc:
            if exc.retained_observer is not None:
                observers.append(exc.retained_observer)
            raise

    yield path, fd, acquire
    # Fixture ownership only. No test pretends these regular files are a live
    # keeper domain or that closing its test observation FDs proves closure.
    for observer in observers:
        for retained in [*observer._namespace_fds.values(), observer._namespace_dir_fd, observer._proc_fd]:
            if retained is not None:
                os.close(retained)
    os.close(fd)


def test_observer_retains_original_directory_and_namespaces_and_returns_frozen_facts(proc_fixture):
    _path, original, acquire = proc_fixture
    observer = acquire()
    facts = observer.observe()
    assert observer.fileno() != original and os.get_inheritable(observer.fileno()) is False
    assert len(facts.namespaces) == len(observer._namespace_fds) == 4
    assert facts.process.pid == 431 and facts.cgroup == "/fleet/slot-1"
    assert not any((facts.execution_authorized, facts.physical_qualified,
        facts.closure_confirmed, facts.release_authorized))
    assert facts.digest == observer.observe().digest
    with pytest.raises(FrozenInstanceError):
        facts.cgroup = "/forged"


@pytest.mark.parametrize("name", ["user", "mnt", "pid", "net"])
def test_observer_rejects_any_namespace_shared_with_node(proc_fixture, monkeypatch, name):
    path, _fd, acquire = proc_fixture
    monkeypatch.setattr(keeper, "_observer_namespaces", lambda: tuple(
        keeper.NamespaceIdentity(item, os.stat(path / "ns" / item).st_dev,
            os.stat(path / "ns" / item).st_ino if item == name else 100 + index)
        for index, item in enumerate(("user", "mnt", "pid", "net"))))
    with pytest.raises(keeper.KeeperObservationError, match="namespace_not_isolated") as raised:
        acquire()
    assert raised.value.retained_observer is not None


@pytest.mark.parametrize(("file", "value"), [("stat", proc_stat(start=12346)),
    ("stat", proc_stat(pid=432)), ("status", proc_status(pid=432)),
    ("cgroup", b"0::/different\n"), ("mountinfo", MOUNTS.replace(b"/home rw", b"/other rw"))])
def test_observer_rejects_drift_and_retains_exact_handle(proc_fixture, file, value):
    path, _fd, acquire = proc_fixture
    observer = acquire()
    (path / file).write_bytes(value)
    with pytest.raises(keeper.KeeperObservationError) as raised:
        observer.observe()
    assert raised.value.retained_observer is observer
    assert os.fstat(observer.fileno()).st_ino == os.stat(path).st_ino


def test_start_time_is_checked_again_after_reading_all_facts(proc_fixture, monkeypatch):
    path, _fd, acquire = proc_fixture
    observer = acquire()
    original_read = keeper._read_at

    def race(fd, name):
        value = original_read(fd, name)
        if name == "mountinfo":
            (path / "stat").write_bytes(proc_stat(start=99999))
        return value

    monkeypatch.setattr(keeper, "_read_at", race)
    with pytest.raises(keeper.KeeperObservationError, match="process_identity_changed") as raised:
        observer.observe()
    assert raised.value.retained_observer is observer


def test_namespace_replacement_is_detected_even_with_original_fd_retained(proc_fixture):
    path, _fd, acquire = proc_fixture
    observer = acquire()
    (path / "ns" / "mnt").rename(path / "ns" / "mnt-old")
    (path / "ns" / "mnt").write_bytes(b"")
    with pytest.raises(keeper.KeeperObservationError, match="namespace_identity_changed"):
        observer.observe()


def test_observer_rejects_symlinked_proc_control(proc_fixture):
    path, _fd, acquire = proc_fixture
    (path / "status").rename(path / "status-original")
    (path / "status").symlink_to("status-original")
    with pytest.raises(keeper.KeeperObservationError) as raised:
        acquire()
    assert raised.value.retained_observer is not None


def test_stat_accepts_kernel_unsigned_long_limit_field():
    # stat field 25 (rsslim) is an unsigned long and commonly ULONG_MAX.
    raw = proc_stat().replace(b") S ", b") S ", 1)
    prefix, tail = raw.split(b") S ")
    fields = tail[:-1].split(b" ")
    fields[21] = b"18446744073709551615"
    value = keeper.parse_proc_stat(prefix + b") S " + b" ".join(fields) + b"\n")
    assert value.numeric_fields[21] == (1 << 64) - 1


@pytest.mark.parametrize("raw", [MOUNTS.replace(b"2 1 8:1", b"2 777 8:1"),
    MOUNTS.replace(b"2 1 8:1", b"2 2 8:1"),
    MOUNTS.replace(b"2 1 8:1", b"2 3 8:1").replace(b"3 1 8:1", b"3 2 8:1")])
def test_mount_parent_chain_rejects_missing_self_and_cycle(raw):
    with pytest.raises(keeper.KeeperObservationError):
        keeper.parse_mountinfo(raw)


def test_observation_close_only_closes_own_duplicates(proc_fixture):
    _path, original, acquire = proc_fixture
    observer = acquire()
    facts = observer.observe()
    duplicates = [observer.fileno(), observer._namespace_dir_fd, *observer._namespace_fds.values()]
    observer.close_observation_handles()
    observer.close_observation_handles()
    assert os.fstat(original)
    for descriptor in duplicates:
        with pytest.raises(OSError):
            os.fstat(descriptor)
    assert not facts.release_authorized and not facts.closure_confirmed
    with pytest.raises(keeper.KeeperObservationError, match="observer_closed"):
        observer.observe()


@pytest.mark.parametrize("file", ["stat", "status", "mountinfo", "cgroup"])
def test_real_reader_stops_at_64k_and_keeps_observer(proc_fixture, file):
    path, _fd, acquire = proc_fixture
    observer = acquire()
    (path / file).write_bytes(b"x" * 65537)
    with pytest.raises(keeper.KeeperObservationError, match="read_limit") as raised:
        observer.observe()
    assert raised.value.retained_observer is observer


def test_nsfs_check_rejects_forged_link_with_regular_file(proc_fixture, monkeypatch):
    _path, _fd, acquire = proc_fixture

    def reject_regular(_descriptor):
        raise keeper.KeeperObservationError("keeper_filesystem_invalid")

    monkeypatch.setattr(keeper, "_require_nsfs", reject_regular)
    with pytest.raises(keeper.KeeperObservationError, match="filesystem_invalid") as raised:
        acquire()
    assert raised.value.retained_observer is not None
    assert raised.value.retained_observer._namespace_fds == {}


def test_namespace_inode_must_match_link(proc_fixture, monkeypatch):
    _path, _fd, acquire = proc_fixture
    monkeypatch.setattr(keeper, "_read_namespace_link", lambda _fd, name: f"{name}:[999999999]")
    with pytest.raises(keeper.KeeperObservationError, match="namespace_identity_changed") as raised:
        acquire()
    assert raised.value.retained_observer is not None


def test_namespace_kind_is_checked_independently_of_link(proc_fixture, monkeypatch):
    _path, _fd, acquire = proc_fixture

    def wrong_kind(_descriptor, _name):
        raise keeper.KeeperObservationError("keeper_namespace_kind_invalid")

    monkeypatch.setattr(keeper, "_require_namespace_kind", wrong_kind)
    with pytest.raises(keeper.KeeperObservationError, match="kind_invalid") as raised:
        acquire()
    assert raised.value.retained_observer is not None


def test_namespace_link_is_reread_after_open(proc_fixture, monkeypatch):
    _path, _fd, acquire = proc_fixture
    calls = 0

    def replaced_link(fd, name):
        nonlocal calls
        calls += 1
        inode = os.stat(name, dir_fd=fd).st_ino
        return f"{name}:[{inode if calls == 1 else inode + 1}]"

    monkeypatch.setattr(keeper, "_read_namespace_link", replaced_link)
    with pytest.raises(keeper.KeeperObservationError, match="namespace_identity_changed"):
        acquire()


def test_boot_and_observer_namespace_change_retain_original(proc_fixture, monkeypatch):
    _path, _fd, acquire = proc_fixture
    observer = acquire()
    monkeypatch.setattr(keeper, "_read_boot_id", lambda: "87654321-1234-1234-1234-123456789abc")
    with pytest.raises(keeper.KeeperObservationError, match="identity_changed") as raised:
        observer.observe()
    assert raised.value.retained_observer is observer
    monkeypatch.setattr(keeper, "_read_boot_id", lambda: "12345678-1234-1234-1234-123456789abc")
    monkeypatch.setattr(keeper, "_observer_namespaces", lambda: tuple(
        keeper.NamespaceIdentity(name, 9000, 200 + index)
        for index, name in enumerate(("user", "mnt", "pid", "net"))))
    with pytest.raises(keeper.KeeperObservationError, match="observer_namespace_changed"):
        observer.observe()


@pytest.mark.parametrize("field", ["mount_id", "parent_id", "device_major", "device_minor", "root", "target",
    "options", "optional_fields", "filesystem", "source", "super_options"])
def test_every_mount_security_field_participates_in_digest(field):
    original = manifest()
    first = original.mounts[0]
    changes = {"mount_id": 8, "parent_id": 10, "device_major": 7, "device_minor": 8, "root": "/different",
        "target": "/different", "options": ("nodev", "noexec", "nosuid", "ro"),
        "optional_fields": ("unbindable",), "filesystem": "ramfs", "source": "different",
        "super_options": ("ro", "size=8192")}
    # A single-field mutation need not remain a valid complete mount tree.
    # Hash the exact parsed record, then separately verify policy validation.
    changed = replace(first.mount, **{field: changes[field]})
    assert keeper._digest(first.mount.payload()) != keeper._digest(changed.payload())


def test_nonlinux_cannot_enable_kernel_observer(tmp_path):
    if sys.platform.startswith("linux"):
        pytest.skip("Only the non-Linux refusal is checked by this fixture test")
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    retained = None
    try:
        with pytest.raises(keeper.KeeperObservationError, match="linux_required") as raised:
            keeper.RetainedKeeperProcObserver.open(fd, expected_pid=431, expected_start_time=12345,
                mount_manifest=manifest(), expected_cgroup="/fleet/slot-1")
        retained = raised.value.retained_observer
        assert retained is not None
    finally:
        if retained is not None:
            retained.close_observation_handles()
        os.close(fd)
