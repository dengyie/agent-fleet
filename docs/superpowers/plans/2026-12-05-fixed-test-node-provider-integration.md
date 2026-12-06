# Fixed-Test Node Provider Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task with review checkpoints.

**Goal:** Connect the concrete schema-2 fixed-test provider through the original NodeRuntime poll loop, first claim and execution fence, NodeJournal terminal handoff, and Hub command receipt path, with a local L2 fixture that starts the registered fixed pytest recipe and proves replay and uncertainty behavior.

**Architecture:** Keep `RetainedLinuxFixedTestProvider`, `NodeJournal`, and the schema-2 codecs as frozen authority boundaries. Assemble the provider explicitly through `NodeRuntimeConfig.fixed_test_execution_provider_factory`; the factory receives the runtime's original `NodeJournal` and `ArtifactReceiver`, ensuring provider identity and execution-fence identity are shared. `NodeRuntime` continues to construct `NodeRemoteTestExecutor`, `NodeToolExecutor`, and `NodeClient`; a local `CommandRepository` transport performs the real signed poll and receipt calls. The L2 controller remains an explicit retained fixture port whose `execute()` delegates the controller's registered fixed argv to a real pytest subprocess and returns bounded stdout/stderr/JUnit bytes.

**Tech Stack:** Python 3, pytest, SQLite `NodeJournal`, `CommandRepository`, Ed25519 signed `PlatformCommand`, `NodeRuntime`, `NodeClient`, `NodeRemoteTestExecutor`, retained Linux controller fixture, and the existing Hub receipt/read path.

## Historical checkpoint — 2026-12-05 (superseded by the current root stage summary)

The NodeRuntime provider factory, same-journal/receiver assembly, exact closure
publication upload and receipt-failure outbox/occupancy retention are implemented
in the uncommitted worktree on `d9abdc64`. Root independently reran qualification
composition, qualification HTTP and this Node integration file after removing
unused test scaffolding: **42 passed in 25.54s**. The seven newly added Python
files in the qualification/runtime-alias/Node slice pass their full Ruff checks.

This remains L2: `LocalHubTransport` calls the original command repository;
capability guard/prepare and retained Linux controller are fixture ports. The
real fixed pytest subprocess proves recipe/capture plumbing, not Linux
confinement. Current-credential authentication is verified in the separate
qualification HTTP suite, not yet through this full Node dispatch/receipt path.

The root's expanded fixed-test regression at that checkpoint was **1824 passed, 3
failed, 3 skipped**. The original coordinator-to-Node positive test stopped at
`ready` with zero dispatch/runner/terminal receipts; control release and atomic
settlement were unavailable in that historical snapshot. Preserve the old RED
evidence and exact closure mismatch refusal; it is superseded by the current
root stage summary.

Current root evidence: provider-None and reconstructed nonempty-provider restart
replay are verified; a fresh provider with empty in-memory request/claim/witness
state retransmits the exact NodeJournal receipt without rerunning pytest. The
coordinator terminal handoff and terminal-authority retry/replay checks now have
L2 evidence. The eight-file core regression is **158 passed in 368.99s**, and the
AF-3 settlement/control/receipt/authenticated-Node selection is **109 passed in
266.27s**. The fixture remains L2 and does not prove Linux qualification,
physical-stop authority or L3/L4 release.

## Global Constraints

- Keep `tools/platform/workflow_fixed_test_provider.py`, `tools/platform/journal.py`, and `fleet_core/workflow/dag_fixed_test_codec.py` frozen for this integration slice.
- Do not enable or register the production provider gate.
- Do not modify settlement, backup, AF3 receipt/closure writers, or root qualification/observation code.
- Preserve no-provider refusal as a negative contract. Positive schema-2 checks use the concrete provider and `validate_captured`; obsolete RED probes must not retain artificial `pytest.fail` or v1 `runner.run` expectations.
- The positive test must enter through `NodeRuntime.poll_once()` and the original signed command poll/receipt transport; direct provider calls are not integration evidence.
- The L2 fixture must use the controller's registered fixed recipe argv and a real pytest subprocess, then capture stdout, stderr, and JUnit.
- Preserve manual-only recovery as lookup-only: missing durable history remains unknown/deferred with occupancy retained and never reruns pytest.
- Encode all files as UTF-8 without BOM and do not commit or push from this worktree.

## File Map

- Modify: `tools/platform/node_runtime.py` only if explicit provider assembly needs a narrow constructor seam; no production registration or gate changes.
- Modify: `tools/platform/node_client.py` only if the existing poll/claim/receipt path drops the concrete provider result or recovery status; preserve current journal and receipt semantics.
- Modify: `tools/platform/workflow_remote_test.py` only if NodeRuntime wiring exposes an existing consumer seam that the concrete provider needs; preserve fixed recipe and first-claim/fence checks.
- Create/modify: `tests/test_workflow_fixed_test_node_provider_integration.py` for the correctly assembled positive L2 integration and replay/recovery/cancellation assertions.
- Update: `tests/test_workflow_dag_fixed_test_dispatch.py` and `tests/test_workflow_dag_fixed_test_dispatch_review.py`; retain no-provider refusal and lookup-only recovery, while removing obsolete artificial RED expectations.
- Create: this plan at `docs/superpowers/plans/2026-12-05-fixed-test-node-provider-integration.md`.

## Task 1: Establish the RED baseline

**Files:**
- Test: `tests/test_workflow_dag_fixed_test_dispatch.py`
- Test: `tests/test_workflow_dag_fixed_test_dispatch_review.py`
- Test: `tests/test_workflow_fixed_test_node_provider_integration.py`

- [x] Convert the old dispatch probes to real no-provider refusal and lookup-only recovery tests.
- [ ] Run the new integration test file if present and record each failure before changing runtime code.
- [x] Confirm the positive path is covered by the concrete-provider L2 fixture and `FixedTestRunner.validate_captured`; the old fixture remains a no-provider negative fixture.

Expected baseline command:

```bash
PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_dag_fixed_test_dispatch.py \
  tests/test_workflow_dag_fixed_test_dispatch_review.py \
  tests/test_workflow_fixed_test_node_provider_integration.py --tb=short
```

## Task 2: Add the correctly assembled L2 fixture

**Files:**
- Test: `tests/test_workflow_fixed_test_node_provider_integration.py`

- [ ] Build the signed admitted schema-2 command with the existing `NodeFixture` source receipt and command repository helper.
- [ ] Construct a retained fixture controller using the provider fixture's exact Linux slot facts and anchors, then monkeypatch only that fixture controller's `execute()` to run `self.profile.argv` in the materialized source root with bounded pipes and JUnit collection.
- [x] Create `RetainedLinuxFixedTestProvider` with the original source admission, controller, anchors, receiver, journal, closure publisher and issuer through `NodeRuntimeConfig.fixed_test_execution_provider_factory`.
- [ ] Configure `NodeRuntimeConfig` with signed capability reporting, `tool.workflow.test`, `artifact.receive`, the fixture input directory, and the existing local transport. Do not set a production provider default.
- [ ] Route the command through `runtime.poll_once(limit=1)` and assert exactly one poll claim, one provider execution, one real pytest subprocess, one receipt, and a succeeded Hub command row.
- [ ] Assert the returned result contains passed test data, captured stdout/stderr and JUnit, and that `NodeJournal.terminal_receipt()` and the original Hub receipt reader accept the same terminal result.

## Task 3: Verify replay and uncertainty through NodeRuntime

**Files:**
- Test: `tests/test_workflow_fixed_test_node_provider_integration.py`

- [x] Replay the terminal command through the Node journal and assert the provider's real pytest execution occurs exactly once.
- [ ] Remove or omit the durable journal binding before a manual-only recovery attempt and assert `recover_fixed_test()` returns unknown/deferred with `occupancy_retained=True`; assert the fixed recipe is not invoked.
- [ ] Exercise cancellation or a controller stop failure through the assembled runtime path and assert the Node receipt is uncertain/unknown, the provider retains occupancy, and `release()` is never called.
- [ ] Preserve source receipt scope, signature, command identity, and first-claim/fence checks by asserting tampered command variants fail before pytest starts.

## Task 4: Implement only the minimal assembly seam

**Files:**
- Modify only the one of `tools/platform/node_runtime.py`, `tools/platform/node_client.py`, or `tools/platform/workflow_remote_test.py` whose existing seam is proven insufficient by the RED test.

- [ ] Reuse `NodeRuntimeConfig.fixed_test_execution_provider` as the explicit injection point and keep `NodeRemoteTestExecutor`'s provider and expected journal references aligned with the runtime's journal instance.
- [ ] If a seam is missing, add the smallest typed change that preserves the sequence `poll → claim_fixed_test → execution fence → provider → _finish_fixed_test_result → NodeClient receipt → Hub record_receipt`.
- [ ] Do not add a second dispatch path, arbitrary argv input, provider acquisition, release, settlement, or production enablement.

## Task 5: Verification and handoff

- [x] Run the new integration tests and the updated no-provider/lookup-only dispatch tests as green contracts.
- [ ] Run the focused provider/Journal/receipt regression suite to detect accidental baseline changes.
- [ ] Run `compileall`, `git diff --check`, and inspect the final diff for forbidden production gate, settlement, backup, qualification, or receipt-writer edits.
- [ ] Report exact commands/results, the L2 boundary, and any remaining unimplemented production gate or live Linux qualification work.
