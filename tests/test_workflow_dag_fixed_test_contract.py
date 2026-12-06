"""Pure bounded contracts for the future DAG fixed-test protocol."""
from __future__ import annotations

import dataclasses
import hashlib
import json

import pytest

from fleet_core.remote_workflow_test import (
    REMOTE_TEST_RECIPE,
    REMOTE_TEST_REVISION,
    RemoteTestResult,
    remote_test_command_id,
)
from fleet_core.workflow.contract_types import (
    ArtifactReference,
    CatalogRef,
    CodeRevisionReference,
)
from fleet_core.workflow.dag_fixed_test_codec import (
    DagFixedTestRequest,
    DagFixedTestResult,
    encode_dag_fixed_test_request,
    encode_dag_fixed_test_result,
    parse_dag_fixed_test_request,
    parse_dag_fixed_test_result,
)
from fleet_core.workflow.dag_fixed_test_contract import (
    DagAdmittedTestContext,
    DagFixedTestContractError,
    DagFixedTestInput,
    DagFixedTestReceiveReceipt,
    DagFixedTestResourceLimits,
    DagFixedTestTerminalProof,
    DagUnadmittedTestContext,
    NodeSandboxQualification,
    RegisteredDagFixedTest,
)
from fleet_core.workflow.dag_resolver import DagProducerPin
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_digest, canonical_json
from fleet_core.workflow.validators import CODING_DELIVERY_TEST_RECIPE, revision_payload


def source_revision() -> CodeRevisionReference:
    return CodeRevisionReference("repo-a", "1" * 40, "2" * 40, "3" * 40,
        ArtifactReference("bundle-a", "a" * 64, 1024))


def receive_receipt(*, artifact_id: str = "bundle-a", sha256: str = "a" * 64,
                    size: int = 1024, input_alias: str = "source") -> DagFixedTestReceiveReceipt:
    return DagFixedTestReceiveReceipt("b" * 64, artifact_id, sha256, size, input_alias)


def fixed_input() -> DagFixedTestInput:
    return DagFixedTestInput("source", source_revision(), receive_receipt())


def qualification() -> NodeSandboxQualification:
    return NodeSandboxQualification("node-a", "boot-a", "c" * 64, "d" * 64, "e" * 64,
        "f" * 64, "1" * 64, "2" * 64,
        DagFixedTestResourceLimits("linux", False, 1 << 30, 1 << 30, 64, 30, 30),
        (ArtifactReference("qual-a", "3" * 64, 16),), 10.0, 20.0)


def producer_pin() -> DagProducerPin:
    return DagProducerPin("left", "producer-a", 2, "source",
        ArtifactReference("prior-a", "4" * 64, 17))


def unadmitted() -> DagUnadmittedTestContext:
    return DagUnadmittedTestContext(1, "owner-a", "workspace-a", "workflow-a", 3,
        "5" * 64, "test-a", 1, "6" * 64, "7" * 64,
        (producer_pin(),), fixed_input(), "8" * 64, qualification().qualification_digest)


def admitted() -> DagAdmittedTestContext:
    base = unadmitted()
    qualified = qualification()
    return DagAdmittedTestContext(
        base.schema_version, base.owner_id, base.workspace_id,
        base.workflow_id, base.workflow_revision, base.definition_digest,
        base.step_key, base.generation, base.registration_digest,
        base.resolved_digest, base.producer_pins, base.source_input,
        base.source_subject_digest, qualified.qualification_digest,
        4, "7" * 64, base.resolved_digest, "b" * 64, qualified.node_id, qualified.node_boot_id,
        qualified.physical_resource_key, qualified.canonical_bytes,
        CatalogRef("dag-fixed-test-no-provider", 1),
    )


def registration() -> RegisteredDagFixedTest:
    return RegisteredDagFixedTest("registration-a", "owner-a", "workspace-a", "5" * 64,
        ("test-a",), "source", CatalogRef("fixed-tests", 1),
        CatalogRef("fixed-test-policy", 1), (CatalogRef("coding.test", 1),),
        CatalogRef(REMOTE_TEST_RECIPE, REMOTE_TEST_REVISION), "6" * 64,
        ("test_report", "junit"), (CatalogRef("test-report", 1),),
        "isolated_writer", "linux", 0, 0)


def _dataclass_fields(value: object) -> dict[str, object]:
    """Copy only the outer dataclass fields; retain nested frozen DTOs as DTOs."""
    return {field.name: getattr(value, field.name) for field in dataclasses.fields(value)}


def _assert_field_rejected(value: object, constructor, field: str, replacement: object, code: str) -> None:
    """Prove the unchanged field set is valid, then reject only the selected mutation."""
    original_values = _dataclass_fields(value)
    original = constructor(**original_values)
    assert original == value
    mutated = dict(original_values)
    mutated[field] = replacement
    with pytest.raises(WorkflowValidationError) as error:
        constructor(**mutated)
    assert type(error.value) is DagFixedTestContractError
    assert error.value.code == code


def test_registered_context_and_qualification_payloads_are_canonical_and_immutable() -> None:
    registered = registration()
    before = registered.canonical_bytes
    encoded = registered.payload()
    encoded["step_keys"].append("evil")
    assert registered.canonical_bytes == before
    assert registered.registration_digest == hashlib.sha256(before).hexdigest()
    assert unadmitted().context_digest == hashlib.sha256(unadmitted().canonical_bytes).hexdigest()
    assert admitted().context_digest == hashlib.sha256(admitted().canonical_bytes).hexdigest()
    assert qualification().qualification_digest == hashlib.sha256(qualification().canonical_bytes).hexdigest()
    assert set(encoded) == {field.name for field in dataclasses.fields(registered)}
    assert "requirements" not in encoded and "zero_provider_budget" not in encoded
    assert RegisteredDagFixedTest.parse(before) == registered
    assert set(unadmitted().payload()) == {
        "schema_version", "owner_id", "workspace_id", "workflow_id", "workflow_revision",
        "definition_digest", "step_key", "generation", "registration_digest", "resolved_digest",
        "producer_pins", "source_input", "source_subject_digest", "qualification_digest",
    }
    assert set(admitted().payload()) == set(unadmitted().payload()) | {
        "admission_revision", "dispatch_token", "dispatch_payload_hash", "binding_digest", "node_id",
        "node_boot_id", "physical_resource_key", "qualification_snapshot", "architecture_revision",
    }


@pytest.mark.parametrize("change", [
    ("registration_id", "", "invalid_dag_fixed_test_reference"),
    ("owner_id", "", "invalid_dag_fixed_test_reference"),
    ("workspace_id", "", "invalid_dag_fixed_test_reference"),
    ("definition_digest", "bad", "invalid_dag_fixed_test_digest"),
    ("step_keys", ["test-a"], "invalid_dag_fixed_test_registration_steps"),
    ("step_keys", ("test-a", "test-a"), "invalid_dag_fixed_test_registration_steps"),
    ("source_alias", "../source", "invalid_dag_fixed_test_registry_id"),
    ("adapter_ref", "adapter", "invalid_dag_fixed_test_catalog_ref"),
    ("policy_ref", CatalogRef("policy", 0), "invalid_dag_fixed_test_integer"),
    ("capability_refs", (CatalogRef("coding.other", 1),), "invalid_dag_fixed_test_capabilities"),
    ("validator_refs", (CatalogRef("test-other", 1),), "invalid_dag_fixed_test_validators"),
    ("sandbox_registration_digest", "bad", "invalid_dag_fixed_test_digest"),
    ("reserve_tokens", True, "invalid_dag_fixed_test_reserve_tokens"),
    ("reserve_requests", 1, "invalid_dag_fixed_test_reserve_requests"),
    ("isolation_mode", "shared", "invalid_dag_fixed_test_isolation_mode"),
    ("required_os", "darwin", "invalid_dag_fixed_test_required_os"),
    ("output_keys", ("junit", "test_report"), "invalid_dag_fixed_test_outputs"),
    ("recipe_ref", CatalogRef("shell", 1), "invalid_dag_fixed_test_recipe"),
])
def test_registration_rejects_mutable_or_non_fixed_values(change: tuple[str, object, str]) -> None:
    value = registration()
    _assert_field_rejected(value, RegisteredDagFixedTest, *change)


@pytest.mark.parametrize("change", [
    ("size", True, "invalid_dag_fixed_test_artifact"),
    ("grant_id", "bad", "invalid_dag_fixed_test_digest"),
    ("artifact_id", "", "invalid_dag_fixed_test_artifact"),
    ("sha256", "bad", "invalid_dag_fixed_test_artifact"),
    ("input_alias", "../source", "invalid_dag_fixed_test_receive_receipt"),
])
def test_receive_receipt_rejects_invalid_fields(change: tuple[str, object, str]) -> None:
    value = receive_receipt()
    _assert_field_rejected(value, DagFixedTestReceiveReceipt, *change)


@pytest.mark.parametrize("receipt,code", [
    (receive_receipt(input_alias="other"), "dag_fixed_test_receive_alias_conflict"),
    (receive_receipt(sha256="0" * 64), "dag_fixed_test_receive_source_conflict"),
])
def test_source_input_rejects_receipt_that_does_not_bind_its_alias_or_blob(
        receipt: DagFixedTestReceiveReceipt, code: str) -> None:
    value = fixed_input()
    values = _dataclass_fields(value)
    assert DagFixedTestInput(**values) == value
    values["receive_receipt"] = receipt
    with pytest.raises(WorkflowValidationError) as error:
        DagFixedTestInput(**values)
    assert error.value.code == code


@pytest.mark.parametrize("change", [
    ("memory_bytes", True, "invalid_dag_fixed_test_integer"),
    ("disk_bytes", 0, "invalid_dag_fixed_test_integer"),
    ("network_enabled", True, "invalid_dag_fixed_test_resource_limits"),
    ("os", "darwin", "invalid_dag_fixed_test_resource_limits"),
    ("process_count", 4097, "invalid_dag_fixed_test_integer"),
    ("timeout_seconds", 31, "invalid_dag_fixed_test_integer"),
    ("cpu_seconds", 301, "invalid_dag_fixed_test_integer"),
])
def test_qualification_rejects_wrong_types_and_unqualified_limits(change: tuple[str, object, str]) -> None:
    value = qualification().resource_limits
    _assert_field_rejected(value, DagFixedTestResourceLimits, *change)


@pytest.mark.parametrize("change", [
    ("node_id", "", "invalid_dag_fixed_test_identifier"),
    ("valid_until", 9.0, "invalid_dag_fixed_test_qualification_validity"),
    ("qualified_at", True, "invalid_dag_fixed_test_time"),
    ("qualified_at", 10 ** 10000, "invalid_dag_fixed_test_time"),
    ("valid_until", float("inf"), "invalid_dag_fixed_test_time"),
    ("valid_until", float("nan"), "invalid_dag_fixed_test_time"),
    ("node_boot_id", "", "invalid_dag_fixed_test_identifier"),
    ("physical_resource_key", "not-a-digest", "invalid_dag_fixed_test_digest"),
    ("host_identity_digest", "bad", "invalid_dag_fixed_test_digest"),
    ("namespace_identity_digest", "bad", "invalid_dag_fixed_test_digest"),
    ("launcher_digest", "bad", "invalid_dag_fixed_test_digest"),
    ("profile_digest", "bad", "invalid_dag_fixed_test_digest"),
    ("runtime_digest", "bad", "invalid_dag_fixed_test_digest"),
    ("resource_limits", {"os": "linux"}, "invalid_dag_fixed_test_resource_limits"),
    ("qualification_evidence", ("evidence",), "invalid_dag_fixed_test_artifact"),
])
def test_qualification_requires_exact_boot_slot_and_validity(change: tuple[str, object, str]) -> None:
    _assert_field_rejected(qualification(), NodeSandboxQualification, *change)


def test_context_orders_pins_and_rejects_duplicate_or_conflicting_artifacts() -> None:
    value = unadmitted()
    other = DagProducerPin("right", "producer-b", 1, "source",
        ArtifactReference("prior-b", "5" * 64, 17))
    reversed_value = dataclasses.replace(value, producer_pins=(other, value.producer_pins[0]))
    assert reversed_value.producer_pins == (value.producer_pins[0], other)
    with pytest.raises(WorkflowValidationError) as duplicate_error:
        dataclasses.replace(value, producer_pins=(value.producer_pins[0], value.producer_pins[0]))
    assert duplicate_error.value.code == "duplicate_dag_fixed_test_producer_pin"
    conflict = dataclasses.replace(other, reference=ArtifactReference("prior-a", "5" * 64, 17))
    with pytest.raises(WorkflowValidationError) as conflict_error:
        dataclasses.replace(value, producer_pins=(value.producer_pins[0], conflict))
    assert conflict_error.value.code == "dag_fixed_test_artifact_identity_conflict"


@pytest.mark.parametrize("change", [
    ("schema_version", True, "invalid_dag_fixed_test_context_version"),
    ("owner_id", "", "invalid_dag_fixed_test_reference"),
    ("workspace_id", "", "invalid_dag_fixed_test_reference"),
    ("workflow_id", "", "invalid_dag_fixed_test_reference"),
    ("workflow_revision", True, "invalid_dag_fixed_test_integer"),
    ("definition_digest", "bad", "invalid_dag_fixed_test_digest"),
    ("step_key", "../test", "invalid_dag_fixed_test_registry_id"),
    ("generation", 0, "invalid_dag_fixed_test_integer"),
    ("registration_digest", "bad", "invalid_dag_fixed_test_digest"),
    ("resolved_digest", "bad", "invalid_dag_fixed_test_digest"),
    ("source_input", {}, "invalid_dag_fixed_test_input"),
    ("source_subject_digest", "bad", "invalid_dag_fixed_test_digest"),
    ("qualification_digest", "bad", "invalid_dag_fixed_test_digest"),
])
def test_unadmitted_context_validates_each_field(change: tuple[str, object, str]) -> None:
    _assert_field_rejected(unadmitted(), DagUnadmittedTestContext, *change)


@pytest.mark.parametrize("change", [
    ("admission_revision", 2, "invalid_dag_fixed_test_integer"),
    ("dispatch_token", "bad", "invalid_dag_fixed_test_digest"),
    ("dispatch_payload_hash", "bad", "invalid_dag_fixed_test_digest"),
    ("binding_digest", "bad", "invalid_dag_fixed_test_digest"),
    ("node_id", "", "invalid_dag_fixed_test_identifier"),
    ("node_boot_id", "", "invalid_dag_fixed_test_identifier"),
    ("physical_resource_key", "bad", "invalid_dag_fixed_test_digest"),
    ("qualification_snapshot", b"{}", "invalid_dag_fixed_test_qualification"),
    ("architecture_revision", CatalogRef("other", 1), "invalid_dag_fixed_test_architecture_revision"),
])
def test_admitted_context_validates_each_admission_field(change: tuple[str, object, str]) -> None:
    _assert_field_rejected(admitted(), DagAdmittedTestContext, *change)


@pytest.mark.parametrize("constructor,value", [
    (NodeSandboxQualification, qualification()),
    (DagAdmittedTestContext, admitted()),
])
@pytest.mark.parametrize("field", ["node_id", "node_boot_id"])
@pytest.mark.parametrize("replacement", ["node\nforged", "node\x7fforged"])
def test_node_identifiers_reject_controls_before_context_binding(
        constructor, value: object, field: str, replacement: str) -> None:
    _assert_field_rejected(value, constructor, field, replacement, "invalid_dag_fixed_test_identifier")


def test_input_and_pin_payloads_retain_named_reference_shape_and_reject_unknown_keys() -> None:
    input_payload = fixed_input().payload()
    assert set(input_payload) == {"ref_key", "reference", "receive_receipt"}
    assert input_payload["reference"]["ref_key"] == "source"
    assert input_payload["reference"]["kind"] == "code_revision"
    assert DagFixedTestInput.parse(input_payload) == fixed_input()

    pin_payload = unadmitted().payload()["producer_pins"][0]
    assert pin_payload["reference"]["ref_key"] == "left"
    assert pin_payload["reference"]["kind"] == "artifact"
    assert DagUnadmittedTestContext.parse(unadmitted().canonical_bytes) == unadmitted()
    bad_pin = dict(pin_payload)
    bad_pin["reference"] = dict(pin_payload["reference"], unexpected=True)
    payload = dict(unadmitted().payload(), producer_pins=[bad_pin])
    with pytest.raises(WorkflowValidationError) as error:
        DagUnadmittedTestContext.parse(canonical_json(payload))
    assert error.value.code == "invalid_dag_fixed_test_producer_pin"


def test_registration_parser_rejects_a_canonical_json_snapshot_that_reorders_steps() -> None:
    original = dataclasses.replace(registration(), step_keys=("test-a", "test-b"))
    assert RegisteredDagFixedTest.parse(original.canonical_bytes) == original
    payload = original.payload()
    payload["step_keys"] = list(reversed(payload["step_keys"]))
    assert dataclasses.replace(original, step_keys=tuple(payload["step_keys"])) == original
    with pytest.raises(WorkflowValidationError) as error:
        RegisteredDagFixedTest.parse(canonical_json(payload))
    assert error.value.code == "noncanonical_dag_fixed_test_payload"


@pytest.mark.parametrize("field", ["qualified_at", "valid_until"])
def test_qualification_parser_rejects_integer_timestamp_that_changes_normalized_snapshot(field: str) -> None:
    original = qualification()
    assert NodeSandboxQualification.parse(original.canonical_bytes) == original
    payload = original.payload()
    payload[field] = int(payload[field])
    assert dataclasses.replace(original, **{field: payload[field]}) == original
    with pytest.raises(WorkflowValidationError) as error:
        NodeSandboxQualification.parse(canonical_json(payload))
    assert error.value.code == "noncanonical_dag_fixed_test_payload"


def test_qualification_parser_rejects_reordered_evidence_snapshot() -> None:
    original = dataclasses.replace(qualification(), qualification_evidence=(
        ArtifactReference("qual-a", "3" * 64, 16), ArtifactReference("qual-b", "4" * 64, 17)))
    assert NodeSandboxQualification.parse(original.canonical_bytes) == original
    payload = original.payload()
    payload["qualification_evidence"] = list(reversed(payload["qualification_evidence"]))
    with pytest.raises(WorkflowValidationError) as error:
        NodeSandboxQualification.parse(canonical_json(payload))
    assert error.value.code == "noncanonical_dag_fixed_test_payload"


@pytest.mark.parametrize("constructor,original", [
    (DagUnadmittedTestContext, unadmitted()),
    (DagAdmittedTestContext, admitted()),
])
def test_context_parser_rejects_reordered_producer_pins(constructor, original: object) -> None:
    second = DagProducerPin("right", "producer-b", 1, "source", ArtifactReference("prior-b", "5" * 64, 17))
    original = dataclasses.replace(original, producer_pins=(*original.producer_pins, second))
    assert constructor.parse(original.canonical_bytes) == original
    payload = original.payload()
    payload["producer_pins"] = list(reversed(payload["producer_pins"]))
    with pytest.raises(DagFixedTestContractError) as error:
        constructor.parse(canonical_json(payload))
    assert error.value.code == "noncanonical_dag_fixed_test_payload"


def test_registration_parser_rejects_extra_self_declared_step_kind() -> None:
    original = registration()
    assert RegisteredDagFixedTest.parse(original.canonical_bytes) == original
    payload = dict(original.payload(), kind="validation")
    with pytest.raises(DagFixedTestContractError) as error:
        RegisteredDagFixedTest.parse(canonical_json(payload))
    assert error.value.code == "invalid_dag_fixed_test_registration"


def request() -> DagFixedTestRequest:
    context = admitted()
    return DagFixedTestRequest(context.workflow_id, context.step_key, context.generation,
        context.dispatch_token, context.dispatch_payload_hash, context.context_digest,
        context.registration_digest, context.binding_digest, context.source_input.ref_key,
        context.source_input.reference, context.source_subject_digest,
        context.producer_pins_digest, context.source_input.receive_receipt,
        context.node_id, context.node_boot_id, context.physical_resource_key, context.qualification_digest,
        context.architecture_revision)


def test_request_round_trip_is_canonical_and_preserves_the_source_receipt() -> None:
    original = request()
    raw = encode_dag_fixed_test_request(original)
    assert parse_dag_fixed_test_request(raw) == original
    payload = original.payload()
    payload["receive_receipt"]["artifact_id"] = "mutated"
    assert original.receive_receipt.artifact_id == "bundle-a"


def test_request_rejects_receive_receipt_alias_disconnected_from_source_alias() -> None:
    original = request()
    with pytest.raises(DagFixedTestContractError) as error:
        dataclasses.replace(original, receive_receipt=dataclasses.replace(
            original.receive_receipt, input_alias="other"))
    assert error.value.code == "dag_fixed_test_receive_alias_conflict"

    payload = original.payload()
    payload["receive_receipt"]["input_alias"] = "other"
    with pytest.raises(DagFixedTestContractError) as error:
        parse_dag_fixed_test_request(canonical_json(payload))
    assert error.value.code == "dag_fixed_test_receive_alias_conflict"


@pytest.mark.parametrize("change", [
    ({"schema_version": True}, "invalid_dag_fixed_test_request_version"),
    ({"generation": True}, "invalid_dag_fixed_test_integer"),
    ({"recipe_id": "shell"}, "invalid_dag_fixed_test_request_version"),
    ({"run_id": "wf-run-forged"}, "invalid_dag_fixed_test_request_fields"),
    ({"source_revision": {}}, "invalid_dag_fixed_test_source_revision"),
    ({"receive_receipt": {"grant_id": "b" * 64, "artifact_id": "other", "sha256": "a" * 64,
        "size": 1024, "input_alias": "source"}}, "dag_fixed_test_receive_source_conflict"),
])
def test_request_rejects_unknown_fields_bool_and_inconsistent_source(
        change: tuple[dict[str, object], str]) -> None:
    original = json.loads(encode_dag_fixed_test_request(request()))
    changes, expected_code = change
    original.update(changes)
    with pytest.raises(WorkflowValidationError) as error:
        parse_dag_fixed_test_request(canonical_json(original))
    assert error.value.code == expected_code


def test_request_rejects_noncanonical_json_duplicate_keys_and_surrogates() -> None:
    raw = encode_dag_fixed_test_request(request())
    with pytest.raises(WorkflowValidationError) as error:
        parse_dag_fixed_test_request(raw.replace(b"{", b"{ ", 1))
    assert error.value.code == "noncanonical_dag_fixed_test_payload"
    with pytest.raises(WorkflowValidationError):
        parse_dag_fixed_test_request(raw[:-1] + b',"workflow_id":"other"}')
    with pytest.raises(WorkflowValidationError):
        parse_dag_fixed_test_request(raw.replace(b"workflow-a", b"\\ud800orkflow-a"))


def test_terminal_proof_rejects_self_hash_cycle_and_mismatched_context() -> None:
    value = admitted()
    proof = DagFixedTestTerminalProof(1, remote_test_command_id(value.dispatch_token),
        "e" * 64, "f" * 64, value.context_digest, value.dispatch_token, "node-a", "boot-a",
        value.physical_resource_key, value.qualification_digest, "1" * 64, "completed",
        (ArtifactReference("closed-a", "2" * 64, 32),), value.architecture_revision, 0, 0)
    assert proof.proof_digest == hashlib.sha256(proof.canonical_bytes).hexdigest()
    with pytest.raises(WorkflowValidationError) as error:
        dataclasses.replace(proof, provider_tokens=True)
    assert error.value.code == "invalid_dag_fixed_test_provider_usage"
    with pytest.raises(WorkflowValidationError) as error:
        dataclasses.replace(proof, command_id="another-command")
    assert error.value.code == "dag_fixed_test_proof_command_conflict"


def test_result_digest_excludes_terminal_proof_and_result_round_trips() -> None:
    req = request()
    nested = remote_result(req, passed=True)
    no_proof = {
        "command_id": remote_test_command_id(req.dispatch_token),
        "context_digest": req.context_digest,
        "workflow_id": req.workflow_id,
        "step_key": req.step_key,
        "generation": req.generation,
        "dispatch_token": req.dispatch_token,
        "binding_digest": req.binding_digest,
        "node_id": "node-a",
        "node_boot_id": req.node_boot_id,
        "physical_resource_key": req.physical_resource_key,
        "qualification_digest": req.qualification_digest,
        "producer_pins_digest": req.producer_pins_digest,
        "source_revision_digest": canonical_digest(revision_payload(req.source_revision)),
        "subject_digest": req.subject_digest,
        "architecture_revision": req.architecture_revision,
        "test_result": nested,
    }
    digest = hashlib.sha256(canonical_json(_serialize_result_without_proof(no_proof))).hexdigest()
    proof = DagFixedTestTerminalProof(1, no_proof["command_id"], "5" * 64, "6" * 64,
        no_proof["context_digest"], req.dispatch_token, no_proof["node_id"], req.node_boot_id,
        req.physical_resource_key, req.qualification_digest, digest, "completed",
        (ArtifactReference("closed-a", "7" * 64, 32),), req.architecture_revision, 0, 0)
    result = DagFixedTestResult(**no_proof, terminal_proof=proof)
    raw = encode_dag_fixed_test_result(result, request=req)
    assert parse_dag_fixed_test_result(raw, request=req) == result
    assert result.execution_result_digest == proof.execution_result_digest
    assert len(json.loads(raw)["terminal_proof"]["closure_evidence"]) == 1


def _serialize_result_without_proof(value: dict[str, object]) -> dict[str, object]:
    result = {
        "schema_version": 2,
        "protocol": "dag-fixed-test",
        **value,
    }
    result["test_result"] = value["test_result"].payload()
    result["architecture_revision"] = {"id": value["architecture_revision"].id,
        "revision": value["architecture_revision"].revision}
    return result


def test_result_rejects_proof_binding_mismatch_and_oversized_whole_envelope() -> None:
    result = _minimal_result()
    with pytest.raises(WorkflowValidationError) as binding_error:
        dataclasses.replace(result, terminal_proof=dataclasses.replace(result.terminal_proof, context_digest="f" * 64))
    assert binding_error.value.code == "dag_fixed_test_terminal_proof_binding_conflict"
    from fleet_core.workflow.dag_fixed_test_codec import _check_outer_result

    with pytest.raises(WorkflowValidationError) as size_error:
        _check_outer_result("command", {"payload": "x" * (64 * 1024)})
    assert size_error.value.code == "dag_fixed_test_result_too_large"


def test_result_public_encode_and_parse_require_request_binding() -> None:
    result = _minimal_result()
    with pytest.raises(DagFixedTestContractError) as encode_error:
        encode_dag_fixed_test_result(result)
    assert encode_error.value.code == "dag_fixed_test_request_required"
    raw = encode_dag_fixed_test_result(result, request=request())
    with pytest.raises(DagFixedTestContractError) as parse_error:
        parse_dag_fixed_test_result(raw)
    assert parse_error.value.code == "dag_fixed_test_request_required"


def test_result_public_encode_enforces_real_envelope_limit_near_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _minimal_result()
    request_value = request()
    import fleet_core.workflow.dag_fixed_test_codec as codec

    # First pass through the public encoder with a real, fully legal result,
    # then tighten the same outer-envelope limit by one byte and verify that
    # the public path rejects the complete payload (rather than only a helper).
    raw = encode_dag_fixed_test_result(result, request=request_value)
    outer_size = len(codec._wire_bytes({"command_id": result.command_id,
                                        "state": "succeeded", "result": result.payload()}))
    assert len(raw) <= outer_size < 65536
    monkeypatch.setattr(codec, "MAX_COMMAND_RESULT_BYTES", outer_size - 1)
    with pytest.raises(DagFixedTestContractError) as error:
        encode_dag_fixed_test_result(result, request=request_value)
    assert error.value.code == "dag_fixed_test_result_too_large"


def test_result_public_encode_uses_actual_ascii_envelope_boundary() -> None:
    # The Node receipt uses ensure_ascii=True.  A Unicode interpreter path and
    # legal JUnit comment padding therefore exercise the real wire-size edge,
    # including the outer command envelope and terminal proof.
    argv0 = "/" + "测" * 4095
    request_value = request()
    fitting = _minimal_result(junit_padding=27375, argv0=argv0)
    fitting_payload = fitting.payload()
    fitting_outer = json.dumps(
        {"command_id": fitting.command_id, "state": "succeeded", "result": fitting_payload},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False,
    ).encode("utf-8")
    assert len(fitting_outer) <= 65536
    fitting_raw = encode_dag_fixed_test_result(fitting, request=request_value)
    assert fitting_raw == fitting.canonical_bytes
    assert parse_dag_fixed_test_result(fitting_raw, request=request_value) == fitting

    oversized = _minimal_result(junit_padding=27400, argv0=argv0)
    oversized_outer = json.dumps(
        {"command_id": oversized.command_id, "state": "succeeded", "result": oversized.payload()},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False,
    ).encode("utf-8")
    assert len(oversized_outer) > 65536
    with pytest.raises(DagFixedTestContractError) as error:
        encode_dag_fixed_test_result(oversized, request=request_value)
    assert error.value.code == "dag_fixed_test_result_too_large"
    with pytest.raises(DagFixedTestContractError) as parse_error:
        parse_dag_fixed_test_result(oversized.canonical_bytes, request=request_value)
    assert parse_error.value.code == "dag_fixed_test_result_too_large"


def test_result_report_revision_validator_errors_are_contract_errors() -> None:
    result = _minimal_result()
    report = json.loads(result.test_result.raw_report)
    report["source_revision"]["base_commit"] = "bad"
    raw_report = canonical_json(report)
    nested = dataclasses.replace(result.test_result, raw_report=raw_report,
                                 report_hash=hashlib.sha256(raw_report).hexdigest())
    with pytest.raises(DagFixedTestContractError) as error:
        dataclasses.replace(result, test_result=nested)
    assert error.value.code == "invalid_source_revision"


def _minimal_result(*, junit_padding: int = 0, argv0: str = "/usr/bin/python3") -> DagFixedTestResult:
    # The full result fixture is intentionally shared with the round-trip test.
    req = request()
    source = req.source_revision
    nested = remote_result(req, passed=True, junit_padding=junit_padding, argv0=argv0)
    fields = {"command_id": remote_test_command_id(req.dispatch_token), "context_digest": req.context_digest,
        "workflow_id": req.workflow_id, "step_key": req.step_key, "generation": req.generation,
        "dispatch_token": req.dispatch_token, "binding_digest": req.binding_digest, "node_id": "node-a",
        "node_boot_id": req.node_boot_id, "physical_resource_key": req.physical_resource_key,
        "qualification_digest": req.qualification_digest, "producer_pins_digest": req.producer_pins_digest,
        "source_revision_digest": canonical_digest(revision_payload(source)),
        "subject_digest": req.subject_digest, "architecture_revision": req.architecture_revision,
        "test_result": nested}
    digest = hashlib.sha256(canonical_json(_serialize_result_without_proof(fields))).hexdigest()
    proof = DagFixedTestTerminalProof(1, fields["command_id"], "5" * 64, "6" * 64,
        req.context_digest, req.dispatch_token, "node-a", req.node_boot_id, req.physical_resource_key,
        req.qualification_digest, digest, "completed", (ArtifactReference("closed-a", "7" * 64, 32),),
        req.architecture_revision, 0, 0)
    return DagFixedTestResult(**fields, terminal_proof=proof)


def remote_result(req: DagFixedTestRequest, *, passed: bool,
                  junit_padding: int = 0, argv0: str = "/usr/bin/python3") -> RemoteTestResult:
    node_id = "node-a"
    executor_id = "remote-test-" + hashlib.sha256(node_id.encode()).hexdigest()
    junit = ((b'<testsuite tests="1"><testcase name="pass"/><!--' + b'x' * junit_padding + b'--></testsuite>') if passed else
        b'<testsuite tests="1" failures="1"><testcase name="fail"><failure/></testcase></testsuite>')
    recipe_argv = (argv0, *CODING_DELIVERY_TEST_RECIPE.argv[1:])
    environment = canonical_json({"scope": "adapter_host", "os": "Linux", "architecture": "x86_64",
        "python_version": "3.13", "backend": "tools.platform.backends.sandbox.SandboxBackend",
        "recipe_argv_sha256": canonical_digest(list(recipe_argv)), "launcher_sha256": "4" * 64})
    raw_report = canonical_json({
        "schema_version": 1,
        "source_revision": revision_payload(req.source_revision),
        "subject_digest": req.subject_digest,
        "recipe": {"id": REMOTE_TEST_RECIPE, "revision": REMOTE_TEST_REVISION},
        "executor_id": executor_id,
        "exit_code": 0 if passed else 1,
        "timed_out": False,
        "passed": passed,
        "junit_sha256": hashlib.sha256(junit).hexdigest(),
        "error_code": None if passed else "process_failed",
        "output_truncated": False,
        "environment": json.loads(environment),
    })
    return RemoteTestResult(executor_id, passed, 0 if passed else 1, False,
        hashlib.sha256(raw_report).hexdigest(), raw_report, junit, environment, recipe_argv)


def test_terminal_payload_has_no_mutable_objects_and_exact_schemas() -> None:
    result = _minimal_result()
    payload = result.payload()
    payload["terminal_proof"]["provider_tokens"] = 99
    assert result.terminal_proof.provider_tokens == 0
    request_payload = request().payload()
    original_request = request()
    request_payload["producer_pins_digest"] = "x"
    assert original_request.producer_pins_digest == request().producer_pins_digest
    assert set(result.payload()) == {
        "schema_version", "protocol", "command_id", "context_digest", "workflow_id", "step_key",
        "generation", "dispatch_token", "binding_digest", "node_id", "node_boot_id",
        "physical_resource_key", "qualification_digest", "producer_pins_digest",
        "source_revision_digest", "subject_digest", "architecture_revision", "test_result",
        "terminal_proof",
    }
    assert "recipe_id" not in result.payload() and "recipe_revision" not in result.payload()
    assert parse_dag_fixed_test_result(encode_dag_fixed_test_result(result, request=request()),
                                       request=request()) == result


def _fields(value: object) -> dict[str, object]:
    return {field.name: getattr(value, field.name) for field in dataclasses.fields(value)}


def _replace_result(result: DagFixedTestResult, **changes) -> DagFixedTestResult:
    fields = _fields(result)
    proof = fields.pop("terminal_proof")
    fields.update(changes)
    digest = hashlib.sha256(canonical_json(_serialize_result_without_proof(fields))).hexdigest()
    proof = dataclasses.replace(proof, node_id=fields["node_id"], execution_result_digest=digest)
    return DagFixedTestResult(**fields, terminal_proof=proof)


def test_result_cannot_rebind_node_with_self_consistent_report_and_proof() -> None:
    original = _minimal_result()
    report = json.loads(original.test_result.raw_report)
    executor = "remote-test-" + hashlib.sha256(b"node-b").hexdigest()
    report["executor_id"] = executor
    raw = canonical_json(report)
    nested = dataclasses.replace(original.test_result, executor_id=executor,
        raw_report=raw, report_hash=hashlib.sha256(raw).hexdigest())
    rebound = _replace_result(original, node_id="node-b", test_result=nested)
    with pytest.raises(DagFixedTestContractError, match="dag_fixed_test_result_request_conflict"):
        encode_dag_fixed_test_result(rebound, request=request())
    with pytest.raises(DagFixedTestContractError, match="dag_fixed_test_result_request_conflict"):
        parse_dag_fixed_test_result(canonical_json(rebound.payload()), request=request())


@pytest.mark.parametrize(("factory", "boundary"), [
    (factory, boundary)
    for factory in (receive_receipt, fixed_input, registration, lambda: qualification().resource_limits,
                    qualification, unadmitted, admitted, request, _minimal_result,
                    lambda: _minimal_result().terminal_proof)
    for boundary in ("payload", "canonical_bytes")
    if boundary == "payload" or hasattr(type(factory()), "canonical_bytes")
])
def test_public_contract_exports_reject_missing_frozen_slots(factory, boundary: str) -> None:
    original = factory()
    for field in dataclasses.fields(original):
        broken = factory()
        object.__delattr__(broken, field.name)
        with pytest.raises(DagFixedTestContractError):
            if boundary == "payload":
                broken.payload()
            else:
                _ = broken.canonical_bytes


@pytest.mark.parametrize("boundary", ["encode", "payload", "canonical_bytes"])
def test_request_public_boundaries_revalidate_after_frozen_mutation(boundary: str) -> None:
    broken = request()
    object.__setattr__(broken, "generation", True)
    with pytest.raises(DagFixedTestContractError):
        if boundary == "encode":
            encode_dag_fixed_test_request(broken)
        elif boundary == "payload":
            broken.payload()
        else:
            _ = broken.canonical_bytes


@pytest.mark.parametrize("field", [field.name for field in dataclasses.fields(RemoteTestResult)])
def test_result_encode_rejects_missing_nested_frozen_slots(field: str) -> None:
    broken = _minimal_result()
    object.__delattr__(broken.test_result, field)
    with pytest.raises(DagFixedTestContractError):
        encode_dag_fixed_test_result(broken, request=request())


@pytest.mark.parametrize("field", [field.name for field in dataclasses.fields(DagFixedTestTerminalProof)])
def test_result_encode_rejects_missing_nested_terminal_proof_slots(field: str) -> None:
    broken = _minimal_result()
    object.__delattr__(broken.terminal_proof, field)
    with pytest.raises(DagFixedTestContractError):
        encode_dag_fixed_test_result(broken, request=request())


@pytest.mark.parametrize("field,value", [("raw_report", b""), ("junit", b""), ("environment", b""),
                                        ("recipe_argv", ["/usr/bin/python3"]), ("passed", 1), ("exit_code", True)])
def test_result_public_payload_revalidates_nested_remote_result(field: str, value: object) -> None:
    broken = _minimal_result()
    object.__setattr__(broken.test_result, field, value)
    with pytest.raises(DagFixedTestContractError):
        broken.payload()


def test_unhashable_terminal_reason_is_a_typed_contract_error() -> None:
    original = _minimal_result().terminal_proof
    fields = _fields(original)
    fields["terminal_reason"] = []
    with pytest.raises(DagFixedTestContractError):
        DagFixedTestTerminalProof(**fields)


@pytest.mark.parametrize("field", [field.name for field in dataclasses.fields(DagFixedTestRequest)])
def test_request_encode_rejects_missing_outer_frozen_slots(field: str) -> None:
    broken = request()
    object.__delattr__(broken, field)
    with pytest.raises(DagFixedTestContractError):
        encode_dag_fixed_test_request(broken)


@pytest.mark.parametrize("field", [field.name for field in dataclasses.fields(DagFixedTestResult)])
def test_result_encode_rejects_missing_outer_frozen_slots(field: str) -> None:
    broken = _minimal_result()
    object.__delattr__(broken, field)
    with pytest.raises(DagFixedTestContractError):
        encode_dag_fixed_test_result(broken, request=request())


@pytest.mark.parametrize("field", [field.name for field in dataclasses.fields(DagAdmittedTestContext)])
def test_request_from_context_rejects_missing_frozen_context_slots(field: str) -> None:
    broken = admitted()
    object.__delattr__(broken, field)
    with pytest.raises(DagFixedTestContractError):
        DagFixedTestRequest.from_context(broken)


@pytest.mark.parametrize("field", [field.name for field in dataclasses.fields(DagFixedTestRequest)])
def test_result_parse_rejects_request_missing_outer_frozen_slot(field: str) -> None:
    request_value = request()
    raw = encode_dag_fixed_test_result(_minimal_result(), request=request_value)
    object.__delattr__(request_value, field)
    with pytest.raises(DagFixedTestContractError):
        parse_dag_fixed_test_result(raw, request=request_value)
