"""Launch the ordinary AGY terminal after Fleet account selection.

This module is intentionally a thin local boundary.  Fleet is consulted once
to select and authorize an account; after that the native ``agy`` process owns
stdin, stdout, prompts, model requests and exit status.  The optional sync
worker observes native files in the background and never enters the terminal
data path.
"""
from __future__ import annotations

import hashlib
import os
import sys
import threading
import time
from pathlib import Path

import yaml

from tools.agent_command import InteractiveCommandError, resolve_interactive_command
from tools.interactive.provider_args import validate_provider_argv
from tools.providers.agy_accounts import AgyAccounts
from tools.provider_accounts_cli import AccountCliError


def _config(ns):
    """Read bounded non-secret launch metadata from runner.yaml."""
    from tools.agf import DEFAULT_CONFIG_PATH

    path = (ns.config or DEFAULT_CONFIG_PATH).expanduser()
    try:
        with path.open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError
        value = yaml.safe_load(raw.decode("utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValueError, TypeError):
        raise AccountCliError("managed_config_unavailable") from None
    if not isinstance(value, dict):
        raise AccountCliError("managed_config_unavailable")
    hub, machine = value.get("hub"), value.get("machine")
    if ns.hub is not None and hub is not None and str(ns.hub).rstrip("/") != str(hub).rstrip("/"):
        raise AccountCliError("chat_local_machine_required")
    if ns.machine is not None and machine is not None and ns.machine != machine:
        raise AccountCliError("chat_local_machine_required")
    return path, value


def _account_root(config):
    supervisor = config.get("supervisor")
    manifest = supervisor.get("manifest_dir") if isinstance(supervisor, dict) else None
    if not isinstance(manifest, str) or not manifest:
        raise AccountCliError("managed_config_unavailable")
    root = Path(manifest).expanduser()
    if not root.is_absolute() or root.is_symlink() or root.resolve() != root:
        raise AccountCliError("managed_config_unavailable")
    return root / "provider-accounts"


def _entry(config):
    agents = config.get("agents")
    value = agents.get("agy", {}) if isinstance(agents, dict) else {}
    return value if isinstance(value, dict) else {}


def _terminal():
    from tools.agf import _terminal as make_terminal
    return make_terminal()


def _sync_start(config, *, profile, account_id, owner_id, app_data_dir, cwd, pid):
    """Best-effort sidecar startup; sync must never gate native interaction."""
    sync = None
    try:
        from tools.interactive.agy_sync import AgyNativeSync
        sync = AgyNativeSync(config, profile=profile, account_id=account_id,
                             owner_id=owner_id, app_data_dir=app_data_dir,
                             cwd=cwd, pid=pid)
        sync.start()
        return sync
    except Exception:  # noqa: BLE001 - sidecar is observational
        _sync_close(sync)
        return None


def _sync_close(sync):
    if sync is None:
        return
    try:
        close = getattr(sync, "close", None)
        if callable(close):
            close()
    except Exception:  # noqa: BLE001 - native process already owns the result
        pass


class _LeaseWatchdog:
    def __init__(self, lease, terminal):
        self.lease, self.terminal = lease, terminal
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="agf-agy-lease", daemon=True)

    def _run(self):
        while not self.stop.is_set():
            try:
                cancelled = self.lease.cancelled()
            except Exception:
                cancelled = True
            if cancelled:
                # Only this launch's terminal is ever touched.  close() stays
                # on the owner thread to avoid racing PTY restoration.
                try:
                    self.terminal.terminate()
                except Exception:
                    pass
                # Native CLIs may ignore SIGTERM while a tool is running.
                # Kill only the Popen/ConPTY process handle owned by this
                # launch; the foreground owner then cleans its process group.
                if not self.stop.wait(2):
                    try:
                        if self.terminal.child.poll() is None:
                            self.terminal.child.kill()
                    except Exception:
                        pass
                return
            self.stop.wait(.25)

    def start(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread is not threading.current_thread():
            # The cancellation path gives the child up to two seconds to
            # honor SIGTERM before the watchdog escalates.  Wait for that
            # bounded path before the owner closes the terminal handles.
            self.thread.join(timeout=3)


def _run_native(terminal, command, cwd, env, *, lease=None, sync_factory=None):
    sync = None
    watchdog = None
    status = 1
    try:
        try:
            terminal_size = os.get_terminal_size(sys.stdin.fileno())
            size = (terminal_size.columns, terminal_size.lines)
        except (OSError, AttributeError, ValueError):
            size = (80, 24)
        if lease is not None and lease.cancelled():
            raise AccountCliError('provider_account_unavailable')
        terminal.spawn(command, cwd, env, size=size)
        if lease is not None:
            watchdog = _LeaseWatchdog(lease, terminal)
            watchdog.start()
        if sync_factory is not None:
            try:
                sync = sync_factory(terminal.child.pid)
            except Exception:  # noqa: BLE001 - sync cannot gate the native CLI
                pass
        status = terminal.pump()
        status = int(status or 0)
        return 128 + abs(status) if status < 0 else status
    finally:
        if watchdog is not None:
            watchdog.close()
        try:
            terminal.close()
        finally:
            _sync_close(sync)


def _project_check(config, project, cwd):
    if project is None:
        return
    projects = config.get("projects")
    entry = projects.get(project) if isinstance(projects, dict) else None
    if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
        raise AccountCliError("unknown_project")
    try:
        root = Path(entry["path"]).expanduser().resolve()
        if not root.is_dir() or not cwd.is_relative_to(root):
            raise ValueError
    except (OSError, ValueError, RuntimeError):
        raise AccountCliError("project_mismatch") from None


def _sync_config(config_path):
    from tools.agf import _load_cfg
    try:
        return _load_cfg(config_path)
    except Exception:  # noqa: BLE001 - uploader credentials are optional here
        return None


def _wait_local_account(accounts, identifier, owner_digest, *, timeout=30):
    """Wait for the signed create operation; never fabricate node ownership."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            state = accounts.read(identifier)
        except ValueError as exc:
            if str(exc) != 'provider_account_unavailable':
                raise
        else:
            if state['owner_digest'] != owner_digest:
                raise AccountCliError('provider_account_owner_mismatch')
            return
        if time.monotonic() >= deadline:
            raise AccountCliError('profile_creation_pending')
        time.sleep(.25)


def run_terminal(client, ns, machine, operator):
    """Select once, then hand the complete interactive session to native AGY."""
    from tools import agf_agy

    validate_provider_argv("agy", ns.provider_args)
    config_path, config = _config(ns)
    if not agf_agy._local_target(config_path, client.origin, machine):
        raise AccountCliError("chat_local_machine_required")
    cwd = Path.cwd().resolve()
    _project_check(config, ns.project, cwd)
    # ``_select`` performs the Fleet lookup and identity enrichment.  There is
    # deliberately no project lookup or cwd mutation on this path.
    row = agf_agy._select(client, ns, machine, operator)
    if row is not None and row.get('enabled') is not True:
        raise AccountCliError("provider_account_disabled")
    identifier = row.get("account_id") if row is not None else None
    owner_digest = hashlib.sha256(str(operator).encode("utf-8")).hexdigest()
    entry = _entry(config)
    try:
        command = resolve_interactive_command("agy", entry, os.environ)
    except InteractiveCommandError as exc:
        raise AccountCliError(getattr(exc, "code", "agent_command_unavailable")) from None

    if identifier is None:
        return _run_native(_terminal(), [*command, *ns.provider_args], cwd, dict(os.environ))

    if os.name == 'nt':
        raise AccountCliError('provider_account_native_isolation_unsupported')
    sync_cfg = _sync_config(config_path)
    # Admission must precede all writes to the account's native environment.
    # The lease remains held until the terminal and sidecar have both stopped.
    try:
        accounts = AgyAccounts(_account_root(config))
        if ns.action == 'login':
            _wait_local_account(accounts, identifier, owner_digest)
            print('即将打开所选账号的原生 AGY；首次登录请按原生提示操作。已有登录需要重登时，在 AGY 中使用 /logout。', file=sys.stderr)
        with accounts.native_runtime(identifier, owner_digest=owner_digest) as lease:
            profile = accounts.profile(identifier)
            env = accounts.native_environment(identifier)
            sync_factory = None
            if sync_cfg is not None:
                sync_factory = lambda pid: _sync_start(sync_cfg, profile=profile,
                    account_id=identifier, owner_id=operator, app_data_dir="antigravity-cli",
                    cwd=cwd, pid=pid)
            return _run_native(_terminal(), [*command, *ns.provider_args], cwd, env,
                               lease=lease, sync_factory=sync_factory)
    except ValueError as exc:
        if str(exc).startswith("provider_account_"):
            raise AccountCliError(str(exc)) from None
        raise


__all__ = ["run_terminal"]
