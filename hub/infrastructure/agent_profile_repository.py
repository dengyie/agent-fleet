"""Additive profile state in fleet.db; launch commits task and snapshot together.

Construction has no I/O. Schema installation is explicit and requires a verified
whole-task-database prebackup. An injected task callback must participate in this
repository's transaction; the existing self-owned create path is never used as
an atomicity fallback.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

from hub.domain.agent_profiles import (
    AgentProfile, MAX_PROFILE_REVISION, ProfileDefinition, ProfileError, ProfileLaunch, canonical_json,
    frozen_snapshot, profile_from_dict, validate_actor, validate_profile_id,
    validate_revision, validate_snapshot, validate_token,
)


PROFILE_SCHEMA = {"agent_profile_schema": "1", "task_profile_snapshot_schema": "1",
                  "agent_profile_minimum_reader": "1"}
PROFILE_TABLES = ("agent_profiles", "agent_profile_mutations", "task_profile_snapshots")
PROFILE_LIMIT = 100
_TIMEOUT = 10.0
_SCHEMA = (
    ("table", "agent_profiles", """CREATE TABLE agent_profiles (
        owner_id TEXT NOT NULL, profile_id TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK(revision>=1),
        display_name TEXT NOT NULL, definition_json TEXT NOT NULL,
        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY(owner_id,profile_id), UNIQUE(owner_id,display_name))"""),
    ("index", "idx_agent_profiles_owner_created", """CREATE INDEX idx_agent_profiles_owner_created
        ON agent_profiles(owner_id,created_at,profile_id)"""),
    ("table", "agent_profile_mutations", """CREATE TABLE agent_profile_mutations (
        owner_id TEXT NOT NULL,
        operation TEXT NOT NULL CHECK(operation IN ('create','mutate','launch')),
        request_digest TEXT NOT NULL, request_id_digest TEXT NOT NULL,
        profile_id TEXT NOT NULL, resulting_revision INTEGER NOT NULL,
        receipt_json TEXT NOT NULL, task_id TEXT, created_at TEXT NOT NULL,
        PRIMARY KEY(owner_id,operation,request_id_digest),
        FOREIGN KEY(owner_id,profile_id) REFERENCES agent_profiles(owner_id,profile_id),
        FOREIGN KEY(task_id) REFERENCES tasks(task_id),
        CHECK((operation='launch' AND task_id IS NOT NULL) OR
              (operation IN ('create','mutate') AND task_id IS NULL)))"""),
    ("index", "idx_agent_profile_receipts_task", """CREATE INDEX idx_agent_profile_receipts_task
        ON agent_profile_mutations(task_id)"""),
    ("table", "task_profile_snapshots", """CREATE TABLE task_profile_snapshots (
        task_id TEXT PRIMARY KEY REFERENCES tasks(task_id),
        owner_id TEXT NOT NULL, profile_id TEXT NOT NULL,
        profile_revision INTEGER NOT NULL CHECK(profile_revision>=1),
        snapshot_json TEXT NOT NULL, created_at TEXT NOT NULL,
        FOREIGN KEY(owner_id,profile_id) REFERENCES agent_profiles(owner_id,profile_id))"""),
    ("index", "idx_task_profile_owner_revision", """CREATE INDEX idx_task_profile_owner_revision
        ON task_profile_snapshots(owner_id,profile_id,profile_revision)"""),
    ("trigger", "immutable_task_profile_snapshot_update", """CREATE TRIGGER immutable_task_profile_snapshot_update
        BEFORE UPDATE ON task_profile_snapshots
        BEGIN SELECT RAISE(ABORT,'immutable_profile_snapshot'); END"""),
    ("trigger", "immutable_task_profile_snapshot_delete", """CREATE TRIGGER immutable_task_profile_snapshot_delete
        BEFORE DELETE ON task_profile_snapshots
        BEGIN SELECT RAISE(ABORT,'immutable_profile_snapshot'); END"""),
)


def _normalize_sql(value):
    # SQL keywords are case-insensitive; string CHECK/trigger literals are not.
    # Preserve quoted text and its whitespace instead of lowercasing all SQL.
    pieces = re.split(r"('(?:[^']|'')*')", value or "")
    return "".join(piece if index % 2 else re.sub(r"\s+", " ", piece).lower()
                   for index, piece in enumerate(pieces)).strip().rstrip(";")


def _digest(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _token_digest(value):
    return hashlib.sha256(validate_token(value).encode("utf-8")).hexdigest()


def _internal_task_token(actor, token):
    return "profile_" + _digest([actor, token])


def _submission_digest(value):
    if not isinstance(value, str) or re.fullmatch(r'[a-f0-9]{64}', value) is None:
        raise ProfileError('invalid_profile_submission_digest')
    return value


class _OwnedConnection(sqlite3.Connection):
    """Reject accidental transaction ownership changes by insertion callbacks."""
    _callback_scope = False
    _callback_violation = False

    def _ownership(self):
        if self._callback_scope:
            self._callback_violation = True
            raise ProfileError("profile_task_atomicity_unavailable", 503)

    def commit(self):
        self._ownership()
        return super().commit()

    def rollback(self):
        self._ownership()
        return super().rollback()

    def close(self):
        self._ownership()
        return super().close()

    def executescript(self, *args, **kwargs):
        self._ownership()
        return super().executescript(*args, **kwargs)

    def set_authorizer(self, *args, **kwargs):
        self._ownership()
        return super().set_authorizer(*args, **kwargs)

    def __setattr__(self, name, value):
        if name == "isolation_level":
            self._ownership()
        super().__setattr__(name, value)


@contextmanager
def _insertion_scope(connection):
    def authorize(action, first, second, database, source):
        if action in (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
            connection._callback_violation = True
            return sqlite3.SQLITE_DENY
        if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE) and first in PROFILE_TABLES:
            connection._callback_violation = True
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    connection.set_authorizer(authorize)
    connection._callback_scope = True
    connection._callback_violation = False
    try:
        yield
    except BaseException:
        if connection._callback_violation:
            raise ProfileError("profile_task_atomicity_unavailable", 503) from None
        raise
    else:
        if connection._callback_violation:
            raise ProfileError("profile_task_atomicity_unavailable", 503)
    finally:
        connection._callback_scope = False
        connection.set_authorizer(None)


class AgentProfileRepository:
    def __init__(self, db_path, *, clock=time.time):
        self.db_path, self.clock = Path(db_path), clock

    def _now(self):
        return datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")

    def _connect(self, *, read_only=False):
        if self.db_path.is_symlink() or not self.db_path.is_file():
            raise ProfileError("profile_store_unavailable", 503)
        connection = sqlite3.connect(self.db_path.resolve().as_uri() + ("?mode=ro" if read_only else "?mode=rw"),
            uri=True, timeout=_TIMEOUT, isolation_level=None, factory=_OwnedConnection)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            return connection
        except BaseException:
            connection.close()
            raise

    @staticmethod
    def _base_schema(connection):
        columns = {row[1]: row for row in connection.execute("PRAGMA table_info(tasks)")}
        required = {"task_id", "client_token", "machine", "agent_type", "project", "instruction",
                    "requested_by", "provider_account_id", "created_at", "state", "attempt_id"}
        if (not required <= columns.keys() or columns["task_id"][5] != 1
                or columns["provider_account_id"][2].upper() != "TEXT"):
            raise ProfileError("profile_task_schema_required", 503)
        meta = {row[1]: row for row in connection.execute("PRAGMA table_info(task_repository_meta)")}
        if not {"key", "value"} <= meta.keys() or meta["key"][5] != 1:
            raise ProfileError("profile_task_schema_required", 503)

    @classmethod
    def _schema_state(cls, connection):
        cls._base_schema(connection)
        marks = ",".join("?" for _ in PROFILE_SCHEMA)
        versions = dict(connection.execute(f"SELECT key,value FROM task_repository_meta WHERE key IN ({marks})", tuple(PROFILE_SCHEMA)))
        expected_names = {name for _, name, _ in _SCHEMA}
        stored = {row["name"]: row for row in connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
        present = expected_names & stored.keys()
        if not versions and not present:
            return "missing"
        if versions != PROFILE_SCHEMA or present != expected_names:
            raise ProfileError("profile_schema_unsupported", 503)
        for kind, name, sql in _SCHEMA:
            if stored[name]["type"] != kind or _normalize_sql(stored[name]["sql"]) != _normalize_sql(sql):
                raise ProfileError("profile_schema_unsupported", 503)
        expected_triggers = {name for kind, name, _ in _SCHEMA if kind == "trigger"}
        if any(row["type"] == "trigger" and row["tbl_name"] in PROFILE_TABLES and name not in expected_triggers
               for name, row in stored.items()):
            raise ProfileError("profile_schema_unsupported", 503)
        return "ready"

    @classmethod
    def _require_schema(cls, connection):
        if cls._schema_state(connection) != "ready":
            raise ProfileError("profile_schema_required", 503)

    @contextmanager
    def _read(self):
        try:
            with closing(self._connect(read_only=True)) as connection:
                connection.execute("BEGIN")
                self._require_schema(connection)
                yield connection
        except sqlite3.Error:
            raise ProfileError("profile_store_unavailable", 503) from None

    @contextmanager
    def _write(self):
        try:
            with closing(self._connect()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    self._require_schema(connection)
                    yield connection
                    connection.execute("COMMIT")
                except BaseException:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                    raise
        except sqlite3.Error:
            raise ProfileError("profile_store_unavailable", 503) from None

    def _backup(self, destination, connection):
        target = Path(destination)
        if target.exists() or target.is_symlink():
            raise ProfileError("profile_backup_unavailable", 503)
        try:
            target.mkdir(parents=True, exist_ok=False)
            backup = target / "fleet.db"
            # The caller's writer admission prevents other task writes while
            # this separate reader copies the complete last committed state.
            with closing(self._connect(read_only=True)) as source, closing(sqlite3.connect(backup)) as saved:
                source.backup(saved)
                integrity = saved.execute("PRAGMA integrity_check").fetchall()
                foreign = saved.execute("PRAGMA foreign_key_check").fetchall()
                if integrity != [("ok",)] or foreign:
                    raise ProfileError("profile_backup_invalid", 503)
                saved.commit()
            checksum = hashlib.sha256()
            with backup.open('rb') as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    checksum.update(block)
            manifest = {"schema": "taskdb_workbench_profiles_v1", "source": str(self.db_path.resolve()),
                "created_at": self._now(), "database": "fleet.db", "size": backup.stat().st_size,
                "sha256": checksum.hexdigest(), "integrity_check": "ok",
                "foreign_key_check": [], "profile_schema_before": dict(connection.execute(
                    "SELECT key,value FROM task_repository_meta WHERE key LIKE 'agent_profile_%' OR key='task_profile_snapshot_schema'")),
                "tables": [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]}
            (target / "manifest.json").write_text(canonical_json(manifest) + "\n", encoding="utf-8")
            for path in (backup, target / "manifest.json"):
                with path.open("rb") as stream:
                    os.fsync(stream.fileno())
            descriptor = os.open(target, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except ProfileError:
            raise
        except (OSError, sqlite3.Error):
            raise ProfileError("profile_backup_unavailable", 503) from None

    def migrate(self, *, enabled=False, backup_root=None):
        if enabled is False:
            return False
        if enabled is not True:
            raise ProfileError("invalid_profile_migration_gate")
        try:
            with closing(self._connect()) as connection:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    if self._schema_state(connection) == "ready":
                        connection.execute("ROLLBACK")
                        return False
                    if connection.execute("PRAGMA integrity_check").fetchall()[0][0] != "ok" or connection.execute("PRAGMA foreign_key_check").fetchall():
                        raise ProfileError("profile_store_unavailable", 503)
                    if backup_root is None:
                        raise ProfileError("profile_backup_required", 503)
                    self._backup(backup_root, connection)
                    for _, _, sql in _SCHEMA:
                        connection.execute(sql)
                    connection.executemany("INSERT INTO task_repository_meta(key,value) VALUES(?,?)", PROFILE_SCHEMA.items())
                    self._require_schema(connection)
                    if connection.execute("PRAGMA foreign_key_check").fetchall():
                        raise ProfileError("profile_store_unavailable", 503)
                    connection.execute("COMMIT")
                    return True
                except BaseException:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                    raise
        except sqlite3.Error:
            raise ProfileError("profile_store_unavailable", 503) from None

    @staticmethod
    def _definition(actor, definition):
        validate_actor(actor)
        if not isinstance(definition, ProfileDefinition):
            raise ProfileError("invalid_profile")
        if definition.registration.owner_id != actor:
            raise ProfileError("registered_project_not_found", 404)

    @staticmethod
    def _profile(row):
        try:
            value = json.loads(row["definition_json"])
            if not isinstance(value, dict):
                raise ValueError()
            profile = profile_from_dict({**value, "profile_id": row["profile_id"], "owner_id": row["owner_id"],
                "revision": row["revision"], "created_at": row["created_at"], "updated_at": row["updated_at"]})
            if (profile.definition.display_name != row["display_name"]
                    or type(row["enabled"]) is not int or row["enabled"] not in (0, 1)
                    or profile.definition.enabled != bool(row["enabled"])):
                raise ValueError()
            return profile
        except (ValueError, TypeError, KeyError):
            raise ProfileError("profile_store_unavailable", 503) from None

    @classmethod
    def _owned(cls, connection, actor, profile_id):
        row = connection.execute("SELECT * FROM agent_profiles WHERE owner_id=? AND profile_id=?", (actor, profile_id)).fetchone()
        if row is None:
            raise ProfileError("profile_not_found", 404)
        return cls._profile(row)

    @staticmethod
    def _receipt(connection, actor, operation, request_id, request_digest):
        row = connection.execute("SELECT * FROM agent_profile_mutations WHERE owner_id=? AND operation=? AND request_id_digest=?",
            (actor, operation, _token_digest(request_id))).fetchone()
        if row is not None and row["request_digest"] != request_digest:
            raise ProfileError("profile_submission_conflict", 409)
        return row

    @staticmethod
    def _record(connection, actor, operation, request_id, digest, profile, receipt, created_at, task_id=None):
        connection.execute("INSERT INTO agent_profile_mutations(owner_id,operation,request_digest,request_id_digest,"
            "profile_id,resulting_revision,receipt_json,task_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (actor, operation, digest, _token_digest(request_id), profile.profile_id, profile.revision,
             canonical_json(receipt), task_id, created_at))

    @staticmethod
    def _profile_receipt(row):
        try:
            value = profile_from_dict(json.loads(row["receipt_json"]))
            if (value.owner_id != row["owner_id"] or value.profile_id != row["profile_id"]
                    or value.revision != row["resulting_revision"]):
                raise ValueError()
            return value
        except (ValueError, TypeError, KeyError):
            raise ProfileError("profile_store_unavailable", 503) from None

    def list(self, actor, *, limit=PROFILE_LIMIT):
        validate_actor(actor)
        if type(limit) is not int or not 1 <= limit <= PROFILE_LIMIT:
            raise ProfileError("invalid_profile_limit")
        with self._read() as connection:
            return tuple(self._profile(row) for row in connection.execute(
                "SELECT * FROM agent_profiles WHERE owner_id=? ORDER BY created_at,profile_id LIMIT ?", (actor, limit)))

    def get(self, actor, profile_id):
        validate_actor(actor)
        validate_profile_id(profile_id)
        with self._read() as connection:
            return self._owned(connection, actor, profile_id)

    def lookup_profile_mutation(self, actor, operation, request_id, submission_digest):
        """Recover an application request before mutable registry admission.

        The trusted service digests the strict original request before merging
        a patch with live state. Recovery therefore needs neither current
        target availability nor the profile's later definition.
        """
        validate_actor(actor)
        validate_token(request_id)
        if operation not in ('create', 'mutate'):
            raise ProfileError('invalid_profile_operation')
        digest = _submission_digest(submission_digest)
        with self._read() as connection:
            prior = self._receipt(connection, actor, operation, request_id, digest)
            return self._profile_receipt(prior) if prior is not None else None

    def create(self, actor, request_id, definition, *, submission_digest=None):
        self._definition(actor, definition)
        validate_token(request_id)
        digest = _digest(definition.to_dict()) if submission_digest is None else _submission_digest(submission_digest)
        with self._write() as connection:
            prior = self._receipt(connection, actor, "create", request_id, digest)
            if prior is not None:
                return self._profile_receipt(prior), False
            if connection.execute("SELECT count(*) FROM agent_profiles WHERE owner_id=?", (actor,)).fetchone()[0] >= PROFILE_LIMIT:
                raise ProfileError("profile_limit", 409)
            now = self._now()
            profile = AgentProfile("ap_" + secrets.token_hex(16), actor, 1, definition, now, now)
            try:
                connection.execute("INSERT INTO agent_profiles(owner_id,profile_id,revision,display_name,definition_json,enabled,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?)", (actor, profile.profile_id, 1, definition.display_name,
                    canonical_json(definition.to_dict()), int(definition.enabled), now, now))
            except sqlite3.IntegrityError as exc:
                if "agent_profiles.owner_id, agent_profiles.display_name" in str(exc):
                    raise ProfileError("profile_name_conflict", 409) from None
                raise
            self._record(connection, actor, "create", request_id, digest, profile, profile.to_dict(), now)
            return profile, True

    def mutate(self, actor, profile_id, request_id, expected_revision, definition, *, submission_digest=None):
        self._definition(actor, definition)
        validate_profile_id(profile_id)
        validate_token(request_id)
        validate_revision(expected_revision)
        digest = (_digest({"profile_id": profile_id, "expected_revision": expected_revision,
                          "definition": definition.to_dict()}) if submission_digest is None
                  else _submission_digest(submission_digest))
        with self._write() as connection:
            prior = self._receipt(connection, actor, "mutate", request_id, digest)
            if prior is not None:
                return self._profile_receipt(prior), False
            original = self._owned(connection, actor, profile_id)
            if original.revision != expected_revision:
                raise ProfileError("profile_revision_conflict", 409)
            if original.revision >= MAX_PROFILE_REVISION:
                raise ProfileError("profile_revision_exhausted", 409)
            now = self._now()
            updated = AgentProfile(profile_id, actor, original.revision + 1, definition, original.created_at, now)
            try:
                changed = connection.execute("UPDATE agent_profiles SET revision=?,display_name=?,definition_json=?,enabled=?,updated_at=? "
                    "WHERE owner_id=? AND profile_id=? AND revision=?", (updated.revision, definition.display_name,
                    canonical_json(definition.to_dict()), int(definition.enabled), now, actor, profile_id, expected_revision)).rowcount
            except sqlite3.IntegrityError as exc:
                if "agent_profiles.owner_id, agent_profiles.display_name" in str(exc):
                    raise ProfileError("profile_name_conflict", 409) from None
                raise
            if changed != 1:
                raise ProfileError("profile_revision_conflict", 409)
            self._record(connection, actor, "mutate", request_id, digest, updated, updated.to_dict(), now)
            return updated, True

    @staticmethod
    def _launch_digest(request):
        if not isinstance(request, ProfileLaunch):
            raise ProfileError("invalid_profile_launch")
        return _digest({"profile_id": request.profile_id, "expected_profile_revision": request.expected_profile_revision,
                        "instruction": request.instruction, "model_profile_id": request.model_profile_id})

    @staticmethod
    def _snapshot_row(row):
        try:
            value = validate_snapshot(json.loads(row["snapshot_json"]))
            if (value["owner_id"] != row["owner_id"] or value["profile_id"] != row["profile_id"]
                    or value["profile_revision"] != row["profile_revision"] or value["created_at"] != row["created_at"]):
                raise ValueError()
            return value
        except (ValueError, TypeError, KeyError):
            raise ProfileError("profile_launch_unavailable", 410) from None

    @staticmethod
    def _task_values(actor, request, snapshot):
        return {"machine": snapshot["machine_id"], "agent_type": snapshot["family"],
                "project": snapshot["registered_project_name"], "instruction": request.instruction,
                "requested_by": actor, "client_token": _internal_task_token(actor, request.client_token),
                "provider_account_id": snapshot["provider_account_id"]}

    @staticmethod
    def _matching_task(connection, task_id, values, *, code="profile_task_binding_invalid", status=503):
        if not isinstance(task_id, str):
            raise ProfileError(code, status)
        task = connection.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        if task is None or any(task[key] != value for key, value in values.items()):
            raise ProfileError(code, status)
        return dict(task)

    @classmethod
    def _launch_receipt(cls, connection, row, actor, request):
        try:
            receipt = json.loads(row["receipt_json"])
            if not isinstance(receipt, dict) or set(receipt) != {"task_id", "profile_id", "profile_revision", "snapshot"}:
                raise ValueError()
            if (receipt["profile_id"] != request.profile_id or receipt["profile_id"] != row["profile_id"]
                    or receipt["profile_revision"] != request.expected_profile_revision
                    or receipt["profile_revision"] != row["resulting_revision"] or receipt["task_id"] != row["task_id"]):
                raise ValueError()
            snapshot = validate_snapshot(receipt["snapshot"])
            stored = connection.execute("SELECT * FROM task_profile_snapshots WHERE task_id=? AND owner_id=?",
                (receipt["task_id"], actor)).fetchone()
            if stored is None or cls._snapshot_row(stored) != snapshot or snapshot["owner_id"] != actor:
                raise ValueError()
            cls._matching_task(connection, receipt["task_id"], cls._task_values(actor, request, snapshot),
                               code="profile_launch_unavailable", status=410)
            return {**receipt, "created": False}
        except (ValueError, TypeError, KeyError):
            raise ProfileError("profile_launch_unavailable", 410) from None

    def lookup_launch(self, actor, request):
        validate_actor(actor)
        digest = self._launch_digest(request)
        with self._read() as connection:
            prior = self._receipt(connection, actor, "launch", request.client_token, digest)
            return self._launch_receipt(connection, prior, actor, request) if prior is not None else None

    def launch_receipt(self, actor, profile_id, client_token):
        """Recover by token alone without resolving current launch authority."""
        validate_actor(actor)
        validate_profile_id(profile_id)
        token_digest = _token_digest(client_token)
        with self._read() as connection:
            row = connection.execute("SELECT * FROM agent_profile_mutations "
                "WHERE owner_id=? AND operation='launch' AND request_id_digest=?", (actor, token_digest)).fetchone()
            if row is None or row["profile_id"] != profile_id:
                return None
            task = connection.execute("SELECT instruction FROM tasks WHERE task_id=?", (row["task_id"],)).fetchone()
            if task is None:
                raise ProfileError("profile_launch_unavailable", 410)
            try:
                request = ProfileLaunch(profile_id, row["resulting_revision"], task["instruction"], client_token)
                if self._launch_digest(request) != row["request_digest"]:
                    raise ValueError()
                return self._launch_receipt(connection, row, actor, request)
            except (ValueError, TypeError, KeyError):
                raise ProfileError("profile_launch_unavailable", 410) from None

    @staticmethod
    def _participating_callback(callback):
        try:
            parameter = inspect.signature(callback).parameters.get("connection")
        except (ValueError, TypeError):
            parameter = None
        if parameter is None or parameter.kind not in (inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
            raise ProfileError("profile_task_atomicity_unavailable", 503)

    def launch(self, actor, request, *, create_task, validate_profile):
        validate_actor(actor)
        digest = self._launch_digest(request)
        prior = self.lookup_launch(actor, request)
        if prior is not None:
            return prior
        self._participating_callback(create_task)
        if not callable(validate_profile):
            raise ProfileError("profile_admission_unavailable", 503)
        with self._write() as connection:
            prior = self._receipt(connection, actor, "launch", request.client_token, digest)
            if prior is not None:
                return self._launch_receipt(connection, prior, actor, request)
            profile = self._owned(connection, actor, request.profile_id)
            if profile.revision != request.expected_profile_revision:
                raise ProfileError("profile_revision_conflict", 409)
            if not profile.definition.enabled:
                raise ProfileError("profile_disabled", 409)
            now = self._now()
            snapshot = frozen_snapshot(profile, now)
            validate_profile(profile)
            values = self._task_values(actor, request, snapshot)
            if connection.execute("SELECT 1 FROM tasks WHERE client_token=?", (values["client_token"],)).fetchone():
                raise ProfileError("profile_task_binding_invalid", 503)
            with _insertion_scope(connection):
                result = create_task(connection=connection, **values)
            if (not connection.in_transaction or not isinstance(result, tuple) or len(result) != 2
                    or not isinstance(result[0], Mapping) or result[1] is not True):
                raise ProfileError("profile_task_atomicity_unavailable", 503)
            task_id = result[0].get("task_id")
            task = self._matching_task(connection, task_id, values)
            if any(result[0].get(key) != value for key, value in values.items()) or task["state"] != "queued":
                raise ProfileError("profile_task_binding_invalid", 503)
            connection.execute("INSERT INTO task_profile_snapshots(task_id,owner_id,profile_id,profile_revision,snapshot_json,created_at) "
                "VALUES(?,?,?,?,?,?)", (task_id, actor, profile.profile_id, profile.revision, canonical_json(snapshot), now))
            receipt = {"task_id": task_id, "profile_id": profile.profile_id, "profile_revision": profile.revision, "snapshot": snapshot}
            self._record(connection, actor, "launch", request.client_token, digest, profile, receipt, now, task_id)
            return {**receipt, "created": True}

    def snapshot(self, actor, task_id):
        validate_actor(actor)
        if not isinstance(task_id, str) or not 1 <= len(task_id) <= 128:
            raise ProfileError("profile_snapshot_not_found", 404)
        with self._read() as connection:
            row = connection.execute("SELECT * FROM task_profile_snapshots WHERE owner_id=? AND task_id=?", (actor, task_id)).fetchone()
            if row is None:
                raise ProfileError("profile_snapshot_not_found", 404)
            return self._snapshot_row(row)
