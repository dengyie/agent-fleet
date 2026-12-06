"""Strict optional health facts beside the original Workflow authority."""
from __future__ import annotations

import re

from hub.domain.workflow_errors import WorkflowPersistenceError


class EngineHealthStoreError(WorkflowPersistenceError):
    """Fail closed without exposing reports or account material."""


DDL = {
    'engine_health_schema_meta': '''CREATE TABLE engine_health_schema_meta (
        singleton INTEGER NOT NULL PRIMARY KEY CHECK(singleton=1),
        schema_version INTEGER NOT NULL CHECK(schema_version>=1),
        minimum_reader_version INTEGER NOT NULL CHECK(minimum_reader_version>=1),
        report_sequence INTEGER NOT NULL CHECK(report_sequence>=0 AND report_sequence<9007199254740992))''',
    'engine_health_boots': '''CREATE TABLE engine_health_boots (
        owner_id TEXT NOT NULL, node_id TEXT NOT NULL, boot_id TEXT NOT NULL,
        retired INTEGER NOT NULL CHECK(retired IN (0,1)),
        PRIMARY KEY(owner_id,node_id,boot_id),
        FOREIGN KEY(owner_id,node_id) REFERENCES nodes(owner_id,node_id))''',
    'engine_health_node_boots': '''CREATE TABLE engine_health_node_boots (
        owner_id TEXT NOT NULL, node_id TEXT NOT NULL, current_boot_id TEXT NOT NULL,
        PRIMARY KEY(owner_id,node_id),
        FOREIGN KEY(owner_id,node_id,current_boot_id) REFERENCES engine_health_boots(owner_id,node_id,boot_id))''',
    'engine_health_observations': '''CREATE TABLE engine_health_observations (
        owner_id TEXT NOT NULL, node_id TEXT NOT NULL, family TEXT NOT NULL, account_ref TEXT NOT NULL,
        credential_fingerprint TEXT NOT NULL CHECK(length(credential_fingerprint)=64),
        node_boot_id TEXT NOT NULL, hub_boot_id TEXT NOT NULL,
        report_revision INTEGER NOT NULL CHECK(report_revision>0 AND report_revision<9007199254740992),
        snapshot BLOB NOT NULL CHECK(typeof(snapshot)='blob' AND length(snapshot)<=4096),
        digest TEXT NOT NULL CHECK(length(digest)=64),
        received_s REAL NOT NULL CHECK(received_s>=0 AND received_s<=253402300799),
        PRIMARY KEY(owner_id,node_id,family,account_ref),
        FOREIGN KEY(owner_id,node_id,node_boot_id) REFERENCES engine_health_boots(owner_id,node_id,boot_id))''',
    'engine_health_step_bindings': '''CREATE TABLE engine_health_step_bindings (
        owner_id TEXT NOT NULL, workspace_id TEXT NOT NULL, workflow_id TEXT NOT NULL,
        step_key TEXT NOT NULL, generation INTEGER NOT NULL CHECK(generation>0),
        node_id TEXT NOT NULL, family TEXT NOT NULL, account_ref TEXT NOT NULL,
        snapshot BLOB NOT NULL CHECK(typeof(snapshot)='blob' AND length(snapshot)<=8192),
        digest TEXT NOT NULL CHECK(length(digest)=64),
        PRIMARY KEY(owner_id,workflow_id,step_key,generation),
        FOREIGN KEY(owner_id,workflow_id,step_key,generation)
            REFERENCES capability_step_bindings(owner_id,workflow_id,step_key,generation),
        FOREIGN KEY(owner_id,workspace_id,workflow_id,step_key,generation)
            REFERENCES workflow_steps(owner_id,workspace_id,workflow_id,step_key,generation))''',
}
INDEXES = {
    'idx_engine_health_observation_node': 'CREATE INDEX idx_engine_health_observation_node ON engine_health_observations(owner_id,node_id,family)',
    'idx_engine_health_observation_revision': 'CREATE UNIQUE INDEX idx_engine_health_observation_revision ON engine_health_observations(report_revision)',
}


def _normalise(value):
    if type(value) is not str:
        return None
    parts = re.split(r"('(?:[^']|'')*')", value)
    return ''.join(part if i % 2 else re.sub(r'\s+', '', part).lower()
                   for i, part in enumerate(parts)).rstrip(';')


def inspect_optional_schema(connection, *, _catalog=None):
    """Inspect declarations only. Never create, repair, or hydrate reports."""
    from .workflow_schema_catalog import read_schema_catalog

    catalog = _catalog if _catalog is not None else read_schema_catalog(connection)
    rows = catalog.containing('engine_health')
    if not rows:
        return False
    explicit = [row for row in rows if not row[1].startswith('sqlite_autoindex_')]
    expected = {**DDL, **INDEXES}
    if {row[1] for row in explicit} != set(expected):
        raise EngineHealthStoreError('incomplete_engine_health_schema')
    for kind, name, _table, sql in explicit:
        if kind != ('table' if name in DDL else 'index') or _normalise(sql) != _normalise(expected[name]):
            raise EngineHealthStoreError('invalid_engine_health_schema')
    meta = connection.execute('SELECT singleton,schema_version,minimum_reader_version,report_sequence '
        'FROM engine_health_schema_meta LIMIT 2').fetchall()
    if (len(meta) != 1 or any(type(item) is not int for item in meta[0])
            or tuple(meta[0][:3]) != (1, 1, 1) or not 0 <= meta[0][3] < 2**53):
        raise EngineHealthStoreError('unsupported_engine_health_schema')
    return True


def install(connection):
    if not connection.in_transaction:
        raise EngineHealthStoreError('engine_health_transaction_required')
    if inspect_optional_schema(connection):
        return False
    for statement in DDL.values():
        connection.execute(statement)
    for statement in INDEXES.values():
        connection.execute(statement)
    connection.execute('INSERT INTO engine_health_schema_meta VALUES(1,1,1,0)')
    inspect_optional_schema(connection)
    return True
