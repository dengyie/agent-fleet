"""Pure schema-2 fixed-test usage observation.

This module intentionally stops before the original workflow writer.  It turns a
fully typed terminal proof plus independently observed provider facts into an
immutable *observation* only.  It does not update budget rows, emit a usage
event, release a hold, or authorize execution.  The original same-connection
projector must still authenticate the command receipt, resource closure and
all historical graph facts before it can settle a child.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestTerminalProof
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import digest_value, validate_reference

_MAX_SAFE_INTEGER = 9007199254740991


@dataclass(frozen=True, slots=True)
class DagFixedTestUsageEvidence:
    """Caller-supplied facts needed for a zero-usage observation.

    The booleans are claims that a future original-authority reader must bind to
    durable command/report/stop evidence.  Keeping them in a pure DTO makes it
    impossible to mistake this helper for that reader.
    """

    proof: DagFixedTestTerminalProof
    command_state: Literal["succeeded"]
    authenticated_receipt: bool
    report_complete: bool
    resource_closed: bool
    provider_usage_events: int | None
    provider_pending_reservations: int | None
    provider_tokens: int | None
    provider_requests: int | None

    def __post_init__(self) -> None:
        if type(self.proof) is not DagFixedTestTerminalProof:
            raise WorkflowValidationError("invalid_fixed_test_usage_evidence")
        try:
            DagFixedTestTerminalProof.__post_init__(self.proof)
        except (AttributeError, TypeError, ValueError) as exc:
            raise WorkflowValidationError("invalid_fixed_test_usage_evidence") from exc
        if self.proof.terminal_reason != "completed" or self.command_state != "succeeded":
            raise WorkflowValidationError("fixed_test_terminal_not_completed")
        if any(type(value) is not bool or not value for value in (
                self.authenticated_receipt, self.report_complete, self.resource_closed)):
            raise WorkflowValidationError("fixed_test_terminal_proof_incomplete")
        for value in (self.provider_usage_events, self.provider_pending_reservations,
                      self.provider_tokens, self.provider_requests):
            if value is None:
                raise WorkflowValidationError("fixed_test_provider_usage_unknown")
            if type(value) is not int or not 0 <= value <= _MAX_SAFE_INTEGER:
                raise WorkflowValidationError("invalid_fixed_test_provider_usage")
            if value != 0:
                raise WorkflowValidationError("fixed_test_provider_usage_nonzero")


@dataclass(frozen=True, slots=True)
class DagFixedTestZeroUsageObservation:
    """A pure, non-authoritative zero-usage observation."""

    proof_digest: str
    command_id: str
    context_digest: str
    tokens: Literal[0] = 0
    requests: Literal[0] = 0
    execution_authorized: Literal[False] = False

    def __post_init__(self) -> None:
        for value in (self.proof_digest, self.context_digest):
            try:
                digest_value(value)
            except WorkflowValidationError as exc:
                raise WorkflowValidationError("invalid_fixed_test_usage_observation") from exc
        try:
            validate_reference(self.command_id)
        except WorkflowValidationError as exc:
            raise WorkflowValidationError("invalid_fixed_test_usage_observation") from exc
        if (type(self.tokens) is not int or self.tokens != 0
                or type(self.requests) is not int or self.requests != 0
                or type(self.execution_authorized) is not bool
                or self.execution_authorized is not False):
            raise WorkflowValidationError("invalid_fixed_test_usage_observation")


def observe_fixed_test_zero_usage(
    evidence: DagFixedTestUsageEvidence,
) -> DagFixedTestZeroUsageObservation:
    """Validate closed facts without performing settlement or persistence."""

    if type(evidence) is not DagFixedTestUsageEvidence:
        raise WorkflowValidationError("invalid_fixed_test_usage_evidence")
    try:
        DagFixedTestUsageEvidence.__post_init__(evidence)
    except WorkflowValidationError:
        raise
    except (AttributeError, TypeError, ValueError) as exc:
        raise WorkflowValidationError("invalid_fixed_test_usage_evidence") from exc
    return DagFixedTestZeroUsageObservation(
        evidence.proof.proof_digest,
        evidence.proof.command_id,
        evidence.proof.context_digest,
    )


__all__ = [
    "DagFixedTestUsageEvidence",
    "DagFixedTestZeroUsageObservation",
    "observe_fixed_test_zero_usage",
]
