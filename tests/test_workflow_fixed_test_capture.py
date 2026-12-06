"""Pure validation for bytes captured by the retained fixed-test controller."""
from __future__ import annotations

import hashlib
import json

import pytest

from hub.domain.workflow_contract_types import ArtifactReference, CodeRevisionReference
from hub.domain.workflow_identity import canonical_digest, canonical_json
from tools.platform.workflow_validators import (
    CODING_DELIVERY_TEST_RECIPE,
    FixedTestCapture,
    FixedTestRunner,
    WorkflowValidatorError,
    revision_payload,
)


def revision() -> CodeRevisionReference:
    return CodeRevisionReference("repo", "1" * 40, "2" * 40, "3" * 40,
                                ArtifactReference("bundle", "a" * 64, 1024))


def environment() -> bytes:
    return canonical_json({
        "scope": "adapter_host",
        "os": "Linux",
        "architecture": "x86_64",
        "python_version": "3.13",
        "backend": "fleet_core.process.linux_sandbox_controller.LinuxSandboxController",
        "recipe_argv_sha256": canonical_digest(list(CODING_DELIVERY_TEST_RECIPE.argv)),
        "launcher_sha256": "b" * 64,
    })


def capture(*, passed: bool = True) -> FixedTestCapture:
    junit = (b'<testsuite tests="1"><testcase name="ok"/></testsuite>' if passed else
             b'<testsuite tests="1" failures="1"><testcase name="bad"><failure/></testcase></testsuite>')
    return FixedTestCapture(0 if passed else 1, b"stdout", b"stderr", junit)


def test_captured_bytes_reuse_registered_recipe_and_report_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = FixedTestRunner(backend_factory=lambda _path: pytest.fail("capture validation executed a backend"))
    result = runner.validate_captured(revision(), "d" * 64, capture(), recipe_id="coding-delivery-tests",
                                      executor_id="remote-test-node-a", environment_snapshot=environment())
    assert result.passed is True
    assert result.junit.startswith(b"<testsuite")
    report = json.loads(result.raw_report)
    assert report["source_revision"] == revision_payload(revision())
    assert report["subject_digest"] == "d" * 64
    assert report["recipe"] == {"id": "coding-delivery-tests", "revision": 1}
    assert report["junit_sha256"] == hashlib.sha256(result.junit).hexdigest()


def test_capture_validation_does_not_reopen_a_report_path(monkeypatch: pytest.MonkeyPatch) -> None:
    runner = FixedTestRunner(backend_factory=lambda _path: pytest.fail("backend factory must not run"))
    monkeypatch.setattr("builtins.open", lambda *_args, **_kwargs: pytest.fail("capture validation opened a path"))
    result = runner.validate_captured(revision(), "d" * 64, capture(), recipe_id="coding-delivery-tests",
                                      executor_id="remote-test-node-a", environment_snapshot=environment())
    assert result.passed


@pytest.mark.parametrize("recipe_id", ["unknown", "coding-delivery-tests@1"])
def test_capture_validation_requires_registered_recipe(recipe_id: str) -> None:
    with pytest.raises(WorkflowValidatorError, match="recipe_not_registered"):
        FixedTestRunner().validate_captured(revision(), "d" * 64, capture(), recipe_id=recipe_id,
                                            executor_id="remote-test-node-a", environment_snapshot=environment())


@pytest.mark.parametrize("bad", [
    FixedTestCapture(0, b"", b"", b"not xml"),
    FixedTestCapture(0, b"", b"", b"<!DOCTYPE x><testsuite><testcase/></testsuite>"),
])
def test_malformed_captured_junit_fails_closed(bad: FixedTestCapture) -> None:
    with pytest.raises(WorkflowValidatorError, match="invalid_junit"):
        FixedTestRunner().validate_captured(revision(), "d" * 64, bad, recipe_id="coding-delivery-tests",
                                            executor_id="remote-test-node-a", environment_snapshot=environment())


def test_failed_capture_and_timeout_cannot_become_passed() -> None:
    runner = FixedTestRunner()
    failed = runner.validate_captured(revision(), "d" * 64, capture(passed=False), recipe_id="coding-delivery-tests",
                                      executor_id="remote-test-node-a", environment_snapshot=environment(),
                                      error_code="process_failed")
    assert failed.passed is False
    timed_out = runner.validate_captured(revision(), "d" * 64, capture(), recipe_id="coding-delivery-tests",
                                         executor_id="remote-test-node-a", environment_snapshot=environment(),
                                         timed_out=True, error_code="timeout")
    assert timed_out.passed is False


@pytest.mark.parametrize("change", ["subject", "environment", "capture", "recipe"])
def test_capture_binding_mutations_are_rejected(change: str) -> None:
    runner = FixedTestRunner()
    kwargs = {"recipe_id": "coding-delivery-tests", "executor_id": "remote-test-node-a",
              "environment_snapshot": environment()}
    source = revision()
    subject = "d" * 64
    value = capture()
    if change == "subject":
        subject = "bad"
    elif change == "environment":
        kwargs["environment_snapshot"] = canonical_json(json.loads(environment()) | {
            "recipe_argv_sha256": "c" * 64})
    elif change == "capture":
        object.__setattr__(value, "junit", b"x" * 65537)
    elif change == "recipe":
        kwargs["recipe_id"] = "other"
    with pytest.raises(WorkflowValidatorError):
        runner.validate_captured(source, subject, value, **kwargs)


def test_forged_frozen_capture_is_revalidated() -> None:
    value = capture()
    object.__setattr__(value, "junit", b"x")
    with pytest.raises(WorkflowValidatorError, match="invalid_junit"):
        FixedTestRunner().validate_captured(revision(), "d" * 64, value, recipe_id="coding-delivery-tests",
                                            executor_id="remote-test-node-a", environment_snapshot=environment())
