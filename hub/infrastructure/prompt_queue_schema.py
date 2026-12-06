"""Independent queue migration with declarations and rollback constraint probes."""
from __future__ import annotations

import re
import secrets
import sqlite3

STATES = "'pending','paused','blocked','committed','running','unknown','succeeded','failed','rejected','cancelled','expired'"
MUTABLE = "'pending','paused','blocked'"
ACTIVE = "'committed','running','unknown'"
TERMINAL = "'succeeded','failed','rejected','cancelled','expired'"


def digest(name):
    return f"CHECK(typeof({name})='text' AND length({name})=64 AND {name} NOT GLOB '*[^0-9a-f]*')"


def timestamp(name):
    return f"CHECK(typeof({name}) IN ('integer','real') AND {name}>=0 AND {name}<9007199254740992)"


DDL = {
    'prompt_queue_sessions': f'''CREATE TABLE prompt_queue_sessions (
        session_id TEXT NOT NULL PRIMARY KEY CHECK(length(session_id) BETWEEN 1 AND 256),
        target_digest TEXT NOT NULL {digest('target_digest')},
        revision INTEGER NOT NULL CHECK(typeof(revision)='integer' AND revision>=1),
        barrier_code TEXT NOT NULL DEFAULT '' CHECK(length(barrier_code)<=128),
        barrier_command_id TEXT REFERENCES supervisor_commands(command_id),
        next_position INTEGER NOT NULL CHECK(typeof(next_position)='integer' AND next_position>=1),
        updated_s REAL NOT NULL {timestamp('updated_s')})''',
    'prompt_queue_items': f'''CREATE TABLE prompt_queue_items (
        item_id TEXT NOT NULL PRIMARY KEY CHECK(length(item_id) BETWEEN 1 AND 128),
        session_id TEXT NOT NULL REFERENCES prompt_queue_sessions(session_id),
        operator_id TEXT NOT NULL CHECK(length(operator_id) BETWEEN 1 AND 256),
        machine_id TEXT NOT NULL CHECK(length(machine_id) BETWEEN 1 AND 256),
        attempt_id TEXT NOT NULL CHECK(length(attempt_id) BETWEEN 1 AND 256),
        target_digest TEXT NOT NULL {digest('target_digest')},
        submission_token_digest TEXT NOT NULL UNIQUE {digest('submission_token_digest')},
        initial_content_digest TEXT NOT NULL {digest('initial_content_digest')},
        current_content_digest TEXT NOT NULL {digest('current_content_digest')},
        body_cipher BLOB CHECK(body_cipher IS NULL OR (typeof(body_cipher)='blob' AND length(body_cipher)>=28)),
        body_revision INTEGER NOT NULL CHECK(typeof(body_revision)='integer' AND body_revision>=1),
        position INTEGER NOT NULL CHECK(typeof(position)='integer' AND position>=1),
        state TEXT NOT NULL CHECK(state IN ({STATES})),
        command_id TEXT UNIQUE REFERENCES supervisor_commands(command_id),
        created_s REAL NOT NULL {timestamp('created_s')},
        updated_s REAL NOT NULL {timestamp('updated_s')},
        expires_s REAL NOT NULL {timestamp('expires_s')},
        terminal_s REAL CHECK(terminal_s IS NULL OR (typeof(terminal_s) IN ('integer','real') AND terminal_s>=0 AND terminal_s<9007199254740992)),
        reason_code TEXT NOT NULL CHECK(length(reason_code)<=128),
        CHECK((state IN ({ACTIVE},'succeeded','failed','rejected') AND command_id IS NOT NULL)
              OR (state IN ({MUTABLE},'cancelled','expired') AND command_id IS NULL)),
        CHECK((state IN ({TERMINAL}) AND terminal_s IS NOT NULL)
              OR (state NOT IN ({TERMINAL}) AND terminal_s IS NULL)),
        CHECK(state IN ({TERMINAL}) OR body_cipher IS NOT NULL),
        CHECK(expires_s>=created_s))''',
    'prompt_queue_mutations': f'''CREATE TABLE prompt_queue_mutations (
        token_digest TEXT NOT NULL PRIMARY KEY {digest('token_digest')},
        operator_id TEXT NOT NULL CHECK(length(operator_id) BETWEEN 1 AND 256),
        session_id TEXT NOT NULL REFERENCES prompt_queue_sessions(session_id),
        request_digest TEXT NOT NULL {digest('request_digest')},
        outcome TEXT NOT NULL CHECK(outcome IN ('accepted','rejected')),
        http_status INTEGER NOT NULL CHECK(typeof(http_status)='integer' AND http_status BETWEEN 200 AND 599),
        error_code TEXT NOT NULL CHECK(length(error_code)<=128),
        applied_revision INTEGER NOT NULL CHECK(typeof(applied_revision)='integer' AND applied_revision>=1),
        created_s REAL NOT NULL {timestamp('created_s')},
        CHECK((outcome='accepted' AND http_status=200 AND error_code='')
              OR (outcome='rejected' AND http_status>=400 AND error_code<>'')))''',
    'prompt_queue_events': f'''CREATE TABLE prompt_queue_events (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL REFERENCES prompt_queue_sessions(session_id),
        revision INTEGER NOT NULL CHECK(typeof(revision)='integer' AND revision>=1),
        item_id TEXT REFERENCES prompt_queue_items(item_id),
        kind TEXT NOT NULL CHECK(length(kind) BETWEEN 1 AND 128),
        reason_code TEXT NOT NULL CHECK(length(reason_code)<=128),
        actor_id TEXT NOT NULL CHECK(length(actor_id)<=256),
        submitter_id TEXT NOT NULL CHECK(length(submitter_id)<=256),
        created_s REAL NOT NULL {timestamp('created_s')})''',
    'prompt_queue_rate_windows': f'''CREATE TABLE prompt_queue_rate_windows (
        operator_id TEXT NOT NULL CHECK(length(operator_id) BETWEEN 1 AND 256),
        window_start_s INTEGER NOT NULL CHECK(typeof(window_start_s)='integer' AND window_start_s>=0 AND window_start_s%60=0),
        used INTEGER NOT NULL CHECK(typeof(used)='integer' AND used BETWEEN 0 AND 60),
        PRIMARY KEY(operator_id,window_start_s))''',
}
INDEXES = {
    'idx_prompt_queue_pending': f'CREATE INDEX idx_prompt_queue_pending ON prompt_queue_items(session_id,position,item_id) WHERE state IN ({MUTABLE})',
    'idx_prompt_queue_expiry': f'CREATE INDEX idx_prompt_queue_expiry ON prompt_queue_items(expires_s,item_id) WHERE state IN ({MUTABLE})',
    'idx_prompt_queue_owner': 'CREATE INDEX idx_prompt_queue_owner ON prompt_queue_items(operator_id,state,item_id)',
    'uq_prompt_queue_active': f'CREATE UNIQUE INDEX uq_prompt_queue_active ON prompt_queue_items(session_id) WHERE state IN ({ACTIVE})',
    'idx_prompt_queue_dispatch': f'CREATE INDEX idx_prompt_queue_dispatch ON prompt_queue_items(session_id,position,item_id) WHERE state IN ({MUTABLE},{ACTIVE})',
    'idx_prompt_queue_event_cursor': 'CREATE INDEX idx_prompt_queue_event_cursor ON prompt_queue_events(session_id,event_id)',
}


def _normalise(sql):
    return re.sub(r'\s+', '', sql).lower()


def migrate(conn: sqlite3.Connection) -> None:
    """Caller owns the transaction. Unknown or partial schemas remain untouched."""
    rows = {r['name']: r for r in conn.execute(
        "SELECT type,name,sql FROM sqlite_master WHERE name LIKE 'prompt_queue_%' OR name LIKE '%prompt_queue_%'")}
    version = conn.execute("SELECT value FROM supervisor_meta WHERE key='prompt_queue_schema'").fetchone()
    if version is None:
        if rows:
            raise sqlite3.DatabaseError('partial prompt queue schema')
        for sql in (*DDL.values(), *INDEXES.values()):
            conn.execute(sql)
        conn.execute("INSERT INTO supervisor_meta(key,value) VALUES('prompt_queue_schema','1')")
    elif version['value'] != '1':
        raise sqlite3.DatabaseError('unsupported prompt queue schema')
    validate(conn)


def validate(conn):
    # Compare the complete declaration as well as SQLite's interpreted metadata.
    # An old nullable TEXT PK or weakened CHECK must never silently pass startup.
    for name, sql in {**DDL, **INDEXES}.items():
        found = conn.execute('SELECT sql FROM sqlite_master WHERE name=?', (name,)).fetchone()
        if found is None or _normalise(found['sql']) != _normalise(sql):
            raise sqlite3.DatabaseError('invalid prompt queue declaration')
    for name in DDL:
        for column in conn.execute(f'PRAGMA table_info({name})'):
            if column['pk'] and name != 'prompt_queue_events' and column['notnull'] != 1:
                raise sqlite3.DatabaseError('nullable prompt queue primary key')
    for name in DDL:
        if conn.execute(f'PRAGMA foreign_key_check({name})').fetchone():
            raise sqlite3.DatabaseError('invalid prompt queue reference')
    if any(row[0] != 'ok' for row in conn.execute('PRAGMA quick_check')):
        raise sqlite3.DatabaseError('invalid prompt queue stored values')
    _probe(conn)


def _probe(conn):
    """Exercise valid inserts then independent invalid writes, rolling all back."""
    probe = 'probe_' + secrets.token_hex(12)
    conn.execute('SAVEPOINT prompt_queue_probe')
    try:
        conn.execute("INSERT INTO supervisor_commands(command_id,machine_id,session_id,attempt_id,action,nonce,wire_json,issued_s,expires_s,status) VALUES(?,?,?,?,?,?,?,?,?,?)",
                     (probe, 'probe', probe, 'probe', 'append_user_turn', probe, '{}', 1, 2, 'queued'))
        conn.execute('INSERT INTO prompt_queue_sessions(session_id,target_digest,revision,next_position,updated_s) VALUES(?,?,?,?,?)',
                     (probe, 'a' * 64, 1, 1, 1))
        columns = ('item_id','session_id','operator_id','machine_id','attempt_id','target_digest',
                   'submission_token_digest','initial_content_digest','current_content_digest','body_cipher',
                   'body_revision','position','state','command_id','created_s','updated_s','expires_s','terminal_s','reason_code')
        values = [probe, probe, 'probe', 'probe', 'probe', 'a'*64, 'b'*64, 'c'*64, 'c'*64,
                  b'x'*28, 1, 1, 'pending', None, 1., 1., 2., None, '']
        insert = f"INSERT INTO prompt_queue_items({','.join(columns)}) VALUES({','.join('?' for _ in columns)})"
        conn.execute(insert, values)
        invalids = {'item_id': None, 'submission_token_digest': 'g'*64,
                    'target_digest': 'A'*64, 'state': 'invented', 'body_revision': 0,
                    'position': 1.5, 'created_s': float('inf'), 'body_cipher': 'plaintext',
                    'command_id': probe, 'terminal_s': 3.}
        for field, value in invalids.items():
            conn.execute('SAVEPOINT prompt_queue_negative')
            try:
                conn.execute(f'UPDATE prompt_queue_items SET {field}=? WHERE item_id=?', (value, probe))
            except sqlite3.IntegrityError:
                pass
            else:
                raise sqlite3.DatabaseError('missing prompt queue constraint')
            finally:
                conn.execute('ROLLBACK TO prompt_queue_negative')
                conn.execute('RELEASE prompt_queue_negative')
        conn.execute("UPDATE prompt_queue_items SET state='committed',command_id=? WHERE item_id=?", (probe, probe))
        # Prove the active uniqueness predicate, independently of token uniqueness.
        second = list(values)
        second[0], second[6], second[12], second[13] = probe+'2', 'd'*64, 'committed', probe+'2'
        conn.execute("INSERT INTO supervisor_commands(command_id,machine_id,session_id,action,nonce,wire_json,issued_s,expires_s,status) VALUES(?,?,?,?,?,?,?,?,?)",
                     (probe+'2', 'probe', probe, 'append_user_turn', probe+'2', '{}', 1, 2, 'queued'))
        try:
            conn.execute(insert, second)
        except sqlite3.IntegrityError:
            pass
        else:
            raise sqlite3.DatabaseError('missing prompt queue active exclusion')
    finally:
        conn.execute('ROLLBACK TO prompt_queue_probe')
        conn.execute('RELEASE prompt_queue_probe')
