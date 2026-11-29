"""Data contracts for the managed interactive launcher."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import shutil
import uuid

from tools.agent_command import resolve_interactive_command
from tools.interactive.provider_args import validate_provider_argv
from tools.session.runner_capture import session_prefix
from tools.interactive.native_identity import new_identity, verify_identity


@dataclass(frozen=True)
class LaunchRequest:
    family: str
    argv: tuple[str, ...]
    cwd: Path
    project: str
    mode: str
    session_id: str | None
    config_path: Path


@dataclass(frozen=True)
class LaunchReceipt:
    session_id: str | None
    family: str
    mode: str
    capture: str
    exit_code: int | None
    reason: str | None = None
    agent_exit_code: int | None = None


def project_for(cwd: Path, cfg, requested: str | None) -> tuple[str, Path]:
    cwd = Path(cwd).resolve()
    projects = getattr(cfg, 'projects', {}) or {}
    if requested is not None:
        if requested not in projects:
            raise ValueError('unknown_project')
        root = Path(projects[requested]).resolve()
        if cwd != root and root not in cwd.parents:
            raise ValueError('project_mismatch')
        return requested, root
    candidates = [(str(name), Path(root).resolve()) for name, root in projects.items()
                  if cwd == Path(root).resolve() or Path(root).resolve() in cwd.parents]
    if not candidates:
        raise ValueError('project_unregistered')
    if len(candidates) != 1:
        raise ValueError('project_ambiguous')
    return candidates[0]



def launch(request: LaunchRequest, *, cfg, terminal, supervisor, capture, on_started=None) -> LaunchReceipt:
    """Launch one local Agent through the existing ownership and capture path."""
    if request.mode not in {"managed", "local-only"}:
        raise ValueError("invalid_mode")
    family = request.family
    entry = (getattr(cfg, "agents", {}) or {}).get(family) or {}
    from tools.adapters import create
    # Reuse the provider's declared environment; Fleet credentials are never
    # part of the child allowlist, even when present in an env_file.
    env = create(family, environment=entry.get('environment')).execution_env(request.cwd)
    command = resolve_interactive_command(family, entry, env)
    args = validate_provider_argv(family, request.argv)
    size = shutil.get_terminal_size((80, 24))
    size = (min(1000, max(1, size.columns)), min(1000, max(1, size.lines)))

    if request.mode == "local-only":
        try:
            terminal.spawn([*command, *args], request.cwd, env, size=size)
            if callable(on_started):
                on_started(LaunchReceipt(None, family, request.mode, 'disabled', None))
            code = terminal.pump()
        finally:
            terminal.close()
        return LaunchReceipt(None, family, request.mode, "disabled", int(code), None, int(code))

    if not cfg.managed_enabled or supervisor is None or not callable(capture):
        raise ValueError('managed_config_unavailable')
    project_for(request.cwd, cfg, request.project)
    if request.session_id:
        # A local resume requires generation-bound launch admission. Browser
        # continuation already has its own durable command/receipt protocol.
        raise ValueError('native_session_unbound')
    attempt = 'cli_' + uuid.uuid4().hex
    session_id = session_prefix(cfg.machine) + attempt
    identity, identity_args = new_identity(family, request.cwd, env)
    cap = None
    manifest = None
    code = 125
    reason = None
    native = None
    error = None

    def reserved(record):
        nonlocal cap
        cap = capture(record.session_id, record.process_group_id)
        cap.prepare_native(identity)
        terminal.on_output = cap.emit_terminal

    try:
        manifest = supervisor.launch_interactive(
            agent=family, command=[*command, *identity_args, *args], cwd=str(request.cwd),
            env_allowlist=env, session_id=session_id, attempt_id=attempt,
            terminal=terminal, size=size, on_reserved=reserved)
        if terminal.child is None or cap is None:
            raise ValueError('session_busy')
        if callable(on_started):
            on_started(LaunchReceipt(manifest.session_id, family, request.mode,
                                    "pending_native_identity", None, None))
        cap.start()
        code = terminal.pump()
    except BaseException as exc:
        reason = 'launch_failed'
        error = exc
    finally:
        try:
            cleanup_verified = False
            try:
                terminal.close()
                cleanup_verified = True
            except Exception as exc:
                error = error or exc
                reason = 'terminal_cleanup_failed'
            try:
                if manifest is not None:
                    native = verify_identity(identity, family=family, cwd=request.cwd)
                    outcome = supervisor.complete_interactive(session_id, code, identity=native)
                    if outcome != 'completed':
                        reason = reason or 'launch_failed'
            except Exception as exc:
                error = error or exc
                reason = reason or 'launch_failed'
            if cap is not None:
                capabilities = supervisor.get(session_id).capability_manifest if manifest else {}
                resumable = (reason is None and code == 0 and native is not None
                             and capabilities.get('native_identity_state') == 'verified'
                             and capabilities.get('resume') is True)
                # No public close claim if an owned descendant may survive.
                if cleanup_verified:
                    cap.finish(code, reason, resumable=resumable)
        finally:
            if cap is not None:
                cap.close()
    if error is not None:
        raise error
    failed = cap.failed or getattr(terminal, 'capture_error', None)
    capture_state = 'failed' if failed else ('pending_upload' if cap.pending else
                    ('native_bound' if native is not None else 'pending_native_identity'))
    if failed:
        reason = 'capture_failed'
    elif cap.pending:
        reason = 'capture_pending'
    return LaunchReceipt(session_id, family, request.mode, capture_state,
                         int(code) if code else (74 if reason else 0), reason, int(code))
