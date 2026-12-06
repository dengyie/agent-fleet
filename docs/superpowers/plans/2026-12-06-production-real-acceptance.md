# Production Capability and Real Environment Acceptance Plan

> **For agentic workers:** Use the available `executing-plans` skill task by task. The user has authorized delegated implementation and real environment acceptance; continue through verification without another planning approval.

**Goal:** Close the remaining production execution paths and obtain reproducible evidence from actual runtimes, accounts, operating systems and the established release pipeline.

**Architecture:** Extend the original Workflow coordinator, NodeJournal, authenticated receipts, ArtifactStore and settlement writer. Keep execution authority attached to the original account, command, retained controller and writer; a successful transport response is never a replacement for execution or physical-stop evidence.

**Tech Stack:** Python, SQLite, signed Hub/Node commands, Linux cgroup v2/bubblewrap/libseccomp, Codex app-server 0.160.0, existing browser and release tooling.

## Global constraints

- Development worktree: `codex/tarobird-deep-development`; starting code/document checkpoint `06924dc21fa7cc41959f83af255e49097696e7ba`. Preserve primary `main` and concurrent agents' edits.
- Encode all changed files as UTF-8 without BOM. Preserve raw acceptance evidence in private directories; publish only sanitized manifests.
- Obtain approval before downloading any single software/binary file larger than 10 MB. Reuse installed runtimes; check dependency sizes first.
- A skip, fixture, HTTP acknowledgement, empty usage response, lease expiry or bare process exit cannot satisfy real execution, zero usage, device delivery or physical-stop acceptance.
- New gates stay closed until their actual scope passes. Report each family/OS and evidence level independently. Overlapping test selections are never summed.
- Preserve the public-history push guard and existing deployment receiver. A release candidate must be based on public main; do not push private development history or hand-copy application files over production.
- Before a production migration, prove a complete snapshot and restore of the exact candidate, preserve rollback and post-snapshot dispatched operation evidence.

## File and ownership map

| Owner | Files / boundary | Required result |
|---|---|---|
| Linux agent | `tools/dev/linux_fixed_test_live_probe.py`, Linux controller/keeper/runtime inventory, corresponding tests, `docs/development/agent-workbench/linux-live-qualification.md` | Real delegated cgroup and namespace/security qualification, retained cancel/timeout stop evidence |
| DAG agent | Workflow preparation/candidate/admission/history/reader24 dispatch and execution readers; narrow DAG branch in `hub/infrastructure/artifact_input_repository.py`; original coordinator and related tests | Two sequential fixed-test steps, then a serial diamond, with authenticated predecessor settlement and restart/replay |
| AF3 agent | Fixed-test provider/witness/NodeJournal, stopped result wire branch, terminal/control/settlement readers and tests | Cancel/timeout after actual start reaches authenticated terminal settlement and safe release |
| Root | Cross-package integration; `tests/manual/workflow_live_pilot.py`, `tests/manual/workflow_live_codex.py`; native launcher/source analysis; public release candidate; evidence and documentation | Independent real execution, exact-candidate verification and release/recovery acceptance |

## Current checkpoint (2026-12-06)

Implementation and real environment acceptance are in progress on top of
`06924dc2`; the working changes are not a production release. The public
candidate is being integrated with public main `2a0c587e`, preserving its
transcript, AGY, deployment and Windows CI additions. The candidate is not
deployed and all new production gates remain closed.

The retained Linux suite passed all four cases on Debian 12 without kernel or
controller substitutions. The independent bubblewrap suite separately passed
five cases. Reader24 two-step and serial-diamond execution and authenticated
stopped settlement have local L2 evidence. The v1 real-model pilot passed its
automated checks on the earlier pinned baseline; human acceptance is still
outstanding. Native r3 failed its second-turn interrupt, so native acceptance
and production authority remain unverified. Complete settled-history backup,
exact-candidate CI/release/restore/rollback and remaining device/family journeys
are still open.

## Task 1: Real Linux authority

- [x] Run the original opt-in Linux probe in a task-owned directory and delegated transient systemd cgroup. Record kernel, runtime, bwrap, source hashes and full JUnit/stdout.
- [x] Prove source and runtime boundaries, isolated namespaces/network, seccomp, controller limits, retained descriptors and `cgroup.events populated=0` after stop.
- [x] Add explicit `request_stop(reason)`, `confirm_stopped_execution()` and `validate_stopped_execution(evidence)` to the retained controller path. Reject ordinary stop/socket loss/process exit as cancellation authority.
- [x] Run the retained controller against the recorded attempt-17 source overlay: 4 passed, 0 skipped; retain earlier failing attempts. Run the independent probe separately: 5 passed, 0 skipped.
- [ ] Rerun all required Linux live cases on the final integrated public candidate in the same CI run used for release. Reject skipped, missing or empty JUnit; isolated controller evidence alone does not qualify production Hub/Node composition.

The actual host/runtime, source manifests, fixes and invocation are documented
in [Linux live qualification](../../development/agent-workbench/linux-live-qualification.md).
Attempt 17 verifies successful/failed pytest, exact mount/runtime inventory,
4 MiB HOME/TMP tmpfs, no host/source/network access, explicit cancel/timeout
with detached descendants, original stopped evidence, closure and release.
The independent wrapper still reports `qualified=false`,
`execution_authorized=false`, `external_review_required`.

## Task 2: Authenticated stopped execution

- [ ] Capture a failing end-to-end cancel/timeout after actual execution start.
- [x] Introduce a separate `dag-fixed-test-stopped` result containing an exact terminal reason and original request/result/controller binding. Generate no successful-test report or JUnit for this branch.
- [x] Keep the Command transport `succeeded` meaning only an authenticated result was produced. Map inner cancellation to Workflow cancelled and timeout to failed; the completed-result parser must reject stopped payloads.
- [x] Persist result, witness and closure atomically under the same original Journal claim/fence. Replay exactly once after restart without a second pytest process.
- [x] Verify local settlement/release, tamper rejection, timeout/cancel distinction, old-reader separation, credential rotation and exact receipt replay. No-start remains unknown.
- [x] Verify plain/encrypted backup of an un-settled stopped receipt and quarantined restore: schema is frozen, Command is unknown, no output refs are invented, and execution is not repeated.
- [ ] Extend the original offline consumer for already settled stopped history and verify exact-candidate backup/restore. Current `test_settled_stopped_backup_keeps_existing_offline_consumer_gate` expects `workflow_fixed_test_terminal_authority_unavailable` and no destination snapshot; this rejection is a guard, not completed restore support.

The total owner's fresh stopped selection is **70 passed in 181.23s** across
`tests/test_dag_fixed_test_stopped.py`,
`tests/test_workflow_fixed_test_stopped_provider.py`,
`tests/test_workflow_fixed_test_stopped_control.py`,
`tests/test_workflow_fixed_test_stopped_terminal.py` and
`tests/test_workflow_fixed_test_stopped_recovery.py`. It exercises the original
Journal/receipt/coordinator path locally with explicit controller ports;
real retained physical-stop evidence is separately recorded in Task 1.
The pre-fix end-to-end failure capture remains unchecked until its evidence
is registered; passing tests alone do not prove that earlier step.

## Task 3: Real multi-step DAG

- [x] Replace pristine-root-only admission with original-writer validation of every executed predecessor using `Settlement.verify_released_in_writer()` and current consumer zero footprint.
- [x] Reuse the existing root ledger and charged amount atomically; never reset the budget to admit a child.
- [x] Extend only explicit reader24 dispatch/recovery paths. Keep reader21/23 legacy acceptance strict.
- [x] Execute two dependent fixed-test steps through the original app/Node path, real pytest, authenticated receipt, publication and settlement.
- [x] Execute a serial diamond and join; reject altered ancestors, failed required predecessors, stale registration/policy/resource/budget and duplicate execution after restart.
- [x] Record serial execution accurately. Multi-slot concurrency requires a distinct capacity/physical-resource acceptance run.

The [multistep implementation plan](2026-12-06-fixed-test-multistep.md) records
all **23** new cases and the observed REDs. Actual pytest, authenticated Node
receipt, publication, settlement and Hub recomposition execute; Linux syscall
ports remain L2 fixtures. Scope is direct authorized source, generation one,
serial fixed tests. Concurrent physical slots, code/review producers, later
retry generations and user-facing graph creation require distinct acceptance.

- [ ] Extend completed multi-step backup/restore through the original offline consumer. `platform_backup._validate_admitted_fixed_test_shape` currently accepts exactly one current generation without terminal proof, held capability/lease and reserved/unknown accounting. It rejects settled/multiple-generation histories rather than silently dropping their authority.

## Task 4: Existing real model workflow

The isolated acceptance worktree pins checkpoint `06924dc21fa7cc41959f83af255e49097696e7ba` so concurrent development cannot alter a running probe. This initial run establishes the inherited workflow baseline; rerun against the integrated candidate after changes.

```sh
python3 tests/manual/workflow_live_pilot.py \
  --evidence-root <acceptance-evidence-root>/tarobird-live-20261206-r1 \
  --run-live
```

- [x] Verify installed Codex 0.160.0, unambiguous native binary, sandbox-exec and existing explicit bearer provider without printing credentials.
- [x] Run the original pilot: real developer, independent reviewer, fixed tests, artifact downloads/digests and logout/session recovery. Evidence: `<acceptance-evidence-root>/tarobird-live-20261206-r1/result.json`.
- [x] Inspect the actual generated source and evidence. The result is `automation_passed_awaiting_human` with `human_acceptance=not_performed`, 31 JUnit cases, five artifacts and unchanged source verification; automated acceptance does not claim the user's review.
- [x] Record the actual macOS sandbox: the fixed-test factory is `tests/test_workflow_sandbox.py::isolated_test_backend`, which invokes real `/usr/bin/sandbox-exec`; the model CLI bridge in `tests/manual/workflow_live_codex.py` independently confines developer/reviewer processes with stage-specific write access and permits network for provider calls. Its location in a test helper does not make the OS sandbox simulated. This v1 pilot does not establish schema2 Linux or native steer authority.
- [ ] Perform human acceptance and rerun the pilot on the final integrated public candidate.

R1 completed in **271.17s**, at the pinned `06924dc2` source, with **31 JUnit
cases**, **5 artifacts** and `source-verification.json` reporting no changed
source. `production_release_ready=false` is preserved.

## Task 5: Native input, delegation and remaining workbench packages

- [x] Verify installed Codex 0.160.0 initialize, thread start and steer against actual messages in native r3. Acknowledgement and text matched; the steered turn completed.
- [ ] Complete actual interrupt and matching interrupted completion. R3 started two turns but the second-turn interrupt returned `codex_app_server:server_error`; `result.json` is `failed`, not a successful native acceptance run. The [official app-server protocol](https://developers.openai.com/codex/app-server) is guidance; installed generated protocol and actual messages determine version support.
- [ ] Connect the original launcher/account/writer source to `RuntimeInputBindingRepository`; never populate it from transcript metadata or an observation callback. Record real account revision and original runtime generation lifecycle.
- [ ] Exercise original Hub permit → owner mailbox → native steer/interrupt → matching completion → writer release, with account rotation, stale generation, revocation and transport-unknown recovery.
- [ ] Complete G's original child reservation/usage authority before permitting delegated execution. A real CLI call alone cannot prove a hard provider budget or child settlement.
- [ ] Run Q/W/R/C/S/O journeys against the same integrated candidate. Distinguish real runtime occupancy from quota observations, and actual browser/mobile arrival from provider acknowledgement. Unsupported family/OS combinations stay explicit until executed.

Native r3 evidence is retained at
`<acceptance-evidence-root>/tarobird-native-20261206-r3/result.json`.
It explicitly records `hub_permit_verified=false`,
`original_account_source_verified=false`, `writer_release_verified=false` and
`production_ready=false`. Passing bootstrap/steer does not close the original
launcher → account revision → Hub permit → owner mailbox → runtime generation
→ matching completion → writer release chain. Account rotation, revocation,
transport-unknown recovery and remaining family/OS combinations stay open.

## Task 6: Exact candidate release and recovery

- [ ] Review all agent diffs and run focused regressions, then required release checks. Record command, source SHA/diff, elapsed time, pass/fail/skip counts and evidence paths.
- [ ] Prepare a public-compatible branch from fresh public main, transferring reviewed sanitized changes while preserving recent production fixes. Run the private-history/security guard unchanged.
- [ ] Run complete CI on that exact candidate, including Linux qualification, Windows NTFS, macOS, browser journeys, package manifests and clean-checkout release evidence.
- [ ] Recheck production receiver state and disk admission; create full snapshots for every configured database plus transcript-compatible rollback data. Restore to an isolated environment and verify receipt/unknown/quarantine semantics.
- [ ] Release through the existing receiver, validate the deployed SHA and dedicated-account journeys, then exercise the documented rollback path without losing new operation evidence.
- [ ] Update workbench README, delivery register, references and the canonical Obsidian entry on vault `master`, with actual achieved scope and remaining limitations.

## Current evidence ledger

Counts below are separate, overlapping selections; never sum them into a
repository-wide pass count. The root owner supplied fresh terminal observations
for the four local rows; these outputs were not saved as persistent logs.

| Evidence | Observed result | Scope and location |
|---|---|---|
| `06924dc2` | Existing committed checkpoint | Baseline; subsequent working changes still require final integration verification |
| Debian 12 independent probe, attempt 3 | 5 passed, 0 skipped, 1.55s | `remote-evidence/attempt-3/run-hjr8z_tu/pytest-results.xml`; SHA-256 `4b212f3710ee68c8b17728049ae4c6e70a2d3ddb2e7c9bb8cfd91b7eadca2326` |
| Debian 12 original controller, attempt 17 | 4 passed, 0 skipped, 28.98s | `final-live-evidence/evidence/attempt-17-retained-suite/pytest-results.xml`; SHA-256 `9e45abfe67007356991990688c66e9b97cf7eb234b613769c1d0576fd397f135`; overlay/source manifest pin exact bytes |
| Root integration + multistep + delivery | 39 passed in 190.67s | Command below; includes the 23 multistep cases; local L2 controller ports |
| Root stopped five-file selection | 70 passed in 181.23s | Modules listed in Task 2; root terminal observation |
| Root Codex codec/bootstrap/runtime/binding selection | 604 passed in 14.11s | Exact selection command not retained; root terminal observation, no real production-authority claim |
| Root Linux controller/cgroup/wrapper/live local selection | 161 passed, 5 skipped in 1.92s | Exact selection command not retained; root terminal observation; skipped opt-in cases are not live evidence |
| Actual CLI pilot r1 | `automation_passed_awaiting_human`, 271.17s | Pinned `06924dc2`, 31 JUnit cases, 5 artifacts; human acceptance not performed |
| Native app-server r3 | `failed` | Initialize/thread/steer successful, second-turn interrupt `server_error`; production authority unverified |
| Public release candidate | Integration in progress, not deployed | Incorporating public main `2a0c587e`; complete exact-candidate CI, snapshot/restore and release/rollback pending |
| Production receiver | Root read-only observation, unrelated release | Run `47589937358` rolled back; live `6fa0df77`, health okay, disk approximately 3.6 GB at inspection; recheck before release |

The exact retained root command for the 39-case selection was:

```sh
python3 -m pytest tests/test_workflow_dag_fixed_test_integration.py tests/test_workflow_fixed_test_multistep.py tests/test_workflow_fixed_test_delivery_authority.py -q
```

Linux evidence paths in the table are relative to the private retained root
`<private-evidence-root>/linux-qualification-20261206-06924dc2`.
The final candidate must rerun the independent cgroup case, all five probe cases
and all four retained-controller cases in a real delegated environment. Generic
pytest skip suppression cannot stand in for that required same-run evidence.
The production observation is time-bound and is not this feature's L4 evidence.

Parent documents: [workbench README](../../development/agent-workbench/README.md), [delivery register](../../development/agent-workbench/delivery.md), [development plan](2026-12-05-tarobird-deep-development.md).
