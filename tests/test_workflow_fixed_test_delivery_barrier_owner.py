"""Prepared publications stay with the owner of their held artifact barrier."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os

import pytest
from test_workflow_fixed_test_delivery_authority import (
    _delivery_candidate,
    _publication_snapshot,
)

from hub.infrastructure.workflow_repository import WorkflowRepositoryError


@pytest.mark.parametrize("operation", ["publish", "verify"])
def test_prepared_publication_refuses_another_thread_before_sql(tmp_path, operation):
    candidate = _delivery_candidate(tmp_path)
    try:
        with candidate.consumer.prepare_publication(candidate.delivery_request) as prepared:
            if operation == "verify":
                with candidate.value.workflows.transaction() as connection:
                    candidate.consumer.publish_in_writer(connection, candidate.delivery_request,
                        prepared=prepared, now=candidate.value.clock())

            def use_from_worker():
                with candidate.value.workflows.transaction() as connection:
                    before = _publication_snapshot(candidate, connection)
                    statements = []
                    connection.set_trace_callback(statements.append)
                    with pytest.raises(WorkflowRepositoryError, match="barrier_required"):
                        if operation == "publish":
                            candidate.consumer.publish_in_writer(connection, candidate.delivery_request,
                                prepared=prepared, now=candidate.value.clock())
                        else:
                            candidate.consumer.verify_published_in_writer(connection, prepared)
                    connection.set_trace_callback(None)
                    assert not any(statement.lstrip().upper().startswith((
                        "SELECT", "INSERT", "UPDATE", "DELETE")) for statement in statements)
                    assert _publication_snapshot(candidate, connection) == before

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(use_from_worker).result(timeout=10)
    finally:
        candidate.value.runtime.close_all()


@pytest.mark.parametrize("operation", ["publish", "verify"])
def test_prepared_publication_refuses_process_identity_drift_before_sql(tmp_path, operation, monkeypatch):
    """A deterministic owner guard probe, not a live fork qualification."""
    candidate = _delivery_candidate(tmp_path)
    try:
        with candidate.consumer.prepare_publication(candidate.delivery_request) as prepared:
            if operation == "verify":
                with candidate.value.workflows.transaction() as connection:
                    candidate.consumer.publish_in_writer(connection, candidate.delivery_request,
                        prepared=prepared, now=candidate.value.clock())
            with candidate.value.workflows.transaction() as connection:
                before = _publication_snapshot(candidate, connection)
                statements = []
                connection.set_trace_callback(statements.append)
                monkeypatch.setattr(prepared._lease, "owner_process_id", os.getpid() + 1)
                with pytest.raises(WorkflowRepositoryError, match="barrier_required"):
                    if operation == "publish":
                        candidate.consumer.publish_in_writer(connection, candidate.delivery_request,
                            prepared=prepared, now=candidate.value.clock())
                    else:
                        candidate.consumer.verify_published_in_writer(connection, prepared)
                connection.set_trace_callback(None)
                assert statements == []
                assert _publication_snapshot(candidate, connection) == before
    finally:
        candidate.value.runtime.close_all()
