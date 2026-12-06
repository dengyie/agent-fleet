"""Negative contract for the legacy DTO-only settlement boundary.

The positive reader-24 path is covered by
``test_workflow_fixed_test_reader24_settlement.py``.  This fixture deliberately
has no authenticated Command, NodeJournal closure, publication barrier, or
prepared delivery, so settlement must refuse it before any SQL mutation.
"""
from __future__ import annotations

import sqlite3
import pytest

from test_workflow_repository import prepare_database

from fleet_core.remote_workflow_test import remote_test_command_id
from fleet_core.workflow.contract_types import ArtifactReference, CatalogRef
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestTerminalProof
from hub.domain.workflow_fixed_test_settlement import DagFixedTestUsageEvidence
from hub.infrastructure.workflow_fixed_test_settlement import (
    FixedTestSettlementRequest,
    WorkflowFixedTestSettlement,
)
from hub.infrastructure.workflow_repository import WorkflowRepositoryError

OWNER = "owner@example.test"
WORKSPACE = "workspace"
WORKFLOW = "dag-fixed-settlement-red"
STEP = "validate-source"
TOKEN = "a" * 64


def _evidence() -> DagFixedTestUsageEvidence:
    proof = DagFixedTestTerminalProof(
        1, remote_test_command_id(TOKEN), "b" * 64, "c" * 64, "d" * 64, TOKEN,
        "node-a", "boot-a", "e" * 64, "f" * 64, "1" * 64, "completed",
        (ArtifactReference("report", "2" * 64, 8),),
        CatalogRef("dag-fixed-test-no-provider", 1), 0, 0,
    )
    return DagFixedTestUsageEvidence(
        proof, "succeeded", True, True, True, 0, 0, 0, 0,
    )


def test_schema2_bare_dto_requires_authenticated_reader24_publication(tmp_path) -> None:
    """A typed proof alone cannot authorize zero settlement or release."""
    repository = prepare_database(tmp_path / "platform.db")
    settlement = WorkflowFixedTestSettlement(repository, enabled=True)
    request = FixedTestSettlementRequest(
        OWNER, WORKSPACE, WORKFLOW, STEP, 1, "d" * 64,
        remote_test_command_id(TOKEN), _evidence(),
    )
    connection = sqlite3.connect(repository.db_path, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(WorkflowRepositoryError) as error:
            settlement.settle_in_writer(connection, request, now=100.0)
        assert error.value.code == "dag_fixed_test_settlement_reader21_required"
    finally:
        connection.rollback()
        connection.close()
