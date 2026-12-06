"""Fail-closed evidence for the native follow-up queue.

This module turns node-private continuation/account/workspace facts into the
small opaque observation that the Hub can bind to a queue target.  It never
returns native paths, tokens, argv, or account secrets.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping


_CAPABILITY = "queued_followup_v1"
_HEX64 = set("0123456789abcdef")


def _digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                     allow_nan=False).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _account_state(cfg, account_id: str) -> dict[str, Any] | None:
    """Read the node-owned AGY account state, failing closed on any error."""
    try:
        root = Path(cfg.supervisor_manifest_dir) / "provider-accounts"
        from tools.providers.agy_accounts import AgyAccounts
        value = AgyAccounts(root).read(account_id)
        return value if isinstance(value, dict) else None
    except Exception:
        return None


def _valid_hex(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX64


def prove_binding(cfg: Any, task: Mapping[str, Any], manifest: Any,
                  identity: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return an opaque queue capability evidence row only on full proof.

    Queue support deliberately starts with AGY ACP account-bound runner tasks:
    its worker pins account root/id/owner in the launch recipe and exposes a
    generation fence.  Other families remain unsupported until an equivalent
    original-account proof exists.
    """
    try:
        caps = manifest.capability_manifest
        if not isinstance(caps, Mapping) or caps.get("resume") is not True:
            return None
        if caps.get("desktop_bridge") or caps.get("launch_origin") == "agf":
            return None
        if str(getattr(manifest, "agent", "")) != "agy" or task.get("agent_type") != "agy":
            return None
        if task.get("launch_origin") == "agf" or task.get("launch_origin") == "adopt":
            return None
        if not isinstance(getattr(manifest, "session_id", None), str) or not manifest.session_id.startswith("runner_"):
            return None
        attempt = task.get("attempt_id")
        if (not isinstance(attempt, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', attempt)
                or attempt.startswith(('native_', 'cli_')) or manifest.attempt_id != attempt):
            return None
        if not isinstance(getattr(manifest, "machine_id", None), str) or not manifest.machine_id:
            return None
        expected_session = 'runner_' + hashlib.sha256(manifest.machine_id.encode('utf-8')).hexdigest()[:16] + '_' + attempt
        if manifest.session_id != expected_session or not getattr(manifest, 'process_group_id', None):
            return None
        # The task must carry the original account binding, and the private
        # continuation recipe must carry the same account id and owner digest.
        account = task.get("provider_account_id")
        if not isinstance(account, str) or not re.fullmatch(r"pa_[a-f0-9]{32}", account):
            return None
        if caps.get('provider_account_id') != account:
            return None
        options = identity.get("resume_options")
        if not isinstance(options, list) or not all(isinstance(x, str) for x in options):
            return None
        if identity.get("agent") != "agy" or identity.get("session_id") != manifest.session_id:
            return None
        if identity.get("machine_id") != manifest.machine_id or manifest.machine_id != cfg.machine:
            return None
        cwd, exe, token = identity.get("cwd"), identity.get("exe_path"), identity.get("resume_token")
        if not all(isinstance(x, str) and x for x in (cwd, exe, token)) or token.startswith("-"):
            return None
        env = identity.get("env")
        if (not isinstance(env, Mapping) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())
                or identity.get("model_config") is not None):
            return None
        if not Path(cwd).is_dir() or not os.path.isabs(cwd):
            return None
        # Account fields are opaque in this output; they are checked against
        # the signed worker recipe and current private generation state.
        account_index = options.index("--account-id") if "--account-id" in options else -1
        owner_index = options.index("--account-owner") if "--account-owner" in options else -1
        root_index = options.index("--account-root") if "--account-root" in options else -1
        generation_index = options.index('--account-generation') if '--account-generation' in options else -1
        if (min(account_index, owner_index, root_index, generation_index) < 0
                or any(index + 1 >= len(options) for index in
                    (account_index, owner_index, root_index, generation_index))):
            return None
        recipe_account, owner = options[account_index + 1], options[owner_index + 1]
        account_root = options[root_index + 1]
        if (any(options.count(x) != 1 for x in
                    ("--account-id", "--account-owner", "--account-root", '--account-generation'))
                or not options or Path(options[0]).resolve() != Path(__file__).resolve().parents[1] / "providers" / "agy_worker.py"
                or Path(account_root).resolve() != (Path(cfg.supervisor_manifest_dir) / "provider-accounts").resolve()
                or recipe_account != account or not _valid_hex(owner) or not os.path.isabs(account_root)):
            return None
        state = _account_state(cfg, account)
        if not isinstance(state, Mapping) or state.get("state") != "ready" or state.get("logged_in") is not True:
            return None
        if state.get("account_id") not in (None, account) or state.get("owner_digest") != owner:
            return None
        generation = state.get("generation")
        if (type(generation) is not int or generation < 1
                or options[generation_index + 1] != str(generation)):
            return None
        project_name = task.get("project")
        projects = getattr(cfg, "projects", {})
        project = projects.get(project_name) if isinstance(projects, Mapping) else None
        if not isinstance(project, (str, os.PathLike)):
            return None
        project = Path(project).resolve()
        cwd_path = Path(cwd).resolve()
        task_id = task.get("task_id")
        if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", task_id):
            return None
        expected = project.parent / (project.name + ".fleet-worktrees") / task_id
        if expected.is_symlink() or cwd_path != expected.resolve():
            return None
        project_info, cwd_info = project.stat(), cwd_path.stat()
        workspace = _digest({"project": str(project), "worktree": str(cwd_path),
            "registration": str(project_name), "project_file_identity": [project_info.st_dev, project_info.st_ino],
            "worktree_file_identity": [cwd_info.st_dev, cwd_info.st_ino]})
        native = _digest({"machine": manifest.machine_id, "session": manifest.session_id, "attempt": attempt,
                          "process_group_id": manifest.process_group_id,
                          "agent": "agy", "cwd": str(cwd_path), "exe": os.path.realpath(exe),
                          "resume_token": token, "options": options, "env": dict(env),
                          "account": account, "owner": owner, "generation": generation})
        return {"version": 1, "capability": _CAPABILITY,
                "machine_id": manifest.machine_id, "session_id": manifest.session_id,
                "attempt_id": attempt, "provider_account_id": account,
                "workspace_registration_identity": workspace,
                "native_binding_revision": native, "account_generation": generation}
    except Exception:
        return None


def load_identity(cfg, session_id):
    """Bounded private read; never trusts a public/native display identifier."""
    from tools.runner_source import private_read
    path = Path(cfg.supervisor_manifest_dir) / 'continuations' / (session_id + '.json')
    value = json.loads(private_read(path, 131072))
    return value if isinstance(value, dict) else {}


def writer_lock(cfg, identity):
    """One cooperative native writer across sessions and controller processes."""
    from fleet_core.locking import OwnedLock
    key = _digest({'agent': identity['agent'], 'native': identity['resume_token'],
                   'cwd': str(Path(identity['cwd']).resolve())})
    return OwnedLock(Path(cfg.supervisor_manifest_dir) / 'native-writers' / (key + '.lock'),
                     purpose='queued-native-writer')


def retain_capture_end(capture, task, exit_code, resumable):
    """Called only by the owning RunnerCapture after wait_session returned.

    The initial protocol marker distinguishes new managed runner evidence from
    retained historical captures. Replay does not manufacture this marker or
    an ended turn.
    """
    from tools.runner_source import atomic_private_json
    from tools.supervisor.model import ManagedSessionManifest
    if task.get('queue_protocol_version') != 1:
        return None
    manifest = ManagedSessionManifest.from_json((Path(capture.cfg.supervisor_manifest_dir)
        / (capture.session_id + '.json')).read_text(encoding='utf-8'))
    identity = load_identity(capture.cfg, capture.session_id)
    binding = prove_binding(capture.cfg, task, manifest, identity)
    frozen = task.get('queue_binding')
    if (resumable and manifest.state == 'terminated' and manifest.reason == 'completed'
            and binding is not None and (frozen is None or frozen == binding)):
        task['queue_binding'] = binding
        task['queue_end'] = {'exit_code': exit_code, 'process_group_id': manifest.process_group_id,
                             'native_binding_revision': binding['native_binding_revision']}
        atomic_private_json(capture.record, task)
        return binding
    task['queue_end'] = None
    atomic_private_json(capture.record, task)
    return None
