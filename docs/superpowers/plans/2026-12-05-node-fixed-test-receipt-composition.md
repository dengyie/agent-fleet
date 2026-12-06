# Node Fixed-Test Receipt Composition Plan

> Status: blocked at the concrete authority boundary on 2026-12-05. This plan
> records the next implementation slice without enabling the provider gate.

## Goal

Connect one original schema-2 Node claim to the complete retained fixed-test
lifecycle:

```text
original admission
  -> retained Linux controller and pin
  -> open_received_for_step()
  -> controller-owned source materialization
  -> one controller execution
  -> FixedTestRunner.validate_captured()
  -> authority-issued closure bound to command/result
  -> TerminalClosurePublisher
  -> NodeJournal terminal receipt
```

The composition must preserve the original command identity, admission
context, current Node boot, qualification, physical resource key, source
receipt scope, result digest and closure authority through every transition.
Unknown or partial outcomes retain occupancy and cannot trigger a second
`manual_only` attempt.

## Current evidence and blocker

The following seams are present and independently tested:

- `resolve_trusted_fixed_test_admission()` consumes caller-owned original
  context, qualification and pin resolver; it does not reconstruct authority
  from the wire request.
- `ArtifactReceiver.open_received_for_step()` reads an exact ready receive
  record and verifies workflow, step, generation, source alias, input digest,
  root identity and full artifact hash.
- `FixedTestRunner.validate_captured()` validates bounded captured stdout,
  stderr, JUnit, recipe, source revision, subject and environment without
  starting a process or reopening a path.
- `NodeJournal._finish_fixed_test_result()` persists a verified provider result
  while the original execution fence is held.
- `TerminalClosurePublisher` publishes only canonical bytes owned by an
  explicit retained authority and re-reads the exact ArtifactStore manifest
  and bytes; publication failure returns `unknown` with occupancy retained.

The concrete composition is blocked because the shipped Linux controller does
not yet implement the production qualification interfaces. Its observation is
`KeeperProcObservation`, while Node qualification requires
`SandboxSlotObservation`; its closure is a five-field
`SandboxClosureEvidence`, while the shared closure envelope needs command,
context, dispatch, Node boot, physical resource, qualification, result and
issuer provenance. A structural adapter or copied DTO would counterfeit
authority and must be rejected. The remote Linux inventory also currently
fails closed on the `/lib`, `/lib64` and `/usr` symlink boundary with
`sandbox_symlink_escape`; this is not Linux qualification evidence.

The original REDs remain required:

- `tests/test_workflow_dag_fixed_test_dispatch.py::test_admitted_dag_command_first_claim_reaches_fixed_test_runner`
- `tests/test_workflow_dag_fixed_test_dispatch_review.py::test_valid_schema2_command_reaches_runner_and_returns_terminal_result`
- `tests/test_workflow_dag_fixed_test_dispatch_review.py::test_manual_only_recovery_must_not_rerun_when_lookup_is_missing`

## Required implementation sequence

1. **Concrete retained authority adapter.** Implement a reviewed controller
   adapter that owns the exact original controller, root, current boot,
   cgroup/process/resource descriptors and administrator capacity anchor. It
   must return independently observed `SandboxSlotObservation` values and
   retain the exact closure object. It must reject copied controllers, mutated
   observations, stale boot/resource identities and closure values from another
   scope.
2. **Two-phase materialization.** Acquire and qualify the retained domain with
   deferred materialization. Open the exact source receipt inside the retained
   materialization handle, extract only the authenticated source tree, close
   the handle, seal and re-observe the same controller. Any extraction,
   sealing or re-observation failure leaves the original domain occupied.
3. **Provider composition.** Add a caller-owned provider implementing
   `FixedTestExecutionProvider`. `prepare()` calls the trusted admission
   resolver and retains the exact provider authority. `verify_admission()`
   checks object identity and current boot/qualification/pin state.
   `execute()` performs source reading, controller-owned extraction and one
   fixed execution, then calls `validate_captured()`.
4. **Closure and publication.** Build the shared versioned closure envelope only
   from the original authority-issued facts and the exact validated result
   digest. Confirm complete physical closure before publication. Use
   `TerminalClosurePublisher` with the original owner/workspace transaction;
   publication must be idempotent for identical bytes and unknown on conflict,
   missing authority or reread mismatch.
5. **Receipt and recovery.** Return a `DagFixedTestResult` only after closure
   publication and bind the same result to the NodeJournal durable handoff.
   Recovery reads the original terminal receipt and never reruns when lookup is
   missing, closure is unknown or publication is incomplete.
6. **Gate and verification.** Keep `_supported_controller()`, provider
   availability, production runtime assembly and settlement disabled until a
   real Linux run proves namespaces, mounts/proc, network/seccomp, cgroup
   closure, source identity, capture, publication, receipt and Hub reader
   binding. Then rerun the three REDs plus crash/replay/concurrency and backup
   restore cases. Do not turn them into skips or xfails.

## Non-goals

This slice must not:

- infer physical stop from process exit, pidfd exit or an empty cgroup alone;
- treat a signed receipt, canonical JSON or ArtifactStore row as controller
  provenance;
- create a new admission from wire data or rerun a missing `manual_only`
  command;
- interpret missing or unknown provider usage as zero usage;
- enable a production gate based on macOS fixtures or a copied closure DTO.

## Verification commands

Before any claim of completion, run the focused composition tests, the existing
NodeJournal/provider regression matrix, the three retained RED probes, Ruff,
`py_compile`, UTF-8/no-BOM checks and `git diff --check`. A positive result is
valid only after the same command has fresh real Linux authority evidence;
local fixtures remain contract evidence only.
