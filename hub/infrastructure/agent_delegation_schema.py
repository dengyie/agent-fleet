"""Strict optional delegation schema in the original Task database.

Inspection is safe with admission disabled. Installation is explicit and the
repository takes an integrity-checked whole-TaskDB prebackup before any DDL.
No global Task schema version or existing Task column is changed here.
"""
from __future__ import annotations

import re
import sqlite3

from fleet_core.delegation import MAX_SAFE_INTEGER, DelegationError

DELEGATION_SCHEMA = {'agent_delegation_schema': '1', 'agent_delegation_min_reader': '1'}
DELEGATION_CANCEL_SCHEMA = {'agent_delegation_schema': '2', 'agent_delegation_min_reader': '2'}


def _integer(name: str, *, maximum: int = MAX_SAFE_INTEGER) -> str:
    return f'{name} INTEGER NOT NULL CHECK(typeof({name})=\'integer\' AND {name} BETWEEN 0 AND {maximum})'


_BUDGET_COLUMNS = ','.join(_integer(prefix + dimension)
    for prefix in ('limit_', 'held_', 'spent_') for dimension in ('tokens', 'requests', 'seconds'))
_BUDGET_CHECKS = ','.join(f'CHECK(held_{dimension}<=limit_{dimension}-spent_{dimension})'
    for dimension in ('tokens', 'requests', 'seconds'))
DELEGATION_OBJECTS = (
    ('table', 'agent_delegation_agents', """CREATE TABLE agent_delegation_agents (
        owner_id TEXT NOT NULL, agent_ref TEXT NOT NULL, workspace_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('task','native')),
        revision INTEGER NOT NULL CHECK(typeof(revision)='integer' AND revision BETWEEN 1 AND 9007199254740991),
        active INTEGER NOT NULL CHECK(active IN (0,1)), machine TEXT NOT NULL,
        agent_type TEXT NOT NULL, project TEXT NOT NULL, provider_account_id TEXT,
        PRIMARY KEY(owner_id,agent_ref))"""),
    ('table', 'agent_delegation_grants', """CREATE TABLE agent_delegation_grants (
        owner_id TEXT NOT NULL, grant_id TEXT NOT NULL,
        source_agent_ref TEXT NOT NULL, target_agent_ref TEXT NOT NULL, workspace_scope TEXT NOT NULL,
        allowed_operation TEXT NOT NULL CHECK(allowed_operation='delegate'),
        revision INTEGER NOT NULL CHECK(typeof(revision)='integer' AND revision BETWEEN 1 AND 9007199254740991),
        expires_at INTEGER NOT NULL CHECK(typeof(expires_at)='integer' AND expires_at BETWEEN 1 AND 9007199254740991),
        revoked INTEGER NOT NULL CHECK(revoked IN (0,1)), PRIMARY KEY(owner_id,grant_id),
        UNIQUE(owner_id,source_agent_ref,target_agent_ref,workspace_scope,allowed_operation),
        FOREIGN KEY(owner_id,source_agent_ref) REFERENCES agent_delegation_agents(owner_id,agent_ref),
        FOREIGN KEY(owner_id,target_agent_ref) REFERENCES agent_delegation_agents(owner_id,agent_ref))"""),
    ('table', 'agent_delegation_trace_totals', """CREATE TABLE agent_delegation_trace_totals (
        owner_id TEXT NOT NULL, workspace_id TEXT NOT NULL, trace_id TEXT NOT NULL,
        children INTEGER NOT NULL CHECK(typeof(children)='integer' AND children BETWEEN 0 AND 16),
        PRIMARY KEY(owner_id,workspace_id,trace_id))"""),
    ('table', 'agent_delegation_task_scopes', """CREATE TABLE agent_delegation_task_scopes (
        task_ref TEXT PRIMARY KEY REFERENCES tasks(task_id), owner_id TEXT NOT NULL,
        agent_ref TEXT NOT NULL, workspace_id TEXT NOT NULL, trace_id TEXT NOT NULL,
        agent_path_json TEXT NOT NULL, task_path_json TEXT NOT NULL,
        source_revision INTEGER NOT NULL CHECK(typeof(source_revision)='integer' AND source_revision BETWEEN 1 AND 9007199254740991),
        FOREIGN KEY(owner_id,agent_ref) REFERENCES agent_delegation_agents(owner_id,agent_ref),
        FOREIGN KEY(owner_id,workspace_id,trace_id) REFERENCES agent_delegation_trace_totals(owner_id,workspace_id,trace_id))"""),
    ('table', 'agent_delegation_budget_accounts', f"""CREATE TABLE agent_delegation_budget_accounts (
        task_ref TEXT PRIMARY KEY REFERENCES agent_delegation_task_scopes(task_ref),
        owner_id TEXT NOT NULL, {_BUDGET_COLUMNS}, {_BUDGET_CHECKS})"""),
    ('table', 'agent_delegations', """CREATE TABLE agent_delegations (
        operation_ref TEXT PRIMARY KEY, owner_id TEXT NOT NULL, source_agent_ref TEXT NOT NULL,
        parent_task_ref TEXT NOT NULL REFERENCES agent_delegation_task_scopes(task_ref),
        token_digest TEXT NOT NULL, request_digest TEXT NOT NULL, request_metadata_json TEXT NOT NULL,
        grant_snapshot_json TEXT NOT NULL, source_revision INTEGER NOT NULL, target_revision INTEGER NOT NULL,
        source_attempt_ref TEXT NOT NULL, workspace_id TEXT NOT NULL, trace_id TEXT NOT NULL,
        path_json TEXT NOT NULL, delivery_channel TEXT NOT NULL CHECK(delivery_channel='task'),
        child_task_ref TEXT NOT NULL UNIQUE REFERENCES tasks(task_id), child_attempt_ref TEXT NOT NULL,
        dispatched_attempt_ref TEXT, created_at INTEGER NOT NULL,
        UNIQUE(owner_id,source_agent_ref,parent_task_ref,token_digest))"""),
    ('index', 'idx_agent_delegation_parent', """CREATE INDEX idx_agent_delegation_parent
        ON agent_delegations(owner_id,parent_task_ref)"""),
    ('table', 'agent_delegation_reservations', f"""CREATE TABLE agent_delegation_reservations (
        operation_ref TEXT PRIMARY KEY REFERENCES agent_delegations(operation_ref),
        parent_task_ref TEXT NOT NULL REFERENCES agent_delegation_budget_accounts(task_ref),
        {_integer('tokens')},{_integer('requests')},{_integer('seconds')},
        state TEXT NOT NULL CHECK(state IN ('held','released')),
        evidence_ref TEXT, CHECK((state='held' AND evidence_ref IS NULL) OR
        (state='released' AND evidence_ref IS NOT NULL)))"""),
)
DELEGATION_TABLES = frozenset(name for kind, name, _ in DELEGATION_OBJECTS if kind == 'table')
DELEGATION_CANCEL_OBJECTS = (
    ('table', 'agent_delegation_cancel_intents', """CREATE TABLE agent_delegation_cancel_intents (
        operation_ref TEXT PRIMARY KEY REFERENCES agent_delegations(operation_ref),
        owner_id TEXT NOT NULL, parent_task_ref TEXT NOT NULL REFERENCES tasks(task_id),
        root_task_ref TEXT NOT NULL REFERENCES tasks(task_id),
        child_task_ref TEXT NOT NULL UNIQUE REFERENCES tasks(task_id), machine_id TEXT NOT NULL,
        actual_attempt_ref TEXT, initial_attempt_ref TEXT NOT NULL,
        control_token TEXT NOT NULL UNIQUE, requested_by TEXT NOT NULL,
        control_required INTEGER NOT NULL CHECK(control_required IN (0,1)),
        child_cancel_event_pending INTEGER NOT NULL CHECK(child_cancel_event_pending IN (0,1)),
        state TEXT NOT NULL CHECK(state IN ('child_cancelled','control_pending','control_failed',
            'unsupported_control','termination_unknown')),
        command_ref TEXT, created_at INTEGER NOT NULL CHECK(typeof(created_at)='integer' AND created_at>=0),
        CHECK(command_ref IS NULL OR actual_attempt_ref IS NOT NULL))"""),
    ('index', 'idx_agent_delegation_cancel_parent', """CREATE INDEX idx_agent_delegation_cancel_parent
        ON agent_delegation_cancel_intents(parent_task_ref,state)"""),
)


def _normalize_sql(value: str) -> str:
    pieces = re.split(r"('(?:[^']|'')*')", value or '')
    return ''.join(piece if index % 2 else re.sub(r'\s+', ' ', piece).lower()
        for index, piece in enumerate(pieces)).strip().rstrip(';')


def inspect_delegation_schema(connection: sqlite3.Connection, *, allow_missing: bool = False) -> bool:
    """Reject partial, future or changed optional objects without repairing them."""
    objects = {row[1]: row for row in connection.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
    versions = {}
    if 'task_repository_meta' in objects:
        versions = dict(connection.execute("SELECT key,value FROM task_repository_meta WHERE key GLOB 'agent_delegation_*'"))
    optional = {name: row for name, row in objects.items()
        if name.startswith('agent_delegation') or row[2].startswith('agent_delegation')}
    if not optional and not versions:
        if allow_missing:
            return False
        raise DelegationError('delegation_schema_required')
    if versions == DELEGATION_SCHEMA:
        expected = DELEGATION_OBJECTS
    elif versions == DELEGATION_CANCEL_SCHEMA:
        expected = (*DELEGATION_OBJECTS, *DELEGATION_CANCEL_OBJECTS)
    else:
        raise DelegationError('delegation_schema_unsupported')
    if set(optional) != {name for _, name, _ in expected}:
        raise DelegationError('delegation_schema_unsupported')
    for kind, name, sql in expected:
        if optional[name][0] != kind or _normalize_sql(optional[name][3]) != _normalize_sql(sql):
            raise DelegationError('delegation_schema_unsupported')
    columns = {row[1]: row for row in connection.execute('PRAGMA table_info(tasks)')}
    required = {'task_id', 'client_token', 'machine', 'agent_type', 'project', 'instruction',
        'requested_by', 'provider_account_id', 'created_at', 'expires_at', 'state', 'attempt_id'}
    meta = {row[1]: row for row in connection.execute('PRAGMA table_info(task_repository_meta)')}
    if (not required <= columns.keys() or columns['task_id'][5] != 1
            or not {'key', 'value'} <= meta.keys() or meta['key'][5] != 1):
        raise DelegationError('delegation_task_schema_required')
    return True


def has_cancel_fanout_schema(connection: sqlite3.Connection) -> bool:
    """Inspect every installed G object before opting into the v2 participant."""
    if not inspect_delegation_schema(connection, allow_missing=True):
        return False
    versions = dict(connection.execute(
        "SELECT key,value FROM task_repository_meta WHERE key GLOB 'agent_delegation_*'"))
    return versions == DELEGATION_CANCEL_SCHEMA
