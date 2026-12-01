"""Tests for the independent hub SessionRepository (Task 5).

The session metadata repository owns session rows, the per-session stream
cursor, the event dedupe key, and capability state.  It is a separate durable
store (its own SQLite file) -- never the legacy observation JSONL, the
``events.jsonl`` log, the task SQLite, or ordinary task rows.

Coverage (from the Task 5 brief):

- the session repository root is separate from state/task paths;
- upsert validated session specifications and reject invalid ones without
  leaking exception text;
- stream cursor advances monotonically and dedupe is idempotent
  (re-ingesting the same event_id yields a duplicate, never a second row);
- capability state round-trips;
- a stray anomalous session row never poisons later queries;
- repository errors are classified with bounded codes that never embed
  paths, exception text, or raw input.
"""

import tempfile
import unittest
import sqlite3
from pathlib import Path

import pytest

from hub.config import FleetConfig
from hub.infrastructure.session_repository import (
    SCHEMA_VERSION,
    SessionError,
    SessionRepository,
)


def _spec(machine_id="host-t5-1", session_id=None, **extra):
    spec = {
        "machine_id": machine_id,
        "session_id": session_id or "sess_t5_a1b2",
        "managed": True,
        "capture_quality": "structured",
        "process_group_id": "grp_t5_001",
        "attempt_id": "att_t5_001",
    }
    spec.update(extra)
    return spec


class SessionRepositoryConstructionTests(unittest.TestCase):
    def test_session_repo_paths_are_separate_from_state_and_task_paths(self):
        root = Path(tempfile.mkdtemp())
        cfg = FleetConfig.from_root(root, session_repositories_enabled=True)
        self.assertTrue(cfg.session_repositories_enabled)
        # The session DB and transcript root must not live in the legacy
        # observation state directory, and must not collide with the task
        # DB / events log paths.
        self.assertIsNotNone(cfg.session_db)
        self.assertIsNotNone(cfg.session_transcript_root)
        self.assertNotEqual(cfg.session_db.parent, cfg.state_dir)
        self.assertNotEqual(cfg.session_db, cfg.task_db)
        self.assertNotEqual(cfg.session_db, cfg.event_log)
        self.assertNotEqual(cfg.session_transcript_root, cfg.state_dir)
        # The session DB lives outside the legacy state tree.
        self.assertNotIn(str(cfg.session_db), {str(cfg.task_db), str(cfg.event_log)})

    def test_session_repo_disabled_by_default(self):
        cfg = FleetConfig.from_root(Path(tempfile.mkdtemp()))
        self.assertFalse(cfg.session_repositories_enabled)
        self.assertIsNone(cfg.session_db)
        self.assertIsNone(cfg.session_transcript_root)

    def test_session_repo_supports_explicit_override(self):
        root = Path(tempfile.mkdtemp())
        db = root / "custom" / "meta.db"
        tr = root / "custom" / "transcripts"
        cfg = FleetConfig.from_root(
            root, session_repositories_enabled=True,
            session_db=db, session_transcript_root=tr,
        )
        self.assertEqual(cfg.session_db, db)
        self.assertEqual(cfg.session_transcript_root, tr)


class SessionRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db_path = self.tmp / "sessions.db"
        self.repo = SessionRepository(self.db_path)
        self.repo.init()

    def test_init_records_schema_version(self):
        self.assertEqual(SCHEMA_VERSION, 7)
        self.assertEqual(self.repo.schema_version(), 7)

    def test_init_installs_bounded_directory_read_indexes(self):
        with sqlite3.connect(self.db_path) as connection:
            indexes = {
                row[1] for row in connection.execute(
                    "PRAGMA index_list(session_directory)")
            }
            self.assertIn("idx_session_directory_cursor", indexes)
            self.assertIn("idx_sessions_started", {
                row[1] for row in connection.execute(
                    "PRAGMA index_list(sessions)")
            })
            self.assertIn("idx_sessions_machine_started", {
                row[1] for row in connection.execute(
                    "PRAGMA index_list(sessions)")
            })
            self.assertEqual(connection.execute("PRAGMA quick_check").fetchone()[0], "ok")
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_directory_page_uses_cursor_index_for_machine_filter(self):
        with sqlite3.connect(self.db_path) as connection:
            plan = list(connection.execute(
                "EXPLAIN QUERY PLAN SELECT s.session_id FROM session_directory d "
                "INDEXED BY idx_session_directory_cursor JOIN sessions s USING(session_id) "
                "WHERE d.directory_cursor<=? AND s.machine_id=? "
                "ORDER BY d.directory_cursor DESC LIMIT ?", (100, "m1", 11)))
        details = " | ".join(row[3] for row in plan)
        self.assertIn("idx_session_directory_cursor", details)
        self.assertNotIn("TEMP B-TREE", details)

    def test_index_migration_rolls_back_atomically(self):
        with sqlite3.connect(self.db_path) as connection:
            for index in ("idx_sessions_started", "idx_sessions_machine_started",
                          "idx_session_directory_cursor"):
                connection.execute(f"DROP INDEX {index}")
        original = self.repo._migrate_indexes

        def fail_after_indexes(connection):
            original(connection)
            raise sqlite3.OperationalError("index migration probe")

        self.repo._migrate_indexes = fail_after_indexes
        self.repo.init()
        self.assertFalse(self.repo.management_available)
        with sqlite3.connect(self.db_path) as connection:
            session_indexes = {
                row[1] for row in connection.execute("PRAGMA index_list(sessions)")
            }
            directory_indexes = {
                row[1] for row in connection.execute(
                    "PRAGMA index_list(session_directory)")
            }
        self.assertNotIn("idx_sessions_started", session_indexes)
        self.assertNotIn("idx_sessions_machine_started", session_indexes)
        self.assertNotIn("idx_session_directory_cursor", directory_indexes)

    def test_upsert_and_get_session(self):
        spec = _spec()
        row = self.repo.upsert_session(spec)
        self.assertEqual(row["session_id"], spec["session_id"])
        self.assertEqual(row["machine_id"], spec["machine_id"])
        self.assertTrue(row["managed"])
        got = self.repo.get_session(spec["session_id"])
        self.assertIsNotNone(got)
        self.assertEqual(got["session_id"], spec["session_id"])
        self.assertEqual(got["capture_quality"], "structured")
        self.assertEqual(got["process_group_id"], "grp_t5_001")

    def test_upsert_preserves_managed_binding_when_later_event_is_sparse(self):
        """Telemetry must not revoke a managed session implicitly."""
        self.repo.upsert_session(_spec())

        row = self.repo.upsert_session({
            "session_id": "sess_t5_a1b2",
            "machine_id": "host-t5-1",
            "managed": False,
            "capture_quality": "best_effort",
        })

        self.assertTrue(row["managed"])
        self.assertEqual(row["process_group_id"], "grp_t5_001")
        self.assertEqual(row["attempt_id"], "att_t5_001")

    def test_upsert_rejects_binding_drift(self):
        self.repo.upsert_session(_spec())

        with self.assertRaises(SessionError) as ctx:
            self.repo.upsert_session(_spec(process_group_id="grp_other"))

        self.assertEqual(ctx.exception.code, "session_binding_mismatch")
        row = self.repo.get_session("sess_t5_a1b2")
        self.assertEqual(row["process_group_id"], "grp_t5_001")

        with self.assertRaises(SessionError) as ctx:
            self.repo.upsert_session(_spec(attempt_id="att_other"))
        self.assertEqual(ctx.exception.code, "session_binding_mismatch")
        self.assertEqual(self.repo.get_session("sess_t5_a1b2")["attempt_id"],
                         "att_t5_001")

    def test_best_effort_quality_cannot_be_upgraded_by_late_event(self):
        self.repo.upsert_session({
            "session_id": "sess_quality",
            "machine_id": "host-t5-1",
            "managed": True,
            "capture_quality": "best_effort",
            "process_group_id": "grp_quality",
        })

        row = self.repo.upsert_session({
            "session_id": "sess_quality",
            "machine_id": "host-t5-1",
            "managed": True,
            "capture_quality": "exact",
            "process_group_id": "grp_quality",
        })

        self.assertEqual(row["capture_quality"], "best_effort")

    def test_close_session_is_terminal_and_preserves_finished_at(self):
        sid = "sess_close_repo"
        self.repo.upsert_session(_spec(session_id=sid))
        closed = self.repo.close_session(sid, "closed", "2026-08-26T00:00:00Z")
        self.assertEqual(closed["status"], "closed")
        self.assertEqual(closed["finished_at"], "2026-08-26T00:00:00Z")
        reopened = self.repo.upsert_session(_spec(session_id=sid))
        self.assertEqual(reopened["status"], "closed")
        self.assertEqual(reopened["finished_at"], "2026-08-26T00:00:00Z")
        self.repo.close_session(sid, "failed", "2026-08-27T00:00:00Z")
        final = self.repo.get_session(sid)
        self.assertEqual(final["status"], "closed")
        self.assertEqual(final["finished_at"], "2026-08-26T00:00:00Z")

    def test_ack_cursor_reads_durable_prefix_only(self):
        sid = "sess_ack_cursor"
        self.repo.note_event(sid, "evt_4", 4, "step_start")
        self.repo.acknowledge(sid, 4)
        self.assertEqual(self.repo.ack_cursor(sid), 4)

    def test_acknowledge_clamps_to_last_sequence(self):
        sid = "sess_ack_clamp"
        self.repo.note_event(sid, "evt_5", 5, "step_start")
        self.repo.acknowledge(sid, 99)
        self.assertEqual(self.repo.ack_cursor(sid), 5)

    def test_ack_cursor_clamps_legacy_invalid_row(self):
        sid = "sess_ack_legacy"
        conn = self.repo._connect()
        try:
            conn.execute(
                "INSERT INTO stream_state (session_id, last_sequence, ack_sequence)"
                " VALUES (?, 5, 99)", (sid,))
        finally:
            conn.close()
        self.assertEqual(self.repo.ack_cursor(sid), 5)

    def test_upsert_rejects_invalid_spec_with_bounded_error(self):
        # managed without process_group_id must be rejected (bounded code).
        with self.assertRaises(SessionError) as ctx:
            self.repo.upsert_session(_spec(process_group_id=None))
        self.assertEqual(ctx.exception.code, "invalid_session_spec")
        self.assertNotIn(str(ctx.exception), "process_group_id")

    def test_upsert_rejects_non_opaque_binding_fields(self):
        for field in ("machine_id", "process_group_id", "attempt_id"):
            with self.subTest(field=field):
                spec = _spec(**{field: "../../etc/passwd"})
                with self.assertRaises(SessionError) as ctx:
                    self.repo.upsert_session(spec)
                self.assertEqual(ctx.exception.code, "invalid_session_spec")

    def test_corrupt_cursor_values_are_safe_to_read(self):
        sid = "sess_corrupt_cursor"
        conn = self.repo._connect()
        try:
            conn.execute(
                "INSERT INTO stream_state (session_id, last_sequence, ack_sequence)"
                " VALUES (?, 'not-an-int', 'also-not-an-int')", (sid,))
        finally:
            conn.close()
        self.assertEqual(self.repo.stream_cursor(sid), 0)
        self.assertEqual(self.repo.ack_cursor(sid), 0)

    def test_list_sessions_filters_by_machine(self):
        self.repo.upsert_session(_spec(session_id="sess_a", machine_id="m1"))
        self.repo.upsert_session(_spec(session_id="sess_b", machine_id="m2"))
        rows = self.repo.list_sessions(machine_id="m1")
        self.assertEqual([r["session_id"] for r in rows], ["sess_a"])

    def test_stream_cursor_advances_monotonically(self):
        sid = "sess_cursor"
        self.repo.init_stream(sid)
        self.assertEqual(self.repo.stream_cursor(sid), 0)
        self.repo.note_event(sid, "evt_1", 1, "user_message")
        self.repo.note_event(sid, "evt_2", 2, "assistant_message")
        self.assertEqual(self.repo.stream_cursor(sid), 2)

    def test_note_event_concurrent_writes_never_regress_cursor(self):
        # Two writers racing on one session must leave the cursor at the
        # highest sequence seen, regardless of write ordering (the cursor
        # merges with MAX atomically inside the upsert statement).
        sid = "sess_race"
        import threading
        barrier = threading.Barrier(2)

        def worker(seq):
            barrier.wait()
            self.repo.note_event(sid, f"evt_{seq}", seq, "user_message")

        t1 = threading.Thread(target=worker, args=(3,))
        t2 = threading.Thread(target=worker, args=(4,))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        self.assertEqual(self.repo.stream_cursor(sid), 4)

    def test_acknowledge_never_regresses(self):
        sid = "sess_ack_monotonic"
        self.repo.note_event(sid, "evt_5", 5, "step_start")
        self.repo.acknowledge(sid, 5)
        self.repo.acknowledge(sid, 2)  # late lower ack must not regress
        conn = self.repo._connect()
        try:
            row = conn.execute(
                "SELECT ack_sequence FROM stream_state WHERE session_id=?",
                (sid,)).fetchone()
        finally:
            conn.close()
        self.assertEqual(int(row["ack_sequence"]), 5)

    def test_acknowledge_never_advances_last_sequence(self):
        sid = "sess_ack"
        self.repo.note_event(sid, "evt_1", 5, "step_start")
        self.repo.acknowledge(sid, 3)
        self.assertEqual(self.repo.stream_cursor(sid), 5)

    def test_event_dedupe_is_idempotent(self):
        sid = "sess_dedupe"
        self.assertTrue(self.repo.event_seen(sid, "evt_x"))
        self.assertFalse(self.repo.event_seen(sid, "evt_x"), )  # noqa: E712
        self.assertTrue(self.repo.event_seen(sid, "evt_y"))
        # A second, distinct event with a distinct id is a new event.
        self.assertTrue(self.repo.event_seen(sid, "evt_z"))

    def test_invalid_session_id_rejected(self):
        # path-looking session ids must be refused at the repository boundary.
        with self.assertRaises(SessionError):
            self.repo.get_session("../../etc/passwd")
        with self.assertRaises(SessionError):
            self.repo.note_event("../../etc/passwd", "e", 1, "step_start")

    def test_capabilities_round_trip(self):
        sid = "sess_caps"
        self.assertEqual(self.repo.get_capabilities(sid), [])
        self.repo.set_capabilities(sid, ["exact", "pending2"])
        self.repo.set_capabilities(sid, ["exact", "pending2", "process_group"])
        self.assertEqual(
            sorted(self.repo.get_capabilities(sid)),
            sorted(["process_group", "pending2", "exact"]),
        )

    def test_non_managed_session_is_not_treated_as_managed(self):
        row = self.repo.upsert_session(_spec(managed=False))
        self.assertFalse(row["managed"])

    def test_native_metadata_projection_uses_per_field_hub_cursors(self):
        sid = "sess_metadata_order"
        self.repo.upsert_session(_spec(session_id=sid))
        self.repo.update_session_metadata(sid, 12, {"model": "model-new"})
        self.repo.update_session_metadata(sid, 10, {"title": "Native title"})
        self.repo.update_session_metadata(sid, 11, {"model": "model-stale"})
        self.repo.update_session_metadata(sid, 13, {"title": "Renamed title"})
        self.repo.update_session_metadata(sid, 15, {
            "native_started_at": "2026-09-01T00:00:00Z",
        })
        self.repo.update_session_metadata(sid, 14, {
            "native_started_at": "2026-08-31T00:00:00Z",
        })

        row = self.repo.get_session(sid)
        self.assertEqual(row["native_title"], "Renamed title")
        self.assertEqual(row["model"], "model-new")
        self.assertEqual(row["native_started_at"], "2026-08-31T00:00:00Z")

    def test_stray_session_row_does_not_poison_listing(self):
        # A row written directly with an unknown status must not break reads
        # of other, well-formed rows.
        row_ok = self.repo.upsert(_spec(session_id="sess_ok_b", machine_id="m_ok"))
        conn = self.repo._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO sessions (session_id, machine_id, managed,"
                " capture_quality, status, started_at, updated_at, process_group_id,"
                " attempt_id, finished_at)"
                " VALUES ('sess_bad', 'm_ok', 1, 'bogus', 'bogus-status',"
                " '2026-08-26T00:00:00Z', '2026-08-26T00:00:00Z',"
                " 'grp', 'att', NULL)"
            )
        finally:
            conn.close()
        rows = self.repo.list_sessions(machine_id="m_ok")
        self.assertIn("sess_ok_b", {r["session_id"] for r in rows})

    def test_error_str_is_bounded_code(self):
        err = SessionError("bounded_code_x")
        self.assertEqual(str(err), "bounded_code_x")


# --- Task 4: agent_family binding ---------------------------------------------

def test_agent_family_roundtrips(tmp_path):
    repo = SessionRepository(tmp_path / "s.db")
    repo.init()
    repo.upsert_session({
        "session_id": "s1", "machine_id": "m1", "managed": True,
        "process_group_id": "grp_1", "agent_family": "codex",
    })
    row = repo.get_session("s1")
    assert row["agent_family"] == "codex"


def test_agent_family_defaults_empty_when_absent(tmp_path):
    repo = SessionRepository(tmp_path / "s.db")
    repo.init()
    repo.upsert_session({"session_id": "s2", "machine_id": "m1"})
    row = repo.get_session("s2")
    assert row["agent_family"] == ""


def test_agent_family_rejects_path_shapes(tmp_path):
    repo = SessionRepository(tmp_path / "s.db")
    repo.init()
    repo.upsert_session({
        "session_id": "s3", "machine_id": "m1", "agent_family": "../../etc/passwd",
    })
    row = repo.get_session("s3")
    assert row["agent_family"] == ""


def test_agent_family_rejects_secret_markers(tmp_path):
    repo = SessionRepository(tmp_path / "s.db")
    repo.init()
    for i, bad in enumerate(("secret_x", "x_key", "MyToken", "pw_password")):
        sid = f"sid_bad_{i}"
        repo.upsert_session({
            "session_id": sid, "machine_id": "m1", "agent_family": bad,
        })
        assert repo.get_session(sid)["agent_family"] == ""


def test_legacy_db_migrates_without_losing_rows(tmp_path):
    import sqlite3
    db = tmp_path / "s.db"
    repo = SessionRepository(db)
    repo.init()
    repo.upsert_session({"session_id": "old", "machine_id": "m1"})
    conn = sqlite3.connect(str(db))
    conn.execute("ALTER TABLE sessions DROP COLUMN agent_family")
    conn.close()
    repo2 = SessionRepository(db)
    repo2.init()  # 幂等,不抛
    assert repo2.get_session("old")["session_id"] == "old"
    assert repo2.get_session("old")["agent_family"] == ""


def test_v3_database_migrates_stable_directory_order_without_losing_sessions(tmp_path):
    import sqlite3

    db = tmp_path / "directory-v3.db"
    repo = SessionRepository(db)
    repo.init()
    for session_id in ("same-time-a", "same-time-b", "older"):
        repo.upsert_session({"session_id": session_id, "machine_id": "m1"})
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE sessions SET started_at='2026-01-01T00:00:00Z',"
                           "updated_at='2026-01-01T00:00:00Z' "
                           "WHERE session_id IN ('same-time-a','same-time-b')")
        connection.execute("UPDATE sessions SET started_at='2025-01-01T00:00:00Z',"
                           "updated_at='2025-01-01T00:00:00Z' WHERE session_id='older'")
        connection.execute("DROP TABLE session_directory")
        connection.execute("UPDATE meta SET value='3' WHERE key='schema_version'")

    migrated = SessionRepository(db)
    migrated.init()
    assert migrated.management_available is True
    assert migrated.schema_version() == 7
    page = migrated.list_sessions_page(limit=10)
    assert [row["session_id"] for row in page["sessions"]] == [
        "same-time-b", "same-time-a", "older"]
    assert page["has_more"] is False


def test_v4_database_migrates_native_metadata_atomically_without_losing_sessions(
        tmp_path):
    import sqlite3

    db = tmp_path / "native-metadata-v4.db"
    repo = SessionRepository(db)
    repo.init()
    repo.upsert_session({"session_id": "kept", "machine_id": "m1"})
    native_columns = (
        "native_title", "title_preview", "title_preview_cursor", "model",
        "model_cursor", "provider", "provider_cursor", "client_version",
        "client_version_cursor", "adapter", "adapter_cursor",
        "native_started_at", "native_started_cursor", "native_title_cursor",
    )
    with sqlite3.connect(db) as connection:
        for column in native_columns:
            connection.execute(f"ALTER TABLE sessions DROP COLUMN {column}")
        connection.execute("UPDATE meta SET value='4' WHERE key='schema_version'")

    migrated = SessionRepository(db)
    migrated.init()
    assert migrated.management_available is True
    assert migrated.schema_version() == 7
    assert migrated.get_session("kept")["session_id"] == "kept"
    with sqlite3.connect(db) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(sessions)")}
    assert set(native_columns) <= columns


def test_native_metadata_migration_rolls_back_columns_and_version_atomically(
        tmp_path, monkeypatch):
    import sqlite3

    db = tmp_path / "native-metadata-v4-failure.db"
    original = SessionRepository(db)
    original.init()
    original.upsert_session({"session_id": "kept", "machine_id": "m1"})
    native_columns = (
        "native_title", "title_preview", "title_preview_cursor", "model",
        "model_cursor", "provider", "provider_cursor", "client_version",
        "client_version_cursor", "adapter", "adapter_cursor",
        "native_started_at", "native_started_cursor", "native_title_cursor",
    )
    with sqlite3.connect(db) as connection:
        for column in native_columns:
            connection.execute(f"ALTER TABLE sessions DROP COLUMN {column}")
        connection.execute("UPDATE meta SET value='4' WHERE key='schema_version'")

    repo = SessionRepository(db)
    migrate = repo._migrate_v5

    def fail_after_columns(connection):
        migrate(connection)
        raise sqlite3.OperationalError("private migration marker")

    monkeypatch.setattr(repo, "_migrate_v5", fail_after_columns)
    repo.init()
    assert repo.management_available is False
    with sqlite3.connect(db) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(sessions)")}
        version = connection.execute(
            "SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    assert not set(native_columns) & columns
    assert version == "4"


def test_directory_migration_rolls_back_table_backfill_and_version_atomically(
        tmp_path, monkeypatch):
    import sqlite3

    db = tmp_path / "directory-v3-failure.db"
    original_repo = SessionRepository(db)
    original_repo.init()
    original_repo.upsert_session({"session_id": "old", "machine_id": "m1"})
    with sqlite3.connect(db) as connection:
        connection.execute("DROP TABLE session_directory")
        connection.execute("UPDATE meta SET value='3' WHERE key='schema_version'")

    repo = SessionRepository(db)
    migrate = repo._migrate_v4

    def fail_after_backfill(connection):
        migrate(connection)
        raise sqlite3.OperationalError("private migration marker")

    monkeypatch.setattr(repo, "_migrate_v4", fail_after_backfill)
    repo.init()
    assert repo.management_available is False
    with sqlite3.connect(db) as connection:
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        version = connection.execute(
            "SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    assert "session_directory" not in tables
    assert version == "3"


@pytest.mark.parametrize("version", ["8", "-1", "broken", "9" * 5000])
def test_unsupported_or_damaged_schema_version_is_preserved_and_disables_management(
        tmp_path, version):
    import sqlite3

    db = tmp_path / "session-version.db"
    repo = SessionRepository(db)
    repo.init()
    repo.upsert_session({"session_id": "kept", "machine_id": "m1"})
    with sqlite3.connect(db) as connection:
        connection.execute(
            "UPDATE meta SET value=? WHERE key='schema_version'", (version,))

    reopened = SessionRepository(db)
    reopened.init()

    assert reopened.management_available is False
    with sqlite3.connect(db) as connection:
        stored_version = connection.execute(
            "SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
        sessions = connection.execute(
            "SELECT session_id FROM sessions").fetchall()
    assert stored_version == version
    assert sessions == [("kept",)]


def test_corrupt_session_meta_schema_fails_closed_without_rebuilding_it(tmp_path):
    import sqlite3

    db = tmp_path / "corrupt-meta.db"
    repo = SessionRepository(db)
    repo.init()
    with sqlite3.connect(db) as connection:
        connection.execute("DROP TABLE meta")
        connection.execute("CREATE TABLE meta(key TEXT PRIMARY KEY)")

    reopened = SessionRepository(db)
    reopened.init()

    assert reopened.management_available is False
    with sqlite3.connect(db) as connection:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(meta)")]
    assert columns == ["key"]


def test_session_id_boundary_matches_transcript_repository(tmp_path):
    """Both repositories reject the same path/DB-shaped session ids so an
    id accepted on the ingest path can always be read back."""
    from hub.infrastructure.transcript_repository import (
        TranscriptError, TranscriptRepository,
    )

    for bad in ("../etc/passwd", "sess.db", "sess.json", "a/b", "a\\b",
                "secret_x"):
        sr = SessionRepository(tmp_path / "sr.db")
        sr.init()
        with pytest.raises(SessionError):
            sr.upsert_session({"session_id": bad, "machine_id": "m"})
        with pytest.raises(SessionError):
            sr.get_session(bad)
        tr = TranscriptRepository(tmp_path / "tr.db", key=b"\x00" * 32)
        tr.init()
        with pytest.raises(TranscriptError):
            tr.read_redacted(bad)


if __name__ == "__main__":
    unittest.main()
