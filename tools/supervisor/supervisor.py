"""tools/supervisor/supervisor.py — 受管 CLI 进程生命周期（Task 8）。

进程组操作被收敛在一个小的 ``GroupOps`` 接口之后。Linux 使用真实
``os.killpg`` + cgroup v2 检测；macOS 也使用 ``os.killpg``（无 cgroup）。

抽象约束（与全局枢纽约束一致）：

- 永不执行任意远程 shell / ``sh -c`` / tmux 命令；
- 永不注入任意 stdin；
- 只有固定枚举的 action（``CONTROL_ACTIONS``）；
- 没有归属证明的既有进程永不被自动 adoption；
- 通过 ``escaped`` 检测逃逸进程并降级 terminate 结果。
- 输出读取是 deadline-safe 的（``select`` + 有界行缓冲），不会在读管道上
  阻塞越过超时。

模块布局：进程组后端与有界输出缓冲在 ``group_ops``；私有句柄与跨实例
句柄绑定在 ``handles``（``HandlesMixin``）；原生会话续接在 ``native_resume``
（``NativeResumeMixin``）。这些名字仍全部从本模块 re-export。

公开输出（``status`` / manifest）永远不包含 pid、cwd、argv、env、command、
path 或 token/secret；``process_group_id`` 是 opaque ``grp_<hex>``，绝不会
是裸 leader PID。
"""
from __future__ import annotations

import os
import platform as _platform_mod
# tests patch ``subprocess.Popen/run`` through this module's attribute.
import subprocess  # noqa: F401
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence, TYPE_CHECKING

if TYPE_CHECKING:
    from tools.supervisor.execution_capacity import CapacityLease

from report_schema import INSTANCE_FAMILIES
from fleet_core.process.process_group import process_start_identity

from tools.supervisor.model import (
    GROUP_CAPABILITY_CGROUP,
    LAUNCHING,
    PAUSED,
    QUARANTINED,
    RUNNING,
    TERMINATED,
    TERMINAL_STATES,
    ManagedSessionManifest,
    new_opaque_id,
    validate_opaque,
)
# Split-out modules.  Every name stays importable from this module (tests,
# hub and tools import / patch ``tools.supervisor.supervisor.<name>``).
from tools.supervisor.group_ops import (  # noqa: F401
    _ABUF_MAX,
    _LINE_MAX,
    _SIGCONT,
    _SIGKILL,
    _SIGSTOP,
    _SIGTERM,
    GroupError,
    GroupOps,
    LinuxGroupOps,
    MacGroupOps,
    POSIXGroupOps,
    WindowsGroupOps,
    _bounded_spawn_env,
    _buffer_chunk,
    _finish_line,
    _handle_pid,
    _pending_lines,
    validate_command,
)
from tools.supervisor.handles import (  # noqa: F401
    HandlesMixin,
    UnknownSessionError,
    _AttachedHandle,
    _Bound,
    _ManagedEntry,
    _OwnerHandle,
    _atomic_replace_text,
    _stamp_private_identity,
)
from tools.supervisor.native_resume import (  # noqa: F401
    _NATIVE_RESUME_FAMILIES,
    _RESUME_FORBIDDEN_FLAGS,
    _RESUME_VERIFIABLE_FAMILIES,
    _SESSION_PATH_RESUME_FAMILIES,
    NativeResumeMixin,
    _live_process_cwd,
    _native_resume_argv,
    _native_resume_identity,
    _resume_token_from_native_path,
)
from tools.supervisor.native_requests import NativeRequestMixin

# --------------------------------------------------------------------------- #
# Fixed control surface (the ONLY actions a Supervisor knows).
# --------------------------------------------------------------------------- #

CONTROL_ACTIONS = frozenset({
    "pause_session",
    "resume_session",
    "terminate_session",
    "quarantine_session",
    "cancel_attempt",
    "adopt",
    "detach",
    "append_user_turn",
    "apply_local_profile",
    "configure_model",
    "answer_native_request",
    "manage_provider_account",
    "steer_native_turn",
    "interrupt_native_turn",
})

# Bounded outcome codes for every control action.  Every persisted
# ``manifest.reason`` — success and failure paths alike — must be a member of
# this fixed enum; writes are routed through ``Supervisor._set_reason`` so the
# invariant holds by construction.
_CONTROL_OUTCOMES = frozenset({
    "paused", "pause", "quarantined", "quarantine", "running",
    "resumed", "recovered",
    "pause_failed", "quarantine_failed", "resume_failed",
    "terminated", "terminated_forced", "escape_unverified",
    "group_remaining", "completed",
    "already_finished", "no_live_process", "control_failed",
    "appended", "applied", "answered", "unknown_profile", "family_mismatch",
    "resume_unverified", "unsupported_action",
    # 跨实例控制时无法证明进程身份/存活：既不是成功也不是 already_finished。
    "liveness_unknown",
})

# Post-exit tail-flush bounds: per-pump step, inactivity and total budgets.
_FLUSH_STEP = 0.2
_FLUSH_BUDGET = 2.0
# Dense JSON tails also pay for synchronous encrypted, fsynced capture on
# Windows. Allow a finite two-minute drain while retaining the quiet-pipe cap.
_FLUSH_TOTAL_BUDGET = 120.0


# --------------------------------------------------------------------------- #
# Supervisor
# --------------------------------------------------------------------------- #

@dataclass
class ManagedRunResult:
    """Bounded result of a managed execution (no raw exceptions/paths)."""

    exit_code: int
    log_tail: str = ""
    timed_out: bool = False
    aborted: bool = False
    outcome: str = ""  # bounded terminate/control outcome code


class Supervisor(HandlesMixin, NativeResumeMixin, NativeRequestMixin):
    """Local authority over managed CLI process groups."""

    MANIFEST_SUFFIX = ".json"

    def __init__(
        self,
        manifest_dir,
        machine_id: str,
        ops: GroupOps | None = None,
    ):
        self._machine_id = validate_opaque(machine_id, "machine_id")
        self._manifest_dir = Path(manifest_dir)
        self._manifest_dir.mkdir(parents=True, exist_ok=True)
        if ops is None:
            system = _platform_mod.system().lower()
            if system == "linux":
                ops = LinuxGroupOps()
            elif system == "windows":
                ops = WindowsGroupOps()
            else:
                ops = MacGroupOps()
        self._ops = ops
        self._entries: dict[str, _ManagedEntry] = {}
        from tools.supervisor.continuation import ContinuationStore
        self._continuations = ContinuationStore(self._manifest_dir)
        #: Bounded in-memory mark of REVOKED adoptions (never persisted, never
        #: public; keeps ``detach`` / ``all_status`` / ``get`` semantics
        #: byte-identical).  Keyed by session id -> fixed code
        #: ``"adoption_revoked"``.  A session the probe already detached is
        #: answered with that bounded code by ``validate_attached_identity``
        #: instead of the generic unknown_session — the operator revoked this
        #: seat; the guard refuses BEFORE any signal.
        self._adoption_revoked: dict[str, str] = {}
        # Interactive PTY/ConPTY objects are process-local and deliberately
        # never serialized.  Durable ownership still uses the normal manifest
        # and owner record below.
        self._interactive_terminals: dict[str, Any] = {}
        self._runtime_input_owners: dict[str, Any] = {}

    def claim_runtime_input(self, cfg, registry, binding, *, enabled=False,
                            binding_verifier=None, release_verifier=None):
        """Explicit private worker seam; construction enables no live actions."""
        from tools.supervisor.runtime_input import claim_runtime_input
        return claim_runtime_input(self, cfg, registry, binding, enabled=enabled,
            binding_verifier=binding_verifier, release_verifier=release_verifier)

    def register_runtime_input_owner(self, worker, *, enabled=False):
        """Register only an already-proven owner; never launch or rediscover it."""
        from tools.supervisor.runtime_input_control import RuntimeInputOwner
        return RuntimeInputOwner.register(self, worker, enabled=enabled)

    # ---- launch ----------------------------------------------------------- #

    def launch(
        self,
        *,
        agent: str,
        command: Sequence[str],
        cwd: str,
        env_allowlist: Mapping[str, str],
        session_id: str | None = None,
        attempt_id: str | None = None,
        capability_manifest: Mapping[str, Any] | None = None,
        capacity_lease: CapacityLease | None = None,
    ) -> ManagedSessionManifest:
        """Launch an allowlisted CLI as a fresh managed process group.

        The manifest's ``process_group_id`` is the opaque ``grp_<hex>`` here —
        the raw OS leader PID stays on the private handle and is never written
        to the durable manifest nor to any public status row.
        """
        if not validate_command(command):
            raise ValueError("command must be a non-empty argv list")

        session_id = validate_opaque(
            session_id if session_id is not None else new_opaque_id("sess"),
            "session_id")
        attempt_id = (validate_opaque(attempt_id, "attempt_id")
                      if attempt_id is not None else None)

        group_caps, _ver = self._ops.capability()
        group_id = new_opaque_id("grp")
        cap_manifest = dict(capability_manifest or {})
        now = _rfc3339()
        manifest = ManagedSessionManifest(
            session_id=session_id,
            machine_id=self._machine_id,
            process_group_id=group_id,
            agent=str(agent)[:32] or "unknown",
            attempt_id=attempt_id,
            state=RUNNING,
            group_capability=group_caps,
            platform=self._ops._platform,
            capability_manifest=cap_manifest,
            created_at=now,
            updated_at=now,
        )
        from tools.supervisor.native_resume import continuation_options
        if (agent == 'agy' and len(command) > 1
                and command[1].replace('\\', '/').endswith('/providers/agy_worker.py')):
            if '--control-dir' in command:
                raise ValueError('acp control directory is Supervisor-owned')
            command = [*command, '--control-dir', str((self._manifest_dir / 'acp' / session_id).resolve())]
        if capacity_lease is not None:
            manifest.execution_id = new_opaque_id('exec')
            capacity_lease.arm(session_id, manifest.execution_id)
            manifest.state = LAUNCHING
            self._persist(manifest)
        try:
            handle = self._ops.create(command, cwd, env_allowlist)
        except GroupError as exc:
            if capacity_lease is not None and exc.process_absent:
                self._mark_terminated(manifest, 'no_live_process')
            raise
        manifest.state = RUNNING
        entry = _ManagedEntry(
            manifest, handle,
            cwd=str(cwd) if cwd else None,
            env=dict(env_allowlist) if isinstance(env_allowlist, Mapping) else {},
            exe_path=str(command[0]) if command else None,
            resume_options=continuation_options(agent, command),
            persist_continuation=(agent in _NATIVE_RESUME_FAMILIES and not
                {'--ephemeral', '--no-session-persistence', '--no-session'} & set(command)),
        )
        _stamp_private_identity(handle, entry)
        self._entries[session_id] = entry
        # process_group_id stays the opaque id; the real pid is never copied.
        # cwd/env stay on the private entry so they survive handle release.
        try:
            self._persist(manifest)
            self._write_owner(session_id, handle, strict=capacity_lease is not None)
        except BaseException:
            self._reap_unpublished_spawn(entry, handle)
            raise
        self._maybe_prune()
        return manifest

    def launch_interactive(
        self, *, agent: str, command: Sequence[str], cwd: str,
        env_allowlist: Mapping[str, str], session_id: str | None = None,
        attempt_id: str | None = None,
        capability_manifest: Mapping[str, Any] | None = None,
        terminal, size: tuple[int, int] = (80, 24), on_reserved=None,
    ) -> ManagedSessionManifest:
        """Reserve exactly one local launch before creating its owned process.

        The private admission digest and normal owner/manifest records survive
        a response loss. A crash between reservation and ownership is unknown;
        it can never trigger a second spawn for the same session identifier.
        """
        import hashlib
        import json
        from fleet_core.locking import OwnedLock, LockBusy
        from tools.runner_source import atomic_private_json
        from session_schema import is_valid_session_id
        from agent_profiles import PROFILES
        from tools.supervisor.native_resume import continuation_options, interactive_resume_recipe

        if not validate_command(command):
            raise ValueError("invalid_command")
        if agent not in PROFILES or not PROFILES[agent].executable:
            raise ValueError("unknown_agent_family")
        if terminal is None or not callable(getattr(terminal, "spawn", None)):
            raise ValueError("terminal_required")
        session_id = session_id or new_opaque_id("runner_cli")
        if not is_valid_session_id(session_id) or not all(
                c.isascii() and (c.isalnum() or c in "_-") for c in session_id):
            raise ValueError("invalid_session_id")
        attempt_id = validate_opaque(attempt_id, "attempt_id") if attempt_id else None
        directory = Path(cwd).resolve(strict=True)
        if not directory.is_dir():
            raise ValueError("invalid_project")
        env = _bounded_spawn_env(env_allowlist)
        digest = hashlib.sha256(json.dumps({
            "agent": agent, "command": list(command), "cwd": str(directory),
            "environment": env, "attempt_id": attempt_id,
            "machine_id": self._machine_id,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        admission = self._owner_path(session_id).with_suffix(".launch.json")
        lock = OwnedLock(self._manifest_dir / "launch-locks" / (session_id + ".lock"),
                         "agf-launch")
        try:
            lock.acquire(timeout=2)
        except LockBusy:
            raise GroupError("session_busy") from None
        try:
            if admission.exists() or (self._manifest_dir / (session_id + ".json")).exists():
                try:
                    raw = admission.read_bytes()
                    saved = json.loads(raw) if len(raw) <= 4096 else None
                except (OSError, ValueError):
                    saved = None
                if not isinstance(saved, dict) or saved.get("digest") != digest:
                    raise GroupError("session_id_conflict")
                existing = self._entries.get(session_id)
                manifest = existing.manifest if existing else self._read_disk_manifest(session_id)
                if manifest is None or manifest.agent != agent:
                    raise GroupError("launch_unknown")
                return manifest
            atomic_private_json(admission, {"version": 1, "digest": digest})
            kind = "conpty" if self._ops._platform == "windows" else "pty"
            now = _rfc3339()
            manifest = ManagedSessionManifest(
                session_id=session_id, machine_id=self._machine_id,
                process_group_id=new_opaque_id("grp"), agent=agent,
                attempt_id=attempt_id, state="launching",
                group_capability="process_group_only", platform=self._ops._platform,
                capability_manifest={"launch_origin": "agf", "terminal_kind": kind,
                    "native_identity_state": "pending", "resume": False},
                created_at=now, updated_at=now)
            self._persist(manifest)
            try:
                if on_reserved is not None:
                    on_reserved(manifest)
                terminal.spawn(command, directory, env, size=size)
                proc = getattr(terminal, "child", None)
                if proc is None:
                    raise GroupError("terminal_spawn_failed")
                handle = _Bound(proc=proc, _job=getattr(terminal, "job", None),
                                _job_terminal_owned=True)
                entry = _ManagedEntry(manifest, handle, cwd=str(directory), env=env,
                    exe_path=str(command[0]), persist_continuation=interactive_resume_recipe(agent, list(command)),
                    resume_options=continuation_options(agent, command))
                _stamp_private_identity(handle, entry)
                self._entries[session_id] = entry
                self._interactive_terminals[session_id] = terminal
                self._write_owner(session_id, handle, strict=True)
                manifest.state = RUNNING
                self._persist(manifest)
            except BaseException:
                cleanup_failed = False
                try:
                    terminal.close()
                except Exception:
                    cleanup_failed = True
                manifest.state = TERMINATED
                manifest.reason = "escape_unverified" if cleanup_failed else "control_failed"
                self._interactive_terminals.pop(session_id, None)
                self._release_handle(session_id)
                try:
                    self._persist(manifest)
                except Exception:
                    pass
                raise
            return manifest
        finally:
            lock.release()

    def interactive_state(self, session_id: str) -> str:
        """Report owned liveness conservatively, including another instance."""
        try:
            manifest = self.get(session_id)
        except (KeyError, ValueError, OSError):
            return "unknown"
        if manifest.capability_manifest.get("launch_origin") != "agf":
            return "unknown"
        if manifest.state in TERMINAL_STATES:
            return "terminated"
        entry = self._entries[session_id]
        try:
            handle, code = self._live_handle(session_id, entry)
            if handle is None:
                return "terminated" if code == "no_live_process" else "unknown"
            if self._guard_adopted(session_id):
                return "unknown"
            return "active" if self._group_alive_checked(handle) else "terminated"
        except Exception:
            return "unknown"

    def complete_interactive(self, session_id: str, exit_code: int, identity=None) -> str:
        """Finalize an owned terminal only after its entire process tree is gone.

        Another control client's terminal fence always wins over natural exit.
        A supplied identity is revalidated by the local native identity adapter
        and retained privately; the public manifest contains bounded evidence.
        """
        from fleet_core.process.process_group import posix_group_only_zombies
        self.get(session_id)
        entry = self._entries[session_id]
        with entry.control_lock:
            m = entry.manifest
            if m.capability_manifest.get("launch_origin") != "agf":
                return "unsupported_action"
            disk = self._read_disk_manifest(session_id)
            if disk is not None and disk.state in TERMINAL_STATES and disk.reason != "completed":
                entry.manifest = disk
                self._interactive_terminals.pop(session_id, None)
                self._release_handle(session_id)
                return disk.reason or "terminated"
            handle = entry.handle
            terminal = self._interactive_terminals.get(session_id)
            gone = bool(terminal is not None and getattr(terminal, "cleanup_verified", False)
                        and terminal.child.poll() is not None)
            if not gone and handle is not None:
                try:
                    gone = not self._ops.group_alive(handle)
                    if not gone and os.name != "nt" and handle.proc.poll() is not None:
                        gone = posix_group_only_zombies(handle.proc.pid)
                except Exception:
                    gone = False
            if not gone:
                self._set_reason(m, "escape_unverified")
                return "escape_unverified"
            if identity is not None:
                self.bind_interactive_identity(session_id, identity)
            self._interactive_terminals.pop(session_id, None)
            self._release_handle(session_id)
            self._mark_terminated(m, "completed" if exit_code == 0 else "control_failed")
            return m.reason

    def bind_interactive_identity(self, session_id: str, identity) -> bool:
        """Accept only a revalidated native identity for the original project."""
        self.get(session_id)
        entry = self._entries[session_id]
        if entry.manifest.capability_manifest.get("launch_origin") != "agf":
            return False
        try:
            from tools.interactive.native_identity import verify_identity
            verified = verify_identity(identity, family=entry.manifest.agent, cwd=Path(entry.cwd))
            if not verified:
                return False
            native = dict(verified) if isinstance(verified, Mapping) else dict(identity)
            entry.resume_token = native["resume_token"]
            entry.native_file_path = native["native_file_path"]
            if not self._continuations.save(entry):
                return False
        except (ImportError, KeyError, ValueError, TypeError, OSError):
            return False
        entry.manifest.capability_manifest = {**entry.manifest.capability_manifest,
            "native_identity_state": "verified", "resume": bool(entry.persist_continuation)}
        self._persist(entry.manifest)
        return True

    # ---- adoption (attach an existing local process) --------------------- #

    def attach_to_existing(
        self,
        pid: int,
        started_at: str,
        exe_path: str,
        native_file_path: str | None,
        agent_family: str,
        *,
        session_id: str = "",
        probe=None,
    ) -> str:
        """Bind an EXISTING local process as a managed entry (纳管).

        Fail closed at the first non-success gate, in this exact order:

        1. ``agent_family`` must be a member of the fixed allowlist
           (``report_schema.INSTANCE_FAMILIES``) — the probe is never called;
        2. a non-None ``native_file_path`` must exist and be read-able
           (``os.access`` R_OK; content is never opened/read);
        3. the CURRENT identity of ``pid`` is re-read through ``probe`` and
           compared exactly: missing/unknown → ``"pid_reused"``, a different
           ``started_at`` → ``"pid_reused"``, a different ``exe_path`` →
           ``"exe_changed"``, a reader exception → ``"no_permission"``;
        4. if ``session_id`` is already bound, the attachment is idempotent
           only for the SAME pid, otherwise the bounded ``"pid_reused"`` is
           returned and nothing is overwritten.

        Returns exactly one of:
        ``"adopted" | "pid_reused" | "exe_changed" | "no_permission" |
        "unsupported_family" | "native_file_unreadable"``.

        On success the raw ``(pid, pgid, started_at, exe_path)`` live ONLY on
        the private handle; the durable manifest and public status keep the
        bounded field set with an opaque ``grp_<hex>``.
        """
        # gate 1 — family allowlist (never before calling the reader).
        if agent_family not in INSTANCE_FAMILIES:
            return "unsupported_family"
        # gate 2 — native transcript path (presence + R_OK only; never open).
        if native_file_path is not None and not _native_readable(
                native_file_path):
            return "native_file_unreadable"
        try:
            pid_int = int(pid)
        except (TypeError, ValueError):
            return "pid_reused"
        # gate 3 — re-read the CURRENT identity; unverified ⇒ fail closed.
        reader = probe if probe is not None else self._default_attach_probe
        try:
            ident = reader(pid_int)
        except Exception:
            return "no_permission"
        if ident is None:
            return "pid_reused"
        try:
            current_started, current_exe = ident
        except Exception:
            return "no_permission"
        if str(current_started) != str(started_at or ""):
            return "pid_reused"
        if str(current_exe) != str(exe_path or ""):
            return "exe_changed"
        # gate 4 — already bound: idempotent only for the same pid.
        bound = self._entries.get(session_id)
        if bound is not None:
            if _handle_pid(bound.handle) == pid_int:
                return "adopted"
            if bound.handle is not None or not session_id.startswith("adopt_"):
                return "pid_reused"
        sid = validate_opaque(
            session_id if session_id else new_opaque_id("adopt"),
            "session_id")
        try:
            handle = self._ops.attach(pid_int, started_at, exe_path)
        except GroupError as exc:
            # Preserve the backend's bounded distinction between a vanished
            # PID and process metadata that could not be read.
            return exc.code if exc.code in ("pid_reused", "no_permission") else "pid_reused"
        except Exception:
            # process died (or the read of pgid failed) between the identity
            # re-read and the bind — autocount that as a reused/gone pid.
            return "pid_reused"
        # A prior detach left an adoption-revocation tombstone for this
        # session id; a fresh successful attach proves a CURRENT identity, so
        # the mark is cleared — the guard must judge the LIVE binding, never a
        # stale tombstone.  (The tombstone is internal-only; nothing public
        # changes.)
        self._adoption_revoked.pop(sid, None)
        group_caps, _ver = self._ops.capability()
        now = _rfc3339()
        manifest = ManagedSessionManifest(
            session_id=sid,
            machine_id=self._machine_id,
            process_group_id=new_opaque_id("grp"),
            agent=str(agent_family)[:32],
            attempt_id=None,
            state=RUNNING,
            group_capability=group_caps,
            platform=self._ops._platform,
            capability_manifest={},
            created_at=now,
            updated_at=now,
        )
        if bound is not None:
            # A fresh signed Hub command and the live identity check above
            # authorize reattachment. Keep the durable session/group identity.
            manifest = bound.manifest
        # remember the SAME identity reader used for this attach so the guard's
        # follow-up re-check sees identical live readings; probe=None replays
        # the default reader (`self._default_attach_probe`).
        # Native path/token/exe stay on the private entry (never the manifest)
        # so a later native resume does not have to re-read the live process.
        family = str(agent_family)[:32]
        token = _resume_token_from_native_path(native_file_path)
        if (family in _SESSION_PATH_RESUME_FAMILIES
                and isinstance(native_file_path, str) and native_file_path):
            # pi --resume is an interactive picker. Deterministic follow-up
            # uses --session <path>.
            token = native_file_path
        live_cwd = _live_process_cwd(pid_int)
        live_env = _bounded_spawn_env({})
        entry = _ManagedEntry(
            manifest, handle,
            probe if probe is not None else None,
            cwd=live_cwd,
            env=live_env,
            native_file_path=native_file_path,
            resume_token=token,
            exe_path=str(exe_path) if exe_path else None,
        )
        _stamp_private_identity(handle, entry)
        if (isinstance(native_file_path, str) and native_file_path and token
                and family in _NATIVE_RESUME_FAMILIES and family != 'hermes'):
            manifest.capability_manifest = {"resume": True}
        self._entries[sid] = entry
        self._persist(manifest)
        return "adopted"

    @staticmethod
    def _default_attach_probe(pid: int):
        """Live-process identity re-read used by ``attach_to_existing``.

        Reuses ``tools.probe.discovery.enumerate_process_rows()`` (imported
        lazily to avoid an import cycle): one row per pid carries the exact
        ISO8601 ``started_at`` and canonical ``exe_path`` the discovery
        payloads use.  Returns ``(started_at, exe_path)`` for the pid or
        ``None`` when the pid has no row; raises if the process table itself
        could not be produced (so the caller fails closed with
        ``"no_permission"`` rather than guessing the pid vanished).
        """
        from tools.probe import discovery

        rows = discovery.enumerate_process_rows()
        for row in rows:
            if int(row.pid) == int(pid):
                return (row.started_at, row.exe_path)
        if getattr(discovery, "_last_enumerate_failed", False):
            raise RuntimeError("attach identity table unavailable")
        return None

    def detach(self, session_id: str) -> None:
        """Drop a managed entry WITHOUT touching the process (idempotent).

        Only ``ops.close`` (metadata/desc close) runs — never a killpg,
        terminate, receive, pause or resume.  The entry is popped from
        ``_entries`` and the durable ``<session_id>.json`` manifest is
        removed so a stale revivable adoption cannot survive a detach.  An
        unknown ``session_id`` is a no-op (no exception).
        """
        entry = self._entries.get(session_id)
        if entry is None:
            return
        with entry.control_lock:
            if self._entries.get(session_id) is not entry:
                return
            entry.control_epoch += 1
            self._entries.pop(session_id, None)
            self._detach_entry(session_id, entry)

    def _detach_entry(self, session_id: str, entry: _ManagedEntry) -> None:
        if entry is not None and isinstance(entry.handle, _AttachedHandle):
            # an ATTACHED (adopted) seat was dropped.  The bounded in-memory
            # tombstone lets a subsequent revoke-side control answer
            # ``adoption_revoked`` instead of the generic unknown_session —
            # and the guard refuses it BEFORE any signal can be attempted.
            self._adoption_revoked[session_id] = "adoption_revoked"
        if entry is None:
            return
        if entry.handle is not None:
            try:
                self._ops.close(entry.handle)
            except Exception:
                pass
        try:
            (self._manifest_dir
             / f"{session_id}{self.MANIFEST_SUFFIX}").unlink()
        except OSError:
            pass

    def release_adoption_binding(self, session_id: str) -> None:
        """Undo a failed capture reconnect while keeping its durable identity."""
        entry = self._entries.get(session_id)
        if entry is None:
            return
        with entry.control_lock:
            handle, entry.handle = entry.handle, None
            if handle is not None:
                try:
                    self._ops.close(handle)
                except Exception:
                    pass

    # ---- adoption identity guard (Task 9) -------------------------------- #

    def validate_attached_identity(self, session_id: str) -> str:
        """Re-verify an ADOPTED session before any control signal.

        Returns exactly one of the fixed bounded codes::

            "adopted"          — the session is NOT adopted (launched path
                                 passes untouched), or its live identity still
                                 matches the private handle;
            "adoption_revoked" — this probe already released the adoption
                     (operator revoke is wired through ``detach``);
            "pid_reused"       — the pid slot was reused (different
                     ``started_at``) or the pid vanished;
            "exe_changed"      — the binary swapped under the pid;
            "no_permission"    — the identity reader itself failed.

        Raises :class:`UnknownSessionError` for a session that was never seen
        (not a tombstone, no entry).  Live identity is read ONLY while the
        entry is still bound (supervised); the raw ``(pid, started_at,
        exe_path)`` never leaves the private handle / entry.
        """
        if session_id in self._adoption_revoked:
            return "adoption_revoked"
        entry = self._entries.get(session_id)
        if entry is None:
            raise UnknownSessionError(session_id)
        if entry.handle is None or not isinstance(entry.handle, _AttachedHandle):
            # NOT an adopted session — the LAUNCHED path passes untouched
            # (the "launched sessions run unchanged" invariant).
            return "adopted"
        if isinstance(entry.handle, _OwnerHandle):
            # 跨实例句柄：信号前再确认 pid 未被复用。
            current = process_start_identity(entry.handle.pid)
            if current is None or current != entry.handle.start_identity:
                return "liveness_unknown"
            return "adopted"
        # live re-read through the SAME reader used at attach (mirror gate 3
        # in attach_to_existing): fail closed on every unverifiable branch.
        reader = entry.probe if entry.probe is not None else self._default_attach_probe
        try:
            ident = reader(entry.handle.pid)
        except Exception:
            return "no_permission"
        if ident is None:
            return "pid_reused"
        try:
            current_started, current_exe = ident
        except Exception:
            return "no_permission"
        if str(current_started) != str(entry.handle.started_at or ""):
            return "pid_reused"
        if str(current_exe) != str(entry.handle.exe_path or ""):
            return "exe_changed"
        return "adopted"

    def _guard_adopted(self, session_id: str) -> str:
        """Return "" to proceed, else a bounded refusal code.

        On any non-``adopted`` code the private entry is detached (idempotent,
        exactly like a revocation; NEVER a signal).  A mismatch leaves nothing
        behind, so ``terminate`` is never reached for a revoked / mismatched
        adoption.
        """
        code = self.validate_attached_identity(session_id)
        if code != "adopted":
            entry = self._entries.get(session_id)
            if entry is not None and isinstance(entry.handle, _OwnerHandle):
                # 跨实例句柄失效：只丢弃句柄，manifest 归属仍属 launch 实例。
                entry.handle = None
                return code
            self.detach(session_id)   # idempotent; NEVER a signal
            return code
        return ""

    # ---- lookup ------------------------------------------------------------ #

    def get(self, session_id: str) -> ManagedSessionManifest:
        entry = self._entries.get(session_id)
        if entry is None or entry.handle is None:
            entry = self._refresh_from_disk(session_id) or entry
        if entry is None:
            raise UnknownSessionError(session_id)
        return entry.manifest

    def stop_provider_account(self, account_id: str) -> bool:
        """Stop only this AGY account's managed workers, including runner peers.

        Account admission is fenced by the caller first. The per-account native
        lock then proves no worker can still change credentials during logout.
        Failed process identity/liveness checks never count as completed stop.
        """
        from fleet_core.provider_accounts import account_id as validate_account_id
        from itertools import islice
        validate_account_id(account_id)
        paths = list(islice(self._manifest_dir.glob('*' + self.MANIFEST_SUFFIX), 10001))
        if len(paths) > 10000:
            return False
        identifiers = set(self._entries)
        for path in paths:
            try:
                manifest = ManagedSessionManifest.from_json(path.read_text(encoding='utf-8'))
            except (OSError, ValueError, TypeError):
                # An unidentifiable manifest could own the selected account.
                return False
            if manifest.machine_id == self._machine_id:
                identifiers.add(manifest.session_id)
        stopped = True
        for session_id in identifiers:
            try:
                manifest = self.get(session_id)
                if (manifest.agent != 'agy' or manifest.machine_id != self._machine_id
                        or manifest.capability_manifest.get('provider_account_id') != account_id):
                    continue
                entry = self._entries[session_id]
                with entry.control_lock:
                    # Cancel a reserved continuation even when the old turn is idle.
                    entry.control_epoch += 1
                    if manifest.state in TERMINAL_STATES and entry.resume_pending is None:
                        continue
                    result = self._terminate_session_locked(session_id, .5, entry)
                    if result not in {'terminated', 'terminated_forced', 'already_finished',
                                      'no_live_process'}:
                        stopped = False
            except (KeyError, OSError, ValueError):
                stopped = False
        return stopped

    # ---- controls ---------------------------------------------------------- #

    @staticmethod
    def _signal_ok(handle, ops, sig) -> bool:
        """Return True iff the whole group was signalled (bounded)."""
        try:
            return bool(ops.group_terminate(handle, sig))
        except Exception:
            return False

    @staticmethod
    def _kill_ok(handle, ops, sig) -> bool:
        """Return True iff the forced group-kill operation was accepted."""
        try:
            return bool(ops.group_kill(handle, sig))
        except Exception:
            return False

    def pause_session(self, session_id: str) -> str:
        entry = self._entries.get(session_id)
        if entry is None:
            raise UnknownSessionError(session_id)
        with entry.control_lock:
            if self._entries.get(session_id) is not entry:
                raise UnknownSessionError(session_id)
            entry.control_epoch += 1
            return self._pause_session_locked(session_id, entry)

    def _pause_session_locked(self, session_id: str,
                              entry: _ManagedEntry) -> str:
        """Pause an owned live process group (SIGSTOP)."""
        m = entry.manifest
        if m.reason == "escape_unverified":
            return "escape_unverified"
        if m.state in TERMINAL_STATES:
            return m.state
        handle, code = self._live_handle(session_id, entry)
        if handle is None:
            return code if code == "liveness_unknown" else (
                m.state if m.state in TERMINAL_STATES else "no_live_process")
        if not self._group_alive_checked(handle):
            return "no_live_process"
        gate = self._guard_adopted(session_id)
        if gate:
            return gate
        if not self._signal_ok(handle, self._ops, _SIGSTOP):
            return self._fail_operation(m, "pause_failed")
        m.state = PAUSED
        self._set_reason(m, "pause")
        return PAUSED

    def resume_session(self, session_id: str) -> str:
        entry = self._entries.get(session_id)
        if entry is None:
            raise UnknownSessionError(session_id)
        with entry.control_lock:
            if self._entries.get(session_id) is not entry:
                raise UnknownSessionError(session_id)
            entry.control_epoch += 1
            return self._resume_session_locked(session_id, entry)

    def _resume_session_locked(self, session_id: str,
                               entry: _ManagedEntry) -> str:
        """Resume a stopped process group (SIGCONT thaw)."""
        m = entry.manifest
        if m.reason == "escape_unverified":
            return "escape_unverified"
        if m.state in TERMINAL_STATES:
            return m.state
        handle, code = self._live_handle(session_id, entry)
        if handle is None:
            return code if code == "liveness_unknown" else (
                m.state if m.state in TERMINAL_STATES else "no_live_process")
        if not self._group_alive_checked(handle):
            return "no_live_process"
        gate = self._guard_adopted(session_id)
        if gate:
            return gate
        if not self._signal_ok(handle, self._ops, _SIGCONT):
            return self._fail_operation(m, "resume_failed")
        m.state = RUNNING
        self._set_reason(m, "resumed")
        return RUNNING

    def quarantine_session(self, session_id: str) -> str:
        entry = self._entries.get(session_id)
        if entry is None:
            raise UnknownSessionError(session_id)
        with entry.control_lock:
            if self._entries.get(session_id) is not entry:
                raise UnknownSessionError(session_id)
            entry.control_epoch += 1
            return self._quarantine_session_locked(session_id, entry)

    def _quarantine_session_locked(self, session_id: str,
                                   entry: _ManagedEntry) -> str:
        """Quarantine a session: SIGSTOP the group before freezing state.

        A failed stop is surfaced as ``quarantine_failed`` (bounded), never
        silently reported as success.
        """
        m = entry.manifest
        if m.reason == "escape_unverified":
            return "escape_unverified"
        if m.state in TERMINAL_STATES:
            return m.state
        handle, code = self._live_handle(session_id, entry)
        if handle is None:
            return code if code == "liveness_unknown" else (
                m.state if m.state in TERMINAL_STATES else "no_live_process")
        if not self._group_alive_checked(handle):
            return "no_live_process"
        gate = self._guard_adopted(session_id)
        if gate:
            return gate
        if not self._signal_ok(handle, self._ops, _SIGSTOP):
            return self._fail_operation(m, "quarantine_failed")
        m.state = QUARANTINED
        self._set_reason(m, "quarantine")
        return QUARANTINED

    def _group_alive_checked(self, handle) -> bool:
        try:
            return bool(self._ops.group_alive(handle))
        except Exception:
            return True  # can't verify — assume alive so control may apply

    def _fail_operation(self, m, code: str) -> str:
        if code not in _CONTROL_OUTCOMES:
            code = "control_failed"
        self._set_reason(m, code)
        return code

    def _set_reason(self, m, reason: str) -> None:
        """Single enum-validating reason writer for every transition.

        Both success and failure paths persist ``manifest.reason`` through this
        setter, so the bounded-outcome invariant holds by construction: a
        reason that is not in ``_CONTROL_OUTCOMES`` is downgraded to
        ``control_failed`` (or ``terminated`` for the terminal marker).
        """
        if reason not in _CONTROL_OUTCOMES:
            reason = ("terminated" if m.state == TERMINATED
                      else "control_failed")
        m.reason = reason
        m.updated_at = _rfc3339()
        self._persist(m)

    def cancel_attempt(self, session_id: str) -> str:
        return self.terminate_session(session_id, grace_s=0.1)

    def execution_finished(self, session_id: str, execution_id: str) -> bool:
        """Read-only proof for one exact capacity reservation, across restart.

        A missing manifest, a newer incarnation or an escaped tree cannot free
        capacity. Recover the existing owner only to check liveness; never send
        signals, infer success from a dead PID, or resume a provider here.
        """
        disk = self._read_disk_manifest(session_id)
        if disk is None or disk.execution_id != execution_id:
            return False
        if disk.state in TERMINAL_STATES:
            return disk.reason in {'completed', 'terminated', 'terminated_forced',
                                   'already_finished', 'no_live_process', 'group_remaining'}
        # A previous turn's owner record cannot prove absence of the new turn
        # in the crash gap between create() and publishing its owner record.
        import json
        from tools.runner_source import private_read, SourceUploadError
        try:
            owner = json.loads(private_read(self._owner_path(session_id), 4096))
        except (OSError, SourceUploadError, ValueError):
            return False
        if not isinstance(owner, dict) or owner.get('execution_id') != execution_id:
            return False
        # Capacity probes need ownership/liveness only. Do not load private
        # native environments or grow the resident Supervisor session cache.
        entry = _ManagedEntry(disk, None)
        handle, code = self._rebind_owner(session_id, entry)
        return handle is None and code == 'no_live_process'

    def append_user_turn(self, session_id: str, text: str, *,
                         capacity_lease: CapacityLease | None = None,
                         execution_id: str | None = None,
                         expected_control_epoch: int | None = None,
                         start_deadline: float | None = None) -> str:
        self.get(session_id)
        entry = self._entries.get(session_id)
        if entry is None:
            raise UnknownSessionError(session_id)
        with entry.control_lock:
            if self._entries.get(session_id) is not entry:
                raise UnknownSessionError(session_id)
            if entry.resume_pending is not None:
                return "unsupported_action"
            if expected_control_epoch is not None and entry.control_epoch != expected_control_epoch:
                return 'unsupported_action'
            if start_deadline is not None and time.monotonic() >= start_deadline:
                return 'command_expired'
            epoch = entry.control_epoch
            outcome = self._prepare_user_turn(session_id, text, entry)
            reservation = object() if not isinstance(outcome, str) else None
            if reservation is not None:
                entry.resume_pending = reservation
        if isinstance(outcome, str):
            return outcome
        m, old, argv, cwd, env = outcome
        if start_deadline is not None and time.monotonic() >= start_deadline:
            with entry.control_lock:
                if entry.resume_pending is reservation:
                    entry.resume_pending = None
            return 'command_expired'
        if capacity_lease is not None:
            with entry.control_lock:
                if entry.control_epoch != epoch or entry.resume_pending is not reservation:
                    return 'unsupported_action'
                try:
                    next_execution = validate_opaque(execution_id or new_opaque_id('exec'), 'execution_id')
                    if next_execution == m.execution_id:
                        raise ValueError('execution incarnation must be fresh')
                    capacity_lease.arm(session_id, next_execution)
                    m.execution_id, m.state = next_execution, LAUNCHING
                    self._persist(m)
                except BaseException:
                    entry.resume_pending = None
                    raise
        try:
            handle = self._ops.create(argv, cwd, env)
        except Exception as exc:
            with entry.control_lock:
                if entry.resume_pending is reservation:
                    entry.resume_pending = None
                if capacity_lease is not None and isinstance(exc, GroupError) and exc.process_absent:
                    self._mark_terminated(m, 'no_live_process')
                    return 'control_failed'
                if entry.control_epoch != epoch or m.state in TERMINAL_STATES:
                    return "terminated" if m.state in TERMINAL_STATES else "unsupported_action"
                return self._fail_operation(m, "control_failed")
        with entry.control_lock:
            if entry.resume_pending is reservation:
                entry.resume_pending = None
            if (self._entries.get(session_id) is not entry
                    or entry.control_epoch != epoch
                    or (m.state in TERMINAL_STATES
                        and m.reason != "completed")
                    or m.state == QUARANTINED):
                try:
                    self._ops.group_kill(handle, _SIGKILL)
                except Exception:
                    pass
                try:
                    group_gone = self._wait_gone(handle, timeout=1.0)
                except Exception:
                    group_gone = False
                try:
                    reaped = bool(self._ops.group_reap(handle, timeout=1.0))
                except Exception:
                    reaped = False
                try:
                    self._ops.close(handle)
                except Exception:
                    pass
                if not group_gone or not reaped:
                    self._set_reason(m, "escape_unverified")
                    return "escape_unverified"
                if capacity_lease is not None:
                    self._mark_terminated(m, 'terminated')
                if m.state in TERMINAL_STATES:
                    return m.state
                return "unsupported_action"
            if old is not None and entry.handle is old:
                try:
                    self._ops.close(old)
                except Exception:
                    pass
            entry.handle = handle
            _stamp_private_identity(handle, entry)
            m.state = RUNNING
            try:
                self._set_reason(m, "appended")
                self._write_owner(session_id, handle, strict=capacity_lease is not None)
            except BaseException:
                self._reap_unpublished_spawn(entry, handle)
                raise
            return "appended"

    def _reap_unpublished_spawn(self, entry: _ManagedEntry, handle) -> None:
        """Disk failure must not leave an untracked provider running."""
        import logging
        try:
            self._ops.group_kill(handle, _SIGKILL)
            gone = self._wait_gone(handle, timeout=1.0)
            reaped = bool(self._ops.group_reap(handle, timeout=1.0))
            self._ops.close(handle)
            verified = gone and reaped
        except Exception:
            verified = False
            logging.getLogger(__name__).warning('Unpublished process cleanup unconfirmed')
        try:
            if verified:
                self._mark_terminated(entry.manifest, 'terminated')
            else:
                self._set_reason(entry.manifest, 'escape_unverified')
        except Exception:
            # Retain the original publication error and the armed reservation.
            logging.getLogger(__name__).warning('Unpublished process cleanup proof not retained')

    def apply_local_profile(self, session_id: str, profile_id: str) -> str:
        """Flip the node-local cc-switch current pointer.  Never pushes keys."""
        m = self.get(session_id)
        if m.reason == "escape_unverified":
            return "escape_unverified"
        if m.state in TERMINAL_STATES:
            return m.state
        gate = self._guard_adopted(session_id)
        if gate:
            return gate
        from tools.local_profile import apply_local_profile as _apply
        outcome = _apply(profile_id, family=str(getattr(m, "agent", "") or ""))
        if outcome == "applied":
            self._set_reason(m, "applied")
            return "applied"
        if outcome in ("unknown_profile", "family_mismatch", "unsupported_action"):
            return outcome
        return self._fail_operation(m, "control_failed")

    def terminate_session(self, session_id: str, grace_s: float = 5.0) -> str:
        entry = self._entries.get(session_id)
        if entry is None:
            raise UnknownSessionError(session_id)
        with entry.control_lock:
            if self._entries.get(session_id) is not entry:
                raise UnknownSessionError(session_id)
            entry.control_epoch += 1
            return self._terminate_session_locked(session_id, grace_s, entry)

    def _terminate_if_current(self, session_id: str, handle,
                              grace_s: float) -> bool:
        entry = self._entries.get(session_id)
        if entry is None:
            return False
        with entry.control_lock:
            if (self._entries.get(session_id) is not entry
                    or entry.handle is not handle):
                return False
            entry.control_epoch += 1
            self._terminate_session_locked(session_id, grace_s, entry)
            return True

    def _terminate_session_locked(self, session_id: str, grace_s: float,
                                  entry: _ManagedEntry) -> str:
        """Stateful terminate: graceful SIGTERM -> bounded grace -> SIGKILL."""
        m = entry.manifest
        if entry.resume_pending is not None and m.execution_id is not None and m.state == LAUNCHING:
            # The spawn owner sees the epoch change and reaps the new handle.
            # Until then even an old dead owner cannot prove this turn absent.
            self._set_reason(m, 'cancel_pending')
            return 'control_pending'
        if m.execution_id is not None and m.state in TERMINAL_STATES and m.reason == 'completed':
            self._set_reason(m, 'terminated')
            return 'terminated'
        if m.agent == 'agy' and '--control-dir' in entry.resume_options:
            from tools.providers.acp_mailbox import AcpMailbox
            root = (self._manifest_dir / 'acp' / session_id).resolve()
            if AcpMailbox.cancel(root):
                # Native cancellation must reach agy before signalling its
                # whole group; SIGTERM to both peers would race the RPC.
                until = time.monotonic() + min(.5, max(0, grace_s))
                while time.monotonic() < until:
                    if entry.handle is not None and self._ops.proc_poll(entry.handle) is not None: break
                    time.sleep(.02)
        if m.state in TERMINAL_STATES:
            return m.state
        handle, code = self._live_handle(session_id, entry)
        if handle is None:
            if code == "liveness_unknown":
                # 无法证明进程已结束：不标记终态，交由 hub 记 control_failed。
                return code
            if m.state in TERMINAL_STATES:
                return m.state
            self._mark_terminated(m, "no_live_process")
            return "no_live_process"
        if not self._group_alive_checked(handle):
            self._mark_terminated(m, "already_finished")
            self._ops.close(handle)
            self._release_handle(session_id)
            return "already_finished"

        gate = self._guard_adopted(session_id)
        if gate:
            # terminate is NEVER accepted for a pending/revoked/mismatched
            # adoption: the entry was detached (no signal, idempotent) and the
            # bounded code is returned — no SIGTERM, no SIGKILL.
            return gate

        # escaped-child pre-check
        try:
            escaped = bool(self._ops.escaped(handle))
        except Exception:
            escaped = False

        if escaped:
            # a child slipped out of the group namespace: group-wide kill cannot
            # be guaranteed, so report the degraded outcome honestly.
            self._signal_ok(handle, self._ops, _SIGTERM)
            self._kill_ok(handle, self._ops, _SIGKILL)
            if self._wait_gone(handle, 2.0):
                self._mark_terminated(m, "escape_unverified")
                self._ops.close(handle)
                self._release_handle(session_id)
            else:
                # Retain the private handle while the tree remains observable;
                # cleanup is not complete until liveness is verified.
                self._set_reason(m, "escape_unverified")
            return "escape_unverified"

        # graceful
        self._signal_ok(handle, self._ops, _SIGTERM)
        if self._wait_gone(handle, max(0.0, float(grace_s))):
            self._mark_terminated(m, "terminated")
            self._ops.close(handle)
            self._release_handle(session_id)
            return "terminated"

        # forced
        self._kill_ok(handle, self._ops, _SIGKILL)
        if self._wait_gone(handle, 2.0):
            self._mark_terminated(m, "terminated_forced")
            self._ops.close(handle)
            self._release_handle(session_id)
            return "terminated_forced"
        # A successful taskkill invocation is only a delivery acknowledgement;
        # retain the handle until the process tree is proven gone.
        self._set_reason(m, "escape_unverified")
        return "escape_unverified"

    def pump_output(self, session_id: str) -> None:
        """Drain resumed children on control-client ticks to avoid full pipes."""
        m = self.get(session_id)
        handle = self._handle_of(session_id)
        if handle is None or getattr(handle, "proc", None) is None:
            return
        rc = self._ops.proc_poll(handle)
        if rc is not None:
            self._finish_completed(m, handle, session_id, rc, lambda line: None)
        else:
            self._ops.pump(handle, 0.1, lambda line: None)

    def wait_session(
        self,
        session_id: str,
        timeout_s: float = 1800.0,
        on_line=None,
        should_abort=None,
    ) -> ManagedRunResult:
        """Wait for an already-launched managed session to finish.

        The read loop is deadline-safe: it never blocks past ``timeout_s``,
        even for a child that produces no output.  A silent child is torn down
        (graceful then forced) and reported ``timed_out`` with ``exit_code
        =124``; if ``should_abort`` flips the group is torn down and reported
        ``aborted`` (130).  Lines are captured through ``on_line`` until then.
        """
        m = self.get(session_id)
        handle = self._handle_of(session_id)
        if handle is None:
            return ManagedRunResult(exit_code=125, outcome="no_live_process")
        consumer = on_line or (lambda _s: None)
        def on_line(line):
            entry = self._entries.get(session_id)
            if entry is not None and entry.handle is handle:
                self._capture_native_identity(entry, line)
                if (entry.manifest.agent == 'agy' and
                        ('"type":"fleet_acp_session"' in line or '"type": "fleet_acp_session"' in line)):
                    return
            consumer(line)
        should_abort = should_abort or (lambda: False)
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        aborted = False

        while True:
            entry = self._entries.get(session_id)
            if entry is None:
                return ManagedRunResult(exit_code=125, outcome="superseded")
            with entry.control_lock:
                if (self._entries.get(session_id) is not entry
                        or entry.handle is not handle):
                    return ManagedRunResult(exit_code=125,
                                            outcome="superseded")
            # 1. completed process?
            try:
                rc = self._ops.proc_poll(handle)
            except Exception:
                rc = None
            if rc is not None:
                result = self._finish_completed(
                    m, handle, session_id, rc, on_line)
                if result.exit_code == 0 and result.outcome == 'finished':
                    self._capture_native_storage(entry, consumer)
                return result

            # 2. abort / deadline checks, then one progress pump.
            if should_abort():
                aborted = True
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                pr = self._ops.pump(handle, min(remaining, 0.2),
                                    on_line, should_abort)
            except Exception:
                pr = "timeout"
            if pr == "abort" or should_abort():
                aborted = True
                break
            # else: re-poll + re-check deadline at the top.

        if aborted:
            if not self._terminate_if_current(
                    session_id, handle, grace_s=1.0):
                return ManagedRunResult(exit_code=125,
                                        outcome="superseded")
            return ManagedRunResult(exit_code=130, aborted=True,
                                    outcome="aborted")
        # timed_out
        if not self._terminate_if_current(
                session_id, handle,
                grace_s=min(2.0, max(0.1, timeout_s / 20))):
            return ManagedRunResult(exit_code=125, outcome="superseded")
        return ManagedRunResult(exit_code=124, timed_out=True,
                                outcome="timed_out")

    def _finish_completed(self, m, handle, session_id, rc, on_line):
        entry = self._entries.get(session_id)
        if entry is None:
            return ManagedRunResult(exit_code=int(rc or 0),
                                    outcome="superseded")
        with entry.control_lock:
            if (self._entries.get(session_id) is not entry
                    or entry.handle is not handle):
                return ManagedRunResult(exit_code=int(rc or 0),
                                        outcome="superseded")
            return self._finish_completed_locked(
                m, handle, session_id, rc, on_line)

    def _finish_completed_locked(self, m, handle, session_id, rc, on_line):
        """Bounded completion: drain until EOF, reap, kill stragglers.

        The leader (``m.state`` the supervisor knows) has exited, but members of
        the same group may still run (e.g. a leader that forked a child and
        returned).  Keep pumping while output progresses, allowing capture
        callbacks to persist the tail. Stop after ``_FLUSH_BUDGET`` seconds
        without progress or ``_FLUSH_TOTAL_BUDGET`` total seconds, then send
        SIGKILL for any
        member that keeps the stdout pipe open past the budget, reaped by a
        second bounded wait.  A degraded completion is reported honestly
        (``group_remaining``, exit 124) instead of a plain success.
        """
        flush_start = time.monotonic()
        idle_deadline = flush_start + _FLUSH_BUDGET
        total_deadline = flush_start + _FLUSH_TOTAL_BUDGET
        eof = False
        try:
            while True:
                remaining = min(idle_deadline, total_deadline) - time.monotonic()
                if remaining <= 0:
                    break
                pr = self._ops.pump(handle, min(_FLUSH_STEP, remaining), on_line)
                if pr == "eof":
                    eof = True
                    break
                if pr == "abort":
                    break
                if pr == "line":
                    idle_deadline = time.monotonic() + _FLUSH_BUDGET
        except Exception:
            pass

        if eof:
            # EOF proves only that writers closed this pipe. Descendants may
            # redirect stdout and keep running, and reap/kill can fail.
            try:
                reaped = bool(self._ops.group_reap(handle, timeout=1.0))
            except Exception:
                reaped = False
            if not reaped or self._group_alive_checked(handle):
                self._set_reason(m, "escape_unverified")
                return ManagedRunResult(exit_code=125,
                                        outcome="escape_unverified")
            self._ops.close(handle)
            self._release_handle(session_id)
            self._mark_terminated(m, "completed")
            return ManagedRunResult(exit_code=int(rc or 0),
                                    outcome="finished")

        # A member kept the stdout pipe open past the flush budget.  The
        # natural completion is not clean: force-kill the whole group, then
        # reap with a bounded settle.  Report ``group_remaining`` (bounded,
        # degraded) instead of plain success.
        try:
            self._ops.group_kill(handle, _SIGKILL)
        except Exception:
            pass
        try:
            reaped = bool(self._ops.group_reap(handle, timeout=1.0))
        except Exception:
            reaped = False
        if not reaped or self._group_alive_checked(handle):
            self._set_reason(m, "escape_unverified")
            return ManagedRunResult(exit_code=125,
                                    outcome="escape_unverified")
        self._mark_terminated(m, "group_remaining")
        self._ops.close(handle)
        self._release_handle(session_id)
        return ManagedRunResult(exit_code=124, timed_out=False,
                                outcome="group_remaining")

    def _mark_terminated(self, m: ManagedSessionManifest, outcome: str) -> None:
        m.state = TERMINATED
        self._set_reason(m, outcome)
        self._drop_owner(m.session_id)

    def _wait_gone(self, handle, timeout: float) -> bool:
        """True iff the group is *provably* gone within ``timeout``.

        An exception from ``group_alive`` means liveness is UNKNOWN — that is
        not "gone".  We keep checking until the deadline; only a *definitive*
        alive=False (or a final timeout-surviving non-alive probe) counts as
        gone.  Callers that need certainty escalate to SIGKILL via the 2.0
        forced path when this returns False, so a process we cannot observe is
        forcibly reaped rather than reported dead.
        """
        if timeout <= 0:
            return not self._group_alive_checked(handle)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if not self._ops.group_alive(handle):
                    return True
            except Exception:
                # unverified: keep polling; never claim success on an unknown.
                pass
            time.sleep(min(0.05, max(0.01, (deadline - time.monotonic()) / 10)))
        try:
            return not self._ops.group_alive(handle)
        except Exception:
            return False  # aliveness unknown -> caller force-kills

    # ---- recovery / persistence --------------------------------------------- #

    def recover(self) -> dict[str, ManagedSessionManifest]:
        """Load durable manifests from ``manifest_dir`` (crash recovery).

        A recovered session is re-rooted to ``running`` but has no live OS
        handle: a subsequent terminate returns ``no_live_process`` unless the
        manifest was already terminal.  There is NO automatic adoption of
        existing OS processes.
        """
        self._maybe_prune(force=True)
        out: dict[str, ManagedSessionManifest] = {}
        for p in sorted(self._manifest_dir.glob(f"*{self.MANIFEST_SUFFIX}")):
            try:
                m = ManagedSessionManifest.from_json(p.read_text())
            except Exception:
                continue
            if not m.session_id or not m.process_group_id:
                continue
            if m.state in TERMINAL_STATES:
                self._entries[m.session_id] = _ManagedEntry(m, None)
            else:
                # Restart cannot turn unconfirmed cleanup into permission to
                # spawn a second native process. Keep the durable stop fence.
                if m.reason != "escape_unverified":
                    if not m.session_id.startswith("adopt_"):
                        m.state = RUNNING
                    self._set_reason(m, "recovered")
                self._entries[m.session_id] = _ManagedEntry(m, None)
            out[m.session_id] = m
            self._continuations.restore(self._entries[m.session_id])
        return out

    #: 终态 manifest / owner 记录保留期与清理节流间隔。
    PRUNE_MAX_AGE_S = 7 * 86400
    PRUNE_INTERVAL_S = 3600

    def _maybe_prune(self, force: bool = False) -> None:
        now = time.monotonic()
        last = getattr(self, "_last_prune", None)
        if not force and last is not None and now - last < self.PRUNE_INTERVAL_S:
            return
        self._last_prune = now
        try:
            self.prune_manifests()
        except Exception:
            pass

    def prune_manifests(self, max_age_s: float | None = None) -> int:
        """删除超过保留期的终态 manifest、孤儿 owner 记录与残留 tmp。

        只删终态（或无法解析）且 mtime 早于保留期的文件；非终态会话的
        manifest 永不因年龄被删。返回删除的 manifest 数。
        """
        max_age = self.PRUNE_MAX_AGE_S if max_age_s is None else float(max_age_s)
        cutoff = time.time() - max_age
        removed = 0

        def old(path: Path) -> bool:
            try:
                return path.stat().st_mtime < cutoff
            except OSError:
                return False

        for p in list(self._manifest_dir.glob(f"*{self.MANIFEST_SUFFIX}")):
            if not old(p):
                continue
            try:
                m = ManagedSessionManifest.from_json(p.read_text())
                sid, terminal = m.session_id, m.state in TERMINAL_STATES
            except Exception:
                sid, terminal = None, True
            if not terminal:
                continue
            # Persisted continuations retain their working directory and stream
            # checkpoint. Their manifest is part of that durable session.
            if sid and self._continuations.path(sid).exists():
                continue
            entry = self._entries.get(sid) if sid else None
            if entry is not None and entry.handle is not None:
                continue
            try:
                p.unlink()
            except OSError:
                continue
            removed += 1
            if sid:
                self._entries.pop(sid, None)
                self._drop_owner(sid)
        for p in list(self._manifest_dir.glob("*.json.tmp")):
            if old(p):
                try:
                    p.unlink()
                except OSError:
                    pass
        owners = self._manifest_dir / "owners"
        if owners.is_dir():
            for p in list(owners.iterdir()):
                sid = p.name[:-len(self.MANIFEST_SUFFIX)] if p.name.endswith(self.MANIFEST_SUFFIX) else None
                manifest = self._manifest_dir / p.name if sid else None
                if old(p) and (manifest is None or not manifest.exists()):
                    try:
                        p.unlink()
                    except OSError:
                        pass
        return removed

    def _persist(self, m: ManagedSessionManifest) -> None:
        target = self._manifest_dir / f"{m.session_id}{self.MANIFEST_SUFFIX}"
        lock = None
        try:
            if m.capability_manifest.get('launch_origin') == 'agf':
                from fleet_core.locking import OwnedLock, LockBusy
                lock = OwnedLock(self._manifest_dir / 'manifest-locks' / (m.session_id + '.lock'),
                                 'agf-manifest')
                try:
                    lock.acquire(timeout=2)
                except LockBusy:
                    raise GroupError('manifest_write_failed') from None
                previous = self._read_disk_manifest(m.session_id)
                if (previous is not None and previous.state in TERMINAL_STATES
                        and previous.reason != 'completed'):
                    # A different controller may have fenced this terminal
                    # after completion read its old state. Fence wins under
                    # the same cross-process lock used by every agf writer.
                    m.state, m.reason = previous.state, previous.reason
            _atomic_replace_text(target, m.to_json())
        except OSError:
            raise GroupError("manifest_write_failed") from None
        finally:
            if lock is not None:
                lock.release()

    # ---- status / DTO --------------------------------------------------------- #

    def status(self, session_id: str) -> dict[str, Any]:
        """Bounded public status (never pid/cwd/argv/env/command/path)."""
        m = self.get(session_id)
        return {
            "session_id": m.session_id,
            "attempt_id": m.attempt_id,
            "process_group_id": m.process_group_id,  # opaque grp_<hex>
            "agent": m.agent,
            "machine_id": m.machine_id,
            "managed": True,
            "capture_quality": "best_effort",
            "control_capability": "available",
            "state": m.state,
            "process_group_capability": m.group_capability,
            "platform": m.platform,
            "group_capability_flags": _flags_for(m.group_capability),
            "created_at": m.created_at,
            "updated_at": m.updated_at,
            "reason": m.reason,
        }

    def all_status(self) -> dict[str, dict[str, Any]]:
        return {sid: _mask(self.get(sid)) for sid in sorted(self._entries)}


def _mask(m: ManagedSessionManifest) -> dict[str, Any]:
    return {
        "session_id": m.session_id,
        "attempt_id": m.attempt_id,
        "process_group_id": m.process_group_id,  # opaque grp_<hex>
        "agent": m.agent,
        "machine_id": m.machine_id,
        "managed": True,
        "state": m.state,
        "process_group_capability": m.group_capability,
        "platform": m.platform,
        "reason": m.reason,
    }


def _flags_for(cap: str) -> list[str]:
    out = []
    if cap == GROUP_CAPABILITY_CGROUP:
        out.append("process_group")
        out.append("cgroup")
    else:
        out.append("process_group")
    return out


def _rfc3339() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _native_readable(path: str) -> bool:
    """Presence + read-access of a native file (existence check + R_OK only).

    The content is never opened or read — availability probing only; any
    probe failure is a bounded False (fail closed).
    """
    try:
        if not path:
            return False
        if not os.path.exists(path):
            return False
        return bool(os.access(path, os.R_OK))
    except (OSError, TypeError, ValueError):
        return False

