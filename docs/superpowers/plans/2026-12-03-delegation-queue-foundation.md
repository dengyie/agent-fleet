# Delegation Queue Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement task-by-task. Root has authorized inline execution and owns final review and commit; do not spawn, stage or commit.

**Goal:** Deliver G3a1: isolate the original N fallback lane exemption, add same-Task-handle metadata admission, and retain source fences until the original Q transaction has committed or rolled back and closed.

**Architecture:** Keep Q/N in the original Supervisor commands DB. A private call-scoped permit binds one connection and one exact rejected steer/lane; a reserved item ID alone conveys no authority. Original Q owns an outer resource stack and inner S transaction, preserving S→T order; ordinary Q enters no Task resource. Native G stays unsupported.

**Tech Stack:** Python 3.10+, existing SQLite stores, application services and pytest. No dependency, new dispatcher, public route, schema or G2c execution feature.

## Global Constraints

- Protected main worktree remains unchanged; isolated branch is `codex/agent-workbench-prompt-queue`.
- All changed code/documents use UTF-8 without BOM; preserve unrelated work packages.
- Lock order is Supervisor writer **S → Task fence T**. Never enter S while holding T.
- Permit issuance and consumption both inspect the exact rejected/current N lane on the same active S handle. Public Q routes/model bodies cannot supply a permit.
- Supplied Task metadata connections must be active and bound to the exact Task DB; readers execute only metadata SELECTs, no schema initialization, WAL negotiation, extra handle or provider-account lookup on T.
- Legacy `TaskService.assert_session_account(..., connection=S)` remains compatible. Explicit `task_connection` and `supervisor_connection` distinguish the databases; ambiguous dual Supervisor arguments fail closed.
- Resource exit occurs after S commit/rollback **and close**. A source cleanup error after commit must expose committed state; it cannot imply rollback.
- No G association/schema shell, native intent, G body policy or G receipt lookup is added. These are G3a2. No native delegation or hard execution budget is enabled.

## Verified Source Evidence

| Source | Verified behavior | Consequence |
|---|---|---|
| `hub/infrastructure/prompt_queue_repository.py:335-375` | Non-None `pqi_ri_*` IDs currently bypass `runtime_input_lanes`. | Replace the implicit string privilege with an exact typed permit. |
| `hub/infrastructure/runtime_input_fallback.py:110-164` | Exact rejected steer/outcome/lane proof, Q insert and exact lane deletion share S. | Retain the owner and transaction, add a private permit there. |
| `hub/application/runner_service.py:88-100`, `provider_account_repository.py:104-111,291-334` | Runner lease holds account S until Task lease T commits. | G must use S→T. |
| `workbench_profile_service.py:198-212`, `provider_account_repository.py:350-380`, `agent_profile_repository.py:556-593` | Profile launch holds S before creating Task in T; `test_agent_profile_admission.py:352-401` has a concurrent contender. | T→S would create a lock cycle against two production paths. |
| `prompt_queue_repository.py:83-99` | `_transaction` commits/rolls back after its yield, then closes S. | Resource stack must wrap this whole context; a nested fence in `promote` would release before S commit. |
| `task_repository.py:213-225,647-676` | Existing metadata reader opens its own RO handle; normal `_connect` negotiates WAL. | Reuse a validated existing T handle for the bounded metadata query. |
| `task_service.py:240-268`, `prompt_queue_service.py:35-69,349-360` | The legacy `connection` argument belongs to S provider-account admission; Task lookups currently open other handles. | Add split-handle plumbing; never send T to provider-account reads. |

## G2c Evidence Preserved for the Larger Plan

This section records boundaries, not implementation scope:

- `tools/agent-runner.py:593-617` runs vendor CLI subprocesses; `tools/adapters/base.py:22-27` exposes exit/log/timed-out/aborted only. The wrapper cannot count or gate internal physical provider requests.
- `hub/platform/runtime/native.py:113-150,170-171` admits per logical step, settles after response and checks `max_tokens` afterwards. `OpenAICompatibleProvider` defaults to three retries (`openai_compatible.py:656`) and sends no token cap (`:697-705`); a logical request can produce several physical POSTs (`:708-740`). Missing usage normalizes to zero in existing usage accounting, which must not become G's unknown-evidence policy.
- `tools/agent-runner.py:_result_body:274-287`, `RunnerService.result:138-175`, and Task result DDL `task_repository.py:144-153` lack complete usage/request/termination evidence. The runner currently drops even `timed_out/aborted`.
- Original `complete_task:978-1036` is the right eventual settlement seam: exact attempt/nonce/machine/current-state fence and result/terminal state commit already share T. Cancel fences old completion; late execution evidence therefore needs append-only retained-attempt identity and must never alter cancelled Task state.
- `tools/supervisor/continuation_capture.py:487-496` waits with `timeout_s=float('inf')`. Hub reservation alone cannot prove finite native active seconds or provider termination.

### Reproduce Logical vs Physical Requests in Memory

Run from the repository with Python; the injected transport makes no network request and final-only runtime invokes no tools or filesystem operations:

```python
import json
from hub.platform.providers.openai_compatible import OpenAICompatibleProvider, TransportResponse
from hub.platform.runtime.base import RuntimeLimits
from hub.platform.runtime.native import NativeAssistantRuntime


class Transport:
    def __init__(self):
        self.calls = []

    def request(self, **request):
        self.calls.append(request)
        if len(self.calls) == 1:
            return TransportResponse(503, {}, b'{}')
        body = {"choices": [{"message": {"role": "assistant", "content": "ok"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 6, "completion_tokens": 4, "total_tokens": 10}}
        return TransportResponse(200, {}, json.dumps(body).encode())


transport = Transport()
provider = OpenAICompatibleProvider(model="fixture",
    endpoint="https://example.invalid/v1/chat/completions", api_key="fixture",
    transport=transport, max_retries=1, sleeper=lambda _: None)
runtime = NativeAssistantRuntime(provider, None,
    limits=RuntimeLimits(max_steps=1, max_tokens=1))
result = runtime.run(run_id="fixture", owner_id="owner", epoch=1, messages=[], tools=[])
payload = json.loads(transport.calls[-1]["body"])
assert (len(transport.calls), result.usage.provider_requests, result.usage.total_tokens) == (2, 1, 10)
assert result.state == "failed"
assert "max_tokens" not in payload and "max_completion_tokens" not in payload
```

This is an in-memory software-boundary fixture, not provider/OS acceptance. It demonstrates that the response can consume ten tokens before a one-token runtime limit rejects it and that logical requests undercount physical retries. A final `ModelResponse(usage=None)` instead normalizes measured tokens to zero. G2c must retain unknown evidence rather than interpret zero as proven spend.

## File Structure and Interfaces

| File | Responsibility |
|---|---|
| `hub/domain/prompt_queue_ports.py` | Typed `QueueSourceReleaseError` with the original S commit outcome (`True`, `False`, or unknown `None`). |
| `hub/infrastructure/prompt_queue_repository.py` | Private exact fallback permit, source resource owner, post-commit cleanup error state. |
| `hub/infrastructure/runtime_input_fallback.py` | Issue/consume permit inside original N rejected-fallback transaction. |
| `hub/infrastructure/task_repository.py` | Exact Task connection validation and indexed same-handle metadata reader. |
| `hub/application/task_service.py` | Split Task/Supervisor admission handles, legacy S compatibility. |
| `hub/application/prompt_queue_service.py` | Internal split-handle admission path; current Q callback unchanged. |
| `tests/test_delegation_queue_foundation.py` | Real lane bypass, exact permit, metadata handle isolation, S→T commit/rollback/cleanup evidence. |
| `docs/superpowers/plans/2026-12-02-agent-delegations.md` | Correct lock order and reference this staged plan. |

No other production file is authorized; request root-owned interface approval before expanding scope.

### Task 1: Private Exact Rejected-N Permit

**Interfaces:** `_issue_rejected_runtime_fallback_permit(conn, *, request_id, session_id)` returns a sealed internal permit. `_submit_in_transaction(..., item_id=None, _fallback_permit=None)` requires it for any reserved identity. Permit identity includes exact connection/request/session/command/generation and a private module seal, with the current rejected lane re-read at use.

- [x] Write RED in `tests/test_delegation_queue_foundation.py`: install real N lanes in pending/accepted/rejected/unknown state, call protected Q submit with legitimate `_QUEUE_WRITER` and a non-None reserved ID but no permit; require `writer_busy` and no new item. The old implementation accepts it, so this is a real failure.
- [x] Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_delegation_queue_foundation.py -q -p no:cacheprovider --tb=short` and retain the failure.
- [x] Implement permit issuer/validator in `prompt_queue_repository.py`; ordinary ID cannot bypass lane. Issue only after exact rejected steer/outcome/lane SQL proof, require same connection at consumption, and recheck still-current lane before insert. Reject fabricated permit, wrong connection/session/ID, changed command/generation, non-rejected or interrupt source.
- [x] Update only `runtime_input_fallback.submit` to issue the permit after its current checks and pass it with the request-derived reserved ID. Retain encrypted-body authentication, exact lane deletion, no second command, rollback and idempotent replay.
- [x] Verify green with the new tests and `tests/test_runtime_input_queue_fallback.py`, `tests/test_runtime_input_queue_fallback_http.py`, `tests/test_prompt_queue_repository.py`.

### Task 2: Same-Handle Metadata Admission

**Interfaces:**

```python
SqliteTaskRepository.get_session_account_binding(attempt_id, machine_id, *, connection=None)
TaskService.assert_session_account(session, actor, *, connection=None,
    task_connection=None, supervisor_connection=None)
PromptQueueService._account_binding(row, actor, *, connection=None,
    task_connection=None, supervisor_connection=None)
```

- [x] Write RED: supplied active T returns only admission metadata while all secondary Task connection methods are patched to fail. Wrong DB/inactive connection and ambiguity between legacy `connection` and `supervisor_connection` reject. Two real handles are passed to TaskService and the provider stub must receive only S.
- [x] Run the new tests with `-k same_handle`; record the unsupported connection-keyword failure.
- [x] Factor the existing bounded metadata SQL into a validated supplied-handle path. Verify exact main DB, active transaction and supported row shape; do not mutate connection/PRAGMA/transaction ownership. With no supplied handle retain original RO `BEGIN` behavior.
- [x] In TaskService use the metadata reader only when `task_connection` is supplied. Keep current legacy reads otherwise for compatibility. Reject simultaneous legacy and explicit S arguments, then pass only S into `_assert_provider_account`. PromptQueueService's split path invokes the source-owned admission callback with explicit argument names, with no fallback that discards the supplied T handle.
- [x] Run the new tests plus `tests/test_agy_session_admission.py`, `tests/test_prompt_queue_authority.py`, `tests/test_agent_profile_admission.py`.

### Task 3: Original Q Owner Resource Lifetime

**Interface:** private `_writer_transaction()` yields `(connection, resources)` where resources is an `ExitStack`. Original `promote` enters this context with an empty stack. Future association owners can enter T only after S has begun.

- [x] Write RED: use separate real S and T SQLite files. Enter S first; enter a Task `BEGIN IMMEDIATE` fence through the yielded stack. Start an independent revoke writer and prove it cannot complete while T is held. At S COMMIT/ROLLBACK trace callback assert T remains active. At T resource exit assert S connection is already closed; only then allow revoke to finish. Add a cleanup failure after S commit and require explicit committed state.
- [x] Run the new tests with `-k resource_lifetime`; retain missing `_writer_transaction` failures.
- [x] Implement the owner using the following ordering, plus explicit exception mapping:

```python
with ExitStack() as resources:
    with self._transaction(write=True) as connection:
        yield connection, resources
# S transaction exits and closes before resources exit.
```

- [x] Record S commit success before resource exit; if resource cleanup raises, expose bounded `queue_source_release_unknown` with `committed=True`, or `queue_source_release_failed` with `committed=False` after rollback. A post-commit resource exception cannot enter the original S rollback handler. Preserve an original transaction error when no resource cleanup error occurs.
- [x] Replace only original `promote`'s writer owner with `_writer_transaction`; do not change enqueue signature/dispatcher/state machine or enter any Task resource for ordinary Q.
- [x] Run the new concurrency tests and original queue dispatcher/repository/authority tests, N fallback tests, and Profile/Runner/health admission regressions.

## Checkpoint Verification

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_delegation_queue_foundation.py tests/test_prompt_queue_repository.py tests/test_prompt_queue_dispatcher.py tests/test_prompt_queue_authority.py tests/test_runtime_input_queue_fallback.py tests/test_runtime_input_queue_fallback_http.py tests/test_agy_session_admission.py tests/test_agent_profile_admission.py tests/test_task_store.py -q -p no:cacheprovider --tb=short
ruff check --select E9,F63,F7,F82,F401,UP --target-version py310 hub/domain/prompt_queue_ports.py hub/infrastructure/prompt_queue_repository.py hub/infrastructure/runtime_input_fallback.py hub/infrastructure/task_repository.py hub/application/task_service.py hub/application/prompt_queue_service.py tests/test_delegation_queue_foundation.py
git diff --check -- hub/domain/prompt_queue_ports.py hub/infrastructure/prompt_queue_repository.py hub/infrastructure/runtime_input_fallback.py hub/infrastructure/task_repository.py hub/application/task_service.py hub/application/prompt_queue_service.py tests/test_delegation_queue_foundation.py docs/superpowers/plans/2026-12-02-agent-delegations.md docs/superpowers/plans/2026-12-03-delegation-queue-foundation.md
```

After focused green, run all Q/N and Task/account/profile/health regression files selected by root, AST Python 3.10/UTF-8 checks, then record owned-file SHA-256 manifest and exact fresh output. Freeze owned files; root reviews and commits. This checkpoint does not claim native delegation, hard token limits, physical request accounting or finite provider execution deadlines.


## G3a1 Checkpoint Evidence — 2026-12-03

- Real RED: new foundation tests initially reported `29 failed in 0.80s`. The four original-lane cases failed because old code accepted the reserved ID while a pending/accepted/rejected/unknown N lane existed (`DID NOT RAISE QueueError`). Missing APIs failed as expected. A retained-attempt fixture initially omitted two required completion arguments; after correcting only the fixture it failed for the expected unsupported `connection` keyword before implementation.
- Initial green: foundation plus original Q repository and rejected N fallback/HTTP suites reported `129 passed in 3.47s`.
- Expanded focused green: Q repository/dispatcher/authority, N fallback/HTTP, AGY/Profile admission and Task store reported `267 passed in 6.30s`.
- Broad local run: 44 Q/N, Task, Runner, Profile/account, Provider, Health and G repository/service modules reported `1494 passed, 8 skipped in 58.85s`. A separate `-rs` run established all eight skips as the existing Q browser tests requiring `FLEET_PLAYWRIGHT_MODULE` (four frontend, four identity-lifecycle cases), not skipped foundation coverage.
- Final self-review strengthened the permit outcome join to require both the original request ID and original command ID; the new mismatch case plus foundation and both fallback modules then reported `107 passed in 3.41s`. This final run contains 46 foundation tests. Root will independently re-run the full 44-module set, including Chrome acceptance, against the frozen SHA manifest.
- The documented fake-transport provider example was executed as written and passed without network. It remains evidence of current software limits, not hard-budget acceptance.
- CI-selected Ruff rules plus UP with Python 3.10 target passed. Seven owned Python files parse with Python 3.10 grammar; all nine owned files are UTF-8 without BOM. Scoped `git diff --check` passed. Root owns final independent validation and commit.
- Native delegation remains unsupported. No G association/schema, new public API, G2c execution budget or G3b intent dispatch was added. Ordinary Q enters an empty source-resource stack and acquires no Task fence. Source-fenced account admission fails closed if T and S are the same handle, if the required existing S handle is absent, if legacy and explicit S arguments conflict, or if a provider callback cannot reuse S.

### Root integration verification / 2026-12-03

Root independently reviewed the exact nine-file freeze, including exact rejected operation/outcome/lane joins, reserved-ID replay refusal, same-Task-handle metadata reads, split Supervisor/Task arguments and source lifetime through Supervisor close. The root command selected the same 44 regression modules with the installed Chrome runtime (`FLEET_PLAYWRIGHT_MODULE=<playwright-runtime>`, `FLEET_BROWSER_CHANNEL=chrome`): **1503 passed in 94.62s**, no skips. Log: `/tmp/agent-fleet-g3a1-root-fresh.log`. Seven Python files pass the CI Ruff/UP selection and Python 3.10 grammar parsing; all nine frozen files match the worker SHA manifest and decode as UTF-8 without BOM. These are isolated SQLite/browser fixtures; native G and physical execution budget enforcement remain unsupported.
