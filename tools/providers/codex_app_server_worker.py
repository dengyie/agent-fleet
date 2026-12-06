"""Explicit, default-off owner host for already-proven Codex attachments.

The caller supplies the original claimed SessionInputLane and exact binding.
This object runs in the Supervisor owner process; only its native app-server
transport is a subprocess. Never pass these owner-bound objects to a worker
process or restore them by finding a PID or reattaching another process stdin.
This module creates neither a writer key nor a replacement runtime. Trusted
startup configuration owns the transport argv; no Hub route, network listener,
account/login probe or production launcher is registered here.
"""
from __future__ import annotations

from fleet_core.runtime_input import RuntimeInputError
from tools.providers.runtime_input_mailbox import RuntimeInputMailbox


class CodexAppServerWorker:
    def __init__(self, adapter, *, registry, lane, binding, mailbox_root, enabled=False):
        if (type(enabled) is not bool or adapter.registry is not registry or adapter.lane is not lane
                or adapter.binding != binding):
            raise RuntimeInputError('invalid_runtime_binding')
        self.adapter, self.registry, self.lane, self.binding = adapter, registry, lane, binding
        self.mailbox_root, self.enabled = mailbox_root, enabled
        self.mailbox = None
        # An explicitly registered same-process controller may add a permit
        # guard to the original dispatch point. It never replaces this owner.
        self._input_controller = None

    def start(self):
        if not self.enabled:
            raise RuntimeInputError('unsupported_version', 409)
        if self.mailbox is not None:
            raise RuntimeInputError('writer_busy', 409)
        reason = self.lane.check(self.binding)
        if reason:
            raise RuntimeInputError(reason, 409)
        try:
            self.adapter.transport.start()
            reason = self.adapter._eligibility(self.binding)
            if reason:
                raise RuntimeInputError(reason, 409)
            self.mailbox = RuntimeInputMailbox.begin(self.mailbox_root, self.binding, enabled=True)
        except Exception:
            self.adapter.transport.close()
            raise

    def run_once(self):
        if not self.enabled or self.mailbox is None:
            raise RuntimeInputError('unsupported_version', 409)
        self.adapter.poll_events()
        dispatch = self.adapter.begin_dispatch
        if self._input_controller is not None:
            from tools.supervisor.runtime_input_control import RuntimeInputOwner
            if (type(self._input_controller) is not RuntimeInputOwner
                    or self._input_controller.worker is not self):
                raise RuntimeInputError('source_unavailable', 409)
            dispatch = self._input_controller.begin_dispatch
        processed = self.mailbox.process_pending(self.registry, self.lane, dispatch)
        self.adapter.poll_events()
        return processed

    def run(self, stop):
        """Consume the same mailbox until its trusted owner requests shutdown."""
        self.start()
        try:
            while not stop.is_set():
                self.run_once()
                stop.wait(.01)
        finally:
            self.close()

    def close(self):
        # Process exit/transport close is not native family completion proof.
        # The original writer deliberately remains held on uncertainty.
        self.adapter.transport.close()
