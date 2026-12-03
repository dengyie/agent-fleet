# AGF CLI High Availability and Performance Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Reduce AGY account selection I/O and peak memory while preserving exact account binding, identity privacy, and recovery semantics.

**Architecture:** Keep the Hub account directory as the source of truth. Numeric selection will validate the bounded directory and select one row before reading any local identity evidence. Local Google identity evidence will be extracted by a bounded streaming scanner with early ambiguity termination; no cache or credential import is introduced.

**Tech Stack:** Python 3.10+, stdlib file I/O/regex/codecs, pytest, existing Fleet provider-account HTTP API.

## Global Constraints

- Preserve `agf agy login -1/-2` ordering and fixed `account_id` recovery.
- Never read provider credentials, keyrings, or arbitrary logs.
- Keep account and identity reads bounded; invalid or ambiguous evidence remains unknown.
- Do not transparently retry login/create/submit writes.
- Preserve UTF-8/no-BOM output and Python 3.10 compatibility.

### Task 1: Prove the selection and scanner hotspots

**Files:**
- Modify: `tests/test_agf_agy.py`
- Modify: `tests/test_agf_agy_identity.py`

- [x] Add a regression asserting numeric selection passes only the selected row to identity enrichment.
- [x] Add a regression asserting identity scanning handles a log larger than the chunk size, rejects a second email, and does not use an unbounded `read(limit + 1)` call.
- [x] Run the focused tests and capture the expected failures before implementation.

### Task 2: Optimize exact numeric selection

**Files:**
- Modify: `tools/agf_agy.py:81-84, 241-250`

- [x] Split directory validation from identity enrichment for numeric selection.
- [x] Select by the deterministic directory index, then enrich only that row.
- [x] Keep the existing human label and out-of-range error behavior.
- [x] Run the new selection regression and existing AGY CLI tests.

### Task 3: Stream bounded identity evidence

**Files:**
- Modify: `tools/agf_agy_identity.py:28-41, 79-91, 149-161`
- Modify: `tests/test_agf_agy_identity.py`

- [x] Add a chunked verifier that preserves ownership, regular-file, symlink, size, and strict UTF-8 checks.
- [x] Match only the existing exact success markers, carry a small overlap across chunks, and stop once more than one email is proven.
- [x] Keep the existing metadata and state re-read checks.
- [x] Run identity tests and memory/streaming regressions.

### Task 4: Broad verification and review

**Files:**
- No additional source files unless a test exposes a regression.

- [x] Run AGF CLI, identity, provider-account, and lint/compile checks under Python 3.10 where available.
- [x] Inspect the final diff for retry safety, account binding, memory bounds, and documentation consistency.
- [x] Report any remaining high-availability risks separately from fixed issues.

## Verification

- AGF/identity regression slice: 252 passed, 1 skipped; after adding the out-of-range no-scan assertion, the focused account-selection and identity slice passed 32 tests.
- Provider-account protocol slice: 135 passed.
- Python 3.10 compilation, `git diff --check`, and the CI Ruff safety rule set passed.
- A synthetic 1 MiB ASCII log used 409,166 bytes traced peak memory in the streaming scanner versus 2,100,087 bytes for the former whole-file read plus UTF-8 decode path in the same process (about 80% lower peak for this fixture).
