"""Durable publication lineage for a retained schema-2 fixed-test claim.

The lineage value associates one closure publication attempt with the exact
command and DAG binding that was admitted by ``NodeJournal``.  It is a
replay fence and provenance record only.  It does not attest to physical
closure, release authority, settlement, or zero provider usage.

Construction validates a bounded canonical value.  ``NodeJournal`` remains
the authority that may persist it: the original opaque first claim must be
consumed by the same journal instance while that command's execution fence is
held and its durable row is still running.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal

from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json, validate_reference
from fleet_core.workflow.json import decode_snapshot
from platform_schema import validate_id

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MAX_BYTES = 16 * 1024
_MAX_SAFE_INTEGER = 9007199254740991
_TYPE = "dag-fixed-test-closure-publication-lineage"


class DagFixedTestLineageError(ValueError):
    """Malformed or conflicting publication lineage."""


def _invalid(code: str) -> None:
    raise DagFixedTestLineageError(code)


def _reference(value: object, code: str = "invalid_dag_fixed_test_lineage_reference") -> str:
    if type(value) is not str:
        _invalid(code)
    try:
        return validate_reference(value)
    except WorkflowValidationError as exc:
        raise DagFixedTestLineageError(code) from exc


def _digest(value: object, code: str = "invalid_dag_fixed_test_lineage_digest") -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        _invalid(code)
    return value


def _identifier(value: object, code: str = "invalid_dag_fixed_test_lineage_id") -> str:
    if type(value) is not str:
        _invalid(code)
    try:
        return validate_id(value, "lineage_identifier")
    except (TypeError, ValueError) as exc:
        raise DagFixedTestLineageError(code) from exc


def _canonical(payload: object) -> bytes:
    try:
        raw = canonical_json(payload)
    except WorkflowValidationError as exc:
        raise DagFixedTestLineageError("invalid_dag_fixed_test_lineage_json") from exc
    if len(raw) > _MAX_BYTES:
        _invalid("dag_fixed_test_lineage_too_large")
    return raw


@dataclass(frozen=True, slots=True)
class DagFixedTestClosurePublicationLineage:
    """One immutable closure publication attempt bound to one DAG command."""

    schema_version: Literal[1]
    lineage_type: Literal["dag-fixed-test-closure-publication-lineage"]
    command_id: str
    command_digest: str
    args_hash: str
    context_digest: str
    binding_digest: str
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    qualification_digest: str
    execution_result_digest: str
    publication_state: Literal["published", "unknown"]
    artifact_id: str | None = None
    artifact_digest: str | None = None
    artifact_size: int | None = None
    source_receipt_digest: str | None = None
    error_code: str | None = None

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 1:
            _invalid("invalid_dag_fixed_test_lineage_version")
        if type(self.lineage_type) is not str or self.lineage_type != _TYPE:
            _invalid("invalid_dag_fixed_test_lineage_type")
        _reference(self.command_id)
        for value in (
            self.command_digest, self.args_hash, self.context_digest,
            self.binding_digest, self.physical_resource_key,
            self.qualification_digest, self.execution_result_digest,
        ):
            _digest(value)
        _identifier(self.node_id)
        _identifier(self.node_boot_id)
        if self.publication_state not in {"published", "unknown"}:
            _invalid("invalid_dag_fixed_test_lineage_state")
        if self.publication_state == "published":
            if (self.artifact_id is None or self.artifact_digest is None
                    or type(self.artifact_size) is not int):
                _invalid("invalid_dag_fixed_test_lineage_artifact")
            _identifier(self.artifact_id, "invalid_dag_fixed_test_lineage_artifact")
            _digest(self.artifact_digest, "invalid_dag_fixed_test_lineage_artifact")
            if not 0 <= self.artifact_size <= _MAX_SAFE_INTEGER:
                _invalid("invalid_dag_fixed_test_lineage_artifact")
            if self.error_code is not None:
                _invalid("invalid_dag_fixed_test_lineage_error")
        else:
            if any(value is not None for value in
                   (self.artifact_id, self.artifact_digest, self.artifact_size)):
                _invalid("invalid_dag_fixed_test_lineage_artifact")
            if (type(self.error_code) is not str or not self.error_code
                    or len(self.error_code) > 96):
                _invalid("invalid_dag_fixed_test_lineage_error")
        if self.source_receipt_digest is not None:
            _digest(self.source_receipt_digest,
                    "invalid_dag_fixed_test_lineage_source_receipt")
        _canonical(self._payload())

    def _payload(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "lineage_type": self.lineage_type,
            "command_id": self.command_id,
            "command_digest": self.command_digest,
            "args_hash": self.args_hash,
            "context_digest": self.context_digest,
            "binding_digest": self.binding_digest,
            "node_id": self.node_id,
            "node_boot_id": self.node_boot_id,
            "physical_resource_key": self.physical_resource_key,
            "qualification_digest": self.qualification_digest,
            "execution_result_digest": self.execution_result_digest,
            "publication_state": self.publication_state,
            "artifact_id": self.artifact_id,
            "artifact_digest": self.artifact_digest,
            "artifact_size": self.artifact_size,
            "source_receipt_digest": self.source_receipt_digest,
            "error_code": self.error_code,
        }

    def payload(self) -> dict[str, object]:
        self.__post_init__()
        return self._payload()

    @property
    def canonical_bytes(self) -> bytes:
        return _canonical(self.payload())

    @property
    def lineage_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()

    @classmethod
    def parse(cls, raw: bytes) -> DagFixedTestClosurePublicationLineage:
        if type(raw) is not bytes or not 1 <= len(raw) <= _MAX_BYTES:
            _invalid("invalid_dag_fixed_test_lineage")
        try:
            payload = decode_snapshot(raw, max_bytes=_MAX_BYTES)
            if type(payload) is not dict:
                _invalid("invalid_dag_fixed_test_lineage")
            expected = {
                "schema_version", "lineage_type", "command_id", "command_digest",
                "args_hash", "context_digest", "binding_digest", "node_id",
                "node_boot_id", "physical_resource_key", "qualification_digest",
                "execution_result_digest", "publication_state", "artifact_id",
                "artifact_digest", "artifact_size", "source_receipt_digest", "error_code",
            }
            if set(payload) != expected:
                _invalid("invalid_dag_fixed_test_lineage")
            value = cls(**payload)
            if value.canonical_bytes != raw:
                _invalid("invalid_dag_fixed_test_lineage")
            return value
        except DagFixedTestLineageError:
            raise
        except (TypeError, ValueError, KeyError, UnicodeError, WorkflowValidationError) as exc:
            raise DagFixedTestLineageError("invalid_dag_fixed_test_lineage") from exc


__all__ = ["DagFixedTestClosurePublicationLineage", "DagFixedTestLineageError"]
