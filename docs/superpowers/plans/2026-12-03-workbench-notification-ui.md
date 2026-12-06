# Workbench Notification UI Implementation Plan

> **For agentic workers:** Execute this approved O5b slice inline using the executing-plans workflow. The root agent owns integration and review; this worker must not delegate, stage, or commit.

**Goal:** Provide explicit, owner-scoped browser notification setup and preferences with durable, secret-free recovery of uncertain server writes.

**Architecture:** A small vanilla view consumes an identity-fenced controller, an explicit browser adapter, and an IndexedDB installation nonce store. O5a exact DTOs, pending intent journal, receipt lookup, and service worker remain the foundation. Server authentication and the expected-operator precondition remain the authority for each HTTP request.

**Tech Stack:** Existing ES modules and vanilla custom elements, IndexedDB, Notification/ServiceWorker/PushManager browser APIs, pytest + Node, disposable real Chrome fixtures.

## Global Constraints

- UTF-8 without BOM. Work on the existing isolated `codex/agent-workbench-prompt-queue` branch.
- This worker owns only this plan, new `notifications*.js` modules, `workbench-notifications.css`, `test_workbench_notifications_ui.py`, and its new fixture.
- Root owns `client.js`, `workbench.js`, `app.css`, HTTP routes/preconditions, root SW serving, nginx, packaging/release, navigation, and final integration.
- Keep O5a `notification-journal.js`, DTOs, and `workbench-notification-sw.js` frozen.
- Every notification API method receives exact current `accountId` in options; root adds `X-Expected-Operator`. Server must compare it against authenticated `g.operator` before mutation. Header is a stale-client precondition, never identity authority.
- `pending`, `not_found`, and `unavailable` block later writes. Recovery only queries the original client token. No discard, implicit retry, new-token replacement, or inferred rejection from HTTP status.
- Browser permission/registration, subscribe/bind, preference save, and revoke require explicit clicks. Mount/resume use only GET and receipt lookup. `requestPermission()` and `subscribe()` must start directly in their user handler, before awaiting storage or HTTP.
- Root SW URL `/workbench-notification-sw.js`, scope `/workbench`, registration `type: 'module'` and `updateViaCache: 'none'`; same-origin inbox navigation only. No automatic unsubscribe or cross-owner revoke.
- PushSubscription is shared across origin/SW registration. Account-specific device IDs do not isolate the endpoint. A conflicting active endpoint requires the original account's explicit revoke; the new account cannot transfer it silently.
- Subscription endpoint/p256dh/auth stay in short-lived local variables and request payloads, never journal/state snapshots, logs, DOM, or IDB.
- System notification body stays generic in the O5a SW even when server preview preference is enabled; UI states this accurately.
- Real push delivery remains unverified by fake ports and Chrome layout acceptance.

## File map and interfaces

| File | Responsibility |
| --- | --- |
| `frontend/assets/views/workbench/notifications.js` | Settings view, accessible form, explicit buttons, lifecycle wrapper. |
| `frontend/assets/views/workbench/notifications-controller.js` | Owner/generation fences, exact API parsing, durable intent reservation, receipt recovery, public UI state. |
| `frontend/assets/views/workbench/notifications-browser.js` | Explicit permission/register/subscribe adapter; no mount side effects. |
| `frontend/assets/views/workbench/notifications-device.js` | Atomic origin installation nonce creation and account-specific device ID derivation. |
| `frontend/assets/styles/workbench-notifications.css` | Scoped responsive settings presentation, existing StatusIndicator/EmptyState adaptation. |
| `tests/test_workbench_notifications_ui.py` | Node contract/controller tests and opt-in real Chrome acceptance harness. |
| `tests/fixtures/frontend/workbench_notifications_ui.cjs` | Chrome 1440/390, fake permission ports, IDB inspection, lifecycle/race/unknown acceptance. |

Public mount contract:

```js
mountWorkbenchNotifications(host, {
  api, identity: {accountId, signal}, identitySignal = identity.signal,
  apiOrigin = window.FleetConfig?.apiBaseUrl || '/api',
  journalOptions, browser, deviceStore,
}); // callable dispose with suspend(), resume(), getState()
```

Controller API: `mount()`, `refresh()`, `prepareBrowser()`, `subscribeAndBind()`, `save(preferences, {expectedRevision})`, `revoke()`, `recover()`, `suspend()`, `resume()`, `dispose()`, `getState()`. The view retains the revision that seeded its editing form and refuses to save over a server revision changed during editing.

Browser port: `snapshot() -> {supported, permission, registered}`, `prepare({signal}) -> Promise<snapshot>` (permission call synchronous before await, then exact SW registration only while the signal remains active), `subscribe(publicKey) -> Promise<plain subscription>` (PushManager call synchronous before await). Adapter does not expose raw data in its snapshot or persist it. Controller immediately validates and discards the returned subscription after the bind attempt.

Device-store port: `resolve() -> Promise<nd_id>`, `dispose()`. New DB `fleet-workbench-notification-installation-v1`, store `installations`, origin-keyed record `{origin, nonce}`. Readwrite get-or-create is atomic across tabs; no account field is stored. Device ID is `nd_` + first 32 hex of SHA256(JSON.stringify([canonicalApiOrigin,accountId,nonce])). The DB is separate so frozen O5a schema and account purge are unchanged. Failure blocks writes.

## Task 1: Secret-free browser and installation adapters

- [x] Add tests proving `prepare()` requests permission before its first await, registrations use the exact root URL/scope, and `subscribe()` invokes PushManager synchronously.
- [x] Implement browser adapter with cached registration only after explicit prepare; reject denied/unsupported/missing-registration states using bounded codes, never raw exception text.
- [x] Implement strict nonce DB readwrite get-or-create, finite timeout, exact record validation, and deterministic owner-specific ID derivation. A disposed/late result cannot be consumed.
- [x] Verify concurrent Chrome tabs get one nonce and the same owner ID; different owners/API bases get different IDs; no endpoint or account fields enter the installation record.

## Task 2: Durable owner-fenced notification controller

- [x] Add a public state containing capabilities, preferences, current device metadata/revision, browser metadata, pending intent, loading/writing/error/notice; exclude subscription data.
- [x] Mount reads exact capabilities/preferences/devices and resolves only nonce/device metadata. Pending journal recovery remains GET-only. All requests carry current owner options.
- [x] Permission prepare directly invokes browser `prepare()` from the click. Subscribe/bind directly invokes browser `subscribe()` before await, then validates keys, hashes the exact request, reserves the secret-free intent, and dispatches once only when journal returns `dispatch:true`.
- [x] Save/revoke use server revisions and the same durable reservation/receipt confirmation sequence. Bind does not save preferences, revoke does not unsubscribe. Editing revision mismatch blocks preference save before dispatch.
- [x] Treat all unconfirmed failures as unresolved and keep the barrier. Surface origin subscription conflict separately without displaying endpoint or another owner's identity.
- [x] Abort requests and erase owner state on identity loss, including while suspended; late permission/subscription/HTTP results cannot write or render. Suspension invalidates operations; resume may read only. A dispatched browser request can retain its request body until it settles; no long-lived application state stores the body.

## Task 3: Responsive notification settings view

- [x] Reuse existing `StatusIndicator` and `EmptyState`; do not introduce npm packages or duplicate vendored components.
- [x] Render browser status, owner device revision, and server preferences separately. Explicit controls: authorize/register, subscribe/bind, save preferences, revoke current binding, refresh, original-token lookup.
- [x] Include notice-class choices, enabled/preview settings, muted-source count preservation, quiet hours with timezone, and accurate generic-system-body copy. Editing inputs stay in the view/controller memory only.
- [x] Render pending recovery state without any discard/retry button. Preserve user focus and unsaved edits through state updates; clear them on identity revoke.
- [x] Add scoped responsive CSS with readable 390px layout, focus-visible states, disabled/busy feedback, and no horizontal overflow.

## Task 4: Fresh verification and root handoff

- [x] Run combined tests and inspect full output. Prior to root's required-header client migration: 18 passed. During migration: 18 passed / 2 old client tests failed because they omitted accountId; root owns updating those O5a call sites.
- [x] Run Chrome acceptance with `FLEET_PLAYWRIGHT_MODULE` pointing to the existing runtime; capture 1440/390 screenshots and inspect them. Cover denied permissions, duplicate preparation, late subscription + identity replacement, GET-only recovery on mount/resume, origin sharing conflict, and zero automatic POST.
- [x] Read all owned diffs and check secret-free storage. UTF-8/no BOM and exact owned SHA256 are recorded in the worker handoff. Do not stage/commit.
- [x] Send root exact mount/API/device-store contracts, files, fresh counts, evidence paths, and limitations. Root connects this plan to the project documentation index and owns HTTP/static/release integration acceptance.

## Evidence and coordination

- 2026-12-03: awesome-ui `recommend` and `inspect StatusIndicator EmptyState --stack vanilla` completed. Existing local adaptations are the best fit for persistent settings feedback; execution timeline/toast recipes add no value to this slice.
- 2026-12-03: Existing workbench passes identity `{accountId: account?.id || null, signal: identitySignal}` to inbox; dispose is a callable function with suspend/resume methods. O5b uses the same convention.
- 2026-12-03: The configured `<vault-doc-lookup>` is absent. Root retains ownership of project/Obsidian navigation; no vault changes are made by this worker.
- 2026-12-03: O5a worker SHA256 remains `23e2cb983453be961844e7a695a1a2c7e4a2e18ae6e62ae16788d98e4c85b14b`.
- 2026-12-03: Initial red gate: 6 failed due to missing implementation modules; first green: 6 passed / 1 Chrome skipped. Chrome gate: 7 passed, then combined gate 18 passed in 6.69s. Latest UI slice includes 11 tests and passed during the combined root migration run.
- 2026-12-03: Chrome evidence: `/tmp/agent-fleet-notifications-ui-o5b-fresh3/test_notification_settings_rea0/notifications-ui/notifications-1440.png` and `notifications-390.png`; layouts visually inspected. Real push delivery, root HTTP/static serving, and final integrated workbench mount are separate root acceptance boundaries.
- 2026-12-03: Root review caught missing module registration. Added native Chrome ServiceWorkerContainer registration against the actual frozen SW and dependencies; first RED failed with `notification_worker_unavailable`. Minimal fix adds `type: 'module'`. Fresh O5b gate **11 passed in 4.98s**, including actual worker `active.state === 'activated'`, exact script URL/scope, GET-only registration, fake-port UI scenarios, and desktop/mobile layouts. The fixture injects only permission status for native worker registration and unregisters its own test registration. Evidence directory `/tmp/agent-fleet-notifications-ui-o5b-module-green`.
- 2026-12-03: Final combined fresh gate after root updated expected-owner client test call sites: `FLEET_PLAYWRIGHT_MODULE=/opt/homebrew/lib/node_modules/@playwright/mcp/node_modules/playwright FLEET_BROWSER_CHANNEL=chrome python3 -m pytest tests/test_workbench_notifications_ui.py tests/test_workbench_notifications_frontend.py -q --basetemp=/tmp/agent-fleet-notifications-ui-o5b-integrated-final` → **20 passed in 6.89s**. Final 390px screenshot inspected at `/tmp/agent-fleet-notifications-ui-o5b-integrated-final/test_notification_settings_rea0/notifications-ui/notifications-390.png`; desktop/mobile had already passed rendered visual inspection. All eight owned files decode as UTF-8, have no BOM/trailing whitespace, and remain unstaged. Frozen SW and journal hashes remain unchanged.

## Root integrated acceptance / 2026-12-03

- Root completed the original API client, Workbench lifecycle, Hub routes/static serving, nginx exact worker location, release whitelist and release verifier integration. Every notification request carries the exact expected account; Hub compares `X-Expected-Operator` against authenticated `g.operator` before decoding the body or calling the service. Missing, malformed or stale expected identity returns a metadata-only 409 with `no-store`. The header grants no authority.
- Failure-first HTTP evidence covered all seven routes and a silently replaced session cookie: an old account's save cannot update the newly authenticated account. Client calls without a valid account make zero fetches. Subscription binding does not change preferences, and revoking an account binding does not unsubscribe the origin-shared PushSubscription.
- The release verifier now requests both versioned assets and the original unversioned worker URL. Five real-HTTP RED cases established that checking only `?v=` could accept a worker URL serving SPA HTML. Acceptance now requires exact bytes, JavaScript MIME, `nosniff`, non-caching headers and no redirect. API-only mode, missing workers and symlink escape return 404.
- New `tests/test_notification_workbench_integration.py` and its fixture exercise the original Hub, SQLite, cookie authentication, client and Workbench shell at 1440/390px. They cover GET-only mount/cache restoration, explicit persisted preference CAS 0→1→2, reload without write replay, silent A→B cookie replacement, dispatch-off controls, real module worker activation and zero browser errors/overflow. Permission is injected; no real push subscription or provider delivery is claimed.
- The shell fixture first reproduced notification recovery blocking the existing pane: a held capability GET hid the pane and draft for the full 1804ms observation. Recovery now starts independently; the original pane restored in 20/22ms at desktop/mobile while that GET remained held. Notification's own identity/generation fences continue to apply.
- Final root matrix: **660 passed, 2 subtests passed in 185.83s**, 29 modules, zero skips, exit 0. Full output: `/tmp/agent-fleet-o5b-root-final.log`. Root independently inspected desktop/mobile screenshots in `/tmp/agent-fleet-notification-shell-green-v1-20261203/test_notification_original_hub0/notification-workbench/identity/` and checked scoped Python/JavaScript syntax, CI Ruff, Python 3.10 AST compatibility, UTF-8/no-BOM and `git diff --check`. Local Python is 3.14; AST compatibility is not a real Python 3.10 execution claim.
- Frozen O5a worker SHA256 remains `23e2cb983453be961844e7a695a1a2c7e4a2e18ae6e62ae16788d98e4c85b14b`; journal remains `3c34801354eb8423071773a05b954d48cafb196a05c765e04e67caba24d8e482`. The DTO adds only the bounded stale-identity reason required by the original API integration.
- O5b software integration is accepted locally. Canonical documentation/navigation is updated by root in the following documentation checkpoint. Real phone OS/browser/background delivery, production credentials, complete production backup and deployment/rollback remain separate outstanding acceptance work; production gates stay off.
