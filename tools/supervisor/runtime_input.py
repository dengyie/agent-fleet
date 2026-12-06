"""Explicit, disabled-by-default bridge to the existing native writer.

This module neither discovers nor starts runtimes. A trusted owner supplies its
already-bound registry and an engine-specific account/workspace verifier. The
returned lane uses the queue's exact writer key and pins Supervisor authority
through the mailbox's short staging/write section, never through an RPC wait.
"""
from __future__ import annotations

from pathlib import Path

from fleet_core.runtime_input import RuntimeInputError, runtime_target_digest
from tools.providers.runtime_input import RuntimeBinding, SessionInputLane
from tools.runner_source import SourceUploadError
from tools.supervisor import queue_evidence
from tools.supervisor.model import RUNNING, TERMINATED


class _EntryLaneLock:
    """Keep every inherited lane operation in entry -> lane lock order.

    SessionInputLane consistently enters its RLock as a context manager. This
    private composite preserves that reentrant contract without editing the
    provider primitive or allowing one of its methods to invert lock order.
    """

    def __init__(self, entry_lock, lane_lock):
        self.entry_lock, self.lane_lock = entry_lock, lane_lock

    def __enter__(self):
        self.entry_lock.acquire()
        try:
            self.lane_lock.acquire()
        except BaseException:
            self.entry_lock.release()
            raise
        return self

    def __exit__(self, *_):
        self.lane_lock.release()
        self.entry_lock.release()


class _SupervisorInputLane(SessionInputLane):
    def __init__(self, registry, supervisor, entry, cfg, identity, verifier,
                 release_verifier):
        super().__init__(registry, enabled=True, release_verifier=release_verifier)
        self._supervisor, self._entry, self._cfg = supervisor, entry, cfg
        self._identity, self._verifier = identity, verifier
        self._target_digest = self._current_target_digest(registry.current(entry.manifest.session_id))
        self._lock = _EntryLaneLock(entry.control_lock, self._lock)

    def _current_target_digest(self, binding):
        if not isinstance(binding, RuntimeBinding):
            raise RuntimeInputError('stale_runtime_generation', 409)
        return runtime_target_digest(machine_id=self._entry.manifest.machine_id,
            session_id=self._entry.manifest.session_id,
            attempt_id=self._entry.manifest.attempt_id,
            account_digest=binding.account_digest, workspace_digest=binding.workspace_digest)

    def _authority(self, binding):
        entry, supervisor = self._entry, self._supervisor
        if (not isinstance(binding, RuntimeBinding)
                or supervisor._entries.get(binding.session_id) is not entry
                or entry.control_epoch != binding.epoch
                or self._current_target_digest(binding) != self._target_digest):
            return 'stale_runtime_generation'
        manifest = entry.manifest
        if (manifest.session_id != binding.session_id
                or manifest.machine_id != supervisor._machine_id
                or entry.resume_pending is not None):
            return 'source_unavailable'
        try:
            if Path(self._cfg.supervisor_manifest_dir).resolve() != supervisor._manifest_dir.resolve():
                return 'source_unavailable'
            identity = queue_evidence.load_identity(self._cfg, binding.session_id)
            disk = supervisor._read_disk_manifest(binding.session_id)
            if (disk is None or disk.agent != manifest.agent
                    or disk.process_group_id != manifest.process_group_id
                    or disk.state not in {RUNNING, TERMINATED}
                    or disk.state == TERMINATED and disk.reason != 'completed'
                    or disk.reason == 'escape_unverified'):
                return 'source_unavailable'
            if (identity != self._identity or identity['session_id'] != binding.session_id
                    or identity['machine_id'] != manifest.machine_id
                    or identity['agent'] != manifest.agent
                    or identity['resume_token'] != binding.native_identity
                    or entry.resume_token != binding.native_identity
                    or not isinstance(entry.cwd, str)
                    or Path(entry.cwd).resolve() != Path(identity['cwd']).resolve()
                    or entry.env != identity['env'] or entry.exe_path != identity['exe_path']
                    or entry.resume_options != identity.get('resume_options', [])):
                return 'stale_runtime_generation'
            # This callback must use independent original-runtime evidence.
            # A session id or an echo of binding does not prove an account.
        except (OSError, ValueError, TypeError, KeyError, AttributeError, SourceUploadError):
            return 'account_binding_unverified'
        try:
            verified = self._verifier(binding, identity)
        except Exception:  # noqa: BLE001 - Untrusted engine proof failure must fail closed.
            return 'account_binding_unverified'
        if verified is not True:
            return 'account_binding_unverified'
        return None

    def check(self, binding):
        with self._lock:
            return self._authority(binding) or super().check(binding)

    def stage(self, binding, action, request_id):
        with self._lock:
            reason = self.check(binding)
            if reason:
                return reason
            # Natural completion may still need a verified writer release,
            # but it must never admit another live-turn write.
            disk = self._supervisor._read_disk_manifest(binding.session_id)
            if self._entry.manifest.state != RUNNING or disk is None or disk.state != RUNNING:
                return 'no_active_turn'
            return super().stage(binding, action, request_id)

    def check_staged(self, binding, action, request_id):
        with self._lock:
            reason = super().check_staged(binding, action, request_id)
            if reason:
                return reason
            # Completion can be observed after staging by another Supervisor.
            # A completed turn may release its proven writer, never receive a
            # delayed native write just because its command was staged first.
            disk = self._supervisor._read_disk_manifest(binding.session_id)
            if self._entry.manifest.state != RUNNING or disk is None or disk.state != RUNNING:
                return 'no_active_turn'
            return None

    def advance_turn(self, previous, replacement, *, persist=None):
        with self._lock:
            reason = self._authority(replacement)
            if reason:
                raise RuntimeInputError(reason, 409)
            return super().advance_turn(previous, replacement, persist=persist)


def claim_runtime_input(supervisor, cfg, registry, binding, *, enabled=False,
                        binding_verifier=None, release_verifier=None):
    """Claim the original queue writer for an explicitly verified runtime.

    No call sites are installed by this seam. The worker must supply the exact
    current process-owned binding, plus a read-only engine verifier for its
    original account and registered workspace. Missing release verification
    keeps the writer held. Native identity is never added to a public manifest.
    """
    if type(enabled) is not bool:
        raise RuntimeInputError('invalid_runtime_input_gate')
    if not enabled:
        raise RuntimeInputError('unsupported_version', 409)
    if not isinstance(binding, RuntimeBinding):
        raise RuntimeInputError('stale_runtime_generation', 409)
    if not callable(binding_verifier):
        raise RuntimeInputError('account_binding_unverified', 409)
    entry = supervisor._entries.get(binding.session_id)
    if entry is None:
        raise RuntimeInputError('source_unavailable', 409)
    with entry.control_lock:
        try:
            if Path(cfg.supervisor_manifest_dir).resolve() != supervisor._manifest_dir.resolve():
                raise RuntimeInputError('source_unavailable', 409)
            identity = queue_evidence.load_identity(cfg, binding.session_id)
        except RuntimeInputError:
            raise
        except (OSError, ValueError, TypeError, KeyError, AttributeError, SourceUploadError):
            raise RuntimeInputError('source_unavailable', 409) from None
        lane = _SupervisorInputLane(registry, supervisor, entry, cfg, identity,
                                    binding_verifier, release_verifier)
        reason = lane._authority(binding)
        if reason:
            raise RuntimeInputError(reason, 409)
        if entry.manifest.state != RUNNING:
            raise RuntimeInputError('no_active_turn', 409)
        # No runtime-specific namespace or hash: this is exactly the lock used
        # by ContinuationCapture and queue_evidence's idle observation.
        lane.claim(binding, writer_lock=queue_evidence.writer_lock(cfg, identity))
        return lane
