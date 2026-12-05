"""tools/supervisor/handles.py — 私有进程句柄与跨实例句柄绑定。

从 ``supervisor.py`` 拆出：``_Bound`` / ``_AttachedHandle`` / ``_OwnerHandle``
私有句柄、``_ManagedEntry``，以及 ``Supervisor`` 的 owner 记录 / 句柄查找
方法（``HandlesMixin``）。raw pid/cwd/env 只存在于这里的私有对象上，永不进入
manifest 或公开输出。
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from fleet_core.process.process_group import pid_alive, posix_group_alive, process_start_identity
from tools.supervisor.model import (TERMINAL_STATES, ManagedSessionManifest,
                                    validate_opaque)


def _atomic_replace_text(target: Path, content: str) -> None:
    """Atomically publish UTF-8 text through a unique same-directory file."""
    tmp: Path | None = None
    descriptor: int | None = None
    try:
        for _ in range(10):
            candidate = target.with_name(
                f"supervisor-{uuid.uuid4().hex}.json.tmp")
            try:
                descriptor = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o666,
                )
            except FileExistsError:
                continue
            tmp = candidate
            break
        if descriptor is None or tmp is None:
            raise FileExistsError("temporary supervisor file name unavailable")
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            descriptor = None
            stream.write(content)
        for attempt in range(6):
            try:
                os.replace(str(tmp), str(target))
                break
            except OSError as exc:
                # Independent Windows readers/replacers can briefly deny the
                # destination's delete access (5/32/33). Keep this one staged
                # file; persistent denial and all other I/O errors still fail.
                if getattr(exc, "winerror", None) not in {5, 32, 33} or attempt == 5:
                    raise
                time.sleep(0.01 * (attempt + 1))
        tmp = None
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass


class UnknownSessionError(KeyError):
    """Raised for a session id the Supervisor has no manifest for."""

    def __init__(self, session_id: str):
        super().__init__(f"unknown session: {session_id}")


@dataclass
class _Bound:
    """Mutable handle bundle for an owned process group.

    The durable manifest never stores the raw pid/cwd/env/argv so a
    recovered Supervisor cannot auto-restart it.  Optional native-resume
    identity here is in-memory only and is also copied onto ``_ManagedEntry``
    so it survives ``_release_handle``.
    """

    proc: Any = None
    group_id: str = ""
    native_file_path: str | None = None
    cwd: str | None = None
    env: dict[str, str] | None = None
    resume_token: str | None = None
    exe_path: str | None = None
    _abuf: bytes = b""
    _dropped: int = 0
    _truncated_lines: int = 0
    _lines: Any = None
    _queue: Any = None
    _reader_thread: Any = None
    _reader_started: bool = False
    _reader_eof: bool = False
    _reader_closed: bool = False
    _dropped_chunks: int = 0
    # Windows only: kill-on-close Job Object owning the whole spawned tree.
    _job: Any = None
    # Interactive ConPTY owns this handle through its final drain/close. The
    # supervisor may prove the tree empty but must not close its borrowed Job.
    _job_terminal_owned: bool = False
    # Proof for this owned Job, retained after its handle is released. A later
    # global PID snapshot cannot resurrect a fully reaped process incarnation.
    _job_reaped: bool = False


@dataclass
class _AttachedHandle:
    """Private handle for an EXISTING local process bound via ``attach_to_*``.

    ``pid`` / ``pgid`` / ``started_at`` / ``exe_path`` plus optional native
    resume identity (``native_file_path`` / ``cwd`` / ``env`` /
    ``resume_token``) live ONLY here — never on the durable manifest, never
    in any public status/JSON row.  ``proc`` stays ``None`` because the
    process was not spawned by the Supervisor, so there is no pipe/Popen to
    read; real backends signal it by the *process group* id
    (``os.killpg(pgid, …)``).
    """

    pid: int
    pgid: int
    started_at: str
    exe_path: str
    proc: Any = None
    native_file_path: str | None = None
    cwd: str | None = None
    env: dict[str, str] | None = None
    resume_token: str | None = None
    _abuf: bytes = b""


@dataclass
class _OwnerHandle(_AttachedHandle):
    """跨实例控制句柄：由另一个 Supervisor 实例 launch、经 owner 记录校验。

    与 adoption 一样按进程组（pgid）发信号、不持有管道；但身份来自本机
    owner 记录（pid + 启动身份），guard 失败时只丢弃句柄、绝不 detach /
    删除 manifest。
    """

    start_identity: str = ""


@dataclass
class _ManagedEntry:
    manifest: ManagedSessionManifest
    handle: Any = None  # GroupOps handle (live only after launch/resume)
    probe: Any = None   # the LIVE-identity reader used at attach (Task 9)
    # Private native-resume identity; persisted separately, never public.
    # Survives ``_release_handle`` so a naturally finished session can still
    # be resumed into the same native transcript (not SIGCONT, not /tmp).
    cwd: str | None = None
    env: dict[str, str] | None = None
    native_file_path: str | None = None
    resume_token: str | None = None
    exe_path: str | None = None
    persist_continuation: bool = False
    resume_options: list[str] = field(default_factory=list)
    native_cursor: int = 0
    native_output: str = field(default='', repr=False)
    model_config: dict | None = field(default=None, repr=False)
    restore_model: str | None = None
    control_lock: Any = field(default_factory=threading.RLock, repr=False,
                              compare=False)
    control_epoch: int = 0
    resume_pending: object | None = field(default=None, repr=False,
                                          compare=False)


def _stamp_private_identity(handle, entry) -> None:
    """Copy private native-resume fields between entry and live handle."""
    if entry is None:
        return
    names = ("cwd", "env", "native_file_path", "resume_token", "exe_path")
    for name in names:
        val = getattr(entry, name, None)
        if val is None and handle is not None:
            val = getattr(handle, name, None)
        if val is None:
            continue
        if name == "env" and isinstance(val, Mapping):
            val = dict(val)
        try:
            setattr(entry, name, val)
        except Exception:
            pass
        if handle is None:
            continue
        try:
            setattr(handle, name, val)
        except Exception:
            pass


class HandlesMixin:
    """``Supervisor`` 的句柄管理：owner 记录、磁盘 manifest 回读与跨实例绑定。"""

    # ---- cross-instance ownership ------------------------------------------ #

    def _owner_path(self, session_id: str) -> Path:
        return self._manifest_dir / "owners" / f"{session_id}{self.MANIFEST_SUFFIX}"

    def _write_owner(self, session_id: str, handle, *, strict: bool = False) -> None:
        """Best-effort：把 launch 实例的进程身份落到共享 manifest_dir。

        owner 记录与 manifest 分目录存放（``recover`` 的 ``*.json`` glob 不会
        误读），只在本机私有目录，永不进入任何公开输出。
        """
        try:
            ident = self._ops.owner_identity(handle)
        except Exception:
            ident = None
        if not ident:
            if strict:
                raise OSError("owner_identity_unavailable")
            return
        entry = self._entries.get(session_id)
        if entry is not None:
            ident = {**ident, 'process_group_id': entry.manifest.process_group_id,
                     'execution_id': entry.manifest.execution_id}
        target = self._owner_path(session_id)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if strict:
                from tools.runner_source import atomic_private_json
                atomic_private_json(target, ident)
            else:
                _atomic_replace_text(target, json.dumps(ident))
        except OSError:
            if strict:
                raise

    def _drop_owner(self, session_id: str) -> None:
        try:
            self._owner_path(session_id).unlink()
        except OSError:
            pass

    def _read_disk_manifest(self, session_id: str) -> ManagedSessionManifest | None:
        try:
            validate_opaque(session_id, "session_id")
        except ValueError:
            return None
        path = self._manifest_dir / f"{session_id}{self.MANIFEST_SUFFIX}"
        try:
            m = ManagedSessionManifest.from_json(path.read_text())
        except Exception:
            return None
        if (m.session_id != session_id or not m.process_group_id
                or m.machine_id != self._machine_id):
            return None
        return m

    def _refresh_from_disk(self, session_id: str) -> _ManagedEntry | None:
        """另一实例 launch 的会话：从共享 manifest_dir 读入（不持久化、无句柄）。"""
        if session_id in self._adoption_revoked:
            return None
        m = self._read_disk_manifest(session_id)
        if m is None:
            return None
        entry = self._entries.setdefault(session_id, _ManagedEntry(m, None))
        if entry.handle is None and entry.resume_pending is None:
            entry.manifest = m
        self._continuations.restore(entry)
        return entry

    def _rebind_owner(self, session_id: str, entry: _ManagedEntry):
        """无句柄会话的跨实例绑定。返回 ``(handle, code)``。

        * 可证明仍是同一进程（pid 存活 + 启动身份一致 + pgid 一致）→ 句柄；
        * 可证明 leader 与整组都已消失 → ``(None, "no_live_process")``；
        * 磁盘 manifest 已是终态 → 同步终态，``(None, <state>)``；
        * 其余一律 ``(None, "liveness_unknown")``——绝不当作已结束。
        """
        m = entry.manifest
        disk = self._read_disk_manifest(session_id)
        if disk is not None and disk.state in TERMINAL_STATES:
            m.state, m.reason, m.updated_at = disk.state, disk.reason, disk.updated_at
            return None, m.state
        try:
            raw = json.loads(self._owner_path(session_id).read_text())
            if not isinstance(raw, dict):
                return None, 'liveness_unknown'
            if m.execution_id is not None and (raw.get('execution_id') != m.execution_id
                    or raw.get('process_group_id') != m.process_group_id):
                return None, 'liveness_unknown'
            pid, pgid, start = int(raw["pid"]), int(raw["pgid"]), str(raw["start"])
        except FileNotFoundError:
            return None, "liveness_unknown"
        except (OSError, ValueError, TypeError, KeyError):
            return None, "liveness_unknown"
        if pid <= 0 or pgid <= 0 or not start:
            return None, "liveness_unknown"
        leader = pid_alive(pid)
        if leader is None:
            return None, "liveness_unknown"
        if leader:
            if process_start_identity(pid) != start:
                return None, "liveness_unknown"  # pid 已被复用或身份不可读
            if os.name != "nt":
                try:
                    if os.getpgid(pid) != pgid:
                        return None, "liveness_unknown"
                except OSError:
                    return None, "liveness_unknown"
            handle = _OwnerHandle(pid=pid, pgid=pgid, started_at="",
                                  exe_path="", start_identity=start)
            entry.handle = handle
            return handle, ""
        if os.name == "nt":
            # Windows children can outlive their root. The original Job Object
            # handle is process-local and a restarted Supervisor cannot query
            # it, so a dead owner PID alone is not evidence that its tree is
            # gone. Enumerate the still-parented descendants; if any remain or
            # enumeration/liveness is uncertain, never publish a terminal
            # "already finished" receipt for the session.
            try:
                descendants_alive = self._ops.owner_descendants_alive(pid)
            except Exception:
                return None, "liveness_unknown"
            if descendants_alive is not False:
                return None, "liveness_unknown"
            return None, "no_live_process"
        # leader 已不在：组内仍有成员时无法证明 pgid 未被复用 → unknown。
        if posix_group_alive(pgid):
            return None, "liveness_unknown"
        return None, "no_live_process"

    def _live_handle(self, session_id: str, entry: _ManagedEntry):
        """``(handle, code)``：已有句柄直接返回，否则尝试跨实例绑定。"""
        if entry.handle is not None:
            return entry.handle, ""
        return self._rebind_owner(session_id, entry)

    def _handle_of(self, session_id: str):
        entry = self._entries.get(session_id)
        if entry is None:
            raise UnknownSessionError(session_id)
        return entry.handle

    def _release_handle(self, session_id: str) -> None:
        """Drop the private OS handle so no raw pid/cwd/argv remains live."""
        entry = self._entries.get(session_id)
        if entry is not None:
            entry.handle = None
