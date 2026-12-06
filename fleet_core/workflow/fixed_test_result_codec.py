"""Explicit schema-2 fixed-test result envelope.

Schema 1 remains owned by :class:`RemoteTestResult`; this adapter gives the
future terminal-proof path a separate, exact wire shape without teaching the
legacy parser to accept or trust proof fields.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from fleet_core.remote_workflow_test import (
    REMOTE_TEST_RECIPE,
    REMOTE_TEST_REVISION,
    RemoteTestError,
    RemoteTestResult,
    remote_test_executor_id,
)
from fleet_core.workflow.contract_types import ArtifactReference, CodeRevisionReference
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.fixed_test_terminal_proof import (
    FixedTestProofError,
    FixedTestTerminalProof,
)
from fleet_core.workflow.identity import canonical_digest, canonical_json
from fleet_core.workflow.json import decode_snapshot
from fleet_core.workflow.remote_test_codec import decode_test_result
from fleet_core.workflow.validators import WorkflowValidatorError, revision_payload

_RESULT_FIELDS = frozenset({
    "schema_version", "recipe_id", "recipe_revision", "executor_id", "passed", "exit_code",
    "timed_out", "report_hash", "raw_report_b64", "junit_b64", "environment_b64", "recipe_argv",
    "terminal_proof",
})
_MAX_BYTES = 64 * 1024


class FixedTestResultCodecError(WorkflowValidationError):
    """Malformed or conflicting explicit schema-2 result."""


def _invalid(code: str) -> None:
    raise FixedTestResultCodecError(code)


def _legacy_payload(result: RemoteTestResult) -> dict[str, Any]:
    try:
        payload = result.payload()
    except RemoteTestError as exc:
        raise FixedTestResultCodecError(exc.code) from exc
    if type(payload) is not dict or payload.get("schema_version") != 1:
        _invalid("invalid_fixed_test_result")
    return payload


def _check_pair(result: RemoteTestResult, proof: FixedTestTerminalProof) -> None:
    if type(proof) is not FixedTestTerminalProof:
        _invalid("invalid_fixed_test_terminal_proof")
    try:
        _ = proof.canonical_bytes
    except FixedTestProofError as exc:
        raise FixedTestResultCodecError(exc.code) from exc
    if proof.report_hash != result.report_hash:
        _invalid("fixed_test_result_proof_report_conflict")
    if proof.junit_sha256 != hashlib.sha256(result.junit).hexdigest():
        _invalid("fixed_test_result_proof_junit_conflict")
    if proof.recipe_id != REMOTE_TEST_RECIPE or proof.recipe_revision != REMOTE_TEST_REVISION:
        _invalid("fixed_test_result_proof_recipe_conflict")
    if remote_test_executor_id(proof.node_id) != result.executor_id:
        _invalid("fixed_test_result_proof_executor_conflict")


def _check_report(result: RemoteTestResult, proof: FixedTestTerminalProof) -> None:
    """Check report consistency; original admission still owns source authority."""
    try:
        report = decode_snapshot(result.raw_report, max_bytes=8192)
        source = report.get("source_revision")
        if type(source) is not dict or set(source) != {"repository_id", "base_commit", "head_commit", "tree_id"}:
            _invalid("invalid_fixed_test_report")
        # The legacy report carries only these four code revision fields. This
        # inert bundle permits reuse of the original validator, but does not
        # attest the real source bundle or replace the original admission pin.
        revision = CodeRevisionReference(source["repository_id"], source["base_commit"],
            source["head_commit"], source["tree_id"], ArtifactReference("fixed-test-report-source", "0" * 64, 0))
        if canonical_digest(revision_payload(revision)) != proof.source_revision_digest:
            _invalid("fixed_test_result_proof_source_conflict")
        decode_test_result(_legacy_payload(result), revision=revision,
            subject_digest=proof.subject_digest, node_id=proof.node_id)
    except FixedTestResultCodecError:
        raise
    except (RemoteTestError, WorkflowValidatorError, WorkflowValidationError) as exc:
        raise FixedTestResultCodecError(exc.code) from exc
    except (AttributeError, TypeError, ValueError, KeyError) as exc:
        raise FixedTestResultCodecError("invalid_fixed_test_report") from exc


def _receipt_bytes(command_id: str, payload: dict[str, Any]) -> bytes:
    try:
        return json.dumps({"command_id": command_id, "state": "succeeded", "result": payload},
                          sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise FixedTestResultCodecError("invalid_fixed_test_result") from exc


def _check_outer_size(command_id: str, payload: dict[str, Any]) -> None:
    if len(_receipt_bytes(command_id, payload)) > _MAX_BYTES:
        _invalid("fixed_test_result_too_large")


def encode_fixed_test_result_v2(
    result: RemoteTestResult, proof: FixedTestTerminalProof,
) -> dict[str, Any]:
    """Build a schema-2 mapping without changing schema-1 result behavior."""
    if type(result) is not RemoteTestResult:
        _invalid("invalid_fixed_test_result")
    try:
        RemoteTestResult.__post_init__(result)
    except RemoteTestError as exc:
        raise FixedTestResultCodecError(exc.code) from exc
    except (AttributeError, TypeError, ValueError) as exc:
        raise FixedTestResultCodecError("invalid_fixed_test_result") from exc
    _check_pair(result, proof)
    _check_report(result, proof)
    payload = {**_legacy_payload(result), "schema_version": 2,
               "terminal_proof": proof.payload()}
    try:
        raw = canonical_json(payload)
    except WorkflowValidationError as exc:
        raise FixedTestResultCodecError(exc.code) from exc
    if len(raw) > _MAX_BYTES:
        _invalid("fixed_test_result_too_large")
    _check_outer_size(proof.command_id, payload)
    return payload


def encode_fixed_test_result_v2_bytes(
    result: RemoteTestResult, proof: FixedTestTerminalProof,
) -> bytes:
    payload = encode_fixed_test_result_v2(result, proof)
    try:
        raw = canonical_json(payload)
    except WorkflowValidationError as exc:
        raise FixedTestResultCodecError(exc.code) from exc
    if len(raw) > _MAX_BYTES:
        _invalid("fixed_test_result_too_large")
    _check_outer_size(proof.command_id, payload)
    return raw


def _parse_payload(value: object) -> tuple[RemoteTestResult, FixedTestTerminalProof]:
    if type(value) is not dict or set(value) != _RESULT_FIELDS:
        _invalid("invalid_fixed_test_result_fields")
    if (type(value["schema_version"]) is not int or value["schema_version"] != 2
            or value["recipe_id"] != REMOTE_TEST_RECIPE
            or type(value["recipe_revision"]) is not int
            or value["recipe_revision"] != REMOTE_TEST_REVISION):
        _invalid("invalid_fixed_test_result_version")
    nested = dict(value)
    nested.pop("terminal_proof")
    nested["schema_version"] = 1
    try:
        result = RemoteTestResult.parse(nested)
    except RemoteTestError as exc:
        raise FixedTestResultCodecError(exc.code) from exc
    if _legacy_payload(result) != nested:
        _invalid("noncanonical_fixed_test_result")
    try:
        proof = FixedTestTerminalProof.from_payload(value["terminal_proof"])
    except FixedTestProofError as exc:
        raise FixedTestResultCodecError("invalid_fixed_test_terminal_proof") from exc
    _check_pair(result, proof)
    _check_report(result, proof)
    _check_outer_size(proof.command_id, value)
    return result, proof


def parse_fixed_test_result_v2(value: object) -> tuple[RemoteTestResult, FixedTestTerminalProof]:
    result = _parse_payload(value)
    try:
        if canonical_json(encode_fixed_test_result_v2(*result)) != canonical_json(value):
            _invalid("noncanonical_fixed_test_result")
    except WorkflowValidationError as exc:
        raise FixedTestResultCodecError(exc.code) from exc
    return result


def parse_fixed_test_result_v2_bytes(raw: bytes) -> tuple[RemoteTestResult, FixedTestTerminalProof]:
    if type(raw) is not bytes or len(raw) > _MAX_BYTES:
        _invalid("fixed_test_result_too_large")
    try:
        value = decode_snapshot(raw, max_bytes=_MAX_BYTES)
    except WorkflowValidationError as exc:
        raise FixedTestResultCodecError(exc.code) from exc
    parsed = _parse_payload(value)
    _check_outer_size(parsed[1].command_id, value)
    try:
        if canonical_json(value) != raw:
            _invalid("noncanonical_fixed_test_result")
    except WorkflowValidationError as exc:
        raise FixedTestResultCodecError(exc.code) from exc
    return parsed


__all__ = [
    "FixedTestResultCodecError", "encode_fixed_test_result_v2", "encode_fixed_test_result_v2_bytes",
    "parse_fixed_test_result_v2", "parse_fixed_test_result_v2_bytes",
]
