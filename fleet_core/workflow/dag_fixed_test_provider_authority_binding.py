"""Pure binding contract for a retained fixed-test provider caller.

The real Node caller owns the receive reader, controller handle and filesystem
operations.  This module records the required identity and ordering around
those operations without performing any I/O.  In particular, a source receipt
is kept as the exact object supplied by the original admission, and the
materialization handle must be closed before the provider lifecycle may seal
and re-observe its retained domain.

This contract does not prove that a callback really read a receipt, closed a
descriptor, sealed a Linux domain, or stopped a process.  Those facts remain
the responsibility of the concrete authority owner and its independent
evidence contracts.
"""
from __future__ import annotations

from typing import Literal

from fleet_core.workflow.dag_fixed_test_provider_lifecycle import (
    DagFixedTestProviderLifecycle,
    DagFixedTestProviderLifecycleError,
    DagFixedTestProviderLifecycleOutcome,
)


class DagFixedTestProviderAuthorityBindingError(RuntimeError):
    """A source/handle identity or provider lifecycle boundary failed."""

    def __init__(self, code: str, *, uncertain: bool = False) -> None:
        if type(code) is not str or not code or len(code) > 96:
            code = "provider_authority_binding_invalid"
        self.code = code
        self.uncertain = type(uncertain) is bool and uncertain
        super().__init__(code)


AuthorityBindingPhase = Literal[
    "created",
    "prepared",
    "admission_verified",
    "materialization_open",
    "materialized",
    "materialization_closed",
    "sealed_reobserved",
    "executed",
    "stopped",
    "captured_validated",
    "closed",
    "closure_issued",
    "published",
    "completed",
    "unknown",
]


class DagFixedTestProviderAuthorityBinding:
    """Bind source receipt and retained materialization to one lifecycle.

    ``source_receipt`` and ``materialization_handle`` are opaque live values.
    The caller must obtain the receipt from the original receive authority and
    the handle from the retained controller; this class deliberately cannot
    construct either value from a wire DTO or a path.  The caller invokes the
    external source reader and handle close itself, then records the completed
    operation through this object before advancing the lifecycle.
    """

    def __init__(self, lifecycle: DagFixedTestProviderLifecycle) -> None:
        if type(lifecycle) is not DagFixedTestProviderLifecycle:
            raise DagFixedTestProviderAuthorityBindingError(
                "provider_authority_binding_lifecycle_invalid",
            )
        self._lifecycle = lifecycle
        self._phase: AuthorityBindingPhase = "created"
        self._authority: object | None = None
        self._admission: object | None = None
        self._source_receipt: object | None = None
        self._materialization_handle: object | None = None
        self._materialized_entries: tuple[str, ...] | None = None

    @property
    def phase(self) -> AuthorityBindingPhase:
        return self._phase

    @property
    def outcome(self) -> DagFixedTestProviderLifecycleOutcome:
        return self._lifecycle.outcome

    @property
    def materialized_entries(self) -> tuple[str, ...] | None:
        return self._materialized_entries

    def prepare(self, *, authority: object, admission: object) -> None:
        self._require_phase("created", "prepare")
        self._require_present(authority, "provider_authority_binding_authority_unavailable")
        self._require_present(admission, "provider_authority_binding_admission_unavailable")
        self._call_lifecycle(self._lifecycle.prepare, authority=authority, admission=admission)
        self._authority, self._admission = authority, admission
        self._phase = "prepared"

    def verify_admission(self, *, authority: object, admission: object) -> None:
        self._require_phase("prepared", "verify_admission")
        self._require_authority(authority)
        self._require_admission(admission)
        self._call_lifecycle(self._lifecycle.verify_admission, authority=authority, admission=admission)
        self._phase = "admission_verified"

    def open_materialization(self, *, authority: object, source_receipt: object,
                             materialization_handle: object) -> None:
        self._require_phase("admission_verified", "open_materialization")
        self._require_authority(authority)
        self._require_present(source_receipt, "provider_authority_binding_source_receipt_unavailable")
        self._require_present(materialization_handle, "provider_authority_binding_materialization_unavailable")
        self._call_lifecycle(
            self._lifecycle.open_materialize,
            authority=authority,
            materialization=materialization_handle,
        )
        self._source_receipt = source_receipt
        self._materialization_handle = materialization_handle
        self._phase = "materialization_open"

    def record_materialized(self, *, authority: object, source_receipt: object,
                            materialization_handle: object,
                            entries: tuple[str, ...]) -> None:
        self._require_phase("materialization_open", "record_materialized")
        self._require_authority(authority)
        self._require_source_receipt(source_receipt)
        self._require_materialization(materialization_handle)
        if (type(entries) is not tuple or not entries
                or any(type(entry) is not str or not entry or len(entry) > 512 for entry in entries)
                or tuple(sorted(set(entries))) != entries):
            raise DagFixedTestProviderAuthorityBindingError(
                "provider_authority_binding_source_entries_invalid",
            )
        self._materialized_entries = entries
        self._phase = "materialized"

    def close_materialization(self, *, authority: object, source_receipt: object,
                              materialization_handle: object) -> None:
        self._require_phase("materialized", "close_materialization")
        self._require_authority(authority)
        self._require_source_receipt(source_receipt)
        self._require_materialization(materialization_handle)
        self._phase = "materialization_closed"

    def seal_reobserve(self, *, authority: object, source_receipt: object,
                       materialization_handle: object, observation: object) -> None:
        self._require_phase("materialization_closed", "seal_reobserve")
        self._require_authority(authority)
        self._require_source_receipt(source_receipt)
        self._require_materialization(materialization_handle)
        self._require_present(observation, "provider_authority_binding_observation_unavailable")
        self._call_lifecycle(
            self._lifecycle.seal_reobserve,
            authority=authority,
            materialization=materialization_handle,
            observation=observation,
        )
        self._phase = "sealed_reobserved"

    def execute_once(self, *, authority: object, result: object) -> None:
        self._require_phase("sealed_reobserved", "execute_once")
        self._require_authority(authority)
        self._call_lifecycle(self._lifecycle.execute_once, authority=authority, result=result)
        self._phase = "executed"

    def validate_captured(self, *, authority: object, result: object) -> None:
        self._require_phase("executed", "validate_captured")
        self._require_authority(authority)
        self._call_lifecycle(self._lifecycle.validate_captured, authority=authority, result=result)
        self._phase = "captured_validated"

    def confirm_stopped(self, *, authority: object, result: object) -> None:
        self._require_phase("executed", "confirm_stopped")
        self._require_authority(authority)
        self._call_lifecycle(self._lifecycle.confirm_stopped, authority=authority, result=result)
        self._phase = "stopped"

    def close_stopped(self, *, authority: object, materialization_handle: object) -> None:
        self._require_phase("stopped", "close_stopped")
        self._require_authority(authority)
        self._require_materialization(materialization_handle)
        self._call_lifecycle(self._lifecycle.close_stopped, authority=authority,
                             materialization=materialization_handle)
        self._phase = "closed"

    def close(self, *, authority: object, materialization_handle: object) -> None:
        self._require_phase("captured_validated", "close")
        self._require_authority(authority)
        self._require_materialization(materialization_handle)
        self._call_lifecycle(self._lifecycle.close, authority=authority, materialization=materialization_handle)
        self._phase = "closed"

    def issue_closure(self, *, authority: object, closure: object) -> None:
        self._require_phase("closed", "issue_closure")
        self._require_authority(authority)
        self._call_lifecycle(self._lifecycle.issue_closure, authority=authority, closure=closure)
        self._phase = "unknown" if self._lifecycle.phase == "unknown" else "closure_issued"

    def publish(self, *, authority: object, publication: object) -> DagFixedTestProviderLifecycleOutcome:
        self._require_phase("closure_issued", "publish")
        self._require_authority(authority)
        self._call_lifecycle(self._lifecycle.publish, authority=authority, publication=publication)
        self._phase = "unknown" if self._lifecycle.phase == "unknown" else "published"
        return self._lifecycle.outcome

    def assemble(self, *, authority: object, result: object) -> object:
        self._require_phase("published", "assemble")
        self._require_authority(authority)
        value = self._call_lifecycle(self._lifecycle.assemble, authority=authority, result=result)
        self._phase = "completed"
        return value

    def mark_unknown(self, code: str) -> DagFixedTestProviderLifecycleOutcome:
        outcome = self._call_lifecycle(self._lifecycle.mark_unknown, code=code)
        self._phase = "unknown"
        return outcome

    def _require_phase(self, expected: AuthorityBindingPhase, operation: str) -> None:
        if self._phase in {"completed", "unknown"}:
            raise DagFixedTestProviderAuthorityBindingError(
                f"provider_authority_binding_{operation}_duplicate",
            )
        if self._phase != expected:
            raise DagFixedTestProviderAuthorityBindingError(
                f"provider_authority_binding_{operation}_requires_{expected}",
            )

    def _require_authority(self, authority: object) -> None:
        if authority is not self._authority:
            raise DagFixedTestProviderAuthorityBindingError(
                "provider_authority_binding_authority_identity_conflict", uncertain=True,
            )

    def _require_admission(self, admission: object) -> None:
        if admission is not self._admission:
            raise DagFixedTestProviderAuthorityBindingError(
                "provider_authority_binding_admission_identity_conflict", uncertain=True,
            )

    def _require_source_receipt(self, source_receipt: object) -> None:
        if source_receipt is not self._source_receipt:
            raise DagFixedTestProviderAuthorityBindingError(
                "provider_authority_binding_source_receipt_identity_conflict", uncertain=True,
            )

    def _require_materialization(self, materialization_handle: object) -> None:
        if materialization_handle is not self._materialization_handle:
            raise DagFixedTestProviderAuthorityBindingError(
                "provider_authority_binding_materialization_identity_conflict", uncertain=True,
            )

    @staticmethod
    def _require_present(value: object, code: str) -> None:
        if value is None:
            raise DagFixedTestProviderAuthorityBindingError(code)

    @staticmethod
    def _call_lifecycle(method, **kwargs):
        try:
            return method(**kwargs)
        except DagFixedTestProviderLifecycleError as exc:
            raise DagFixedTestProviderAuthorityBindingError(exc.code, uncertain=exc.uncertain) from exc


__all__ = [
    "AuthorityBindingPhase",
    "DagFixedTestProviderAuthorityBinding",
    "DagFixedTestProviderAuthorityBindingError",
]
