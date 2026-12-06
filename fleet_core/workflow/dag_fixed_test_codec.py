"""Canonical, bounded wire codec for the future DAG fixed-test protocol."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, fields

from fleet_core.platform_command import MAX_COMMAND_RESULT_BYTES
from fleet_core.remote_workflow_test import (
    REMOTE_TEST_ACTION,
    REMOTE_TEST_RECIPE,
    REMOTE_TEST_REVISION,
    RemoteTestError,
    RemoteTestResult,
    remote_test_command_id,
    remote_test_executor_id,
)
from fleet_core.workflow.contract import reference_values
from fleet_core.workflow.contract_types import (
    ArtifactReference,
    CatalogRef,
    CodeRevisionReference,
    NamedReference,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_digest, canonical_json
from fleet_core.workflow.json import decode_snapshot
from fleet_core.workflow.validators import WorkflowValidatorError

from .dag_fixed_test_contract import (
    _ARCHITECTURE,
    DagAdmittedTestContext,
    DagFixedTestContractError,
    DagFixedTestReceiveReceipt,
    DagFixedTestTerminalProof,
    _bounded_canonical,
    _catalog,
    _catalog_from,
    _code_revision,
    _digest,
    _identifier,
    _integer,
    _reference,
    _registry_id,
    _snapshot,
    _source_from,
    _validated_payload,
)

_MAX_CANONICAL_BYTES = 65536
_PROTOCOL = "dag-fixed-test"
_REQUEST_FIELDS = frozenset({
    "schema_version", "protocol", "recipe_id", "recipe_revision", "workflow_id", "step_key", "generation",
    "dispatch_token", "payload_hash", "context_digest", "registration_digest", "binding_digest", "source_alias",
    "source_revision", "subject_digest", "producer_pins_digest", "receive_receipt", "node_boot_id",
    "node_id", "physical_resource_key", "qualification_digest", "architecture_revision",
})
_RESULT_FIELDS = frozenset({
    "schema_version", "protocol", "command_id", "context_digest", "workflow_id",
    "step_key", "generation", "dispatch_token", "binding_digest", "node_id", "node_boot_id",
    "physical_resource_key", "qualification_digest", "producer_pins_digest", "source_revision_digest",
    "subject_digest", "architecture_revision", "test_result", "terminal_proof",
})


def _invalid(code: str = "invalid_dag_fixed_test_wire") -> None:
    raise DagFixedTestContractError(code)


def _validate_dataclass(value: object, expected_type: type, code: str) -> None:
    """Reject forged instances with deleted slots before contract validation.

    Calling ``__post_init__`` on a frozen dataclass created normally is safe,
    but ``object.__delattr__`` can remove a slots-backed field.  Check only
    field presence here, then let the DTO's own validator report value errors.
    """
    if type(value) is not expected_type:
        _invalid(code)
    for field in fields(expected_type):
        try:
            object.__getattribute__(value, field.name)
        except AttributeError as exc:
            raise DagFixedTestContractError(code) from exc
    expected_type.__post_init__(value)


def _catalog_payload(value: CatalogRef) -> dict[str, object]:
    _catalog(value)
    return {"id": value.id, "revision": value.revision}


def _source_payload(ref_key: str, revision: CodeRevisionReference) -> dict[str, object]:
    _code_revision(revision, ref_key=ref_key)
    return reference_values((NamedReference(ref_key, revision),))[0]


def _wire_bytes(value: dict[str, object]) -> bytes:
    """Match NodeToolExecutor's actual ensure_ascii result-envelope encoding."""
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=True, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise DagFixedTestContractError("invalid_dag_fixed_test_wire") from exc


def _check_outer_result(command_id: str, result: dict[str, object]) -> None:
    if len(command_id.encode("utf-8")) > 128:
        _invalid("dag_fixed_test_result_too_large")
    outer = {"command_id": command_id, "state": "succeeded", "result": result}
    if len(_wire_bytes(outer)) > MAX_COMMAND_RESULT_BYTES:
        _invalid("dag_fixed_test_result_too_large")


@dataclass(frozen=True, slots=True)
class DagFixedTestRequest:
    workflow_id: str
    step_key: str
    generation: int
    dispatch_token: str
    payload_hash: str
    context_digest: str
    registration_digest: str
    binding_digest: str
    source_alias: str
    source_revision: CodeRevisionReference
    subject_digest: str
    producer_pins_digest: str
    receive_receipt: DagFixedTestReceiveReceipt
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    qualification_digest: str
    architecture_revision: CatalogRef

    def __post_init__(self) -> None:
        _reference(self.workflow_id)
        _registry_id(self.step_key)
        _integer(self.generation, minimum=1)
        for value in (self.dispatch_token, self.payload_hash, self.context_digest,
                      self.registration_digest, self.binding_digest, self.subject_digest,
                      self.producer_pins_digest, self.physical_resource_key, self.qualification_digest):
            _digest(value)
        _registry_id(self.source_alias)
        _identifier(self.node_id)
        _code_revision(self.source_revision, ref_key=self.source_alias)
        if type(self.receive_receipt) is not DagFixedTestReceiveReceipt:
            _invalid("invalid_dag_fixed_test_receive_receipt")
        DagFixedTestReceiveReceipt.__post_init__(self.receive_receipt)
        bundle = self.source_revision.source_bundle
        if (self.receive_receipt.artifact_id, self.receive_receipt.sha256, self.receive_receipt.size) != (
                bundle.artifact_id, bundle.sha256, bundle.size):
            _invalid("dag_fixed_test_receive_source_conflict")
        if self.receive_receipt.input_alias != self.source_alias:
            _invalid("dag_fixed_test_receive_alias_conflict")
        _identifier(self.node_boot_id)
        if _catalog(self.architecture_revision) != _ARCHITECTURE:
            _invalid("invalid_dag_fixed_test_architecture_revision")
        _bounded_canonical(self.payload())

    @property
    def command_id(self) -> str:
        return remote_test_command_id(self.dispatch_token)

    @_validated_payload
    def payload(self) -> dict[str, object]:
        return {"schema_version": 2, "protocol": _PROTOCOL, "recipe_id": REMOTE_TEST_RECIPE,
                "recipe_revision": REMOTE_TEST_REVISION, "workflow_id": self.workflow_id,
                "step_key": self.step_key, "generation": self.generation,
                "dispatch_token": self.dispatch_token, "payload_hash": self.payload_hash,
                "context_digest": self.context_digest, "registration_digest": self.registration_digest,
                "binding_digest": self.binding_digest, "source_alias": self.source_alias,
                "source_revision": _source_payload(self.source_alias, self.source_revision),
                "subject_digest": self.subject_digest, "producer_pins_digest": self.producer_pins_digest,
                "receive_receipt": self.receive_receipt.payload(), "node_id": self.node_id,
                "node_boot_id": self.node_boot_id,
                "physical_resource_key": self.physical_resource_key,
                "qualification_digest": self.qualification_digest,
                "architecture_revision": _catalog_payload(self.architecture_revision)}

    @property
    def canonical_bytes(self) -> bytes:
        return _bounded_canonical(self.payload())

    @classmethod
    def from_context(cls, context: DagAdmittedTestContext) -> DagFixedTestRequest:
        if type(context) is not DagAdmittedTestContext:
            _invalid("invalid_dag_fixed_test_context")
        _validate_dataclass(context, DagAdmittedTestContext, "invalid_dag_fixed_test_context")
        return cls(context.workflow_id, context.step_key, context.generation,
            context.dispatch_token, context.dispatch_payload_hash, context.context_digest,
            context.registration_digest, context.binding_digest, context.source_input.ref_key,
            context.source_input.reference, context.source_subject_digest, context.producer_pins_digest,
            context.source_input.receive_receipt, context.node_id, context.node_boot_id, context.physical_resource_key,
            context.qualification_digest, context.architecture_revision)


def encode_dag_fixed_test_request(value: DagFixedTestRequest) -> bytes:
    if type(value) is not DagFixedTestRequest:
        _invalid("invalid_dag_fixed_test_request")
    _validate_dataclass(value, DagFixedTestRequest, "invalid_dag_fixed_test_request")
    return value.canonical_bytes


def parse_dag_fixed_test_request(raw: bytes) -> DagFixedTestRequest:
    value = _snapshot(raw)
    if set(value) != _REQUEST_FIELDS:
        _invalid("invalid_dag_fixed_test_request_fields")
    if (type(value["schema_version"]) is not int or type(value["recipe_revision"]) is not int
            or (value["schema_version"], value["protocol"], value["recipe_id"], value["recipe_revision"])
            != (2, _PROTOCOL, REMOTE_TEST_RECIPE, REMOTE_TEST_REVISION)):
        _invalid("invalid_dag_fixed_test_request_version")
    if type(value["source_alias"]) is not str:
        _invalid("invalid_dag_fixed_test_source_alias")
    source_key, source_revision = _source_from(value["source_revision"])
    if source_key != value["source_alias"]:
        _invalid("dag_fixed_test_source_alias_conflict")
    result = DagFixedTestRequest(
        value["workflow_id"], value["step_key"], value["generation"], value["dispatch_token"],
        value["payload_hash"], value["context_digest"], value["registration_digest"], value["binding_digest"],
        value["source_alias"], source_revision, value["subject_digest"], value["producer_pins_digest"],
        DagFixedTestReceiveReceipt.parse(value["receive_receipt"]), value["node_id"], value["node_boot_id"],
        value["physical_resource_key"], value["qualification_digest"],
        _catalog_from(value["architecture_revision"]))
    if result.canonical_bytes != raw:
        _invalid("noncanonical_dag_fixed_test_payload")
    return result


def _report_revision(value: object) -> CodeRevisionReference:
    expected = {"repository_id", "base_commit", "head_commit", "tree_id"}
    if type(value) is not dict or set(value) != expected:
        _invalid("invalid_dag_fixed_test_report_revision")
    # The report format predates retained source-bundle identity. Its validator
    # checks the four immutable code revision fields; a bounded placeholder
    # bundle lets us reuse that same validator without inventing Node authority.
    revision = CodeRevisionReference(value["repository_id"], value["base_commit"],
        value["head_commit"], value["tree_id"], ArtifactReference("dag-fixed-test-source", "0" * 64, 0))
    from fleet_core.workflow.validators import revision_payload

    revision_payload(revision)
    return revision


@dataclass(frozen=True, slots=True)
class DagFixedTestResult:
    command_id: str
    context_digest: str
    workflow_id: str
    step_key: str
    generation: int
    dispatch_token: str
    binding_digest: str
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    qualification_digest: str
    producer_pins_digest: str
    source_revision_digest: str
    subject_digest: str
    architecture_revision: CatalogRef
    test_result: RemoteTestResult
    terminal_proof: DagFixedTestTerminalProof

    def __post_init__(self) -> None:
        _reference(self.workflow_id)
        _registry_id(self.step_key)
        _integer(self.generation, minimum=1)
        for value in (self.context_digest, self.dispatch_token, self.binding_digest,
                      self.physical_resource_key, self.qualification_digest,
                      self.producer_pins_digest, self.source_revision_digest, self.subject_digest):
            _digest(value)
        if type(self.command_id) is not str or self.command_id != remote_test_command_id(self.dispatch_token):
            _invalid("dag_fixed_test_result_command_conflict")
        _identifier(self.node_id)
        _identifier(self.node_boot_id)
        if _catalog(self.architecture_revision) != _ARCHITECTURE:
            _invalid("invalid_dag_fixed_test_architecture_revision")
        if type(self.test_result) is not RemoteTestResult:
            _invalid("invalid_dag_fixed_test_nested_result")
        try:
            self.test_result.payload()
        except RemoteTestError as exc:
            raise DagFixedTestContractError(exc.code) from exc
        except (AttributeError, TypeError, ValueError, KeyError) as exc:
            # RemoteTestResult predates this outer contract and is a frozen
            # slots DTO without the public-boundary guard.  A forged or
            # partially deleted nested slot must never leak a native error.
            raise DagFixedTestContractError("invalid_dag_fixed_test_nested_result") from exc
        if self.test_result.executor_id != remote_test_executor_id(self.node_id):
            _invalid("dag_fixed_test_result_executor_conflict")
        self._validate_nested_report()
        if type(self.terminal_proof) is not DagFixedTestTerminalProof:
            _invalid("invalid_dag_fixed_test_terminal_proof")
        _validate_dataclass(
            self.terminal_proof,
            DagFixedTestTerminalProof,
            "invalid_dag_fixed_test_terminal_proof",
        )
        if self.terminal_proof.terminal_reason != "completed":
            _invalid("dag_fixed_test_result_requires_completed_execution")
        if (self.terminal_proof.command_id, self.terminal_proof.context_digest,
                self.terminal_proof.dispatch_token, self.terminal_proof.node_id,
                self.terminal_proof.node_boot_id, self.terminal_proof.physical_resource_key,
                self.terminal_proof.qualification_digest, self.terminal_proof.provider_architecture_revision) != (
                self.command_id, self.context_digest, self.dispatch_token, self.node_id,
                self.node_boot_id, self.physical_resource_key, self.qualification_digest,
                self.architecture_revision):
            _invalid("dag_fixed_test_terminal_proof_binding_conflict")
        if self.terminal_proof.execution_result_digest != self.execution_result_digest:
            _invalid("dag_fixed_test_execution_result_digest_conflict")

    def _validate_nested_report(self) -> None:
        from fleet_core.workflow.remote_test_codec import decode_test_result
        from fleet_core.workflow.validators import revision_payload

        try:
            raw = self.test_result.raw_report
            report = decode_snapshot(raw, max_bytes=8192)
            if canonical_json(report) != raw:
                _invalid("noncanonical_dag_fixed_test_report")
            if type(report.get("source_revision")) is not dict:
                _invalid("invalid_dag_fixed_test_report")
            revision = _report_revision(report["source_revision"])
            revision_hash = canonical_digest(revision_payload(revision))
            if revision_hash != self.source_revision_digest:
                _invalid("dag_fixed_test_result_source_conflict")
            validated = decode_test_result(self.test_result.payload(), revision=revision,
                subject_digest=self.subject_digest, node_id=self.node_id, allow_retained_controller=True)
            if (validated.report_hash, validated.passed, validated.exit_code, validated.timed_out,
                    validated.subject_digest) != (self.test_result.report_hash, self.test_result.passed,
                    self.test_result.exit_code, self.test_result.timed_out, self.subject_digest):
                _invalid("invalid_dag_fixed_test_report")
        except DagFixedTestContractError:
            raise
        except (WorkflowValidationError, WorkflowValidatorError) as exc:
            raise DagFixedTestContractError(exc.code) from exc
        except (RemoteTestError, TypeError, ValueError, KeyError) as exc:
            raise DagFixedTestContractError("invalid_dag_fixed_test_report") from exc

    @property
    def command_action(self) -> str:
        return REMOTE_TEST_ACTION

    @property
    def recipe_id(self) -> str:
        return REMOTE_TEST_RECIPE

    @property
    def recipe_revision(self) -> int:
        return REMOTE_TEST_REVISION

    def _result_payload_without_proof(self) -> dict[str, object]:
        return dag_fixed_test_result_payload_without_proof(
            command_id=self.command_id,
            context_digest=self.context_digest,
            workflow_id=self.workflow_id,
            step_key=self.step_key,
            generation=self.generation,
            dispatch_token=self.dispatch_token,
            binding_digest=self.binding_digest,
            node_id=self.node_id,
            node_boot_id=self.node_boot_id,
            physical_resource_key=self.physical_resource_key,
            qualification_digest=self.qualification_digest,
            producer_pins_digest=self.producer_pins_digest,
            source_revision_digest=self.source_revision_digest,
            subject_digest=self.subject_digest,
            architecture_revision=self.architecture_revision,
            test_result=self.test_result,
        )

    @property
    def execution_result_digest(self) -> str:
        return hashlib.sha256(_bounded_canonical(self._result_payload_without_proof())).hexdigest()

    @_validated_payload
    def payload(self) -> dict[str, object]:
        return {**self._result_payload_without_proof(), "terminal_proof": self.terminal_proof.payload()}

    @property
    def canonical_bytes(self) -> bytes:
        return _bounded_canonical(self.payload())


def encode_dag_fixed_test_result(value: DagFixedTestResult, *,
                                 request: DagFixedTestRequest | None = None) -> bytes:
    if type(value) is not DagFixedTestResult:
        _invalid("invalid_dag_fixed_test_result")
    if type(request) is not DagFixedTestRequest:
        _invalid("dag_fixed_test_request_required")
    _validate_dataclass(value, DagFixedTestResult, "invalid_dag_fixed_test_result")
    if request is not None:
        _check_result_request(value, request)
    raw = value.canonical_bytes
    _check_outer_result(value.command_id, value.payload())
    return raw


def parse_dag_fixed_test_result(raw: bytes, *,
                                request: DagFixedTestRequest | None = None) -> DagFixedTestResult:
    if type(request) is not DagFixedTestRequest:
        _invalid("dag_fixed_test_request_required")
    value = _snapshot(raw)
    result = _parse_dag_fixed_test_result_value(value, raw)
    _check_result_request(result, request)
    return result


def _parse_dag_fixed_test_result_value(value: dict[str, object], raw: bytes) -> DagFixedTestResult:
    """Parse the complete result envelope before applying request binding."""
    if set(value) != _RESULT_FIELDS:
        _invalid("invalid_dag_fixed_test_result_fields")
    if (type(value["schema_version"]) is not int
            or (value["schema_version"], value["protocol"]) != (2, _PROTOCOL)):
        _invalid("invalid_dag_fixed_test_result_version")
    if type(value["test_result"]) is not dict:
        _invalid("invalid_dag_fixed_test_nested_result")
    try:
        nested = RemoteTestResult.parse(value["test_result"])
    except RemoteTestError as exc:
        raise DagFixedTestContractError(exc.code) from exc
    result = DagFixedTestResult(
        value["command_id"], value["context_digest"], value["workflow_id"], value["step_key"],
        value["generation"], value["dispatch_token"], value["binding_digest"], value["node_id"],
        value["node_boot_id"], value["physical_resource_key"], value["qualification_digest"],
        value["producer_pins_digest"], value["source_revision_digest"], value["subject_digest"],
        _catalog_from(value["architecture_revision"]), nested,
        DagFixedTestTerminalProof.parse(value["terminal_proof"]))
    if result.canonical_bytes != raw:
        _invalid("noncanonical_dag_fixed_test_payload")
    _check_outer_result(result.command_id, result.payload())
    return result


def parse_dag_fixed_test_result_unbound(raw: bytes) -> DagFixedTestResult:
    """Parse and validate a terminal result without a wire request.

    NodeJournal has the durable DAG association, but deliberately does not
    retain the full request payload.  It still must validate the complete
    result envelope, nested report, terminal proof and their internal binding
    before comparing the proof-free ``execution_result_digest`` in closure
    lineage.  Callers with a request must use :func:`parse_dag_fixed_test_result`.
    """
    value = _snapshot(raw)
    return _parse_dag_fixed_test_result_value(value, raw)


def _check_result_request(result: DagFixedTestResult, request: DagFixedTestRequest) -> None:
    if type(request) is not DagFixedTestRequest:
        _invalid("invalid_dag_fixed_test_request")
    _validate_dataclass(request, DagFixedTestRequest, "invalid_dag_fixed_test_request")
    from fleet_core.workflow.validators import revision_payload

    expected_source_digest = canonical_digest(revision_payload(request.source_revision))
    if (result.command_id, result.context_digest, result.workflow_id, result.step_key, result.generation,
            result.dispatch_token, result.binding_digest, result.node_id, result.node_boot_id, result.physical_resource_key,
            result.qualification_digest, result.producer_pins_digest, result.source_revision_digest,
            result.subject_digest, result.architecture_revision) != (
            request.command_id, request.context_digest, request.workflow_id, request.step_key, request.generation,
            request.dispatch_token, request.binding_digest, request.node_id, request.node_boot_id, request.physical_resource_key,
            request.qualification_digest, request.producer_pins_digest, expected_source_digest,
            request.subject_digest, request.architecture_revision):
        _invalid("dag_fixed_test_result_request_conflict")


def dag_fixed_test_result_payload_without_proof(
    *,
    command_id: str,
    context_digest: str,
    workflow_id: str,
    step_key: str,
    generation: int,
    dispatch_token: str,
    binding_digest: str,
    node_id: str,
    node_boot_id: str,
    physical_resource_key: str,
    qualification_digest: str,
    producer_pins_digest: str,
    source_revision_digest: str,
    subject_digest: str,
    architecture_revision: CatalogRef,
    test_result: RemoteTestResult,
) -> dict[str, object]:
    """Build the exact result payload whose digest excludes terminal proof.

    The two-pass composer uses this helper before a closure artifact exists.
    Keeping the canonical field order and values here prevents a provisional
    closure reference from becoming part of ``execution_result_digest``.
    The caller still owns DTO validation; :class:`DagFixedTestResult` performs
    the full public-boundary validation when the terminal value is assembled.
    """
    return {"schema_version": 2, "protocol": _PROTOCOL,
            "command_id": command_id, "context_digest": context_digest,
            "workflow_id": workflow_id, "step_key": step_key, "generation": generation,
            "dispatch_token": dispatch_token, "binding_digest": binding_digest,
            "node_id": node_id, "node_boot_id": node_boot_id,
            "physical_resource_key": physical_resource_key,
            "qualification_digest": qualification_digest,
            "producer_pins_digest": producer_pins_digest,
            "source_revision_digest": source_revision_digest,
            "subject_digest": subject_digest,
            "architecture_revision": _catalog_payload(architecture_revision),
            "test_result": test_result.payload()}


__all__ = [
    "DagFixedTestRequest",
    "DagFixedTestResult",
    "dag_fixed_test_result_payload_without_proof",
    "encode_dag_fixed_test_request",
    "encode_dag_fixed_test_result",
    "parse_dag_fixed_test_request",
    "parse_dag_fixed_test_result",
    "parse_dag_fixed_test_result_unbound",
]
