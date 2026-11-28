# Native Session Discovery Frontend Adaptation

> **For agentic workers:** Execute inline with evidence-driven-bugfix and verification-before-completion. Preserve the frontend/public API boundary.

**Goal:** Adapt the latest main session-directory capability contract into an understandable, recoverable desktop/mobile UI using the current awesome-ui registry.

**Architecture:** The API client validates public DTOs. A small directory service owns bounded cursor traversal; the view owns filters, navigation and loading/error/empty states. Current authority remains server-owned and is rechecked by the existing session detail and write APIs.

**Tech Stack:** Static ES modules, Vanilla Web Components, existing CSS variables, Flask/SQLite fixtures and installed Chrome/Playwright.

## Global constraints

- Base on main `c11227e4ee18d09b5e38b6a0f501d8c711bec9f7`; fetch and rebase again before merge.
- Frontend product files only: no backend API/schema, runtime, node client or release implementation changes.
- Consume awesome-ui revision `93db8fbc407a5374fd0128eb1fe6a3534caee8ba`: StatusCountTabs #114 and EmptyState #27; retain the existing UiIcon dependency and theme through external CSS.
- UTF-8 without BOM; retain unrelated changes, user browser tabs/cache/login and existing native session identities.
- No new model/OAuth requests required. Validate read-only discovery and public tool records without claiming new Agent execution.

### Task 1: Reproduce directory feedback and traversal edge cases

Files: `tests/test_native_chat_frontend.py`, `tests/fixtures/frontend/native_chat_browser.cjs`, `tests/test_session_directory_frontend.py`.

- [x] Capture the baseline: a filtered batch of five empty advancing pages with `has_more=true` must offer continuation and explain that the search is incomplete, rather than claiming no synchronized sessions.
- [x] Capture first-read and load-more failure: show an explicit retry action without an unrelated empty/onboarding state; retry the same position and preserve already loaded records.
- [x] Add cursor-cycle, stop-after-match, abort and exact filter snapshot tests around the directory reader.

### Task 2: Adapt capability discovery and latest components

Files: `frontend/assets/views/sessions.js`, `frontend/assets/views/agent-chat/directory.js`, `frontend/assets/ui/StatusCountTabs.js`, `frontend/assets/ui/EmptyState.js`, `frontend/assets/styles/page-polish.css`, `frontend/THIRD_PARTY.md`.

- [x] Copy the exact selected latest components, preserve attribution/imports, add keyboard/focus handling to StatusCountTabs and style externally for the existing theme.
- [x] Keep all/message/control/read as explicit capability tabs with no invented total counts; continue using the backend current-authority filter.
- [x] Separate loading, empty continuation, exhausted directory, local no-match and request failure, with one actionable recovery path each.
- [x] Show machine identity on each card; preserve native session IDs and truthful current capability/state labels.
- [x] Re-run the failing scenarios in light desktop and dark mobile layouts, including keyboard and literal untrusted titles.

### Task 3: Retain filter navigation

Files: `frontend/assets/shell/navigation.js`, `frontend/assets/views/agent-chat/paths.js`, `frontend/assets/app.js`, `tests/test_native_chat_frontend.py`, browser fixtures above.

- [x] Parse only the supported capability URL values, encode links with URLSearchParams and include capability in cached-route identity.
- [x] Publish explicit directory machine/capability changes through route composition so refresh, settings close and cached navigation retain the selected view.
- [x] Verify direct filtered links, reload, settings return and changing filters during pending reads; all discovery remains read-only.

### Task 4: Review, release and verify

- [x] Run native chat/directory, frontend contracts, navigation/settings and packaging/release tests; inspect the final diff for layering, stale responses and accessibility.
- [ ] Fetch/rebase current main, pass required PR CI, merge and follow main CI to deployed/succeeded.
- [ ] Independently compare same-run frontend artifact to every public resource, verify runtime SHA/health and desktop/mobile capability discovery using retained old browser cache.
- [ ] Record exact SHA, CI, verification and limitations in the existing canonical ops runbook and routes.

Baseline: 5 selected native-chat directory/state browser tests passed on `c11227e` before implementation.

Local verification: frontend combination 270 passed; after the final authority/telemetry review, native chat and directory 41 passed. Ranges overlap, not additive. The 112-file static package contains all three new modules and versioned imports. Final review removed redundant client capability filtering and verified the slow-telemetry race before/after; no backend product changes or new dependencies.

PR CI `46174244471`: 9228 passed / 208 subtests; one failure because the precise release-layout test allowlist omitted the new directory reader. Added only that explicit module entry, preserving the allowlist gate. Final local release-layout, packaging, public-verifier and directory contracts: 55 passed / 2 subtests with Chrome enabled. The first failed CI evidence is retained; the revised candidate requires fresh CI.
