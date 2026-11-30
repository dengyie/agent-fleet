# AGF authentication and provider use implementation plan

> **For agentic workers:** Execute sequentially in the isolated main-based worktree, with explicit verification after each task.

**Goal:** Provide short `agf` login, status, information and use commands for Claude, Codex and Agy, including a second isolated Agy account shared with the website.

**Architecture:** Keep parsing/composition in `tools/agf.py`; local native authentication in `tools/agf_provider.py`; Agy operator HTTP composition in `tools/agf_agy.py`. Reuse `provider_accounts_cli` authentication/login, existing account SQLite idempotency, signed node control, TaskService and Hub event cursors. No parallel credential/profile store, frontend changes, public routes, migrations or deployment-logic changes.

**Tech Stack:** Python 3.10+, existing PTY/ConPTY, bounded subprocesses, existing operator HTTP and pytest.

## Global constraints

- No automatic real login, OAuth, external model or account switching during development/testing.
- Native default Claude/Codex login stays native; Agy always selects an explicit Fleet account.
- No shell argv composition, no auth terminal capture, no credential/session persistence by the CLI.
- Browser operator authorization remains independent of node credentials.
- All files UTF-8 without BOM. Preserve pre-existing worktree documents and frontend product files.

## Implementation

- [x] Check branch/worktrees; move only this turn's changes to a new worktree on origin/main, preserving previous pending docs.
- [x] Parse `login`, `status`, `info`, `use`, Agy `accounts` and `cancel-login`; preserve existing managed Claude/Codex behavior.
- [x] Pin native auth argv to observed official contracts (`claude auth login/status`, `codex login/status`). Use bounded version/status output and redact provider status.
- [x] Compose Agy named account selection/create/login with the existing operator client; enforce machine binding and ambiguity rejection. No native profile/home fallback.
- [x] Recover concurrent create/login and lost HTTP responses using original tokens; hide password/OAuth input and keep JSON stdout clean.
- [x] Submit Agy use through the existing account-bound Task API; bounded event pages by Hub cursor, terminal result, explicit detach and interruption semantics.
- [x] Add real HTTP/SQLite and independent subprocess behavior tests. Add the new tests to both platform CI selectors.
- [x] Update authoritative CLI/account docs and testing entry point.
- [x] Complete final review, aggregate regression, encoding/diff checks.
- [ ] Rebase onto latest main, commit, pass PR CI, merge and verify production + signed clients.

## Evidence and boundaries

The original draft attempted local named credential directories. Review rejected it before publication because native TUI storage is not the ACP storage contract. The final implementation creates no second profile store; the only Agy credential writer remains the existing node account controller.

Agy `use` is one native task per invocation, with retained event streaming; it is not a full native TUI. Approvals and same-session continuation use the existing website. Native status can be `unknown` for unrecognized vendor output and must not assert readiness. Real OAuth and model calls remain user-triggered acceptance.

Related contracts: [CLI](../../native-cli-api.md), [accounts](../../native-provider-accounts.md), [tests](../../testing/README.md).

## Local verification (2026-11-30)

- Final CLI/auth/HTTP/SQLite/architecture/release-layout gate: `python3 -m pytest tests/test_agf_agy.py tests/test_agf_provider_actions.py tests/test_provider_accounts_cli.py tests/test_agf_cli_contract.py tests/test_boundaries.py tests/test_release_layout.py tests/test_agent_capability_layers.py -q` → **200 passed, 2 subtests**.
- Related terminal/Supervisor/ACP/account/command/config group → **382 passed, 1 Windows-only deselected**; account binding/control/e2e group → **164 passed**. Groups overlap and are not summed.
- CLI/package group including the final task-response-loss and SQLite regression → **134 passed, 1 Windows-only deselected**.
- Ruff (`E9,F63,F7,F82,F401`), `git diff --check`, UTF-8 without BOM, and Python 3.10 AST syntax checks passed.
- No real Agent login/OAuth/model was executed. Native commands were verified against local `--help`; versions are read-only observations. Test authentication invokes independent Python fixtures or the disposable test Hub.
