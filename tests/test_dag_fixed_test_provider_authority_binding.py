"""Pure provider caller binding; no provider, Linux or settlement I/O."""
from __future__ import annotations

import pytest

from fleet_core.workflow.dag_fixed_test_provider_authority_binding import (
    DagFixedTestProviderAuthorityBinding,
    DagFixedTestProviderAuthorityBindingError,
)
from fleet_core.workflow.dag_fixed_test_provider_lifecycle import (
    DagFixedTestProviderLifecycle,
)


def through_materialization() -> tuple[DagFixedTestProviderAuthorityBinding, object, object, object, object]:
    lifecycle = DagFixedTestProviderLifecycle()
    binding = DagFixedTestProviderAuthorityBinding(lifecycle)
    authority, admission, receipt, handle = object(), object(), object(), object()
    binding.prepare(authority=authority, admission=admission)
    binding.verify_admission(authority=authority, admission=admission)
    binding.open_materialization(authority=authority, source_receipt=receipt, materialization_handle=handle)
    binding.record_materialized(authority=authority, source_receipt=receipt, materialization_handle=handle,
                                entries=("pkg/test.py",))
    binding.close_materialization(authority=authority, source_receipt=receipt, materialization_handle=handle)
    return binding, authority, receipt, handle, admission


def through_capture() -> tuple[DagFixedTestProviderAuthorityBinding, object, object, object, object]:
    binding, authority, receipt, handle, _admission = through_materialization()
    binding.seal_reobserve(authority=authority, source_receipt=receipt, materialization_handle=handle,
                           observation=object())
    result = object()
    binding.execute_once(authority=authority, result=result)
    binding.validate_captured(authority=authority, result=result)
    return binding, authority, receipt, handle, result


def test_binding_requires_close_before_seal_and_preserves_exact_source_identity() -> None:
    lifecycle = DagFixedTestProviderLifecycle()
    binding = DagFixedTestProviderAuthorityBinding(lifecycle)
    authority, admission, receipt, handle = object(), object(), object(), object()
    binding.prepare(authority=authority, admission=admission)
    binding.verify_admission(authority=authority, admission=admission)
    binding.open_materialization(authority=authority, source_receipt=receipt, materialization_handle=handle)
    with pytest.raises(DagFixedTestProviderAuthorityBindingError, match="requires_materialization_closed"):
        binding.seal_reobserve(authority=authority, source_receipt=receipt, materialization_handle=handle,
                               observation=object())
    binding.record_materialized(authority=authority, source_receipt=receipt, materialization_handle=handle,
                                entries=("a.py",))
    with pytest.raises(DagFixedTestProviderAuthorityBindingError, match="source_receipt_identity_conflict"):
        binding.close_materialization(authority=authority, source_receipt=object(), materialization_handle=handle)
    assert binding.phase == "materialized"
    binding.close_materialization(authority=authority, source_receipt=receipt, materialization_handle=handle)
    assert binding.phase == "materialization_closed"


def test_binding_rejects_copied_handle_and_unsorted_or_empty_entries() -> None:
    binding, authority, receipt, handle, _admission = through_materialization()
    with pytest.raises(DagFixedTestProviderAuthorityBindingError, match="materialization_identity_conflict"):
        binding.seal_reobserve(authority=authority, source_receipt=receipt, materialization_handle=object(),
                               observation=object())
    assert binding.phase == "materialization_closed"

    lifecycle = DagFixedTestProviderLifecycle()
    second = DagFixedTestProviderAuthorityBinding(lifecycle)
    second.prepare(authority=authority, admission=object())
    second.verify_admission(authority=authority, admission=second._admission)
    second.open_materialization(authority=authority, source_receipt=receipt, materialization_handle=handle)
    with pytest.raises(DagFixedTestProviderAuthorityBindingError, match="source_entries_invalid"):
        second.record_materialized(authority=authority, source_receipt=receipt, materialization_handle=handle,
                                   entries=("z.py", "a.py"))


def test_binding_requires_original_authority_and_admission() -> None:
    lifecycle = DagFixedTestProviderLifecycle()
    binding = DagFixedTestProviderAuthorityBinding(lifecycle)
    authority, admission = object(), object()
    binding.prepare(authority=authority, admission=admission)
    with pytest.raises(DagFixedTestProviderAuthorityBindingError, match="authority_identity_conflict"):
        binding.verify_admission(authority=object(), admission=admission)
    assert binding.phase == "prepared"
    with pytest.raises(DagFixedTestProviderAuthorityBindingError, match="admission_identity_conflict"):
        binding.verify_admission(authority=authority, admission=object())
    assert binding.phase == "prepared"
    binding.verify_admission(authority=authority, admission=admission)


def test_binding_completes_only_after_close_closure_and_publication() -> None:
    binding, authority, _receipt, handle, result = through_capture()
    closure = object()
    binding.close(authority=authority, materialization_handle=handle)
    binding.issue_closure(authority=authority, closure=closure)
    binding.publish(authority=authority, publication=type("Published", (), {
        "state": "published", "occupancy_retained": True,
    })())
    assert binding.assemble(authority=authority, result=result) is result
    assert binding.phase == "completed"
    assert binding.outcome.state == "completed"
    assert binding.outcome.occupancy_retained is True


def test_binding_unknown_publication_retains_occupancy_and_blocks_assembly() -> None:
    binding, authority, _receipt, handle, _result = through_capture()
    binding.close(authority=authority, materialization_handle=handle)
    binding.issue_closure(authority=authority, closure=object())
    unknown = type("Unknown", (), {"state": "unknown", "occupancy_retained": True,
                                   "error_code": "publication_lost"})()
    outcome = binding.publish(authority=authority, publication=unknown)
    assert binding.phase == "unknown"
    assert outcome.state == "unknown" and outcome.occupancy_retained is True
    with pytest.raises(DagFixedTestProviderAuthorityBindingError, match="assemble_duplicate"):
        binding.assemble(authority=authority, result=object())


def test_binding_marks_uncertain_source_failure_without_retrying() -> None:
    binding, authority, _receipt, _handle, _admission = through_materialization()
    outcome = binding.mark_unknown("source_reader_lost")
    assert outcome.state == "unknown" and outcome.occupancy_retained is True
    with pytest.raises(DagFixedTestProviderAuthorityBindingError, match="execute_once_duplicate"):
        binding.execute_once(authority=authority, result=object())
