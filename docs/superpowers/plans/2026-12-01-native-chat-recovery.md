# Native Chat Recovery Implementation Plan

> Execute inline, one failing scenario and minimal fix at a time. Public contract: [native web frontend](../../native-web-frontend.md).

**Goal:** Preserve terminal history through metadata outages, retain read backoff, and expose the latest AGF login/status/task commands in the existing guide.

**Architecture:** The HTTP service keeps authority and transcript results separate. The view commits history/live checkpoints only from pages whose source policy is verified. The guide produces literal local commands and never executes them or grants permissions.

**Tech Stack:** Vanilla ES modules, existing awesome-ui components, Python/Flask/SQLite fixtures, Chrome/Playwright.

## Constraints

- Frontend and frontend tests/docs only; no new backend API or permissions.
- UTF-8 without BOM. Primary worktree and unrelated changes remain untouched.
- Preserve public messages during metadata failure; ordinary sessions never download raw source records.
- Test real Hub pagination, desktop 1440px and mobile 390px; no vendor OAuth/model calls.

## Tasks

- [x] Reproduce history loss and rapid rereads with `tests/test_native_chat_frontend.py` scenarios `agf-history-recovery` and `agf-live-recovery`. Metadata fails with HTTP 503; history recovery must use the identical `before_cursor`, and a failed live read must not repeatedly drain the same page.
- [x] In `frontend/assets/views/agent-chat.js`, update `liveCursor`, `beforeCursor`, and `hasOlder` only from verified pages; retaining a bounded window may move the older boundary forward to keep discarded events reloadable. Use the verified page's `before_cursor` for history. Queue immediate continuation only after verified cursor progress without errors.
- [x] In `frontend/assets/views/agent-chat/live.js`, retain the failure cooldown across coalesced and later SSE/focus wakeups. The explicit reconnect button may bypass it. Verify with the notification-storm regression in `tests/test_agf_frontend.py`.
- [x] Extend `frontend/assets/views/agent-chat/launch-guide.js` with operation selection and AGY. Generate Fleet login/add/switch, provider login, read-only status, or start commands from the documented CLI contract. Keep unsupported native login unavailable and explain the distinction between Fleet and provider identities.
- [x] Extend the `launch-guide` browser scenario to verify POSIX/PowerShell, supported/unsupported login, AGY explicit profile, Fleet multiuser controls, no overflow and zero writes. Update existing frontend docs, removing the obsolete blanket claim that chat never reads source records.
- [ ] Run scoped Node contracts, the full native browser suite, release layout and frontend boundary checks. Review the complete diff, rebase latest main, wait for PR CI before merge, follow main deployment, then independently verify the public release and authenticated browser.

## Verification commands

```sh
FLEET_PLAYWRIGHT_MODULE=/path/to/playwright FLEET_BROWSER_CHANNEL=chrome PYTHONPATH=. python3 -m pytest tests/test_native_chat_frontend.py -q
python3 -m pytest tests/test_agf_frontend.py tests/test_release_layout.py tests/test_frontend_contracts.py tests/test_session_frontend_contracts.py tests/test_agent_capability_frontend.py -q
git diff --check
```

## Evidence

- Before product changes, all three new scenarios failed. Fault scenarios use real temporary Hub/SQLite history; the guide scenario exposes the missing AGY option.
- Corrected the live fixture to ingest the protocol's bounded 100-event batches. Against the unchanged product it then demonstrated 109 reads during the outage; the scheduler-only regression demonstrated 42 reads in 50ms.
- Fixed product: history recovery retains all 206 terminal records across the metadata outage. All 45 native chat checks passed (43 browser scenarios, each at desktop/mobile widths, plus two Node checks); related contracts/release checks 179 passed, one local platform skip, two subtests. Separation/XSS/provider-account and selected native checks 26 passed. Counts overlap and must not be summed.
- Additional review covers the shared Google account reader's explicit refresh (five account/scheduler checks passed), and all 20 main-assistant browser regressions passed. A separate `agf-window-recovery` browser check loads 500 terminal records, lets the unverified readable live page actually evict older records, then reloads them at both viewport sizes. Moving the boundary forward on eviction is required so discarded records remain reloadable; the live checkpoint still stays frozen until provenance is verified.
- Deployment verification remains pending; local results do not claim production is updated.
