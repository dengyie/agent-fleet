# Node fixed-test captured-result validation plan

**Goal:** Let the retained fixed-test controller hand its bounded process and
JUnit bytes to the existing fixed-test validator without reopening a report
path or starting a second execution.

## Contract

`FixedTestCapture` is a bounded plumbing DTO containing the controller's
return code, stdout, stderr and JUnit bytes. `FixedTestRunner.validate_captured`
accepts that DTO together with the original source revision, subject digest,
registered recipe id, executor id and adapter environment snapshot. It reuses
the existing recipe lookup, source/subject binding, environment validation,
JUnit parser and canonical `TestValidation`/report construction.

The seam performs no process, filesystem, network, admission, journal, stop,
qualification, closure or settlement operation. The retained controller owns
execution and must construct the capture only after its single execution
returns. The caller must keep the original NodeJournal claim/fence and
controller authority around the provider flow; a valid capture value cannot
mint that authority.

## Failure boundaries

- An unregistered recipe, invalid source or subject, malformed environment,
  changed recipe digest, malformed/oversized/hostile JUnit, forged frozen
  capture, timeout or nonzero controller return fails closed.
- The validator receives no executable argv or report path and does not call
  the legacy backend factory. It cannot be used to replay pytest.
- This slice does not establish Linux qualification, physical process stop,
  durable terminal publication, receipt authentication or settlement.

## Evidence — 2026-12-05

- `tests/test_workflow_fixed_test_capture.py`: **12 passed** in the focused
  run. Coverage includes positive report construction, no path reopen/backend
  invocation, recipe registration, malformed JUnit, failed/timeout outcomes,
  source/subject/environment/capture binding, and forged frozen capture.
- Safety Ruff for the validator and focused tests passed after replacing the
  existing `typing.Callable` import with `collections.abc.Callable` and
  removing an unused test import.
- The existing three schema-2 dispatch integration RED probes remain owned by
  the command-consumer path and were not changed by this seam.

## Next integration

The Node provider must adapt `FixedTestProcessResult` from the original retained
Linux controller to `FixedTestCapture`, pass the original registered recipe and
environment snapshot, then independently encode and parse the resulting
report. It must preserve the original claim/fence and durable result handoff;
this module is intentionally not that integration.
