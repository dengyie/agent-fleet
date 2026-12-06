"""Record-only Node caller contract; fixtures confer no physical authority."""
from __future__ import annotations

from copy import copy
from dataclasses import dataclass, fields, replace

import pytest

from fleet_core.workflow.contract_types import ArtifactReference
from tools.platform.workflow_fixed_test_closure import TerminalClosurePublication
from tools.platform.workflow_fixed_test_provider_caller import (
    RetainedFixedTestCallerObjects,
    RetainedFixedTestProviderCaller,
)
from tools.platform.workflow_remote_test import (
    FixedTestExecutionProvider,
    NodeRemoteTestExecutor,
)


@dataclass(frozen=True)
class Token:
    name: str

    def execute(self, *_args, **_kwargs):
        raise AssertionError("record-only caller invoked a retained object")

    close = execute
    publish = execute
    fileno = execute
    assert_active = execute


def retained_objects() -> RetainedFixedTestCallerObjects:
    return RetainedFixedTestCallerObjects(
        **{field.name: Token(field.name) for field in fields(RetainedFixedTestCallerObjects)}
    )


def publication() -> TerminalClosurePublication:
    return TerminalClosurePublication(
        "published", True, "a" * 64,
        ArtifactReference("closure-fixture", "a" * 64, 12), None,
    )


STEPS = (
    "prepare", "verify_admission", "open_materialization", "record_materialized",
    "close_materialization", "seal_reobserve", "execute_once", "validate_captured",
    "close", "issue_closure", "publish", "assemble",
)


def step(caller, retained, name, *, result=None, closure=None, published=None,
         fence_held=True):
    kwargs = {"retained": retained, "fence_held": fence_held}
    if name == "record_materialized":
        kwargs["entries"] = ("pkg/test_fixed.py",)
    if name == "seal_reobserve":
        kwargs["observation"] = Token("observation")
    if name in {"execute_once", "validate_captured", "assemble"}:
        kwargs["result"] = result
    if name in {"issue_closure", "publish", "assemble"}:
        kwargs["closure"] = closure
    if name in {"publish", "assemble"}:
        kwargs["publication"] = published
    return getattr(caller, name)(**kwargs)


def through(last: str):
    retained = retained_objects()
    caller = RetainedFixedTestProviderCaller(retained)
    result, closure, published = Token("result"), Token("closure"), publication()
    for name in STEPS[:STEPS.index(last) + 1]:
        outcome = step(caller, retained, name, result=result, closure=closure,
                       published=published)
        assert outcome.state != "unknown", outcome.error_code
    return caller, retained, result, closure, published


def assert_unknown(outcome):
    assert outcome.state == "unknown"
    assert outcome.occupancy_retained is True
    assert outcome.result is None
    assert outcome.error_code


def test_exact_pipeline_records_order_and_returns_same_result_without_io():
    retained = retained_objects()
    caller = RetainedFixedTestProviderCaller(retained)
    result, closure, published = Token("result"), Token("closure"), publication()
    phases = (
        "prepared", "admission_verified", "materialization_open", "materialized",
        "materialization_closed", "sealed_reobserved", "executed", "captured_validated",
        "closed", "closure_issued", "published", "completed",
    )
    for name, phase in zip(STEPS, phases):
        outcome = step(caller, retained, name, result=result, closure=closure,
                       published=published)
        assert caller.phase == phase
        assert outcome.occupancy_retained is True
        assert outcome.state == ("completed" if name == "assemble" else "running")
        assert outcome.result is (result if name == "assemble" else None)


@pytest.mark.parametrize("field", [field.name for field in fields(RetainedFixedTestCallerObjects)])
def test_missing_retained_object_fails_before_prepare(field):
    retained = replace(retained_objects(), **{field: None})
    caller = RetainedFixedTestProviderCaller(retained)
    outcome = caller.prepare(retained=retained, fence_held=True)
    assert_unknown(outcome)
    assert outcome.error_code == f"provider_caller_{field}_unavailable"
    assert caller.phase == "unknown"


@pytest.mark.parametrize("field", [field.name for field in fields(RetainedFixedTestCallerObjects)])
def test_equal_copied_retained_identity_cannot_reach_execution(field):
    caller, retained, result, closure, published = through("seal_reobserve")
    original = getattr(retained, field)
    copied = copy(original)
    assert copied == original and copied is not original
    object.__setattr__(retained, field, copied)
    outcome = step(caller, retained, "execute_once", result=result)
    assert_unknown(outcome)
    assert outcome.error_code == f"provider_caller_{field}_identity_conflict"
    object.__setattr__(retained, field, original)
    assert_unknown(step(caller, retained, "execute_once", result=result))
    assert_unknown(step(caller, retained, "assemble", result=result, closure=closure,
                        published=published))


def test_copied_equal_retained_bundle_is_not_the_original_caller_binding():
    caller, retained, result, _closure, _published = through("seal_reobserve")
    copied = replace(retained)
    assert copied == retained and copied is not retained
    outcome = step(caller, copied, "execute_once", result=result)
    assert_unknown(outcome)
    assert outcome.error_code == "provider_caller_retained_identity_conflict"


@pytest.mark.parametrize("name", STEPS[1:])
def test_skipping_a_stage_is_terminal_unknown(name):
    retained = retained_objects()
    caller = RetainedFixedTestProviderCaller(retained)
    outcome = step(caller, retained, name, result=Token("result"),
                   closure=Token("closure"), published=publication())
    assert_unknown(outcome)
    assert_unknown(step(caller, retained, "prepare"))


@pytest.mark.parametrize("name", STEPS)
@pytest.mark.parametrize("fence_held", [False, None, 1])
def test_fence_loss_or_untyped_ack_at_each_boundary_retains_occupancy(name, fence_held):
    retained = retained_objects()
    caller = RetainedFixedTestProviderCaller(retained)
    result, closure, published = Token("result"), Token("closure"), publication()
    for previous in STEPS[:STEPS.index(name)]:
        step(caller, retained, previous, result=result, closure=closure, published=published)
    outcome = step(caller, retained, name, result=result, closure=closure,
                   published=published, fence_held=fence_held)
    assert_unknown(outcome)
    assert outcome.error_code == "provider_caller_execution_fence_lost"


def test_copied_equal_capture_cannot_validate():
    caller, retained, result, _closure, _published = through("execute_once")
    outcome = step(caller, retained, "validate_captured", result=copy(result))
    assert_unknown(outcome)
    assert "result_identity_conflict" in outcome.error_code


def test_unknown_publication_is_terminal_and_no_retry_can_assemble():
    caller, retained, result, closure, published = through("issue_closure")
    unknown = TerminalClosurePublication("unknown", True, None, None, "publication_lost")
    outcome = step(caller, retained, "publish", closure=closure, published=unknown)
    assert_unknown(outcome)
    assert outcome.error_code == "publication_lost"
    assert_unknown(step(caller, retained, "publish", closure=closure, published=published))
    assert_unknown(step(caller, retained, "assemble", result=result, closure=closure,
                        published=published))


@pytest.mark.parametrize("boundary", ["publish", "assemble"])
def test_copied_equal_closure_cannot_publish_or_assemble(boundary):
    caller, retained, result, closure, published = through(
        "issue_closure" if boundary == "publish" else "publish")
    outcome = step(caller, retained, boundary, result=result, closure=copy(closure),
                   published=published)
    assert_unknown(outcome)
    assert outcome.error_code == "provider_caller_closure_identity_conflict"


def test_copied_equal_publication_cannot_assemble():
    caller, retained, result, closure, published = through("publish")
    copied = replace(published)
    assert copied == published and copied is not published
    outcome = step(caller, retained, "assemble", result=result, closure=closure,
                   published=copied)
    assert_unknown(outcome)
    assert outcome.error_code == "provider_caller_publication_identity_conflict"


@pytest.mark.parametrize("field,value", [
    ("state", "unknown"), ("closure_digest", "b" * 64), ("occupancy_retained", False),
    ("artifact", object()), ("state", ["published"]),
])
def test_publication_drift_before_assembly_is_unknown(field, value):
    caller, retained, result, closure, published = through("publish")
    object.__setattr__(published, field, value)
    outcome = step(caller, retained, "assemble", result=result, closure=closure,
                   published=published)
    assert_unknown(outcome)


def test_copied_equal_artifact_inside_same_publication_cannot_assemble():
    caller, retained, result, closure, published = through("publish")
    copied = replace(published.artifact)
    assert copied == published.artifact and copied is not published.artifact
    object.__setattr__(published, "artifact", copied)
    outcome = step(caller, retained, "assemble", result=result, closure=closure,
                   published=published)
    assert_unknown(outcome)


def test_replaced_lifecycle_binding_cannot_advance_even_with_same_retained_objects():
    caller, retained, result, _closure, _published = through("seal_reobserve")
    caller._binding = RetainedFixedTestProviderCaller(retained)._binding
    outcome = step(caller, retained, "execute_once", result=result)
    assert_unknown(outcome)
    assert outcome.error_code == "provider_caller_lifecycle_binding_identity_conflict"


def test_copied_lifecycle_inside_original_binding_cannot_advance():
    caller, retained, result, _closure, _published = through("seal_reobserve")
    original = caller._binding._lifecycle
    caller._binding._lifecycle = copy(original)
    outcome = step(caller, retained, "execute_once", result=result)
    assert_unknown(outcome)
    assert outcome.error_code == "provider_caller_lifecycle_binding_identity_conflict"


def test_second_execution_record_before_capture_validation_is_unknown():
    caller, retained, result, _closure, _published = through("execute_once")
    outcome = step(caller, retained, "execute_once", result=result)
    assert_unknown(outcome)
    assert_unknown(step(caller, retained, "validate_captured", result=result))


@pytest.mark.parametrize("name", ["execute_once", "assemble"])
def test_duplicate_execution_or_assembly_cannot_return_a_second_completion(name):
    caller, retained, result, closure, published = through("assemble")
    outcome = step(caller, retained, name, result=result, closure=closure,
                   published=published)
    assert_unknown(outcome)


def test_contract_cannot_be_used_as_a_concrete_provider_or_enable_node_gate():
    caller = RetainedFixedTestProviderCaller(retained_objects())
    assert not isinstance(caller, FixedTestExecutionProvider)
    executor = NodeRemoteTestExecutor(
        object(), launcher=("fixture-never-executed",), clock=lambda: 0,
        should_cancel=lambda: False, provider=caller,
    )
    assert executor._provider_available() is False
    assert executor.dag_available is False
    assert not hasattr(caller, "execute")
