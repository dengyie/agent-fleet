# Engine Health Explanation UI Implementation Plan

> **For agentic workers:** Use executing-plans task-by-task. Root owns this slice; O5a owns its frozen notification helpers and S5b owns the node publisher.

**Goal:** Show the original authenticated, registered Workflow step's health selection explanation in the collaboration workbench.

**Architecture:** A strict DTO parser and one GET helper use the original API client. A disposable panel opens only on an explicit step button, keeps no persistent state, and fences responses across identity, workflow generation and route lifecycle changes. Original backend policy and account authority remain the only candidate source.

**Tech Stack:** Native JavaScript modules, existing awesome-ui components, CSS tokens, pytest, installed Chrome/Playwright.

## Global Constraints

- UTF-8 without BOM; protected main worktree untouched; independent health gates stay false.
- GET `/api/platform/v1/engine-health/explain` accepts only `workspace_id`, `definition_digest`, `step_key`. No candidate, owner, family, acknowledgment or permission fields.
- At most 256 combined proposals/exclusions; strict original proposal/exclusion fields, safe revisions, fixed reason codes and exact selected-first consistency. Invalid responses produce fixed UI text.
- No automatic requests on mount/resume, storage, selection, admission or business mutation. Account loss removes all identities immediately.
- Reuse inspected `StatusIndicator` and existing `EmptyState` contracts. Adapt the indicator with literal DOM text and a Node-safe import guard; document provenance.

## Task 1: Strict read contract and original client

Files: new `frontend/assets/api/engine-health-contracts.js`; minimal additive `frontend/assets/api/client.js`; new `tests/test_engine_health_frontend.py`.

- [x] Write RED tests for missing parser, extra fields, unsafe numbers, 257 candidates, selected/proposal mismatch, unknown reason codes, forbidden query fields and no fetch on invalid input.
- [x] Run `python3 -m pytest tests/test_engine_health_frontend.py -q -p no:cacheprovider --tb=short` and retain failure evidence.
- [x] Implement `engineHealthQuery({workspace_id, definition_digest, step_key})` and `parseEngineHealthExplanation({ok:true, explanation:{selected, proposals, exclusions}})`. Copy only validated fields into frozen plain values.
- [x] Add `getEngineHealthExplanation(query, {signal}={})`, calling `platformRequest('/platform/v1/engine-health/explain'+queryString(engineHealthQuery(query)), {method:'GET',signal})` and the strict parser. No additional network boundary.

## Task 2: Disposable step explanation panel

Files: new `frontend/assets/views/collaboration/engine-health.js`, `frontend/assets/styles/engine-health.css`, `frontend/assets/ui/StatusIndicator.js`; additive `collaboration.js`, `styles/app.css`, `frontend/THIRD_PARTY.md` and release whitelist.

- [x] Implement `createEngineHealthController({read,onChange})` with `open(context)`, `close()`, `suspend()`, `dispose()`; each transition aborts the prior request and increments an epoch. Only `open` calls `read`. Parse the returned DTO again at the view boundary, publish only if the epoch still matches.
- [x] Implement `mountEngineHealthExplanation(host,{api,identitySignal})`; display candidate counts, snapshot receipt time, quota status and fixed exclusions with literal text. `owner_forbidden` with null identifiers renders generic text. No result is called an execution grant.
- [x] Add one `查看选机依据` button per original collaboration step. `updateWorkflow` clears the panel when workflow identity/revision or selected step generation changes. Suspend/teardown/identity revoke clear the panel and never auto-read on resume.
- [x] Validate no result for unknown/unavailable is rendered as ready; 404 shows disabled/unregistered, 503 shows unavailable, 401/403 remove all candidate identities. Exception/provider text is not displayed.

## Task 3: Browser and integration evidence

Files: new `tests/fixtures/frontend/engine_health_browser.cjs`; extend the new frontend suite.

- [x] Use installed Chrome at 1440/390 with API fixtures. Verify GET-only request shapes, no call before click, safe candidate markup, fixed reasons, empty/unknown/unavailable states, identity abort and late response fencing, suspend/resume no auto-request, no horizontal overflow.
- [x] Run the fresh health frontend/HTTP/composition/Workflow, collaboration frontend, Node JS import and release matrix with `FLEET_PLAYWRIGHT_MODULE` and `FLEET_BROWSER_CHANNEL=chrome` set to installed dependencies.
- [x] Run exact-file diff, UTF-8/no-BOM, Python 3.10 AST and CI Ruff checks. Record root evidence here; canonical repository/vault navigation is owned by the separate integration checkpoint.

This slice provides local L1/L2 UI evidence only. It does not prove real quota, phone delivery, production account readiness, physical isolation or production gate enablement.


## Independent root verification / 2026-12-03

The first new suite reproduced three missing module/client failures before implementation. Final protocol review added a separate RED case for valid 256-code-point / 1024-byte node identities in exclusions, and for C1 controls, lone surrogates and 257-code-point values. The parser now matches the original Python node identity boundary for both proposals and exclusions; Workflow query references retain their original 128-byte boundary.

```sh
FLEET_PLAYWRIGHT_MODULE=<playwright-runtime> \
FLEET_BROWSER_CHANNEL=chrome PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_engine_health_frontend.py tests/test_engine_health_http.py \
  tests/test_engine_health_composition.py tests/test_engine_health_workflow.py \
  tests/test_engine_health_workflow_schema.py tests/test_engine_health_routing.py \
  tests/test_engine_health_accounts.py tests/test_engine_health.py \
  tests/test_engine_health_repository.py tests/test_collaboration_frontend.py \
  tests/test_frontend_contracts.py tests/test_frontend_separation.py \
  tests/test_release_layout.py -q -p no:cacheprovider --tb=short
```

Root fresh: **456 passed, 2 subtests passed in 39.68s**. A preceding run exposed four newly created O5b files missing from the exact static-release asset whitelist; root added only those current assets and reran the entire matrix. This was an integration whitelist failure, not a skipped check. Exact-file CI Ruff+UP, Python 3.10 AST, UTF-8/no-BOM and Node module syntax checks pass. The original awesome-ui source revision was independently resolved to `864ffa008dbdab9db68b3a75feb907408eaa9925`; provenance records that actual inspected revision.

Installed Chrome at 1440/390 exercises the original static modules with API fixtures: each width has 8 explicit explanation GETs, zero business POSTs, no mount/resume explanation GET, literal hostile markup, unavailable/disabled/forbidden/empty states, late-response cancellation and no horizontal overflow. Screenshots are `/tmp/agent-fleet-engine-health-1440.png` and `/tmp/agent-fleet-engine-health-390.png`; machine-readable evidence is `/tmp/agent-fleet-engine-health-browser.json`. Temporary files are supporting evidence; committed fixtures are the reproducible acceptance. The original Workflow events fixture was then aligned to its actual `/platform/v1/workflows/.../events` path to remove an irrelevant error notice; the final fresh rerun is recorded below. No production account, provider, gate or OS-level push behavior is exercised.

Final root rerun after the Workflow events fixture correction: **456 passed, 2 subtests passed in 44.88s**. Both desktop and mobile screenshots were regenerated; no unrelated error notice is injected by that fixture.
