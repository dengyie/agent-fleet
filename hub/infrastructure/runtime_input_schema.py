"""Explicit additive runtime-input schema with read-only declaration checks."""
from __future__ import annotations

import re
import secrets
import sqlite3

from hub.infrastructure.prompt_queue_schema import digest, timestamp


META_KEY = 'runtime_input_schema'
VERSION = '1'


def _identifier(name, *, maximum=256):
    return f"CHECK(typeof({name})='text' AND length({name}) BETWEEN 1 AND {maximum})"


def _generation(name):
    return (f"CHECK(typeof({name})='text' AND length({name})=68 "
            f"AND substr({name},1,4)='rig_' AND substr({name},5) NOT GLOB '*[^0-9a-f]*')")


DDL = {
    'runtime_input_operations': f'''CREATE TABLE runtime_input_operations (
        request_id TEXT NOT NULL PRIMARY KEY CHECK(typeof(request_id)='text' AND length(request_id)=35 AND substr(request_id,1,3)='ri_' AND substr(request_id,4) NOT GLOB '*[^0-9a-f]*'),
        command_id TEXT NOT NULL UNIQUE REFERENCES supervisor_commands(command_id) {_identifier('command_id')},
        token_digest TEXT NOT NULL UNIQUE {digest('token_digest')},
        actor_id TEXT NOT NULL {_identifier('actor_id')},
        session_id TEXT NOT NULL {_identifier('session_id')},
        machine_id TEXT NOT NULL {_identifier('machine_id')},
        attempt_id TEXT NOT NULL {_identifier('attempt_id')},
        operation TEXT NOT NULL CHECK(operation IN ('steer','interrupt')),
        target_digest TEXT NOT NULL {digest('target_digest')},
        account_digest TEXT NOT NULL {digest('account_digest')},
        workspace_digest TEXT NOT NULL {digest('workspace_digest')},
        content_digest TEXT NOT NULL {digest('content_digest')},
        binding_digest TEXT NOT NULL {digest('binding_digest')},
        body_cipher BLOB CHECK(body_cipher IS NULL OR (typeof(body_cipher)='blob' AND length(body_cipher)>=28)),
        runtime_generation TEXT NOT NULL {_generation('runtime_generation')},
        created_s REAL NOT NULL {timestamp('created_s')},
        CHECK(operation='steer' OR body_cipher IS NULL))''',
    'runtime_input_outcomes': f'''CREATE TABLE runtime_input_outcomes (
        request_id TEXT NOT NULL PRIMARY KEY REFERENCES runtime_input_operations(request_id),
        command_id TEXT NOT NULL UNIQUE REFERENCES supervisor_commands(command_id),
        state TEXT NOT NULL CHECK(state IN ('accepted','rejected','unknown')),
        reason_code TEXT NOT NULL CHECK(reason_code IN ('native_ack','stale_runtime_generation','stale_turn','no_active_turn','writer_busy','authorization_revoked','account_binding_unverified','unsupported_version','source_unavailable','native_error','native_input_unknown','interrupted')),
        completion_observed INTEGER CHECK(completion_observed IS NULL OR (typeof(completion_observed)='integer' AND completion_observed IN (0,1))),
        observed_s REAL NOT NULL {timestamp('observed_s')})''',
    'runtime_input_evidence': f'''CREATE TABLE runtime_input_evidence (
        evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
        request_id TEXT NOT NULL REFERENCES runtime_input_operations(request_id),
        evidence_kind TEXT NOT NULL CHECK(evidence_kind IN ('completion','completion_unknown','writer_blocked')),
        evidence_digest TEXT NOT NULL {digest('evidence_digest')},
        releases_writer INTEGER NOT NULL CHECK(typeof(releases_writer)='integer' AND releases_writer IN (0,1)),
        observed_s REAL NOT NULL {timestamp('observed_s')},
        UNIQUE(request_id,evidence_kind,evidence_digest),
        CHECK(evidence_kind='completion' OR releases_writer=0))''',
    'runtime_input_lanes': f'''CREATE TABLE runtime_input_lanes (
        session_id TEXT NOT NULL PRIMARY KEY,
        command_id TEXT NOT NULL UNIQUE REFERENCES supervisor_commands(command_id),
        request_id TEXT NOT NULL UNIQUE REFERENCES runtime_input_operations(request_id),
        state TEXT NOT NULL CHECK(state IN ('pending','accepted','rejected','unknown')),
        runtime_generation TEXT NOT NULL {_generation('runtime_generation')},
        updated_s REAL NOT NULL {timestamp('updated_s')})''',
    'runtime_input_rate_windows': f'''CREATE TABLE runtime_input_rate_windows (
        actor_id TEXT NOT NULL {_identifier('actor_id')},
        window_start_s INTEGER NOT NULL CHECK(typeof(window_start_s)='integer' AND window_start_s>=0 AND window_start_s%60=0),
        used INTEGER NOT NULL CHECK(typeof(used)='integer' AND used BETWEEN 1 AND 60),
        PRIMARY KEY(actor_id,window_start_s))''',
    'runtime_input_boots': f'''CREATE TABLE runtime_input_boots (
        machine_id TEXT NOT NULL {_identifier('machine_id')},
        node_boot_id TEXT NOT NULL {_identifier('node_boot_id', maximum=128)},
        retired INTEGER NOT NULL CHECK(typeof(retired)='integer' AND retired IN (0,1)),
        PRIMARY KEY(machine_id,node_boot_id))''',
    'runtime_input_machines': f'''CREATE TABLE runtime_input_machines (
        machine_id TEXT NOT NULL PRIMARY KEY,
        node_boot_id TEXT NOT NULL,
        received_s REAL NOT NULL {timestamp('received_s')},
        FOREIGN KEY(machine_id,node_boot_id) REFERENCES runtime_input_boots(machine_id,node_boot_id))''',
    'runtime_input_observations': f'''CREATE TABLE runtime_input_observations (
        session_id TEXT NOT NULL PRIMARY KEY {_identifier('session_id')},
        machine_id TEXT NOT NULL {_identifier('machine_id')},
        attempt_id TEXT NOT NULL {_identifier('attempt_id')},
        node_boot_id TEXT NOT NULL {_identifier('node_boot_id', maximum=128)},
        sequence INTEGER NOT NULL CHECK(typeof(sequence)='integer' AND sequence>=1 AND sequence<9223372036854775808),
        runtime_generation TEXT NOT NULL {_generation('runtime_generation')},
        target_digest TEXT NOT NULL {digest('target_digest')},
        account_digest TEXT NOT NULL {digest('account_digest')},
        workspace_digest TEXT NOT NULL {digest('workspace_digest')},
        steer INTEGER NOT NULL CHECK(typeof(steer)='integer' AND steer IN (0,1)),
        interrupt INTEGER NOT NULL CHECK(typeof(interrupt)='integer' AND interrupt IN (0,1)),
        runtime_protocol TEXT NOT NULL {_identifier('runtime_protocol', maximum=64)},
        protocol_version TEXT NOT NULL {_identifier('protocol_version', maximum=128)},
        observation_digest TEXT NOT NULL {digest('observation_digest')},
        received_s REAL NOT NULL {timestamp('received_s')},
        FOREIGN KEY(machine_id,node_boot_id) REFERENCES runtime_input_boots(machine_id,node_boot_id))''',
}
INDEXES = {
    'idx_runtime_input_session_created': 'CREATE INDEX idx_runtime_input_session_created ON runtime_input_operations(session_id,created_s,request_id)',
    'idx_runtime_input_actor_created': 'CREATE INDEX idx_runtime_input_actor_created ON runtime_input_operations(actor_id,created_s,request_id)',
    'idx_runtime_input_evidence_request': 'CREATE INDEX idx_runtime_input_evidence_request ON runtime_input_evidence(request_id,evidence_id)',
    'idx_runtime_input_observation_machine': 'CREATE INDEX idx_runtime_input_observation_machine ON runtime_input_observations(machine_id,node_boot_id,session_id)',
}
_UNIQUE = {
    'runtime_input_operations': {('request_id',), ('command_id',), ('token_digest',)},
    'runtime_input_outcomes': {('request_id',), ('command_id',)},
    'runtime_input_evidence': {('request_id', 'evidence_kind', 'evidence_digest')},
    'runtime_input_lanes': {('session_id',), ('command_id',), ('request_id',)},
    'runtime_input_rate_windows': {('actor_id', 'window_start_s')},
    'runtime_input_boots': {('machine_id', 'node_boot_id')},
    'runtime_input_machines': {('machine_id',)},
    'runtime_input_observations': {('session_id',)},
}


def _normalise(sql):
    if not isinstance(sql, str):
        return None
    parts = re.split(r"('(?:[^']|'')*')", sql)
    return ''.join(part if index % 2 else re.sub(r'\s+', '', part).lower()
                   for index, part in enumerate(parts)).rstrip(';')


def base_schema(conn):
    stored = dict(conn.execute('SELECT key,value FROM supervisor_meta'))
    if stored.get('schema_version') != '2' or stored.get('dispatch_schema') != '1':
        raise sqlite3.DatabaseError('unsupported runtime input authority')
    if 'prompt_queue_schema' in stored and stored['prompt_queue_schema'] != '1':
        raise sqlite3.DatabaseError('unsupported runtime input queue authority')


def inspect_optional_schema(conn):
    """Read-only: no maintenance, repairs, constraint probes, or body reads."""
    base_schema(conn)
    rows = conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE "
                        "instr(lower(name),'runtime_input')>0 OR "
                        "instr(lower(tbl_name),'runtime_input')>0").fetchall()
    version = conn.execute('SELECT value FROM supervisor_meta WHERE key=?', (META_KEY,)).fetchone()
    if not rows and version is None:
        return False
    if version is None or version['value'] != VERSION:
        raise sqlite3.DatabaseError('unsupported runtime input schema')
    explicit = [row for row in rows if not row['name'].startswith('sqlite_autoindex_')]
    if {row['name'] for row in explicit} != set(DDL) | set(INDEXES):
        raise sqlite3.DatabaseError('partial runtime input schema')
    for row in explicit:
        expected_type = 'table' if row['name'] in DDL else 'index'
        if (row['type'] != expected_type or _normalise(row['sql']) !=
                _normalise({**DDL, **INDEXES}[row['name']])):
            raise sqlite3.DatabaseError('invalid runtime input declaration')
    for name in DDL:
        for column in conn.execute(f'PRAGMA table_info({name})'):
            if column['pk'] and name != 'runtime_input_evidence' and column['notnull'] != 1:
                raise sqlite3.DatabaseError('nullable runtime input primary key')
        unique = set()
        for index in conn.execute(f'PRAGMA index_list({name})'):
            if index['partial']:
                raise sqlite3.DatabaseError('partial runtime input index')
            if index['unique']:
                unique.add(tuple(row['name'] for row in conn.execute(
                    f"PRAGMA index_info('{index['name']}')")))
        if unique != _UNIQUE[name]:
            raise sqlite3.DatabaseError('invalid runtime input uniqueness')
    return True


def install(conn):
    """The migration owner supplies the original locked writer transaction."""
    if not conn.in_transaction:
        raise sqlite3.DatabaseError('runtime input transaction required')
    if inspect_optional_schema(conn):
        return False
    for ddl in (*DDL.values(), *INDEXES.values()):
        conn.execute(ddl)
    conn.execute('INSERT INTO supervisor_meta(key,value) VALUES(?,?)', (META_KEY, VERSION))
    validate(conn)
    return True


def validate(conn):
    if not inspect_optional_schema(conn):
        raise sqlite3.DatabaseError('runtime input schema missing')
    for name in DDL:
        if conn.execute(f'PRAGMA foreign_key_check({name})').fetchone():
            raise sqlite3.DatabaseError('invalid runtime input reference')
    if any(row[0] != 'ok' for row in conn.execute('PRAGMA quick_check')):
        raise sqlite3.DatabaseError('invalid runtime input stored values')
    _probe(conn)


def _probe(conn):
    request = 'ri_' + secrets.token_hex(16)
    conn.execute('SAVEPOINT runtime_input_probe')
    try:
        conn.execute('INSERT INTO supervisor_commands(command_id,machine_id,session_id,attempt_id,'
            'action,nonce,wire_json,issued_s,expires_s,status) VALUES(?,?,?,?,?,?,?,?,?,?)',
            (request, 'probe', 'probe', 'probe', 'steer_native_turn', request, '{}', 1, 2, 'queued'))
        conn.execute('INSERT INTO runtime_input_operations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (request, request, 'a'*64, 'probe', 'probe', 'probe', 'probe', 'steer',
             'b'*64, 'c'*64, 'd'*64, 'e'*64, 'f'*64, b'x'*28, 'rig_'+'a'*64, 1))
        for field, value in {'request_id': None, 'operation': 'invented', 'body_cipher': 'plaintext',
                'runtime_generation': 'rig_'+'A'*64, 'target_digest': 'g'*64,
                'created_s': float('inf')}.items():
            conn.execute('SAVEPOINT runtime_input_negative')
            try:
                conn.execute(f'UPDATE runtime_input_operations SET {field}=? WHERE request_id=?', (value, request))
            except sqlite3.IntegrityError:
                pass
            else:
                raise sqlite3.DatabaseError('missing runtime input constraint')
            finally:
                conn.execute('ROLLBACK TO runtime_input_negative')
                conn.execute('RELEASE runtime_input_negative')
    finally:
        conn.execute('ROLLBACK TO runtime_input_probe')
        conn.execute('RELEASE runtime_input_probe')
