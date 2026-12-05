# Transcript production rollout

The user explicitly requests completing the optimization, merging main and deploying.
This extends the completed backend review to its necessary browser compatibility fix,
full snapshot preparation, receiver configuration and production acceptance.

- Preserve primary worktrees, current/required rollback releases, the sole prior
  recovery snapshot and native source files. UTF-8 without BOM.
- No real vendor CLI, OAuth, model task or message delivery. Use synthetic tests
  and read-only native history commands for acceptance.
- Keep the existing snapshot/schema/rollback guards. Move transcript into the
  full-snapshot inventory before publication; measure verification cost and provide
  a bounded transaction time budget if required. Root receiver updates remain a
  separately reviewed operation, never executed from an application archive.

## Implementation and release

- [x] Reproduce lost before-cursor retry on `native_history_pending` in the actual
  browser/HTTP fixture; preserve that recoverable request and its original cursor.
  Check desktop/mobile, consecutive pages, no duplicate events or write requests,
  and unchanged non-recoverable error behavior.
- [x] Validate prior frozen snapshot using measured memory/I/O budgets. Build an
  isolated restored database, run full integrity/FK checks, candidate migration,
  bounded cache/retention and old-reader compatibility. Record actual results.
- [x] Prepare the existing receiver's complete eight-database snapshot inventory
  and a measured finite job budget; validate atomically and preserve old root config.
- [x] Run fresh related tests, diff/encoding/architecture checks and all three CI
  jobs. Rebase latest public main, publish exact public ancestry, merge via GitHub.
- [ ] Follow main CI through packaging/deployment. Verify same-run backend/frontend
  files, runtime SHA, database indexes/versions, HTTP auth and representative session
  tail/before/after reads. Check disk/WAL and service health after maintenance.
- [ ] Update API/testing/operations records and report actual deployment status.

## Verified evidence and remaining gates

### 2026-12-05 production preparation

- The current 16,688,545,792-byte transcript snapshot was archived as 995
  16-MiB gzip chunks. Every chunk was read back and verified; the source hash is
  `85776fb8e8dc1f0ce7219df2c0adfa0e6f12634f6b9f0d8a78435b19f8d11400`.
- Independent local reconstruction passed SQLite `integrity_check` and
  `foreign_key_check` with 512 MiB cache in 574.33 seconds. The candidate
  migration drill preserved the newest 100 event hash, cursor high-water mark
  `4996159`, and raw byte total `3548081819`; first initialization was 52.99
  seconds, warm initialization 0 seconds, full migration integrity/FK passed,
  the old reader remained compatible, and retention protected the cloned data.
- The regenerated snapshot was removed only after the cloud chunk manifest,
  local validation, and the retained 4.74 GB gzip recovery copy were checked.
  The production root filesystem returned to 21.97 GB free (65% used).
- The root receiver is now installed from this reviewed tree and backed up at
  `/var/lib/agent-fleet-deploy/receiver-backup-20261205-transcript-full-snapshot`.
  Its root configuration contains all eight persistent SQLite stores, including
  `var/sessions/transcripts`, with `snapshot_cache_mib=256`, a 3600-second
  deployment budget, and a 120-second startup budget. The live service remained
  on main `6fa0df77` during this change.
- Four obsolete deployment directories were removed one at a time only after
  their local archives and MangoDrive full readback receipts were verified. The
  current success backup and the latest three rollback backups remain.

- The browser regression failed before the reader fix and passed after it. Full
  `tests/test_native_chat_frontend.py`: 50 passed, 167.08 seconds; the five focused
  history/recovery scenarios passed independently. JavaScript syntax, Python 3.10
  AST, Ruff and UTF-8/BOM checks passed.
- Backend candidate `a51eb2d9` passed the database group (254 tests / 13 subtests),
  ingestion/history/control group (334 tests) and all three CI platform jobs in
  run 47404104772. The rebased final candidate requires fresh CI.
- A read-only live backup took 216.32 seconds and produced 13,850,480,640 bytes.
  Full integrity verification did not complete within its 2,400-second budget;
  it is not a verified restore. The failed regenerable drill copy was removed
  after checking its exact path, owner, inactive unit and absence of open handles;
  the prior 12,808,028,160-byte recovery snapshot remains preserved.
- Current production is `a3198b3b` (run 47414491924). Transcript remains in the
  compatibility inventory until full snapshot capacity and verification are
  prepared; no receiver guard has been relaxed.
- The former receiver ignores cache/startup/transaction budget configuration.
  Twenty-four failing tests reproduced this before implementation. Add bounded
  root configuration with unchanged defaults, full integrity/FK checks and
  corruption regressions; install it only after isolated measured verification.
  Actions' outer deploy bound must accommodate that finite transaction/rollback.
- Production's immutable 16,688,545,792-byte snapshot did not reach a SQLite VM
  callback in 2,360 seconds, despite reading more than the file size. Native
  integrity phases therefore cannot rely on Python progress handlers for timely
  cancellation. Stop that read-only validator, retain its snapshot and report,
  and independently verify the same bytes on local SSD. Receiver checks now run
  in a bounded child process; a real SIGTERM regression verifies that the parent
  promptly kills/reaps the blocked child, and transaction tests verify rollback.
  Full integrity and FK checks remain mandatory. Updated deployment/layout group:
  130 passed / 2 subtests in 9.44 seconds.
