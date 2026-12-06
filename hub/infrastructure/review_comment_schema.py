"""Independent review ledger in the original Supervisor command database."""
from __future__ import annotations

import re
import sqlite3

META_KEY, VERSION = 'review_comment_schema', '1'


def _digest(name):
    return f"CHECK(typeof({name})='text' AND length({name})=64 AND {name} NOT GLOB '*[^0-9a-f]*')"


def _time(name):
    return f"CHECK(typeof({name}) IN ('integer','real') AND {name}>=0 AND {name}<9007199254740992)"


def _revision(name):
    return f"CHECK(typeof({name})='integer' AND {name}>=1 AND {name}<9007199254740992)"


def _id(name, prefix):
    return (f"CHECK(typeof({name})='text' AND length({name})={len(prefix)+32} "
            f"AND substr({name},1,{len(prefix)})='{prefix}' "
            f"AND substr({name},{len(prefix)+1}) NOT GLOB '*[^0-9a-f]*')")


DDL = {
    'review_comments': f'''CREATE TABLE review_comments (
        comment_id TEXT NOT NULL PRIMARY KEY {_id('comment_id', 'rc_')},
        owner_id TEXT NOT NULL CHECK(length(owner_id) BETWEEN 1 AND 256),
        session_id TEXT NOT NULL CHECK(length(session_id) BETWEEN 1 AND 256),
        command_id TEXT NOT NULL REFERENCES supervisor_commands(command_id),
        machine_id TEXT NOT NULL CHECK(length(machine_id) BETWEEN 1 AND 256),
        attempt_id TEXT NOT NULL CHECK(length(attempt_id) BETWEEN 1 AND 256),
        source_digest TEXT NOT NULL {_digest('source_digest')},
        queue_target_digest TEXT CHECK(queue_target_digest IS NULL OR
            (typeof(queue_target_digest)='text' AND length(queue_target_digest)=64 AND queue_target_digest NOT GLOB '*[^0-9a-f]*')),
        result_digest TEXT NOT NULL {_digest('result_digest')},
        file_key TEXT NOT NULL {_id('file_key', 'rf_')},
        hunk_digest TEXT NOT NULL {_digest('hunk_digest')},
        side TEXT NOT NULL CHECK(side IN ('old','new')),
        start_line INTEGER NOT NULL CHECK(typeof(start_line)='integer' AND start_line>=1 AND start_line<2147483648),
        end_line INTEGER NOT NULL CHECK(typeof(end_line)='integer' AND end_line>=start_line AND end_line-start_line<50 AND end_line<2147483648),
        quote_digest TEXT NOT NULL {_digest('quote_digest')},
        latest_revision INTEGER NOT NULL {_revision('latest_revision')},
        created_s REAL NOT NULL {_time('created_s')},
        updated_s REAL NOT NULL {_time('updated_s')},
        FOREIGN KEY(comment_id,latest_revision) REFERENCES review_comment_revisions(comment_id,revision)
            DEFERRABLE INITIALLY DEFERRED)''',
    'review_comment_revisions': f'''CREATE TABLE review_comment_revisions (
        comment_id TEXT NOT NULL REFERENCES review_comments(comment_id),
        revision INTEGER NOT NULL {_revision('revision')},
        body_digest TEXT NOT NULL {_digest('body_digest')},
        payload_cipher BLOB CHECK(payload_cipher IS NULL OR (typeof(payload_cipher)='blob' AND length(payload_cipher)>=28)),
        created_s REAL NOT NULL {_time('created_s')},
        PRIMARY KEY(comment_id,revision))''',
    'review_comment_deliveries': f'''CREATE TABLE review_comment_deliveries (
        delivery_id TEXT NOT NULL PRIMARY KEY {_id('delivery_id', 'rcd_')},
        owner_id TEXT NOT NULL CHECK(length(owner_id) BETWEEN 1 AND 256),
        session_id TEXT NOT NULL CHECK(length(session_id) BETWEEN 1 AND 256),
        command_id TEXT NOT NULL REFERENCES supervisor_commands(command_id),
        source_digest TEXT NOT NULL {_digest('source_digest')},
        item_id TEXT NOT NULL UNIQUE REFERENCES prompt_queue_items(item_id),
        created_s REAL NOT NULL {_time('created_s')})''',
    'review_comment_delivery_members': f'''CREATE TABLE review_comment_delivery_members (
        delivery_id TEXT NOT NULL REFERENCES review_comment_deliveries(delivery_id),
        position INTEGER NOT NULL CHECK(typeof(position)='integer' AND position BETWEEN 1 AND 50),
        comment_id TEXT NOT NULL,
        revision INTEGER NOT NULL {_revision('revision')},
        PRIMARY KEY(delivery_id,position),
        UNIQUE(comment_id,revision),
        FOREIGN KEY(comment_id,revision) REFERENCES review_comment_revisions(comment_id,revision))''',
    'review_comment_operations': f'''CREATE TABLE review_comment_operations (
        token_digest TEXT NOT NULL PRIMARY KEY {_digest('token_digest')},
        owner_id TEXT NOT NULL CHECK(length(owner_id) BETWEEN 1 AND 256),
        session_id TEXT NOT NULL CHECK(length(session_id) BETWEEN 1 AND 256),
        command_id TEXT NOT NULL REFERENCES supervisor_commands(command_id),
        source_digest TEXT NOT NULL {_digest('source_digest')},
        kind TEXT NOT NULL CHECK(kind IN ('create','edit','deliver')),
        binding_digest TEXT NOT NULL {_digest('binding_digest')},
        comment_id TEXT,
        revision INTEGER,
        delivery_id TEXT REFERENCES review_comment_deliveries(delivery_id),
        created_s REAL NOT NULL {_time('created_s')},
        FOREIGN KEY(comment_id,revision) REFERENCES review_comment_revisions(comment_id,revision),
        CHECK((kind IN ('create','edit') AND comment_id IS NOT NULL AND typeof(revision)='integer'
            AND revision>=1 AND revision<9007199254740992 AND delivery_id IS NULL)
            OR (kind='deliver' AND comment_id IS NULL AND revision IS NULL AND delivery_id IS NOT NULL)))''',
}
INDEXES = {
    'idx_review_comment_result': 'CREATE INDEX idx_review_comment_result ON review_comments(owner_id,session_id,command_id,source_digest,updated_s DESC,comment_id)',
    'idx_review_comment_revision_expiry': 'CREATE INDEX idx_review_comment_revision_expiry ON review_comment_revisions(created_s,comment_id,revision)',
    'idx_review_comment_delivery': 'CREATE INDEX idx_review_comment_delivery ON review_comment_deliveries(owner_id,session_id,command_id,delivery_id)',
}


def _normalise(value):
    if type(value) is not str:
        return None
    parts = re.split(r"('(?:[^']|'')*')", value)
    return ''.join(part if i % 2 else re.sub(r'\s+', '', part).lower()
                   for i, part in enumerate(parts)).rstrip(';')


def inspect_optional_schema(conn):
    """Pure declaration inspection, without probes, body reads or repairs."""
    meta = dict(conn.execute('SELECT key,value FROM supervisor_meta'))
    if meta.get('schema_version') != '2' or meta.get('dispatch_schema') != '1':
        raise sqlite3.DatabaseError('unsupported review authority')
    rows = conn.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE "
        "instr(lower(name),'review_comment')>0 OR instr(lower(tbl_name),'review_comment')>0").fetchall()
    if not rows and META_KEY not in meta:
        return False
    if meta.get(META_KEY) != VERSION:
        raise sqlite3.DatabaseError('unsupported review schema')
    explicit = [row for row in rows if not row['name'].startswith('sqlite_autoindex_')]
    if {row['name'] for row in explicit} != set(DDL) | set(INDEXES):
        raise sqlite3.DatabaseError('partial review schema')
    for row in explicit:
        expected_type = 'table' if row['name'] in DDL else 'index'
        if (row['type'] != expected_type or _normalise(row['sql']) !=
                _normalise({**DDL, **INDEXES}[row['name']])):
            raise sqlite3.DatabaseError('invalid review declaration')
    unique_keys = {
        'review_comments': {('comment_id',)},
        'review_comment_revisions': {('comment_id', 'revision')},
        'review_comment_deliveries': {('delivery_id',), ('item_id',)},
        'review_comment_delivery_members': {('delivery_id', 'position'), ('comment_id', 'revision')},
        'review_comment_operations': {('token_digest',)},
    }
    for name in DDL:
        if any(row['pk'] and row['notnull'] != 1 for row in conn.execute(f'PRAGMA table_info({name})')):
            raise sqlite3.DatabaseError('nullable review primary key')
        actual = set()
        for index in conn.execute(f'PRAGMA index_list({name})'):
            if index['partial']:
                raise sqlite3.DatabaseError('partial review index')
            if index['unique']:
                actual.add(tuple(row['name'] for row in conn.execute(f"PRAGMA index_info('{index['name']}')")))
        if actual != unique_keys[name]:
            raise sqlite3.DatabaseError('invalid review uniqueness')
    return True


def install(conn):
    if not conn.in_transaction:
        raise sqlite3.DatabaseError('review transaction required')
    if inspect_optional_schema(conn):
        return False
    for ddl in (*DDL.values(), *INDEXES.values()):
        conn.execute(ddl)
    conn.execute('INSERT INTO supervisor_meta(key,value) VALUES(?,?)', (META_KEY, VERSION))
    if not inspect_optional_schema(conn):
        raise sqlite3.DatabaseError('review schema missing')
    for name in DDL:
        if conn.execute(f'PRAGMA foreign_key_check({name})').fetchone():
            raise sqlite3.DatabaseError('invalid review reference')
    if any(row[0] != 'ok' for row in conn.execute('PRAGMA quick_check')):
        raise sqlite3.DatabaseError('invalid review stored values')
    return True
