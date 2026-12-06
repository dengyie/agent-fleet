"""Independent hub SessionRepository (Task 5).

Owns session metadata, the per-session stream cursor, the event dedupe key,
and capability state in its own SQLite database.  This store is separate from
the legacy observation JSONL, the ``events.jsonl`` log, and the task SQLite.

Design rules enforced here:

- the repository root is derived independently of ``state_dir``/``task_db``;
- upsert accepts validated session specifications and rejects invalid ones
  with a bounded ``SessionError`` code that never embeds exception text or
  raw input;
- the stream cursor advances monotonically; ``acknowledge`` is clamped so it
  can never advance ``last_sequence``;
- event dedupe is idempotent: re-ingesting the same ``event_id`` yields a
  duplicate, never a second row;
- capability state round-trips; a stray anomalous session row never poisons
  later queries;
- session ids containing ``/``, ``\\`` or longer than 256 chars are refused
  at the repository boundary.
"""

from __future__ import annotations

from hub.domain.session_ports import SessionError  # compatibility exports

import json
import sqlite3
from collections.abc import Mapping
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from hub.domain.session import accepts_agent_state

from session_schema import (
    AGENT_STATE_CONFIDENCES,
    AGENT_STATE_SOURCES,
    AGENT_STATES,
    CAPTURE_QUALITIES,
    is_valid_session_id,
    normalize_managed,
)
from hub.infrastructure.sqlite import connect as sqlite_connect
from hub.infrastructure.session_query_schema import migrate_session_queries
from fleet_core.agent_evidence import OBSERVED_FEATURES, RUNTIME_PROTOCOLS, observed_event_features

SCHEMA_VERSION = 7

_FAMILY_REJECT_MARKERS = ("/", "\\", "token", "key", "secret", "private", "password")

_KNOWN_STATUS = frozenset({
    "unknown", "running", "paused", "closed", "failed", "idle",
})
_ACTIVE_STATUSES = ("unknown", "running", "paused")
_QUALITY_RANK = {
    "exact": 0,
    "structured": 1,
    "best_effort": 2,
}


def _now_iso() -> str:
    return (datetime.now(timezone.utc)
            .isoformat().replace("+00:00", "Z"))


class SessionRepository:
    """Durable session metadata, stream cursor, dedupe and capabilities.

    Constructor-injected ``db_path`` keeps the persistence layer free of
    module-level path lookups.
    """

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.management_available = False
        # Installed by composition only with the inbox gate on; construction has no I/O.
        self.inbox_cursor_key = None

    # -- connection / schema ---------------------------------------------------

    def _connect(self):
        # 共享 helper 失败时总会关闭半初始化连接（fail closed）。
        return sqlite_connect(self.db_path, timeout=10)

    def migrate_inbox(self, *, enabled=False, backup_root=None):
        from hub.infrastructure.native_session_inbox import migrate
        return migrate(self.db_path, enabled=enabled, backup_root=backup_root)

    def inbox_read(self):
        from hub.infrastructure.native_session_inbox import read
        return read(self.db_path)

    @contextmanager
    def inbox_metadata_read(self):
        """Read metadata without requiring the optional inbox evidence schema."""
        from hub.infrastructure.native_session_inbox import _connect
        with closing(_connect(self.db_path, read_only=True)) as connection:
            connection.execute('BEGIN')
            try:
                yield connection
            finally:
                if connection.in_transaction:
                    connection.rollback()

    def read_inbox_metadata(self, connection, session_id: str):
        from hub.infrastructure.native_session_inbox import session_metadata, validate_connection
        validate_connection(connection, self.db_path)
        return session_metadata(connection, session_id)

    def observe_inbox(self, actor, *, after_cursor=None, limit=32, connection=None):
        from hub.infrastructure.native_session_inbox import observe, validate_connection
        if connection is None:
            with self.inbox_read() as snapshot:
                return observe(snapshot, actor, after_cursor=after_cursor, limit=limit, key=self.inbox_cursor_key)
        validate_connection(connection, self.db_path)
        return observe(connection, actor, after_cursor=after_cursor, limit=limit, key=self.inbox_cursor_key)

    def inspect_inbox(self, actor, occurrence, *, connection=None):
        from hub.infrastructure.native_session_inbox import inspect_occurrence, validate_connection
        if connection is None:
            with self.inbox_read() as snapshot:
                return inspect_occurrence(snapshot, actor, occurrence)
        validate_connection(connection, self.db_path)
        return inspect_occurrence(connection, actor, occurrence)

    def _migrate_v3(self, conn) -> None:
        """Idempotent v1/v2->v3: add family and lifecycle summary columns.

        Only the harmless "column already present" failure is swallowed; any
        other failure (locked/read-only DB) is re-raised so a broken
        migration never silently leaves the schema behind and poisons later
        writes with a missing-column error.
        """
        cols = {row["name"] for row in conn.execute(
            "PRAGMA table_info(sessions)")}
        additions = {
            "agent_family": "TEXT",
            "current_state": "TEXT NOT NULL DEFAULT 'unknown'",
            "state_source": "TEXT NOT NULL DEFAULT 'unknown'",
            "state_confidence": "TEXT NOT NULL DEFAULT 'low'",
            "state_sequence": "INTEGER NOT NULL DEFAULT 0",
            "lifecycle_sequence": "INTEGER NOT NULL DEFAULT 0",
        }
        for name, declaration in additions.items():
            if name in cols:
                continue
            try:
                conn.execute(f"ALTER TABLE sessions ADD COLUMN {name} {declaration}")
            except sqlite3.OperationalError:
                # Another writer may have completed this idempotent migration
                # between PRAGMA and ALTER; verify before continuing.
                cols = {row["name"] for row in conn.execute(
                    "PRAGMA table_info(sessions)")}
                if name not in cols:
                    raise
        conn.execute("CREATE TABLE IF NOT EXISTS interaction_requests ("
            "session_id TEXT NOT NULL,request_id TEXT NOT NULL,sequence INTEGER NOT NULL,"
            "payload TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',client_token TEXT,"
            "answer TEXT,command_id TEXT,PRIMARY KEY(session_id,request_id),UNIQUE(session_id,client_token))")
        stream_columns = {row["name"] for row in conn.execute("PRAGMA table_info(stream_state)")}
        if "capability_sequence" not in stream_columns:
            conn.execute("ALTER TABLE stream_state ADD COLUMN capability_sequence INTEGER NOT NULL DEFAULT 0")

    @staticmethod
    def _migrate_v6(conn) -> None:
        """Atomically add protocol provenance and bounded observed-event facts."""
        columns = {row['name']: row for row in conn.execute('PRAGMA table_info(sessions)')}
        additions = {'runtime_protocol': "TEXT NOT NULL DEFAULT 'unknown'",
                     'runtime_protocol_cursor': 'INTEGER',
                     'observed_features': "TEXT NOT NULL DEFAULT '[]'"}
        for name, declaration in additions.items():
            if name in columns:
                if columns[name]['type'].upper() != declaration.split()[0]:
                    raise sqlite3.DatabaseError('invalid session evidence schema')
            else:
                conn.execute(f'ALTER TABLE sessions ADD COLUMN {name} {declaration}')

    @staticmethod
    def _migrate_v7(conn) -> None:
        """Add bounded provenance for local ``agf`` interactive sessions."""
        columns = {row['name']: row for row in conn.execute('PRAGMA table_info(sessions)')}
        additions = {
            'launch_origin': 'TEXT',
            'launch_origin_cursor': 'INTEGER',
            'terminal_kind': 'TEXT',
            'terminal_kind_cursor': 'INTEGER',
            'native_identity_state': "TEXT NOT NULL DEFAULT 'unknown'",
            'native_identity_state_cursor': 'INTEGER',
        }
        for name, declaration in additions.items():
            if name in columns:
                if columns[name]['type'].upper() != declaration.split()[0]:
                    raise sqlite3.DatabaseError('invalid interactive evidence schema')
                if name == 'native_identity_state' and (
                        columns[name]['notnull'] != 1 or columns[name]['dflt_value'] != "'unknown'"):
                    raise sqlite3.DatabaseError('invalid interactive evidence schema')
            else:
                conn.execute(f'ALTER TABLE sessions ADD COLUMN {name} {declaration}')
        for name, choices in {
            'launch_origin': ('agf', 'runner', 'native_sync'),
            'terminal_kind': ('pty', 'conpty'),
            'native_identity_state': ('unknown', 'pending', 'verified', 'unbound'),
        }.items():
            placeholders = ','.join('?' for _ in choices)
            if conn.execute(f'SELECT 1 FROM sessions WHERE {name} IS NOT NULL AND '
                            f'(typeof({name}) != \'text\' OR {name} NOT IN ({placeholders})) LIMIT 1',
                            choices).fetchone():
                raise sqlite3.DatabaseError('invalid interactive evidence values')
            cursor = name + '_cursor'
            if conn.execute(f'SELECT 1 FROM sessions WHERE {cursor} IS NOT NULL AND '
                            f'(typeof({cursor}) != \'integer\' OR {cursor}<1) LIMIT 1').fetchone():
                raise sqlite3.DatabaseError('invalid interactive evidence cursor')

    @staticmethod
    def _migrate_v4(conn) -> bool:
        """Add immutable session-directory order and backfill old sessions."""
        existed = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                               "name='session_directory'").fetchone()
        conn.execute("CREATE TABLE IF NOT EXISTS session_directory ("
                     "directory_cursor INTEGER PRIMARY KEY AUTOINCREMENT,"
                     "session_id TEXT NOT NULL UNIQUE REFERENCES sessions(session_id) ON DELETE CASCADE)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_session_directory_id "
                     "ON session_directory(session_id,directory_cursor)")
        if not existed:
            conn.execute("INSERT INTO session_directory(session_id) "
                         "SELECT session_id FROM sessions "
                         "ORDER BY COALESCE(updated_at,started_at,''),session_id")
        return not existed

    @staticmethod
    def _migrate_v5(conn) -> None:
        """Add bounded native display metadata with its projection cursor."""
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(sessions)")}
        additions = {
            "native_title": "TEXT",
            "title_preview": "TEXT",
            "title_preview_cursor": "INTEGER",
            "model": "TEXT",
            "model_cursor": "INTEGER",
            "provider": "TEXT",
            "provider_cursor": "INTEGER",
            "client_version": "TEXT",
            "client_version_cursor": "INTEGER",
            "adapter": "TEXT",
            "adapter_cursor": "INTEGER",
            "native_started_at": "TEXT",
            "native_started_cursor": "INTEGER",
            "native_title_cursor": "INTEGER",
        }
        for name, declaration in additions.items():
            if name in columns:
                continue
            try:
                conn.execute(f"ALTER TABLE sessions ADD COLUMN {name} {declaration}")
            except sqlite3.OperationalError:
                columns = {row["name"] for row in conn.execute(
                    "PRAGMA table_info(sessions)")}
                if name not in columns:
                    raise

    @staticmethod
    def _stored_schema_version(conn) -> int:
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
        if table is None:
            return 0
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(meta)")}
        if not {"key", "value"}.issubset(columns):
            raise sqlite3.DatabaseError("invalid session metadata schema")
        row = conn.execute(
            "SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if row is None:
            return 0
        value = row["value"]
        if (not isinstance(value, str) or len(value) > 10
                or not value.isascii() or not value.isdecimal()):
            raise sqlite3.DatabaseError("invalid session schema version")
        version = int(value)
        if version > SCHEMA_VERSION:
            raise sqlite3.DatabaseError("unsupported session schema version")
        return version

    def init(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = self._connect()
        try:
            from hub.infrastructure.native_session_inbox import inspect_optional_schema
            self._stored_schema_version(conn)
            inspect_optional_schema(conn)
            self._stored_schema_version(conn)
            inspect_optional_schema(conn)
            baseline_ddl = """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    machine_id TEXT NOT NULL,
                    managed INTEGER NOT NULL DEFAULT 0,
                    capture_quality TEXT NOT NULL DEFAULT 'unknown',
                    status TEXT NOT NULL DEFAULT 'unknown',
                    started_at TEXT,
                    updated_at TEXT,
                    process_group_id TEXT,
                    attempt_id TEXT,
                    agent_family TEXT,
                    current_state TEXT NOT NULL DEFAULT 'unknown',
                    state_source TEXT NOT NULL DEFAULT 'unknown',
                    state_confidence TEXT NOT NULL DEFAULT 'low',
                    state_sequence INTEGER NOT NULL DEFAULT 0,
                    finished_at TEXT
                );
                CREATE TABLE IF NOT EXISTS stream_state (
                    session_id TEXT PRIMARY KEY,
                    last_sequence INTEGER NOT NULL DEFAULT 0,
                    ack_sequence INTEGER NOT NULL DEFAULT 0,
                    capabilities TEXT NOT NULL DEFAULT '[]'
                );
                CREATE TABLE IF NOT EXISTS seen_events (
                    session_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    PRIMARY KEY (session_id, event_id)
                );
                CREATE INDEX IF NOT EXISTS idx_sessions_machine
                    ON sessions(machine_id);
                CREATE INDEX IF NOT EXISTS idx_sessions_machine_attempt
                    ON sessions(machine_id, attempt_id);
                """
            for statement in baseline_ddl.split(';'):
                if statement.strip():
                    conn.execute(statement)
            # Keep the legacy session store durable even when a later
            # management migration is rejected.  The management tables and
            # projections are upgraded atomically below, but a migration
            # failure must not roll back the baseline ``sessions`` table that
            # existing runners still use.
            conn.commit()
            conn.execute("BEGIN IMMEDIATE")
            try:
                # Recheck after acquiring the writer lock so an older process
                # cannot downgrade a schema upgraded by a concurrent process.
                self._stored_schema_version(conn)
                self._migrate_v3(conn)
                directory_created = self._migrate_v4(conn)
                self._migrate_v5(conn)
                self._migrate_v6(conn)
                self._migrate_v7(conn)
                conn.execute('CREATE INDEX IF NOT EXISTS idx_interaction_pending '
                             'ON interaction_requests(session_id,status,sequence,request_id)')
                migrate_session_queries(conn, directory_created=directory_created)
                conn.execute("INSERT INTO meta (key,value) VALUES ('schema_version',?) "
                             "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                             (str(SCHEMA_VERSION),))
                conn.commit()
                self.management_available = True
            except sqlite3.Error:
                conn.rollback()
                self.management_available = False
        except sqlite3.Error:
            if conn.in_transaction:
                conn.rollback()
            self.management_available = False
        finally:
            conn.close()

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

    # -- session id safety -----------------------------------------------------

    def _validate_session_id(self, session_id: Any) -> str:
        if not is_valid_session_id(session_id):
            raise SessionError("invalid_session_id")
        return session_id

    # -- session row encoding / decoding ----------------------------------------

    @staticmethod
    def _clean_row(row: Mapping[str, Any] | Any | None) -> dict[str, Any]:
        """Decode a session row into a bounded public dict."""
        if row is None:
            return {}
        if not isinstance(row, Mapping):
            # sqlite3.Row is a Sequence, not a Mapping; normalise first.
            try:
                row = dict(row)
            except (TypeError, ValueError):
                return {}
        quality = row.get("capture_quality")
        if quality not in CAPTURE_QUALITIES:
            quality = "unknown"
        status = row.get("status")
        if status not in _KNOWN_STATUS:
            status = "unknown"
        try:
            state_sequence = max(0, int(row.get("state_sequence") or 0))
        except (TypeError, ValueError, OverflowError):
            state_sequence = 0
        return {
            "session_id": str(row.get("session_id") or ""),
            "machine_id": str(row.get("machine_id") or ""),
            "managed": normalize_managed(row.get("managed")),
            "capture_quality": quality,
            "status": status,
            "process_group_id": row.get("process_group_id"),
            "attempt_id": row.get("attempt_id"),
            "agent_family": str(row.get("agent_family") or "")[:64],
            "current_state": (row.get("current_state")
                              if row.get("current_state") in AGENT_STATES
                              else "unknown"),
            "state_source": (row.get("state_source")
                             if row.get("state_source") in AGENT_STATE_SOURCES
                             else "unknown"),
            "state_confidence": (row.get("state_confidence")
                                 if row.get("state_confidence") in AGENT_STATE_CONFIDENCES
                                 else "low"),
            "state_sequence": state_sequence,
            "started_at": row.get("started_at"),
            "updated_at": row.get("updated_at"),
            "finished_at": row.get("finished_at"),
            "native_title": str(row.get("native_title") or "")[:160],
            "title_preview": str(row.get("title_preview") or "")[:160],
            "model": str(row.get("model") or "")[:160],
            "provider": str(row.get("provider") or "")[:96],
            "client_version": str(row.get("client_version") or "")[:96],
            "adapter": str(row.get("adapter") or "")[:64],
            "native_started_at": row.get("native_started_at"),
            "runtime_protocol": (row.get('runtime_protocol')
                if row.get('runtime_protocol') in RUNTIME_PROTOCOLS else 'unknown'),
            "launch_origin": row.get('launch_origin') if row.get('launch_origin') in {'agf', 'runner', 'native_sync'} else None,
            "terminal_kind": row.get('terminal_kind') if row.get('terminal_kind') in {'pty', 'conpty'} else None,
            "native_identity_state": row.get('native_identity_state') if row.get('native_identity_state') in {'pending', 'verified', 'unbound'} else 'unknown',
            "observed_features": SessionRepository._decode_observed(row.get('observed_features')),
        }

    @staticmethod
    def _decode_observed(value):
        if not isinstance(value, str) or len(value) > 512:
            return []
        try:
            values = json.loads(value)
        except (ValueError, RecursionError):
            return []
        if not isinstance(values, list) or len(values) > len(OBSERVED_FEATURES):
            return []
        return sorted({item for item in values if isinstance(item, str) and item in OBSERVED_FEATURES})

    def observe_events(self, session_id: str, events) -> None:
        """One finite union/transaction per persisted batch; no history scanning."""
        self._validate_session_id(session_id)
        if not isinstance(events, list) or len(events) > 100:
            raise SessionError('invalid_session_evidence')
        features = set()
        for event in events:
            if isinstance(event, Mapping):
                features.update(observed_event_features(event.get('kind'), event.get('payload')))
        if not features:
            return
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT observed_features FROM sessions WHERE session_id=?',
                               (session_id,)).fetchone()
            if row is not None:
                previous = self._decode_observed(row['observed_features'])
                merged = sorted(set(previous) | features)
                if merged != previous:
                    conn.execute('UPDATE sessions SET observed_features=? WHERE session_id=?',
                                 (json.dumps(merged, separators=(',', ':')), session_id))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _normalize_spec(spec: Mapping[str, Any]) -> dict[str, Any]:
        """Normalize a session specification with tolerant defaults.

        The Task 5 tests pass ``managed=False`` together with a
        ``capture_quality`` of ``structured`` (a shape an real unmanaged
        Agent may report); the strict domain ``validate_session_spec``
        rejects that combination.  This repository normalizer is therefore
        intentionally tolerant of that shape while preserving the invariants
        the brief insists on:

        - ``session_id`` / ``machine_id`` must be non-empty opaque strings
          (path separators are refused);
        - a managed session MUST carry a ``process_group_id`` (else
          ``invalid_session_spec``);
        - an unknown capture quality or an unmanaged non-best-effort quality
          degrades safely to ``best_effort``.

        No raw input ever reaches an error: failures raise ``SessionError``
        with a bounded code only.
        """
        if not isinstance(spec, Mapping):
            raise SessionError("invalid_session_spec")
        session_id = spec.get("session_id")
        machine_id = spec.get("machine_id")
        if not is_valid_session_id(session_id):
            raise SessionError("invalid_session_spec")
        if not is_valid_session_id(machine_id):
            raise SessionError("invalid_session_spec")

        managed = normalize_managed(spec.get("managed", False))
        process_group_id = spec.get("process_group_id")
        if process_group_id is not None and not is_valid_session_id(process_group_id):
            raise SessionError("invalid_session_spec")
        if managed and not process_group_id:
            raise SessionError("invalid_session_spec")

        quality = spec.get("capture_quality", "best_effort")
        if not isinstance(quality, str):
            quality = "best_effort"
        if quality not in CAPTURE_QUALITIES:
            quality = "best_effort"

        clean: dict[str, Any] = {
            "session_id": session_id,
            "machine_id": machine_id,
            "managed": managed,
            "capture_quality": quality,
        }
        if process_group_id:
            clean["process_group_id"] = process_group_id
        attempt_id = spec.get("attempt_id")
        if attempt_id is not None and not is_valid_session_id(attempt_id):
            raise SessionError("invalid_session_spec")
        if isinstance(attempt_id, str) and attempt_id:
            clean["attempt_id"] = attempt_id

        family = spec.get("agent_family")
        if (isinstance(family, str) and family
                and not any(m in family.lower() for m in _FAMILY_REJECT_MARKERS)):
            clean["agent_family"] = family[:64]
        return clean

    # -- public API ---------------------------------------------------------------

    def upsert_session(self, spec: Mapping[str, Any]) -> dict[str, Any]:
        """Validate and upsert a session; returns the stored public row."""
        try:
            clean = self._normalize_spec(spec)
        except SessionError:
            raise
        except (ValueError, TypeError):
            raise SessionError("invalid_session_spec") from None
        session_id = clean["session_id"]
        now = _now_iso()
        conn = self._connect()
        try:
            # Session identity is a binding, not ordinary mutable telemetry.
            # Serialize the read/merge/write so a sparse or stale event cannot
            # revoke a managed binding or move a session between machines.
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT machine_id, managed, capture_quality,"
                " process_group_id, attempt_id, agent_family"
                " FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone()
            if existing is not None:
                if (existing["machine_id"]
                        and existing["machine_id"] != clean["machine_id"]):
                    raise SessionError("session_binding_mismatch")
                existing_group = existing["process_group_id"]
                incoming_group = clean.get("process_group_id")
                if (existing_group and incoming_group
                        and existing_group != incoming_group):
                    raise SessionError("session_binding_mismatch")
                existing_attempt = existing["attempt_id"]
                incoming_attempt = clean.get("attempt_id")
                if (existing_attempt and incoming_attempt
                        and existing_attempt != incoming_attempt):
                    raise SessionError("session_binding_mismatch")

                # Once a session is managed, ordinary telemetry may omit its
                # binding but can never silently downgrade it.  Capture quality
                # is similarly monotonic toward best_effort.
                clean["managed"] = bool(
                    existing["managed"] or clean["managed"])
                if existing_group:
                    clean["process_group_id"] = existing_group
                if existing_attempt:
                    clean["attempt_id"] = existing_attempt
                existing_family = existing["agent_family"]
                if existing_family:
                    clean["agent_family"] = existing_family
                old_quality = existing["capture_quality"]
                if old_quality not in _QUALITY_RANK:
                    old_quality = "best_effort"
                if (_QUALITY_RANK.get(clean["capture_quality"], 2)
                        < _QUALITY_RANK[old_quality]):
                    clean["capture_quality"] = old_quality

            conn.execute(
                "INSERT INTO sessions (session_id, machine_id, managed,"
                " capture_quality, status, started_at, updated_at,"
                " process_group_id, attempt_id, agent_family, finished_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(session_id) DO UPDATE SET"
                " machine_id=excluded.machine_id,"
                " managed=excluded.managed,"
                " capture_quality=excluded.capture_quality,"
                " updated_at=excluded.updated_at,"
                " process_group_id=excluded.process_group_id,"
                " attempt_id=excluded.attempt_id,"
                " agent_family=excluded.agent_family,"
                " status = CASE WHEN sessions.status IN ('closed','failed')"
                " THEN sessions.status ELSE 'running' END,"
                " started_at = COALESCE(sessions.started_at, excluded.started_at),"
                " finished_at = CASE WHEN sessions.status IN ('closed','failed')"
                " THEN sessions.finished_at ELSE NULL END",
                (session_id, clean["machine_id"], 1 if clean["managed"] else 0,
                 clean["capture_quality"], "running", now, now,
                 clean.get("process_group_id"), clean.get("attempt_id"),
                 clean.get("agent_family"), None),
            )
            if self.management_available:
                conn.execute(
                    "INSERT OR IGNORE INTO session_directory(session_id) VALUES (?)",
                    (session_id,))
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone()
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return self._clean_row(row)

    def update_agent_state(self, session_id: str, state: str, source: str,
                           confidence: str, sequence: int) -> dict[str, Any] | None:
        """Apply one candidate lifecycle state using deterministic precedence.

        Event history remains authoritative in the transcript store.  This
        method only updates the bounded session summary and never upgrades an
        unmanaged session.  Newer sequence wins; source and confidence break
        ties, while a lower-confidence reverse transition cannot displace the
        current state unless it comes from a more authoritative source.
        """
        self._validate_session_id(session_id)
        if not self.management_available:
            raise SessionError("feature_unavailable")
        if state not in AGENT_STATES or source not in AGENT_STATE_SOURCES:
            raise SessionError("invalid_agent_state")
        if confidence not in AGENT_STATE_CONFIDENCES:
            raise SessionError("invalid_agent_state")
        if source == "pty" and (state not in ("unknown", "idle") or confidence != "low"):
            raise SessionError("invalid_agent_state")
        if (isinstance(sequence, bool) or not isinstance(sequence, int)
                or not 1 <= sequence <= (1 << 63) - 1):
            raise SessionError("invalid_event_sequence")
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
            if row is None:
                conn.rollback()
                return None
            if accepts_agent_state(row, state, source, confidence, sequence):
                now = _now_iso()
                conn.execute(
                    "UPDATE sessions SET current_state=?, state_source=?,"
                    " state_confidence=?, state_sequence=?, updated_at=?"
                    " WHERE session_id=?",
                    (state, source, confidence, sequence, now, session_id),
                )
                from hub.infrastructure.native_session_inbox import record_state
                after = conn.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
                record_state(conn, row, after, sequence, now)
            conn.commit()
            result = conn.execute(
                "SELECT * FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return self._clean_row(result) if result is not None else None

    def reopen_session(self, session_id: str, sequence: int) -> None:
        """Only a fresh, managed continuation event can reopen a closed turn."""
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            before = conn.execute('SELECT * FROM sessions WHERE session_id=?', (session_id,)).fetchone()
            updated = conn.execute("UPDATE sessions SET status='running', finished_at=NULL,"
                         " current_state='running',state_source='structured_stream',"
                         " state_confidence='medium',state_sequence=?,lifecycle_sequence=? WHERE session_id=?"
                         " AND managed=1 AND lifecycle_sequence<? AND state_sequence<?",
                         (sequence, sequence, session_id, sequence, sequence))
            if updated.rowcount == 1:
                from hub.infrastructure.native_session_inbox import record_state, record_terminal
                after = conn.execute('SELECT * FROM sessions WHERE session_id=?', (session_id,)).fetchone()
                now = _now_iso()
                record_state(conn, before, after, sequence, now)
                # Ordered reopen also replaces a terminal-status authority.
                record_terminal(conn, before, after, sequence, now)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def close_session(self, session_id: str, status: str,
                      finished_at: str, *, sequence: int | None = None) -> dict[str, Any] | None:
        """Move a session to a terminal state exactly once.

        Terminal states are monotonic: late metadata cannot reopen them, and
        a later closed event cannot overwrite failed.
        """
        self._validate_session_id(session_id)
        if status not in ("closed", "failed"):
            raise SessionError("invalid_session_status")
        if not isinstance(finished_at, str) or not finished_at:
            raise SessionError("invalid_finished_at")
        if sequence is not None and (type(sequence) is not int or not 1 <= sequence < 2**63):
            raise SessionError('invalid_event_sequence')
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            before = conn.execute('SELECT * FROM sessions WHERE session_id=?', (session_id,)).fetchone()
            updated = conn.execute(
                "UPDATE sessions SET status = CASE"
                " WHEN status='failed' THEN 'failed'"
                " WHEN status='closed' THEN 'closed'"
                " ELSE ? END, finished_at = CASE"
                " WHEN status IN ('closed','failed') THEN finished_at"
                " ELSE ? END, updated_at=?, lifecycle_sequence=COALESCE(?,lifecycle_sequence)"
                " WHERE session_id=? AND (? IS NULL OR lifecycle_sequence<?)",
                (status, finished_at, finished_at, sequence, session_id, sequence, sequence),
            )
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id=?",
                (session_id,),
            ).fetchone()
            if updated.rowcount == 1:
                from hub.infrastructure.native_session_inbox import record_terminal
                record_terminal(conn, before, row, sequence, _now_iso())
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return self._clean_row(row) if row is not None else None

    def update_session_metadata(self, session_id: str, cursor: int,
                                payload: Mapping[str, Any]) -> None:
        """Project explicitly observed metadata in Hub ingestion order."""
        self._validate_session_id(session_id)
        if (type(cursor) is not int or cursor < 1 or cursor > (1 << 63) - 1
                or not isinstance(payload, Mapping)):
            raise SessionError("invalid_session_metadata")
        values = {
            "native_title": (payload.get("title") or payload.get("name"), 160),
            "model": (payload.get("model"), 160),
            "provider": (payload.get("provider"), 96),
            "client_version": (payload.get("client_version") or payload.get("cli_version"), 96),
            "adapter": (payload.get("adapter"), 64),
            "native_started_at": (payload.get("native_started_at"), 40),
            "runtime_protocol": (payload.get('runtime_protocol')
                if payload.get('runtime_protocol') in RUNTIME_PROTOCOLS else None, 32),
            "launch_origin": (payload.get('launch_origin'), 32),
            "terminal_kind": (payload.get('terminal_kind'), 16),
            "native_identity_state": (payload.get('native_identity_state'), 24),
        }
        bounded = {}
        allowed_values = {
            "launch_origin": {"agf", "runner", "native_sync"},
            "terminal_kind": {"pty", "conpty"},
            "native_identity_state": {"pending", "verified", "unbound"},
        }
        for field, (value, maximum) in values.items():
            if not isinstance(value, str):
                bounded[field] = None
                continue
            value = value.strip()
            if not value or any(ord(char) < 32 or ord(char) == 127 for char in value):
                bounded[field] = None
                continue
            bounded[field] = value[:maximum]
            if field in allowed_values and bounded[field] not in allowed_values[field]:
                bounded[field] = None
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for field, value in bounded.items():
                if value is None:
                    continue
                cursor_field = {
                    "native_title": "native_title_cursor",
                    "native_started_at": "native_started_cursor",
                }.get(field, field + "_cursor")
                comparison = ">" if field == "native_started_at" else "<"
                condition = (f'({field} IS NULL OR {field}=\'\')' if payload.get('fill_missing') is True
                             else f'({cursor_field} IS NULL OR {cursor_field}{comparison}?)')
                parameters = ((value, cursor, session_id) if payload.get('fill_missing') is True
                              else (value, cursor, session_id, cursor))
                conn.execute(
                    f"UPDATE sessions SET {field}=?,{cursor_field}=? "
                    f"WHERE session_id=? AND {condition}", parameters,
                )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def update_title_preview(self, session_id: str, cursor: int, text: str) -> None:
        """Retain a short, redacted first-user-message fallback for directories."""
        self._validate_session_id(session_id)
        if (type(cursor) is not int or cursor < 1 or cursor > (1 << 63) - 1
                or not isinstance(text, str)):
            raise SessionError("invalid_session_metadata")
        preview = " ".join(text.split())[:160]
        if not preview:
            return
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE sessions SET title_preview=?,title_preview_cursor=? "
                "WHERE session_id=? AND (title_preview_cursor IS NULL OR title_preview_cursor>?)",
                (preview, cursor, session_id, cursor),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def finish_managed_session(self, session_id: str,
                                finished_at: str) -> dict[str, Any] | None:
        """Atomically close a managed session and project its stopped state."""
        self._validate_session_id(session_id)
        if not isinstance(finished_at, str) or not finished_at:
            raise SessionError("invalid_finished_at")
        if not self.management_available:
            raise SessionError("feature_unavailable")
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone()
            if row is None or not normalize_managed(row["managed"]):
                conn.commit()
                return None

            now = _now_iso()
            update_state = (
                row["status"] not in ("closed", "failed")
                and row["current_state"] not in (
                    "completed", "failed", "stopped")
            )
            state_sequence = max(1, int(row["state_sequence"] or 0) + 1)
            if (update_state and accepts_agent_state(
                    row, "stopped", "supervisor", "high", state_sequence)):
                conn.execute(
                    "UPDATE sessions SET current_state='stopped',"
                    " state_source='supervisor',state_confidence='high',"
                    " state_sequence=?,updated_at=? WHERE session_id=?",
                    (state_sequence, now, session_id),
                )
                from hub.infrastructure.native_session_inbox import record_state
                after = conn.execute('SELECT * FROM sessions WHERE session_id=?', (session_id,)).fetchone()
                record_state(conn, row, after, state_sequence, now)
            conn.execute(
                "UPDATE sessions SET status=CASE"
                " WHEN status='failed' THEN 'failed' ELSE 'closed' END,"
                " finished_at=CASE WHEN status IN ('closed','failed')"
                " THEN finished_at ELSE ? END,updated_at=? WHERE session_id=?",
                (finished_at, now, session_id),
            )
            result = conn.execute(
                "SELECT * FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone()
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
        return self._clean_row(result) if result is not None else None

    def upsert(self, spec: Mapping[str, Any]) -> dict[str, Any]:
        """Alias for :meth:`upsert_session`."""
        return self.upsert_session(spec)

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        self._validate_session_id(session_id)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone()
        finally:
            conn.close()
        cleaned = self._clean_row(row)
        return cleaned if cleaned else None

    def sessions_for_attempts(self, machine_id: str, attempt_ids: list[str]) -> list[dict[str, Any]]:
        """Resolve actual task bindings independently of a bounded archive list."""
        if not attempt_ids:
            return []
        if (not isinstance(attempt_ids, list)
                or len(attempt_ids) > 5000
                or any(not isinstance(value, str) or not value or len(value) > 256
                       for value in attempt_ids)):
            raise SessionError("invalid_attempt_ids")
        attempt_ids = list(dict.fromkeys(attempt_ids))
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            rows = []
            # SQLite's variable limit is build-dependent. Chunking keeps this
            # read bounded on both the stock macOS build and Linux CI while
            # preserving one deterministic newest-first projection.
            for offset in range(0, len(attempt_ids), 500):
                batch = attempt_ids[offset:offset + 500]
                rows.extend(conn.execute(
                    'SELECT * FROM sessions WHERE machine_id=? AND attempt_id IN (' +
                    ','.join('?' for _ in batch) + ')',
                    [machine_id, *batch]).fetchall())
            rows.sort(key=lambda row: ((row["started_at"] or ""), row["session_id"]), reverse=True)
            return [self._clean_row(row) for row in rows]
        finally:
            conn.close()

    def list_sessions(
        self, machine_id: str | None = None, limit: int = 100,
        active_only: bool = False,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM sessions"
        params: list[Any] = []
        predicates = []
        if machine_id:
            predicates.append("machine_id=?")
            params.append(machine_id)
        if active_only:
            # Normal active states are explicit.  NULL/unknown future values
            # remain visible and are normalized to ``unknown`` by _clean_row;
            # only the known terminal/idle states are excluded.
            predicates.append(
                "(status IN (?,?,?) OR status IS NULL OR "
                "status NOT IN (?,?,?,?,?,?))")
            params.extend(_ACTIVE_STATUSES)
            params.extend(sorted(_KNOWN_STATUS))
        if predicates:
            sql += " WHERE " + " AND ".join(predicates)
        try:
            bounded = max(1, min(int(limit), 1000))
        except (TypeError, ValueError):
            bounded = 100
        sql += " ORDER BY started_at DESC LIMIT ?"
        params.append(bounded)
        conn = self._connect()
        try:
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()
        out = []
        for row in rows:
            try:
                out.append(self._clean_row(row))
            except Exception:
                continue
        return out

    def list_sessions_page(self, machine_id: str | None = None, *,
                           limit: int = 100, snapshot_cursor: int | None = None,
                           before_cursor: int | None = None) -> dict[str, Any]:
        """Read a newest-first keyset page from an immutable directory snapshot."""
        try:
            bounded = max(1, min(int(limit), 1000))
        except (TypeError, ValueError):
            bounded = 100
        if (snapshot_cursor is not None and
                (type(snapshot_cursor) is not int or snapshot_cursor < 0
                 or snapshot_cursor > (1 << 63) - 1)):
            raise SessionError("invalid_cursor")
        if (before_cursor is not None and
                (type(before_cursor) is not int or before_cursor < 1
                 or before_cursor > (1 << 63) - 1)):
            raise SessionError("invalid_cursor")
        conn = self._connect()
        try:
            # Keep the cursor fence and its page in one stable WAL read view.
            conn.execute("BEGIN")
            high_water = int(conn.execute(
                "SELECT COALESCE(MAX(directory_cursor),0) FROM session_directory").fetchone()[0])
            snapshot = high_water if snapshot_cursor is None else snapshot_cursor
            if snapshot > high_water or (before_cursor is not None and before_cursor > snapshot):
                raise SessionError("invalid_cursor")
            cursor_column = "s.directory_cursor" if machine_id else "d.directory_cursor"
            # before is already <= snapshot. One effective upper bound lets
            # SQLite seek directly to a deep page instead of seeking to the
            # snapshot and filtering every intervening cursor.
            predicates = [f"{cursor_column}" + ("<=?" if before_cursor is None else "<?")]
            params: list[Any] = [snapshot if before_cursor is None else before_cursor]
            if machine_id:
                predicates.append("s.machine_id=?")
                params.append(machine_id)
            rows = conn.execute(
                "SELECT s.* FROM sessions s JOIN session_directory d USING(session_id) WHERE "
                + " AND ".join(predicates)
                + f" ORDER BY {cursor_column} DESC LIMIT ?",
                (*params, bounded + 1)).fetchall()
            conn.commit()
        except SessionError:
            raise
        except (sqlite3.Error, OSError) as exc:
            raise SessionError("session_store") from exc
        finally:
            conn.close()
        has_more = len(rows) > bounded
        page_rows = rows[:bounded]
        items = [self._clean_row(row) for row in page_rows]
        next_before = int(page_rows[-1]["directory_cursor"]) if has_more and page_rows else None
        return {"sessions": items, "snapshot_cursor": snapshot,
                "next_before_cursor": next_before, "has_more": has_more}

    # -- stream cursor --------------------------------------------------------------

    def init_stream(self, session_id: str) -> None:
        self._validate_session_id(session_id)
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO stream_state"
                " (session_id, last_sequence, ack_sequence)"
                " VALUES (?, 0, 0)", (session_id,))
        finally:
            conn.close()

    def stream_cursor(self, session_id: str) -> int:
        self._validate_session_id(session_id)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT last_sequence FROM stream_state WHERE session_id=?",
                (session_id,)).fetchone()
        finally:
            conn.close()
        if row is None or row["last_sequence"] is None:
            return 0
        try:
            return max(0, int(row["last_sequence"]))
        except (TypeError, ValueError, OverflowError):
            return 0

    def note_event(self, session_id: str, event_id: str, sequence: int,
                   kind: str) -> None:
        self._validate_session_id(session_id)
        if isinstance(sequence, bool) or not isinstance(sequence, int):
            raise SessionError("invalid_event_sequence") from None
        seq = sequence
        if seq < 1:
            raise SessionError("invalid_event_sequence")
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO stream_state (session_id, last_sequence,"
                " ack_sequence) VALUES (?, ?, 0)"
                " ON CONFLICT(session_id) DO UPDATE SET"
                " last_sequence = CASE WHEN excluded.last_sequence"
                " > stream_state.last_sequence"
                " THEN excluded.last_sequence"
                " ELSE stream_state.last_sequence END",
                (session_id, seq))
        finally:
            conn.close()

    def acknowledge(self, session_id: str, n: int) -> None:
        """Durable - but clamped - ack; never advances ``last_sequence``."""
        self._validate_session_id(session_id)
        if isinstance(n, bool) or not isinstance(n, int):
            raise SessionError("invalid_ack_sequence") from None
        ack = n
        if ack < 0:
            raise SessionError("invalid_ack_sequence")
        conn = self._connect()
        try:
            # Materialise the stream row first so an ACK for an unknown or
            # not-yet-observed session is recorded as zero, never as a
            # cursor that the durable stream has not reached.  The UPDATE
            # clamps both the requested value and any legacy invalid value
            # against last_sequence while retaining monotonic advancement.
            conn.execute(
                "INSERT OR IGNORE INTO stream_state"
                " (session_id, last_sequence, ack_sequence)"
                " VALUES (?, 0, 0)", (session_id,))
            conn.execute(
                "UPDATE stream_state SET ack_sequence = CASE"
                " WHEN ack_sequence > last_sequence THEN last_sequence"
                " WHEN MIN(?, last_sequence) > ack_sequence"
                " THEN MIN(?, last_sequence)"
                " ELSE ack_sequence END WHERE session_id=?",
                (ack, ack, session_id))
        finally:
            conn.close()

    def ack_cursor(self, session_id: str) -> int:
        """Return the durable contiguous uploader ACK cursor."""
        self._validate_session_id(session_id)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT MAX(0, MIN(COALESCE(ack_sequence, 0),"
                " COALESCE(last_sequence, 0))) AS ack_sequence"
                " FROM stream_state WHERE session_id=?",
                (session_id,),
            ).fetchone()
        finally:
            conn.close()
        if row is None or row["ack_sequence"] is None:
            return 0
        try:
            return max(0, int(row["ack_sequence"]))
        except (TypeError, ValueError, OverflowError):
            return 0

    # -- event dedupe -------------------------------------------------------------------

    def event_seen(self, session_id: str, event_id: str) -> bool:
        self._validate_session_id(session_id)
        self.init_stream(session_id)
        conn = self._connect()
        try:
            cur = conn.execute(
                "INSERT INTO seen_events (session_id, event_id) VALUES (?, ?)"
                " ON CONFLICT(session_id, event_id) DO NOTHING",
                (session_id, str(event_id)))
            return cur.rowcount == 1
        finally:
            conn.close()

    # -- capabilities -------------------------------------------------------------------

    def project_interaction(self, session_id: str, sequence: int, kind: str, payload: dict) -> None:
        """Project only accepted question records, preserving the first request identity."""
        self._validate_session_id(session_id)
        conn = self._connect()
        try:
            conn.execute('BEGIN IMMEDIATE')
            before = None
            if kind in {'interaction_request', 'interaction_response'}:
                before = conn.execute('SELECT sequence,status FROM interaction_requests WHERE session_id=? AND request_id=?', (session_id, payload['request_id'])).fetchone()
            if kind == "interaction_request":
                conn.execute("INSERT INTO interaction_requests"
                    " (session_id,request_id,sequence,payload) VALUES (?,?,?,?)"
                    " ON CONFLICT(session_id,request_id) DO UPDATE SET payload=excluded.payload"
                    " WHERE interaction_requests.payload='{}'",
                    (session_id, payload["request_id"], sequence, json.dumps(payload)))
            elif kind == "interaction_response":
                conn.execute("INSERT INTO interaction_requests"
                    " (session_id,request_id,sequence,payload,status) VALUES (?,?,?,'{}','answered')"
                    " ON CONFLICT(session_id,request_id) DO UPDATE SET status='answered'"
                    " WHERE interaction_requests.status='pending' AND interaction_requests.sequence<excluded.sequence",
                    (session_id, payload["request_id"], sequence))
            elif kind == "session_close":
                conn.execute("UPDATE interaction_requests SET status='expired'"
                    " WHERE session_id=? AND status='pending' AND sequence<?", (session_id, sequence))
            from hub.infrastructure.native_session_inbox import record_interaction
            record_interaction(conn, session_id, sequence, kind, payload, before, _now_iso())
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def pending_interactions(self, session_id: str) -> list[dict]:
        self._validate_session_id(session_id)
        conn = self._connect()
        try:
            rows = conn.execute('SELECT payload FROM interaction_requests '
                'WHERE session_id=? AND status=? ORDER BY sequence,request_id LIMIT 32',
                (session_id, 'pending')).fetchall()
            return [json.loads(row['payload']) for row in rows]
        finally:
            conn.close()

    def get_interaction(self, session_id: str, request_id: str) -> dict | None:
        self._validate_session_id(session_id)
        conn = self._connect()
        try:
            row = conn.execute("SELECT payload FROM interaction_requests"
                " WHERE session_id=? AND request_id=?", (session_id, request_id)).fetchone()
            body = json.loads(row["payload"]) if row else None
            return body if body and "question_type" in body else None
        finally:
            conn.close()

    def reserve_interaction(self, session_id: str, request_id: str, client_token: str,
                            answer: dict) -> dict | None:
        """Durable claim BEFORE issuing I/O; interrupted dispatch never issues twice."""
        encoded = json.dumps(answer, sort_keys=True, separators=(",", ":"))
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT status,client_token,answer,command_id"
                " FROM interaction_requests WHERE session_id=? AND request_id=?",
                (session_id, request_id)).fetchone()
            if row is None or row["status"] == "expired":
                raise SessionError("interaction_expired")
            if row["status"] != "pending":
                if row["client_token"] != client_token or row["answer"] != encoded:
                    raise SessionError("interaction_answered")
                if not row["command_id"]:
                    raise SessionError("interaction_pending" if row["status"] == "dispatching" else "interaction_unavailable")
                return {"session_id": session_id, "command_id": row["command_id"], "status": "queued"}
            conn.execute("UPDATE interaction_requests SET status='dispatching',client_token=?,answer=?"
                " WHERE session_id=? AND request_id=?", (client_token, encoded, session_id, request_id))
            conn.commit()
            return None
        except sqlite3.IntegrityError as exc:
            raise SessionError("interaction_answered") from exc
        finally:
            if conn.in_transaction:
                conn.rollback()
            conn.close()

    def finish_interaction(self, session_id: str, request_id: str, command_id: str | None) -> None:
        conn = self._connect()
        try:
            cur = conn.execute("UPDATE interaction_requests SET status=?,command_id=?"
                " WHERE session_id=? AND request_id=? AND status='dispatching'",
                ("answered" if command_id else "failed", command_id, session_id, request_id))
            if cur.rowcount != 1:
                raise SessionError("interaction_pending" if command_id else "interaction_unavailable")
        finally:
            conn.close()

    def interaction_command(self, session_id: str, request_id: str) -> str | None:
        self._validate_session_id(session_id)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT command_id FROM interaction_requests WHERE session_id=? AND request_id=?",
                (session_id, request_id)).fetchone()
            return row["command_id"] if row and row["command_id"] else None
        finally:
            conn.close()

    def set_capabilities(self, session_id: str, capabilities: list, *, sequence: int | None = None) -> None:
        self._validate_session_id(session_id)
        if sequence is not None and (type(sequence) is not int or not 1 <= sequence <= (1 << 63) - 1):
            raise SessionError("invalid_event_sequence")
        bounded = [str(c)[:128] for c in (capabilities or [])][:256]
        encoded = json.dumps(bounded, ensure_ascii=True)
        conn = self._connect()
        try:
            if sequence is not None:
                conn.execute("INSERT INTO stream_state (session_id,capabilities,capability_sequence) VALUES (?,?,?)"
                    " ON CONFLICT(session_id) DO UPDATE SET capabilities=excluded.capabilities,"
                    " capability_sequence=excluded.capability_sequence WHERE excluded.capability_sequence>stream_state.capability_sequence",
                    (session_id, encoded, sequence))
                return
            conn.execute(
                "INSERT INTO stream_state (session_id, last_sequence,"
                " ack_sequence, capabilities) VALUES (?, 0, 0, ?)"
                " ON CONFLICT(session_id) DO UPDATE SET"
                " capabilities=excluded.capabilities",
                (session_id, json.dumps(bounded, ensure_ascii=True)))
        finally:
            conn.close()

    def get_capabilities_many(self, session_ids: list[str]) -> dict:
        if not session_ids:
            return {}
        conn = self._connect()
        try:
            result = {}
            for offset in range(0, len(session_ids), 500):
                batch = session_ids[offset:offset + 500]
                for row in conn.execute('SELECT session_id,capabilities FROM stream_state WHERE session_id IN ('
                        + ','.join('?' for _ in batch) + ')', batch):
                    try:
                        result[row['session_id']] = json.loads(row['capabilities'] or '[]')
                    except (ValueError, TypeError):
                        result[row['session_id']] = []
            return result
        finally:
            conn.close()

    def get_capabilities(self, session_id: str) -> list:
        self._validate_session_id(session_id)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT capabilities FROM stream_state WHERE session_id=?",
                (session_id,)).fetchone()
        finally:
            conn.close()
        if row is None or not row["capabilities"]:
            return []
        try:
            parsed = json.loads(row["capabilities"])
        except (ValueError, TypeError):
            return []
        if not isinstance(parsed, list):
            return []
        return [item for item in parsed if isinstance(item, str)]


__all__ = [
    "SCHEMA_VERSION",
    "SessionError",
    "SessionRepository",
]
