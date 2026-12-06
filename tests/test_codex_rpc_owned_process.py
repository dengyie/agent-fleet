"""The RPC codec borrows exactly one freshly owned GroupOps private pipe pair."""
from __future__ import annotations

import concurrent.futures
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from fleet_core.identity import ProcessIdentity
from tools.providers import codex_app_server_codec as codec
from tools.supervisor import group_ops
from tools.supervisor.handles import _AttachedHandle, _Bound

ROOT = Path(__file__).resolve().parents[1]
PEER = ROOT / "tests/fixtures/providers/codex_app_server_peer.py"
POSIX = pytest.mark.skipif(os.name == "nt", reason="Real POSIX session/pipe ownership check")


def _transport():
    return codec.CodexAppServerTransport(["PRIVATE_DO_NOT_SPAWN"], request_timeout=.5, write_timeout=.5, close_timeout=.5)


def _rpc(ops, tmp_path, mode="bootstrap-turn-inProgress"):
    return ops.create_rpc([sys.executable, "-u", str(PEER), mode], str(tmp_path), {})


@POSIX
def test_owned_start_initializes_exact_single_group_child_without_second_spawn(tmp_path, monkeypatch, capsys):
    ops = group_ops.POSIXGroupOps()
    spawned = []
    original = group_ops.popen_local
    def spawn(argv, **kwargs):
        spawned.append(kwargs)
        return original(argv, **kwargs)
    monkeypatch.setattr(group_ops, "popen_local", spawn)
    handle = _rpc(ops, tmp_path)
    transport = _transport()
    try:
        assert len(spawned) == 1
        assert spawned[0]["stdin"] == subprocess.PIPE and spawned[0]["stdout"] == subprocess.PIPE
        assert spawned[0]["stderr"] == subprocess.DEVNULL and spawned[0]["start_new_session"] is True
        assert os.getpgid(handle.proc.pid) == handle.proc.pid
        with mock.patch.object(codec.local_process, "popen", side_effect=AssertionError("second spawn")):
            transport.start_owned(ops, handle)
        assert transport._process is handle.proc and transport.ready
        assert transport.start_turn("PRIVATE_THREAD", "PRIVATE_PROMPT").turn_id == "PRIVATE_TURN"
        assert "PRIVATE" not in repr(handle) and str(tmp_path) not in repr(handle)
        assert capsys.readouterr() == ("", "")
    finally:
        transport.close()
        ops.close_rpc(handle, timeout=.5)
    assert handle.proc.poll() is not None
    assert not ops.group_alive(handle)


@POSIX
def test_owned_rpc_forbids_both_group_pump_and_windows_reader_before_and_after_claim(tmp_path):
    ops = group_ops.POSIXGroupOps()
    handle = _rpc(ops, tmp_path)
    transport = _transport()
    try:
        for pump in [lambda: ops.pump(handle, .01), lambda: group_ops.WindowsGroupOps()._ensure_reader(handle)]:
            with pytest.raises(group_ops.GroupError, match="rpc_pipe_owned"):
                pump()
        transport.start_owned(ops, handle)
        with pytest.raises(group_ops.GroupError, match="rpc_pipe_owned"):
            ops.pump(handle, .01)
        assert not handle._reader_started
    finally:
        transport.close()
        ops.close_rpc(handle, timeout=.5)


@POSIX
def test_foreign_ops_ordinary_attached_and_arbitrary_handles_cannot_claim_pipes(tmp_path):
    ops = group_ops.POSIXGroupOps()
    handle = _rpc(ops, tmp_path)
    try:
        for owner, candidate in [(group_ops.POSIXGroupOps(), handle), (ops, object()),
                                 (ops, _Bound(proc=handle.proc)),
                                 (ops, _AttachedHandle(pid=handle.proc.pid, pgid=handle.proc.pid, started_at="", exe_path=""))]:
            transport = _transport()
            with pytest.raises(codec.CodexAppServerError, match="invalid_owned_process"):
                transport.start_owned(owner, candidate)
            transport.close()
            assert handle.proc.poll() is None
        transport = _transport()
        transport.start_owned(ops, handle)
        transport.close()
    finally:
        ops.close_rpc(handle, timeout=.5)


@POSIX
def test_one_attach_is_atomic_and_second_codec_close_does_not_kill_first_owner(tmp_path):
    ops = group_ops.POSIXGroupOps()
    handle = _rpc(ops, tmp_path)
    first, second = _transport(), _transport()
    try:
        first.start_owned(ops, handle)
        with pytest.raises(codec.CodexAppServerError, match="invalid_owned_process"):
            second.start_owned(ops, handle)
        second.close()
        assert first.ready and handle.proc.poll() is None
        assert first.start_turn("PRIVATE_THREAD", "PRIVATE_PROMPT").turn_id == "PRIVATE_TURN"
        with pytest.raises(codec.CodexAppServerError, match="already_started"):
            first.start_owned(ops, handle)
    finally:
        first.close()
        second.close()
        ops.close_rpc(handle, timeout=.5)


@POSIX
def test_concurrent_claims_return_exactly_one_lease_and_release_owner_capacity(tmp_path):
    ops = group_ops.POSIXGroupOps()
    handle = _rpc(ops, tmp_path)
    try:
        def claim():
            try:
                return ops.claim_rpc(handle)
            except group_ops.GroupError:
                return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            leases = list(pool.map(lambda _: claim(), range(8)))
        assert len([lease for lease in leases if lease is not None]) == 1
        assert len(ops._rpc_records) == 1
    finally:
        assert ops.close_rpc(handle, timeout=.5) is True
        assert ops.close_rpc(handle, timeout=.5) is True
    assert ops._rpc_records == {}


@POSIX
def test_codec_rejects_callback_lookalike_without_calling_foreign_object(tmp_path):
    ops = group_ops.POSIXGroupOps()
    handle = _rpc(ops, tmp_path)
    foreign = mock.Mock()
    transport = _transport()
    try:
        with pytest.raises(codec.CodexAppServerError, match="invalid_owned_process"):
            transport.start_owned(foreign, handle)
        foreign.claim_rpc.assert_not_called()
        foreign.close_rpc.assert_not_called()
        assert handle.proc.poll() is None
    finally:
        transport.close()
        ops.close_rpc(handle, timeout=.5)


@POSIX
def test_close_rpc_keeps_unconfirmed_group_record_for_bounded_later_reap(tmp_path, monkeypatch):
    ops = group_ops.POSIXGroupOps()
    handle = _rpc(ops, tmp_path)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(ops, "group_alive", lambda _: True)
            assert ops.close_rpc(handle, timeout=.01) is False
        assert len(ops._rpc_records) == 1
        assert ops.close_rpc(handle, timeout=.5) is True
        assert ops._rpc_records == {}
    finally:
        ops.close_rpc(handle, timeout=.5)


@POSIX
def test_lease_pins_original_pipe_objects_after_claim(tmp_path):
    ops = group_ops.POSIXGroupOps()
    handle = _rpc(ops, tmp_path)
    transport = _transport()
    original_stdin, original_stdout = handle.proc.stdin, handle.proc.stdout
    replacement_in = open(os.devnull, "wb", buffering=0)  # noqa: SIM115 - closed in finally after ownership assertions.
    replacement_out = open(os.devnull, "rb", buffering=0)  # noqa: SIM115 - closed in finally after ownership assertions.
    try:
        transport.start_owned(ops, handle)
        handle.proc.stdin, handle.proc.stdout = replacement_in, replacement_out
        assert transport._stdin is original_stdin and transport._stdout is original_stdout
        assert transport.start_turn("PRIVATE_THREAD", "PRIVATE_PROMPT").turn_id == "PRIVATE_TURN"
        transport.close()
        assert not replacement_in.closed and not replacement_out.closed
        assert original_stdin.closed and original_stdout.closed
    finally:
        handle.proc.stdin, handle.proc.stdout = original_stdin, original_stdout
        transport.close()
        ops.close_rpc(handle, timeout=.5)
        replacement_in.close()
        replacement_out.close()


@POSIX
@pytest.mark.parametrize("fault", ["owner", "child-start", "stdin", "stdout", "closed", "reader"])
def test_claim_revalidates_same_process_child_and_private_pipe_identity(tmp_path, monkeypatch, fault):
    ops = group_ops.POSIXGroupOps()
    handle = _rpc(ops, tmp_path)
    transport = _transport()
    original_stdin, original_stdout = handle.proc.stdin, handle.proc.stdout
    try:
        if fault == "owner":
            monkeypatch.setattr(ProcessIdentity, "current", classmethod(lambda cls: ProcessIdentity(99999999, "FOREIGN")))
        elif fault == "child-start":
            original = ProcessIdentity.of
            monkeypatch.setattr(ProcessIdentity, "of", classmethod(lambda cls, pid: ProcessIdentity(pid, "REUSED") if pid == handle.proc.pid else original(pid)))
        elif fault == "stdin":
            handle.proc.stdin = open(os.devnull, "wb", buffering=0)  # noqa: SIM115 - restored and closed in finally.
        elif fault == "stdout":
            handle.proc.stdout = open(os.devnull, "rb", buffering=0)  # noqa: SIM115 - restored and closed in finally.
        elif fault == "closed":
            handle.proc.stdin.close()
        elif fault == "reader":
            handle._reader_started = True
        with pytest.raises(codec.CodexAppServerError, match="invalid_owned_process"):
            transport.start_owned(ops, handle)
        assert not transport.ready
    finally:
        monkeypatch.undo()
        if handle.proc.stdin is not original_stdin:
            handle.proc.stdin.close()
            handle.proc.stdin = original_stdin
        if handle.proc.stdout is not original_stdout:
            handle.proc.stdout.close()
            handle.proc.stdout = original_stdout
        transport.close()
        ops.close_rpc(handle, timeout=.5)


@POSIX
def test_owned_handshake_failure_closes_original_group_without_native_replay(tmp_path):
    ops = group_ops.POSIXGroupOps()
    handle = _rpc(ops, tmp_path, "initialize-missing-field")
    transport = _transport()
    with pytest.raises(codec.CodexAppServerError, match="invalid_initialize_response"):
        transport.start_owned(ops, handle)
    assert handle.proc.poll() is not None
    assert not ops.group_alive(handle)
    transport.close()


@POSIX
def test_close_rpc_reaps_descendant_even_after_root_exits(tmp_path):
    ops = group_ops.POSIXGroupOps()
    ready = tmp_path / "child-ready"
    source = "import subprocess,sys; from pathlib import Path; subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); Path(sys.argv[1]).write_text('ready')"
    handle = ops.create_rpc([sys.executable, "-u", "-c", source, str(ready)], str(tmp_path), {})
    try:
        handle.proc.wait(timeout=1)
        assert ready.read_text() == "ready" and handle.proc.poll() == 0
        assert ops.group_alive(handle)
        ops.close_rpc(handle, timeout=.5)
        assert handle.proc.poll() is not None and not ops.group_alive(handle)
    finally:
        ops.close_rpc(handle, timeout=.5)


@POSIX
def test_legacy_create_keeps_closed_stdin_merged_stderr_and_pump(tmp_path):
    ops = group_ops.POSIXGroupOps()
    handle = ops.create([sys.executable, "-c", "print('legacy-line')"], str(tmp_path), {})
    rows = []
    try:
        assert handle.proc.stdin is None and handle.proc.stderr is None
        assert ops.pump(handle, 1, rows.append) == "line"
        assert rows == ["legacy-line"]
        with pytest.raises(group_ops.GroupError, match="invalid_rpc_owner"):
            ops.claim_rpc(handle)
        handle.proc.wait(timeout=1)
    finally:
        ops.group_kill(handle, group_ops._SIGKILL)
        ops.proc_wait(handle, timeout=.5)
        ops.close(handle)


class _FakeJob:
    def __init__(self, events, fail=False):
        self.events, self.fail = events, fail
        self.active = 0
    def start(self, handle):
        self.events.append(("assign-before-resume", handle))
        if self.fail:
            raise OSError("PRIVATE_NATIVE_FAILURE")
    def terminate(self):
        self.events.append(("terminate-job",))
        return True
    def active_processes(self):
        return self.active
    def release(self):
        self.events.append(("release-job",))
    def close(self):
        self.events.append(("close-job",))


class _FakeProc:
    def __init__(self):
        stdin_r, stdin_w = os.pipe()
        stdout_r, stdout_w = os.pipe()
        self.stdin, self.stdout = os.fdopen(stdin_w, "wb", buffering=0), os.fdopen(stdout_r, "rb", buffering=0)
        self._other = [os.fdopen(stdin_r, "rb", buffering=0), os.fdopen(stdout_w, "wb", buffering=0)]
        self.stderr = None
        self.pid, self._handle, self.rc = 424242, 777, None
    def poll(self):
        return self.rc
    def kill(self):
        self.rc = 1
    def wait(self, timeout=None):
        if self.rc is None:
            raise subprocess.TimeoutExpired("PRIVATE_ARGV", timeout)
        return self.rc
    def close(self):
        for stream in [self.stdin, self.stdout, *self._other]:
            stream.close()


def test_windows_rpc_requires_job_and_assigns_suspended_before_pipe_claim(tmp_path, monkeypatch):
    events, seen = [], {}
    proc = _FakeProc()
    job = _FakeJob(events)
    def spawn(argv, **kwargs):
        seen.update(kwargs)
        events.append(("spawn",))
        return proc
    monkeypatch.setattr(group_ops, "popen_local", spawn)
    monkeypatch.setattr(group_ops.WindowsGroupOps, "_new_job", staticmethod(lambda: job))
    monkeypatch.setattr(ProcessIdentity, "of", classmethod(lambda cls, pid: ProcessIdentity(pid, "fixed-start")))
    monkeypatch.setattr(ProcessIdentity, "alive", lambda self: True)
    monkeypatch.setattr(group_ops, "process_start_identity", lambda pid: "fixed-start")
    ops = group_ops.WindowsGroupOps()
    try:
        handle = ops.create_rpc(["PRIVATE_ARGV"], str(tmp_path), {"PRIVATE_ENV": "secret"})
        assert seen["creationflags"] & 0x00000004
        assert seen["stdin"] == seen["stdout"] == subprocess.PIPE and seen["stderr"] == subprocess.DEVNULL
        assert events == [("spawn",), ("assign-before-resume", 777)]
        lease = ops.claim_rpc(handle)
        assert lease.process is proc and "PRIVATE" not in repr(lease)
        assert not handle._reader_started
        with pytest.raises(group_ops.GroupError, match="rpc_pipe_owned"):
            ops.pump(handle, .01)
    finally:
        proc.rc = 0
        if "handle" in locals():
            ops.close_rpc(handle, timeout=.1)
        proc.close()


def test_windows_rpc_without_job_fails_before_spawn(tmp_path, monkeypatch):
    monkeypatch.setattr(group_ops.WindowsGroupOps, "_new_job", staticmethod(lambda: None))
    spawn = mock.Mock(side_effect=AssertionError("must not spawn"))
    monkeypatch.setattr(group_ops, "popen_local", spawn)
    with pytest.raises(group_ops.GroupError, match="rpc_job_unavailable"):
        group_ops.WindowsGroupOps().create_rpc(["PRIVATE_ARGV"], str(tmp_path), {})
    spawn.assert_not_called()


def test_windows_rpc_assignment_failure_never_leaves_unowned_child(tmp_path, monkeypatch):
    events, proc = [], _FakeProc()
    job = _FakeJob(events, fail=True)
    monkeypatch.setattr(group_ops, "popen_local", lambda *args, **kwargs: proc)
    monkeypatch.setattr(group_ops.WindowsGroupOps, "_new_job", staticmethod(lambda: job))
    try:
        with pytest.raises(group_ops.GroupError, match="spawn_failed") as caught:
            group_ops.WindowsGroupOps().create_rpc(["PRIVATE_ARGV"], str(tmp_path), {})
        assert proc.rc is not None and ("close-job",) in events
        assert "PRIVATE" not in str(caught.value)
    finally:
        proc.close()


@pytest.mark.skipif(os.name != "nt", reason="Requires real Windows Job and pipe identity APIs")
def test_real_windows_owned_literal_peer(tmp_path):
    ops = group_ops.WindowsGroupOps()
    handle = _rpc(ops, tmp_path)
    transport = _transport()
    try:
        transport.start_owned(ops, handle)
        assert transport.start_turn("PRIVATE_THREAD", "PRIVATE_PROMPT").turn_id == "PRIVATE_TURN"
    finally:
        transport.close()
        ops.close_rpc(handle, timeout=.5)
