"""Internal, finite delegation authority in the original Task database.

These APIs are not HTTP/tool admission. Constructors do not authenticate their
callers: a future source-owned worker adapter must supply the exact source and
trusted registration/root allowance. No native command, profile policy, usage
estimate or unverified artifact can be smuggled through this repository.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid

from fleet_core.delegation import (
    MAX_CHILDREN, MAX_DEPTH, MAX_SAFE_INTEGER, DelegationBudget, DelegationError, DelegationGrant,
    DelegationRequest, exact_integer, opaque_reference, parse_delegation_request, principal_reference,
)
from fleet_core.workflow.identity import canonical_digest, canonical_json
from hub.domain.agent_delegation import (
    DelegationAdmission, RegisteredDelegationTarget, TrustedDelegationContext, authorize_delegation,
    revalidate_delegation,
)
from hub.domain.delegation_execution import LegacyReleaseReceipt
from hub.domain.task import LEASE_HOLDING_STATES, validate_task_input
from hub.infrastructure.agent_delegation_schema import (
    DELEGATION_CANCEL_OBJECTS, DELEGATION_CANCEL_SCHEMA, DELEGATION_OBJECTS, DELEGATION_SCHEMA,
    has_cancel_fanout_schema, inspect_delegation_schema,
)
from hub.infrastructure.task_repository import SqliteTaskRepository

_ZERO = DelegationBudget(0, 0, 0)
_DIMENSIONS = ('tokens', 'requests', 'seconds')


def _cancel_schema_enabled(connection) -> bool:
    return has_cancel_fanout_schema(connection)


def _validate_cancel_intent(connection, row, child, intent):
    """Recheck the exact original relationship before consuming an intent."""
    AgentDelegationRepository._release_relationship(connection, row)
    scope = connection.execute(
        'SELECT task_path_json FROM main.agent_delegation_task_scopes WHERE task_ref=?',
        (row['child_task_ref'],)).fetchone()
    path = json.loads(scope[0])
    actual = row['dispatched_attempt_ref']
    token = 'delegation-cancel:' + row['operation_ref'] + ':' + (actual or row['child_attempt_ref'])
    frozen = (row['operation_ref'], row['owner_id'], row['parent_task_ref'], row['child_task_ref'],
              child['machine'], actual, row['child_attempt_ref'], token)
    root = connection.execute('SELECT requested_by FROM main.tasks WHERE task_id=?',
        (intent['root_task_ref'],)).fetchone()
    cancelled = connection.execute(
        "SELECT 1 FROM main.audit WHERE task_id=? AND action='cancel_task' LIMIT 1",
        (intent['root_task_ref'],)).fetchone()
    if (tuple(intent[key] for key in ('operation_ref', 'owner_id', 'parent_task_ref',
            'child_task_ref', 'machine_id', 'actual_attempt_ref', 'initial_attempt_ref',
            'control_token')) != frozen or child['requested_by'] != row['owner_id']
            or intent['root_task_ref'] not in path[:-1] or root is None
            or root['requested_by'] != row['owner_id'] or cancelled is None):
        raise DelegationError('delegation_store_unavailable')


def cancelled_delegation_retry_fenced(connection, task):
    """An ancestor's durable cancellation is a lifetime fence on its child."""
    if not _cancel_schema_enabled(connection):
        return False
    intent = connection.execute('SELECT * FROM main.agent_delegation_cancel_intents '
        'WHERE child_task_ref=?', (task['task_id'],)).fetchone()
    if intent is None:
        return False
    row = connection.execute('SELECT * FROM main.agent_delegations WHERE operation_ref=?',
        (intent['operation_ref'],)).fetchone()
    if row is None or row['child_task_ref'] != task['task_id']:
        raise DelegationError('delegation_store_unavailable')
    _validate_cancel_intent(connection, row, task, intent)
    return True


def record_parent_cancel_intents(connection, *, parent_task_ref, owner_id, actor, now):
    """Append source-owned descendant intents inside the original Task T.

    The complete trace is read with LIMIT 17, validated against its original
    total and immutable paths, then filtered by the cancelling parent's path.
    Child cancellation and the original proved-unstarted release participate
    in T. External control and event publication wait until after commit.
    """
    if not _cancel_schema_enabled(connection):
        return ()
    parent = connection.execute(
        'SELECT * FROM main.agent_delegation_task_scopes WHERE task_ref=?',
        (parent_task_ref,)).fetchone()
    if parent is None:
        return ()
    if parent['owner_id'] != owner_id:
        raise DelegationError('delegation_store_unavailable')
    links = connection.execute(
        'SELECT * FROM main.agent_delegations WHERE owner_id=? AND workspace_id=? AND trace_id=? '
        'ORDER BY operation_ref LIMIT 17',
        (owner_id, parent['workspace_id'], parent['trace_id'])).fetchall()
    total = connection.execute(
        'SELECT children FROM main.agent_delegation_trace_totals '
        'WHERE owner_id=? AND workspace_id=? AND trace_id=?',
        (owner_id, parent['workspace_id'], parent['trace_id'])).fetchone()
    if len(links) > MAX_CHILDREN or total is None or total[0] != len(links):
        raise DelegationError('delegation_store_unavailable')
    result = []
    for row in links:
        AgentDelegationRepository._release_relationship(connection, row)
        scope = connection.execute(
            'SELECT task_path_json FROM main.agent_delegation_task_scopes WHERE task_ref=?',
            (row['child_task_ref'],)).fetchone()
        path = json.loads(scope[0])
        if parent_task_ref not in path[:-1]:
            continue
        child = connection.execute('SELECT * FROM main.tasks WHERE task_id=?',
            (row['child_task_ref'],)).fetchone()
        if child is None or child['requested_by'] != owner_id:
            raise DelegationError('delegation_store_unavailable')
        actual = row['dispatched_attempt_ref']
        prior = connection.execute(
            'SELECT * FROM main.agent_delegation_cancel_intents WHERE operation_ref=?',
            (row['operation_ref'],)).fetchone()
        token_attempt = actual or row['child_attempt_ref']
        control_token = 'delegation-cancel:' + row['operation_ref'] + ':' + token_attempt
        if prior is not None:
            _validate_cancel_intent(connection, row, child, prior)
            if child['state'] in ('succeeded', 'failed', 'expired'):
                # The child finished after a prior cancellation request. Do
                # not reissue stale process control; retain the reservation
                # because this does not provide final provider usage evidence.
                connection.execute(
                    "UPDATE main.agent_delegation_cancel_intents SET control_required=0,"
                    "state='termination_unknown' WHERE operation_ref=?",
                    (row['operation_ref'],))
                result.append(prior['control_token'])
                continue
            if child['state'] != 'cancelled':
                from hub.domain.task import can_cancel
                if not can_cancel(child['state']):
                    raise DelegationError('delegation_store_unavailable')
                connection.execute("UPDATE main.tasks SET state='cancelled' WHERE task_id=? AND state=?",
                    (row['child_task_ref'], child['state']))
                from hub.infrastructure.task_repository import _audit
                _audit(connection, actor, 'cancel_task', row['child_task_ref'],
                    {'from': child['state']}, now)
                connection.execute(
                    "UPDATE main.agent_delegation_cancel_intents SET child_cancel_event_pending=1,"
                    "control_required=0,state='termination_unknown' WHERE operation_ref=?",
                    (row['operation_ref'],))
            result.append(prior['control_token'])
            continue
        # Completed, expired or independently cancelled children need no new
        # stop command. In particular, never issue a stale attempt control just
        # because the relationship remains in the append-only G history.
        if child['state'] in ('succeeded', 'failed', 'expired', 'cancelled'):
            continue
        from hub.domain.task import can_cancel
        if not can_cancel(child['state']):
            raise DelegationError('delegation_store_unavailable')
        active = (child['state'] in ('leased', 'running')
                  or (child['state'] == 'paused' and actual is not None
                      and child['attempt_id'] == actual))
        if active:
            if actual is None or child['attempt_id'] != actual:
                raise DelegationError('delegation_store_unavailable')
            lease = connection.execute('SELECT task_id FROM main.leases WHERE attempt_id=?',
                (actual,)).fetchone()
            if lease is None or lease[0] != row['child_task_ref']:
                raise DelegationError('delegation_store_unavailable')
        elif actual is not None:
            # A prior dispatched attempt can be unknown after lease expiry or
            # requeue. Fence the current Task, retain the reservation, and do
            # not target that stale attempt from this cancellation.
            active = False
        connection.execute("UPDATE main.tasks SET state='cancelled' WHERE task_id=? AND state=?",
            (row['child_task_ref'], child['state']))
        if connection.execute('SELECT changes()').fetchone()[0] != 1:
            raise DelegationError('delegation_store_unavailable')
        from hub.infrastructure.task_repository import _audit
        _audit(connection, actor, 'cancel_task', row['child_task_ref'],
            {'from': child['state']}, now)
        state = 'control_pending' if active else 'termination_unknown'
        control_required = 1 if active else 0
        if actual is None:
            # The existing original proof remains the only release path. It
            # checks Task state plus the absence of every lease/result/child.
            receipt, _ = AgentDelegationRepository._release_unstarted_in_transaction(
                connection, row['operation_ref'], owner_id=owner_id,
                source_agent_ref=row['source_agent_ref'], parent_task_ref=row['parent_task_ref'],
                source_attempt_ref=row['source_attempt_ref'])
            if receipt is not None:
                state = 'child_cancelled'
        connection.execute(
            'INSERT INTO main.agent_delegation_cancel_intents '
            '(operation_ref,owner_id,parent_task_ref,root_task_ref,child_task_ref,machine_id,'
            'actual_attempt_ref,initial_attempt_ref,control_token,requested_by,control_required,'
            'child_cancel_event_pending,state,command_ref,created_at) '
            'VALUES(?,?,?,?,?,?,?,?,?,?,?,1,?,NULL,?)',
            (row['operation_ref'], owner_id, row['parent_task_ref'], parent_task_ref,
             row['child_task_ref'], child['machine'], actual, row['child_attempt_ref'],
             control_token, actor, control_required, state,
             exact_integer(int(now), code='invalid_delegation_time')))
        result.append(control_token)
    return tuple(result)


def pending_cancel_intents(connection, *, parent_task_ref, owner_id, limit=17):
    if not _cancel_schema_enabled(connection):
        return ()
    if type(limit) is not int or limit < 1 or limit > 17:
        raise DelegationError('delegation_store_unavailable')
    rows = connection.execute(
        "SELECT i.* FROM main.agent_delegation_cancel_intents i "
        "JOIN main.agent_delegation_task_scopes s ON s.task_ref=i.child_task_ref "
        "WHERE i.owner_id=? AND s.owner_id=i.owner_id "
        "AND EXISTS(SELECT 1 FROM json_each(s.task_path_json) p WHERE p.value=? "
        "AND p.key<json_array_length(s.task_path_json)-1) "
        "AND (i.child_cancel_event_pending=1 OR i.state IN "
        "('control_pending','control_failed','unsupported_control','termination_unknown')) "
        "ORDER BY i.operation_ref LIMIT ?",
        (owner_id, parent_task_ref, limit)).fetchall()
    for intent in rows:
        row = connection.execute('SELECT * FROM main.agent_delegations WHERE operation_ref=?',
            (intent['operation_ref'],)).fetchone()
        child = connection.execute('SELECT * FROM main.tasks WHERE task_id=?',
            (intent['child_task_ref'],)).fetchone()
        scope = connection.execute('SELECT task_path_json,owner_id FROM main.agent_delegation_task_scopes '
            'WHERE task_ref=?', (intent['child_task_ref'],)).fetchone()
        if row is None or child is None or scope is None or scope['owner_id'] != owner_id:
            raise DelegationError('delegation_store_unavailable')
        _validate_cancel_intent(connection, row, child, intent)
        try:
            path = json.loads(scope['task_path_json'])
        except (TypeError, ValueError, json.JSONDecodeError):
            raise DelegationError('delegation_store_unavailable') from None
        if parent_task_ref not in path[:-1]:
            raise DelegationError('delegation_store_unavailable')
    return tuple(dict(row) for row in rows)


def finish_cancel_intent(connection, *, operation_ref, owner_id, state, command_ref=None):
    if not _cancel_schema_enabled(connection) or state not in {
            'child_cancelled', 'control_pending', 'control_failed',
            'unsupported_control', 'termination_unknown'}:
        raise DelegationError('delegation_store_unavailable')
    if command_ref is not None:
        opaque_reference(command_ref, code='delegation_store_unavailable')
    changed = connection.execute(
        'UPDATE main.agent_delegation_cancel_intents SET state=?,command_ref=coalesce(command_ref,?) '
        "WHERE operation_ref=? AND owner_id=? AND state!='child_cancelled' "
        'AND (command_ref IS NULL OR ? IS NULL OR command_ref=?)',
        (state, command_ref, operation_ref, owner_id, command_ref, command_ref)).rowcount
    return changed == 1


def acknowledge_child_cancel_event(connection, *, operation_ref, owner_id):
    if not _cancel_schema_enabled(connection):
        raise DelegationError('delegation_store_unavailable')
    return connection.execute(
        'UPDATE main.agent_delegation_cancel_intents SET child_cancel_event_pending=0 '
        'WHERE operation_ref=? AND owner_id=? AND child_cancel_event_pending=1',
        (operation_ref, owner_id)).rowcount == 1


def _json(value: object) -> str:
    return canonical_json(list(value) if type(value) is tuple else value).decode('utf-8')


def _iso(now: int) -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))


@dataclass(frozen=True, slots=True)
class DelegationSource:
    """Source-bound original Task identity; deliberately has no public parser."""

    owner_id: str
    agent_ref: str
    task_ref: str
    attempt_ref: str

    def __post_init__(self) -> None:
        principal_reference(self.owner_id)
        for field in ('agent_ref', 'task_ref', 'attempt_ref'):
            opaque_reference(getattr(self, field))


@dataclass(frozen=True, slots=True)
class DelegationAgentRegistration:
    """Trusted registration facts, not arbitrary model launch arguments."""

    agent_ref: str
    owner_id: str
    workspace_id: str
    kind: str
    revision: int
    machine: str
    agent_type: str
    project: str
    provider_account_id: str | None = None
    active: bool = True

    def __post_init__(self) -> None:
        RegisteredDelegationTarget(self.agent_ref, self.owner_id, self.workspace_id, self.kind, self.revision)
        if type(self.active) is not bool:
            raise DelegationError('invalid_delegation_registration')
        try:
            validate_task_input({'machine': self.machine, 'agent_type': self.agent_type,
                'project': self.project, 'instruction': 'registration', 'provider_account_id': self.provider_account_id})
        except ValueError as exc:
            raise DelegationError('invalid_delegation_registration') from exc

    def target(self) -> RegisteredDelegationTarget:
        return RegisteredDelegationTarget(self.agent_ref, self.owner_id, self.workspace_id, self.kind, self.revision)


@dataclass(frozen=True, slots=True)
class DelegationTaskReceipt:
    """Bounded relationship metadata; no instruction, raw token or grant."""

    operation_ref: str
    trace_id: str
    parent_task_ref: str
    child_task_ref: str
    child_attempt_ref: str
    delivery_channel: str = 'task'


@dataclass(frozen=True, slots=True)
class DispatchAuthorityObservation:
    """A bounded read of the original Task dispatch fence.

    This is deliberately an observation, not a permit.  A linked delegation
    can have valid grant/scope/reservation authority and still report
    ``execution_supported=False`` while the production implementation catalog
    is empty.  The observation contains no caller capability, provider data,
    usage estimate or lease writer handle.
    """

    task_ref: str
    operation_ref: str | None
    delegated: bool
    authority_valid: bool
    execution_supported: bool
    dispatch_allowed: bool
    reason_code: str
    reservation_held: bool
    attempt_ref: str | None
    dispatched_attempt_ref: str | None

    def __post_init__(self) -> None:
        code = 'invalid_delegation_authority_observation'
        try:
            opaque_reference(self.task_ref, code=code)
            if self.operation_ref is not None:
                opaque_reference(self.operation_ref, code=code)
            if self.attempt_ref is not None:
                opaque_reference(self.attempt_ref, code=code)
            if self.dispatched_attempt_ref is not None:
                opaque_reference(self.dispatched_attempt_ref, code=code)
            opaque_reference(self.reason_code, code=code)
        except DelegationError:
            raise DelegationError(code) from None
        if any(type(value) is not bool for value in (
                self.delegated, self.authority_valid, self.execution_supported,
                self.dispatch_allowed, self.reservation_held)):
            raise DelegationError(code)
        if self.execution_supported or self.dispatch_allowed:
            raise DelegationError(code)
        # A non-delegated snapshot may still expose the persisted Task attempt
        # as an observation fact (for example, when a caller supplied a
        # forged/stale snapshot).  It must never be promoted to delegation
        # authority: operation, reservation, execution, and dispatch remain
        # absent/false.  Historical attempt identity is useful for audit and
        # does not create a permit or lifecycle handle.
        if not self.delegated and (self.operation_ref is not None or self.reservation_held):
            raise DelegationError(code)
        if self.delegated and self.operation_ref is None:
            raise DelegationError(code)


class _OwnedConnection(sqlite3.Connection):
    _callback_scope = False
    _callback_violation = False

    def _ownership(self) -> None:
        if self._callback_scope:
            self._callback_violation = True
            raise DelegationError('delegation_task_atomicity_unavailable')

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
        if name == 'isolation_level':
            self._ownership()
        super().__setattr__(name, value)


@contextmanager
def _task_insertion(connection: _OwnedConnection) -> Iterator[None]:
    def authorize(action, first, _second, _database, _source):
        if action in (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH,
                sqlite3.SQLITE_ALTER_TABLE) or action in {
                sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_TEMP_INDEX,
                sqlite3.SQLITE_CREATE_TEMP_TABLE, sqlite3.SQLITE_CREATE_TEMP_TRIGGER,
                sqlite3.SQLITE_CREATE_TEMP_VIEW, sqlite3.SQLITE_CREATE_TRIGGER, sqlite3.SQLITE_CREATE_VIEW,
                sqlite3.SQLITE_DROP_INDEX, sqlite3.SQLITE_DROP_TABLE, sqlite3.SQLITE_DROP_TEMP_INDEX,
                sqlite3.SQLITE_DROP_TEMP_TABLE, sqlite3.SQLITE_DROP_TEMP_TRIGGER,
                sqlite3.SQLITE_DROP_TEMP_VIEW, sqlite3.SQLITE_DROP_TRIGGER, sqlite3.SQLITE_DROP_VIEW}:
            connection._callback_violation = True
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_PRAGMA and (first not in ('database_list', 'foreign_keys') or _second is not None):
            connection._callback_violation = True
            return sqlite3.SQLITE_DENY
        if action in (sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE) or (
                action == sqlite3.SQLITE_INSERT and first not in ('tasks', 'audit')):
            connection._callback_violation = True
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    connection.set_authorizer(authorize)
    connection._callback_scope, connection._callback_violation = True, False
    try:
        yield
        if connection._callback_violation:
            raise DelegationError('delegation_task_atomicity_unavailable')
    except BaseException:
        if connection._callback_violation:
            raise DelegationError('delegation_task_atomicity_unavailable') from None
        raise
    finally:
        connection._callback_scope = False
        connection.set_authorizer(None)


class AgentDelegationRepository:
    """G2a storage foundation; construction performs no I/O or migration."""

    def __init__(self, db_path, *, clock=time.time):
        self.db_path, self.clock = Path(db_path), clock
        # Transaction ownership only; Python objects are not an authentication
        # boundary. Runner authority still comes from original credentials/SQL.
        self._transaction_owner = object()

    def _now(self) -> int:
        value = self.clock()
        if type(value) not in (int, float) or not 0 <= value <= MAX_SAFE_INTEGER:
            raise DelegationError('invalid_delegation_time')
        return exact_integer(int(value), code='invalid_delegation_time')

    def _connect(self, *, read_only=False):
        if self.db_path.is_symlink() or not self.db_path.is_file():
            raise DelegationError('delegation_store_unavailable')
        connection = sqlite3.connect(self.db_path.resolve().as_uri() + ('?mode=ro' if read_only else '?mode=rw'),
            uri=True, timeout=10, isolation_level=None, factory=_OwnedConnection)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA foreign_keys=ON')
            if read_only:
                connection.execute('PRAGMA query_only=ON')
            return connection
        except BaseException:
            connection.close()
            raise

    @contextmanager
    def _transaction(self, *, read_only=False):
        try:
            with closing(self._connect(read_only=read_only)) as connection:
                connection.execute('BEGIN' if read_only else 'BEGIN IMMEDIATE')
                try:
                    inspect_delegation_schema(connection)
                    connection._delegation_owner = self._transaction_owner
                    connection._delegation_writable = not read_only
                    yield connection
                    connection.execute('ROLLBACK' if read_only else 'COMMIT')
                except BaseException:
                    if connection.in_transaction:
                        connection.execute('ROLLBACK')
                    raise
                finally:
                    connection._delegation_owner = None
        except sqlite3.Error:
            raise DelegationError('delegation_store_unavailable') from None

    def _participating_connection(self, connection):
        """Require this repository's live original writer, without taking ownership."""
        try:
            valid = (type(connection) is _OwnedConnection
                and getattr(connection, '_delegation_owner', None) is self._transaction_owner
                and getattr(connection, '_delegation_writable', False) is True
                and connection.in_transaction and connection.isolation_level is None
                and connection.row_factory is sqlite3.Row)
            if valid:
                databases = connection.execute('PRAGMA database_list').fetchall()
                mains = [row[2] for row in databases if row[1] == 'main']
                valid = (len(mains) == 1 and bool(mains[0])
                    and all(row[1] in ('main', 'temp') for row in databases)
                    and Path(mains[0]).resolve() == self.db_path.resolve()
                    and connection.execute('PRAGMA foreign_keys').fetchone()[0] == 1)
        except (sqlite3.Error, OSError, TypeError, ValueError):
            valid = False
        if not valid:
            raise DelegationError('delegation_task_atomicity_unavailable')
        return connection

    def _read_participating_connection(self, connection):
        """Require a caller-owned, read-only transaction on this Task DB.

        The observation seam intentionally accepts a connection owned by the
        caller.  It never commits, rolls back, closes, changes pragmas or
        installs an authorizer.  ``query_only`` and the foreign-key/database
        attachment checks make the read boundary explicit even for a raw
        sqlite3 handle supplied by another component.
        """
        try:
            valid_type = type(connection) in (sqlite3.Connection, _OwnedConnection)
            valid = (valid_type and connection.in_transaction
                and connection.isolation_level is None
                and connection.row_factory is sqlite3.Row)
            if valid:
                databases = connection.execute('PRAGMA database_list').fetchall()
                mains = [row[2] for row in databases if row[1] == 'main']
                foreign_keys = connection.execute('PRAGMA foreign_keys').fetchone()
                query_only = connection.execute('PRAGMA query_only').fetchone()
                temp_objects = connection.execute(
                    "SELECT count(*) FROM temp.sqlite_master"
                ).fetchone()
                valid = (len(mains) == 1 and bool(mains[0])
                    and all(row[1] in ('main', 'temp') for row in databases)
                    and Path(mains[0]).resolve() == self.db_path.resolve()
                    and foreign_keys is not None and foreign_keys[0] == 1
                    and query_only is not None and query_only[0] == 1
                    and temp_objects is not None and temp_objects[0] == 0)
        except (sqlite3.Error, OSError, TypeError, ValueError):
            valid = False
        if not valid:
            raise DelegationError('delegation_task_atomicity_unavailable')
        return connection

    def _runner_source(self, connection, *, machine, attempt_ref, nonce, now):
        """Derive source from the original current Task/lease, never a model DTO."""
        self._participating_connection(connection)
        opaque_reference(attempt_ref, code='delegation_source_unavailable')
        opaque_reference(nonce, code='delegation_source_unavailable')
        if type(machine) is not str or not machine or len(machine) > 64:
            raise DelegationError('delegation_source_unavailable')
        row = connection.execute('SELECT t.*,l.nonce AS lease_nonce,l.expires_at AS lease_expires_at '
            'FROM leases l JOIN tasks t ON t.task_id=l.task_id WHERE l.attempt_id=? AND t.attempt_id=? '
            'AND t.machine=?', (attempt_ref, attempt_ref, machine)).fetchone()
        if (row is None or row['state'] not in LEASE_HOLDING_STATES or row['expires_at'] <= _iso(now)
                or row['lease_expires_at'] <= _iso(now) or type(row['lease_nonce']) is not str
                or not row['lease_nonce'].isascii() or len(row['lease_nonce']) > 128
                or not hmac.compare_digest(row['lease_nonce'], nonce)):
            raise DelegationError('delegation_source_unavailable')
        scope = connection.execute('SELECT * FROM agent_delegation_task_scopes WHERE task_ref=?',
            (row['task_id'],)).fetchone()
        if scope is None or scope['owner_id'] != row['requested_by']:
            raise DelegationError('delegation_source_unavailable')
        source = DelegationSource(row['requested_by'], scope['agent_ref'], row['task_id'], attempt_ref)
        context, task_path = self._context(connection, source, now=now, for_submission=True)
        if not context.source_authorized or context.parent_cancelled:
            raise DelegationError('delegation_source_unavailable')
        incoming = connection.execute('SELECT owner_id,child_task_ref,parent_task_ref,dispatched_attempt_ref,'
            'trace_id,path_json,delivery_channel FROM agent_delegations WHERE child_task_ref=?',
            (source.task_ref,)).fetchone()
        if incoming is None:
            # Only a trusted original root initializer can produce a root
            # scope. A missing delegated-child link is never promoted to root.
            if len(task_path) != 1 or (row['client_token'] or '').startswith('delegation_'):
                raise DelegationError('delegation_source_unavailable')
        elif (len(task_path) < 2 or incoming['owner_id'] != source.owner_id
                or incoming['parent_task_ref'] != task_path[-2] or incoming['trace_id'] != context.trace_id
                or incoming['path_json'] != scope['agent_path_json'] or incoming['delivery_channel'] != 'task'
                or incoming['dispatched_attempt_ref'] != attempt_ref):
            raise DelegationError('delegation_source_unavailable')
        return source

    @contextmanager
    def _runner_transaction(self, *, machine, attempt_ref, nonce):
        """Hold one original Task writer through both source checks and commit."""
        with self._transaction() as connection:
            source = self._runner_source(connection, machine=machine, attempt_ref=attempt_ref,
                nonce=nonce, now=self._now())
            yield connection, source
            final = self._runner_source(connection, machine=machine, attempt_ref=attempt_ref,
                nonce=nonce, now=self._now())
            if final != source:
                raise DelegationError('delegation_source_unavailable')

    def _backup(self, destination, connection):
        target = Path(destination)
        if target.exists() or target.is_symlink():
            raise DelegationError('delegation_backup_unavailable')
        try:
            target.mkdir(parents=True, exist_ok=False)
            backup = target / 'fleet.db'
            with closing(self._connect(read_only=True)) as source, closing(sqlite3.connect(backup)) as saved:
                source.backup(saved)
                if saved.execute('PRAGMA integrity_check').fetchall() != [('ok',)] or saved.execute('PRAGMA foreign_key_check').fetchall():
                    raise DelegationError('delegation_backup_invalid')
                saved.commit()
            digest = hashlib.sha256()
            with backup.open('rb') as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b''):
                    digest.update(block)
            manifest = {'schema': 'taskdb_agent_delegation_v1', 'source': str(self.db_path.resolve()),
                'created_at': _iso(self._now()), 'database': 'fleet.db', 'size': backup.stat().st_size,
                'sha256': digest.hexdigest(), 'integrity_check': 'ok', 'foreign_key_check': [],
                'delegation_schema_before': dict(connection.execute(
                    "SELECT key,value FROM task_repository_meta WHERE key GLOB 'agent_delegation_*'")),
                'tables': [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]}
            (target / 'manifest.json').write_text(_json(manifest) + '\n', encoding='utf-8')
            for path in (backup, target / 'manifest.json'):
                with path.open('rb') as stream:
                    os.fsync(stream.fileno())
            descriptor = os.open(target, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except DelegationError:
            raise
        except (OSError, sqlite3.Error):
            raise DelegationError('delegation_backup_unavailable') from None

    def migrate(self, *, enabled=False, backup_root=None):
        if type(enabled) is not bool:
            raise DelegationError('invalid_delegation_migration_gate')
        if not enabled:
            if self.db_path.exists() or self.db_path.is_symlink():
                try:
                    with closing(self._connect(read_only=True)) as connection:
                        inspect_delegation_schema(connection, allow_missing=True)
                except sqlite3.Error:
                    raise DelegationError('delegation_store_unavailable') from None
            return False
        try:
            with closing(self._connect()) as connection:
                connection.execute('BEGIN IMMEDIATE')
                try:
                    if inspect_delegation_schema(connection, allow_missing=True):
                        connection.execute('ROLLBACK')
                        return False
                    # Only a fully initialized current Task store is eligible.
                    SqliteTaskRepository._validate_account_schema(connection)
                    if (connection.execute('PRAGMA integrity_check').fetchall()[0][0] != 'ok'
                            or connection.execute('PRAGMA foreign_key_check').fetchall()):
                        raise DelegationError('delegation_store_unavailable')
                    if backup_root is None:
                        raise DelegationError('delegation_backup_required')
                    self._backup(backup_root, connection)
                    for _, _, sql in DELEGATION_OBJECTS:
                        connection.execute(sql)
                    connection.executemany('INSERT INTO task_repository_meta(key,value) VALUES(?,?)', DELEGATION_SCHEMA.items())
                    inspect_delegation_schema(connection)
                    if connection.execute('PRAGMA foreign_key_check').fetchall():
                        raise DelegationError('delegation_store_unavailable')
                    connection.execute('COMMIT')
                    return True
                except BaseException:
                    if connection.in_transaction:
                        connection.execute('ROLLBACK')
                    raise
        except sqlite3.Error:
            raise DelegationError('delegation_store_unavailable') from None

    def migrate_cancel_fanout(self, *, enabled=False, backup_root=None):
        """Explicit whole-TaskDB backed v1→v2 upgrade; startup never calls it."""
        if type(enabled) is not bool:
            raise DelegationError('invalid_delegation_migration_gate')
        try:
            with closing(self._connect(read_only=not enabled)) as connection:
                connection.execute('BEGIN IMMEDIATE' if enabled else 'BEGIN')
                try:
                    installed = has_cancel_fanout_schema(connection)
                    if not enabled or installed:
                        connection.execute('ROLLBACK')
                        return False
                    inspect_delegation_schema(connection)
                    if backup_root is None:
                        raise DelegationError('delegation_backup_required')
                    if (connection.execute('PRAGMA integrity_check').fetchone()[0] != 'ok'
                            or connection.execute('PRAGMA foreign_key_check').fetchall()):
                        raise DelegationError('delegation_store_unavailable')
                    self._backup(backup_root, connection)
                    for _, _, sql in DELEGATION_CANCEL_OBJECTS:
                        connection.execute(sql)
                    connection.executemany('UPDATE task_repository_meta SET value=? WHERE key=?',
                        ((value, key) for key, value in DELEGATION_CANCEL_SCHEMA.items()))
                    if not has_cancel_fanout_schema(connection):
                        raise DelegationError('delegation_schema_unsupported')
                    if connection.execute('PRAGMA foreign_key_check').fetchall():
                        raise DelegationError('delegation_store_unavailable')
                    connection.execute('COMMIT')
                    return True
                except BaseException:
                    if connection.in_transaction:
                        connection.execute('ROLLBACK')
                    raise
        except sqlite3.Error:
            raise DelegationError('delegation_store_unavailable') from None

    @staticmethod
    def _agent(connection, owner_id, agent_ref) -> DelegationAgentRegistration:
        row = connection.execute('SELECT * FROM agent_delegation_agents WHERE owner_id=? AND agent_ref=?',
            (owner_id, agent_ref)).fetchone()
        if row is None:
            raise DelegationError('delegation_forbidden')
        if type(row['active']) is not int or row['active'] not in (0, 1):
            raise DelegationError('delegation_store_unavailable')
        try:
            return DelegationAgentRegistration(**{key: row[key] for key in (
                'agent_ref', 'owner_id', 'workspace_id', 'kind', 'revision', 'machine', 'agent_type',
                'project', 'provider_account_id')}, active=bool(row['active']))
        except (ValueError, TypeError, KeyError):
            raise DelegationError('delegation_store_unavailable') from None

    def register_agent(self, registration: DelegationAgentRegistration, *, expected_revision=None):
        """Internal CAS registration; future composition must verify its source."""
        if type(registration) is not DelegationAgentRegistration:
            raise DelegationError('invalid_delegation_registration')
        if expected_revision is not None:
            exact_integer(expected_revision, minimum=1)
        with self._transaction() as connection:
            old = connection.execute('SELECT revision FROM agent_delegation_agents WHERE owner_id=? AND agent_ref=?',
                (registration.owner_id, registration.agent_ref)).fetchone()
            if old is None:
                if expected_revision is not None or registration.revision != 1:
                    raise DelegationError('delegation_registration_conflict')
            else:
                current = self._agent(connection, registration.owner_id, registration.agent_ref)
                if current == registration:
                    return False
                if expected_revision != old['revision'] or registration.revision != expected_revision + 1:
                    raise DelegationError('delegation_registration_conflict')
            connection.execute('INSERT INTO agent_delegation_agents VALUES(?,?,?,?,?,?,?,?,?,?) '
                'ON CONFLICT(owner_id,agent_ref) DO UPDATE SET workspace_id=excluded.workspace_id,kind=excluded.kind,'
                'revision=excluded.revision,active=excluded.active,machine=excluded.machine,agent_type=excluded.agent_type,'
                'project=excluded.project,provider_account_id=excluded.provider_account_id',
                (registration.owner_id, registration.agent_ref, registration.workspace_id, registration.kind,
                 registration.revision, int(registration.active), registration.machine, registration.agent_type,
                 registration.project, registration.provider_account_id))
            return True

    @staticmethod
    def _task_matches(task, registration):
        return task is not None and (task['requested_by'], task['machine'], task['agent_type'], task['project'],
            task['provider_account_id']) == (registration.owner_id, registration.machine,
            registration.agent_type, registration.project, registration.provider_account_id)

    @staticmethod
    def _account(connection, source):
        row = connection.execute('SELECT * FROM agent_delegation_budget_accounts WHERE task_ref=? AND owner_id=?',
            (source.task_ref, source.owner_id)).fetchone()
        if row is None:
            raise DelegationError('delegation_budget_required')
        try:
            values = {kind: DelegationBudget(*(row[kind + '_' + dimension] for dimension in _DIMENSIONS))
                for kind in ('limit', 'held', 'spent')}
            available = DelegationBudget(*(getattr(values['limit'], 'max_' + name)
                - getattr(values['held'], 'max_' + name) - getattr(values['spent'], 'max_' + name)
                for name in ('tokens', 'model_requests', 'active_seconds')))
            return row, values, available
        except (ValueError, TypeError, KeyError):
            raise DelegationError('delegation_store_unavailable') from None

    @staticmethod
    def _source(source):
        if type(source) is not DelegationSource:
            raise DelegationError('invalid_delegation_source')

    @classmethod
    def _scope(cls, connection, source):
        cls._source(source)
        row = connection.execute('SELECT * FROM agent_delegation_task_scopes WHERE task_ref=? AND owner_id=? AND agent_ref=?',
            (source.task_ref, source.owner_id, source.agent_ref)).fetchone()
        if row is None:
            raise DelegationError('delegation_forbidden')
        return row

    @classmethod
    def _source_attempt_binding(cls, connection, source, *, scope=None):
        """Bind even receipt-first reads to this exact original Task attempt."""
        scope = scope or cls._scope(connection, source)
        task = connection.execute('SELECT requested_by,attempt_id FROM tasks WHERE task_id=?',
            (source.task_ref,)).fetchone()
        if task is None or (task['requested_by'], task['attempt_id']) != (source.owner_id, source.attempt_ref):
            raise DelegationError('delegation_forbidden')
        return scope

    def initialize_root(self, source: DelegationSource, *, workspace_id, trace_id, budget: DelegationBudget):
        """Bind one original Task to a finite immutable trusted root allowance."""
        self._source(source)
        opaque_reference(workspace_id)
        opaque_reference(trace_id)
        if type(budget) is not DelegationBudget:
            raise DelegationError('invalid_delegation_budget')
        with self._transaction() as connection:
            registration = self._agent(connection, source.owner_id, source.agent_ref)
            task = connection.execute('SELECT * FROM tasks WHERE task_id=?', (source.task_ref,)).fetchone()
            if (not registration.active or registration.kind != 'task' or registration.workspace_id != workspace_id
                    or not self._task_matches(task, registration) or task['attempt_id'] != source.attempt_ref):
                raise DelegationError('delegation_forbidden')
            prior = connection.execute('SELECT * FROM agent_delegation_task_scopes WHERE task_ref=?', (source.task_ref,)).fetchone()
            if prior is not None:
                if (prior['owner_id'], prior['agent_ref'], prior['workspace_id'], prior['trace_id'],
                        prior['agent_path_json'], prior['task_path_json'], prior['source_revision']) != (
                        source.owner_id, source.agent_ref, workspace_id, trace_id, _json([source.agent_ref]),
                        _json([source.task_ref]), registration.revision):
                    raise DelegationError('delegation_root_conflict')
                _, values, _ = self._account(connection, source)
                if values['limit'] != budget:
                    raise DelegationError('delegation_root_conflict')
                return False
            if connection.execute('SELECT 1 FROM agent_delegation_trace_totals WHERE owner_id=? AND workspace_id=? AND trace_id=?',
                    (source.owner_id, workspace_id, trace_id)).fetchone():
                raise DelegationError('delegation_root_conflict')
            connection.execute('INSERT INTO agent_delegation_trace_totals VALUES(?,?,?,0)', (source.owner_id, workspace_id, trace_id))
            self._insert_scope(connection, source.task_ref, source.owner_id, source.agent_ref, workspace_id, trace_id,
                (source.agent_ref,), (source.task_ref,), registration.revision, budget)
            return True

    @staticmethod
    def _insert_scope(connection, task_ref, owner_id, agent_ref, workspace_id, trace_id, path, task_path, revision, budget):
        connection.execute('INSERT INTO agent_delegation_task_scopes VALUES(?,?,?,?,?,?,?,?)',
            (task_ref, owner_id, agent_ref, workspace_id, trace_id, _json(path), _json(task_path), revision))
        connection.execute('INSERT INTO agent_delegation_budget_accounts VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (task_ref, owner_id, budget.max_tokens, budget.max_model_requests, budget.max_active_seconds, 0, 0, 0, 0, 0, 0))

    @staticmethod
    def _grant_value(row):
        try:
            return DelegationGrant(*(row[key] for key in ('grant_id', 'owner_id', 'source_agent_ref', 'target_agent_ref',
                'workspace_scope', 'allowed_operation', 'revision', 'expires_at')))
        except (ValueError, TypeError, KeyError):
            raise DelegationError('delegation_store_unavailable') from None

    def put_grant(self, grant: DelegationGrant, *, expected_revision=None):
        if type(grant) is not DelegationGrant:
            raise DelegationError('invalid_delegation_authority')
        if expected_revision is not None:
            exact_integer(expected_revision, minimum=1)
        with self._transaction() as connection:
            for agent_ref in (grant.source_agent_ref, grant.target_agent_ref):
                registration = self._agent(connection, grant.owner_id, agent_ref)
                if not registration.active or registration.workspace_id != grant.workspace_scope:
                    raise DelegationError('delegation_forbidden')
            row = connection.execute('SELECT * FROM agent_delegation_grants WHERE owner_id=? AND grant_id=?',
                (grant.owner_id, grant.grant_id)).fetchone()
            if row is None:
                if expected_revision is not None or grant.revision != 1:
                    raise DelegationError('delegation_grant_conflict')
            else:
                if self._grant_value(row) == grant and row['revoked'] == 0:
                    return False
                if expected_revision != row['revision'] or grant.revision != expected_revision + 1:
                    raise DelegationError('delegation_grant_conflict')
                if (grant.source_agent_ref, grant.target_agent_ref, grant.workspace_scope, grant.allowed_operation) != (
                        row['source_agent_ref'], row['target_agent_ref'], row['workspace_scope'], row['allowed_operation']):
                    raise DelegationError('delegation_grant_conflict')
            connection.execute('INSERT INTO agent_delegation_grants VALUES(?,?,?,?,?,?,?,?,0) '
                'ON CONFLICT(owner_id,grant_id) DO UPDATE SET revision=excluded.revision,expires_at=excluded.expires_at,revoked=0',
                (grant.owner_id, grant.grant_id, grant.source_agent_ref, grant.target_agent_ref, grant.workspace_scope,
                 grant.allowed_operation, grant.revision, grant.expires_at))
            return True

    def revoke_grant(self, owner_id, grant_id, *, expected_revision):
        principal_reference(owner_id)
        opaque_reference(grant_id)
        exact_integer(expected_revision, minimum=1)
        with self._transaction() as connection:
            row = connection.execute('SELECT revision,revoked FROM agent_delegation_grants WHERE owner_id=? AND grant_id=?',
                (owner_id, grant_id)).fetchone()
            if row is None or row['revision'] != expected_revision or expected_revision == MAX_SAFE_INTEGER:
                raise DelegationError('delegation_grant_conflict')
            if row['revoked']:
                return False
            connection.execute('UPDATE agent_delegation_grants SET revision=revision+1,revoked=1 WHERE owner_id=? AND grant_id=? AND revision=?',
                (owner_id, grant_id, expected_revision))
            return True

    @classmethod
    def _context(cls, connection, source, *, now, for_submission=False):
        scope = cls._scope(connection, source)
        registration = cls._agent(connection, source.owner_id, source.agent_ref)
        task = connection.execute('SELECT * FROM tasks WHERE task_id=?', (source.task_ref,)).fetchone()
        try:
            path, task_path = json.loads(scope['agent_path_json']), json.loads(scope['task_path_json'])
            if (type(path) is not list or type(task_path) is not list or len(path) != len(task_path)
                    or not 1 <= len(path) <= MAX_DEPTH + 1 or task_path[-1] != source.task_ref
                    or any(type(value) is not str for value in (*path, *task_path))
                    or len(set(task_path)) != len(task_path)):
                raise ValueError()
            for value in task_path:
                opaque_reference(value)
            ancestor_rows = [connection.execute('SELECT task_id,requested_by,state FROM tasks WHERE task_id=?', (task_ref,)).fetchone()
                for task_ref in task_path]
            if any(row is None or row['requested_by'] != source.owner_id for row in ancestor_rows):
                raise ValueError()
            total = connection.execute('SELECT children FROM agent_delegation_trace_totals WHERE owner_id=? AND workspace_id=? AND trace_id=?',
                (source.owner_id, scope['workspace_id'], scope['trace_id'])).fetchone()
            if total is None:
                raise ValueError()
            if path != [connection.execute('SELECT agent_ref FROM agent_delegation_task_scopes WHERE task_ref=?',
                    (task_ref,)).fetchone()[0] for task_ref in task_path]:
                raise ValueError()
            for index in range(len(task_path) - 1):
                link = connection.execute('SELECT owner_id,source_agent_ref,parent_task_ref,child_task_ref,trace_id,path_json '
                    'FROM agent_delegations WHERE parent_task_ref=? AND child_task_ref=?',
                    (task_path[index], task_path[index + 1])).fetchone()
                if (link is None or (link['owner_id'], link['source_agent_ref'], link['trace_id'], link['path_json']) !=
                        (source.owner_id, path[index], scope['trace_id'], _json(path[:index + 2]))):
                    raise ValueError()
            _, _, available = cls._account(connection, source)
            authorized = (registration.active and registration.kind == 'task'
                and (registration.revision, registration.workspace_id) == (scope['source_revision'], scope['workspace_id'])
                and cls._task_matches(task, registration) and task['attempt_id'] == source.attempt_ref)
            cancelled = any(row['state'] in ('cancelled', 'expired') for row in ancestor_rows)
            if not cancelled and (for_submission or (task is not None and task['state'] in LEASE_HOLDING_STATES)):
                lease = connection.execute('SELECT 1 FROM leases WHERE task_id=? AND attempt_id=? AND expires_at>?',
                    (source.task_ref, source.attempt_ref, _iso(now))).fetchone()
                authorized = authorized and task['state'] in LEASE_HOLDING_STATES and lease is not None
            context = TrustedDelegationContext(source.owner_id, source.agent_ref, scope['workspace_id'], source.task_ref,
                scope['trace_id'], tuple(path), registration.revision, total['children'],
                cancelled, available, bool(authorized))
            return context, tuple(task_path)
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            if isinstance(exc, DelegationError):
                raise
            raise DelegationError('delegation_store_unavailable') from None

    @staticmethod
    def _operation(request, source):
        return 'agd_' + canonical_digest({'owner_id': source.owner_id, 'source_ref': source.agent_ref,
            'parent_task_ref': source.task_ref, 'client_token': request.client_token})

    @staticmethod
    def _request_digest(request, owner_id, workspace_id):
        return canonical_digest({'owner_id': owner_id, 'workspace_id': workspace_id, 'request': request.payload()})

    @staticmethod
    def _receipt(row):
        return DelegationTaskReceipt(row['operation_ref'], row['trace_id'], row['parent_task_ref'],
            row['child_task_ref'], row['child_attempt_ref'])

    @classmethod
    def _original(cls, connection, request, source, scope):
        row = connection.execute('SELECT * FROM agent_delegations WHERE operation_ref=? AND owner_id=? AND source_agent_ref=? AND parent_task_ref=?',
            (cls._operation(request, source), source.owner_id, source.agent_ref, source.task_ref)).fetchone()
        if row is not None and row['request_digest'] != cls._request_digest(request, source.owner_id, scope['workspace_id']):
            raise DelegationError('delegation_submission_conflict')
        return row

    @staticmethod
    def _request_scope(request, source):
        AgentDelegationRepository._source(source)
        if type(request) is not DelegationRequest:
            raise DelegationError('invalid_delegation_request')
        if (request.source_ref, request.parent_task_ref) != (source.agent_ref, source.task_ref):
            raise DelegationError('delegation_forbidden')

    def find_original(self, request: DelegationRequest, *, source: DelegationSource):
        self._request_scope(request, source)
        with self._transaction(read_only=True) as connection:
            scope = self._source_attempt_binding(connection, source)
            row = self._original(connection, request, source, scope)
            return self._receipt(row) if row is not None else None

    def find_original_token(self, client_token, *, source: DelegationSource, connection=None):
        """Read only this source/parent/token receipt; never re-admit or dispatch."""
        self._source(source)
        opaque_reference(client_token)
        if connection is not None:
            return self._original_token(connection=self._participating_connection(connection),
                client_token=client_token, source=source)
        with self._transaction(read_only=True) as owned:
            return self._original_token(connection=owned, client_token=client_token, source=source)

    def _original_token(self, *, connection, client_token, source):
        self._source_attempt_binding(connection, source)
        operation_ref = 'agd_' + canonical_digest({'owner_id': source.owner_id, 'source_ref': source.agent_ref,
            'parent_task_ref': source.task_ref, 'client_token': client_token})
        row = connection.execute('SELECT * FROM agent_delegations WHERE operation_ref=? AND owner_id=? '
            'AND source_agent_ref=? AND parent_task_ref=? AND token_digest=?',
            (operation_ref, source.owner_id, source.agent_ref, source.task_ref,
                hashlib.sha256(client_token.encode('utf-8')).hexdigest())).fetchone()
        return self._receipt(row) if row is not None else None

    def budget(self, source: DelegationSource):
        with self._transaction(read_only=True) as connection:
            self._source_attempt_binding(connection, source)
            return self._account(connection, source)[1]

    def submit_task(self, request: DelegationRequest, *, source: DelegationSource,
                    task_repository: SqliteTaskRepository, connection=None):
        self._request_scope(request, source)
        if type(task_repository) is not SqliteTaskRepository or task_repository.db_path.resolve() != self.db_path.resolve():
            raise DelegationError('delegation_task_atomicity_unavailable')
        if connection is not None:
            owned = self._participating_connection(connection)
            # A caller may catch a participant error and keep its outer
            # transaction. Do not leave a partial budget/trace reservation.
            savepoint = 'delegation_submit_' + uuid.uuid4().hex
            owned.execute('SAVEPOINT ' + savepoint)
            try:
                result = self._submit_task_in_transaction(request, source=source,
                    task_repository=task_repository, connection=owned)
                owned.execute('RELEASE ' + savepoint)
                return result
            except BaseException:
                owned.execute('ROLLBACK TO ' + savepoint)
                owned.execute('RELEASE ' + savepoint)
                raise
        with self._transaction() as owned:
            return self._submit_task_in_transaction(request, source=source, task_repository=task_repository,
                connection=owned)

    def _submit_task_in_transaction(self, request, *, source, task_repository, connection):
        scope = self._source_attempt_binding(connection, source)
        prior = self._original(connection, request, source, scope)
        if prior is not None:
            return self._receipt(prior), False
        now = self._now()
        context, task_path = self._context(connection, source, now=now, for_submission=True)
        target = self._agent(connection, source.owner_id, request.target_ref)
        if not target.active:
            raise DelegationError('delegation_forbidden')
        if target.kind != 'task':
            raise DelegationError('delegation_native_unsupported')
        if request.artifact_refs:
            raise DelegationError('delegation_artifact_authority_required')
        grant_row = connection.execute('SELECT * FROM agent_delegation_grants WHERE owner_id=? AND source_agent_ref=? '
            "AND target_agent_ref=? AND workspace_scope=? AND allowed_operation='delegate'",
            (source.owner_id, source.agent_ref, target.agent_ref, context.workspace_id)).fetchone()
        if grant_row is None:
            raise DelegationError('delegation_grant_required')
        admission = authorize_delegation(request, context=context, target=target.target(),
            grant=self._grant_value(grant_row), revoked=bool(grant_row['revoked']), now=now)
        budget = admission.effective_budget
        changed = connection.execute('UPDATE agent_delegation_budget_accounts SET held_tokens=held_tokens+?,held_requests=held_requests+?,held_seconds=held_seconds+? '
            'WHERE task_ref=? AND owner_id=? AND limit_tokens-spent_tokens-held_tokens>=? AND limit_requests-spent_requests-held_requests>=? '
            'AND limit_seconds-spent_seconds-held_seconds>=?', (budget.max_tokens, budget.max_model_requests, budget.max_active_seconds,
                source.task_ref, source.owner_id, budget.max_tokens, budget.max_model_requests, budget.max_active_seconds)).rowcount
        if changed != 1:
            raise DelegationError('delegation_budget_exceeded')
        if connection.execute('UPDATE agent_delegation_trace_totals SET children=children+1 WHERE owner_id=? AND workspace_id=? AND trace_id=? AND children<?',
                (source.owner_id, context.workspace_id, context.trace_id, MAX_CHILDREN)).rowcount != 1:
            raise DelegationError('delegation_children_exceeded')
        internal_token = 'delegation_' + admission.operation_ref[4:]
        task_values = {'machine': target.machine, 'agent_type': target.agent_type, 'project': target.project,
            'instruction': request.instruction, 'requested_by': source.owner_id, 'client_token': internal_token,
            'provider_account_id': target.provider_account_id}
        with _task_insertion(connection):
            child, created = task_repository.create_task(**task_values, now=now, connection=connection)
        stored = connection.execute('SELECT * FROM tasks WHERE task_id=?', (child.get('task_id'),)).fetchone() if type(child) is dict else None
        if (not created or stored is None or any(stored[key] != value for key, value in task_values.items())
                or stored['state'] != 'queued' or child != dict(stored)):
            raise DelegationError('delegation_task_atomicity_unavailable')
        self._insert_scope(connection, child['task_id'], source.owner_id, target.agent_ref, context.workspace_id,
            context.trace_id, admission.path, (*task_path, child['task_id']), target.revision, budget)
        metadata = request.payload()
        metadata.pop('instruction')
        connection.execute('INSERT INTO agent_delegations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (admission.operation_ref, source.owner_id, source.agent_ref, source.task_ref,
             hashlib.sha256(request.client_token.encode()).hexdigest(), admission.request_digest, _json(metadata),
             admission.grant.snapshot.decode('utf-8'), admission.source_authority_revision, admission.target_authority_revision,
             source.attempt_ref, context.workspace_id, context.trace_id, _json(admission.path), 'task', child['task_id'],
             child['attempt_id'], None, now))
        connection.execute("INSERT INTO agent_delegation_reservations VALUES(?,?,?,?,?,'held',NULL)",
            (admission.operation_ref, source.task_ref, budget.max_tokens, budget.max_model_requests, budget.max_active_seconds))
        row = connection.execute('SELECT * FROM agent_delegations WHERE operation_ref=?', (admission.operation_ref,)).fetchone()
        return self._receipt(row), True

    @classmethod
    def _dispatch_admission(cls, connection, row, task, now):
        source = DelegationSource(row['owner_id'], row['source_agent_ref'], row['parent_task_ref'], row['source_attempt_ref'])
        context, task_path = cls._context(connection, source, now=now)
        target_scope = connection.execute('SELECT * FROM agent_delegation_task_scopes WHERE task_ref=?', (task['task_id'],)).fetchone()
        metadata = json.loads(row['request_metadata_json'])
        request = parse_delegation_request({**metadata, 'instruction': task['instruction']})
        snapshot = json.loads(row['grant_snapshot_json'])
        version = snapshot.pop('schema_version')
        if type(version) is not int or version != 1:
            raise DelegationError('delegation_store_unavailable')
        grant = DelegationGrant(**snapshot)
        target = cls._agent(connection, source.owner_id, request.target_ref)
        current = connection.execute('SELECT * FROM agent_delegation_grants WHERE owner_id=? AND grant_id=?',
            (source.owner_id, grant.grant_id)).fetchone()
        reservation = connection.execute('SELECT * FROM agent_delegation_reservations WHERE operation_ref=?', (row['operation_ref'],)).fetchone()
        if (current is None or reservation is None or reservation['state'] != 'held' or target_scope is None
                or not target.active or not cls._task_matches(task, target)
                or target_scope['owner_id'] != source.owner_id or target_scope['agent_ref'] != target.agent_ref
                or target_scope['workspace_id'] != row['workspace_id'] or target_scope['trace_id'] != row['trace_id']
                or target_scope['agent_path_json'] != row['path_json']
                or target_scope['task_path_json'] != _json((*task_path, task['task_id']))
                or target_scope['source_revision'] != row['target_revision']
                or task['client_token'] != 'delegation_' + row['operation_ref'][4:]
                or task['attempt_id'] != row['child_attempt_ref'] or row['dispatched_attempt_ref'] is not None):
            raise DelegationError('delegation_authority_changed')
        admission = DelegationAdmission(request, grant, request.max_budget, row['trace_id'], tuple(json.loads(row['path_json'])),
            row['source_revision'], row['target_revision'], row['delivery_channel'], row['operation_ref'], row['request_digest'])
        revalidate_delegation(admission, context=context, target=target.target(), current_grant=cls._grant_value(current),
            revoked=bool(current['revoked']), now=now)
        if tuple(reservation[key] for key in _DIMENSIONS) != (
                request.max_budget.max_tokens, request.max_budget.max_model_requests, request.max_budget.max_active_seconds):
            raise DelegationError('delegation_store_unavailable')
        child_source = DelegationSource(source.owner_id, target.agent_ref, task['task_id'], task['attempt_id'])
        if cls._account(connection, child_source)[1]['limit'] != request.max_budget:
            raise DelegationError('delegation_store_unavailable')

    @staticmethod
    def _task_snapshot_matches(provided, stored):
        """Compare only immutable Task identity fields used by the guard."""
        fields = ('task_id', 'client_token', 'machine', 'agent_type', 'project',
            'instruction', 'requested_by', 'state', 'attempt_id', 'created_at',
            'expires_at', 'provider_account_id')
        try:
            return all(type(provided[field]) is type(stored[field])
                and provided[field] == stored[field] for field in fields)
        except (KeyError, IndexError, TypeError):
            return False

    def observe_task_dispatch_authority(self, connection, task, *, now):
        """Read the current G dispatch fence without acquiring execution authority.

        The caller owns ``connection`` and must supply a read-only transaction
        on this repository's original Task database.  The complete current
        authority check is reused, but the result is always fixed-deny because
        no reviewed hard-budget execution implementation is installed.
        """
        connection = self._read_participating_connection(connection)
        try:
            inspect_delegation_schema(connection)
            if type(task) not in (dict, sqlite3.Row):
                raise DelegationError('invalid_delegation_task')
            task_keys = set(task.keys())
            required = {'task_id', 'client_token', 'machine', 'agent_type', 'project',
                'instruction', 'requested_by', 'state', 'attempt_id', 'created_at',
                'expires_at', 'provider_account_id'}
            if required != task_keys:
                raise DelegationError('invalid_delegation_task')
            opaque_reference(task['task_id'], code='invalid_delegation_task')
            exact_integer(now, code='invalid_delegation_time')
            stored = connection.execute('SELECT * FROM tasks WHERE task_id=?',
                (task['task_id'],)).fetchone()
            if stored is None:
                raise DelegationError('delegation_task_not_found')
            if not self._task_snapshot_matches(task, stored):
                row = connection.execute('SELECT operation_ref,dispatched_attempt_ref FROM agent_delegations '
                    'WHERE child_task_ref=?', (task['task_id'],)).fetchone()
                reservation = (connection.execute('SELECT state FROM agent_delegation_reservations '
                    'WHERE operation_ref=?', (row['operation_ref'],)).fetchone()
                    if row is not None else None)
                held = reservation is not None and reservation['state'] == 'held'
                return DispatchAuthorityObservation(task['task_id'],
                    row['operation_ref'] if row is not None else None,
                    row is not None, False, False, False,
                    'delegation_task_snapshot_changed',
                    held, stored['attempt_id'],
                    row['dispatched_attempt_ref'] if row is not None else None)
            row = connection.execute('SELECT * FROM agent_delegations WHERE child_task_ref=?',
                (task['task_id'],)).fetchone()
            if row is None:
                orphan = (task['client_token'] or '').startswith('delegation_')
                return DispatchAuthorityObservation(task['task_id'], None, False,
                    False, False, False,
                    'delegation_reserved_namespace_orphan' if orphan else 'delegation_task_not_delegated',
                    False, None, None)
            reservation = connection.execute('SELECT state FROM agent_delegation_reservations '
                'WHERE operation_ref=?', (row['operation_ref'],)).fetchone()
            held = reservation is not None and reservation['state'] == 'held'
            try:
                self._dispatch_admission(connection, row, stored, now)
            except (DelegationError, ValueError, TypeError, KeyError, IndexError) as exc:
                reason = exc.code if isinstance(exc, DelegationError) else 'delegation_store_unavailable'
                return DispatchAuthorityObservation(task['task_id'], row['operation_ref'], True,
                    False, False, False, reason, held, stored['attempt_id'],
                    row['dispatched_attempt_ref'])
            return DispatchAuthorityObservation(task['task_id'], row['operation_ref'], True,
                True, False, False, 'delegation_execution_unsupported', held,
                stored['attempt_id'], row['dispatched_attempt_ref'])
        except DelegationError:
            raise
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, IndexError):
            raise DelegationError('delegation_store_unavailable') from None

    @classmethod
    def task_dispatch_allowed(cls, connection, task, *, now):
        """Original Task writer only: current G fence, with no second scheduler."""
        if not connection.in_transaction:
            raise DelegationError('delegation_task_atomicity_unavailable')
        row = connection.execute('SELECT * FROM agent_delegations WHERE child_task_ref=?', (task['task_id'],)).fetchone()
        if row is None:
            # A reserved namespace never dispatches without its original link.
            return not (task['client_token'] or '').startswith('delegation_')
        try:
            cls._dispatch_admission(connection, row, task, exact_integer(int(now), code='invalid_delegation_time'))
            # No current Hub implementation enforces all three execution
            # budget axes. Valid authority alone must not start a G child.
            return False
        except (DelegationError, ValueError, TypeError, KeyError, IndexError):
            return False

    @staticmethod
    def record_task_dispatch(connection, task_ref, attempt_ref):
        connection.execute('UPDATE agent_delegations SET dispatched_attempt_ref=? WHERE child_task_ref=? AND dispatched_attempt_ref IS NULL',
            (attempt_ref, task_ref))

    @staticmethod
    def _release_relationship(connection, row):
        """Validate the frozen parent/child path before returning a legacy receipt."""
        try:
            metadata = json.loads(row['request_metadata_json'])
            path = json.loads(row['path_json'])
            parent = connection.execute('SELECT * FROM agent_delegation_task_scopes WHERE task_ref=?',
                (row['parent_task_ref'],)).fetchone()
            child = connection.execute('SELECT * FROM agent_delegation_task_scopes WHERE task_ref=?',
                (row['child_task_ref'],)).fetchone()
            if (type(metadata) is not dict or type(path) is not list or not 2 <= len(path) <= MAX_DEPTH + 1
                    or any(type(item) is not str for item in path) or len(set(path)) != len(path)
                    or parent is None or child is None
                    or (metadata.get('source_ref'), metadata.get('target_ref'), metadata.get('parent_task_ref')) !=
                    (row['source_agent_ref'], path[-1], row['parent_task_ref'])
                    or (parent['owner_id'], parent['agent_ref'], parent['workspace_id'], parent['trace_id'],
                        parent['source_revision'], parent['agent_path_json']) !=
                    (row['owner_id'], row['source_agent_ref'], row['workspace_id'], row['trace_id'],
                        row['source_revision'], _json(path[:-1]))
                    or (child['owner_id'], child['agent_ref'], child['workspace_id'], child['trace_id'],
                        child['source_revision'], child['agent_path_json']) !=
                    (row['owner_id'], path[-1], row['workspace_id'], row['trace_id'], row['target_revision'],
                        _json(path))):
                raise ValueError()
            parent_task_path = json.loads(parent['task_path_json'])
            if (type(parent_task_path) is not list or not parent_task_path or parent_task_path[-1] != row['parent_task_ref']
                    or any(type(item) is not str for item in parent_task_path)
                    or child['task_path_json'] != _json((*parent_task_path, row['child_task_ref']))):
                raise ValueError()
            for index in range(len(parent_task_path) - 1):
                link = connection.execute('SELECT owner_id,source_agent_ref,parent_task_ref,child_task_ref,trace_id,path_json '
                    'FROM agent_delegations WHERE parent_task_ref=? AND child_task_ref=?',
                    (parent_task_path[index], parent_task_path[index + 1])).fetchone()
                if (link is None or (link['owner_id'], link['source_agent_ref'], link['trace_id']) !=
                        (row['owner_id'], path[index], row['trace_id'])
                        or link['path_json'] != _json(path[:index + 2])):
                    raise ValueError()
        except (TypeError, ValueError, KeyError, IndexError, json.JSONDecodeError):
            raise DelegationError('delegation_store_unavailable') from None

    @staticmethod
    def _legacy_release_receipt(row, reservation):
        evidence = 'task_cancelled_unstarted:' + row['child_task_ref'] + ':' + row['child_attempt_ref']
        if (reservation['state'] != 'released' or reservation['evidence_ref'] != evidence
                or row['dispatched_attempt_ref'] is not None):
            raise DelegationError('delegation_store_unavailable')
        try:
            return LegacyReleaseReceipt(row['operation_ref'], row['parent_task_ref'], row['child_task_ref'],
                                        row['child_attempt_ref'], evidence)
        except DelegationError:
            raise DelegationError('delegation_store_unavailable') from None

    @classmethod
    def _release_unstarted_in_transaction(cls, connection, operation_ref, *, owner_id, source_agent_ref,
                                          parent_task_ref, source_attempt_ref):
        row = connection.execute('SELECT * FROM agent_delegations WHERE operation_ref=?', (operation_ref,)).fetchone()
        if row is None:
            raise DelegationError('delegation_not_found')
        if (row['owner_id'], row['source_agent_ref'], row['parent_task_ref'], row['source_attempt_ref']) != (
                owner_id, source_agent_ref, parent_task_ref, source_attempt_ref):
            raise DelegationError('delegation_forbidden')
        cls._release_relationship(connection, row)
        reservation = connection.execute('SELECT * FROM agent_delegation_reservations WHERE operation_ref=?',
            (operation_ref,)).fetchone()
        if reservation is None:
            raise DelegationError('delegation_store_unavailable')
        try:
            budget = tuple(exact_integer(reservation[key], code='delegation_store_unavailable')
                           for key in _DIMENSIONS)
        except DelegationError:
            raise DelegationError('delegation_store_unavailable') from None
        if reservation['state'] == 'released':
            return cls._legacy_release_receipt(row, reservation), False
        if reservation['state'] != 'held' or reservation['evidence_ref'] is not None:
            raise DelegationError('delegation_store_unavailable')
        child = connection.execute('SELECT * FROM tasks WHERE task_id=?', (row['child_task_ref'],)).fetchone()
        consumed = connection.execute('SELECT 1 FROM leases WHERE task_id=? UNION ALL '
            'SELECT 1 FROM results WHERE task_id=? LIMIT 1', (row['child_task_ref'], row['child_task_ref'])).fetchone()
        descendants = connection.execute('SELECT 1 FROM agent_delegations WHERE parent_task_ref=? LIMIT 1',
            (row['child_task_ref'],)).fetchone()
        child_scope = connection.execute('SELECT agent_ref FROM agent_delegation_task_scopes WHERE task_ref=?',
            (row['child_task_ref'],)).fetchone()
        if child_scope is None:
            raise DelegationError('delegation_store_unavailable')
        child_source = DelegationSource(owner_id, child_scope['agent_ref'], row['child_task_ref'], row['child_attempt_ref'])
        _, child_budget, _ = cls._account(connection, child_source)
        reserved = DelegationBudget(*budget)
        if (child is None or child['state'] != 'cancelled' or child['attempt_id'] != row['child_attempt_ref']
                or row['dispatched_attempt_ref'] is not None or consumed is not None or descendants is not None
                or child_budget['limit'] != reserved or child_budget['held'] != _ZERO or child_budget['spent'] != _ZERO):
            return None, False
        changed = connection.execute('UPDATE agent_delegation_budget_accounts SET held_tokens=held_tokens-?, '
            'held_requests=held_requests-?,held_seconds=held_seconds-? WHERE task_ref=? AND owner_id=? '
            'AND held_tokens>=? AND held_requests>=? AND held_seconds>=?',
            (*budget, parent_task_ref, owner_id, *budget)).rowcount
        if changed != 1:
            raise DelegationError('delegation_store_unavailable')
        evidence = 'task_cancelled_unstarted:' + row['child_task_ref'] + ':' + row['child_attempt_ref']
        changed = connection.execute("UPDATE agent_delegation_reservations SET state='released',evidence_ref=? "
            "WHERE operation_ref=? AND state='held' AND evidence_ref IS NULL", (evidence, operation_ref)).rowcount
        if changed != 1:
            raise DelegationError('delegation_store_unavailable')
        released = connection.execute('SELECT * FROM agent_delegation_reservations WHERE operation_ref=?',
            (operation_ref,)).fetchone()
        return cls._legacy_release_receipt(row, released), True

    def release_unstarted_receipt(self, operation_ref, *, source: DelegationSource):
        """Return the stable v1 proved-unstarted receipt without claiming usage."""
        opaque_reference(operation_ref)
        self._source(source)
        with self._transaction() as connection:
            self._scope(connection, source)
            receipt, _changed = self._release_unstarted_in_transaction(connection, operation_ref,
                owner_id=source.owner_id, source_agent_ref=source.agent_ref,
                parent_task_ref=source.task_ref, source_attempt_ref=source.attempt_ref)
            return receipt

    def release_unstarted(self, operation_ref, *, source: DelegationSource):
        """Compatibility boolean: True only for the transaction that releases."""
        opaque_reference(operation_ref)
        self._source(source)
        with self._transaction() as connection:
            self._scope(connection, source)
            _receipt, changed = self._release_unstarted_in_transaction(connection, operation_ref,
                owner_id=source.owner_id, source_agent_ref=source.agent_ref,
                parent_task_ref=source.task_ref, source_attempt_ref=source.attempt_ref)
            return changed

    def release_unstarted_for_retained_attempt(self, operation_ref, *, machine, attempt_ref, nonce):
        """Recover the original unstarted release from its retained runner lease.

        This path deliberately ignores current Task state and lease expiry, but
        binds only the exact source attempt, persisted lease nonce and machine
        that created this reservation. It cannot release dispatched work.
        """
        opaque_reference(operation_ref)
        opaque_reference(attempt_ref, code='delegation_source_unavailable')
        opaque_reference(nonce, code='delegation_source_unavailable')
        if type(machine) is not str or not machine or len(machine) > 64:
            raise DelegationError('delegation_source_unavailable')
        with self._transaction() as connection:
            row = connection.execute('SELECT * FROM agent_delegations WHERE operation_ref=?',
                (operation_ref,)).fetchone()
            if row is None:
                raise DelegationError('delegation_not_found')
            if row['source_attempt_ref'] != attempt_ref:
                raise DelegationError('delegation_source_unavailable')
            lease = connection.execute('SELECT t.requested_by,t.machine,l.nonce FROM leases l '
                'JOIN tasks t ON t.task_id=l.task_id WHERE l.attempt_id=? AND l.task_id=?',
                (attempt_ref, row['parent_task_ref'])).fetchone()
            if (lease is None or lease['requested_by'] != row['owner_id'] or lease['machine'] != machine
                    or type(lease['nonce']) is not str or not hmac.compare_digest(lease['nonce'], nonce)):
                raise DelegationError('delegation_source_unavailable')
            receipt, _changed = self._release_unstarted_in_transaction(connection, operation_ref,
                owner_id=row['owner_id'], source_agent_ref=row['source_agent_ref'],
                parent_task_ref=row['parent_task_ref'], source_attempt_ref=attempt_ref)
            return receipt
