"""Pure retained-authority provider lifecycle contract tests."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from fleet_core.workflow.dag_fixed_test_provider_lifecycle import (
    DagFixedTestProviderLifecycle,
    DagFixedTestProviderLifecycleError,
)


def _publication(state: str = "published", *, error_code: str | None = None):
    return SimpleNamespace(state=state, occupancy_retained=True, error_code=error_code)


def _prepared():
    lifecycle = DagFixedTestProviderLifecycle()
    authority = object()
    admission = SimpleNamespace(context_digest="context")
    lifecycle.prepare(authority=authority, admission=admission)
    return lifecycle, authority, admission


def _through_validation():
    lifecycle, authority, admission = _prepared()
    materialization = object()
    observation = object()
    result = object()
    lifecycle.verify_admission(authority=authority, admission=admission)
    lifecycle.open_materialize(authority=authority, materialization=materialization)
    lifecycle.seal_reobserve(authority=authority, materialization=materialization,
                             observation=observation)
    lifecycle.execute_once(authority=authority, result=result)
    lifecycle.validate_captured(authority=authority, result=result)
    return lifecycle, authority, materialization, result


def test_lifecycle_requires_the_complete_order_and_preserves_identity() -> None:
    lifecycle, authority, admission = _prepared()
    materialization = object()
    result = object()

    with pytest.raises(DagFixedTestProviderLifecycleError, match="requires_admission_verified"):
        lifecycle.open_materialize(authority=authority, materialization=materialization)
    lifecycle.verify_admission(authority=authority, admission=admission)
    lifecycle.open_materialize(authority=authority, materialization=materialization)
    with pytest.raises(DagFixedTestProviderLifecycleError, match="materialization_identity_conflict"):
        lifecycle.seal_reobserve(authority=authority, materialization=object(), observation=object())
    lifecycle.seal_reobserve(authority=authority, materialization=materialization, observation=object())
    lifecycle.execute_once(authority=authority, result=result)
    lifecycle.validate_captured(authority=authority, result=result)
    lifecycle.close(authority=authority, materialization=materialization)
    assert lifecycle.phase == "closed"
    assert lifecycle.outcome.state == "running"
    assert lifecycle.outcome.occupancy_retained is True


def test_copied_authority_and_admission_cannot_cross_provider_boundary() -> None:
    lifecycle, authority, admission = _prepared()
    copied_authority = object()
    copied_admission = SimpleNamespace(context_digest=admission.context_digest)
    with pytest.raises(DagFixedTestProviderLifecycleError, match="authority_identity_conflict"):
        lifecycle.verify_admission(authority=copied_authority, admission=admission)
    with pytest.raises(DagFixedTestProviderLifecycleError, match="admission_identity_conflict"):
        lifecycle.verify_admission(authority=authority, admission=copied_admission)
    assert lifecycle.phase == "prepared"


def test_execution_is_exactly_once_and_duplicate_calls_do_not_advance() -> None:
    lifecycle, authority, materialization, result = _through_validation()
    with pytest.raises(DagFixedTestProviderLifecycleError, match="issue_closure_requires_closed"):
        lifecycle.issue_closure(authority=authority, closure=object())
    # Closing is still the only valid transition after the failed call above.
    lifecycle.close(authority=authority, materialization=materialization)
    with pytest.raises(DagFixedTestProviderLifecycleError, match="close_requires_captured_validated"):
        lifecycle.close(authority=authority, materialization=materialization)
    with pytest.raises(DagFixedTestProviderLifecycleError, match="execute_once_requires_sealed_reobserved"):
        lifecycle.execute_once(authority=authority, result=object())
    assert lifecycle.phase == "closed"
    assert result is not None


def test_unknown_closure_keeps_occupancy_and_cannot_be_retried() -> None:
    lifecycle, authority, _materialization, result = _through_validation()
    lifecycle.close(authority=authority, materialization=_materialization)
    closure = object()
    lifecycle.issue_closure(authority=authority, closure=closure)
    lifecycle.publish(authority=authority, publication=_publication("unknown", error_code="reread_unknown"))
    assert lifecycle.phase == "unknown"
    assert lifecycle.outcome.state == "unknown"
    assert lifecycle.outcome.occupancy_retained is True
    assert lifecycle.outcome.error_code == "reread_unknown"
    with pytest.raises(DagFixedTestProviderLifecycleError, match="duplicate"):
        lifecycle.assemble(authority=authority, result=result)


def test_successful_publication_assembles_the_exact_validated_result() -> None:
    lifecycle, authority, _materialization, result = _through_validation()
    lifecycle.close(authority=authority, materialization=_materialization)
    lifecycle.issue_closure(authority=authority, closure=object())
    lifecycle.publish(authority=authority, publication=_publication())
    terminal = lifecycle.assemble(authority=authority, result=result)
    assert terminal is result
    assert lifecycle.phase == "completed"
    assert lifecycle.outcome.state == "completed"
    assert lifecycle.outcome.result is result


def test_missing_authority_or_materialization_does_not_create_a_running_claim() -> None:
    lifecycle = DagFixedTestProviderLifecycle()
    with pytest.raises(DagFixedTestProviderLifecycleError, match="authority_unavailable"):
        lifecycle.prepare(authority=None, admission=object())
    assert lifecycle.phase == "created"
    authority, admission = object(), object()
    lifecycle.prepare(authority=authority, admission=admission)
    lifecycle.verify_admission(authority=authority, admission=admission)
    with pytest.raises(DagFixedTestProviderLifecycleError, match="materialization_unavailable"):
        lifecycle.open_materialize(authority=authority, materialization=None)
    assert lifecycle.phase == "admission_verified"
