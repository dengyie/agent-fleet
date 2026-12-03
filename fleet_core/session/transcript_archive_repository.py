"""Shared archive transactions over an existing Hub transcript projection.

Hub owns primary transcript initialization and ingestion. The operator adapter
opens only an existing, current schema; it never creates or migrates that DB.
Hub inherits these exact archive operations so maintenance cannot drift from
HTTP ingestion, receipt recovery or retention semantics.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from fleet_core.sqlite import connect as sqlite_connect
from fleet_core.session.errors import TranscriptError
from session_schema import is_valid_session_id, try_validate_event


class TranscriptArchiveRepository:
    """Archive-only adapter; no ingestion, raw decryption or Hub dependency."""

    _error_type = TranscriptError

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)

    def _connect(self):
        # mode=rw prevents a typo from creating an empty transcript database.
        return sqlite_connect(self.db_path.resolve().as_uri() + "?mode=rw", uri=True)

    def init(self) -> None:
        """Validate an existing current schema without DDL or WAL negotiation."""
        conn = None
        try:
            conn = sqlite_connect(self.db_path.resolve().as_uri() + "?mode=ro",
                                  uri=True, wal=False)
            versions = dict(conn.execute("SELECT key,value FROM meta WHERE key IN "
                "('schema_version','delivery_receipts_schema','archive_receipts_schema')"))
            if versions != {"schema_version": "2", "delivery_receipts_schema": "1",
                            "archive_receipts_schema": "3"}:
                raise self._error_type("archive_repository_not_ready")
            required = {
                "redacted_events": ["session_id", "event_id", "stream_id", "machine_id",
                    "sequence", "kind", "capture_quality", "emitted_at", "redacted_json"],
                "redacted_event_order": ["cursor", "session_id", "event_id"],
                "delivery_receipts": ["session_id", "machine_id", "stream_id", "sequence", "event_id"],
            }
            for table, names in required.items():
                if [row[1] for row in conn.execute(f"PRAGMA table_info({table})")] != names:
                    raise self._error_type("archive_repository_not_ready")
            self._validate_archive_schema(conn)
            indexes = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'")}
            if not {"idx_redacted_ingestion", "uq_archived_event_cursor",
                    "idx_archived_cursor", "idx_archived_kind"} <= indexes:
                raise self._error_type("archive_repository_not_ready")
            triggers = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
            if not {"trg_redacted_ingestion", "trg_archive_invalidate"} <= triggers:
                raise self._error_type("archive_repository_not_ready")
        except (sqlite3.Error, ValueError, OSError) as exc:
            raise self._error_type("archive_repository_not_ready") from exc
        finally:
            if conn is not None:
                conn.close()

    @classmethod
    def _validate_session_id(cls, session_id) -> str:
        if not is_valid_session_id(session_id):
            raise cls._error_type("invalid_session_id")
        return session_id

    @staticmethod
    def _validate_archive_schema(conn) -> None:
        expected = {
            "transcript_archive_pages": (["session_id", "start_cursor", "end_cursor", "event_count", "sha256", "key_id", "verified"],
                ["TEXT", "INTEGER", "INTEGER", "INTEGER", "TEXT", "TEXT", "INTEGER"], [1, 1, 1, 1, 1, 1, 1], [1, 2, 3, 0, 0, 0, 0]),
            "archived_event_receipts": (["session_id", "event_id", "machine_id", "stream_id", "sequence", "cursor", "identity_sha256", "kind"],
                ["TEXT", "TEXT", "TEXT", "TEXT", "INTEGER", "INTEGER", "TEXT", "TEXT"], [1] * 8, [1, 2, 0, 0, 0, 0, 0, 0]),
            "archived_delivery_receipts": (["session_id", "machine_id", "stream_id", "sequence", "event_id"],
                ["TEXT", "TEXT", "TEXT", "INTEGER", "TEXT"], [1, 1, 1, 1, 1], [1, 3, 4, 2, 0]),
            "transcript_archive_sessions": (["session_id", "event_count", "max_cursor", "verified"],
                ["TEXT", "INTEGER", "INTEGER", "INTEGER"], [1, 1, 1, 1], [1, 0, 0, 0]),
        }
        for table, (names, types, notnull, pk) in expected.items():
            schema = conn.execute(f"PRAGMA table_info({table})").fetchall()
            if ([row[1] for row in schema] != names
                    or [row[2].upper() for row in schema] != types
                    or [row[3] for row in schema] != notnull
                    or [row[5] for row in schema] != pk):
                raise ValueError("archive_receipts_schema")

    @staticmethod
    def _init_archive_receipts(conn) -> None:
        """Atomic additive migration for verified per-session archive pages."""
        conn.execute("BEGIN IMMEDIATE")
        try:
            version = conn.execute("SELECT value FROM meta WHERE key='archive_receipts_schema'").fetchone()
            if version is not None and version[0] not in {"1", "2", "3"}:
                raise ValueError("archive_receipts_schema")
            expected_tables = {
                "transcript_archive_pages", "archived_event_receipts",
                "archived_delivery_receipts", "transcript_archive_sessions",
            }
            existing_tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")} & expected_tables
            if ((version is None and existing_tables)
                    or (version is not None and existing_tables != expected_tables)):
                # DDL and version marker are committed together. An unversioned
                # or partial archive schema can only be corruption; don't
                # silently adopt it or write additional objects around it.
                raise ValueError("archive_receipts_schema")
            conn.execute("CREATE TABLE IF NOT EXISTS transcript_archive_pages("
                         "session_id TEXT NOT NULL,start_cursor INTEGER NOT NULL,end_cursor INTEGER NOT NULL,"
                         "event_count INTEGER NOT NULL,sha256 TEXT NOT NULL,key_id TEXT NOT NULL,"
                         "verified INTEGER NOT NULL CHECK(verified=1),PRIMARY KEY(session_id,start_cursor,end_cursor))")
            conn.execute("CREATE TABLE IF NOT EXISTS archived_event_receipts("
                         "session_id TEXT NOT NULL,event_id TEXT NOT NULL,machine_id TEXT NOT NULL,"
                         "stream_id TEXT NOT NULL,sequence INTEGER NOT NULL,cursor INTEGER NOT NULL,"
                         "identity_sha256 TEXT NOT NULL,kind TEXT NOT NULL,PRIMARY KEY(session_id,event_id))")
            conn.execute("CREATE TABLE IF NOT EXISTS archived_delivery_receipts("
                         "session_id TEXT NOT NULL,machine_id TEXT NOT NULL,stream_id TEXT NOT NULL,"
                         "sequence INTEGER NOT NULL,event_id TEXT NOT NULL,"
                         "PRIMARY KEY(session_id,sequence,machine_id,stream_id)) WITHOUT ROWID")
            conn.execute("CREATE TABLE IF NOT EXISTS transcript_archive_sessions("
                         "session_id TEXT PRIMARY KEY,event_count INTEGER NOT NULL,max_cursor INTEGER NOT NULL,"
                         "verified INTEGER NOT NULL CHECK(verified=1)) WITHOUT ROWID")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_archived_event_sequence "
                         "ON archived_event_receipts(session_id,sequence,cursor)")
            columns = [r[1] for r in conn.execute("PRAGMA table_info(archived_event_receipts)")]
            if "kind" not in columns and version is not None and version[0] in {"1", "2"}:
                # An old receipt can be upgraded only while its original event
                # metadata is still available. Never guess a cold event kind.
                if conn.execute("SELECT 1 FROM archived_event_receipts a LEFT JOIN redacted_events e "
                                "USING(session_id,event_id) WHERE e.event_id IS NULL LIMIT 1").fetchone():
                    raise ValueError("archive_receipts_schema")
                conn.execute("ALTER TABLE archived_event_receipts ADD COLUMN kind TEXT NOT NULL DEFAULT ''")
                conn.execute("UPDATE archived_event_receipts SET kind=(SELECT e.kind FROM redacted_events e "
                             "WHERE e.session_id=archived_event_receipts.session_id "
                             "AND e.event_id=archived_event_receipts.event_id)")
            TranscriptArchiveRepository._validate_archive_schema(conn)
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_archived_event_cursor ON archived_event_receipts(cursor)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_archived_cursor ON archived_event_receipts(session_id,cursor)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_archived_kind ON archived_event_receipts(session_id,kind,sequence,cursor)")
            # Covers old writers during rollback and explicit restore too.
            conn.execute("CREATE TRIGGER IF NOT EXISTS trg_archive_invalidate AFTER INSERT ON redacted_events BEGIN "
                         "DELETE FROM transcript_archive_sessions WHERE session_id=NEW.session_id; END")
            conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('archive_receipts_schema','3')")
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise


    @staticmethod
    def _set_archive_complete(conn, session_id: str, event_count: int, max_cursor: int) -> None:
        """Publish the retention gate only after every page is compacted."""
        conn.execute("INSERT OR REPLACE INTO transcript_archive_sessions VALUES(?,?,?,1)",
                     (session_id, event_count, max_cursor))


    @staticmethod
    def _clear_archive_complete(conn, session_id: str) -> None:
        conn.execute("DELETE FROM transcript_archive_sessions WHERE session_id=?", (session_id,))


    def mark_archive_complete(self, session_id: str, event_count: int, max_cursor: int) -> None:
        self._validate_session_id(session_id)
        if (type(event_count) is not int or event_count <= 0
                or type(max_cursor) is not int or max_cursor <= 0):
            raise self._error_type("invalid_archive_page")
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT COUNT(*) AS count,COALESCE(MAX(o.cursor),0) AS max_cursor "
                               "FROM redacted_events e JOIN redacted_event_order o USING(session_id,event_id) "
                               "WHERE e.session_id=?", (session_id,)).fetchone()
            if int(row["count"]) != event_count or int(row["max_cursor"]) != max_cursor:
                raise self._error_type("archive_source_changed")
            pages = conn.execute("SELECT COALESCE(SUM(event_count),0) AS count,COALESCE(MAX(end_cursor),0) AS max_cursor "
                                 "FROM transcript_archive_pages WHERE session_id=? AND verified=1", (session_id,)).fetchone()
            if int(pages["count"]) != event_count or int(pages["max_cursor"]) != max_cursor:
                raise self._error_type("archive_source_changed")
            self._set_archive_complete(conn, session_id, event_count, max_cursor)
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()


    @classmethod
    def _assert_archive_page_shape(cls, page: dict, events: list[dict]) -> None:
        if (not isinstance(page, dict) or not isinstance(events, list) or not events
                or any(not isinstance(item, dict) for item in events)
                or len(events) != page.get("event_count")
                or events[0].get("cursor") != page.get("start_cursor")
                or events[-1].get("cursor") != page.get("end_cursor")):
            raise cls._error_type("invalid_archive_page")
        previous = 0
        for item in events:
            if not isinstance(item, dict):
                raise cls._error_type("invalid_archive_page")
            event, cursor = item.get("event"), item.get("cursor")
            if (type(cursor) is not int or cursor <= previous or not isinstance(event, dict)
                    or event.get("session_id") != page.get("session_id")
                    or not isinstance(event.get("event_id"), str)
                    or type(event.get("sequence")) is not int):
                raise cls._error_type("invalid_archive_page")
            previous = cursor


    @staticmethod
    def _archive_identity_digest(value: dict) -> str:
        import hashlib
        stable = {key: item for key, item in value.items()
                  if key not in {"sequence", "emitted_at"}}
        return hashlib.sha256(json.dumps(stable, ensure_ascii=True,
            sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


    def archive_session_summary(self, session_id: str, *, cutoff: float,
                                read_only: bool = False) -> dict | None:
        self._validate_session_id(session_id)
        cutoff_jd = float(cutoff) / 86400.0 + 2440587.5
        conn = (sqlite_connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True, wal=False)
                if read_only else self._connect())
        try:
            row = conn.execute("SELECT COUNT(*) AS event_count,COALESCE(MAX(o.cursor),0) AS max_cursor,"
                "COUNT(julianday(upper(e.emitted_at))) AS valid_times,MAX(julianday(upper(e.emitted_at))) AS newest "
                "FROM redacted_events e JOIN redacted_event_order o USING(session_id,event_id) WHERE e.session_id=?",
                (session_id,)).fetchone()
            if (row["event_count"] == 0 or row["valid_times"] != row["event_count"]
                    or row["newest"] is None or row["newest"] >= cutoff_jd):
                return None
            return {"event_count": int(row["event_count"]), "max_cursor": int(row["max_cursor"])}
        finally:
            conn.close()


    def export_redacted_page(self, session_id: str, *, after_cursor: int, limit: int = 64) -> list[dict]:
        self._validate_session_id(session_id)
        if type(after_cursor) is not int or after_cursor < 0 or type(limit) is not int or not 1 <= limit <= 64:
            raise self._error_type("invalid_archive_page")
        conn = self._connect()
        try:
            rows = conn.execute("SELECT o.cursor,e.redacted_json FROM redacted_event_order o JOIN redacted_events e USING(session_id,event_id) "
                "WHERE o.session_id=? AND o.cursor>? ORDER BY o.cursor LIMIT ?", (session_id, after_cursor, limit)).fetchall()
        finally:
            conn.close()
        result = []
        for row in rows:
            try:
                event = json.loads(row["redacted_json"])
                if not isinstance(event, dict):
                    raise ValueError
            except (ValueError, TypeError, RecursionError):
                raise self._error_type("archive_source_invalid") from None
            result.append({"cursor": int(row["cursor"]), "event": event})
        return result


    def compact_archived_page(self, page: dict, events: list[dict]) -> int:
        self._assert_archive_page_shape(page, events)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for item in events:
                event, cursor = item.get("event"), item.get("cursor")
                row = conn.execute("SELECT e.redacted_json,o.cursor FROM redacted_events e JOIN redacted_event_order o USING(session_id,event_id) "
                    "WHERE e.session_id=? AND e.event_id=?", (page["session_id"], event.get("event_id"))).fetchone()
                if row is None:
                    raise self._error_type("archive_source_changed")
                current = json.loads(row["redacted_json"])
                if row["cursor"] != cursor:
                    raise self._error_type("archive_source_changed")
                identity = self._archive_identity_digest(event)
                if isinstance(current, dict) and "_archive_stub_v1" in current:
                    if current["_archive_stub_v1"].get("identity_sha256") != identity:
                        raise self._error_type("archive_source_changed")
                else:
                    if current != event:
                        raise self._error_type("archive_source_changed")
                    stub = {"_archive_stub_v1": {"identity_sha256": identity}}
                    conn.execute("UPDATE redacted_events SET redacted_json=? WHERE session_id=? AND event_id=?",
                        (json.dumps(stub, separators=(",", ":")), page["session_id"], event["event_id"]))
                conn.execute("INSERT OR IGNORE INTO archived_event_receipts VALUES(?,?,?,?,?,?,?,?)",
                    (page["session_id"], event["event_id"], event.get("machine_id") or "",
                     event.get("stream_id") or "", event["sequence"], cursor,
                     identity, event["kind"]))
                conn.execute("INSERT OR IGNORE INTO archived_delivery_receipts VALUES(?,?,?,?,?)",
                    (page["session_id"], event.get("machine_id") or "",
                     event.get("stream_id") or "", event["sequence"], event["event_id"]))
                conn.execute("INSERT OR IGNORE INTO archived_delivery_receipts "
                             "SELECT session_id,machine_id,stream_id,sequence,event_id FROM delivery_receipts "
                             "WHERE session_id=? AND event_id=?", (page["session_id"], event["event_id"]))
                # Keep the existing ACK projection populated as well. Its
                # foreign key remains valid while the compact identity row is
                # retained, and old readers continue to see the same receipt.
                conn.execute("INSERT OR IGNORE INTO delivery_receipts VALUES(?,?,?,?,?)",
                    (page["session_id"], event.get("machine_id") or "",
                     event.get("stream_id") or "", event["sequence"], event["event_id"]))
            conn.execute("INSERT OR REPLACE INTO transcript_archive_pages VALUES(?,?,?,?,?,?,1)",
                (page["session_id"], page["start_cursor"], page["end_cursor"], page["event_count"], page["sha256"], page["key_id"]))
            self._clear_archive_complete(conn, page["session_id"])
            conn.commit()
            return len(events)
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()


    def restore_archived_events(self, events: list[dict]) -> int:
        """Atomically rehydrate verified cold events at their original Hub cursors."""
        if not isinstance(events, list) or not events or len(events) > 1000:
            raise self._error_type("invalid_archive_page")
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            changed = 0
            for item in events:
                event = item.get("event") if isinstance(item, dict) else None
                cursor = item.get("cursor") if isinstance(item, dict) else None
                if not isinstance(event, dict) or type(cursor) is not int or not 1 <= cursor <= (1 << 63) - 1:
                    raise self._error_type("archive_source_invalid")
                ok, _ = try_validate_event(event)
                if not ok:
                    raise self._error_type("archive_source_invalid")
                receipt = conn.execute("SELECT * FROM archived_event_receipts WHERE session_id=? AND event_id=?",
                                       (event["session_id"], event["event_id"])).fetchone()
                if (receipt is None or int(receipt["cursor"]) != cursor
                        or receipt["sequence"] != event["sequence"] or receipt["kind"] != event["kind"]
                        or receipt["identity_sha256"] != self._archive_identity_digest(event)):
                    raise self._error_type("archive_source_changed")
                row = conn.execute("SELECT o.cursor,e.redacted_json FROM redacted_events e "
                                   "JOIN redacted_event_order o USING(session_id,event_id) "
                                   "WHERE e.session_id=? AND e.event_id=?",
                                   (event["session_id"], event["event_id"])).fetchone()
                if row is not None:
                    if int(row["cursor"]) != cursor:
                        raise self._error_type("archive_source_changed")
                    current = json.loads(row["redacted_json"])
                    if isinstance(current, dict) and "_archive_stub_v1" in current:
                        if current["_archive_stub_v1"].get("identity_sha256") != receipt["identity_sha256"]:
                            raise self._error_type("archive_source_changed")
                        conn.execute("UPDATE redacted_events SET redacted_json=? WHERE session_id=? AND event_id=?",
                                     (json.dumps(event, ensure_ascii=True), event["session_id"], event["event_id"]))
                        changed += 1
                    elif current != event:
                        raise self._error_type("archive_source_changed")
                else:
                    if conn.execute("SELECT 1 FROM redacted_event_order WHERE cursor=?", (cursor,)).fetchone():
                        raise self._error_type("archive_source_changed")
                    conn.execute("INSERT INTO redacted_events(event_id,session_id,stream_id,machine_id,sequence,"
                                 "kind,capture_quality,emitted_at,redacted_json) VALUES(?,?,?,?,?,?,?,?,?)",
                                 (event["event_id"], event["session_id"], event.get("stream_id"),
                                  event.get("machine_id"), event["sequence"], event["kind"],
                                  event["capture_quality"], event["emitted_at"], json.dumps(event, ensure_ascii=True)))
                    # The compatibility insert trigger allocates an order row.
                    # Move that row rather than inserting a duplicate identity.
                    conn.execute("UPDATE redacted_event_order SET cursor=? WHERE session_id=? AND event_id=?",
                                 (cursor, event["session_id"], event["event_id"]))
                    changed += 1
                conn.execute("INSERT OR IGNORE INTO delivery_receipts "
                             "SELECT session_id,machine_id,stream_id,sequence,event_id FROM archived_delivery_receipts "
                             "WHERE session_id=? AND event_id=?", (event["session_id"], event["event_id"]))
            conn.commit()
            return changed
        except self._error_type:
            raise
        except sqlite3.IntegrityError as exc:
            raise self._error_type("archive_source_changed") from exc
        except (sqlite3.Error, ValueError, TypeError, RecursionError) as exc:
            raise self._error_type("archive_unavailable") from exc
        finally:
            if conn.in_transaction:
                conn.rollback()
            conn.close()
