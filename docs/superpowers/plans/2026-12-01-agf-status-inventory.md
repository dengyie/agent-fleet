# AGF status inventory implementation plan

**Goal:** Present five concise status sections with authentication evidence and verify the user-triggered second AGY login without creating another login.

**Architecture:** `agf_status.py` composes operator HTTP identity, local installation metadata, and a focused local CLI inventory collector. Existing `agf_provider.py` owns literal native version/authentication subprocess contracts; AGY managed accounts stay in the existing node-private provider-account implementation.

## Constraints

- Source changes stay on a feature branch; no frontend or deployment implementation changes.
- All files use UTF-8 without BOM. No real OAuth or model tasks during validation.
- Never infer authentication from installation, history, directory availability or startup receipts.
- Local CLI identity is labeled as local native environment; `--machine` only selects HTTP node observations and AGY accounts.

## Tasks

- [x] Capture old status output and read actual AGY public/node states after user login; distinguish default native account from Fleet profiles.
- [x] Verify existing isolation/login recovery tests with disposable Python providers.
- [x] Add local inventory collector and concise five-section rendering; preserve old JSON aliases.
- [x] Add real inert process regression tests for version/authentication, missing/unknown/timeout, scope separation, errors and sensitive-output omission.
- [x] Run focused and related suites, Ruff, compileall, diff/UTF-8 checks, and review the final diff.
- [ ] Rebase latest main, publish PR, pass Linux/Windows/macOS checks, merge and verify production artifact.
- [ ] Install signed clients using existing rollout SOP and verify actual `agf status` output on both platforms.

## Read-only AGY findings

The user-created profile named `2` is `ready`, enabled, and node `logged_in=true` at revision 5 after `submit_login`. The earlier profile named `Google 第二账号` remains failed with `login_expired`, revision 2. Their hashed private roots differ. Native default auth state predates the new login. No Google identity email is present in the public account DTO, so distinct Google identities cannot be asserted solely from profile names or successful login.

## Additional verified receipt defect

A read of the real account `2` showed account `ready` while its original `login` operation had expired to `failed`. The later `submit_login` operation was successful. Added deterministic SQLite/HTTP tests first: both fresh and legacy cases failed. The repository now atomically marks the originating login ready when its submit succeeds, and repairs an old false failure only from the exact currently verified account/submit revision. Existing command status/IDs/deadlines remain unchanged. New later logins cannot rewrite old failures; SQL trigger failure rolls back both result updates. No schema migration or credential access is needed.

## Validation before publication

- Related auth/API/architecture/release regressions: 181 passed, 2 platform/conditional skips, 2 subtests.
- Real local `status` showed all six CLI installations and native Claude/Codex auth methods; no new login/model task.
- Guarded installed `agf agy login --profile 2` used only two GETs, returned ready, and left default native auth and both node state hashes unchanged.

- Final combined status/provider flow suite: 244 passed (36.18s), including exact old-result recovery, distinct flow history and full transaction rollback. Full source Ruff, targeted compileall, diff check and UTF-8 without BOM passed.

## Actual Windows client findings

Before merge, the actual Windows CLI probes found Codex 0.167 returning `API key configured` rather than the old `Logged in using` message, and ZCode installed through its registered bundled node launcher outside PATH. Added a distinct configured state without claiming endpoint authentication, and a narrowly validated fallback for the exact registered `node .../resources/glm/zcode.cjs --version` recipe. Arbitrary wrappers remain ineligible. Added native inert-process and recipe rejection regressions before repeating the real Windows acceptance.

Final review found the Node recipe checked only the executable basename, allowing path-qualified launchers. The regression failed for absolute and relative paths before the minimal fix; the executable token now must be exactly `node` or `node.exe` (case-insensitive) and resolve through PATH. Tests cover both path separators on both platforms.

## Full Linux gate follow-up

CI46627167902 passed 9594 tests and 208 subtests, but the existing running-history browser pagination fixture sampled zero tool badges during the final history rebuild. The captured HTTP sequence proves its `after=106` wait matched a live empty poll before the second full `after=0` read. The fixture now associates the final empty page with that second history read; all 105-record assertions remain unchanged. No frontend product code changed. Both completed/running browser cases passed locally after the correction; the full CI gate must pass again before merge.
