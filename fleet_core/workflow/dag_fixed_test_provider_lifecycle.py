"""Pure lifecycle contract for a retained schema-2 fixed-test provider.

This module describes the ordering a real Node provider must satisfy after it
has acquired the original admission and retained physical authority.  It is a
small in-memory state machine rather than a provider implementation: it does
not open artifacts, inspect Linux, start a process, write NodeJournal, publish
to ArtifactStore, or settle usage.

Every authority-bearing value is checked by object identity.  A copied
admission, materialization handle, closure, or publication cannot advance the
same lifecycle.  If closure or publication becomes uncertain, the lifecycle
enters an unknown terminal state with occupancy retained and cannot assemble a
terminal result.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


class DagFixedTestProviderLifecycleError(RuntimeError):
    """A lifecycle ordering, identity, or uncertainty contract violation."""

    def __init__(self, code: str, *, uncertain: bool = False) -> None:
        if type(code) is not str or not code or len(code) > 96:
            code = "dag_fixed_test_provider_lifecycle_invalid"
        self.code = code
        self.uncertain = type(uncertain) is bool and uncertain
        super().__init__(code)


LifecyclePhase = Literal[
    "created",
    "prepared",
    "admission_verified",
    "materialized",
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


@dataclass(frozen=True, slots=True)
class DagFixedTestProviderLifecycleOutcome:
    """Observable state without a release or settlement authorization."""

    state: Literal["running", "completed", "unknown"]
    occupancy_retained: Literal[True]
    result: object | None = None
    error_code: str | None = None

    def __post_init__(self) -> None:
        if self.state not in {"running", "completed", "unknown"}:
            raise DagFixedTestProviderLifecycleError("provider_lifecycle_outcome_invalid")
        if self.occupancy_retained is not True:
            raise DagFixedTestProviderLifecycleError("provider_lifecycle_occupancy_invalid")
        if self.state == "running" and (self.result is not None or self.error_code is not None):
            raise DagFixedTestProviderLifecycleError("provider_lifecycle_outcome_invalid")
        if self.state == "completed" and (self.result is None or self.error_code is not None):
            raise DagFixedTestProviderLifecycleError("provider_lifecycle_outcome_invalid")
        if self.state == "unknown" and self.result is not None:
            raise DagFixedTestProviderLifecycleError("provider_lifecycle_outcome_invalid")
        if self.error_code is not None and (
                type(self.error_code) is not str or not self.error_code or len(self.error_code) > 96):
            raise DagFixedTestProviderLifecycleError("provider_lifecycle_outcome_invalid")


_EXPECTED: dict[str, tuple[LifecyclePhase, LifecyclePhase]] = {
    "verify_admission": ("prepared", "admission_verified"),
    "open_materialize": ("admission_verified", "materialized"),
    "seal_reobserve": ("materialized", "sealed_reobserved"),
    "execute_once": ("sealed_reobserved", "executed"),
    "validate_captured": ("executed", "captured_validated"),
    "confirm_stopped": ("executed", "stopped"),
    "close": ("captured_validated", "closed"),
    "issue_closure": ("closed", "closure_issued"),
    "publish": ("closure_issued", "published"),
    "assemble": ("published", "completed"),
}


class DagFixedTestProviderLifecycle:
    """Enforce one retained-authority provider lifecycle in memory.

    The caller performs each external operation and calls the corresponding
    method only after that operation has returned.  ``prepare`` captures the
    original authority and admission objects; subsequent methods require the
    exact same objects.  This prevents value-equal wire DTOs from becoming a
    substitute for retained authority.
    """

    def __init__(self) -> None:
        self._phase: LifecyclePhase = "created"
        self._authority: object | None = None
        self._admission: object | None = None
        self._materialization: object | None = None
        self._result: object | None = None
        self._closure: object | None = None
        self._publication: object | None = None
        self._terminal_result: object | None = None
        self._error_code: str | None = None

    @property
    def phase(self) -> LifecyclePhase:
        return self._phase

    @property
    def outcome(self) -> DagFixedTestProviderLifecycleOutcome:
        if self._phase == "completed":
            return DagFixedTestProviderLifecycleOutcome(
                "completed", True, self._terminal_result, None,
            )
        if self._phase == "unknown":
            return DagFixedTestProviderLifecycleOutcome(
                "unknown", True, None, self._error_code,
            )
        return DagFixedTestProviderLifecycleOutcome("running", True)

    def prepare(self, *, authority: object, admission: object) -> None:
        """Capture the original retained authority and admission exactly once."""
        if self._phase != "created":
            self._raise_duplicate("prepare")
        if authority is None or admission is None:
            raise DagFixedTestProviderLifecycleError("provider_lifecycle_authority_unavailable")
        self._authority = authority
        self._admission = admission
        self._phase = "prepared"

    def verify_admission(self, *, authority: object, admission: object) -> None:
        self._advance("verify_admission")
        self._require_authority(authority)
        self._require_admission(admission)
        self._phase = "admission_verified"

    def open_materialize(self, *, authority: object, materialization: object) -> None:
        self._advance("open_materialize")
        self._require_authority(authority)
        if materialization is None:
            raise DagFixedTestProviderLifecycleError("provider_lifecycle_materialization_unavailable")
        self._materialization = materialization
        self._phase = "materialized"

    def seal_reobserve(self, *, authority: object, materialization: object,
                       observation: object) -> None:
        self._advance("seal_reobserve")
        self._require_authority(authority)
        self._require_materialization(materialization)
        if observation is None:
            raise DagFixedTestProviderLifecycleError("provider_lifecycle_observation_unavailable")
        self._phase = "sealed_reobserved"

    def execute_once(self, *, authority: object, result: object) -> None:
        self._advance("execute_once")
        self._require_authority(authority)
        if result is None:
            raise DagFixedTestProviderLifecycleError("provider_lifecycle_result_unavailable")
        self._result = result
        self._phase = "executed"

    def validate_captured(self, *, authority: object, result: object) -> None:
        self._advance("validate_captured")
        self._require_authority(authority)
        self._require_result(result)
        self._phase = "captured_validated"

    def confirm_stopped(self, *, authority: object, result: object) -> None:
        """Record the original controller's separately confirmed stop proof."""
        self._advance("confirm_stopped")
        self._require_authority(authority)
        self._require_result(result)
        if result is None:
            raise DagFixedTestProviderLifecycleError("provider_lifecycle_stopped_result_unavailable")
        self._phase = "stopped"

    def close(self, *, authority: object, materialization: object) -> None:
        self._advance("close")
        self._require_authority(authority)
        self._require_materialization(materialization)
        self._phase = "closed"

    def close_stopped(self, *, authority: object, materialization: object) -> None:
        """Close the stopped path without claiming a captured test report."""
        self._advance_from("stopped", "close_stopped")
        self._require_authority(authority)
        self._require_materialization(materialization)
        self._phase = "closed"

    def issue_closure(self, *, authority: object, closure: object) -> None:
        self._advance("issue_closure")
        self._require_authority(authority)
        if closure is None:
            self.mark_unknown("provider_lifecycle_closure_unavailable")
            return
        self._closure = closure
        self._phase = "closure_issued"

    def publish(self, *, authority: object, publication: object) -> None:
        self._advance("publish")
        self._require_authority(authority)
        state = getattr(publication, "state", None)
        retained = getattr(publication, "occupancy_retained", None)
        if retained is not True:
            self.mark_unknown("provider_lifecycle_occupancy_unavailable")
            return
        if state == "unknown":
            self.mark_unknown(getattr(publication, "error_code", None)
                              or "provider_lifecycle_publication_unknown")
            return
        if state != "published" or publication is None:
            self.mark_unknown("provider_lifecycle_publication_invalid")
            return
        self._publication = publication
        self._phase = "published"

    def assemble(self, *, authority: object, result: object) -> object:
        self._advance("assemble")
        self._require_authority(authority)
        self._require_result(result)
        if result is None:
            raise DagFixedTestProviderLifecycleError("provider_lifecycle_result_unavailable")
        self._terminal_result = result
        self._phase = "completed"
        return result

    def mark_unknown(self, code: str) -> DagFixedTestProviderLifecycleOutcome:
        """Retain occupancy after an uncertain closure/publication boundary."""
        if self._phase in {"completed", "unknown"}:
            if self._phase == "unknown":
                return self.outcome
            raise DagFixedTestProviderLifecycleError("provider_lifecycle_terminal_duplicate")
        if type(code) is not str or not code or len(code) > 96:
            code = "provider_lifecycle_uncertain"
        self._error_code = code
        self._phase = "unknown"
        return self.outcome

    def _advance(self, operation: str) -> None:
        expected = _EXPECTED[operation]
        if self._phase in {"completed", "unknown"}:
            self._raise_duplicate(operation)
        if self._phase != expected[0]:
            raise DagFixedTestProviderLifecycleError(
                f"provider_lifecycle_phase_{operation}_requires_{expected[0]}",
            )

    def _advance_from(self, expected: LifecyclePhase, operation: str) -> None:
        if self._phase in {"completed", "unknown"}:
            self._raise_duplicate(operation)
        if self._phase != expected:
            raise DagFixedTestProviderLifecycleError(
                f"provider_lifecycle_phase_{operation}_requires_{expected}",
            )

    def _require_authority(self, authority: object) -> None:
        if authority is not self._authority:
            raise DagFixedTestProviderLifecycleError(
                "provider_lifecycle_authority_identity_conflict", uncertain=True,
            )

    def _require_admission(self, admission: object) -> None:
        if admission is not self._admission:
            raise DagFixedTestProviderLifecycleError(
                "provider_lifecycle_admission_identity_conflict", uncertain=True,
            )

    def _require_materialization(self, materialization: object) -> None:
        if materialization is not self._materialization:
            raise DagFixedTestProviderLifecycleError(
                "provider_lifecycle_materialization_identity_conflict", uncertain=True,
            )

    def _require_result(self, result: object) -> None:
        if result is not self._result:
            raise DagFixedTestProviderLifecycleError(
                "provider_lifecycle_result_identity_conflict", uncertain=True,
            )

    @staticmethod
    def _raise_duplicate(operation: str) -> None:
        raise DagFixedTestProviderLifecycleError(
            f"provider_lifecycle_{operation}_duplicate",
        )


__all__ = [
    "DagFixedTestProviderLifecycle",
    "DagFixedTestProviderLifecycleError",
    "DagFixedTestProviderLifecycleOutcome",
    "LifecyclePhase",
]
