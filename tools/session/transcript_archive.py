#!/usr/bin/env python3
"""Explicit operator workflow for verified transcript cold storage.

The command is intentionally opt-in: it reads credentials and the archive key
from environment variables, performs no login prompt, and never deletes a
transcript unless the archive service completes its own verification gate.
"""
from __future__ import annotations

import argparse
import base64
import os
import sqlite3
import sys
import time
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from fleet_core.session.transcript_archive import (
    ArchiveError,
    MangoDriveStore,
    TranscriptArchive,
    TranscriptArchiveIndex,
)
from fleet_core.session.transcript_archive_repository import (
    TranscriptArchiveRepository,
)
from fleet_core.session.errors import TranscriptError


def _dry_run_summary(db_path: Path, session_id: str, cutoff: float):
    """Read an existing transcript DB without WAL negotiation or migration."""
    if not db_path.is_file():
        raise SystemExit("transcript database does not exist")
    try:
        repo = TranscriptArchiveRepository(db_path)
        repo.init()
        return repo.archive_session_summary(session_id, cutoff=cutoff, read_only=True)
    except sqlite3.Error:
        raise SystemExit("transcript database is not readable") from None


def _key() -> bytes:
    value = os.environ.get("AGENT_FLEET_TRANSCRIPT_ARCHIVE_KEY_B64", "")
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise SystemExit("archive key is not configured") from None
    if len(raw) != 32:
        raise SystemExit("archive key is not configured")
    return raw


def _service(root: Path, *, index_path: Path | None = None) -> TranscriptArchive:
    base = os.environ.get("AGENT_FLEET_MANGODRIVE_URL", "")
    user = os.environ.get("AGENT_FLEET_MANGODRIVE_USER", "")
    password = os.environ.get("AGENT_FLEET_MANGODRIVE_PASSWORD", "")
    path = os.environ.get("AGENT_FLEET_MANGODRIVE_PATH", "")
    key_id = os.environ.get("AGENT_FLEET_TRANSCRIPT_ARCHIVE_KEY_ID", "")
    if not all((base, user, password, path, key_id)):
        raise SystemExit("MangoDrive archive settings are not configured")
    index = TranscriptArchiveIndex(index_path or (root / "archive-index.db"))
    index.init()
    return TranscriptArchive(index, MangoDriveStore(base, user, password, path), _key(), key_id)


def _service_from_index(index_path: Path) -> TranscriptArchive:
    """Build the service using the exact operator-selected receipt index."""
    base = index_path.parent
    return _service(base, index_path=index_path)


def main(argv=None) -> int:
    try:
        return _main(argv)
    except (ArchiveError, TranscriptError) as exc:
        raise SystemExit(exc.code) from None
    except (sqlite3.Error, OSError):
        raise SystemExit("archive_unavailable") from None


def _main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transcript-db", type=Path, required=True)
    parser.add_argument("--archive-index", type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    archive = sub.add_parser("archive")
    archive.add_argument("--session-id", required=True)
    archive.add_argument("--older-than-days", type=float, default=30.0)
    archive.add_argument("--page-size", type=int, default=64)
    archive.add_argument("--dry-run", action="store_true")
    restore = sub.add_parser("restore")
    restore.add_argument("--session-id", required=True)
    restore.add_argument("--limit", type=int, default=1000,
                         help="maximum events to rehydrate (1..100000)")
    args = parser.parse_args(argv)
    if args.action == "archive" and (not 0 <= args.older_than_days <= 36500
                                      or not 1 <= args.page_size <= 64):
        parser.error("older-than-days must be 0..36500 and page-size must be 1..64")
    if args.action == "restore" and not 1 <= args.limit <= 100000:
        parser.error("restore limit must be 1..100000")
    if args.action == "archive":
        cutoff = time.time() - max(0.0, args.older_than_days) * 86400.0
        if args.dry_run:
            summary = _dry_run_summary(args.transcript_db, args.session_id, cutoff)
        else:
            repo = TranscriptArchiveRepository(args.transcript_db)
            repo.init()
            summary = repo.archive_session_summary(args.session_id, cutoff=cutoff)
        if summary is None:
            raise SystemExit("session is not eligible for archive")
        if args.dry_run:
            print({"session_id": args.session_id, **summary, "dry_run": True})
            return 0
        root = args.archive_index.parent if args.archive_index else args.transcript_db.parent
        archive_service = _service_from_index(args.archive_index) if args.archive_index else _service(root)
        print(archive_service.archive_session(repo, args.session_id,
                                              cutoff=cutoff, page_size=args.page_size))
        return 0
    repo = TranscriptArchiveRepository(args.transcript_db)
    repo.init()
    # Restore is explicit and bounded. The object reader verifies AEAD/hash
    # before this repository write transaction starts.
    root = args.archive_index.parent if args.archive_index else args.transcript_db.parent
    archive_service = _service_from_index(args.archive_index) if args.archive_index else _service(root)
    restored = 0
    processed = 0
    cursor = 0
    exhausted = False
    while processed < args.limit:
        events = archive_service.read_events(args.session_id,
                                              limit=min(1000, args.limit - processed),
                                              after_cursor=cursor)
        if not events:
            exhausted = True
            break
        processed += len(events)
        restored += repo.restore_archived_events(events)
        next_cursor = int(events[-1]["cursor"])
        if next_cursor <= cursor:
            raise SystemExit("archive cursor did not advance")
        cursor = next_cursor
        if len(events) < min(1000, args.limit - processed + len(events)):
            exhausted = True
            break
    print({"session_id": args.session_id, "restored": restored,
           "processed": processed, "limit": args.limit, "complete": exhausted})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
