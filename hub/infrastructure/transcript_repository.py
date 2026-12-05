"""Independent hub TranscriptRepository (Task 5).

Owns the Hub's bounded redacted event stream plus the encrypted restricted
raw stream, with metadata/raw retention, quota rotation, and an audit index
for restricted reads and control receipts.  It is an additive durable store
in its own SQLite database - never the legacy ``events.jsonl``, the task
SQLite, or the observation JSONL.

Design rules enforced here (from the Task 5 brief and tests):

- ``ingest(event) -> IngestResult`` with ``accepted`` / ``duplicate`` /
  ``rejected`` / ``gap`` states;
- a malformed record is rejected per-event with a bounded code and never
  poisons later records;
- raw data requires the restricted AEAD key (fail closed: a repo without a
  key can never read raw; a wrong key cannot decrypt).  Key material is
  normalised/validated at construction: anything that is NOT exactly
  32 bytes of ``bytes`` (non-bytes, wrong length, huge/odd values) is
  treated as unavailable, so ``AeadBox``/ingest can never raise
  ``TypeError``/``ValueError``/``OverflowError`` from key material and raw
  reads never downgrade to plaintext;
- the default Hub raw budget is 320 MiB and raw retention defaults to 14
  days; the raw quota is accounted PER SESSION when multiple sessions share
  one repository (constructor overrides are honoured);
- a sequence gap for a session still stores redacted (+raw) rows but
  returns ``gap``;
- raw-quota overflow keeps the redacted row durable (it is the transcript
  the runner acks) and only skips the raw cipher, reporting
  ``raw_quota_exceeded`` so a full raw budget can never wedge the ack cursor;
- a raw-storage write failure is isolated: the redacted stream stays
  durably available and legacy stores keep working;
- a payload-less ``user_message`` / ``assistant_message`` collector stub is
  stored with an explicit empty payload default ONLY when the shared
  validator's bounded reason is exactly ``missing_payload_text``; every
  other schema-invalid record is rejected with the shared validator
  authoritative - no other event kind or rejection reason is broadened;
- retention purges only eligible RAW rows (never redacted rows) and audits
  the purge WITHOUT deleted content;
- restricted raw reads are audited without logging the content;
- repository errors carry bounded codes and never encode paths or exception
  text.
"""

from __future__ import annotations

from hub.domain.session_ports import TranscriptError, IngestResult  # compatibility exports
from fleet_core.session.transcript_archive_repository import TranscriptArchiveRepository

import json
import os
import sqlite3
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from session_schema import (
    _TEXT_PAYLOAD_KINDS,
    is_valid_session_id,
    try_validate_event,
)
from hub.infrastructure.sqlite import connect as sqlite_connect
from fleet_core.session.crypto import AeadBox
from fleet_core.session.redact import Redactor, redact_event_secrets

SCHEMA_VERSION = 2

DEFAULT_MAX_RAW_BYTES = 320 * 1024 * 1024  # 320 MiB default Hub raw budget (raised 2026-12-02: 4 giant sessions hit 256MiB and their new events were rejected, wedging the ack cursor; raw retention is 14d so the cap only needs headroom, not unbounded growth)
DEFAULT_RAW_RETENTION_DAYS = 14
DEFAULT_RAW_PURGE_BATCH_SIZE = 500
MAX_RAW_PURGE_BATCH_SIZE = 1000

# AEAD key contract (aligned with fleet_core.session.crypto.KEY_LENGTH).
_AEAD_KEY_LENGTH = 32

# Bounded audit actions (never raw content).
_AUDIT_RAW_READ = "raw_read"
_AUDIT_RAW_PURGE = "raw_purge"

_RAW_AD_PREFIX = b"fleet-transcript-raw-v1"


def _now_iso() -> str:
    return (datetime.now(timezone.utc)
            .isoformat().replace("+00:00", "Z"))


def _retention_iso(days: int) -> str:
    cutoff = datetime.now(timezone.utc) + timedelta(days=int(days))
    return cutoff.isoformat().replace("+00:00", "Z")


class TranscriptRepository(TranscriptArchiveRepository):
    """Bounded redacted stream + encrypted raw stream in one SQLite DB.

    Constructor-injected ``db_path`` and explicit ``key`` keep the
    persistence layer free of module-level path lookups and credentials.
    """

    _error_type = TranscriptError

    def __init__(
        self,
        db_path: Path,
        *,
        key: bytes | None = None,
        max_raw_bytes: int = DEFAULT_MAX_RAW_BYTES,
        raw_retention_days: int = DEFAULT_RAW_RETENTION_DAYS,
    ):
        self.db_path = Path(db_path)
        # Fail closed at construction: only exact 32-byte byte-string keys are
        # encryption-capable.  Anything else (non-bytes, wrong-length, huge or
        # otherwise hostile) is treated as "no key" so AeadBox/ingest/read can
        # never raise TypeError/ValueError/OverflowError from key material and
        # raw reads can never downgrade to plaintext.
        self._key: bytes | None = (
            key if isinstance(key, bytes) and len(key) == _AEAD_KEY_LENGTH
            else None
        )
        self._max_raw_bytes = int(max_raw_bytes)
        self._raw_retention_days = int(raw_retention_days)
        self.archive_reader = None

    # -- connection / schema ------------------------------------------------------

    def _connect(self):
        # 共享 helper：Row/WAL/foreign_keys/autocommit，timeout=10；
        # 失败时总会关闭半初始化连接（fail closed），WAL 协商遇锁重试。
        return sqlite_connect(self.db_path, timeout=10)

    def init(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS redacted_events (
                    session_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    stream_id TEXT,
                    machine_id TEXT,
                    sequence INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    capture_quality TEXT NOT NULL,
                    emitted_at TEXT NOT NULL,
                    redacted_json TEXT NOT NULL,
                    PRIMARY KEY (session_id, event_id)
                );
                CREATE TABLE IF NOT EXISTS raw_events (
                    session_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    capture_quality TEXT NOT NULL,
                    redaction_state TEXT,
                    nonce_ciphertext BLOB NOT NULL,
                    retention_until TEXT NOT NULL,
                    PRIMARY KEY (session_id, event_id)
                );
                CREATE TABLE IF NOT EXISTS audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target TEXT,
                    detail TEXT
                );
                CREATE TABLE IF NOT EXISTS policy_signals (
                    session_id TEXT NOT NULL,
                    emitted_at TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    reason TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_redacted_session
                    ON redacted_events(session_id, sequence);
                CREATE INDEX IF NOT EXISTS idx_redacted_session_kind
                    ON redacted_events(session_id, kind, sequence);
                CREATE INDEX IF NOT EXISTS idx_raw_retention
                    ON raw_events(retention_until);
                CREATE INDEX IF NOT EXISTS idx_policy_session
                    ON policy_signals(session_id);
                CREATE INDEX IF NOT EXISTS idx_policy_session_time
                    ON policy_signals(session_id, emitted_at);
                CREATE INDEX IF NOT EXISTS idx_redacted_session_emitted
                    ON redacted_events(session_id, emitted_at);
                CREATE INDEX IF NOT EXISTS idx_transcript_audit_ts
                    ON audit(ts);
                CREATE INDEX IF NOT EXISTS idx_policy_emitted
                    ON policy_signals(emitted_at);
                """
            )
            # Enforce the stream ordering identity when legacy data is clean.
            # If an old database already contains conflicts, keep it writable
            # and let the application conflict check return a bounded error.
            duplicate = conn.execute(
                "SELECT 1 FROM redacted_events GROUP BY machine_id, session_id, COALESCE(stream_id,''), sequence "
                "HAVING COUNT(*) > 1 LIMIT 1").fetchone()
            if duplicate is None:
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_redacted_stream_sequence "
                    "ON redacted_events(machine_id, session_id, COALESCE(stream_id,''), sequence)")
            self._init_raw_bytes_counter(conn)
            self._init_event_order(conn)
            self._init_delivery_receipts(conn)
            self._init_archive_receipts(conn)
        finally:
            conn.close()

    @staticmethod
    def _init_delivery_receipts(conn) -> None:
        """Atomic additive receipt migration; public event cursors are unchanged."""
        conn.execute('BEGIN IMMEDIATE')
        try:
            version = conn.execute("SELECT value FROM meta WHERE key='delivery_receipts_schema'").fetchone()
            if version is not None and version[0] != '1':
                raise ValueError('delivery_receipts_schema')
            exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name='delivery_receipts'").fetchone()
            if (version is None) != (exists is None):
                raise ValueError('delivery_receipts_schema')
            conn.execute('CREATE TABLE IF NOT EXISTS delivery_receipts ('
                         'session_id TEXT NOT NULL, machine_id TEXT NOT NULL, stream_id TEXT NOT NULL, '
                         'sequence INTEGER NOT NULL, event_id TEXT NOT NULL, '
                         'PRIMARY KEY(session_id,sequence,machine_id,stream_id), FOREIGN KEY(session_id,event_id) '
                         'REFERENCES redacted_events(session_id,event_id) ON DELETE CASCADE) WITHOUT ROWID')
            schema = conn.execute('PRAGMA table_info(delivery_receipts)').fetchall()
            foreign_keys = conn.execute('PRAGMA foreign_key_list(delivery_receipts)').fetchall()
            if ([r[1] for r in schema] != ['session_id', 'machine_id', 'stream_id', 'sequence', 'event_id']
                    or [r[2].upper() for r in schema] != ['TEXT', 'TEXT', 'TEXT', 'INTEGER', 'TEXT']
                    or [r[3] for r in schema] != [1, 1, 1, 1, 1]
                    or [r[5] for r in schema] != [1, 3, 4, 2, 0]
                    or len(foreign_keys) != 2
                    or {tuple(r) for r in foreign_keys} != {
                        (0, 0, 'redacted_events', 'session_id', 'session_id', 'NO ACTION', 'CASCADE', 'NONE'),
                        (0, 1, 'redacted_events', 'event_id', 'event_id', 'NO ACTION', 'CASCADE', 'NONE')}):
                raise ValueError('delivery_receipts_schema')
            if version is None:
                conn.execute("INSERT INTO meta(key,value) VALUES('delivery_receipts_schema','1')")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise






    @staticmethod
    def _init_event_order(conn) -> None:
        """Assign durable ingestion positions, including pre-migration events.

        Keep the payload schema intact. The insert trigger also covers writers
        from the previous release during rollback; AUTOINCREMENT never reuses a
        consumed cursor after retention or VACUUM.
        """
        conn.execute('BEGIN IMMEDIATE')
        try:
            exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='redacted_event_order'").fetchone()
            conn.execute('CREATE TABLE IF NOT EXISTS redacted_event_order ('
                         'cursor INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, event_id TEXT NOT NULL, '
                         'UNIQUE(session_id,event_id), FOREIGN KEY(session_id,event_id) '
                         'REFERENCES redacted_events(session_id,event_id) ON DELETE CASCADE)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_redacted_ingestion ON redacted_event_order(session_id,cursor)')
            if not exists:
                conn.execute('INSERT INTO redacted_event_order(session_id,event_id) '
                             'SELECT session_id,event_id FROM redacted_events ORDER BY rowid')
            conn.execute('CREATE TRIGGER IF NOT EXISTS trg_redacted_ingestion AFTER INSERT ON redacted_events BEGIN '
                         'INSERT INTO redacted_event_order(session_id,event_id) VALUES(NEW.session_id,NEW.event_id); END')
            conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version',?)", (str(SCHEMA_VERSION),))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise

    @staticmethod
    def _init_raw_bytes_counter(conn) -> None:
        """维护每会话 raw 密文字节计数，避免每个事件都 SUM 全表扫描。

        计数由 raw_events 上的触发器维护（插入/删除/改写都覆盖，包括清理
        路径）；旧库首次升级时在同一事务里用一次 SUM 回填。
        """
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS raw_bytes ("
                " session_id TEXT PRIMARY KEY,"
                " total INTEGER NOT NULL DEFAULT 0)")
            seeded = conn.execute(
                "SELECT 1 FROM meta WHERE key='raw_bytes_counter'").fetchone()
            if seeded is None:
                conn.execute("DELETE FROM raw_bytes")
                conn.execute(
                    "INSERT INTO raw_bytes (session_id, total)"
                    " SELECT session_id, SUM(length(nonce_ciphertext))"
                    " FROM raw_events GROUP BY session_id")
                conn.execute(
                    "INSERT OR REPLACE INTO meta (key, value)"
                    " VALUES ('raw_bytes_counter', '1')")
            for stmt in (
                "CREATE TRIGGER IF NOT EXISTS trg_raw_bytes_ins AFTER INSERT ON raw_events BEGIN"
                " INSERT OR IGNORE INTO raw_bytes (session_id, total) VALUES (NEW.session_id, 0);"
                " UPDATE raw_bytes SET total = total + length(NEW.nonce_ciphertext)"
                " WHERE session_id = NEW.session_id; END",
                "CREATE TRIGGER IF NOT EXISTS trg_raw_bytes_del AFTER DELETE ON raw_events BEGIN"
                " UPDATE raw_bytes SET total = total - length(OLD.nonce_ciphertext)"
                " WHERE session_id = OLD.session_id; END",
                "CREATE TRIGGER IF NOT EXISTS trg_raw_bytes_upd AFTER UPDATE ON raw_events BEGIN"
                " UPDATE raw_bytes SET total = total - length(OLD.nonce_ciphertext)"
                " WHERE session_id = OLD.session_id;"
                " INSERT OR IGNORE INTO raw_bytes (session_id, total) VALUES (NEW.session_id, 0);"
                " UPDATE raw_bytes SET total = total + length(NEW.nonce_ciphertext)"
                " WHERE session_id = NEW.session_id; END",
            ):
                conn.execute(stmt)
            conn.commit()
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise

    def schema_version(self) -> int:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT value FROM meta WHERE key='schema_version'"
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return 0
        try:
            return int(row["value"])
        except (TypeError, ValueError):
            return 0

    # -- helpers --------------------------------------------------------------------

    @staticmethod
    def _validate_session_id(session_id: Any) -> str:
        """Reject path/secret-shaped session identities at the boundary.

        Uses the shared :func:`session_schema.is_valid_session_id` rule so
        the write path and the read path can never disagree.
        """
        if not is_valid_session_id(session_id):
            raise TranscriptError("invalid_session_id")
        return session_id

    def _append_audit(self, conn, ts: str, actor: str, action: str,
                      *, target: str | None = None,
                      detail: str | None = None) -> None:
        conn.execute(
            "INSERT INTO audit (ts, actor, action, target, detail)"
            " VALUES (?,?,?,?,?)",
            (ts, actor, action, target, detail))

    # -- raw encryption helpers ------------------------------------------------------

    def _encrypt_raw(self, plain: bytes, event_id: str) -> bytes | None:
        """AEAD-encrypt raw plaintext with the repository key (fail closed)."""
        if self._key is None:
            return None
        ad = _RAW_AD_PREFIX + b":" + str(event_id).encode("ascii")
        return AeadBox(self._key).encrypt(plain, ad)

    def _decrypt_raw(self, blob: bytes, event_id: str) -> bytes:
        ad = _RAW_AD_PREFIX + b":" + str(event_id).encode("ascii")
        return AeadBox(self._key).decrypt(blob, ad)

    def _raw_store_bytes(self, conn, session_id: str | None = None) -> int:
        """Total raw bytes stored, optionally scoped to one session.

        The quota is owned per session when a repository shares one physical
        database across many sessions, so a heavy session can never exhaust
        another session's budget.
        """
        # 计数表由 init() 建立并由触发器维护：O(1) 主键查找，不再全表 SUM。
        if session_id is None:
            row = conn.execute(
                "SELECT COALESCE(SUM(total), 0) AS total FROM raw_bytes").fetchone()
        else:
            row = conn.execute(
                "SELECT total FROM raw_bytes WHERE session_id=?",
                (session_id,)).fetchone()
        total = row["total"] if row is not None and row["total"] is not None else 0
        return int(total)

    @staticmethod
    def _redaction_state(clean: dict) -> str:
        redaction = clean.get("redaction")
        if isinstance(redaction, dict):
            state = redaction.get("state")
            if state in ("none", "redacted", "partial"):
                return state
        return "none"

    def _write_raw_encrypted(self, conn, *, event_id, session_id, sequence,
                             kind, quality, redaction_state, cipher,
                             retention_until) -> None:
        """Insert ONE raw encrypted row.  Isolated so an injected failure
        never affects the already-durable redacted stream."""
        conn.execute(
            "INSERT INTO raw_events (event_id, session_id, sequence, kind,"
            " capture_quality, redaction_state, nonce_ciphertext,"
            " retention_until) VALUES (?,?,?,?,?,?,?,?)",
            (event_id, session_id, int(sequence), kind, quality,
             redaction_state, cipher, retention_until))

    def _persist_redacted(self, conn, clean: dict, redacted: dict) -> None:
        """Write the durable redacted row (the write key of the stream)."""
        conn.execute(
            "INSERT INTO redacted_events (event_id, session_id, stream_id,"
            " machine_id, sequence, kind, capture_quality, emitted_at,"
            " redacted_json) VALUES (?,?,?,?,?,?,?,?,?)",
            (clean["event_id"], clean["session_id"],
             clean.get("stream_id"), clean.get("machine_id"),
             int(clean["sequence"]), clean["kind"], clean["capture_quality"],
             clean["emitted_at"],
             json.dumps(redacted, ensure_ascii=True)))


    @classmethod
    def _archive_event_matches_identity(cls, event: dict, expected: dict,
                                        session_id: str) -> bool:
        """Validate a cold event against either its durable receipt or hot stub."""
        digest = expected.get("identity_sha256") or expected.get("_archive_digest")
        return (
            isinstance(event, dict)
            and event.get("event_id") == expected.get("event_id")
            and event.get("session_id") == session_id
            and event.get("sequence") == expected.get("sequence")
            and event.get("kind") == expected.get("kind")
            and (event.get("stream_id") or "") == (expected.get("stream_id") or "")
            and (event.get("machine_id") or "") == (expected.get("machine_id") or "")
            and isinstance(digest, str)
            and cls._archive_identity_digest(event) == digest
        )

    # -- ingest -----------------------------------------------------------------------

    def ingest(self, event) -> IngestResult:
        """Validate and durably store one session event.

        Returns an :class:`IngestResult`; never raises for per-event issues
        (malformed / duplicate / quota / gap all return a classified result).
        """
        ok, result = try_validate_event(event)
        if not ok:
            # Narrow, documented compatibility normalization: the collector
            # stub fixture for TEXT payload kinds (``user_message`` /
            # ``assistant_message``) may carry schema identity + sequence with
            # NO ``payload`` key at all.  Those stubs are stored durably with
            # an explicit empty default payload so ingest mechanics are
            # exercised end-to-end.  This applies ONLY when the shared
            # validator's bounded rejection is exactly 'missing_payload_text',
            # the event is a Mapping, the ``payload`` key is COMPLETELY
            # absent (a present-but-invalid payload - e.g. ``{}`` or
            # ``{"foo": ...}`` - stays rejected by the shared validator), and
            # the kind belongs to the text kind set.  Every other
            # schema-invalid record and every other rejection reason is still
            # rejected with the shared validator authoritative.
            if (result == "missing_payload_text"
                    and isinstance(event, Mapping)
                    and "payload" not in event
                    and event.get("kind") in _TEXT_PAYLOAD_KINDS):
                normalized = dict(event)
                normalized["payload"] = {"text": "", "is_complete": True}
                ok, new_result = try_validate_event(normalized)
                if not ok:
                    # A stable bounded code - never the raw error text.
                    return IngestResult("rejected", event_id=None,
                                        reason=new_result)
                result = new_result
            else:
                # A stable bounded code - never the raw error text.
                return IngestResult("rejected", event_id=None, reason=result)

        # 纵深防御：节点侧已做 secret 脱敏，Hub 在落库（redacted 行与加密 raw
        # 行）前再跑一遍同一套幂等 secret 规则，旧版/异常节点也不会把密钥入库。
        clean = redact_event_secrets(result)
        event_id = clean.get("event_id")
        session_id = clean["session_id"]
        sequence = int(clean["sequence"])
        kind = clean["kind"]
        quality = clean["capture_quality"]
        emitted_at = clean["emitted_at"]

        conn = self._connect()
        try:
            # Serialize duplicate/sequence/quota admission with the writes
            # that publish this event.  In particular, the per-session raw
            # byte budget must not be checked against a stale concurrent view.
            conn.execute("BEGIN IMMEDIATE")
            # Duplicate check against the redacted stream (the write key),
            # scoped per session so two sessions may share an event_id.
            existing = conn.execute(
                "SELECT sequence,redacted_json FROM redacted_events WHERE session_id=? AND event_id=?",
                (session_id, event_id),
            ).fetchone()
            if existing:
                if existing['sequence'] != sequence:
                    # Older native scanners could persist a frame and crash
                    # before the source cursor. A retry has the same stable
                    # event ID but a fresh source sequence. Record this exact
                    # delivery only; never allocate another public event.
                    redacted = clean if kind == 'source_record' else Redactor().redact_event(clean)[0]
                    previous = json.loads(existing['redacted_json'])
                    compare = lambda value: {k: v for k, v in value.items() if k not in {'sequence', 'emitted_at'}}
                    if compare(previous) != compare(redacted):
                        return IngestResult('rejected', event_id=event_id, reason='event_id_conflict', raw_written=False)
                    identity = (session_id, sequence, clean.get('machine_id') or '', clean.get('stream_id') or '')
                    conflict = conn.execute('SELECT event_id FROM redacted_events WHERE session_id=? AND sequence=? '
                                            "AND COALESCE(machine_id,'')=? AND COALESCE(stream_id,'')=? "
                                            'UNION ALL SELECT event_id FROM delivery_receipts WHERE session_id=? AND sequence=? '
                                            'AND machine_id=? AND stream_id=?', identity + identity).fetchall()
                    if any(r[0] != event_id for r in conflict):
                        return IngestResult('rejected', event_id=event_id, reason='sequence_conflict', raw_written=False)
                    conn.execute('INSERT OR IGNORE INTO delivery_receipts VALUES(?,?,?,?,?)',
                                 (session_id, clean.get('machine_id') or '', clean.get('stream_id') or '', sequence, event_id))
                    conn.commit()
                    return IngestResult('duplicate', event_id=event_id, reason=None, raw_written=False)
                conn.rollback()
                return IngestResult("duplicate", event_id=event_id,
                                    reason=None, raw_written=False)

            archived = conn.execute("SELECT identity_sha256 FROM archived_event_receipts "
                                    "WHERE session_id=? AND event_id=?", (session_id, event_id)).fetchone()
            if archived is not None:
                redacted = clean if kind == "source_record" else Redactor().redact_event(clean)[0]
                if archived["identity_sha256"] != self._archive_identity_digest(redacted):
                    return IngestResult("rejected", event_id=event_id, reason="event_id_conflict")
                machine_id, stream_id = clean.get("machine_id") or "", clean.get("stream_id") or ""
                conflict = conn.execute("SELECT event_id FROM archived_delivery_receipts WHERE session_id=? "
                    "AND machine_id=? AND stream_id=? AND sequence=?",
                    (session_id, machine_id, stream_id, sequence)).fetchone()
                if conflict is not None and conflict[0] != event_id:
                    return IngestResult("rejected", event_id=event_id, reason="sequence_conflict")
                conn.execute("INSERT OR IGNORE INTO archived_delivery_receipts VALUES(?,?,?,?,?)",
                             (session_id, machine_id, stream_id, sequence, event_id))
                conn.commit()
                return IngestResult("duplicate", event_id=event_id)

            receipt = conn.execute('SELECT 1 FROM delivery_receipts WHERE session_id=? AND sequence=? AND machine_id=? AND stream_id=? '
                                   'UNION ALL SELECT 1 FROM archived_delivery_receipts WHERE session_id=? AND sequence=? AND machine_id=? AND stream_id=?',
                                   (session_id, sequence, clean.get('machine_id') or '', clean.get('stream_id') or '',
                                    session_id, sequence, clean.get('machine_id') or '', clean.get('stream_id') or '')).fetchone()
            if receipt:
                return IngestResult('rejected', event_id=event_id, reason='sequence_conflict', raw_written=False)

            # Sequence-gap check against max already-stored sequence.
            row = conn.execute(
                "SELECT MAX(max_seq) AS max_seq FROM ("
                "SELECT COALESCE(MAX(sequence),0) AS max_seq FROM redacted_events WHERE session_id=? "
                "UNION ALL SELECT COALESCE(MAX(sequence),0) FROM delivery_receipts WHERE session_id=? "
                "UNION ALL SELECT COALESCE(MAX(sequence),0) FROM archived_delivery_receipts WHERE session_id=?)",
                (session_id, session_id, session_id)
            ).fetchone()
            max_seq = int(row["max_seq"]) if row is not None and row["max_seq"] is not None else 0
            is_gap = sequence > max_seq + 1

            # Redact the clean event deterministically.
            # source_record is the complete operator archive (secret patterns
            # already replaced above); normalized message/tool previews keep
            # their existing redaction metadata.
            redacted = clean if clean["kind"] == "source_record" else Redactor().redact_event(clean)[0]

            sequence_row = conn.execute(
                "SELECT session_id, event_id, kind, redacted_json FROM redacted_events "
                "WHERE machine_id=? AND session_id=? AND COALESCE(stream_id,'')=COALESCE(?, '') AND sequence=? "
                "LIMIT 1", (clean.get("machine_id"), session_id, clean.get("stream_id"), sequence)).fetchone()
            if sequence_row is not None and (
                    sequence_row["session_id"] != session_id
                    or sequence_row["event_id"] != event_id):
                incoming_compare = dict(redacted)
                existing_compare = dict(json.loads(sequence_row["redacted_json"]))
                incoming_compare.pop("event_id", None)
                existing_compare.pop("event_id", None)
                incoming_json = json.dumps(incoming_compare, ensure_ascii=True,
                                            sort_keys=True, separators=(",", ":"))
                existing_json = json.dumps(existing_compare, ensure_ascii=True,
                                           sort_keys=True, separators=(",", ":"))
                if (sequence_row["session_id"] == session_id
                        and incoming_json == existing_json
                        and sequence_row["kind"] == kind):
                    return IngestResult("duplicate", event_id=event_id,
                                        reason=None, raw_written=False)
                return IngestResult("rejected", event_id=event_id,
                                    reason="sequence_conflict", raw_written=False)

            # Raw quota: the cap is on total raw bytes stored PER SESSION when
            # many sessions share this repository.  Compute what adding this
            # raw row would cost against that session's budget.  Over budget
            # only the raw extra is skipped: the redacted row is the durable
            # transcript the runner acks, so refusing it would stall the
            # session's contiguous sequence forever.
            cipher = None
            if self._key is not None:
                try:
                    raw_plain = json.dumps(clean, ensure_ascii=True,
                                           separators=(",", ":")).encode("utf-8")
                    cipher = self._encrypt_raw(raw_plain, event_id)
                    projected = (self._raw_store_bytes(conn, session_id)
                                 + (len(cipher) if cipher is not None else 0))
                except Exception:
                    # Raw encryption / accounting failed (defensive: key shape
                    # is already validated at construction, so this is not an
                    # expected path).  Fail closed: the redacted row stays
                    # durably written, raw is bounded unavailable with
                    # ``raw_write_failed``, and no exception ever escapes.
                    cipher = None
                if cipher is None:
                    # Encryption failed (raised or unavailable).  Keep the
                    # redacted stream durable, bounded raw unavailable, never
                    # plaintext.
                    status = "gap" if is_gap else "accepted"
                    try:
                        self._persist_redacted(conn, clean, redacted)
                    except sqlite3.IntegrityError:
                        return IngestResult("rejected", event_id=event_id,
                                            reason="sequence_conflict", raw_written=False)
                    conn.commit()
                    return IngestResult(status, event_id=event_id,
                                        reason="raw_write_failed",
                                        raw_written=False)
                if projected > self._max_raw_bytes:
                    # Skip only the raw cipher; keep the redacted stream
                    # durable and acknowledged with an explicit reason.
                    status = "gap" if is_gap else "accepted"
                    try:
                        self._persist_redacted(conn, clean, redacted)
                    except sqlite3.IntegrityError:
                        return IngestResult("rejected", event_id=event_id,
                                            reason="sequence_conflict", raw_written=False)
                    conn.commit()
                    return IngestResult(status, event_id=event_id,
                                        reason="raw_quota_exceeded",
                                        raw_written=False)

            # Persist the redacted row first (durable even if raw fails).
            try:
                self._persist_redacted(conn, clean, redacted)
            except sqlite3.IntegrityError:
                return IngestResult("rejected", event_id=event_id,
                                    reason="sequence_conflict", raw_written=False)

            raw_written = False
            reason = None
            if cipher is not None:
                try:
                    self._write_raw_encrypted(
                        conn, event_id=event_id, session_id=session_id,
                        sequence=sequence, kind=kind, quality=quality,
                        cipher=cipher,
                        redaction_state=self._redaction_state(clean),
                        retention_until=_retention_iso(self._raw_retention_days))
                    raw_written = True
                except Exception:
                    # Failure isolation: the raw row write failed, but the
                    # redacted stream stays durable.
                    reason = "raw_write_failed"
                    raw_written = False

            status = "gap" if is_gap else "accepted"
            conn.commit()
            return IngestResult(status, event_id=event_id,
                                reason=reason, raw_written=raw_written)
        finally:
            if conn.in_transaction:
                conn.rollback()
            conn.close()

    # -- redacted read ----------------------------------------------------------------

    def read_redacted_events(self, session_id: str, event_ids: list[str]) -> list[dict]:
        """Read a bounded accepted batch for derived projections; never raw data."""
        self._validate_session_id(session_id)
        if not isinstance(event_ids, list) or len(event_ids) > 100:
            raise TranscriptError("invalid_batch")
        if any(not isinstance(value, str) or not value or len(value) > 256 for value in event_ids):
            raise TranscriptError("invalid_event_id")
        ids = tuple(dict.fromkeys(event_ids))
        if not ids:
            return []
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT o.cursor,e.event_id,e.session_id,e.stream_id,e.machine_id,e.sequence,e.kind,"
                "e.capture_quality,e.emitted_at,e.redacted_json FROM redacted_events e"
                " JOIN redacted_event_order o USING(session_id,event_id)"
                " WHERE e.session_id=? AND e.event_id IN (" + ",".join("?" for _ in ids)
                + ") ORDER BY o.cursor ASC LIMIT 100", (session_id, *ids)).fetchall()
            archive_rows = conn.execute(
                "SELECT cursor,event_id,session_id,stream_id,machine_id,sequence,kind,identity_sha256 "
                "FROM archived_event_receipts WHERE session_id=? AND event_id IN (" +
                ",".join("?" for _ in ids) + ") ORDER BY cursor ASC LIMIT 100",
                (session_id, *ids)).fetchall()
            result_by_cursor = {}
            cold_by_cursor = {}
            for row in rows:
                parsed = json.loads(row["redacted_json"])
                item = {key: row[key] for key in row.keys() if key != "redacted_json"}
                item["payload"] = parsed.get("payload") if isinstance(parsed, dict) else None
                if isinstance(parsed, dict) and "_archive_stub_v1" in parsed:
                    item["_archive_digest"] = parsed["_archive_stub_v1"].get("identity_sha256")
                    cold_by_cursor[int(row["cursor"])] = item
                else:
                    result_by_cursor[int(row["cursor"])] = item
            for receipt in archive_rows:
                cursor = int(receipt["cursor"])
                # A verified restored event is self-contained in the hot
                # projection; avoid an unnecessary remote read on this path.
                if cursor in result_by_cursor:
                    continue
                # The compact hot row and durable receipt describe the same
                # identity. A mismatch is corruption, never a reason to return
                # a partial event or silently prefer one copy.
                hot = cold_by_cursor.get(cursor)
                if hot is not None and any(hot.get(name) != receipt[name] for name in (
                        "event_id", "session_id", "sequence", "kind")):
                    raise TranscriptError("archive_unavailable")
                if hot is not None and ((hot.get("stream_id") or "") != receipt["stream_id"]
                                        or (hot.get("machine_id") or "") != receipt["machine_id"]):
                    raise TranscriptError("archive_unavailable")
                cold_by_cursor[cursor] = dict(receipt)
            if cold_by_cursor:
                read_by_cursors = getattr(self.archive_reader, "read_events_by_cursors", None)
                if not callable(read_by_cursors):
                    raise TranscriptError("archive_unavailable")
                try:
                    archived = read_by_cursors(session_id, list(cold_by_cursor))
                except TranscriptError:
                    raise
                except Exception as exc:
                    raise TranscriptError("archive_unavailable") from exc
                if not isinstance(archived, dict):
                    raise TranscriptError("archive_unavailable")
                for cursor, receipt in cold_by_cursor.items():
                    event = archived.get(cursor)
                    if not self._archive_event_matches_identity(event, receipt, session_id):
                        raise TranscriptError("archive_unavailable")
                    result_by_cursor[cursor] = {
                        name: event.get(name) for name in (
                            "event_id", "session_id", "stream_id", "machine_id", "sequence",
                            "kind", "capture_quality", "emitted_at", "payload")}
                    result_by_cursor[cursor]["cursor"] = cursor
            return [result_by_cursor[cursor] for cursor in sorted(result_by_cursor)]
        except TranscriptError:
            raise
        except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
            raise TranscriptError("transcript_unavailable") from exc
        finally:
            conn.close()

    def event_cursor_before_sequence(self, session_id: str, sequence: int) -> int:
        """Resolve a source-sequence deep link once, then continue by ingestion."""
        from contextlib import closing
        self._validate_session_id(session_id)
        with closing(self._connect()) as conn:
            row = conn.execute('SELECT MIN(cursor) FROM ('
                               'SELECT o.cursor FROM redacted_event_order o '
                               'JOIN redacted_events e USING(session_id,event_id) '
                               'WHERE o.session_id=? AND e.sequence=? '
                               'UNION ALL SELECT cursor FROM archived_event_receipts '
                               'WHERE session_id=? AND sequence=?)',
                               (session_id, sequence, session_id, sequence)).fetchone()
            if row[0] is None:
                row = conn.execute('SELECT MIN(cursor) FROM ('
                                   'SELECT o.cursor FROM redacted_event_order o '
                                   'JOIN redacted_events e USING(session_id,event_id) '
                                   'WHERE o.session_id=? AND e.sequence>? '
                                   'UNION ALL SELECT cursor FROM archived_event_receipts '
                                   'WHERE session_id=? AND sequence>?)',
                                   (session_id, sequence, session_id, sequence)).fetchone()
            if row[0] is not None:
                return int(row[0]) - 1
            return int(conn.execute('SELECT COALESCE(MAX(cursor),0) FROM ('
                                    'SELECT cursor FROM redacted_event_order WHERE session_id=? '
                                    'UNION ALL SELECT cursor FROM archived_event_receipts WHERE session_id=?)',
                                    (session_id, session_id)).fetchone()[0])

    def read_redacted(self, session_id: str, *, limit: int = 100, after_cursor: int = 0,
                      before_cursor: int | None = None, tail: bool = False,
                      include_source: bool = True) -> list[dict]:
        """Select bounded hot/cold identities first; fetch each needed object once."""
        self._validate_session_id(session_id)
        try:
            bounded = max(1, min(int(limit), 1001))
        except (TypeError, ValueError):
            bounded = 100
        if (type(after_cursor) is not int or not 0 <= after_cursor <= (1 << 63) - 1
                or (before_cursor is not None and
                    (type(before_cursor) is not int or not 0 <= before_cursor <= (1 << 63) - 1))
                or (before_cursor is not None and (tail or after_cursor != 0))
                or (tail and after_cursor != 0)):
            raise TranscriptError("invalid_cursor")
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            high_water = int(conn.execute("SELECT COALESCE((SELECT seq FROM sqlite_sequence "
                                         "WHERE name='redacted_event_order'),0)").fetchone()[0])
            if after_cursor > high_water or (before_cursor is not None and before_cursor > high_water):
                raise TranscriptError("invalid_cursor")
            backward = tail or before_cursor is not None
            order = "DESC" if backward else "ASC"
            position = before_cursor if before_cursor is not None else after_cursor
            comparison = "<" if backward else ">"
            position_sql = "" if tail else f"AND o.cursor{comparison}? "
            params = [session_id] + ([] if tail else [position]) + [bounded]
            rows = conn.execute(
                "SELECT o.cursor,e.event_id,e.session_id,e.stream_id,e.machine_id,e.sequence,"
                "e.kind,e.capture_quality,e.emitted_at,e.redacted_json "
                "FROM redacted_event_order o JOIN redacted_events e USING(session_id,event_id) "
                "WHERE o.session_id=? " + position_sql
                + ("AND e.kind<>'source_record' " if not include_source else "")
                + "ORDER BY o.cursor " + order + " LIMIT ?", params).fetchall()
            refs = conn.execute(
                "SELECT o.* FROM archived_event_receipts o WHERE o.session_id=? " + position_sql
                + ("AND o.kind<>'source_record' " if not include_source else "")
                + "ORDER BY o.cursor " + order + " LIMIT ?", params).fetchall()
            # Both inputs contain at most one requested page. Restored/hot
            # copies win; the original cursor is the sole merge identity.
            hot = {int(row["cursor"]): row for row in rows}
            receipts = {int(row["cursor"]): row for row in refs}
            cursors = sorted(hot.keys() | receipts.keys(), reverse=backward)[:bounded]
            cursors.sort()
            conn.commit()
        except sqlite3.Error as exc:
            raise TranscriptError("transcript_unavailable") from exc
        finally:
            if conn.in_transaction:
                conn.rollback()
            conn.close()
        output, cold, hot_stubs = {}, [], {}
        for cursor in cursors:
            row = hot.get(cursor)
            if row is None:
                cold.append(cursor)
                continue
            try:
                parsed = json.loads(row["redacted_json"])
            except (ValueError, TypeError, RecursionError):
                parsed = None
            if isinstance(parsed, dict) and "_archive_stub_v1" in parsed:
                cold.append(cursor)
                stub = parsed.get("_archive_stub_v1")
                hot_stubs[cursor] = stub if isinstance(stub, dict) else {}
                continue
            output[cursor] = {name: row[name] for name in row.keys() if name != "redacted_json"}
            output[cursor]["payload"] = parsed.get("payload") if isinstance(parsed, dict) else None
        if cold:
            reader = getattr(self.archive_reader, "read_events_by_cursors", None)
            if not callable(reader):
                raise TranscriptError("archive_unavailable")
            try:
                events = reader(session_id, cold)
                expected_by_cursor = {}
                for cursor in cold:
                    row = hot.get(cursor)
                    receipt = receipts.get(cursor)
                    if row is None:
                        if receipt is None:
                            raise TranscriptError("archive_unavailable")
                        expected = dict(receipt)
                    else:
                        stub = hot_stubs.get(cursor)
                        if not isinstance(stub, dict):
                            raise TranscriptError("archive_unavailable")
                        digest = stub.get("identity_sha256")
                        expected = {
                            "event_id": row["event_id"], "session_id": session_id,
                            "stream_id": row["stream_id"] or "",
                            "machine_id": row["machine_id"] or "",
                            "sequence": row["sequence"], "kind": row["kind"],
                            "_archive_digest": digest,
                        }
                        if receipt is not None:
                            receipt = dict(receipt)
                            if (any(expected.get(name) != receipt.get(name) for name in (
                                    "event_id", "session_id", "stream_id", "machine_id", "sequence", "kind"))
                                    or receipt.get("identity_sha256") != digest):
                                raise TranscriptError("archive_unavailable")
                            expected = receipt
                    expected_by_cursor[cursor] = expected
                for cursor in cold:
                    event = events.get(cursor)
                    if not self._archive_event_matches_identity(
                            event, expected_by_cursor[cursor], session_id):
                        raise TranscriptError("archive_unavailable")
                    output[cursor] = {name: event.get(name) for name in (
                        "event_id", "session_id", "stream_id", "machine_id", "sequence", "kind",
                        "capture_quality", "emitted_at", "payload")}
                    output[cursor]["cursor"] = cursor
            except TranscriptError:
                raise
            except Exception as exc:
                raise TranscriptError("archive_unavailable") from exc
        return [output[cursor] for cursor in cursors]





    def read_handoff_events(self, session_id: str, *, limit: int = 1000) -> tuple[list[dict], bool]:
        """First user goal plus a bounded latest window, from hot/cold redacted storage."""
        self._validate_session_id(session_id)
        bounded = max(2, min(int(limit), 1000))
        conn = self._connect()
        try:
            first_hot = conn.execute("SELECT o.cursor,e.sequence FROM redacted_events e "
                "JOIN redacted_event_order o USING(session_id,event_id) "
                "WHERE e.session_id=? AND e.kind='user_message' ORDER BY e.sequence,o.cursor LIMIT 1",
                (session_id,)).fetchone()
            first_cold = conn.execute("SELECT cursor,sequence FROM archived_event_receipts "
                "WHERE session_id=? AND kind='user_message' ORDER BY sequence,cursor LIMIT 1",
                (session_id,)).fetchone()
            candidates = [row for row in (first_hot, first_cold) if row is not None]
            first = min(candidates, key=lambda r: (r["sequence"], r["cursor"])) if candidates else None
        finally:
            conn.close()
        latest = self.read_redacted(session_id, limit=bounded + 1, tail=True)
        truncated = len(latest) > bounded
        latest = latest[-bounded:]
        if first is not None and all(row["cursor"] != first["cursor"] for row in latest):
            first_rows = self.read_redacted(session_id, limit=1, after_cursor=int(first["cursor"]) - 1)
            if not first_rows or first_rows[0]["cursor"] != first["cursor"]:
                raise TranscriptError("archive_unavailable")
            truncated = truncated or len(latest) == bounded
            latest = latest[-(bounded - 1):] + first_rows
        return [{name: row[name] for name in ("event_id", "sequence", "kind", "capture_quality", "payload")}
                for row in sorted(latest, key=lambda r: (r["sequence"], r["cursor"]))], truncated

    def read_handoff_signals(self, session_id: str) -> list[dict]:
        self._validate_session_id(session_id)
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT severity, reason FROM policy_signals WHERE session_id=?"
                " ORDER BY emitted_at DESC, rowid DESC LIMIT 20", (session_id,)).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def contiguous_sequence(self, session_id: str, start: int = 0) -> int:
        """Return the highest contiguous durable sequence after start."""
        self._validate_session_id(session_id)
        try:
            cursor = max(0, int(start))
        except (TypeError, ValueError):
            cursor = 0
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT sequence FROM redacted_events WHERE session_id=? AND sequence>? "
                "UNION SELECT sequence FROM delivery_receipts WHERE session_id=? AND sequence>? "
                "UNION SELECT sequence FROM archived_delivery_receipts WHERE session_id=? AND sequence>? "
                "ORDER BY sequence ASC",
                (session_id, cursor, session_id, cursor, session_id, cursor),
            )
            for row in rows:
                sequence = int(row["sequence"])
                if sequence == cursor + 1:
                    cursor = sequence
                elif sequence > cursor + 1:
                    break
        finally:
            conn.close()
        return cursor

    # -- raw read --------------------------------------------------------------------

    def read_raw(self, session_id: str, event_id: str, *,
                 actor: str | None = None) -> dict:
        """Return the decrypted raw event for ``(session_id, event_id)``.

        Fail closed: a repo without a key can never read raw (and never
        downgrades to plaintext); a wrong key fails authentication.
        """
        if self._key is None:
            raise TranscriptError("raw_key_missing")
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM raw_events WHERE session_id=? AND event_id=?",
                (session_id, event_id),
            ).fetchone()
            if row is None:
                raise TranscriptError("raw_not_found")
            blob = row["nonce_ciphertext"]
            if not isinstance(blob, (bytes, bytearray)):
                raise TranscriptError("raw_decrypt_failed")
            try:
                plain = self._decrypt_raw(bytes(blob), event_id)
            except Exception:
                raise TranscriptError("raw_decrypt_failed") from None
            try:
                payload = json.loads(plain.decode("utf-8"))
            except (ValueError, UnicodeDecodeError, TypeError):
                raise TranscriptError("raw_decrypt_failed") from None
            if not isinstance(payload, dict):
                raise TranscriptError("raw_decrypt_failed")
            self._append_audit(
                conn, _now_iso(), str(actor) or "operator", _AUDIT_RAW_READ,
                target=event_id, detail="restricted raw read")
            return payload
        finally:
            conn.close()

    # -- append / read audit -----------------------------------------------------------

    def append_audit(self, actor: str, action: str, *, target: str | None = None,
                     detail: dict | str | None = None) -> None:
        """Append a bounded audit entry for control receipts.

        ``detail`` may be a small JSON-able dict; it is serialized bounded and
        never contains paths or raw payload content.
        """
        if detail is None:
            detail_text = None
        elif isinstance(detail, dict):
            detail_text = json.dumps(detail, ensure_ascii=True)[:400]
        else:
            detail_text = str(detail)[:400]
        conn = self._connect()
        try:
            self._append_audit(
                conn, _now_iso(), str(actor), str(action)[:200],
                target=str(target)[:256] if target else None,
                detail=detail_text)
        finally:
            conn.close()

    def read_audit(self) -> list[dict]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id, ts, actor, action, target, detail"
                " FROM audit ORDER BY id ASC").fetchall()
        finally:
            conn.close()
        out: list[dict[str, Any]] = []
        for row in rows:
            entry: dict[str, Any] = {
                "id": int(row["id"]),
                "ts": row["ts"],
                "actor": row["actor"],
                "action": row["action"],
                "target": row["target"],
                "detail": row["detail"],
            }
            if row["action"] == _AUDIT_RAW_PURGE:
                try:
                    entry["removed"] = int(row["detail"])
                except (TypeError, ValueError):
                    entry["removed"] = 0
            else:
                entry["removed"] = None
            out.append(entry)
        return out

    # -- policy signals ------------------------------------------------------------

    def append_policy_signal(self, session_id: str, severity: str,
                             reason: str) -> None:
        self._validate_session_id(session_id)
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO policy_signals (session_id, emitted_at, severity,"
                " reason) VALUES (?,?,?,?)",
                (session_id, _now_iso(), str(severity)[:64], str(reason)[:200]))
        finally:
            conn.close()

    def read_policy_signals(self, session_id: str) -> list[dict]:
        self._validate_session_id(session_id)
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT session_id, emitted_at, severity, reason"
                " FROM policy_signals WHERE session_id=?"
                " ORDER BY emitted_at ASC", (session_id,)).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    # -- retention / purge --------------------------------------------------------

    @property
    def raw_retention_days(self) -> int:
        return self._raw_retention_days

    def storage_metrics(self) -> dict:
        """Bounded storage telemetry for the retention worker.

        ``free_bytes`` is the filesystem headroom of the volume holding the
        database; ``reusable_bytes`` is the SQLite freelist that future
        inserts consume before the file itself has to grow.
        """
        free_bytes = None
        try:
            stat = os.statvfs(Path(self.db_path).parent)
            free_bytes = stat.f_bavail * stat.f_frsize
        except OSError:
            pass
        reusable_bytes = None
        try:
            conn = self._connect()
            try:
                page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
                freelist = int(conn.execute(
                    "PRAGMA freelist_count").fetchone()[0])
            finally:
                conn.close()
            reusable_bytes = page_size * freelist
        except Exception:
            pass
        try:
            db_bytes = os.path.getsize(self.db_path)
        except OSError:
            db_bytes = None
        return {
            "free_bytes": free_bytes,
            "reusable_bytes": reusable_bytes,
            "db_bytes": db_bytes,
            "raw_retention_days": self._raw_retention_days,
        }

    def purge_expired_raw(
        self,
        now: str,
        *,
        limit: int = DEFAULT_RAW_PURGE_BATCH_SIZE,
    ) -> list[str]:
        """Delete raw rows past ``retention_until``; never redacted rows.

        Removes at most ``limit`` rows in one atomic batch. Returns the removed
        event ids and writes ONE aggregate audit row per batch: ``target`` is
        the ``retention_until`` range covered, ``detail`` the removed count; no
        event ids or content.
        """
        if type(limit) is not int or not 1 <= limit <= MAX_RAW_PURGE_BATCH_SIZE:
            raise TranscriptError("invalid_purge_limit")

        conn = None
        try:
            conn = self._connect()
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT session_id, event_id, retention_until FROM raw_events"
                " WHERE retention_until <= ?"
                " ORDER BY retention_until ASC, rowid ASC LIMIT ?",
                (now, limit)).fetchall()
            removed_ids = [r["event_id"] for r in rows]
            if rows:
                ts = _now_iso()
                for row in rows:
                    conn.execute(
                        "DELETE FROM raw_events WHERE session_id=? AND event_id=?"
                        " AND retention_until <= ?",
                        (row["session_id"], row["event_id"], now))
                # Rows are ordered by retention_until, so first/last bound the batch.
                self._append_audit(
                    conn, ts, "retention", _AUDIT_RAW_PURGE,
                    target=f"{rows[0]['retention_until']}..{rows[-1]['retention_until']}",
                    detail=str(len(removed_ids)))
            conn.commit()
            return removed_ids
        except Exception as exc:
            if conn is not None and conn.in_transaction:
                conn.rollback()
            raise TranscriptError("transcript_store") from exc
        finally:
            if conn is not None:
                conn.close()


__all__ = [
    "DEFAULT_MAX_RAW_BYTES",
    "DEFAULT_RAW_PURGE_BATCH_SIZE",
    "DEFAULT_RAW_RETENTION_DAYS",
    "IngestResult",
    "MAX_RAW_PURGE_BATCH_SIZE",
    "SCHEMA_VERSION",
    "TranscriptError",
    "TranscriptRepository",
]
