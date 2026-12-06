# Node Fixed-Test Controller Assembly Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement the Node-owned tasks below. Preserve the independently owned Linux controller and settlement contracts; coordinate their changes through the owning worker.

**Goal:** Connect an original schema-2 Node first claim to the retained Linux resource authority, while preserving exact source scope and requiring independently verifiable physical closure before publication or settlement.

**Architecture:** The existing first-claim executor remains the only consumer entrance. A Node provider resolves the original admission, retains the exact qualification/pin/controller lifecycle, reads only the admitted source receipt, runs the fixed recipe once, and obtains a durable closure artifact from that original authority. This document freezes the minimal integration requirements; only the independently useful signed step/ref reader is implemented in this slice.

**Tech Stack:** Python, existing SQLite receive and command journals, signed platform commands, descriptor-relative source reads, the reviewed Linux controller. No new package.

## Global Constraints

- Work only on `codex/tarobird-deep-development`; preserve every other worker's changes.
- UTF-8 without BOM for all code and documents.
- Do not stage or commit from this worker; Root independently reviews and commits each scope.
- No arbitrary argv, path, executable, environment or public constructor approval flag.
- A fixture, process exit, copied DTO, authenticated receipt, canonical JSON, or successful upload is not physical closure authority.
- Retain the original three integration REDs and every production gate until real Linux qualification, evidence issuance/publication, authenticated receipt consumption and settlement form one chain.
- Missing or uncertain authority retains physical occupancy and never launches a second `manual_only` attempt.

Project entry: [Agent Workbench development documentation](../../development/agent-workbench/README.md).
Upstream contracts: [schema-2 consumer](2026-12-04-dag-fixed-test-dispatch-consumer.md), [Node first claim](2026-12-04-dag-fixed-test-node-first-claim.md), [Node qualification](2026-12-03-node-sandbox-qualification.md), [Linux controller](2026-12-05-linux-fixed-test-controller.md).

## Implemented Node slice: exact signed source scope

**Files:**

- Modify: `tools/platform/artifact_transfer.py`.
- Create: `tests/test_artifact_receive_step_scope.py`.
- Create: this plan and integration contract.
- Link: the existing schema-2 consumer plan.

**Interface consumed:** The caller provides the original authenticated admission's workspace, workflow, step, generation, source reference key and input digest, plus its exact `ReceiveReceipt` dictionary. For a `DagFixedTestRequest`, use `request.receive_receipt.payload()`, `request.workflow_id`, `request.step_key`, `request.generation`, `request.source_alias`, and the capability binding's original input digest. The workspace comes from that same original capability context. This reader does not resolve admission itself.

**Interface produced:**

```python
@contextmanager
def open_received_for_step(
    self, receipt: ReceiveReceipt, *, workspace_id: str,
    workflow_id: str, step_key: str, generation: int,
    ref_key: str, input_digest: str,
) -> Iterator[BinaryIO]:
    ...
```

The implementation uses the original receive journal row, reparses the original signed receive command with historical expiry permitted, checks the original ready receipt and exact six-field scope, locks the pinned input root, verifies the original root/file identity and full SHA-256, then yields the already verified descriptor. Every expected string is an exact `str` and generation is an exact `int`; `True` and `1.0` do not alias generation `1`. Existing `open_received()` delegates with exactly `step_key="test"` and `ref_key="source"`, preserving the legacy caller's authority.

- [x] Write failing checks using real signed receive commands, original journal records and real input files.
- [x] Run the new module before implementing the API: **13 failed, 2 passed**; every new API call failed because `open_received_for_step` did not exist.
- [x] Implement the new interface and preserve the legacy wrapper.
- [x] Verify exact non-default step/ref after restart and expiry, no second network read, every scope mismatch before root opening, Boolean/float generation rejection, original receipt and ready state, content/symlink/hardlink attacks, and legacy acceptance/rejection.
- [x] Run the adjacent receive and legacy runner modules: **79 passed in 9.37s**, exit 0.
- [x] Root independently reviewed this scope, fixed the `ContextManager` type import to the supported `AbstractContextManager`, and verified the exact owned files.

Reproduction command:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m pytest \
  tests/test_artifact_receive_step_scope.py \
  tests/test_artifact_receive.py \
  tests/test_remote_workflow_test_node.py \
  -q -p no:cacheprovider --tb=short
```

This success proves signed source selection and compatibility. It does not prove namespace confinement, live qualification, execution, closure, publication or settlement.

## Minimal assembly contract for the remaining Node provider

The existing `FixedTestExecutionProvider` methods remain the Node consumer seam. No duplicate runner lifecycle or replacement receipt protocol is introduced.

### 1. Resolve original admission before any source operation

`prepare(command, request, context, command_digest, args_hash)` must resolve the canonical original `DagAdmittedTestContext` and its exact `NodeSandboxQualification` snapshot through a trusted admission authority. The wire request carries their digests, not those complete snapshots; deriving a new context from request fields or accepting an untrusted JSON snapshot is insufficient.

The provider must verify `DagFixedTestRequest.from_context(admitted) == request`, exact workspace and capability binding, complete signed command digest/args hash, current Node boot identity, physical resource key, qualification digest, architecture revision and qualification freshness. Return the existing `FixedTestExecutionAdmission(admitted_context, qualification, original_pin)` only after retaining the original authority. `verify_admission()` verifies the same original pin object and current controller/retained root; serializable equality does not recover authority.

Failure before a safe no-start determination must retain any partially allocated domain for recovery. A resolver miss cannot create a second admission or rebuild a provider from a launcher.

### 2. One actual Linux authority across qualification, materialization and execution

At controller revision `a7291735`, `LinuxSandboxController` does not implement `SandboxControllerHandle`. Its `observe()` returns `KeeperProcObservation`, while qualification requires `SandboxSlotObservation`; `confirm_closed()` returns `SandboxClosureEvidence`, while qualification retains the exact `SandboxControllerClosure` object. `_supported_controller()` remains false and `live_linux_observation_provider()` remains unavailable. A structural adapter that simply copies fields cannot close these authority gaps.

The reviewed concrete adapter must own the exact original controller, a retained administrator capacity anchor, host identity, Node boot identity, pinned root, profile/runtime identity, actual namespace/cgroup observation and resource limits. It must provide every `SandboxSlotObservation` field from actual retained evidence and privately bind the complete observation/closure snapshots to that controller. Tests must reject a substitute controller, changed root/boot/profile/limits, copied closure and mutated original evidence. Enabling `_supported_controller()` is a later reviewed gate change.

There is also a phase mismatch: qualification's `acquire(root)` and provider `prepare()` forbid source materialization, but current `LinuxSandboxController.acquire()` requires the final source tree, an empty `.pytest_cache` directory and an empty single-link `.fleet-workflow-results.xml` file before acquiring the sandbox. It then pins source contents and mounts that tree read-only. The current concrete API cannot satisfy both requirements.

The required lifecycle is allocation/qualification/pin first, authenticated source materialization under that same retained resource authority second, source sealing and one fixed execution third, then complete stop/closure. The controller owner must define the exact two-phase API and re-observation rules before the Node adapter is implemented. A preparation directory outside the owned domain, using a different probe controller, or moving extraction before qualification would change the required security contract.

### 3. Source reader integration

Inside the provider's post-pin execution phase, call `ArtifactReceiver.open_received_for_step()` with the original admission fields above. Consume the descriptor only while its context manager retains the original receive lock and identity checks. Extraction must be owned and charged by the retained Linux authority, must reject reserved controller report/cache entries, and must use the retained root descriptor rather than reconstructing an arbitrary host path.

The source-reader slice deliberately supplies no extraction implementation. The present path-based `extract_source_stream()` publishes a new destination path; it does not establish that the original controller owned all materialization resources.

### 4. Reuse the fixed runner's result validation with the actual captured result

The existing `FixedTestRunner.run()` requires a fresh workdir with no JUnit path, calls a path-created backend, then reopens JUnit through that path. Current `LinuxSandboxController` requires a precreated empty report file and captures `FixedTestProcessResult(returncode, stdout, stderr, junit)` itself. Passing the concrete controller through the old backend factory therefore does not preserve either freshness or the original captured report.

The runner owner must expose one reviewed capture-to-validation seam that reuses the existing recipe selection, source/subject binding, environment checks, JUnit parsing and canonical report construction. Only the retained controller may execute. The seam consumes its bounded captured bytes and exact registered recipe; it does not accept caller argv or reopen JUnit from an unpinned path. Preserve the legacy `run()` behavior.

Tests must reject nonregistered recipe/revision, changed source/subject, oversized/malformed captured JUnit, report substitution, a forged capture and a second execution. A test-only capture can check report construction but must remain labelled plumbing and cannot mint production physical proof.

### 5. Shared versioned closure envelope: semantic inputs

Root's separate settlement worker owns the codec, canonical field names, parser and shared validator. Node must not define a competing closure codec. The original retained Linux authority must issue that shared envelope only after it has confirmed every owned process and resource is closed, using the original scope/controller/evidence objects. Its semantic binding must cover at least:

| Binding | Exact value and authority |
| --- | --- |
| Command | Original `command_id`, complete signed `command_digest`, exact `args_hash` |
| Admission | Original `context_digest`, workflow/step/generation, dispatch token and binding digest |
| Node | Original authenticated node identity and current boot identity |
| Physical reservation | Admitted `physical_resource_key`, exact `qualification_digest`, original retained controller scope and resource identity |
| Closure | Actual control-domain/cgroup digest, final observation digest, process-close digest and resource-close digest from the original controller |
| Execution | Exact `DagFixedTestResult.execution_result_digest`, derived from the existing proof-free canonical result payload |
| Reason and usage | Exact completed/cancelled/timed-out disposition, pinned architecture revision, provider tokens/requests both integer zero |
| Issuer | A verifier-recognized original Linux authority and its issuance/provenance binding; shape validity and transport authentication do not establish this |

The Node adapter may translate reviewed closure value types, but may not mint provenance from copied values. The current five-field `SandboxClosureEvidence` has no command/context/boot/result binding, so serializing it directly is insufficient. The shared validator must reject a valid-looking envelope from a different command, context, boot, physical resource, qualification, result or original scope. Authority substitutions and missing issuer trust fail closed even if the receipt was authenticated.

### 6. Durable evidence and terminal publication

The evidence publisher must durably store the exact authority-issued canonical bytes under the original owner/workspace/artifact authority and return an `ArtifactReference` whose SHA-256 and size match those bytes. A synthetic artifact ID or in-memory byte string cannot satisfy `DagFixedTestTerminalProof.closure_evidence`.

Only after durable publication may the Node provider assemble the terminal proof and existing `DagFixedTestResult`, bind the exact closure artifact reference, independently reparse the result, and return it through the existing first-claim consumer. Publication failure after execution retains unknown occupancy. Cancellation and timeout require their own proven closure; the completed-result envelope currently rejects non-completed reasons, so do not relabel cancellation as completion.

Hub must load and validate the same stored envelope using the shared codec/validator and the original receipt/admission/qualification authority before settlement can release anything. An authenticated receipt that merely lists an artifact is insufficient.

### 7. Preserve journal ordering and the remaining durable-finish window

The current consumer holds the original journal execution fence through provider preparation, admission verification, execution and result validation. Preserve that ordering. Terminal replay and lookup-only recovery must never invoke the provider again.

There remains a provider-return-to-`journal.finish()` window in which recovery may durably preserve unknown and reject a late success. The first-claim plan documents this exact limit. A future durable provider-result handoff must preserve original proof bytes and atomically associate them with the original command identity before allowing success replay. Loss of a proof cannot be repaired by rerunning pytest or reconstructing physical closure from a terminal Boolean.

## Review and rollout order

1. Independently review/commit the already frozen first-claim scope; this worker has not changed those files.
2. Independently review the source-reader slice and its exact-scope regression evidence.
3. Controller owner defines the two-phase retained authority, observation adapter inputs and real result/closure capture contracts.
4. Settlement owner freezes the shared versioned closure codec, issuer/provenance validation and original-context matching.
5. Node worker implements trusted admission resolution, exact controller adapter, one fixed-runner capture seam and durable evidence publication against those contracts.
6. Independently qualify the real Linux path and test complete journal/receipt/artifact/settlement/release flow, including crashes and uncertain closure.
7. Replace the three original positive integration REDs only when that real authority flow reaches their intended assertion. Gate activation requires its own explicit review and fresh Linux evidence.

No Hub, settlement, controller, first-claim or runtime-provider code is modified by this source-reader slice.

## Frozen reader handoff — 2026-12-05

Fresh adjacent command: **133 passed in 10.53s**, exit 0, covering the 15 new checks plus the receive, artifact-transfer and recovery modules. The new source-reader module contributes 15 checks. Ruff safety (`E9,F63,F7,F82,F401,UP`) passed for the two owned Python files, as did in-memory syntax compilation, UTF-8/no-BOM and relative-link checks. `git diff --check` passes.

Fresh original positive-probe command: **3 failed in 1.84s**. `test_admitted_dag_command_first_claim_reaches_fixed_test_runner` retains nested `dag_fixed_test_execution_unavailable`; the two review probes retain their original explicit `pytest.fail` boundaries. Neither probe file was edited.

Root is independently diagnosing actual Linux controller acquisition and runtime-root limits. This slice provides no live controller qualification or passing production execution evidence. No file was staged or committed by this worker.
