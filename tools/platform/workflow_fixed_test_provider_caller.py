"""Record-only Node caller for one retained fixed-test provider lifecycle.

The original caller supplies already retained objects and performs all external
operations itself. This object records their order and exact identity only. It
does not resolve admission, read source, inspect a descriptor, run a process,
close a controller, publish an artifact, or write NodeJournal. In particular,
``execute_once`` records a returned capture; it is not an execution API.

``fence_held`` is the caller's report after checking its original execution
fence. True does not establish a journal fence or physical authority. A false
or untyped report, absent object, changed identity or failed boundary permanently
returns unknown occupancy. Even a completed contract retains occupancy and
does not authorize release, physical-stop/provider-zero lineage or settlement.
"""
from __future__ import annotations

from dataclasses import dataclass

from fleet_core.workflow.dag_fixed_test_contract import (
    DagFixedTestContractError,
    _artifact,
)
from fleet_core.workflow.dag_fixed_test_provider_authority_binding import (
    DagFixedTestProviderAuthorityBinding,
    DagFixedTestProviderAuthorityBindingError,
)
from fleet_core.workflow.dag_fixed_test_provider_lifecycle import (
    DagFixedTestProviderLifecycle,
    DagFixedTestProviderLifecycleOutcome,
)
from tools.platform.workflow_fixed_test_closure import (
    FixedTestClosurePublicationError,
    TerminalClosurePublication,
)

_RETAINED_FIELDS = (
    "command", "authority", "admission", "qualification", "pin", "source_receipt",
    "controller_handle", "materialization_handle", "execution_fence",
)


@dataclass(frozen=True, slots=True)
class RetainedFixedTestCallerObjects:
    """Original caller-owned values; construction grants no authority.

    The caller must obtain these exact live objects from the existing owners.
    They remain opaque here, so a wire DTO or fixture can only demonstrate the
    contract and can never qualify a Node or enable a provider.
    """

    command: object
    authority: object
    admission: object
    qualification: object
    pin: object
    source_receipt: object
    controller_handle: object
    materialization_handle: object
    execution_fence: object


class RetainedFixedTestProviderCaller:
    """Fail closed around caller-completed operations without invoking them.

    A fresh binding is created for this caller and cannot be injected from an
    independently advanced lifecycle. The retained bundle and each of its
    objects must remain the original objects through assembly. Public methods
    intentionally expose no executable, argv, path or callback parameter.
    """

    def __init__(self, retained: RetainedFixedTestCallerObjects) -> None:
        self._retained = retained
        self._objects = (
            tuple(getattr(retained, name) for name in _RETAINED_FIELDS)
            if type(retained) is RetainedFixedTestCallerObjects else None
        )
        self._original_lifecycle = DagFixedTestProviderLifecycle()
        self._binding = DagFixedTestProviderAuthorityBinding(self._original_lifecycle)
        self._original_binding = self._binding
        self._failure: DagFixedTestProviderLifecycleOutcome | None = None
        self._closure: object | None = None
        self._publication: TerminalClosurePublication | None = None
        self._publication_values: tuple | None = None

    @property
    def phase(self) -> str:
        return "unknown" if self._failure is not None else self._binding.phase

    @property
    def outcome(self) -> DagFixedTestProviderLifecycleOutcome:
        return self._failure if self._failure is not None else self._binding.outcome

    def mark_unknown(self, code: str) -> DagFixedTestProviderLifecycleOutcome:
        """Record an external failure without recovery, retry or release."""
        if self._failure is None:
            if type(code) is not str or not code or len(code) > 96:
                code = "provider_caller_unknown"
            # The wrapper can observe a late failure after local assembly;
            # it still cannot return a second completion or release anything.
            self._failure = DagFixedTestProviderLifecycleOutcome("unknown", True, None, code)
        return self._failure

    def _check(self, retained: RetainedFixedTestCallerObjects, fence_held: bool) -> bool:
        if self._failure is not None:
            return False
        if (self._binding is not self._original_binding
                or self._binding._lifecycle is not self._original_lifecycle):
            self.mark_unknown("provider_caller_lifecycle_binding_identity_conflict")
            return False
        if self._binding.phase in {"unknown", "completed"}:
            self.mark_unknown(self._binding.outcome.error_code or "provider_caller_terminal_duplicate")
            return False
        if type(retained) is not RetainedFixedTestCallerObjects or self._objects is None:
            self.mark_unknown("provider_caller_retained_unavailable")
            return False
        if retained is not self._retained:
            self.mark_unknown("provider_caller_retained_identity_conflict")
            return False
        for name, original in zip(_RETAINED_FIELDS, self._objects):
            current = getattr(retained, name)
            if original is None or current is None:
                self.mark_unknown(f"provider_caller_{name}_unavailable")
                return False
            if current is not original:
                self.mark_unknown(f"provider_caller_{name}_identity_conflict")
                return False
        if fence_held is not True:
            self.mark_unknown("provider_caller_execution_fence_lost")
            return False
        return True

    def _record(self, operation: str, *, retained: RetainedFixedTestCallerObjects,
                fence_held: bool, **kwargs) -> DagFixedTestProviderLifecycleOutcome:
        if not self._check(retained, fence_held):
            return self.outcome
        try:
            getattr(self._binding, operation)(authority=retained.authority, **kwargs)
        except DagFixedTestProviderAuthorityBindingError as exc:
            return self.mark_unknown(exc.code)
        return self.outcome

    def prepare(self, *, retained: RetainedFixedTestCallerObjects,
                fence_held: bool) -> DagFixedTestProviderLifecycleOutcome:
        # Check first so missing or malformed bundles never require attribute
        # access while constructing the operation's keyword arguments.
        if not self._check(retained, fence_held):
            return self.outcome
        return self._record("prepare", retained=retained, fence_held=fence_held,
                            admission=retained.admission)

    def verify_admission(self, *, retained: RetainedFixedTestCallerObjects,
                         fence_held: bool) -> DagFixedTestProviderLifecycleOutcome:
        if not self._check(retained, fence_held):
            return self.outcome
        return self._record("verify_admission", retained=retained, fence_held=fence_held,
                            admission=retained.admission)

    def open_materialization(self, *, retained: RetainedFixedTestCallerObjects,
                             fence_held: bool) -> DagFixedTestProviderLifecycleOutcome:
        if not self._check(retained, fence_held):
            return self.outcome
        return self._record("open_materialization", retained=retained, fence_held=fence_held,
                            source_receipt=retained.source_receipt,
                            materialization_handle=retained.materialization_handle)

    def record_materialized(self, *, retained: RetainedFixedTestCallerObjects,
                            fence_held: bool, entries: tuple[str, ...]
                            ) -> DagFixedTestProviderLifecycleOutcome:
        if not self._check(retained, fence_held):
            return self.outcome
        return self._record("record_materialized", retained=retained, fence_held=fence_held,
                            source_receipt=retained.source_receipt,
                            materialization_handle=retained.materialization_handle, entries=entries)

    def close_materialization(self, *, retained: RetainedFixedTestCallerObjects,
                              fence_held: bool) -> DagFixedTestProviderLifecycleOutcome:
        if not self._check(retained, fence_held):
            return self.outcome
        return self._record("close_materialization", retained=retained, fence_held=fence_held,
                            source_receipt=retained.source_receipt,
                            materialization_handle=retained.materialization_handle)

    def seal_reobserve(self, *, retained: RetainedFixedTestCallerObjects,
                       fence_held: bool, observation: object
                       ) -> DagFixedTestProviderLifecycleOutcome:
        if not self._check(retained, fence_held):
            return self.outcome
        return self._record("seal_reobserve", retained=retained, fence_held=fence_held,
                            source_receipt=retained.source_receipt,
                            materialization_handle=retained.materialization_handle,
                            observation=observation)

    def execute_once(self, *, retained: RetainedFixedTestCallerObjects,
                     fence_held: bool, result: object) -> DagFixedTestProviderLifecycleOutcome:
        """Record one returned capture; never invoke a runner or command."""
        return self._record("execute_once", retained=retained, fence_held=fence_held, result=result)

    def validate_captured(self, *, retained: RetainedFixedTestCallerObjects,
                          fence_held: bool, result: object) -> DagFixedTestProviderLifecycleOutcome:
        return self._record("validate_captured", retained=retained, fence_held=fence_held, result=result)

    def close(self, *, retained: RetainedFixedTestCallerObjects,
              fence_held: bool) -> DagFixedTestProviderLifecycleOutcome:
        if not self._check(retained, fence_held):
            return self.outcome
        return self._record("close", retained=retained, fence_held=fence_held,
                            materialization_handle=retained.materialization_handle)

    def issue_closure(self, *, retained: RetainedFixedTestCallerObjects,
                      fence_held: bool, closure: object) -> DagFixedTestProviderLifecycleOutcome:
        outcome = self._record("issue_closure", retained=retained, fence_held=fence_held,
                               closure=closure)
        if outcome.state == "running":
            self._closure = closure
        return outcome

    @staticmethod
    def _publication_snapshot(publication: TerminalClosurePublication) -> tuple:
        publication.__post_init__()
        artifact = publication.artifact
        if artifact is not None:
            _artifact(artifact)
        return (
            publication.state, publication.occupancy_retained, publication.closure_digest,
            artifact, None if artifact is None else (
                artifact.artifact_id, artifact.sha256, artifact.size,
            ), publication.error_code,
        )

    def publish(self, *, retained: RetainedFixedTestCallerObjects, fence_held: bool,
                closure: object, publication: TerminalClosurePublication
                ) -> DagFixedTestProviderLifecycleOutcome:
        if not self._check(retained, fence_held):
            return self.outcome
        if closure is not self._closure:
            return self.mark_unknown("provider_caller_closure_identity_conflict")
        if type(publication) is not TerminalClosurePublication:
            return self.mark_unknown("provider_caller_publication_unavailable")
        try:
            snapshot = self._publication_snapshot(publication)
        except (FixedTestClosurePublicationError, DagFixedTestContractError,
                AttributeError, TypeError, ValueError):
            return self.mark_unknown("provider_caller_publication_invalid")
        outcome = self._record("publish", retained=retained, fence_held=fence_held,
                               publication=publication)
        if outcome.state == "running":
            self._publication = publication
            self._publication_values = snapshot
        return outcome

    def assemble(self, *, retained: RetainedFixedTestCallerObjects, fence_held: bool,
                 result: object, closure: object, publication: TerminalClosurePublication
                 ) -> DagFixedTestProviderLifecycleOutcome:
        if not self._check(retained, fence_held):
            return self.outcome
        if closure is not self._closure:
            return self.mark_unknown("provider_caller_closure_identity_conflict")
        if publication is not self._publication or publication is None:
            return self.mark_unknown("provider_caller_publication_identity_conflict")
        # Metadata is descriptive; its equality does not replace the exact
        # publication/artifact identities retained at the publish boundary.
        try:
            current = self._publication_snapshot(publication)
        except (FixedTestClosurePublicationError, DagFixedTestContractError,
                AttributeError, TypeError, ValueError):
            return self.mark_unknown("provider_caller_publication_invalid")
        original = self._publication_values
        if original is None or current != original or current[3] is not original[3]:
            return self.mark_unknown("provider_caller_publication_changed")
        return self._record("assemble", retained=retained, fence_held=fence_held, result=result)


__all__ = ["RetainedFixedTestCallerObjects", "RetainedFixedTestProviderCaller"]
