"""tools/supervisor/control_client.py — 本地拉取式签名控制客户端（Task 9 / §13）。

The Agent only ever *pulls*:
  POST /api/supervisor/poll      (authenticated by supervisor credential)
  POST /api/supervisor/receipts  (bounded, five fields)

Every pulled command passes a single local gate before execution:

* session existence pre-check (opaque probe: none -> bounded ``unknown_session``);
* ``fleet_core.control.validate_command`` — Ed25519 signature over canonical
  bytes, action in the fixed control-action set (incl. ``adopt``/``detach``
  and the default-off Phase 4/5 tokens), machine/session/attempt scope, TTL
  expiry, clock skew, nonce uniqueness, and bounded payload for
  ``append_user_turn`` / ``apply_local_profile``;
* a race-condition state gate mirroring the Hub's conflict precedence
  (``terminate``/``quarantine`` block a stale ``resume``);
* execution through the *local* ``Supervisor`` fixed methods ONLY — never a
  raw/spawn of the command string.

A bounded receipt (``command_id, machine_id, status, reason, received_at``) is
uploaded in every case — success, already-finished, and rejection — so the Hub
never has to guess parse from a bare poll.  No signature, nonce, credential,
path, or arbitrary action value is ever included in a receipt or a log line.

The signed ``adopt`` envelope (Task 8) is the bridge carrier: it may carry a
bounded top-level ``candidate`` (pid / started_at / exe_path / agent_family /
native_file_path) that the Hub snapshotted at adopt-time.  The client NEVER
trusts it blindly — the values feed ``Supervisor.attach_to_existing`` whose
live identity re-read compares against the running process before anything is
bound.  A successful attach (``"adopted"``) starts exactly ONE managed native
transcript through the injected ``bridge_factory`` (a ``SessionBridge``-shaped
object); a failed attach NEVER starts a bridge; ``detach`` flushes + closes
the bridge before dropping the supervised entry, and never signals.
"""
from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
import json
import os
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from tools.client_update.runtime import client_headers

ROLE = "control-client"
USER_AGENT = client_headers(ROLE)["User-Agent"]

#: KeepAlive loops used to surface ``poll_transport_error`` on a single
#: TLS handshake timeout (same class as the task-runner SSL timeout).
#: HTTP 4xx/5xx are still returned, never retried.
_HTTP_TIMEOUT_S = 10.0
_HTTP_ATTEMPTS = 3
_HTTP_RETRY_SLEEP_S = 0.4

from fleet_core import control as ctrl

#: The only actions the client may dispatch — mirror of both the Hub's fixed
#: set and ``tools.supervisor.supervisor.CONTROL_ACTIONS``.
#: nonce 标记 / 回执的保留期与清理频率
NONCE_MARKER_MIN_AGE_S = 86400.0
RECEIPT_MAX_AGE_S = 7 * 86400.0
NONCE_PRUNE_INTERVAL_S = 3600.0

_LOCAL_ACTIONS = frozenset(ctrl.CONTROL_ACTIONS)
_PAYLOAD_ACTIONS = frozenset(ctrl.PAYLOAD_ACTIONS)

#: Race/state gates for a *stale* command the Hub already pre-empted.  If the
#: local session has already been quarantined or terminated, a later resume is
#: never executed (the graceful-decision stays with the Hub's receipt).
_SCOPE_BLOCKED = {
    "resume_session": frozenset({"quarantined", "terminated"}),
    "quarantine_session": frozenset({"quarantined", "terminated"}),
    "terminate_session": frozenset({"terminated"}),
    "cancel_attempt": frozenset({"terminated", "quarantined"}),
    "pause_session": frozenset(),
    "append_user_turn": frozenset({"quarantined", "terminated"}),
    "apply_local_profile": frozenset({"terminated"}),
    "configure_model": frozenset({"quarantined", "terminated"}),
    "answer_native_request": frozenset({"quarantined", "terminated", "paused"}),
}

#: Supervisor method callable keyed exactly by control action (fixed surface).
_ACTION_HANDLERS: dict[str, Callable[..., Any]] = {}


def _register_handlers() -> None:
    from tools.supervisor.supervisor import Supervisor

    _ACTION_HANDLERS.update({
        "pause_session": Supervisor.pause_session,
        "resume_session": Supervisor.resume_session,
        "terminate_session": Supervisor.terminate_session,
        "quarantine_session": Supervisor.quarantine_session,
        "cancel_attempt": Supervisor.cancel_attempt,
        "append_user_turn": Supervisor.append_user_turn,
        "apply_local_profile": Supervisor.apply_local_profile,
        # ``detach`` drops the supervised entry WITHOUT touching the process;
        # the bridge close/flush is handled by the client (``_execute``), not
        # by the Supervisor method.  ``adopt`` is NOT in this table — it is a
        # signed-envelope route executed by ``_execute_adopt`` (attach -> one
        # managed native bridge).
        "detach": Supervisor.detach,
    })


_register_handlers()

_EXECUTION_OK = frozenset({
    "pause", "paused", "resume", "resumed", "running",
    "quarantined", "quarantine",
    "terminated", "terminated_forced",
    "appended", "applied",
})
#: Guard refusals for an adopted session: bounded codes that MUST never reach
#: a signal; surfaced as ``rejected`` receipts (like the other refused paths).
#: No code in ``_EXECUTION_OK`` overlaps these four — the mapping is additive.
_GUARD_REJECTED = frozenset({
    "adoption_revoked", "pid_reused", "exe_changed", "no_permission",
})
_TERMINAL_STATES = frozenset({"terminated"})

#: No raw/except text ever reaches a receipt reason; map unexpected outcomes to
#: this bounded code.
_UNEXPECTED = "control_failed"
_MODEL_FAILURES = frozenset({'model_configuration_changed', 'model_protocol_unavailable',
    'model_credential_unavailable', 'model_unavailable', 'model_command_unavailable',
    'model_configuration_invalid', 'model_config_unavailable', 'model_original_unavailable',
    'native_provider_unbound', 'native_settings_unreadable', 'session_action_unavailable', 'forbidden'})


def _rfc3339(ts: float | None = None) -> str:
    ts = time.time() if ts is None else float(ts)
    return (datetime.fromtimestamp(ts, timezone.utc).isoformat()
            .replace("+00:00", "Z"))


#: Bounded length caps for the signed-envelope adoption candidate.  The Hub
#: already bounds these fields at enqueue-time; this is the probe-side gate
#: applied before ANY attach/bridge work (a maliciously oversized envelope
#: candidate is ``invalid_candidate``, nothing is touched).
_CANDIDATE_SHORT_MAX = 128
_CANDIDATE_PATH_MAX = 4096


def _bounded_hash(value: str) -> str:
    """A deterministic opaque digest (hex) for a bounded token/id."""
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def _validate_candidate(candidate: Any) -> tuple:
    """Validate a signed ``adopt`` candidate; returns a bounded field tuple.

    Returns ``(ok, pid, started_at, exe_path, native_file_path, family)`` where
    ``ok`` is False (all other values ``None``) on ANY violation:

    - ``candidate`` is not a mapping (incl. ``None``);
    - ``pid`` is not a positive non-bool int;
    - ``started_at`` / ``exe_path`` / ``agent_family`` are not non-empty
      bounded strings;
    - ``native_file_path`` is not ``None`` / a bounded string.

    The agent_family is NOT validated here — it is passed through to
    ``Supervisor.attach_to_existing`` whose fixed family gate rejects unknown
    families (``unsupported_family``) before the live probe even runs.
    """
    if not isinstance(candidate, Mapping):
        return (False, None, None, None, None, None)
    pid = candidate.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return (False, None, None, None, None, None)
    for key, cap in (("started_at", _CANDIDATE_SHORT_MAX),
                     ("agent_family", _CANDIDATE_SHORT_MAX),
                     ("exe_path", _CANDIDATE_PATH_MAX)):
        value = candidate.get(key)
        if (not isinstance(value, str) or not value or len(value) > cap):
            return (False, None, None, None, None, None)
    native = candidate.get("native_file_path")
    if native is not None and (
            not isinstance(native, str) or len(native) > _CANDIDATE_PATH_MAX):
        return (False, None, None, None, None, None)
    return (True, int(pid), str(candidate["started_at"]),
            str(candidate["exe_path"]),
            native if isinstance(native, str) else None,
            str(candidate["agent_family"]))


class NonceStore:
    """Durable, fail-closed used-nonce marker store.

    A nonce is "used" iff a marker file whose name is the SHA-256 digest of the
    nonce exists in ``path``.  Availability failures in either direction fail
    *closed* (``used -> True``, ``mark -> False``) so a replay can never slip
    through because the store was unavailable.
    """

    def __init__(self, path: str | Path | None = None):
        if path is None:
            path = Path.home() / ".cache" / "agent-fleet" / "supervisor-used"
        self._dir = Path(path).expanduser()
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            self._dir = None  # fail-closed: used() returns True

    def _receipt_marker(self, command_id: str) -> Path:
        digest = hashlib.sha256(("receipt:" + str(command_id)).encode("utf-8")).hexdigest()
        return self._dir / f"{digest}.json"

    def receipt(self, command_id: str) -> dict | None:
        if self._dir is None or not isinstance(command_id, str) or not command_id:
            return None
        try:
            marker = self._receipt_marker(command_id)
            if not marker.exists():
                return None
            value = json.loads(marker.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else None
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return None

    def save_receipt(self, command_id: str, body: Mapping[str, Any]) -> bool:
        if self._dir is None or not isinstance(command_id, str) or not command_id:
            return False
        try:
            marker = self._receipt_marker(command_id)
            if marker.exists():
                return True
            tmp = marker.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(body), ensure_ascii=True, separators=(",", ":")),
                           encoding="utf-8")
            os.replace(tmp, marker)
            return True
        except OSError:
            return False

    def _marker(self, nonce: str) -> Path:
        digest = hashlib.sha256(str(nonce).encode("utf-8")).hexdigest()
        return self._dir / f"{digest}.used"

    def used(self, nonce: str) -> bool:
        """True if ``nonce`` was already marked (or the store is unusable)."""
        if not isinstance(nonce, str) or not nonce:
            return True
        if self._dir is None:
            return True
        try:
            return self._marker(nonce).exists()
        except OSError:
            return True  # cannot verify → treat as used

    def mark(self, nonce: str) -> bool:
        """Write a durable marker; False on ANY failure (caller must refuse)."""
        if not isinstance(nonce, str) or not nonce:
            return False
        if self._dir is None:
            return False
        try:
            marker = self._marker(nonce)
            marker.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(marker), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return True  # already marked = used
        except OSError:
            return False
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(b"")
                fh.flush()
                os.fsync(fh.fileno())
        except OSError:
            return False
        return True

    def prune(self, *, marker_max_age_s: float, receipt_max_age_s: float,
              now: float | None = None) -> int:
        """删除过期的 nonce 标记与回执，返回删除数量；失败一律跳过（尽力而为）。

        nonce 标记只需活过「签发时间 ± 时钟偏差」窗口：超出窗口的重放本身就会被
        ``clock_skew`` 拒绝，所以按 mtime 删除足够旧的标记不会放过重放。
        """
        if self._dir is None:
            return 0
        now = time.time() if now is None else float(now)
        removed = 0
        try:
            entries = list(os.scandir(self._dir))
        except OSError:
            return 0
        for entry in entries:
            name = entry.name
            if name.endswith(".used"):
                limit = marker_max_age_s
            elif name.endswith(".json") or name.endswith(".tmp"):
                limit = receipt_max_age_s
            else:
                continue
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                if now - entry.stat(follow_symlinks=False).st_mtime <= limit:
                    continue
                os.unlink(entry.path)
                removed += 1
            except OSError:
                continue
        return removed


class ControlClient:
    """Pulls + validates + dispatches + receipts every supervisor command."""

    def __init__(
        self,
        *,
        hub_url: str,
        machine_id: str,
        credential: str,
        hub_public_key: bytes,
        public_supervisor: Any,
        transport: Callable[[str, Any, Mapping[str, str]], tuple[int, Any]] | None = None,
        nonce_store: NonceStore | None = None,
        max_clock_skew_s: float = 300.0,
        terminate_grace_s: float = 5.0,
        bridge_factory: Callable[[dict], Any] | None = None,
        spool: Any | None = None,
        spool_root: str | os.PathLike | None = None,
        spool_key: bytes | None = None,
        uploader: Any | None = None,
        post_json: Callable[[dict], Any] | None = None,
        continuation=None,
        desktop=None,
        provider_accounts=None,
        execution_capacity=None,
        async_turns=False,
        native_history=None,
        native_input_enabled: bool = False,
        codex_app_server_input_enabled: bool = False,
        claude_stream_input_enabled: bool = False,
        pi_rpc_input_enabled: bool = False,
        agy_acp_input_enabled: bool = False,
    ):
        if not isinstance(machine_id, str) or not machine_id:
            raise ValueError("machine_id required")
        self._hub_url = str(hub_url or "")
        self._machine_id = machine_id
        self._credential = credential
        self._public_key = hub_public_key
        self._supervisor = public_supervisor
        self._transport = transport or self._http_transport
        self._outbound: Any | None = None  # lazy tools.transport.Transport
        self._nonces = nonce_store or NonceStore()
        self._skew = float(max_clock_skew_s or 300.0)
        self._terminate_grace_s = float(terminate_grace_s)
        # ---- adopt -> bridge wiring (Task 8) --------------------------------
        # ``bridge_factory`` builds a ``SessionBridge``-shaped object from a
        # bounded config; None means the probe has NO bridge capability, so an
        # adopt fails closed BEFORE any attach (``bridge_unavailable``).
        self._bridge_factory = bridge_factory
        #: session_id -> live bridge (one per adopted session)
        self._bridges: dict[str, Any] = {}
        # optional spool/uploader wiring surfaced into the bridge config for
        # the real ``SessionBridge``; absent values are simply not carried.
        self._spool = spool
        self._spool_root = Path(spool_root) if spool_root is not None else None
        self._spool_key = spool_key
        self._uploader = uploader
        self._post_json = post_json
        self.continuation = continuation
        self.desktop = desktop
        self.provider_accounts = provider_accounts
        self.native_history = native_history
        self.execution_capacity = execution_capacity
        self._turn_workers = (ThreadPoolExecutor(max_workers=execution_capacity.limit,
            thread_name_prefix='signed-turn') if async_turns and execution_capacity is not None else None)
        self._turn_futures = {}
        self._pending_stops = {}
        self._execution_schema_confirmed = False
        self.draining = False
        gates = (native_input_enabled, codex_app_server_input_enabled,
            claude_stream_input_enabled, pi_rpc_input_enabled, agy_acp_input_enabled)
        if any(type(gate) is not bool for gate in gates):
            raise ValueError('invalid_runtime_input_gate')
        self._native_input_enabled = native_input_enabled
        self._native_input_families = {'codex': codex_app_server_input_enabled,
            'claude': claude_stream_input_enabled, 'pi': pi_rpc_input_enabled,
            'agy': agy_acp_input_enabled}
        from tools.supervisor.runtime_input_control import NativeInputOutcomeStore
        nonce_root = getattr(self._nonces, '_dir', None)
        self._native_input_store = NativeInputOutcomeStore(
            Path(nonce_root) / 'runtime-input' if nonce_root is not None else None)
        self._native_uploaded: set[str] = set()
        self._native_receipts_uploaded: set[str] = set()
        self._native_proofs_uploaded: set[str] = set()
        self._runtime_owner_cursor = 0
        self._runtime_proof_cursor = 0
        self._runtime_outcome_cursor = 0
        self._adoption_recovery_after: str | None = "" if bridge_factory is not None else None
        # nonce/回执目录的周期清理（限频，首次 poll 即执行一次）
        self._last_prune = 0.0

    # ------------------------------------------------------------------ #
    # probe gate
    # ------------------------------------------------------------------ #

    def poll_once(self) -> dict[str, Any]:
        """One pull cycle; returns ``{"ok":True,"commands":n}`` / ``{"ok":False,...}``.

        Never raises on a transport/parse failure — a degraded result surface is
        what the caller logs/backs off on.
        """
        self._reap_turns()
        for cid, (sid, execution_id, deadline) in list(self._pending_stops.items()):
            if self._supervisor.execution_finished(sid, execution_id):
                self._receipt(cid, 'succeeded', 'terminated')
                del self._pending_stops[cid]
            elif time.monotonic() >= deadline:
                # Do not hang updater drain on an indeterminate crashed spawn.
                # Its armed capacity remains retained until absence is proven.
                self._receipt(cid, 'failed', 'execution_unknown')
                del self._pending_stops[cid]
        self._maybe_prune_nonces()
        self._replay_native_outcomes()
        try:
            self._publish_native_runtime()
        except Exception:  # noqa: BLE001,S110 - Publication never blocks command polling.
            pass
        if self.provider_accounts is not None:
            try:
                self.provider_accounts.tick(self._transport, self._headers())
            except Exception:
                # Account storage fails closed in its executor. A broken report
                # must not prevent unrelated terminate/pause commands polling.
                pass
        replay_results = getattr(self.continuation, 'replay_results', None)
        if callable(replay_results):
            replay_results()
        try:
            request = ({"adoption_recovery_after": self._adoption_recovery_after}
                       if self._adoption_recovery_after is not None else None)
            if self.execution_capacity is not None:
                from tools.supervisor.execution_capacity import CapacityError
                try:
                    snapshot = self.execution_capacity.snapshot()
                    accept_turns = snapshot['available'] > 0 and not snapshot['exclusive_busy']
                except CapacityError:
                    accept_turns = False
                request = {**(request or {}), 'execution': {'schema': 1,
                    'accept_turns': not self.draining and accept_turns}}
            observe = getattr(self.continuation, 'queue_observations', None)
            if callable(observe):
                from fleet_core.prompt_queue_node import validate_queue_observations
                try:
                    observations = validate_queue_observations(observe())
                    request = {**(request or {}), 'queue_observations': observations}
                except Exception:
                    pass  # Unavailable proof must not refresh Hub freshness.
            status, body = self._transport(
                "/api/supervisor/poll", request, self._headers())
        except Exception:
            return {"ok": False, "commands": 0, "error": "poll_transport_error"}
        if status != 200 or not isinstance(body, dict) or not body.get("ok"):
            detail = (body or {}).get("error", "poll_failed") \
                if isinstance(body, dict) else "poll_failed"
            return {"ok": False, "commands": 0, "error": str(detail)[:80]}

        commands = body.get("commands")
        self._execution_schema_confirmed = type(body.get('execution_schema')) is int and body['execution_schema'] == 1
        if not isinstance(commands, list):
            return {"ok": False, "commands": 0, "error": "malformed_commands"}
        handled = 0
        if self._adoption_recovery_after is not None:
            recovery = body.get("adoption_recovery")
            if isinstance(recovery, dict) and isinstance(recovery.get("commands"), list):
                bindings = recovery["commands"]
                for command in bindings:
                    if isinstance(command, dict):
                        self._handle_command(command)
                        handled += 1
                restored = all(isinstance(c, dict) and
                               (c.get("target") or {}).get("session_id") in self._bridges
                               for c in bindings)
                if restored:
                    self._adoption_recovery_after = recovery.get("next_cursor")
            elif "adoption_recovery" not in body:
                # Older Hub: retain compatibility until its next upgrade.
                self._adoption_recovery_after = None
        if self._native_input_enabled and any(isinstance(c, dict)
                and c.get('action') in ctrl.RUNTIME_INPUT_ACTIONS for c in commands):
            priority = {'terminate_session': 0, 'quarantine_session': 0,
                'interrupt_native_turn': 1, 'steer_native_turn': 3}
            commands = sorted(commands, key=lambda c: priority.get(c.get('action'), 2)
                              if isinstance(c, dict) else 2)
        for command in commands:
            if isinstance(command, dict):
                self._handle_command(command)
                handled += 1
        return {"ok": True, "commands": handled}

    def _reap_turns(self):
        for cid, future in list(self._turn_futures.items()):
            if future.done():
                try:
                    future.result()
                except Exception:
                    import logging
                    logging.getLogger(__name__).exception('Signed continuation dispatch failed')
                del self._turn_futures[cid]

    @property
    def active(self):
        return bool(self._turn_futures or self._pending_stops) or bool(getattr(self.continuation, 'active', False))

    def close(self):
        self.draining = True
        if self._turn_workers is not None:
            self._turn_workers.shutdown(wait=True)
        self._reap_turns()
        close = getattr(self.continuation, 'close', None)
        if callable(close):
            close()

    @property
    def adoption_recovery_complete(self) -> bool:
        return self._adoption_recovery_after is None

    def _maybe_prune_nonces(self) -> None:
        now = time.monotonic()
        if self._last_prune and now - self._last_prune < NONCE_PRUNE_INTERVAL_S:
            return
        self._last_prune = now
        # 标记至少保留 2×时钟偏差（重放可被接受的最长窗口）再加一天余量
        marker_age = max(2 * self._skew + 86400.0, NONCE_MARKER_MIN_AGE_S)
        try:
            self._nonces.prune(marker_max_age_s=marker_age,
                               receipt_max_age_s=RECEIPT_MAX_AGE_S)
        except Exception:
            pass  # 清理失败不影响拉取命令

    # ------------------------------------------------------------------
    # per-command gate + execution (+ bounded receipt)
    # ------------------------------------------------------------------

    def _handle_command(self, command: Mapping[str, Any]) -> None:
        cid = str(command.get("command_id") or "")[:160]
        if cid in self._turn_futures or cid in self._pending_stops:
            return
        previous = self._nonces.receipt(cid)
        if previous is not None:
            self._replay_native_command(cid)
            try:
                self._transport("/api/supervisor/receipts", previous, self._headers())
            except Exception:
                pass
            return
        if self._replay_native_command(cid, receipt=True):
            return
        if self._recover_native_mailbox(command, cid):
            return
        target = command.get("target")
        session_id = target.get("session_id") if isinstance(target, dict) else None
        attempt_id = target.get("attempt_id") if isinstance(target, dict) else None
        action = command.get("action")

        # 1. session existence pre-check (opaque; never trusts argv/env).
        # For ``adopt`` ALONE the pre-check is bypassed: the command targets an
        # ``adopt_*`` session that does not exist yet in the local supervisor
        # manifest — that is exactly the point of a pending adoption.  detach
        # and every other action still require a live session and a missing one
        # yields the bounded ``unknown_session`` receipt.
        state = None
        if action in {"adopt", "manage_provider_account", "read_native_history"}:
            if not (isinstance(session_id, str) and session_id):
                self._receipt(cid, "rejected", "scope_mismatch")
                return
        else:
            if isinstance(session_id, str) and session_id:
                try:
                    manifest = self._supervisor.get(session_id)
                    state = manifest.state
                except KeyError:
                    # A revokee-side control on a no-longer-bound adoption.
                    # The operator may have revoked this seat long ago and the
                    # probe already ``detach``ed it; answer that bounded code
                    # instead of the generic unknown (a truly-unknown session
                    # still yields ``unknown_session``).
                    code = "unknown_session"
                    try:
                        identity = self._supervisor.validate_attached_identity(
                            session_id)
                    except Exception:
                        identity = ""   # truly unknown — not an adoption
                    if identity == "adoption_revoked":
                        code = "adoption_revoked"
                    self._receipt(cid, "rejected", code)
                    return
            else:
                self._receipt(cid, "rejected", "scope_mismatch")
                return

            # 1b. attempt-scope gate (spec §13 session/attempt binding).  The
            # command's target.attempt_id MUST match the local manifest's
            # bound attempt: a crafted attempt on a session bound to another
            # attempt (or to None) is a bounded ``attempt_mismatch`` rejection,
            # and the session is NEVER touched.  A command with no attempt
            # matches only a manifest bound to None.
            manifest_attempt = getattr(manifest, "attempt_id", None)
            if manifest_attempt is None:
                if attempt_id is not None:
                    self._receipt(cid, "rejected", "attempt_mismatch")
                    return
            else:
                if attempt_id != manifest_attempt:
                    self._receipt(cid, "rejected", "attempt_mismatch")
                    return

        # 2. signature / scope / TTL / nonce gate (single authority).
        ok, code = ctrl.validate_command(
            command,
            public_key=self._public_key,
            expected_machine=self._machine_id,
            now=_now(),
            max_clock_skew_s=self._skew,
            nonce_used=self._nonces.used,
        )
        if not ok:
            if code == "nonce_replay" and previous is None:
                # The durable nonce may have been written immediately before
                # a process crash. Without a persisted receipt, the local
                # side effect is indeterminate; never relabel that state as
                # an ordinary rejection and never replay the command.
                if self._native_input_enabled and action in ctrl.RUNTIME_INPUT_ACTIONS:
                    self._native_unknown(command)
                else:
                    self._receipt(cid, "failed", "execution_unknown")
                return
            self._receipt(cid, "rejected", code)
            return

        capacity_lease = None
        if (self.execution_capacity is not None and action == 'append_user_turn'
                and session_id.startswith('runner_')):
            if self.draining or (self._turn_workers is not None and
                                 len(self._turn_futures) >= self.execution_capacity.limit):
                return
            from tools.supervisor.execution_capacity import CapacityError, CapacityKey
            try:
                capacity_lease = self.execution_capacity.try_acquire(
                    CapacityKey(self._machine_id, manifest.agent,
                        manifest.capability_manifest.get('provider_account_id')), cid,
                    admission_limit=self.execution_capacity.limit if self._execution_schema_confirmed else 1)
            except CapacityError as exc:
                import logging
                logging.getLogger(__name__).warning('Execution admission unavailable: %s', exc.code)
                return
            if capacity_lease is None:
                return  # Keep original outbox lease/TTL and unused nonce.
        if capacity_lease is not None and self._turn_workers is not None:
            try:
                self._turn_futures[cid] = self._turn_workers.submit(self._dispatch_turn,
                    command, cid, session_id, action, manifest, state, capacity_lease)
            except BaseException:
                capacity_lease.release()
                raise
            return
        self._dispatch_turn(command, cid, session_id, action,
                            manifest if state is not None else None, state, capacity_lease)

    def _dispatch_turn(self, command, cid, session_id, action, manifest, state, capacity_lease):
        handed_off = False
        try:
            handed_off = self._dispatch_validated(command, cid, session_id, action,
                                                  manifest if state is not None else None,
                                                  state, capacity_lease)
        finally:
            if capacity_lease is not None and not handed_off:
                capacity_lease.release()

    def _dispatch_validated(self, command, cid, session_id, action, manifest, state, capacity_lease):
        # 3. persist the used nonce before dispatch (fail-closed on store loss).
        nonce = command.get("nonce")
        if not self._nonces.mark(nonce):
            self._receipt(cid, "rejected", "nonce_replay")
            return

        if action == 'read_native_history':
            # Read-only history is independent of live process manifests and
            # cannot adopt, resume or mutate a native Agent session.
            status, reason = 'rejected', 'history_unavailable'
            if self.native_history is not None:
                try:
                    status, reason = self.native_history.execute(command, self._transport, self._headers())
                except Exception:
                    status, reason = 'failed', 'history_read_failed'
            self._receipt(cid, status, reason)
            return
        # Native payloads have their own guarded owner route. They must never
        # reach the continuation/profile fallback below.
        if action in ctrl.RUNTIME_INPUT_ACTIONS:
            if not self._native_input_enabled:
                self._receipt(cid, 'rejected', 'unsupported_action')
                return
            self._execute_native_input(command)
            return

        # 4. local conflict/state gate (a stale resume never resurrects a
        # quarantined/terminated session).
        is_desktop = bool(getattr(manifest, 'capability_manifest', {}).get('desktop_bridge')) if action not in {'adopt', 'manage_provider_account'} else False
        interactive_caps = (getattr(manifest, 'capability_manifest', {})
                            if action not in {'adopt', 'manage_provider_account'} else {})
        if interactive_caps.get('launch_origin') == 'agf':
            if action == 'answer_native_request':
                self._receipt(cid, 'rejected', 'unsupported_action')
                return
            if action in {'append_user_turn', 'configure_model'}:
                if state != 'terminated':
                    self._receipt(cid, 'rejected', 'session_busy')
                    return
                if interactive_caps.get('native_identity_state') != 'verified':
                    self._receipt(cid, 'rejected', 'native_session_unbound')
                    return
        if is_desktop and action != 'append_user_turn':
            self._receipt(cid, 'rejected', 'unsupported_action')
            return
        if action in {'append_user_turn', 'configure_model'} and state == 'running' and not is_desktop:
            self._receipt(cid, 'rejected', 'session_busy')
            return
        if action == 'answer_native_request' and state != 'running':
            self._receipt(cid, 'rejected', 'session_busy')
            return
        if (action in _SCOPE_BLOCKED and state in _SCOPE_BLOCKED[action]
                and not (action in {"append_user_turn", "configure_model"} and state == "terminated"
                         and getattr(manifest, "reason", None) == "completed")):
            self._receipt(cid, "rejected", "scope_mismatch")
            return

        # 5. execute through the fixed Supervisor methods.  ``adopt`` is the
        # only signature-carrier route: it materializes the bounded candidate
        # into an attach + (on success) ONE managed native bridge.  Phase 4/5
        # actions carry a bounded ``payload`` already verified by
        # ``validate_command``; they never write the live process stdin.
        if action == "manage_provider_account":
            if self.provider_accounts is None:
                status, reason = 'rejected', 'provider_accounts_unavailable'
            else:
                try:
                    status, reason = self.provider_accounts.execute(
                        command, self._transport, self._headers())
                except Exception:
                    status, reason = 'failed', 'provider_account_failed'
        elif action == "adopt":
            status, reason = self._execute_adopt(command, cid, session_id)
        elif action in _PAYLOAD_ACTIONS:
            status, reason = self._execute_payload(action, cid, session_id,
                command.get("payload"), require_queue=command.get("reason_code") == "queued_followup",
                capacity_lease=capacity_lease,
                start_deadline=(time.monotonic() + max(0, (ctrl._parse_ts(command.get('expires_at')) or 0) - _now())
                                if capacity_lease is not None else None))
        else:
            status, reason = self._execute(action, cid, session_id)
        if reason == 'control_pending' and capacity_lease is None and self.execution_capacity is not None:
            if len(self._pending_stops) < self.execution_capacity.limit:
                self._pending_stops[cid] = (session_id, self._supervisor.get(session_id).execution_id,
                                            time.monotonic() + 30)
                return False
            status, reason = 'failed', 'execution_unknown'
        self._receipt(cid, status, reason)
        return status == 'succeeded' and reason == 'appended'

    def _execute_adopt(self, command, cid: str, session_id: str):
        """Execute a signed ``adopt``: feed the candidate through the attach +
        native-bridge flow.  Returns ``(status, reason)``; reason is ALWAYS a
        fixed bounded token.

        Ordering matters (each step fails closed BEFORE the next):

        1. candidate validation — a malformed/missing ``candidate`` is rejected
           with ``invalid_candidate``; nothing is touched (no bridge, no
           supervisor mutation);
        2. bridge-capability gate — ``None`` factory means the probe has no
           bridge: ``bridge_unavailable`` BEFORE any attach (nothing to roll
           back);
        3. ``Supervisor.attach_to_existing`` — the re-read gate compares the
           wire identity against the LIVE process; any non-``adopted`` result
           is a bounded rejection (``pid_reused``/``exe_changed``/…) and the
           factory is never invoked;
        4. ON REAL ATTACH SUCCESS ONLY — construct + start + ingest the ONE
           managed native bridge; any construction exception rolls back the
           private entry with ``_safe_detach`` and yields ``capture_gap``.
        """
        candidate = command.get("candidate")
        ok, pid, started_at, exe_path, native_file_path, family = \
            _validate_candidate(candidate)
        if not ok:
            # envelope signed by the Hub but candidate missing/malformed —
            # reject BEFORE attach; nothing to clean up.
            return ("rejected", "invalid_candidate")
        if self._bridge_factory is None:
            # probe has no bridge capability: refuse before attach, so no
            # private entry is EVER created (nothing to roll back).
            return ("rejected", "bridge_unavailable")
        # 同一 session 的 adopt 可能被重复下发（Hub 丢回执后换 cid/nonce 重发，
        # 或 rejected 后再次 adopt）：attach_to_existing 对同 pid 幂等返回
        # ``adopted``，若不在此去重会再起一个 SessionBridge，旧的被字典覆盖后
        # 继续 tail/上传（重复事件 + 线程泄漏）。桥按 session_id 幂等。
        previously_bound = self._is_bound(session_id)
        rc = self._supervisor.attach_to_existing(
            pid, started_at, exe_path, native_file_path, family,
            session_id=session_id)
        if rc != "adopted":
            return ("rejected", rc)   # pid_reused / exe_changed / …
        existing = self._bridges.get(session_id)
        if existing is not None:
            if previously_bound:
                # 幂等重放：已绑定且桥在跑 → 复用，不新建、不回滚。
                return ("accepted", "adopted")
            # 旧绑定已不在 supervisor 中（残留桥）：先关掉再按新绑定重建。
            self._close_bridge(self._bridges.pop(session_id))
        # bridge construction — ONLY on a real attach success.
        bridge = None
        try:
            cfg = self._build_bridge_config(session_id, family,
                                            native_file_path)
            bridge = self._bridge_factory(cfg)
            bridge.start()
            if native_file_path:
                bridge.ingest_native(
                    native_file_path, checkpoint_path=cfg["checkpoint_path"])
            self._bridges[session_id] = bridge
        except Exception:
            # 已 start 的半成品桥必须关掉，否则其线程/句柄泄漏。
            if bridge is not None:
                self._close_bridge(bridge, flush=False)
            # rollback the just-attached private entry; never a signal, never
            # a raw exception/reason on the wire.
            release = getattr(self._supervisor, "release_adoption_binding", None)
            if previously_bound and callable(release):
                release(session_id)
            else:
                self._safe_detach(session_id)
            return ("rejected", "capture_gap")
        return ("accepted", "adopted")

    def _is_bound(self, session_id: str) -> bool:
        """session_id 当前是否已在 supervisor 中绑定（读失败按未绑定处理）。"""
        try:
            self._supervisor.get(session_id)
        except Exception:
            return False
        return True

    @staticmethod
    def _close_bridge(bridge, *, flush: bool = True) -> None:
        """flush（可选）+ close；任何异常都被吞掉，绝不影响控制面。"""
        if flush:
            try:
                bridge.flush()
            except Exception:
                pass
        try:
            bridge.close()
        except Exception:
            pass

    def _build_bridge_config(self, session_id: str, family: str,
                             native_file_path: str | None) -> dict:
        """Bounded adopt bridge config for the injected factory.

        Mirrors the brief "Adopt config": the client's own authenticated
        machine_id, an opaque stream id, the SUPERVISOR's opaque
        ``process_group_id`` (NEVER a raw pid/path), ``managed=True`` (attach
        succeeded), the adopt ``best_effort`` clamp, and — when configured — the
        existing spool/uploader wiring plus a checkpoint path underneath the
        spool root.
        """
        status = self._supervisor.status(session_id)
        if not isinstance(status, dict) or not status:
            raise RuntimeError("status unreadable")
        group_id = status.get("process_group_id") or ""
        if not isinstance(group_id, str):
            group_id = ""
        cfg: dict[str, Any] = {
            "session_id": session_id,
            "machine_id": self._machine_id,
            "stream_id": f"stream_{_bounded_hash(session_id)[:16]}",
            "agent_family": family,
            "process_group_id": group_id,
            "attempt_id": None,
            "managed": True,
            "best_effort": True,
            "native_file_path": native_file_path,
            "checkpoint_path": self._checkpoint_path(session_id),
        }
        if self._uploader is not None:
            cfg["uploader"] = self._uploader
        elif self._post_json is not None:
            cfg["post_json"] = self._post_json
        if self._spool is not None:
            cfg["spool"] = self._spool
        elif self._spool_root is not None:
            cfg["spool_root"] = str(self._spool_root)
            if self._spool_key is not None:
                cfg["spool_key"] = bytes(self._spool_key)
        return cfg

    def _checkpoint_path(self, session_id: str) -> str | None:
        """A bounded checkpoint path UNDER the configured spool root (if any)."""
        if self._spool_root is None:
            return None
        return str(self._spool_root / "checkpoints"
                   / f"native-{session_id[:64]}.json")

    def _safe_detach(self, session_id: str) -> None:
        """Rollback an adopt attach: drop the just-created private entry.

        Never signals; idempotent; no exception escapes.  Even if the
        supervisor is mid-flight (attach succeeded but the bridge could not be
        built), the entry is dropped so a failed adopt leaves NOTHING behind.
        """
        try:
            self._supervisor.detach(session_id)
        except Exception:
            pass

    @property
    def supervisor(self):
        """The bound public supervisor (read alias for tests / wiring)."""
        return self._supervisor

    def iter_bridges(self):
        """Yield the live adopted bridges (pump ticks iterate these)."""
        return list(self._bridges.values())

    def _execute_payload(self, action: str, cid: str, session_id: str,
                         payload: Any, *, require_queue=False, capacity_lease=None, start_deadline=None):
        """Execute a Phase 4/5 action from a bounded signed payload.

        Extra keys were already refused by ``validate_command``.  This path
        never writes the live process stdin and never copies credentials.
        """
        if action not in _PAYLOAD_ACTIONS:
            return "rejected", "unsupported_action"
        try:
            clean = ctrl.validated_control_payload(action, payload)
        except ValueError:
            return "rejected", "invalid_payload"
        try:
            if action == "append_user_turn":
                if self.desktop is not None and self._supervisor.get(session_id).capability_manifest.get('desktop_bridge'):
                    if require_queue:
                        return 'rejected', 'native_session_unbound'
                    return self.desktop.send(session_id, cid, clean['text'])
                if self.continuation is not None and session_id.startswith("runner_"):
                    options = {'capacity_lease': capacity_lease, 'start_deadline': start_deadline} if capacity_lease is not None else {}
                    if require_queue:
                        options['require_queue'] = True
                    result = self.continuation.send(session_id, clean["text"], command_id=cid, **options)
                else:
                    if require_queue:
                        return 'rejected', 'native_session_unbound'
                    if capacity_lease is not None:
                        return 'rejected', 'capture_unavailable'
                    result = self._supervisor.append_user_turn(session_id, clean["text"])
            elif action == 'configure_model':
                code, response = self._transport('/api/supervisor/model-configuration',
                    {'command_id': cid}, self._headers())
                if code != 200 or not isinstance(response, dict):
                    reason = response.get('error') if isinstance(response, dict) else None
                    return 'rejected', reason if isinstance(reason, str) and reason in _MODEL_FAILURES else 'model_configuration_unavailable'
                config = response.get('configuration')
                if (not isinstance(config, dict) or config.get('mode') != clean['mode']
                        or (clean['mode'] == 'catalog' and any(config.get(k) != clean[k]
                            for k in ('profile_id', 'digest')))):
                    return 'rejected', 'model_configuration_mismatch'
                result = self._supervisor.configure_model(session_id, config)
            elif action == 'answer_native_request':
                result = self._supervisor.answer_native_request(session_id,
                    clean['request_id'], clean['selected'])
            elif action == 'apply_local_profile':
                result = self._supervisor.apply_local_profile(
                    session_id, clean["profile_id"])
            else:
                return 'rejected', 'unsupported_action'
        except KeyError:
            return ("rejected", "unknown_session")
        except Exception:
            return ("failed", _UNEXPECTED)
        result = str(result or "")
        if result in _GUARD_REJECTED:
            return ("rejected", result)
        if result in ("unsupported_action", "resume_unverified",
                      "unknown_profile", "family_mismatch",
                      "invalid_payload", "session_busy", "native_session_unbound", "capture_unavailable",
                      "interaction_expired", "interaction_unavailable", 'command_expired'):
            return ("rejected", result)
        if action == 'configure_model':
            if result in {'model_configured', 'model_restored'}:
                return 'succeeded', result
            return 'rejected', result if result in _MODEL_FAILURES else 'model_configuration_unavailable'
        if action == 'answer_native_request':
            if result == 'answered':
                return 'succeeded', result
            if result == 'execution_unknown':
                return 'failed', result
            return 'rejected', result if result in {
                'interaction_expired', 'invalid_payload', 'interaction_unavailable'} else 'interaction_unavailable'
        if result == {"append_user_turn": "appended", "apply_local_profile": "applied"}[action]:
            return ("succeeded", result)
        if result in ("already_finished", "no_live_process"):
            return ("already_finished", result)
        return ("failed", result or _UNEXPECTED)

    def _upload_native_outcome(self, body):
        try:
            code, _ = self._transport('/api/supervisor/runtime-input/outcomes',
                body, self._headers())
            if code == 200:
                self._native_uploaded.add(body['command_id'])
        except Exception:  # noqa: BLE001,S110 - Retry only this durable upload.
            pass

    def _original_native_mailbox(self, cid):
        """Exact command-id lookup across retained original local owners only."""
        from tools.supervisor.runtime_input_control import RuntimeInputOwner
        found = None
        for owner in tuple(getattr(self._supervisor, '_runtime_input_owners', {}).values()):
            if type(owner) is not RuntimeInputOwner or owner.supervisor is not self._supervisor:
                continue
            original = owner.lookup_original(cid)
            if original is not None:
                if found is not None:
                    raise ValueError('runtime_input_command_conflict')
                found = original
        return found

    def _replay_native_command(self, cid, *, receipt=False):
        if (not self._native_input_enabled and (self._native_input_store.root is None
                or not self._native_input_store.root.exists())):
            return False
        try:
            body = self._native_input_store.lookup(cid,
                recover=lambda: self._original_native_mailbox(cid))
        except Exception:  # noqa: BLE001 - Corrupt dispatch state is unknown.
            # A damaged prior dispatch marker may conceal a possible write.
            # Never reinterpret that uncertainty as a fresh executable command.
            if receipt:
                self._receipt(cid, 'failed', 'native_input_unknown')
            return True
        if body is None:
            return False
        self._upload_native_outcome(body)
        if receipt:
            from tools.supervisor.runtime_input_control import legacy_receipt
            status, reason = legacy_receipt(body['outcome'])
            if self._receipt(cid, status, reason):
                self._native_receipts_uploaded.add(cid)
        return True

    def _replay_native_outcomes(self):
        if (not self._native_input_enabled and (self._native_input_store.root is None
                or not self._native_input_store.root.exists())):
            return
        try:
            values, cursor = self._native_input_store.scan_outcomes(recover=self._original_native_mailbox,
                limit=32, start=self._runtime_outcome_cursor)
            self._runtime_outcome_cursor = cursor
        except Exception:  # noqa: BLE001 - Unavailable storage grants no write.
            return
        from tools.supervisor.runtime_input_control import legacy_receipt
        for body in values:
            if body['command_id'] not in self._native_uploaded:
                self._upload_native_outcome(body)
            if body['command_id'] in self._native_receipts_uploaded:
                continue
            previous = self._nonces.receipt(body['command_id'])
            if previous is None:
                status, reason = legacy_receipt(body['outcome'])
                if self._receipt(body['command_id'], status, reason):
                    self._native_receipts_uploaded.add(body['command_id'])
            else:
                try:
                    status, _ = self._transport('/api/supervisor/receipts', previous, self._headers())
                    if status == 200:
                        self._native_receipts_uploaded.add(body['command_id'])
                except Exception:  # noqa: BLE001,S110 - Retry the original receipt.
                    pass

    def _runtime_owners_for_publication(self):
        from tools.supervisor.runtime_input_control import RuntimeInputOwner
        owners = []
        for owner in tuple(getattr(self._supervisor, '_runtime_input_owners', {}).values()):
            try:
                if (type(owner) is RuntimeInputOwner and owner.supervisor is self._supervisor
                        and type(owner.binding.session_id) is str):
                    owners.append((owner.binding.session_id, owner))
            except Exception:  # noqa: BLE001 - Malformed owner grants no publication authority.
                continue
        owners.sort(key=lambda row: row[0])
        if not owners:
            self._runtime_owner_cursor = 0
            return []
        start = self._runtime_owner_cursor % len(owners)
        selected = (owners[start:] + owners[:start])[:32]
        self._runtime_owner_cursor = (start + len(selected)) % len(owners)
        return [owner for _, owner in selected]

    def _publish_native_runtime(self):
        """Best-effort bounded publisher; every remote write uses machine auth.

        Existing immutable proof metadata is replayed even after the feature gate
        closes. New observations/proofs are created only while the original
        family gate and owner are both live. Errors never starve command polling.
        """
        can_create = (self._native_input_enabled
            and self._native_input_families.get('codex') is True)
        owners = self._runtime_owners_for_publication() if can_create else []
        observations = []
        if owners:
            for owner in owners[:32]:
                try:
                    observations.append(owner.runtime_observation())
                except Exception:  # noqa: BLE001 - Failed authority evidence is omitted.
                    continue
        if observations:
            try:
                self._transport('/api/supervisor/runtime-input/observations',
                    observations[:32], self._headers())
            except Exception:  # noqa: BLE001 - Publication failure does not block polling.
                pass

        if can_create and owners:
            remaining = 32
            for owner in owners:
                if remaining <= 0:
                    break
                try:
                    values = owner.completion_proofs(limit=1)
                    for value in values:
                        self._native_input_store.save_proof(value['command_id'], value)
                        remaining -= 1
                        if remaining <= 0:
                            break
                except Exception:  # noqa: BLE001 - Original proof remains locally owned.
                    continue

        try:
            proofs, cursor = self._native_input_store.scan_proofs(limit=32,
                start=self._runtime_proof_cursor)
            self._runtime_proof_cursor = cursor
        except Exception:  # noqa: BLE001 - Bad/unavailable proof storage is fail-closed.
            proofs = []
        for evidence in proofs:
            try:
                if evidence['proof_digest'] in self._native_proofs_uploaded:
                    continue
                original = self._native_input_store.lookup(evidence['command_id'])
                if original is None:
                    continue
                body = {'command_id': evidence['command_id'],
                    'outcome': original['outcome'], 'evidence': evidence}
                code, _ = self._transport('/api/supervisor/runtime-input/outcomes', body,
                    self._headers())
                if code == 200:
                    self._native_proofs_uploaded.add(evidence['proof_digest'])
            except Exception:  # noqa: BLE001 - Re-send only this exact immutable proof.
                continue

    def _recover_native_mailbox(self, command, cid):
        if not self._native_input_enabled:
            return False
        target = command.get('target')
        if not isinstance(target, dict):
            return False
        from tools.supervisor.runtime_input_control import (
            RuntimeInputOwner,
            legacy_receipt,
        )
        owner = getattr(self._supervisor, '_runtime_input_owners', {}).get(target.get('session_id'))
        if type(owner) is not RuntimeInputOwner or owner.supervisor is not self._supervisor:
            return False
        try:
            original = owner.lookup_original(cid)
            if original is None:
                return False
            body = self._native_input_store.remember_original(cid,
                original['action'], original['outcome'])
        except Exception:  # noqa: BLE001 - A possible original write remains unknown.
            self._receipt(cid, 'failed', 'native_input_unknown')
            return True
        self._upload_native_outcome(body)
        status, reason = legacy_receipt(body['outcome'])
        if self._receipt(cid, status, reason):
            self._native_receipts_uploaded.add(cid)
        return True

    def _native_unknown(self, command):
        from tools.supervisor.runtime_input_control import outcome
        try:
            payload = ctrl.validated_control_payload(command['action'], command.get('payload'))
            self._native_input_store.begin(command)
            result = outcome(command['action'], payload['request_id'], 'unknown', 'native_input_unknown')
            self._finish_native_input(command, result)
        except Exception:  # noqa: BLE001 - Never replay a consumed native nonce.
            self._receipt(command['command_id'], 'failed', 'native_input_unknown')

    def _finish_native_input(self, command, result):
        from tools.supervisor.runtime_input_control import legacy_receipt
        try:
            body = self._native_input_store.finish(command, result)
        except Exception:  # noqa: BLE001 - Possible native write remains unknown.
            # A possible native write can never become rejected on log failure.
            self._receipt(command['command_id'], 'failed', 'native_input_unknown')
            return
        self._upload_native_outcome(body)
        status, reason = legacy_receipt(body['outcome'])
        if self._receipt(command['command_id'], status, reason):
            self._native_receipts_uploaded.add(command['command_id'])

    def _execute_native_input(self, command):
        from tools.supervisor.runtime_input_control import RuntimeInputOwner, outcome
        cid, action, payload = command['command_id'], command['action'], command['payload']
        try:
            if not self._native_input_store.begin(command):
                self._replay_native_command(cid, receipt=True)
                return
        except Exception:  # noqa: BLE001 - Cannot disprove an earlier dispatch.
            self._receipt(cid, 'failed', 'native_input_unknown')
            return
        result = outcome(action, payload['request_id'], 'rejected', 'source_unavailable')
        try:
            owner = getattr(self._supervisor, '_runtime_input_owners', {}).get(
                command['target']['session_id'])
            if type(owner) is RuntimeInputOwner and owner.supervisor is self._supervisor:
                result = owner.execute(command, public_key=self._public_key,
                    transport=self._transport, headers=self._headers(),
                    family_enabled=self._native_input_families)
        except Exception:  # noqa: BLE001 - Owner failure may follow native write.
            result = outcome(action, payload['request_id'], 'unknown', 'native_input_unknown')
        self._finish_native_input(command, result)

    def _execute(self, action: str, cid: str, session_id: str):
        if action not in _LOCAL_ACTIONS:
            return "rejected", "unsupported_action"
        if action == "detach":
            # Close the managed tail BEFORE dropping governance: push the
            # remaining bounded events out, then stop reading + uploading
            # permanently (``flush`` then ``close``; both contained so a
            # failing tail can never abort the detach or signal the process).
            first = self._bridges.pop(session_id, None)
            if first is not None:
                self._close_bridge(first)
            try:
                self._supervisor.detach(session_id)
            except KeyError:  # UnknownSessionError - lost mid-flight
                return ("rejected", "unknown_session")
            except Exception:
                return ("failed", _UNEXPECTED)
            return ("succeeded", "detached")

        handler = _ACTION_HANDLERS.get(action)
        if handler is None:
            return "rejected", "unsupported_action"
        try:
            if action == "terminate_session":
                # Bounded, offline-safe grace for an operator terminate.
                result = self._supervisor.terminate_session(
                    session_id, grace_s=self._terminate_grace_s)
            elif action == "cancel_attempt":
                result = self._supervisor.cancel_attempt(session_id)
            else:
                result = handler(self._supervisor, session_id)
        except KeyError:  # UnknownSessionError - lost mid-flight
            return ("rejected", "unknown_session")
        except Exception:
            return ("failed", _UNEXPECTED)

        result = str(result or "")
        if result in _GUARD_REJECTED:
            # an adopted session's identity/adoption guard refused BEFORE any
            # signal — a bounded ``rejected`` receipt, never a signal attempt.
            return ("rejected", result)
        if result in _EXECUTION_OK:
            return ("succeeded", result)
        if result in ("already_finished", "no_live_process"):
            return ("already_finished", result)
        if result in _TERMINAL_STATES:
            return ("succeeded", result)
        return ("failed", result or _UNEXPECTED)

    def _receipt(self, cid: str, status: str, reason: str) -> bool:
        # Bounded in every dimension: keys exactly, reason capped.
        body = {
            "command_id": str(cid)[:160],
            "machine_id": self._machine_id,
            "status": str(status)[:32],
            "reason": str(reason)[:120],
            "received_at": _rfc3339(),
        }
        self._nonces.save_receipt(cid, body)
        try:
            code, _ = self._transport("/api/supervisor/receipts", body, self._headers())
            return code == 200
        except Exception:
            return False

    def _headers(self) -> dict[str, str]:
        return {
            "X-Supervisor-Credential": f"{self._machine_id}:{self._credential}",
            "Content-Type": "application/json",
            **client_headers(ROLE),
        }

    # ------------------------------------------------------------------
    # default HTTP transport (replaced in tests)
    # ------------------------------------------------------------------

    def _http_transport(self, path: str, body: Any, headers: dict[str, str]):
        url = (self._hub_url.rstrip("/") + "/" + path.lstrip("/"))
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            url, data=data, headers=headers, method="POST")
        # Proxy-aware outbound (2026-09-15): direct first; a Cloudflare edge
        # block (403 "error code: 101x") or transport failure falls back to
        # the system proxy.  Fresh opener per attempt — a KeepAlive loop that
        # reused the global urlopen pool surfaced ``poll_transport_error``
        # after a TLS handshake timeout, while a new ``--once`` process still
        # got 200 (128a52c lesson, now inside tools/transport.Transport).
        if self._outbound is None:
            from tools.transport import Transport
            self._outbound = Transport(timeout=_HTTP_TIMEOUT_S,
                                       attempts=_HTTP_ATTEMPTS,
                                       retry_sleep_s=_HTTP_RETRY_SLEEP_S)
        status, payload = self._outbound.post_json(
            req.full_url, body, dict(req.headers), timeout=_HTTP_TIMEOUT_S)
        return status, payload


def _now() -> float:
    return time.time()


__all__ = ["ControlClient", "NonceStore"]
