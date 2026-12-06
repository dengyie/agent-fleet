"""Canonical and fail-closed checks for Node closure publication lineage."""
from __future__ import annotations

import dataclasses

import pytest

from fleet_core.workflow.dag_fixed_test_lineage import (
    DagFixedTestClosurePublicationLineage,
    DagFixedTestLineageError,
)


def _lineage(**changes):
    values = {
        "schema_version": 1,
        "lineage_type": "dag-fixed-test-closure-publication-lineage",
        "command_id": "command-1",
        "command_digest": "a" * 64,
        "args_hash": "b" * 64,
        "context_digest": "c" * 64,
        "binding_digest": "d" * 64,
        "node_id": "node-1",
        "node_boot_id": "boot-1",
        "physical_resource_key": "e" * 64,
        "qualification_digest": "f" * 64,
        "execution_result_digest": "1" * 64,
        "publication_state": "published",
        "artifact_id": "artifact-1",
        "artifact_digest": "2" * 64,
        "artifact_size": 42,
        "source_receipt_digest": None,
        "error_code": None,
    }
    values.update(changes)
    return DagFixedTestClosurePublicationLineage(**values)


def test_lineage_round_trips_only_canonical_bytes() -> None:
    value = _lineage(source_receipt_digest="3" * 64)
    assert DagFixedTestClosurePublicationLineage.parse(value.canonical_bytes) == value
    with pytest.raises(DagFixedTestLineageError):
        DagFixedTestClosurePublicationLineage.parse(value.canonical_bytes + b" ")


def test_unknown_publication_cannot_carry_artifact_or_omit_reason() -> None:
    with pytest.raises(DagFixedTestLineageError, match="artifact"):
        _lineage(publication_state="unknown", artifact_id="artifact-1",
                 artifact_digest=None, artifact_size=None, error_code="closure_unknown")
    with pytest.raises(DagFixedTestLineageError, match="error"):
        _lineage(publication_state="unknown", artifact_id=None,
                 artifact_digest=None, artifact_size=None, error_code=None)


def test_lineage_copy_with_changed_binding_is_a_distinct_value() -> None:
    original = _lineage()
    changed = dataclasses.replace(original, execution_result_digest="4" * 64)
    assert changed.lineage_digest != original.lineage_digest
    assert changed.command_id == original.command_id
