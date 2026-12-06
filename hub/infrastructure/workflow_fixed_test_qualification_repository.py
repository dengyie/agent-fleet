"""Trusted persistence boundary for fixed-test registrations and observations.

The qualification leaf is deliberately a storage authority only.  This module
does not qualify a Linux sandbox, issue a capability, or decide admission.  It
records an administrator's immutable policy and accepts a Node observation only
when the existing authenticated Node credential is still current in the same
database transaction.
"""
from __future__ import annotations

import hashlib
import math
import sqlite3
from dataclasses import dataclass
from functools import wraps
from pathlib import Path

from fleet_core.workflow.dag_fixed_test_contract import (
    NodeSandboxQualification,
    RegisteredDagFixedTest,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import validate_reference
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.infrastructure.platform_db_node_auth import node_credential_is_current
from hub.infrastructure import workflow_schema

from .workflow_fixed_test_qualification_schema import (
    OBSERVATION_COLUMNS,
    OBSERVATION_TABLE,
    REGISTRATION_TABLE,
    ROW_COLUMNS,
    WorkflowFixedTestQualificationSchemaError,
    _projection,
    _registration as _validate_stored_registration,
    inspect_optional_schema,
)
from .workflow_repository import WorkflowRepository, WorkflowRepositoryError


_MAX_INTEGER = 9007199254740991
_MAX_TIMESTAMP = 253402300799
_MAX_TEXT = 128
_MAX_HISTORY = 32768
_DIGEST_HEX = frozenset("0123456789abcdef")


class WorkflowFixedTestQualificationRepositoryError(WorkflowPersistenceError):
    """Bounded persistence failure for the qualification authority."""


def _fail(code: str) -> None:
    raise WorkflowFixedTestQualificationRepositoryError(code)


def _reference(value: object, code: str = "invalid_workflow_fixed_test_qualification_identifier") -> str:
    try:
        if type(value) is not str:
            _fail(code)
        validate_reference(value)
    except WorkflowValidationError as exc:
        raise WorkflowFixedTestQualificationRepositoryError(code) from exc
    return value


def _text(value: object, code: str) -> str:
    if type(value) is not str:
        _fail(code)
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise WorkflowFixedTestQualificationRepositoryError(code) from exc
    if not 1 <= size <= _MAX_TEXT or "\x00" in value:
        _fail(code)
    try:
        validate_reference(value)
    except WorkflowValidationError as exc:
        raise WorkflowFixedTestQualificationRepositoryError(code) from exc
    return value


def _time(value: object, code: str = "invalid_workflow_fixed_test_qualification_time") -> float:
    if (type(value) not in (int, float) or not 0 <= value <= _MAX_TIMESTAMP
            or not math.isfinite(value)):
        _fail(code)
    return float(value)


def _fingerprint(value: object, code: str = "invalid_workflow_fixed_test_qualification_credential") -> str:
    if (type(value) is not str or len(value) != 64
            or any(char not in _DIGEST_HEX for char in value)):
        _fail(code)
    return value


def _digest(raw: object, code: str) -> str:
    if type(raw) is not bytes or not 1 <= len(raw) <= 65536:
        _fail(code)
    return hashlib.sha256(raw).hexdigest()


def _bounded_operation(function):
    """Keep driver/domain failures inside the repository's bounded error API."""
    @wraps(function)
    def wrapped(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except WorkflowFixedTestQualificationRepositoryError:
            raise
        except WorkflowFixedTestQualificationSchemaError as exc:
            raise WorkflowFixedTestQualificationRepositoryError(exc.code) from exc
        except workflow_schema.WorkflowSchemaError as exc:
            raise WorkflowFixedTestQualificationRepositoryError(exc.code) from exc
        except WorkflowRepositoryError as exc:
            raise WorkflowFixedTestQualificationRepositoryError(exc.code) from exc
        except (sqlite3.Error, OSError, TypeError, ValueError, UnicodeError,
                WorkflowValidationError) as exc:
            raise WorkflowFixedTestQualificationRepositoryError(
                "workflow_fixed_test_qualification_store") from exc
    return wrapped


def _parse_registration(value: object) -> RegisteredDagFixedTest:
    if type(value) is not RegisteredDagFixedTest:
        _fail("invalid_workflow_fixed_test_registration")
    try:
        RegisteredDagFixedTest.__post_init__(value)
    except (WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
        raise WorkflowFixedTestQualificationRepositoryError(
            "invalid_workflow_fixed_test_registration") from exc
    return value


def _parse_qualification(value: object) -> NodeSandboxQualification:
    if type(value) is not NodeSandboxQualification:
        _fail("invalid_workflow_fixed_test_qualification")
    try:
        NodeSandboxQualification.__post_init__(value)
    except (WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
        raise WorkflowFixedTestQualificationRepositoryError(
            "invalid_workflow_fixed_test_qualification") from exc
    return value


def _parse_stored_registration(raw: object, raw_digest: object, policy_raw: object,
                                policy_digest: object) -> tuple[RegisteredDagFixedTest, NodeSandboxQualification]:
    if type(raw) is not bytes or type(policy_raw) is not bytes:
        _fail("invalid_workflow_fixed_test_qualification_snapshot")
    try:
        registration = RegisteredDagFixedTest.parse(raw)
        policy = NodeSandboxQualification.parse(policy_raw)
    except (WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
        raise WorkflowFixedTestQualificationRepositoryError(
            "invalid_workflow_fixed_test_qualification_snapshot") from exc
    if (type(raw_digest) is not str or hashlib.sha256(raw).hexdigest() != raw_digest
            or type(policy_digest) is not str or hashlib.sha256(policy_raw).hexdigest() != policy_digest):
        _fail("invalid_workflow_fixed_test_qualification_snapshot")
    return registration, policy


@dataclass(frozen=True, slots=True)
class QualificationObservationRecord:
    """One authenticated, immutable Node qualification observation."""

    owner_id: str
    workspace_id: str
    registration_id: str
    observation_sequence: int
    issuer_id: str
    node_id: str
    node_boot_id: str
    credential_fingerprint: str
    qualification: NodeSandboxQualification
    observed_at: float

    def __post_init__(self) -> None:
        for value in (self.owner_id, self.workspace_id, self.registration_id,
                      self.issuer_id, self.node_id, self.node_boot_id):
            _reference(value, "invalid_workflow_fixed_test_qualification_observation")
        if type(self.observation_sequence) is not int or not 1 <= self.observation_sequence <= _MAX_INTEGER:
            _fail("invalid_workflow_fixed_test_qualification_observation")
        _fingerprint(self.credential_fingerprint)
        _parse_qualification(self.qualification)
        _time(self.observed_at, "invalid_workflow_fixed_test_qualification_observation")

    @property
    def qualification_snapshot(self) -> bytes:
        return self.qualification.canonical_bytes

    @property
    def qualification_digest(self) -> str:
        return self.qualification.qualification_digest


@dataclass(frozen=True, slots=True)
class RegisteredFixedTestQualification:
    """Immutable registration policy plus its latest retained observation."""

    registration: RegisteredDagFixedTest
    expected_issuer: str
    qualification_policy: NodeSandboxQualification
    actor_id: str
    created_at: float
    lifecycle: str
    retired_at: float | None = None
    retired_actor_id: str | None = None
    retirement_reason: str | None = None
    replacement_registration_id: str | None = None
    observation: QualificationObservationRecord | None = None

    def __post_init__(self) -> None:
        _parse_registration(self.registration)
        _text(self.expected_issuer, "invalid_workflow_fixed_test_qualification_issuer")
        _parse_qualification(self.qualification_policy)
        _text(self.actor_id, "invalid_workflow_fixed_test_qualification_actor")
        _time(self.created_at)
        if self.lifecycle not in {"active", "revoked", "replaced"}:
            _fail("invalid_workflow_fixed_test_qualification_lifecycle")
        if self.retired_at is not None:
            _time(self.retired_at)
        if self.retired_actor_id is not None:
            _text(self.retired_actor_id, "invalid_workflow_fixed_test_qualification_actor")
        if self.retirement_reason is not None:
            _text(self.retirement_reason, "invalid_workflow_fixed_test_qualification_reason")
        if self.replacement_registration_id is not None:
            _reference(self.replacement_registration_id,
                       "invalid_workflow_fixed_test_qualification_replacement")
        retired = (self.retired_at, self.retired_actor_id, self.retirement_reason,
                   self.replacement_registration_id)
        if ((self.lifecycle == "active" and any(value is not None for value in retired))
                or (self.lifecycle == "revoked" and (self.retired_at is None
                    or self.retired_actor_id is None or self.retirement_reason is None
                    or self.replacement_registration_id is not None))
                or (self.lifecycle == "replaced" and (self.retired_at is None
                    or self.retired_actor_id is None or self.retirement_reason is None
                    or self.replacement_registration_id is None
                    or self.replacement_registration_id == self.registration.registration_id))
                or (self.retired_at is not None and self.retired_at < self.created_at)):
            _fail("invalid_workflow_fixed_test_qualification_lifecycle")
        if self.observation is not None and type(self.observation) is not QualificationObservationRecord:
            _fail("invalid_workflow_fixed_test_qualification_observation")
        if self.observation is not None and (
                self.observation.owner_id, self.observation.workspace_id,
                self.observation.registration_id, self.observation.issuer_id,
                self.observation.node_id, self.observation.node_boot_id,
                self.observation.qualification_digest) != (
                    self.registration.owner_id, self.registration.workspace_id,
                    self.registration.registration_id, self.expected_issuer,
                    self.qualification_policy.node_id, self.qualification_policy.node_boot_id,
                    self.qualification_policy.qualification_digest):
            _fail("invalid_workflow_fixed_test_qualification_observation")

    @property
    def registration_id(self) -> str:
        return self.registration.registration_id

    @property
    def owner_id(self) -> str:
        return self.registration.owner_id

    @property
    def workspace_id(self) -> str:
        return self.registration.workspace_id

    @property
    def node_id(self) -> str:
        return self.qualification_policy.node_id

    @property
    def qualification(self) -> NodeSandboxQualification:
        return self.qualification_policy


def _guard_writer(connection: sqlite3.Connection, repository) -> None:
    if type(connection) is not sqlite3.Connection or not connection.in_transaction:
        _fail("invalid_workflow_fixed_test_qualification_transaction")
    try:
        databases = connection.execute("PRAGMA database_list").fetchall()
        main = [row[2] for row in databases if row[1] == "main"]
        names = {row[1] for row in databases}
        path = Path(main[0]).resolve() if len(main) == 1 and main[0] else None
    except (sqlite3.Error, OSError, RuntimeError, ValueError) as exc:
        raise WorkflowFixedTestQualificationRepositoryError(
            "invalid_workflow_fixed_test_qualification_transaction") from exc
    foreign_keys = tuple(connection.execute("PRAGMA foreign_keys").fetchone() or ())
    query_only = tuple(connection.execute("PRAGMA query_only").fetchone() or ())
    if (len(main) != 1 or path != repository.db_path or names != {"main"}
            or foreign_keys != (1,) or query_only != (0,)):
        _fail("invalid_workflow_fixed_test_qualification_transaction")


def _scope_enabled(connection: sqlite3.Connection, owner_id: str, workspace_id: str, node_id: str) -> bool:
    row = connection.execute(
        "SELECT ws.enabled,n.enabled FROM main.workspaces ws "
        "JOIN main.nodes n ON n.owner_id=ws.owner_id "
        "WHERE ws.owner_id=? AND ws.workspace_id=? AND n.node_id=? LIMIT 1",
        (owner_id, workspace_id, node_id),
    ).fetchone()
    return row is not None and tuple(row) == (1, 1)


class _CredentialConnectionView:
    """Expose a named-row cursor to the legacy helper without mutating caller state."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def execute(self, sql: str, parameters=()):
        cursor = self._connection.cursor()
        cursor.row_factory = sqlite3.Row
        cursor.execute(sql, parameters)
        return cursor


def _registration_row(connection: sqlite3.Connection, *, registration_id: str,
                      owner_id: str | None = None, workspace_id: str | None = None):
    sql = f"SELECT {_projection(ROW_COLUMNS)} FROM main.{REGISTRATION_TABLE} WHERE registration_id=?"
    values: list[object] = [registration_id]
    if owner_id is not None:
        sql += " AND owner_id=?"
        values.append(owner_id)
    if workspace_id is not None:
        sql += " AND workspace_id=?"
        values.append(workspace_id)
    sql += " LIMIT 2"
    rows = connection.execute(sql, tuple(values)).fetchall()
    if len(rows) > 1:
        _fail("workflow_fixed_test_qualification_registration_ambiguous")
    return rows[0] if rows else None


def _stored_record(row, *, observation: QualificationObservationRecord | None = None) -> RegisteredFixedTestQualification:
    try:
        registration, policy = _validate_stored_registration(row)
    except WorkflowFixedTestQualificationSchemaError as exc:
        raise WorkflowFixedTestQualificationRepositoryError(exc.code) from exc
    except (WorkflowValidationError, TypeError, ValueError, AttributeError, IndexError) as exc:
        raise WorkflowFixedTestQualificationRepositoryError(
            "invalid_workflow_fixed_test_qualification_snapshot") from exc
    _text(row[6], "invalid_workflow_fixed_test_qualification_issuer")
    try:
        return RegisteredFixedTestQualification(
            registration, row[6], policy, row[9], float(row[10]), row[11],
            None if row[12] is None else float(row[12]), row[13], row[14], row[15], observation)
    except (TypeError, ValueError, WorkflowFixedTestQualificationRepositoryError):
        raise


def _observation_from_row(row) -> QualificationObservationRecord:
    if type(row[8]) is not bytes or type(row[9]) is not str:
        _fail("invalid_workflow_fixed_test_qualification_snapshot")
    try:
        qualification = NodeSandboxQualification.parse(row[8])
    except (WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
        raise WorkflowFixedTestQualificationRepositoryError(
            "invalid_workflow_fixed_test_qualification_snapshot") from exc
    if hashlib.sha256(row[8]).hexdigest() != row[9]:
        _fail("invalid_workflow_fixed_test_qualification_snapshot")
    return QualificationObservationRecord(
        row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7], qualification, row[10])


def _history(connection: sqlite3.Connection, row, policy: NodeSandboxQualification,
             *, expected_issuer: str, replay_key: tuple[str, str, str, str, str] | None = None):
    """Validate bounded history and retain only the latest/replay rows."""
    observation_projection = _projection(OBSERVATION_COLUMNS)
    invalid_sequence = connection.execute(
        f"SELECT 1 FROM main.{OBSERVATION_TABLE} WHERE owner_id=? AND workspace_id=? "
        "AND registration_id=? AND (typeof(observation_sequence)<>'integer' "
        f"OR observation_sequence NOT BETWEEN 1 AND {_MAX_INTEGER}) LIMIT 1",
        (row[0], row[1], row[2]),
    ).fetchone()
    if invalid_sequence is not None:
        _fail("invalid_workflow_fixed_test_qualification_snapshot")
    latest = None
    replay = None
    total = 0
    sequence = 0
    previous_time = float(row[10])
    policy_bytes = policy.canonical_bytes
    while True:
        rows = connection.execute(
            f"SELECT {observation_projection} FROM main.{OBSERVATION_TABLE} "
            "WHERE owner_id=? AND workspace_id=? AND registration_id=? "
            "AND observation_sequence>? ORDER BY observation_sequence LIMIT 128",
            (row[0], row[1], row[2], sequence),
        ).fetchall()
        if not rows:
            break
        for stored in rows:
            total += 1
            if total > _MAX_HISTORY:
                _fail("workflow_fixed_test_qualification_observation_limit")
            observation = _observation_from_row(stored)
            if (observation.observation_sequence != sequence + 1
                    or observation.owner_id != row[0] or observation.workspace_id != row[1]
                    or observation.registration_id != row[2]
                    or observation.issuer_id != expected_issuer
                    or observation.node_id != row[3]
                    or observation.node_boot_id != policy.node_boot_id
                    or observation.qualification_snapshot != policy_bytes
                    or observation.qualification_digest != policy.qualification_digest
                    or observation.observed_at < previous_time
                    or observation.observed_at < policy.qualified_at
                    or observation.observed_at >= policy.valid_until
                    or (row[12] is not None and observation.observed_at > float(row[12]))):
                _fail("invalid_workflow_fixed_test_qualification_snapshot")
            if replay_key is not None and (
                    observation.issuer_id, observation.node_id, observation.node_boot_id,
                    observation.credential_fingerprint, observation.qualification_digest) == replay_key:
                replay = observation
            latest = observation
            sequence = observation.observation_sequence
            previous_time = observation.observed_at
        if len(rows) < 128:
            break
    return latest, replay


def _active_registration(connection: sqlite3.Connection, registration_id: str,
                         *, owner_id: str, workspace_id: str):
    row = _registration_row(connection, registration_id=registration_id,
                            owner_id=owner_id, workspace_id=workspace_id)
    if row is None:
        _fail("workflow_fixed_test_qualification_registration_missing")
    if row[11] != "active":
        _fail("workflow_fixed_test_qualification_registration_inactive")
    return row


class WorkflowFixedTestQualificationRepository:
    """Same-database registration and authenticated observation authority."""

    def __init__(self, workflows) -> None:
        if type(workflows) is not WorkflowRepository:
            _fail("invalid_workflow_fixed_test_qualification_repository")
        self.repository = workflows
        self.db_path = Path(workflows.db_path).resolve()

    @staticmethod
    def _ready(connection) -> None:
        try:
            if not inspect_optional_schema(connection):
                _fail("workflow_fixed_test_qualification_schema_required")
            metadata = workflow_schema.inspect_schema(connection)
            if metadata is None or metadata["admission_mode"] != "open":
                _fail("workflow_fixed_test_qualification_schema_required")
        except WorkflowFixedTestQualificationSchemaError as exc:
            raise WorkflowFixedTestQualificationRepositoryError(exc.code) from exc
        except workflow_schema.WorkflowSchemaError as exc:
            raise WorkflowFixedTestQualificationRepositoryError(exc.code) from exc

    @_bounded_operation
    def register_admin_policy(
        self, registration: RegisteredDagFixedTest, *,
        qualification_policy: NodeSandboxQualification,
        expected_issuer: str, actor_id: str, now: float,
        replace_registration_id: str | None = None,
    ) -> RegisteredFixedTestQualification:
        registration = _parse_registration(registration)
        policy = _parse_qualification(qualification_policy)
        expected_issuer = _text(expected_issuer, "invalid_workflow_fixed_test_qualification_issuer")
        actor_id = _text(actor_id, "invalid_workflow_fixed_test_qualification_actor")
        now = _time(now)
        if policy.node_id == "" or registration.source_alias == "":
            _fail("invalid_workflow_fixed_test_qualification_scope")
        if not policy.qualified_at <= now < policy.valid_until:
            _fail("workflow_fixed_test_qualification_policy_expired")
        if replace_registration_id is not None:
            replace_registration_id = _reference(
                replace_registration_id, "invalid_workflow_fixed_test_qualification_replacement")
            if replace_registration_id == registration.registration_id:
                _fail("workflow_fixed_test_qualification_replacement")
        try:
            with self.repository.transaction() as connection:
                _guard_writer(connection, self)
                self._ready(connection)
                if not _scope_enabled(connection, registration.owner_id, registration.workspace_id, policy.node_id):
                    _fail("workflow_fixed_test_qualification_scope_unavailable")
                existing = _registration_row(connection, registration_id=registration.registration_id,
                                             owner_id=registration.owner_id, workspace_id=registration.workspace_id)
                if existing is not None:
                    stored = _stored_record(existing)
                    if stored.lifecycle != "active":
                        _fail("workflow_fixed_test_qualification_registration_inactive")
                    if (stored.registration != registration
                            or stored.expected_issuer != expected_issuer
                            or stored.qualification_policy != policy):
                        _fail("workflow_fixed_test_qualification_registration_conflict")
                    return stored
                old = None
                if replace_registration_id is not None:
                    old = _active_registration(connection, replace_registration_id,
                                               owner_id=registration.owner_id, workspace_id=registration.workspace_id)
                    _stored_record(old)
                    _old_registration, old_policy = _parse_stored_registration(old[4], old[5], old[7], old[8])
                    if old[3] != policy.node_id or old_policy.node_id != policy.node_id:
                        _fail("workflow_fixed_test_qualification_replacement_scope")
                    if now < float(old[10]):
                        _fail("workflow_fixed_test_qualification_replacement_time")
                    _old_latest, _old_replay = _history(
                        connection, old, old_policy, expected_issuer=old[6])
                    if _old_latest is not None and now < _old_latest.observed_at:
                        _fail("workflow_fixed_test_qualification_replacement_time")
                connection.execute(
                    f"UPDATE main.{REGISTRATION_TABLE} SET lifecycle='replaced',retired_at=?,"
                    "retired_actor_id=?,retirement_reason=?,replacement_registration_id=? "
                    "WHERE owner_id=? AND workspace_id=? AND registration_id=? AND lifecycle='active'",
                    (now, actor_id, "replaced", registration.registration_id,
                     registration.owner_id, registration.workspace_id, replace_registration_id),
                ) if old is not None else None
                created_at = now if old is None else now
                values = (
                    registration.owner_id, registration.workspace_id, registration.registration_id,
                    policy.node_id, registration.canonical_bytes, registration.registration_digest,
                    expected_issuer, policy.canonical_bytes, policy.qualification_digest,
                    actor_id, created_at, "active", None, None, None, None,
                )
                connection.execute(
                    f"INSERT INTO main.{REGISTRATION_TABLE} ({','.join(ROW_COLUMNS)}) VALUES ({','.join('?' for _ in values)})",
                    values,
                )
                row = _registration_row(connection, registration_id=registration.registration_id,
                                        owner_id=registration.owner_id, workspace_id=registration.workspace_id)
                return _stored_record(row)
        except WorkflowFixedTestQualificationRepositoryError:
            raise
        except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
            raise WorkflowFixedTestQualificationRepositoryError(
                "workflow_fixed_test_qualification_store") from exc

    @_bounded_operation
    def revoke(self, registration_id: str, *, actor_id: str, reason: str, now: float,
               owner_id: str | None = None, workspace_id: str | None = None) -> None:
        registration_id = _reference(registration_id, "invalid_workflow_fixed_test_qualification_identifier")
        actor_id = _text(actor_id, "invalid_workflow_fixed_test_qualification_actor")
        reason = _text(reason, "invalid_workflow_fixed_test_qualification_reason")
        if owner_id is not None:
            owner_id = _reference(owner_id, "invalid_workflow_fixed_test_qualification_owner")
        if workspace_id is not None:
            workspace_id = _reference(workspace_id, "invalid_workflow_fixed_test_qualification_workspace")
        now = _time(now)
        try:
            with self.repository.transaction() as connection:
                _guard_writer(connection, self)
                self._ready(connection)
                row = _registration_row(connection, registration_id=registration_id,
                                        **({"owner_id": owner_id, "workspace_id": workspace_id}
                                           if owner_id is not None else {}))
                if row is None:
                    _fail("workflow_fixed_test_qualification_registration_missing")
                _stored_record(row)
                if row[11] == "revoked":
                    if (row[13], row[14]) == (actor_id, reason):
                        return
                    _fail("workflow_fixed_test_qualification_registration_conflict")
                if row[11] != "active":
                    _fail("workflow_fixed_test_qualification_registration_inactive")
                if now < float(row[10]):
                    _fail("workflow_fixed_test_qualification_revocation_time")
                _registration, policy = _parse_stored_registration(row[4], row[5], row[7], row[8])
                latest, _replay = _history(connection, row, policy, expected_issuer=row[6])
                if latest is not None and now < latest.observed_at:
                    _fail("workflow_fixed_test_qualification_revocation_time")
                connection.execute(
                    f"UPDATE main.{REGISTRATION_TABLE} SET lifecycle='revoked',retired_at=?,"
                    "retired_actor_id=?,retirement_reason=? WHERE owner_id=? AND workspace_id=? "
                    "AND registration_id=? AND lifecycle='active'",
                    (now, actor_id, reason, row[0], row[1], registration_id),
                )
        except WorkflowFixedTestQualificationRepositoryError:
            raise
        except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
            raise WorkflowFixedTestQualificationRepositoryError(
                "workflow_fixed_test_qualification_store") from exc

    @_bounded_operation
    def record_node_observation(
        self, connection: sqlite3.Connection, *, registration_id: str, issuer_id: str,
        owner_id: str, workspace_id: str, node_id: str, node_boot_id: str,
        qualification: NodeSandboxQualification, credential_fingerprint: str, now: float,
    ) -> QualificationObservationRecord:
        registration_id = _reference(registration_id)
        issuer_id = _text(issuer_id, "invalid_workflow_fixed_test_qualification_issuer")
        owner_id = _reference(owner_id)
        workspace_id = _reference(workspace_id)
        node_id = _reference(node_id)
        node_boot_id = _reference(node_boot_id)
        qualification = _parse_qualification(qualification)
        fingerprint = _fingerprint(credential_fingerprint)
        now = _time(now)
        _guard_writer(connection, self)
        self._ready(connection)
        row = _active_registration(connection, registration_id, owner_id=owner_id, workspace_id=workspace_id)
        stored = _stored_record(row)
        policy = stored.qualification_policy
        if (stored.expected_issuer != issuer_id or row[3] != node_id
                or policy.node_id != node_id or policy.node_boot_id != node_boot_id
                or qualification != policy or qualification.canonical_bytes != policy.canonical_bytes):
            _fail("workflow_fixed_test_qualification_observation_conflict")
        if not _scope_enabled(connection, owner_id, workspace_id, node_id):
            _fail("workflow_fixed_test_qualification_scope_unavailable")
        if not node_credential_is_current(_CredentialConnectionView(connection), owner=owner_id, node=node_id,
                                          fingerprint=fingerprint):
            _fail("workflow_fixed_test_qualification_credential_stale")
        if not policy.qualified_at <= now < policy.valid_until:
            _fail("workflow_fixed_test_qualification_policy_expired")
        replay_key = (issuer_id, node_id, node_boot_id, fingerprint, policy.qualification_digest)
        latest, replay = _history(
            connection, row, policy, expected_issuer=stored.expected_issuer, replay_key=replay_key)
        if replay is not None:
            return replay
        if now < float(row[10]):
            _fail("workflow_fixed_test_qualification_observation_time")
        observed_at = now
        if latest is not None and observed_at < latest.observed_at:
            _fail("workflow_fixed_test_qualification_observation_time")
        sequence = 1 if latest is None else latest.observation_sequence + 1
        values = (owner_id, workspace_id, registration_id, sequence, issuer_id, node_id,
                  node_boot_id, fingerprint, policy.canonical_bytes, policy.qualification_digest, observed_at)
        try:
            connection.execute(
                f"INSERT INTO main.{OBSERVATION_TABLE} ({','.join(OBSERVATION_COLUMNS)}) "
                f"VALUES ({','.join('?' for _ in values)})", values)
        except sqlite3.IntegrityError as exc:
            raise WorkflowFixedTestQualificationRepositoryError(
                "workflow_fixed_test_qualification_observation_conflict") from exc
        row = connection.execute(
            f"SELECT {','.join(OBSERVATION_COLUMNS)} FROM main.{OBSERVATION_TABLE} "
            "WHERE owner_id=? AND workspace_id=? AND registration_id=? AND observation_sequence=?",
            (owner_id, workspace_id, registration_id, sequence),
        ).fetchone()
        return _observation_from_row(row)

    @_bounded_operation
    def read_current_in_writer(
        self, connection: sqlite3.Connection, *, registration: RegisteredDagFixedTest,
        expected_issuer: str, owner_id: str, workspace_id: str, node_id: str,
        node_boot_id: str, credential_fingerprint: str, source_alias: str, now: float,
    ) -> RegisteredFixedTestQualification:
        registration = _parse_registration(registration)
        expected_issuer = _text(expected_issuer, "invalid_workflow_fixed_test_qualification_issuer")
        owner_id = _reference(owner_id)
        workspace_id = _reference(workspace_id)
        node_id = _reference(node_id)
        node_boot_id = _reference(node_boot_id)
        fingerprint = _fingerprint(credential_fingerprint)
        source_alias = _reference(source_alias)
        now = _time(now)
        _guard_writer(connection, self)
        self._ready(connection)
        row = _active_registration(connection, registration.registration_id,
                                   owner_id=owner_id, workspace_id=workspace_id)
        stored = _stored_record(row)
        if (stored.registration != registration or stored.expected_issuer != expected_issuer
                or registration.owner_id != owner_id or registration.workspace_id != workspace_id
                or registration.source_alias != source_alias or row[3] != node_id
                or stored.qualification_policy.node_id != node_id
                or stored.qualification_policy.node_boot_id != node_boot_id):
            _fail("workflow_fixed_test_qualification_identity_conflict")
        if not _scope_enabled(connection, owner_id, workspace_id, node_id):
            _fail("workflow_fixed_test_qualification_scope_unavailable")
        if not node_credential_is_current(_CredentialConnectionView(connection), owner=owner_id, node=node_id,
                                          fingerprint=fingerprint):
            _fail("workflow_fixed_test_qualification_credential_stale")
        if not stored.qualification_policy.qualified_at <= now < stored.qualification_policy.valid_until:
            _fail("workflow_fixed_test_qualification_policy_expired")
        latest, _replay = _history(connection, row, stored.qualification_policy,
                                   expected_issuer=stored.expected_issuer)
        if latest is None:
            _fail("workflow_fixed_test_qualification_observation_missing")
        observation = latest
        if (observation.node_boot_id != node_boot_id
                or observation.credential_fingerprint != fingerprint
                or observation.observed_at > now):
            _fail("workflow_fixed_test_qualification_observation_stale")
        return RegisteredFixedTestQualification(
            stored.registration, stored.expected_issuer, stored.qualification_policy,
            stored.actor_id, stored.created_at, stored.lifecycle, stored.retired_at,
            stored.retired_actor_id, stored.retirement_reason,
            stored.replacement_registration_id, observation)


__all__ = [
    "QualificationObservationRecord",
    "RegisteredFixedTestQualification",
    "WorkflowFixedTestQualificationRepository",
    "WorkflowFixedTestQualificationRepositoryError",
]
