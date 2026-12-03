"""Cold transcript pages preserve the live Hub cursor contract."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from unittest.mock import patch

import pytest

from hub.infrastructure.transcript_archive import (
    ArchiveError,
    TranscriptArchive,
    TranscriptArchiveIndex,
)
from hub.infrastructure.transcript_repository import TranscriptError, TranscriptRepository
from hub.infrastructure.platform_retention import PlatformRetention, RetentionPolicy
from fleet_core.session.transcript_archive_repository import TranscriptArchiveRepository
from fleet_core.session.errors import TranscriptError as OperatorTranscriptError
from tests.test_transcript_repository import _event


class MemoryStore:
    def __init__(self):
        self.objects = {}

    def put(self, path, data):
        self.objects[path] = data

    def get(self, path):
        return self.objects[path]


class HttpResponse:
    def __init__(self, body):
        self.body = body
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self, n=-1):
        return self.body[:n]


def _fixture(tmp_path, *, page_size=2):
    repo = TranscriptRepository(tmp_path / "transcripts.db")
    repo.init()
    for seq in range(1, 6):
        value = _event(seq=seq, text=f"private turn {seq}",
                       event_id=f"evt_{seq}")
        assert repo.ingest(value).status in {"accepted", "gap"}
    index = TranscriptArchiveIndex(tmp_path / "archive-index.db")
    index.init()
    store = MemoryStore()
    archiver = TranscriptArchive(index, store, b"a" * 32, "key-1")
    return repo, index, store, archiver, page_size


def test_operator_archive_repository_is_read_only_during_schema_validation(tmp_path):
    db_path = tmp_path / "transcripts.db"
    operator_repo = TranscriptArchiveRepository(db_path)
    with pytest.raises(OperatorTranscriptError) as missing:
        operator_repo.init()
    assert missing.value.code == "archive_repository_not_ready"
    assert not db_path.exists()

    repo = TranscriptRepository(db_path)
    repo.init()
    with repo._connect() as conn:
        schema_before = conn.execute("PRAGMA schema_version").fetchone()[0]
        row_counts_before = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("redacted_events", "redacted_event_order", "delivery_receipts")
        }
    operator_repo.init()
    assert operator_repo.archive_session_summary("sess_t5_tr1", cutoff=time.time()) is None
    with repo._connect() as conn:
        assert conn.execute("PRAGMA schema_version").fetchone()[0] == schema_before
        assert {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in row_counts_before
        } == row_counts_before


def test_operator_archive_repository_rejects_old_or_damaged_schema_without_repair(tmp_path):
    db_path = tmp_path / "old-transcripts.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
    conn.execute("INSERT INTO meta VALUES('schema_version','2')")
    conn.commit()
    schema_before = conn.execute("PRAGMA schema_version").fetchone()[0]
    conn.close()

    with pytest.raises(OperatorTranscriptError) as raised:
        TranscriptArchiveRepository(db_path).init()
    assert raised.value.code == "archive_repository_not_ready"
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA schema_version").fetchone()[0] == schema_before
        assert [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")] == ["meta"]
    finally:
        conn.close()

    valid = TranscriptRepository(tmp_path / "missing-index.db")
    valid.init()
    with valid._connect() as conn:
        conn.execute("DROP INDEX uq_archived_event_cursor")
        schema_before = conn.execute("PRAGMA schema_version").fetchone()[0]
    with pytest.raises(OperatorTranscriptError) as damaged:
        TranscriptArchiveRepository(valid.db_path).init()
    assert damaged.value.code == "archive_repository_not_ready"
    with valid._connect() as conn:
        assert conn.execute("PRAGMA schema_version").fetchone()[0] == schema_before
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='uq_archived_event_cursor'").fetchone() is None


def test_operator_cli_roundtrip_uses_shared_transactions_and_preserves_cursors(tmp_path, monkeypatch, capsys):
    from tools.session import transcript_archive as cli

    repo, _, _, archive, _ = _fixture(tmp_path)
    expected = repo.export_redacted_page("sess_t5_tr1", after_cursor=0)
    monkeypatch.setattr(cli, "_service", lambda *args, **kwargs: archive)
    assert cli.main(["--transcript-db", str(repo.db_path), "archive",
                     "--session-id", "sess_t5_tr1", "--older-than-days", "0",
                     "--page-size", "2"]) == 0
    assert "'event_count': 5" in capsys.readouterr().out
    repo.archive_reader = archive
    assert [row["cursor"] for row in repo.read_redacted("sess_t5_tr1")] == [1, 2, 3, 4, 5]
    assert _prune(repo)["redacted_events"] == 5
    assert cli.main(["--transcript-db", str(repo.db_path), "restore",
                     "--session-id", "sess_t5_tr1", "--limit", "3"]) == 0
    assert "'restored': 3" in capsys.readouterr().out
    assert repo.export_redacted_page("sess_t5_tr1", after_cursor=0) == expected[:3]
    assert cli.main(["--transcript-db", str(repo.db_path), "restore",
                     "--session-id", "sess_t5_tr1", "--limit", "10"]) == 0
    result = capsys.readouterr().out
    assert "'restored': 2" in result and "'complete': True" in result
    assert repo.export_redacted_page("sess_t5_tr1", after_cursor=0) == expected
    assert repo.ingest(_event(seq=1, text="private turn 1", event_id="evt_1")).status == "duplicate"
    assert cli.main(["--transcript-db", str(repo.db_path), "restore",
                     "--session-id", "sess_t5_tr1", "--limit", "10"]) == 0
    assert "'restored': 0" in capsys.readouterr().out
    for method in ("archive_session_summary", "export_redacted_page", "compact_archived_page",
                   "mark_archive_complete", "restore_archived_events"):
        assert getattr(TranscriptRepository, method) is getattr(TranscriptArchiveRepository, method)


def test_operator_cli_dry_run_handles_uri_characters_without_index_or_credentials(tmp_path, monkeypatch, capsys):
    from tools.session import transcript_archive as cli

    repo = TranscriptRepository(tmp_path / "会话 #query%.db")
    repo.init()
    assert repo.ingest(_event(seq=1, text="private turn", event_id="evt_1")).accepted
    with repo._connect() as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before = hashlib.sha256(repo.db_path.read_bytes()).hexdigest()
    monkeypatch.setattr(cli, "_service", lambda *args, **kwargs: pytest.fail("dry-run created archive service"))
    assert cli.main(["--transcript-db", str(repo.db_path), "archive", "--dry-run",
                     "--session-id", "sess_t5_tr1", "--older-than-days", "0"]) == 0
    result = capsys.readouterr().out
    assert "'event_count': 1" in result and "'dry_run': True" in result
    assert "private turn" not in result
    assert hashlib.sha256(repo.db_path.read_bytes()).hexdigest() == before
    assert not (tmp_path / "archive-index.db").exists()


def test_operator_cli_rejects_damaged_database_with_bounded_error(tmp_path):
    from tools.session import transcript_archive as cli

    db_path = tmp_path / "private-db-path.db"
    db_path.write_bytes(b"not a sqlite database: private-content")
    before = db_path.read_bytes()
    with pytest.raises(SystemExit) as raised:
        cli.main(["--transcript-db", str(db_path), "restore", "--session-id", "sess_t5_tr1"])
    assert str(raised.value) == "archive_repository_not_ready"
    assert db_path.read_bytes() == before


def test_concurrent_archive_cannot_overwrite_a_verified_remote_page(tmp_path):
    repo, index, store, archive, _ = _fixture(tmp_path)
    competitor_index = TranscriptArchiveIndex(index.path)
    competitor = TranscriptArchive(competitor_index, store, b"a" * 32, "key-1")
    original_lookup = index.page_exact
    competed = False

    def stale_lookup(session_id, start, end):
        nonlocal competed
        found = original_lookup(session_id, start, end)
        if not competed:
            competed = True
            assert found is None
            competitor.archive_session(repo, session_id, cutoff=time.time())
            assert _prune(repo)["redacted_events"] == 5
        return found

    with patch.object(index, "page_exact", side_effect=stale_lookup):
        with pytest.raises(ArchiveError) as conflict:
            archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time())
    assert conflict.value.code == "archive_index_conflict"
    repo.archive_reader = archive
    assert [row["payload"]["text"] for row in repo.read_redacted("sess_t5_tr1")] == [
        f"private turn {seq}" for seq in range(1, 6)]


def test_operator_default_index_matches_hub_archive_index(tmp_path, monkeypatch):
    import base64
    from types import SimpleNamespace
    from hub.bootstrap import _transcript_archive_adapter
    from tools.session import transcript_archive as cli

    for name, value in {
        "AGENT_FLEET_MANGODRIVE_URL": "https://drive.example",
        "AGENT_FLEET_MANGODRIVE_USER": "user",
        "AGENT_FLEET_MANGODRIVE_PASSWORD": "password",
        "AGENT_FLEET_MANGODRIVE_PATH": "/transcripts",
        "AGENT_FLEET_TRANSCRIPT_ARCHIVE_KEY_B64": base64.b64encode(b"a" * 32).decode(),
        "AGENT_FLEET_TRANSCRIPT_ARCHIVE_KEY_ID": "key-1",
    }.items():
        monkeypatch.setenv(name, value)
    db_path = tmp_path / "transcripts.db"
    hub_archive = _transcript_archive_adapter(SimpleNamespace(
        extra={"transcript_archive_enabled": True}, session_transcript_root=db_path), {})
    assert cli._service(db_path).index.path == hub_archive.index.path


def test_archive_roundtrip_is_encrypted_verified_and_transparently_pageable(tmp_path):
    repo, _index, store, archive, _ = _fixture(tmp_path)
    summary = archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time() + 1)
    assert summary["event_count"] == 5
    assert summary["verified_pages"] == 1  # default page size is bounded at 64
    assert all(b"private turn" not in payload for payload in store.objects.values())

    repo.archive_reader = archive
    tail = repo.read_redacted("sess_t5_tr1", limit=2, tail=True)
    assert [row["event_id"] for row in tail] == ["evt_4", "evt_5"]
    first = repo.read_redacted("sess_t5_tr1", limit=2, after_cursor=0)
    second = repo.read_redacted("sess_t5_tr1", limit=2,
                                after_cursor=first[-1]["cursor"])
    older = repo.read_redacted("sess_t5_tr1", limit=2,
                               before_cursor=second[0]["cursor"])
    assert [row["event_id"] for row in first] == ["evt_1", "evt_2"]
    assert [row["event_id"] for row in second] == ["evt_3", "evt_4"]
    assert [row["event_id"] for row in older] == ["evt_1", "evt_2"]

    later = _event(seq=6, text="live increment", event_id="evt_6")
    assert repo.ingest(later).status in {"accepted", "gap"}
    live = repo.read_redacted("sess_t5_tr1", limit=10,
                              after_cursor=int(tail[-1]["cursor"]))
    assert [row["event_id"] for row in live] == ["evt_6"]


def test_archive_recovery_is_idempotent_and_preserves_ingest_duplicate_receipts(tmp_path):
    repo, _index, store, archive, _ = _fixture(tmp_path)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time() + 1, page_size=2)
    assert archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time() + 1,
                                   page_size=2)["event_count"] == 5
    # Content may be compacted, but row identity/cursor and durable ACK receipts remain.
    assert repo.ingest(_event(seq=1, text="private turn 1", event_id="evt_1")).status == "duplicate"
    with repo._connect() as conn:
        assert conn.execute("SELECT count(*) FROM delivery_receipts").fetchone()[0] == 5
        stubs = [row[0] for row in conn.execute(
            "SELECT redacted_json FROM redacted_events WHERE session_id=?", ("sess_t5_tr1",))]
    assert all("private turn" not in value for value in stubs)
    assert store.objects


def test_corruption_and_wrong_key_fail_closed(tmp_path):
    repo, index, store, archive, _ = _fixture(tmp_path)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time() + 1)
    ref = index.pages("sess_t5_tr1", tail=True)[0]
    store.objects[ref["object_path"]] = b"tampered"
    with pytest.raises(ArchiveError, match="archive_readback_mismatch"):
        archive.read_events("sess_t5_tr1", limit=1, tail=True)

    good = _fixture(tmp_path / "wrong-key")
    good[3].archive_session(good[0], "sess_t5_tr1", cutoff=time.time() + 1)
    wrong = TranscriptArchive(good[1], good[2], b"b" * 32, "key-1")
    with pytest.raises(ArchiveError, match="archive_object_corrupt"):
        wrong.read_events("sess_t5_tr1", limit=1, tail=True)


def test_index_rejects_unknown_version_without_rewriting(tmp_path):
    path = tmp_path / "archive-index.db"
    index = TranscriptArchiveIndex(path)
    index.init()
    with index._connect() as conn:
        conn.execute("UPDATE archive_meta SET value='99' WHERE key='schema_version'")
    with pytest.raises(ArchiveError, match="archive_index_version"):
        index.init()
    with index._connect() as conn:
        assert conn.execute("SELECT value FROM archive_meta WHERE key='schema_version'").fetchone()[0] == "99"


def test_handoff_reads_cold_payload_after_compaction(tmp_path):
    repo, index, _store, archive, _ = _fixture(tmp_path)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time() + 1, page_size=2)
    repo.archive_reader = archive
    events, truncated = repo.read_handoff_events("sess_t5_tr1", limit=3)
    assert truncated is True
    assert [item["sequence"] for item in events] == [1, 4, 5]
    assert events[-1]["payload"]["text"] == "private turn 5"


def test_archive_gate_is_published_only_after_all_pages(tmp_path):
    repo, _index, _store, archive, _ = _fixture(tmp_path)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time() + 1, page_size=2)
    with repo._connect() as conn:
        row = conn.execute("SELECT event_count,max_cursor,verified FROM transcript_archive_sessions WHERE session_id=?",
                           ("sess_t5_tr1",)).fetchone()
    assert tuple(row) == (5, 5, 1)


def test_archive_rejects_cursor_gap_and_overlap_before_compaction(tmp_path):
    repo, _index, _store, _archive, _ = _fixture(tmp_path)
    with pytest.raises(Exception, match="invalid_archive_page"):
        repo.compact_archived_page({"session_id": "sess_t5_tr1", "start_cursor": 2,
                                    "end_cursor": 3, "event_count": 2}, [
            {"cursor": 2, "event": {"session_id": "sess_t5_tr1", "event_id": "evt_1", "sequence": 1}},
            {"cursor": 2, "event": {"session_id": "sess_t5_tr1", "event_id": "evt_2", "sequence": 2}},
        ])


def test_mangodrive_put_only_retries_json_auth_expiry():
    store = __import__("hub.infrastructure.transcript_archive", fromlist=["MangoDriveStore"]).MangoDriveStore(
        "https://drive.example", "u", "p", "/archive")
    calls = []
    with patch.object(store, "_put_once", side_effect=[__import__("hub.infrastructure.transcript_archive", fromlist=["_ExpiredMangoToken"])._ExpiredMangoToken(), None]) as put:
        store.put("x", b"data")
        assert put.call_count == 2
    with patch.object(store, "_put_once", side_effect=ArchiveError("archive_api_failed")) as put:
        with pytest.raises(ArchiveError, match="archive_api_failed"):
            store.put("x", b"data")
        assert put.call_count == 1


def test_mangodrive_rejects_signed_url_on_other_host(tmp_path):
    store = __import__("hub.infrastructure.transcript_archive", fromlist=["MangoDriveStore"]).MangoDriveStore(
        "https://drive.example", "u", "p", "/archive")
    payload = json.dumps({"code": 200, "data": {"raw_url": "https://attacker.example/x"}}).encode()
    with patch.object(store, "_auth", return_value="token"), patch.object(store, "_request", return_value=payload):
        with pytest.raises(ArchiveError, match="archive_api_failed"):
            store.get("x")


def _prune(repo):
    return PlatformRetention(None, RetentionPolicy(batch_size=2, max_batches=10),
        transcript_db=repo.db_path, transcript_archive_enabled=True).run(now=time.time())


def test_cold_partial_object_boundaries_fill_requested_page(tmp_path):
    repo, _, _, archive, _ = _fixture(tmp_path)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time(), page_size=2)
    assert [r["cursor"] for r in archive.read_events(
        "sess_t5_tr1", limit=2, after_cursor=1)] == [2, 3]
    assert [r["cursor"] for r in archive.read_events(
        "sess_t5_tr1", limit=2, before_cursor=4)] == [2, 3]


def test_retention_restore_preserves_cursors_replay_and_new_ingest(tmp_path):
    repo, _, _, archive, _ = _fixture(tmp_path)
    original = repo.export_redacted_page("sess_t5_tr1", after_cursor=0)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time(), page_size=2)
    assert _prune(repo)["redacted_events"] == 5
    repo.archive_reader = archive
    assert [r["cursor"] for r in repo.read_redacted("sess_t5_tr1")] == [1, 2, 3, 4, 5]
    assert repo.restore_archived_events(original) == 5
    assert repo.restore_archived_events(original) == 0
    assert repo.ingest(_event(seq=1, text="private turn 1", event_id="evt_1")).status == "duplicate"
    assert repo.ingest(_event(seq=6, text="after restore", event_id="evt_6")).status == "accepted"
    with repo._connect() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        cursors = [r[0] for r in conn.execute("SELECT cursor FROM redacted_event_order ORDER BY cursor")]
        assert cursors[:5] == [1, 2, 3, 4, 5]
        assert cursors[-1] > 5


def test_new_event_invalidates_complete_archive_gate(tmp_path):
    repo, _, _, archive, _ = _fixture(tmp_path)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time(), page_size=2)
    assert repo.ingest(_event(seq=6, text="late old event", event_id="evt_6")).status == "accepted"
    with repo._connect() as conn:
        assert conn.execute("SELECT 1 FROM transcript_archive_sessions").fetchone() is None
    assert _prune(repo).get("redacted_events", 0) == 0


def test_corrupt_archive_watermark_keeps_hot_rows(tmp_path):
    for table, statement, params, retained_ids in (
        ("transcript_archive_sessions", "DELETE FROM transcript_archive_sessions WHERE session_id=?", ("sess_t5_tr1",), {f"evt_{i}" for i in range(1, 6)}),
        ("archived_event_receipts", "DELETE FROM archived_event_receipts WHERE session_id=? AND cursor=5", ("sess_t5_tr1",), {"evt_5"}),
        ("transcript_archive_pages", "DELETE FROM transcript_archive_pages WHERE session_id=? AND start_cursor=3", ("sess_t5_tr1",), {"evt_3", "evt_4"}),
    ):
        repo, _, _, archive, _ = _fixture(tmp_path / table)
        archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time(), page_size=2)
        with repo._connect() as conn:
            conn.execute(statement, params)
        _prune(repo)
        with repo._connect() as conn:
            retained = {row[0] for row in conn.execute(
                "SELECT event_id FROM redacted_events WHERE session_id=?", ("sess_t5_tr1",))}
        assert retained_ids <= retained
        repo.archive_reader = archive
        assert [row["event_id"] for row in repo.read_redacted("sess_t5_tr1", limit=10)] == [
            f"evt_{i}" for i in range(1, 6)]


def test_event_id_lookup_fails_closed_after_compaction_without_reader(tmp_path):
    repo, _index, _store, archive, _ = _fixture(tmp_path)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time())
    with pytest.raises(TranscriptError, match="archive_unavailable"):
        repo.read_redacted_events("sess_t5_tr1", ["evt_1"])


def test_event_id_lookup_redacts_archive_reader_failures(tmp_path):
    repo, _index, _store, archive, _ = _fixture(tmp_path)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time())
    repo.archive_reader = archive
    with patch.object(archive, "read_events_by_cursors",
                     side_effect=ArchiveError("private object path /secret/transcript")):
        with pytest.raises(TranscriptError, match="archive_unavailable") as exc:
            repo.read_redacted_events("sess_t5_tr1", ["evt_1"])
    assert "/secret" not in str(exc.value)


def test_event_id_lookup_recovers_stub_using_identity_digest_without_receipt(tmp_path):
    repo, _index, _store, archive, _ = _fixture(tmp_path)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time())
    repo.archive_reader = archive
    with repo._connect() as conn:
        conn.execute("DELETE FROM archived_event_receipts WHERE event_id='evt_1'")
    events = repo.read_redacted_events("sess_t5_tr1", ["evt_1"])
    assert [event["event_id"] for event in events] == ["evt_1"]
    assert events[0]["payload"]["text"] == "private turn 1"


def test_hot_stub_fallback_still_rejects_cold_identity_mismatch(tmp_path):
    repo, _index, _store, archive, _ = _fixture(tmp_path)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time())
    repo.archive_reader = archive
    with repo._connect() as conn:
        conn.execute("DELETE FROM archived_event_receipts WHERE event_id='evt_1'")
    read = archive.read_events_by_cursors

    def changed_sequence(session_id, cursors):
        events = read(session_id, cursors)
        events[cursors[0]]["sequence"] = 99
        return events

    with patch.object(archive, "read_events_by_cursors", side_effect=changed_sequence):
        for lookup in (
                lambda: repo.read_redacted_events("sess_t5_tr1", ["evt_1"]),
                lambda: repo.read_redacted("sess_t5_tr1", limit=1)):
            with pytest.raises(TranscriptError, match="archive_unavailable"):
                lookup()


@pytest.mark.parametrize("change", [
    {"event_id": "evt_wrong"}, {"session_id": "sess_other"},
    {"sequence": 99}, {"kind": "assistant_message"},
    {"payload": {"text": "wrong private body"}},
])
def test_event_id_lookup_rejects_mismatched_cold_identity(tmp_path, change):
    repo, _index, _store, archive, _ = _fixture(tmp_path)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time())
    repo.archive_reader = archive
    read = archive.read_events_by_cursors
    def mismatched(session_id, cursors):
        events = read(session_id, cursors)
        events[cursors[0]].update(change)
        return events
    with patch.object(archive, "read_events_by_cursors", side_effect=mismatched):
        with pytest.raises(TranscriptError, match="archive_unavailable") as exc:
            repo.read_redacted_events("sess_t5_tr1", ["evt_1"])
    assert "wrong private body" not in str(exc.value)


def test_event_id_lookup_survives_retention_and_restore(tmp_path):
    repo, _index, _store, archive, _ = _fixture(tmp_path)
    original = repo.read_redacted_events("sess_t5_tr1", ["evt_1", "evt_3"])
    exported = repo.export_redacted_page("sess_t5_tr1", after_cursor=0)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time(), page_size=2)
    _prune(repo)
    repo.archive_reader = archive
    assert repo.read_redacted_events("sess_t5_tr1", ["evt_3", "evt_1", "evt_1"]) == original
    repo.restore_archived_events(exported)
    assert repo.read_redacted_events("sess_t5_tr1", ["evt_1", "evt_3"]) == original


def test_missing_archive_version_does_not_adopt_existing_tables(tmp_path):
    repo, _index, _store, _archive, _ = _fixture(tmp_path)
    with repo._connect() as conn:
        conn.execute("DELETE FROM meta WHERE key='archive_receipts_schema'")
        before = conn.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall()
    with pytest.raises(ValueError, match="archive_receipts_schema"):
        repo.init()
    with repo._connect() as conn:
        assert conn.execute("SELECT 1 FROM meta WHERE key='archive_receipts_schema'").fetchone() is None
        assert conn.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall() == before


@pytest.mark.parametrize("version", ["1", "2"])
def test_legacy_archive_receipts_migrate_atomically_when_hot_identity_exists(tmp_path, version):
    repo, _index, _store, archive, _ = _fixture(tmp_path)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time())
    with repo._connect() as conn:
        conn.execute("DROP INDEX idx_archived_kind")
        conn.execute("ALTER TABLE archived_event_receipts DROP COLUMN kind")
        conn.execute("UPDATE meta SET value=? WHERE key='archive_receipts_schema'", (version,))
    repo.init()
    with repo._connect() as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='archive_receipts_schema'").fetchone()[0] == "3"
        kinds = conn.execute("SELECT DISTINCT a.kind FROM archived_event_receipts a").fetchall()
    assert {row[0] for row in kinds} == {"user_message"}


def test_legacy_archive_migration_rejects_orphan_receipts_atomically(tmp_path):
    repo, _index, _store, archive, _ = _fixture(tmp_path)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time())
    _prune(repo)
    with repo._connect() as conn:
        conn.execute("DROP INDEX idx_archived_kind")
        conn.execute("ALTER TABLE archived_event_receipts DROP COLUMN kind")
        conn.execute("UPDATE meta SET value='2' WHERE key='archive_receipts_schema'")
        before = conn.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall()
    with pytest.raises(ValueError, match="archive_receipts_schema"):
        repo.init()
    with repo._connect() as conn:
        assert conn.execute("SELECT value FROM meta WHERE key='archive_receipts_schema'").fetchone()[0] == "2"
        assert conn.execute("PRAGMA table_info(archived_event_receipts)").fetchall()[-1][1] == "identity_sha256"
        assert conn.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall() == before


def test_missing_reader_fails_closed_after_compaction(tmp_path):
    repo, _, _, archive, _ = _fixture(tmp_path)
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time())
    with pytest.raises(TranscriptError, match="archive_unavailable"):
        repo.read_redacted("sess_t5_tr1", tail=True)


def test_filtered_cold_pages_and_first_goal_survive_full_retention(tmp_path):
    repo = TranscriptRepository(tmp_path / "transcript.db")
    repo.init()
    for seq in range(1, 80):
        value = _event(seq=seq, kind="source_record" if seq % 10 else "user_message",
                       text=f"body {seq}")
        assert repo.ingest(value).status == "accepted"
    index = TranscriptArchiveIndex(tmp_path / "index.db")
    index.init()
    archive = TranscriptArchive(index, MemoryStore(), b"a" * 32, "key-1")
    archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time(), page_size=4)
    _prune(repo)
    repo.archive_reader = archive
    assert [r["sequence"] for r in repo.read_redacted(
        "sess_t5_tr1", limit=3, include_source=False)] == [10, 20, 30]
    events, truncated = repo.read_handoff_events("sess_t5_tr1", limit=3)
    assert truncated
    assert any(r["sequence"] == 10 and r["payload"]["text"] == "body 10" for r in events)


def test_failed_second_page_keeps_retention_gate_closed(tmp_path):
    repo, _, store, archive, _ = _fixture(tmp_path)
    put = store.put
    def fail_second(path, data):
        if len(store.objects) == 1:
            raise ArchiveError("archive_transport_failed")
        put(path, data)
    with patch.object(store, "put", side_effect=fail_second):
        with pytest.raises(ArchiveError, match="archive_transport_failed"):
            archive.archive_session(repo, "sess_t5_tr1", cutoff=time.time(), page_size=2)
    assert _prune(repo).get("redacted_events", 0) == 0
    repo.archive_reader = archive
    assert [r["payload"]["text"] for r in repo.read_redacted("sess_t5_tr1")] == [
        f"private turn {i}" for i in range(1, 6)]
