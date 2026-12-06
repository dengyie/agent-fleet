"""Caller-owned physical-stop/provider-zero lineage observation.

This module is deliberately a boundary object, not a settlement projector.  A
caller that still owns the retained controller and provider ledger may issue
two immutable facts and bind them to the authenticated receipt, terminal proof
and closure.  The observer performs no SQL, process inspection, usage
calculation or release.  Its positive fields mean that the two supplied facts
were structurally and identity checked; authority and settlement remain false
until the original Workflow writer consumes a future authenticated source.
"""
from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from fleet_core.workflow.contract_types import CatalogRef
from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestAuthorityIssuedClosure,
    DagFixedTestClosureError,
    RetainedFixedTestClosureAuthority,
    validate_authority_issued_closure,
)
from fleet_core.workflow.dag_fixed_test_closure_codec import (
    parse_dag_fixed_test_authority_issued_closure_bytes,
)
from fleet_core.workflow.dag_fixed_test_contract import (
    DagAdmittedTestContext,
    DagFixedTestTerminalProof,
)
from fleet_core.workflow.dag_fixed_test_codec import (
    DagFixedTestRequest,
    DagFixedTestResult,
    encode_dag_fixed_test_result,
)
from fleet_core.workflow.dag_fixed_test_receipt import (
    DagFixedTestJournalReceipt,
    dag_fixed_test_result_digest,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json, validate_reference
from hub.infrastructure.workflow_fixed_test_closure import (
    FixedTestClosurePersistenceObservation,
)


_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MAX_BYTES = 16 * 1024
_ARCHITECTURE = CatalogRef("dag-fixed-test-no-provider", 1)


class FixedTestSettlementLineageError(WorkflowValidationError):
    """Malformed, missing, conflicting or replayed lineage."""


def _fail(code: str) -> None:
    raise FixedTestSettlementLineageError(code)


def _reference(value: object, code: str) -> str:
    if type(value) is not str:
        _fail(code)
    try:
        return validate_reference(value)
    except (WorkflowValidationError, TypeError, ValueError) as exc:
        raise FixedTestSettlementLineageError(code) from exc


def _digest(value: object, code: str) -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        _fail(code)
    return value


def _bounded(payload: object, code: str) -> bytes:
    try:
        raw = canonical_json(payload)
    except (WorkflowValidationError, TypeError, ValueError) as exc:
        raise FixedTestSettlementLineageError(code) from exc
    if not 1 <= len(raw) <= _MAX_BYTES:
        _fail(code)
    return raw


def _catalog(value: object) -> CatalogRef:
    if (type(value) is not CatalogRef or type(value.id) is not str
            or type(value.revision) is not int or value != _ARCHITECTURE):
        _fail("lineage_architecture_conflict")
    return value


@dataclass(frozen=True, slots=True)
class FixedTestPhysicalStopLineage:
    """One caller-issued process-domain closure fact.

    The hashes are opaque evidence issued by the retained controller.  They
    are intentionally not interpreted here and cannot be produced from a
    process exit, lease expiry or NodeJournal state.
    """

    schema_version: Literal[1]
    lineage_type: Literal["dag-fixed-test-physical-stop-lineage"]
    command_id: str
    command_digest: str
    context_digest: str
    execution_result_digest: str
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    qualification_digest: str
    closure_digest: str
    source_receipt_digest: str
    controller_closure_digest: str
    controller_scope_id: str
    stop_observation_digest: str

    def __post_init__(self) -> None:
        if (type(self.schema_version) is not int or self.schema_version != 1
                or type(self.lineage_type) is not str
                or self.lineage_type != "dag-fixed-test-physical-stop-lineage"):
            _fail("lineage_physical_stop_shape_invalid")
        _reference(self.command_id, "lineage_physical_stop_reference_invalid")
        for value in (
            self.command_digest, self.context_digest, self.execution_result_digest,
            self.physical_resource_key, self.qualification_digest, self.closure_digest,
            self.source_receipt_digest, self.controller_closure_digest,
            self.stop_observation_digest,
        ):
            _digest(value, "lineage_physical_stop_digest_invalid")
        for value in (self.node_id, self.node_boot_id, self.controller_scope_id):
            _reference(value, "lineage_physical_stop_identifier_invalid")
        _bounded(self.payload(), "lineage_physical_stop_shape_invalid")

    def payload(self) -> dict[str, object]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}

    @property
    def canonical_bytes(self) -> bytes:
        self.__post_init__()
        return _bounded(self.payload(), "lineage_physical_stop_shape_invalid")

    @property
    def lineage_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()


@dataclass(frozen=True, slots=True)
class FixedTestProviderZeroLineage:
    """One caller-issued provider ledger zero fact, without ledger access."""

    schema_version: Literal[1]
    lineage_type: Literal["dag-fixed-test-provider-zero-lineage"]
    command_id: str
    command_digest: str
    context_digest: str
    execution_result_digest: str
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    qualification_digest: str
    closure_digest: str
    source_receipt_digest: str
    provider_ledger_id: str
    usage_record_digest: str
    usage_snapshot_digest: str
    provider_architecture_revision: CatalogRef
    provider_tokens: Literal[0]
    provider_requests: Literal[0]

    def __post_init__(self) -> None:
        if (type(self.schema_version) is not int or self.schema_version != 1
                or type(self.lineage_type) is not str
                or self.lineage_type != "dag-fixed-test-provider-zero-lineage"):
            _fail("lineage_provider_zero_shape_invalid")
        _reference(self.command_id, "lineage_provider_zero_reference_invalid")
        for value in (
            self.command_digest, self.context_digest, self.execution_result_digest,
            self.physical_resource_key, self.qualification_digest, self.closure_digest,
            self.source_receipt_digest, self.usage_record_digest, self.usage_snapshot_digest,
        ):
            _digest(value, "lineage_provider_zero_digest_invalid")
        for value in (self.node_id, self.node_boot_id, self.provider_ledger_id):
            _reference(value, "lineage_provider_zero_identifier_invalid")
        _catalog(self.provider_architecture_revision)
        if (type(self.provider_tokens) is not int or self.provider_tokens != 0
                or type(self.provider_requests) is not int or self.provider_requests != 0):
            _fail("lineage_provider_zero_usage_conflict")
        _bounded(self.payload(), "lineage_provider_zero_shape_invalid")

    def payload(self) -> dict[str, object]:
        payload = {name: getattr(self, name) for name in self.__dataclass_fields__}
        payload["provider_architecture_revision"] = {
            "id": self.provider_architecture_revision.id,
            "revision": self.provider_architecture_revision.revision,
        }
        return payload

    @property
    def canonical_bytes(self) -> bytes:
        self.__post_init__()
        return _bounded(self.payload(), "lineage_provider_zero_shape_invalid")

    @property
    def lineage_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()


@runtime_checkable
class RetainedFixedTestSettlementLineageAuthority(Protocol):
    """Caller-owned source for both facts; no default authority is supplied."""

    def issue_physical_stop_lineage(
        self, *, proof: DagFixedTestTerminalProof,
        closure: DagFixedTestAuthorityIssuedClosure,
        source_receipt_digest: str,
    ) -> FixedTestPhysicalStopLineage | None: ...

    def issue_provider_zero_lineage(
        self, *, proof: DagFixedTestTerminalProof,
        closure: DagFixedTestAuthorityIssuedClosure,
        source_receipt_digest: str,
    ) -> FixedTestProviderZeroLineage | None: ...

    def assert_owns_physical_stop_lineage(
        self, *, proof: DagFixedTestTerminalProof,
        closure: DagFixedTestAuthorityIssuedClosure,
        lineage: FixedTestPhysicalStopLineage,
        source_receipt_digest: str,
    ) -> None: ...

    def assert_owns_provider_zero_lineage(
        self, *, proof: DagFixedTestTerminalProof,
        closure: DagFixedTestAuthorityIssuedClosure,
        lineage: FixedTestProviderZeroLineage,
        source_receipt_digest: str,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class FixedTestSettlementLineageInput:
    """Caller-read facts, with a full result for both distinct digest domains.

    ``journal_receipt.result_digest`` hashes the outer command/state/result
    envelope. ``terminal_proof.execution_result_digest`` hashes the inner
    result without its proof. They are intentionally not interchangeable.
    The original reader remains responsible for authentication; construction
    and digest equality alone grant no authority.
    """
    owner_id: str
    workspace_id: str
    workflow_id: str
    step_key: str
    generation: int
    context: DagAdmittedTestContext
    journal_receipt: DagFixedTestJournalReceipt
    terminal_proof: DagFixedTestTerminalProof
    closure: DagFixedTestAuthorityIssuedClosure
    closure_persistence: FixedTestClosurePersistenceObservation
    closure_authority: RetainedFixedTestClosureAuthority
    terminal_result: DagFixedTestResult

    def __post_init__(self) -> None:
        for value in (self.owner_id, self.workspace_id, self.workflow_id, self.step_key):
            _reference(value, "lineage_scope_invalid")
        if type(self.generation) is not int or isinstance(self.generation, bool) or self.generation < 1:
            _fail("lineage_scope_invalid")
        if type(self.context) is not DagAdmittedTestContext:
            _fail("lineage_context_invalid")
        if type(self.journal_receipt) is not DagFixedTestJournalReceipt:
            _fail("lineage_receipt_invalid")
        if type(self.terminal_proof) is not DagFixedTestTerminalProof:
            _fail("lineage_proof_invalid")
        if type(self.closure) is not DagFixedTestAuthorityIssuedClosure:
            _fail("lineage_closure_invalid")
        if type(self.closure_persistence) is not FixedTestClosurePersistenceObservation:
            _fail("lineage_closure_persistence_unavailable")
        if not isinstance(self.closure_authority, RetainedFixedTestClosureAuthority):
            _fail("lineage_authority_unavailable")
        if type(self.terminal_result) is not DagFixedTestResult:
            _fail("lineage_result_invalid")


@dataclass(frozen=True, slots=True)
class FixedTestSettlementLineageObservation:
    command_id: str
    physical_stop_lineage: FixedTestPhysicalStopLineage
    provider_zero_lineage: FixedTestProviderZeroLineage
    lineage_digest: str
    physical_stop_lineage_verified: Literal[True]
    provider_zero_lineage_verified: Literal[True]
    physical_stop_authority: Literal[False]
    provider_zero_authority: Literal[False]
    settlement_authorized: Literal[False]
    occupancy_retained: Literal[True]
    blockers: tuple[str, ...]

    def __post_init__(self) -> None:
        _reference(self.command_id, "lineage_observation_invalid")
        if (type(self.physical_stop_lineage) is not FixedTestPhysicalStopLineage
                or type(self.provider_zero_lineage) is not FixedTestProviderZeroLineage):
            _fail("lineage_observation_invalid")
        if (self.command_id != self.physical_stop_lineage.command_id
                or self.command_id != self.provider_zero_lineage.command_id):
            _fail("lineage_observation_invalid")
        expected = hashlib.sha256(
            self.physical_stop_lineage.canonical_bytes
            + self.provider_zero_lineage.canonical_bytes
        ).hexdigest()
        if self.lineage_digest != expected:
            _fail("lineage_observation_invalid")
        if (self.physical_stop_lineage_verified is not True
                or self.provider_zero_lineage_verified is not True
                or self.physical_stop_authority is not False
                or self.provider_zero_authority is not False
                or self.settlement_authorized is not False
                or self.occupancy_retained is not True
                or type(self.blockers) is not tuple or not self.blockers):
            _fail("lineage_observation_invalid")


def _validate_input(value: FixedTestSettlementLineageInput) -> None:
    try:
        value.__post_init__()
        context, receipt, proof, closure = (
            value.context, value.journal_receipt, value.terminal_proof, value.closure,
        )
        context.__post_init__()
        receipt.__post_init__()
        proof.__post_init__()
        closure.__post_init__()
        validate_authority_issued_closure(closure, proof, value.closure_authority)
    except FixedTestSettlementLineageError:
        raise
    except Exception as exc:  # noqa: BLE001 - immutable boundary normalizes malformed DTOs
        raise FixedTestSettlementLineageError("lineage_input_invalid") from exc
    persistence = value.closure_persistence
    try:
        persistence.__post_init__()
        persistence.snapshot.__post_init__()
    except Exception as exc:  # noqa: BLE001 - persisted source observation fails closed
        raise FixedTestSettlementLineageError("lineage_closure_persistence_invalid") from exc
    if (value.generation != context.generation
            or value.workflow_id != context.workflow_id
            or value.step_key != context.step_key
            or value.owner_id != context.owner_id
            or value.workspace_id != context.workspace_id):
        _fail("lineage_scope_conflict")
    if (receipt.command_id, proof.command_id, closure.closure.command_id) != (
            proof.command_id, proof.command_id, proof.command_id):
        _fail("lineage_command_conflict")
    if receipt.journal_state != "succeeded" or proof.terminal_reason != "completed":
        _fail("lineage_terminal_state_unavailable")
    persisted_issued = None
    try:
        persisted_issued = parse_dag_fixed_test_authority_issued_closure_bytes(
            persistence.snapshot.closure_bytes,
        )
    except (DagFixedTestClosureError, TypeError, ValueError, AttributeError):
        pass
    if persisted_issued is not None:
        persisted_closure_bytes_ok = (
            persisted_issued.canonical_bytes == persistence.snapshot.closure_bytes
            and persisted_issued.canonical_bytes == closure.canonical_bytes
            and persisted_issued.issuer_provenance == closure.issuer_provenance
            and persistence.snapshot.closure_digest == closure.closure_digest
        )
    else:
        # AF-3 retains a schema-2 issued value.  Accepting its inner schema-1
        # closure here would silently downgrade the persisted envelope and
        # discard the source issuer provenance.
        persisted_closure_bytes_ok = False
    if (persistence.command_id != proof.command_id
            or persistence.source_receipt_digest != receipt.receipt_digest
            or persistence.publication_state != "published"
            or persistence.snapshot.command_id != proof.command_id
            or persistence.snapshot.source_receipt_digest != receipt.receipt_digest
            or not persisted_closure_bytes_ok
            or persistence.physical_stop_authority is not False
            or persistence.settlement_authorized is not False
            or persistence.occupancy_retained is not True):
        _fail("lineage_closure_persistence_conflict")
    if (receipt.command_digest, receipt.args_hash, receipt.context_digest, receipt.dispatch_token,
            receipt.node_id, receipt.node_boot_id, receipt.physical_resource_key,
            receipt.qualification_digest) != (
            proof.command_digest, proof.args_hash, proof.context_digest, proof.dispatch_token,
            proof.node_id, proof.node_boot_id, proof.physical_resource_key,
            proof.qualification_digest):
        _fail("lineage_receipt_conflict")
    expected_request = DagFixedTestRequest.from_context(context)
    if (receipt.workflow_id, receipt.step_key, receipt.generation,
            receipt.binding_digest, receipt.request_digest) != (
            context.workflow_id, context.step_key, context.generation,
            context.binding_digest, hashlib.sha256(expected_request.canonical_bytes).hexdigest()):
        _fail("lineage_receipt_conflict")
    try:
        # The public codec checks nested report, inner proof digest and every
        # admitted request field before the outer receipt hash is compared.
        encode_dag_fixed_test_result(value.terminal_result, request=expected_request)
        outer = {"command_id": proof.command_id, "state": "succeeded",
                 "result": value.terminal_result.payload()}
        if (value.terminal_result.terminal_proof.canonical_bytes != proof.canonical_bytes
                or receipt.result_digest != dag_fixed_test_result_digest(outer)):
            _fail("lineage_result_conflict")
    except FixedTestSettlementLineageError:
        raise
    except (WorkflowValidationError, AttributeError, TypeError, ValueError) as exc:
        raise FixedTestSettlementLineageError("lineage_result_conflict") from exc
    if (context.context_digest, context.dispatch_token, context.node_id,
            context.node_boot_id, context.physical_resource_key,
            context.qualification_digest) != (
            proof.context_digest, proof.dispatch_token, proof.node_id,
            proof.node_boot_id, proof.physical_resource_key,
            proof.qualification_digest):
        _fail("lineage_context_conflict")
    if (closure.closure.node_id, closure.closure.node_boot_id,
            closure.closure.physical_resource_key, closure.closure.qualification_digest) != (
            proof.node_id, proof.node_boot_id, proof.physical_resource_key,
            proof.qualification_digest):
        _fail("lineage_closure_conflict")


def _bind_lineage(
    request: FixedTestSettlementLineageInput,
    authority: RetainedFixedTestSettlementLineageAuthority,
) -> FixedTestSettlementLineageObservation:
    if not isinstance(authority, RetainedFixedTestSettlementLineageAuthority):
        _fail("lineage_authority_unavailable")
    proof, closure, receipt = request.terminal_proof, request.closure, request.journal_receipt
    source_digest = receipt.receipt_digest
    try:
        stop = authority.issue_physical_stop_lineage(
            proof=proof, closure=closure, source_receipt_digest=source_digest,
        )
        zero = authority.issue_provider_zero_lineage(
            proof=proof, closure=closure, source_receipt_digest=source_digest,
        )
        if type(stop) is not FixedTestPhysicalStopLineage:
            _fail("lineage_physical_stop_unavailable")
        if type(zero) is not FixedTestProviderZeroLineage:
            _fail("lineage_provider_zero_unavailable")
        stop.__post_init__()
        zero.__post_init__()
        authority.assert_owns_physical_stop_lineage(
            proof=proof, closure=closure, lineage=stop, source_receipt_digest=source_digest,
        )
        authority.assert_owns_provider_zero_lineage(
            proof=proof, closure=closure, lineage=zero, source_receipt_digest=source_digest,
        )
    except FixedTestSettlementLineageError:
        raise
    except Exception as exc:  # noqa: BLE001 - caller authority must fail closed
        raise FixedTestSettlementLineageError("lineage_authority_conflict") from exc
    bound_fields = (
        "command_id", "command_digest", "context_digest", "execution_result_digest",
        "node_id", "node_boot_id", "physical_resource_key", "qualification_digest",
    )
    if any(getattr(stop, name) != getattr(proof, name) for name in bound_fields):
        _fail("lineage_physical_stop_binding_conflict")
    if any(getattr(zero, name) != getattr(proof, name) for name in bound_fields):
        _fail("lineage_provider_zero_binding_conflict")
    persisted_closure_digest = request.closure_persistence.snapshot.closure_digest
    if (stop.closure_digest != persisted_closure_digest
            or stop.controller_closure_digest != closure.closure.controller_closure_digest
            or stop.controller_scope_id != closure.closure.controller_facts.controller_scope_id):
        _fail("lineage_physical_stop_binding_conflict")
    if (zero.closure_digest != persisted_closure_digest
            or zero.provider_architecture_revision != proof.provider_architecture_revision
            or zero.provider_tokens != proof.provider_tokens
            or zero.provider_requests != proof.provider_requests):
        _fail("lineage_provider_zero_binding_conflict")
    if stop.source_receipt_digest != source_digest:
        _fail("lineage_physical_stop_binding_conflict")
    if zero.source_receipt_digest != source_digest:
        _fail("lineage_provider_zero_binding_conflict")
    digest = hashlib.sha256(stop.canonical_bytes + zero.canonical_bytes).hexdigest()
    return FixedTestSettlementLineageObservation(
        proof.command_id, stop, zero, digest, True, True, False, False, False, True,
        ("physical_stop_authority_unavailable", "provider_zero_authority_unavailable",
         "settlement_projector_unavailable", "occupancy_retained"),
    )


def observe_fixed_test_settlement_lineage(
    request: FixedTestSettlementLineageInput,
    authority: RetainedFixedTestSettlementLineageAuthority | None,
    *, prior_lineage_digests: tuple[str, ...] = (),
) -> FixedTestSettlementLineageObservation:
    """Read two caller-owned facts without SQL or writer mutation."""
    if type(request) is not FixedTestSettlementLineageInput:
        _fail("lineage_input_invalid")
    _validate_input(request)
    if type(prior_lineage_digests) is not tuple:
        _fail("lineage_replay_input_invalid")
    if len(prior_lineage_digests) > 16:
        _fail("lineage_replay_input_invalid")
    for digest in prior_lineage_digests:
        _digest(digest, "lineage_replay_input_invalid")
    observation = _bind_lineage(request, authority)
    if observation.lineage_digest in prior_lineage_digests:
        _fail("lineage_replay")
    return observation


class FixedTestSettlementLineageRecorder:
    """Bounded process-local deduplication of exact retained observations.

    This is not a durable replay fence or a settlement ledger. Entries are
    never evicted: reaching capacity rejects a new command. Every duplicate
    still re-enters both sources, so revocation and exceptions cannot be
    hidden by a cached observation.
    """

    def __init__(self, *, max_records: int = 256) -> None:
        if type(max_records) is not int or not 1 <= max_records <= 256:
            _fail("lineage_record_capacity_invalid")
        self._lock = threading.Lock()
        self._max_records = max_records
        self._records: dict[str, tuple[
            FixedTestSettlementLineageInput, RetainedFixedTestSettlementLineageAuthority,
            FixedTestSettlementLineageObservation,
        ]] = {}

    def record(
        self, request: FixedTestSettlementLineageInput,
        authority: RetainedFixedTestSettlementLineageAuthority,
    ) -> FixedTestSettlementLineageObservation:
        observation = observe_fixed_test_settlement_lineage(request, authority)
        with self._lock:
            retained = self._records.get(observation.command_id)
            if retained is None:
                if len(self._records) >= self._max_records:
                    _fail("lineage_record_capacity")
                self._records[observation.command_id] = request, authority, observation
                return observation
            original_request, original_authority, prior = retained
            prior.__post_init__()
            if (request is not original_request or authority is not original_authority
                    or prior.lineage_digest != observation.lineage_digest
                    or prior.physical_stop_lineage is not observation.physical_stop_lineage
                    or prior.provider_zero_lineage is not observation.provider_zero_lineage):
                _fail("lineage_record_conflict")
            return prior


__all__ = [
    "FixedTestPhysicalStopLineage",
    "FixedTestProviderZeroLineage",
    "FixedTestSettlementLineageError",
    "FixedTestSettlementLineageInput",
    "FixedTestSettlementLineageObservation",
    "FixedTestSettlementLineageRecorder",
    "RetainedFixedTestSettlementLineageAuthority",
    "observe_fixed_test_settlement_lineage",
]
