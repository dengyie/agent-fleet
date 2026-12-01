"""tools/supervisor/native_resume.py — 原生会话续接（native resume）。

从 ``supervisor.py`` 拆出：family 续接能力集合（派生自 ``agent_profiles``）、
私有续接身份（cwd/env/token/exe）的提取、family resume argv 构造，以及
``Supervisor.append_user_turn`` 的前置判定（``NativeResumeMixin``）。
"""
from __future__ import annotations

import os
import json
import subprocess
import re
from pathlib import Path
from typing import Mapping

from agent_profiles import (NATIVE_RESUME_AGENT_TYPES, PROFILES,
                            RESUME_VERIFIABLE_AGENT_TYPES,
                            SESSION_PATH_RESUME_AGENT_TYPES)
from fleet_core.process.local_process import run as run_local
from tools.adapters.native_resume import (  # noqa: F401 — compatibility exports
    _RESUME_FORBIDDEN_FLAGS, build_resume_argv as _build_resume_argv,
    continuation_options, native_resume_argv as _native_resume_argv,
)
from tools.supervisor.group_ops import validate_command
from tools.supervisor.handles import _ManagedEntry, _stamp_private_identity
from tools.supervisor.model import PAUSED, QUARANTINED, TERMINAL_STATES

# Per-family native resume capabilities, derived from agent_profiles (the
# single source of truth).  Native: a family resume argv exists and attach with
# a native path stamps ``resume``.  Verifiable: resume may be proven by probing
# the attached exe.  Session-path: the resume token is the native file path.
_NATIVE_RESUME_FAMILIES = frozenset(NATIVE_RESUME_AGENT_TYPES)
_RESUME_VERIFIABLE_FAMILIES = frozenset(RESUME_VERIFIABLE_AGENT_TYPES)
_SESSION_PATH_RESUME_FAMILIES = frozenset(SESSION_PATH_RESUME_AGENT_TYPES)


def build_resume_argv(family, exe, token, text, options=()):
    """Compatibility injection point; CLI syntax is implemented by adapter."""
    return _build_resume_argv(family, exe, token, text, options,
                              resume_builder=_native_resume_argv)


def interactive_resume_recipe(family: str, command: list[str]) -> bool:
    """Prove the terminal recipe fits the existing native resume builder.

    Identity proves which conversation was captured, not which executable
    grammar can resume it. Unknown wrappers/subcommands remain observation
    only. The npm entrypoints come from the existing local command resolver.
    """
    from tools.agent_command import _NPM
    definition = _NPM.get(family)
    if not definition or not command:
        return False
    binary, packages = definition
    executable = command[0].replace('\\', '/').rsplit('/', 1)[-1].lower()
    start = 1
    options = continuation_options(family, command)
    if executable in {'node', 'node.exe'}:
        if len(command) < 2:
            return False
        script = command[1].replace('\\', '/')
        if (not any(script.endswith('/' + package + '/' + entry)
                    for package, entry in packages)
                or not options or options[0] != command[1]):
            return False
        start, options = 2, options[1:]
    elif executable not in {binary, binary + '.exe'}:
        return False
    selectors = {'claude_code': '--session-id', 'pi': '--session'}
    presentation = {'codex': {'--no-alt-screen'}, 'claude_code': {'--verbose'}}
    selector_seen = False
    index = start
    while index < len(command):
        arg = command[index]
        if arg == '--':
            # Explicit prompt delimiter has no launch-prefix meaning.
            return not options
        if arg == selectors.get(family):
            if selector_seen or index + 1 >= len(command) or not command[index + 1]:
                return False
            selector_seen = True
            index += 2
            continue
        if arg in presentation.get(family, set()):
            index += 1
            continue
        if not options or arg != options[0]:
            return False
        options.pop(0)
        index += 1
    return not options


def _live_process_cwd(pid: int) -> str | None:
    """Best-effort live cwd for an attached pid.  Never opens files.

    Linux uses ``/proc/<pid>/cwd``; macOS falls back to ``lsof -Fn``.
    ``/tmp`` is not resume identity.  Fail closed on any error.
    """
    try:
        pid_i = int(pid)
    except (TypeError, ValueError):
        return None
    if pid_i <= 0:
        return None
    try:
        path = os.readlink(f"/proc/{pid_i}/cwd")
        if isinstance(path, str) and path and path != "/tmp" and os.path.isdir(path):
            return path
    except OSError:
        pass
    lsof = next((p for p in ("/usr/sbin/lsof", "/usr/bin/lsof", "/bin/lsof")
                 if os.path.isfile(p)), None)
    if lsof is None:
        return None
    try:
        completed = run_local(
            [lsof, "-a", "-p", str(pid_i), "-d", "cwd", "-Fn"],
            capture_output=True, text=True, timeout=2,
            stdin=subprocess.DEVNULL, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in (completed.stdout or "").splitlines():
        if not line.startswith("n"):
            continue
        path = line[1:].strip()
        if path and path != "/tmp" and os.path.isdir(path):
            return path
    return None


def _resume_token_from_native_path(path: str | None) -> str | None:
    """Read the exact transcript identity; verify rollout metadata against its filename."""
    if not isinstance(path, str) or not path:
        return None
    stem = Path(path).stem
    if stem.startswith(("rollout-", "model-io-")):
        try:
            with open(path, encoding='utf-8') as stream:
                first = json.loads(stream.readline(1 << 20))
            if stem.startswith('model-io-'):
                token = first.get('sessionId') if first.get('type') == 'model_io' else None
                matches = stem == 'model-io-' + token if isinstance(token, str) else False
            else:
                token = first.get('payload', {}).get('id') if first.get('type') == 'session_meta' else None
                matches = stem.endswith('-' + token) if isinstance(token, str) else False
            return token if isinstance(token, str) and token and matches else None
        except (OSError, ValueError, AttributeError):
            return None
    if not stem:
        return None
    if not all(ch.isalnum() or ch in "._-" for ch in stem):
        return None
    if not stem[0].isalnum():
        return None
    return stem


def _native_resume_identity(entry):
    """Return ``(cwd, env, token, exe)`` when a private native identity exists.

    Identity is read from the entry first (survives ``_release_handle``) and
    then from the live handle.  Missing cwd/env/token/exe, or a ``/tmp``
    fallback cwd, is not resume — callers must refuse sibling spawn.
    """
    if entry is None:
        return None
    handle = getattr(entry, "handle", None)

    def _pick(name):
        for src in (entry, handle):
            if src is None:
                continue
            val = getattr(src, name, None)
            if val or (name == "env" and isinstance(val, Mapping)):
                return val
        return None

    cwd = _pick("cwd")
    env = _pick("env")
    token = _pick("resume_token")
    exe = _pick("exe_path")
    native = _pick("native_file_path")
    if not isinstance(cwd, str) or not cwd or cwd == "/tmp":
        return None
    if not isinstance(token, str) or not token:
        return None
    if not isinstance(exe, str) or not exe:
        return None
    if not isinstance(env, Mapping):
        return None
    env = dict(env)
    entry.cwd = cwd
    entry.env = env
    entry.resume_token = token
    entry.exe_path = exe
    if isinstance(native, str) and native:
        entry.native_file_path = native
    _stamp_private_identity(handle, entry)
    return (cwd, env, token, exe)




class NativeResumeMixin:
    """``Supervisor`` 的续接判定：能力证明与续接 argv/身份准备。"""

    def _resume_allowed(self, m, session_id: str) -> bool:
        """True only when the family has a proven resume capability.

        An explicit ``capability_manifest['resume']`` wins.  Otherwise a
        verifiable family (codex / claude_code) may be probed from the
        attached exe; Hermes / missing exe stay False.  ``pi`` is claimed
        only when attach already stamped a native session file (see
        ``attach_to_existing``).
        """
        caps = getattr(m, "capability_manifest", None)
        if not isinstance(caps, Mapping):
            caps = {}
        if caps.get('launch_origin') == 'agf':
            return caps.get('native_identity_state') == 'verified' and caps.get('resume') is True
        if "resume" in caps:
            return bool(caps.get("resume"))
        family = str(getattr(m, "agent", "") or "")
        if family not in _RESUME_VERIFIABLE_FAMILIES:
            return False
        exe = None
        try:
            handle = self._handle_of(session_id)
        except Exception:
            handle = None
        if handle is not None:
            exe = getattr(handle, "exe_path", None)
        if not isinstance(exe, str) or not exe:
            entry = self._entries.get(session_id)
            exe = getattr(entry, "exe_path", None) if entry is not None else None
        if not isinstance(exe, str) or not exe:
            return False
        try:
            from tools.session.probe import probe_agent
            # probe keys families by CLI name (claude_code -> claude).
            probe_family = PROFILES[family].probe_family or family
            manifest = probe_agent(probe_family, [exe], verify_resume=True)
            claimed = bool(getattr(manifest, "resume", False))
        except Exception:
            return False
        try:
            updated = dict(caps)
            updated["resume"] = claimed
            m.capability_manifest = updated
            self._persist(m)
        except Exception:
            pass
        return claimed

    def _prepare_user_turn(self, session_id: str, text: str,
                           entry: _ManagedEntry):
        """Follow-up via native session resume, never stdin /tmp sibling.

        ``create(argv, None, {})`` would land in ``/tmp``, inherit a secret-free
        env, close unused stdout (SIGPIPE), and orphan the handle — that is
        not resume. Unverified attached sessions stay unsupported. Families without
        proven resume stay ``resume_unverified``.  Claimed resume without a
        private native identity (cwd/env/token/exe) is still refused.  A
        complete identity starts a new CLI process with ``--resume``, the
        original cwd/env, and stdin=DEVNULL; it is never SIGCONT thaw.
        Private identity lives on the entry so a naturally finished session
        can still resume after ``_release_handle``.
        """
        m = entry.manifest
        queue_generation = None
        preflight = getattr(entry, '_queue_preflight', None)
        if preflight is not None:
            from tools.supervisor.queue_evidence import load_identity, prove_binding
            try:
                cfg, task, writer = preflight
                identity = load_identity(cfg, session_id)
                current = prove_binding(cfg, task, m, identity)
                if not writer.held or current != task.get('queue_binding'):
                    return 'native_session_unbound'
                queue_generation = current['account_generation']
            except Exception:
                return 'native_session_unbound'
        if m.capability_manifest.get('launch_origin') == 'agf':
            if m.state not in TERMINAL_STATES:
                return 'session_busy'
            if (m.capability_manifest.get('native_identity_state') != 'verified'
                    or m.capability_manifest.get('resume') is not True):
                return 'native_session_unbound'
        if entry.handle is None:
            disk = self._read_disk_manifest(session_id)
            if disk is not None:
                m.state, m.reason = disk.state, disk.reason
            if self._continuations.path(session_id).exists() and not self._continuations.restore(entry):
                return 'model_config_unavailable'
        if m.reason == 'escape_unverified':
            return 'escape_unverified'
        if m.state in TERMINAL_STATES and m.reason != "completed":
            return m.state
        gate = self._guard_adopted(session_id)
        if gate:
            return gate
        family = str(getattr(m, "agent", "") or "")
        if family not in _NATIVE_RESUME_FAMILIES:
            return "unsupported_action"
        if not self._resume_allowed(m, session_id):
            return "resume_unverified"
        if not isinstance(text, str) or not text:
            return "control_failed"
        if m.state in (PAUSED, QUARANTINED):
            return "unsupported_action"
        identity = _native_resume_identity(entry)
        if identity is None:
            if m.state in TERMINAL_STATES:
                return m.state
            # Do not call GroupOps.create.  Missing native identity is a
            # sibling spawn, not resume.
            return "unsupported_action"
        cwd, env, token, exe = identity
        from tools.supervisor.model_config import effective_model_config
        try:
            options, env = effective_model_config(entry, self._continuations.root)
        except (ValueError, OSError, TypeError):
            return 'model_config_unavailable'
        if preflight is not None:
            # Restoration and model routing are independent mutable sources.
            # Compare the actual invocation identity, not only the disk proof
            # sampled before those steps, while holding the native writer lock.
            actual = {'session_id': m.session_id, 'machine_id': m.machine_id, 'agent': family,
                'cwd': cwd, 'env': env, 'exe_path': exe, 'resume_token': token,
                'resume_options': options, 'model_config': entry.model_config}
            if prove_binding(cfg, task, m, actual) != task.get('queue_binding'):
                return 'native_session_unbound'
        argv = build_resume_argv(family, exe, token, text, options)
        if queue_generation is not None and argv:
            argv.extend(['--account-generation', str(queue_generation)])
        if not validate_command(argv) or not cwd:
            return "unsupported_action"
        return m, entry.handle, argv, cwd, env

    def configure_model(self, session_id, config):
        """Atomically bind a model to a finished managed native conversation."""
        from dataclasses import replace
        from fleet_core.session_models import AGENT_PROTOCOLS, validate_model_delivery
        from tools.supervisor.model_config import codex_provider, original_model, _claude_settings
        self.get(session_id)
        entry = self._entries[session_id]
        with entry.control_lock:
            if entry.resume_pending is not None:
                return 'session_busy'
            m = entry.manifest
            if m.capability_manifest.get('desktop_bridge') or m.agent not in AGENT_PROTOCOLS:
                return 'unsupported_action'
            if m.state != 'terminated' or m.reason != 'completed':
                return 'session_busy'
            if not self.continuation_ready(session_id):
                return 'native_session_unbound'
            try:
                value = validate_model_delivery(config, m.agent)
                if value['mode'] == 'catalog':
                    if m.agent == 'codex':
                        codex_provider(entry)
                    else:
                        _claude_settings(entry.resume_options, entry.cwd)
                baseline = entry.restore_model if entry.model_config is not None else original_model(entry)
                if value['mode'] == 'original' and entry.model_config is not None and not baseline:
                    return 'model_original_unavailable'
                candidate = replace(entry, model_config=None if value['mode'] == 'original' else value,
                                    restore_model=baseline)
                if not self._continuations.save(candidate):
                    return 'model_config_unavailable'
            except ValueError as exc:
                return str(exc) if str(exc) in {'native_provider_unbound', 'native_settings_unreadable'} else 'model_config_unavailable'
            except (OSError, TypeError):
                return 'model_config_unavailable'
            entry.model_config = candidate.model_config
            entry.restore_model = candidate.restore_model
            return 'model_restored' if value['mode'] == 'original' else 'model_configured'

    def continuation_ready(self, session_id: str) -> bool:
        """True only when the retained identity can accept another turn safely."""
        m = self.get(session_id)
        if (m.capability_manifest.get('launch_origin') == 'agf'
                and (m.capability_manifest.get('native_identity_state') != 'verified'
                     or m.capability_manifest.get('resume') is not True)):
            return False
        if not (m.state == 'terminated' and m.reason == 'completed'
                and self.continuation_retained(session_id)):
            return False
        entry = self._entries[session_id]
        if m.agent == 'agy':
            # Historical print identities remain recoverable but are not ACP
            # launch recipes. Never advertise a turn the actual builder refuses.
            ready = bool(entry.manifest.capability_manifest.get('resume')
                         and build_resume_argv('agy', entry.exe_path, entry.resume_token,
                                               'readiness', entry.resume_options))
            if not ready and entry.manifest.capability_manifest.get('resume'):
                entry.manifest.capability_manifest = {**entry.manifest.capability_manifest, 'resume': False}
                self._persist(entry.manifest)
            return ready
        return True

    def continuation_retained(self, session_id: str) -> bool:
        """Keep the original worktree/identity even after degraded completion.

        Retention is not permission to deliver into an unverified process group.
        """
        self.get(session_id)
        entry = self._entries[session_id]
        return bool(self._continuations.restore(entry)
                    and (entry.manifest.capability_manifest.get('resume')
                         or entry.manifest.agent == 'agy'))

    def _capture_native_identity(self, entry, line: str) -> None:
        if not entry.persist_continuation:
            return
        try:
            family = entry.manifest.agent
            if family == 'hermes':
                match = re.fullmatch(r'\s*session_id: ([A-Za-z0-9_-]{1,256})\s*', line)
                row = {'session_id': match.group(1)} if match else {}
            elif family == 'zcode':
                if not entry.native_output and not line.lstrip().startswith('{'):
                    return
                entry.native_output += line + '\n'
                if len(entry.native_output) > (1 << 20):
                    entry.native_output = ''
                    return
                try:
                    row = json.loads(entry.native_output)
                except ValueError:
                    return
                entry.native_output = ''
            else:
                row = json.loads(line)
            token, resume_supported = None, True
            if entry.manifest.agent == 'codex' and row.get('type') == 'thread.started':
                token = row.get('thread_id')
            elif entry.manifest.agent == 'claude_code' and row.get('type') in {'system', 'result'}:
                token = row.get('session_id')
            elif entry.manifest.agent == 'pi' and row.get('type') == 'session':
                token = row.get('id')
            elif family == 'agy' and row.get('type') == 'fleet_acp_session':
                from tools.providers.agy_runtime import native_identity
                token = native_identity(row.get('session_id'))
                resume_supported = row.get('resume_supported') is True
                if (not token or not isinstance(row.get('cwd'), str)
                        or os.path.normcase(os.path.realpath(row['cwd'])) != os.path.normcase(os.path.realpath(entry.cwd))):
                    return
            elif family == 'agy' and row.get('event') == 'init':
                resume_supported = False
                token = row.get('conversation_id')
                details = row.get('init')
                if (not isinstance(details, dict) or not isinstance(details.get('cwd'), str)
                        or os.path.normcase(os.path.realpath(details['cwd']))
                        != os.path.normcase(os.path.realpath(entry.cwd))
                        or not isinstance(token, str)
                        or not re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', token)):
                    return
            elif family in {'zcode', 'hermes'}:
                token = row.get('sessionId') if family == 'zcode' else row.get('session_id')
                from tools.session.native_storage import database_path, verify_identity
                if not verify_identity(family, database_path(family, entry.env or {}), token, entry.cwd):
                    return
            if not isinstance(token, str) or not token or token.startswith('-'):
                return
            entry.resume_token = token
            if self._continuations.save(entry):
                entry.manifest.capability_manifest = {**entry.manifest.capability_manifest, 'resume': resume_supported}
                self._persist(entry.manifest)
        except (OSError, ValueError, TypeError, AttributeError):
            return

    def _capture_native_storage(self, entry, consumer):
        if entry.manifest.agent not in {'zcode', 'hermes'} or not entry.resume_token:
            return
        from tools.session.native_storage import database_path, read_events
        try:
            events, cursor = read_events(entry.manifest.agent, database_path(entry.manifest.agent, entry.env or {}),
                                         entry.resume_token, entry.native_cursor)
            for event in events:
                consumer(json.dumps(event, ensure_ascii=False))
            entry.native_cursor = cursor
            self._continuations.save(entry)
        except Exception:
            consumer(json.dumps({'kind': 'capture_gap', 'payload': {'reason': 'source_unavailable'}}))
