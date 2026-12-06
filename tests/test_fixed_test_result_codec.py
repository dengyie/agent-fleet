"""Explicit schema-2 fixed-test result envelope, preserving schema-1."""
from __future__ import annotations

import hashlib
import json
from dataclasses import fields, replace

import pytest

from fleet_core.remote_workflow_test import (
    REMOTE_TEST_RECIPE,
    REMOTE_TEST_REVISION,
    RemoteTestError,
    RemoteTestResult,
    remote_test_executor_id,
)
from fleet_core.workflow.fixed_test_result_codec import (
    FixedTestResultCodecError,
    encode_fixed_test_result_v2,
    encode_fixed_test_result_v2_bytes,
    parse_fixed_test_result_v2,
    parse_fixed_test_result_v2_bytes,
)
from fleet_core.workflow.fixed_test_terminal_proof import FixedTestTerminalProof
from fleet_core.workflow.identity import canonical_digest, canonical_json
from fleet_core.workflow.validators import CODING_DELIVERY_TEST_RECIPE


def _result(*, passed: bool = True, argv0: str = "/usr/bin/python3", junit_padding: int = 0) -> RemoteTestResult:
    case = b'<testcase name="ok"/>' if passed else b'<testcase name="bad"><failure/></testcase>'
    junit = b'<testsuite tests="1">' + case + b'<!--' + b'x' * junit_padding + b'--></testsuite>'
    argv = (argv0, *CODING_DELIVERY_TEST_RECIPE.argv[1:])
    environment = canonical_json({"scope": "adapter_host", "os": "Linux", "architecture": "x86_64",
        "python_version": "3.14", "backend": "fleet_core.backends.sandbox.SandboxBackend",
        "recipe_argv_sha256": canonical_digest(list(argv)), "launcher_sha256": "4" * 64})
    raw_report = canonical_json({"schema_version": 1,
        "source_revision": {"repository_id": "repo-a", "base_commit": "1" * 40,
                             "head_commit": "2" * 40, "tree_id": "3" * 40},
        "subject_digest": "1" * 64,
        "recipe": {"id": REMOTE_TEST_RECIPE, "revision": REMOTE_TEST_REVISION},
        "executor_id": remote_test_executor_id("node-a"), "exit_code": 0 if passed else 1,
        "timed_out": False, "passed": passed, "junit_sha256": hashlib.sha256(junit).hexdigest(),
        "error_code": None if passed else "process_failed", "output_truncated": False, "environment": json.loads(environment)})
    return RemoteTestResult(remote_test_executor_id("node-a"), passed, 0 if passed else 1, False,
        hashlib.sha256(raw_report).hexdigest(), raw_report, junit, environment, argv)


def _proof(result: RemoteTestResult) -> FixedTestTerminalProof:
    report = json.loads(result.raw_report)
    return FixedTestTerminalProof("workflow-test-" + "c" * 64, "b" * 64, "workflow-a", "test", 1, "c" * 64,
        "wf-run-" + "c" * 64, "node-a", "boot-a", "worker-a", "d" * 64, "e" * 64,
        canonical_digest(report["source_revision"]), report["subject_digest"], REMOTE_TEST_RECIPE,
        REMOTE_TEST_REVISION, result.report_hash, hashlib.sha256(result.junit).hexdigest(),
        "2" * 64, "scope-a", "3" * 64, "4" * 64)


def test_schema_2_round_trip_is_explicit_and_canonical() -> None:
    result = _result()
    proof = _proof(result)
    value = encode_fixed_test_result_v2(result, proof)
    assert value["schema_version"] == 2
    assert set(value) == set(result.payload()) | {"terminal_proof"}
    raw = encode_fixed_test_result_v2_bytes(result, proof)
    assert parse_fixed_test_result_v2(value) == (result, proof)
    assert parse_fixed_test_result_v2_bytes(raw) == (result, proof)


def test_schema_1_parser_does_not_accept_schema_2_or_proof_field() -> None:
    result = _result()
    proof = _proof(result)
    value = encode_fixed_test_result_v2(result, proof)
    with pytest.raises(RemoteTestError):
        RemoteTestResult.parse(value)
    legacy = result.payload()
    assert "terminal_proof" not in legacy
    assert RemoteTestResult.parse(legacy) == result


@pytest.mark.parametrize("mutation,code", [
    ({"schema_version": 1}, "invalid_fixed_test_result_version"),
    ({"terminal_proof": {"extra": True}}, "invalid_fixed_test_terminal_proof"),
])
def test_schema_2_rejects_wrong_version_or_malformed_proof(mutation, code: str) -> None:
    result = _result()
    value = encode_fixed_test_result_v2(result, _proof(result))
    value.update(mutation)
    with pytest.raises(FixedTestResultCodecError) as error:
        parse_fixed_test_result_v2(value)
    assert error.value.code == code


def test_schema_2_rejects_proof_result_identity_mismatch() -> None:
    result = _result()
    proof = _proof(result)
    value = encode_fixed_test_result_v2(result, proof)
    value["terminal_proof"] = dict(value["terminal_proof"], report_hash="5" * 64)
    with pytest.raises(FixedTestResultCodecError) as error:
        parse_fixed_test_result_v2(value)
    assert error.value.code == "fixed_test_result_proof_report_conflict"


def test_schema_2_bytes_rejects_noncanonical_input_and_unknown_outer_field() -> None:
    result = _result()
    raw = encode_fixed_test_result_v2_bytes(result, _proof(result))
    value = json.loads(raw)
    value["unknown"] = True
    with pytest.raises(FixedTestResultCodecError) as error:
        parse_fixed_test_result_v2_bytes(canonical_json(value))
    assert error.value.code == "invalid_fixed_test_result_fields"
    with pytest.raises(FixedTestResultCodecError) as error:
        parse_fixed_test_result_v2_bytes(raw.replace(b"{", b"{ ", 1))
    assert error.value.code == "noncanonical_fixed_test_result"


def test_encode_revalidates_forged_remote_result_slots() -> None:
    result = _result()
    object.__setattr__(result, "passed", 1)
    with pytest.raises(FixedTestResultCodecError, match="invalid_remote_test_result"):
        encode_fixed_test_result_v2(result, _proof(_result()))


def test_proof_binds_executor_identity() -> None:
    result = _result()
    proof = dict(_proof(result).payload(), sandbox_scope_id="scope-a")
    proof["node_id"] = "node-b"
    with pytest.raises(FixedTestResultCodecError, match="fixed_test_result_proof_executor_conflict"):
        encode_fixed_test_result_v2(result, FixedTestTerminalProof.from_payload(proof))


def _payload(result: RemoteTestResult, proof: FixedTestTerminalProof) -> dict:
    return dict(result.payload(), schema_version=2, terminal_proof=proof.payload())


def _decode(boundary: str, result: RemoteTestResult, proof: FixedTestTerminalProof) -> None:
    if boundary == "encode":
        encode_fixed_test_result_v2(result, proof)
    elif boundary == "mapping":
        parse_fixed_test_result_v2(_payload(result, proof))
    else:
        parse_fixed_test_result_v2_bytes(canonical_json(_payload(result, proof)))


@pytest.mark.parametrize("passed", [True, False])
def test_complete_fixed_report_preserves_test_pass_or_failure(passed: bool) -> None:
    result = _result(passed=passed)
    proof = _proof(result)
    assert parse_fixed_test_result_v2_bytes(encode_fixed_test_result_v2_bytes(result, proof)) == (result, proof)


@pytest.mark.parametrize("boundary", ["encode", "mapping", "bytes"])
@pytest.mark.parametrize("change", [
    {"schema_version": True}, {"schema_version": 2}, {"unexpected": True},
    {"source_revision": {"repository_id": "repo-a", "base_commit": "1" * 40,
                         "head_commit": "invalid", "tree_id": "3" * 40}},
    {"source_revision": {"repository_id": "repo-a", "base_commit": "1" * 40,
                         "head_commit": "9" * 40, "tree_id": "3" * 40}},
    {"subject_digest": "9" * 64},
    {"recipe": {"id": "other", "revision": 1}},
    {"executor_id": remote_test_executor_id("node-b")},
    {"environment": {}}, {"junit_sha256": "0" * 64},
    {"passed": False}, {"timed_out": True}, {"exit_code": 1},
])
def test_schema_2_rejects_self_hashed_incomplete_or_conflicting_fixed_reports(boundary: str, change: dict) -> None:
    original = _result()
    raw = canonical_json(json.loads(original.raw_report) | change)
    result = replace(original, raw_report=raw, report_hash=hashlib.sha256(raw).hexdigest())
    proof = replace(_proof(original), report_hash=result.report_hash)
    with pytest.raises(FixedTestResultCodecError):
        _decode(boundary, result, proof)


@pytest.mark.parametrize("boundary", ["encode", "mapping", "bytes"])
@pytest.mark.parametrize("field", ["subject_digest", "source_revision_digest"])
def test_schema_2_binds_pinned_proof_subject_and_source_to_complete_report(boundary: str, field: str) -> None:
    result = _result()
    proof = replace(_proof(result), **{field: "9" * 64})
    with pytest.raises(FixedTestResultCodecError):
        _decode(boundary, result, proof)


@pytest.mark.parametrize("boundary", ["encode", "mapping", "bytes"])
@pytest.mark.parametrize("change", ["empty_report", "invalid_report_utf8", "environment", "junit", "recipe_argv"])
def test_schema_2_requires_complete_fixed_environment_junit_and_recipe(boundary: str, change: str) -> None:
    original = _result()
    report = json.loads(original.raw_report)
    junit, environment, argv = original.junit, original.environment, original.recipe_argv
    if change == "empty_report":
        raw = b"{}"
    elif change == "invalid_report_utf8":
        raw = b"\xff"
    else:
        if change == "environment":
            environment = canonical_json(json.loads(environment) | {"backend": "other.backend"})
            report["environment"] = json.loads(environment)
        elif change == "junit":
            junit = b'<testsuite><testcase name="failed"><failure/></testcase></testsuite>'
            report["junit_sha256"] = hashlib.sha256(junit).hexdigest()
        else:
            argv = ("/usr/bin/python3", "-c", "pass")
            environment = canonical_json(json.loads(environment) | {"recipe_argv_sha256": canonical_digest(list(argv))})
            report["environment"] = json.loads(environment)
        raw = canonical_json(report)
    result = replace(original, raw_report=raw, report_hash=hashlib.sha256(raw).hexdigest(),
        junit=junit, environment=environment, recipe_argv=argv)
    proof = replace(_proof(original), report_hash=result.report_hash, junit_sha256=hashlib.sha256(junit).hexdigest())
    with pytest.raises(FixedTestResultCodecError):
        _decode(boundary, result, proof)


@pytest.mark.parametrize("field", [field.name for field in fields(RemoteTestResult)])
def test_encode_rejects_missing_frozen_result_slots_with_typed_error(field: str) -> None:
    result = _result()
    proof = _proof(result)
    object.__delattr__(result, field)
    with pytest.raises(FixedTestResultCodecError):
        encode_fixed_test_result_v2(result, proof)


def _receipt_bytes(command_id: str, payload: dict) -> bytes:
    return json.dumps({"command_id": command_id, "state": "succeeded", "result": payload},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("utf-8")


def _near_limit_pair() -> tuple[RemoteTestResult, FixedTestTerminalProof]:
    # Fixed argv permits an absolute interpreter path chosen by the Node. The
    # Unicode path exposes the actual Node ensure_ascii receipt size boundary.
    lower, upper = 0, 32000
    while lower < upper:
        padding = (lower + upper + 1) // 2
        result = _result(argv0="/" + "测" * 4095, junit_padding=padding)
        proof = _proof(result)
        if len(_receipt_bytes(proof.command_id, _payload(result, proof))) <= 65536:
            lower = padding
        else:
            upper = padding - 1
    result = _result(argv0="/" + "测" * 4095, junit_padding=lower)
    return result, _proof(result)


def test_outer_limit_uses_real_deterministic_command_id_and_ascii_encoding() -> None:
    result, proof = _near_limit_pair()
    payload = _payload(result, proof)
    assert len(_receipt_bytes(proof.command_id, payload)) <= 65536
    assert len(_receipt_bytes("x" * 128, payload)) > 65536
    assert encode_fixed_test_result_v2(result, proof) == payload


def test_outer_limit_rejects_ascii_expansion_overflow() -> None:
    result, proof = _near_limit_pair()
    expanded = result.junit.replace(b'<!--', b'<!--' + b'x' * 64, 1)
    raw = canonical_json(json.loads(result.raw_report) | {"junit_sha256": hashlib.sha256(expanded).hexdigest()})
    result = replace(result, junit=expanded, raw_report=raw, report_hash=hashlib.sha256(raw).hexdigest())
    proof = replace(proof, report_hash=result.report_hash, junit_sha256=hashlib.sha256(expanded).hexdigest())
    payload = _payload(result, proof)
    assert len(canonical_json({"command_id": proof.command_id, "state": "succeeded", "result": payload})) <= 65536
    assert len(_receipt_bytes(proof.command_id, payload)) > 65536
    with pytest.raises(FixedTestResultCodecError, match="fixed_test_result_too_large"):
        encode_fixed_test_result_v2(result, proof)
