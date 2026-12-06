# Notification Bootstrap Schema Preflight

**Goal:** Make an installed notification ledger a reader obligation during ordinary platform startup, including when all notification API, migration and dispatch gates are off.

**Architecture:** Reuse the existing `notification_schema.inspect_schema` from the original `PlatformRepository._inspect_reader_schemas` preflight. The original initializer already checks before `BEGIN IMMEDIATE` and repeats under the writer lock before baseline or additive DDL. Missing optional storage remains allowed; partial, future or drifted installed storage fails closed with a bounded platform error. No new repository, gate, state machine, key read, subscription decryption, worker or provider request is introduced.

**References:** [O notification plan](2026-12-02-durable-notifications.md), [O5b acceptance](2026-12-03-workbench-notification-ui.md), [agent workbench documentation](../../development/agent-workbench/README.md).

## Gap and scope

O4/O5 already validate notification storage when explicitly assembling the API, migrating the ledger and backing up the platform store. `wire_notifications` returns immediately when all three gates are false. The original platform startup preflight validates installed Workbench and inbox schemas but currently omits notification declarations, so a malformed installed ledger can survive ordinary gate-off startup.

This slice closes the startup declaration-validation gap. It does not perform full row-level backup validation, qualify delivery, enable dispatch or claim device arrival. Notification subscription ciphertext stays unread. The original backup validator continues to own offline snapshot validation.

## Tasks

- [x] Add genuine RED cases for future marker, partial ledger, missing required index, unexpected trigger and incomplete orphan notification declarations. Assert rejection precedes any initialization write and leaves the fixture state intact.
- [x] Add a race test proving the existing writer-lock recheck catches a ledger changed after the first inspection.
- [x] Reuse the original notification inspector from both platform startup checks, map failures to `notification_schema_unsupported`, and keep missing optional storage valid.
- [x] Prove healthy gate-off startup creates no notification service/worker, loads no notification key, and does not change notification rows or schema metadata. Prove direct preflight issues only SELECT/PRAGMA and keeps caller factories/transaction unchanged.
- [x] Run focused notification/platform/inbox/backup regressions, Ruff, compilation and UTF-8/no-BOM checks. Record fresh commands, results and limitations before handing off to root. Do not commit or enable gates.

## Evidence

The new regression module `tests/test_notification_bootstrap_schema.py` contains twelve cases covering malformed declarations, lock recheck races, direct-preflight read-only behavior, healthy gate-off startup, and the missing-optional-schema boundary.

Failure-first evidence was collected before the implementation. The baseline `PlatformRepository._inspect_reader_schemas` loaded from `HEAD:hub/infrastructure/platform_db.py` was injected into a test-only Python process; the suite then produced **10 failed, 2 passed**, with failures for future/partial/orphan/index/trigger declarations and the race or marker-read expectations. The two passing cases were the valid missing-schema and unchanged-state boundaries. This baseline substitution changed only the process-local class method and did not modify the worktree.

Fresh implementation verification:

```text
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_notification_bootstrap_schema.py \
  tests/test_notification_composition.py \
  tests/test_notification_repository.py \
  tests/test_notification_service.py \
  tests/test_notifications.py \
  tests/test_workbench_inbox_repository.py \
  tests/test_workbench_inbox_migration.py \
  tests/test_platform_backup.py \
  tests/test_platform_backup_encrypted.py \
  -q -p no:cacheprovider --tb=short
```

Result: **260 passed in 11.32s**.

Additional fresh checks passed:

```text
ruff check hub/infrastructure/platform_db.py tests/test_notification_bootstrap_schema.py
python3 -m py_compile hub/infrastructure/platform_db.py tests/test_notification_bootstrap_schema.py
git diff --check -- hub/infrastructure/platform_db.py tests/test_notification_bootstrap_schema.py docs/superpowers/plans/2026-12-04-notification-bootstrap-preflight.md
```

The three owned files decode as UTF-8 without a BOM. The focused implementation does not read notification keys or subscription ciphertext, construct a notification repository/service/worker, call a provider, migrate or back up rows, or enable any notification gate. It only reuses `notification_schema.inspect_schema` from the existing pre-DDL and writer-lock startup reader passes; absent optional notification storage remains valid. The original backup validator remains responsible for offline snapshot and row-level backup checks.
