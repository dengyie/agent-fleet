# Transcript MangoDrive Archive Implementation Plan

> **For agentic workers:** execute this plan inline because the user has already authorized continued storage optimization and MangoDrive archival.

**Goal:** Keep the current 30-day inactive transcript window on the production host, preserve older complete session histories as verified encrypted MangoDrive objects, and only let existing retention delete a session after its archive is proven complete.

**Architecture:** Export one inactive session at a time in Hub ingestion-cursor order as independently compressed/encrypted pages, and verify each remote page by downloading it and comparing its SHA-256. Store only a small local receipt index beside the large transcript database; retention joins that index and deletes only after the archived event set is verified and the session watermark is rechecked in the same write transaction. The normal event API transparently merges cold pages with the live stream by the original Hub ingestion cursor, so archive does not remove web history or handoff identity. A restore command is available for operational recovery, but is not required for reading. If archive configuration or verification is missing, transcript retention fails closed and leaves history online.

**Tech Stack:** Existing SQLite repository and retention worker, Python standard library HTTP/JSON/gzip/tempfile, existing `cryptography` dependency, pytest.

## Global Constraints

- Keep the existing 30-day inactive-session retention boundary.
- Preserve full redacted transcript events, tool calls/results, source records, event IDs, and Hub ingestion cursors in cold archives.
- Never upload plaintext transcript data; encrypt archive streams with AES-256-GCM before transfer.
- Delete online transcript rows only after remote read-back verifies every uploaded part and the live session still matches the archived event count and cursor watermark.
- If MangoDrive credentials, archive key, or receipt index are unavailable or corrupt, keep the transcript rows online.
- Do not modify frontend product code, deployment receiver policy, live credentials, or production data in this implementation slice.
- Store receipt metadata in a separate small local index; do not migrate or rewrite the 19 GB transcript schema as part of this change.
- All files use UTF-8 without BOM.

## Files and Interfaces

- Create `hub/infrastructure/transcript_archive.py`: versioned private receipt index, MangoDrive REST client, bounded streaming archive writer/reader, and archive/restore service.
- Modify `hub/infrastructure/platform_retention.py`: require a verified receipt matching current per-session count and maximum Hub cursor before pruning redacted events.
- Create `tools/session/transcript_archive.py`: explicit archive and restore CLI using environment-provided MangoDrive credentials and archive key.
- Create `tests/test_transcript_archive.py`: encrypted archive round-trip, remote read-back verification, fail-closed behavior, cursor-preserving restore, and safe receipt-index migration tests.
- Modify `tests/test_review_store_retention.py`: retention prunes only sessions with a verified matching receipt and preserves sessions with missing/stale receipts.
- Modify `docs/testing/README.md` and `docs/native-session-api.md`: operational command, receipt contract, retention behavior, and test entry point.

## Tasks

### Task 1: Add a private archive receipt index and MangoDrive transport

- [x] Define a single SQLite receipt table with an exact schema/version check and mode `0600`; reject corrupt or unknown versions without rewriting the index.
- [x] Implement the OpenList REST login, bounded multipart upload, signed read-back, and hash verification with bounded error codes that never include credentials, event content, or raw response bodies.
- [x] Implement one-session cursor-ordered export as independently indexed pages in a temporary streaming gzip/AES-GCM object; enforce maximum event, archive, and upload-part sizes.
- [x] Persist a receipt only after the manifest and every uploaded part have been read back and verified.
- [x] Add a failing-then-passing test for an archive upload/read-back round-trip and tampered part rejection.

### Task 2: Add explicit restore and retention gating

- [x] Implement transparent cold-page reads and restore validation for key ID, ciphertext hashes, AEAD tag, plaintext digest, session ID, event count, and cursor range before opening a write transaction.
- [x] Restore `redacted_events`, `redacted_event_order`, and `delivery_receipts` atomically while preserving archived Hub ingestion cursors.
- [x] Change the existing transcript retention query so only stale sessions with a matching verified receipt, immutable archive watermark, and no post-archive event are eligible for deletion; missing or damaged receipt state returns zero deletions. Recheck this gate for every delete batch.
- [x] Add tests for exact cursor recovery, concurrent new-event protection, stale receipts, corrupt index, and unchanged legacy rows.

### Task 3: Document and verify the operator workflow

- [x] Add `archive --older-than-days 30 --limit N` and `restore --session-id ID` CLI contracts with required environment variables and dry-run behavior.
- [x] Document that archived pages remain readable through the existing event API and preserve the original cursor; explicit restore is only for taking ownership back into the hot SQLite projection.
- [x] Document that production archival is not enabled until a dedicated MangoDrive account and protected archive-key source are provisioned and a dry-run/hash verification has passed.

## Implementation status

The local implementation is complete for the opt-in path: encrypted verified
cursor pages, complete-session retention receipts, cold reads for event pages
and handoff previews, replay-safe delivery receipts, bounded restore, and
default-off web configuration are implemented and covered by the transcript and
retention suites. Production upload/cleanup remains disabled pending an
operator-owned MangoDrive account, key provisioning, dry-run evidence, and a
restore rehearsal.
- [x] Run the archive and retention suites, related session repository suites, `git diff --check`, UTF-8/BOM checks, and the relevant full test entry points from `docs/testing/README.md`.

## Exit Criteria

- An archive can be created and restored without loading the full transcript into memory.
- Every remote object is encrypted, idempotently named, and read-back verified before local deletion is eligible.
- Retention fails closed when an archive receipt is absent, stale, or damaged.
- Restore preserves the original session event IDs and Hub ingestion cursors and is atomic on SQLite errors.
- No production transcript data is uploaded or deleted in this implementation slice.
- The Linux package-direction failure was reproduced and fixed: archive logic,
  SQLite setup, bounded transcript errors, and the archive-only repository now
  live in `fleet_core`; Hub compatibility imports remain and the operator CLI
  has no Hub dependency. The CLI validates an existing current transcript DB
  read-only and rejects missing, old, or damaged schema without creating or
  repairing it.

## Verification Record

- Local verification: 2026-12-04 — archive/retention/session regression `258 passed, 12 subtests passed`; deploy/release regression `99 passed, 2 subtests passed`; `compileall`, AST, `git diff --check`, and UTF-8/BOM checks passed. Production archive upload and retention remain disabled pending operator-owned credentials, dry-run/readback, restore rehearsal, and receiver capacity approval.
- Boundary follow-up: reproduced Linux CI run `47191020790` failure in `tests/test_boundaries.py::PackageDirectionTests::test_no_cross_imports_between_hub_tools_and_fleet_core`. The CLI's Hub imports were the cause. After extracting shared archive code and SQLite setup to `fleet_core`, adding the CLI to node-entry import isolation, and adding no-migration/CLI round-trip tests, the refreshed related suite passed `272 passed, 12 subtests passed`; the boundary/archive/SQLite focused set passed `58 passed`. Exact CI lint, compileall, diff check, and UTF-8 without BOM checks passed. Deploy/release regression passed `99 passed, 2 subtests passed`. New PR CI is required before treating cross-platform verification as complete.

- Domain compatibility follow-up: CI `47220201671` identified the pure-domain import allowlist; full local capability-layer regression additionally pinned `TranscriptError` class identity. Domain ports retain their original local error; shared archive transactions select the caller's error type. Fresh full related regression including capability layers passed `305 passed, 12 subtests passed`; boundary/archive/capability focused regression passed `76 passed`. New PR CI is required for this final head.
- Production review follow-up: a deterministic concurrent-writer repro showed that random AEAD nonces could otherwise overwrite one remote page path after another writer had verified it. Object names now include the ciphertext SHA-256, and a regression confirms the losing archive fails closed while the verified cold page remains readable. The operator's default index path is now exactly `<transcript-db>.archive-index.db`, matching Hub. Fresh related regression passed `307 passed, 12 subtests passed`; focused concurrency/index tests passed `2 passed`.
