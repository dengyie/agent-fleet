"""Read one immutable continuation result from its owning session store."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3

from fleet_core.continuation_result import validate_result
from hub.domain.review_comments import ReviewCommentError


class ReviewResultReader:
    """Mode-ro reader. It never creates, repairs, checkpoints or hydrates a service."""

    def __init__(self, db_path):
        self.db_path = Path(db_path)

    def get(self, session_id, command_id):
        return self.snapshot(session_id, command_id)[0]

    def snapshot(self, session_id, command_id):
        conn = None
        try:
            if self.db_path.is_symlink() or not self.db_path.is_file():
                raise ReviewCommentError('review_result_unavailable', 503)
            conn = sqlite3.connect(self.db_path.resolve().as_uri() + '?mode=ro',
                                   uri=True, isolation_level=None, timeout=2)
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA query_only=ON')
            conn.execute('BEGIN')
            marker = conn.execute("SELECT value FROM meta WHERE key='continuation_results_schema'").fetchone()
            if marker is None or marker['value'] != '1':
                raise ReviewCommentError('review_result_unavailable', 503)
            columns = {row['name']: row for row in conn.execute('PRAGMA table_info(continuation_results)')}
            if (set(columns) != {'result_cursor', 'command_id', 'session_id', 'machine_id', 'digest', 'result_json'}
                    or columns['result_cursor']['pk'] != 1
                    or columns['result_cursor']['type'].upper() != 'INTEGER'
                    or any(columns[name]['notnull'] != 1 for name in
                           ('command_id', 'session_id', 'machine_id', 'digest', 'result_json'))
                    or any(columns[name]['type'].upper() != 'TEXT' for name in
                           ('command_id', 'session_id', 'machine_id', 'digest', 'result_json'))):
                raise ReviewCommentError('review_result_unavailable', 503)
            indexes = {row['name']: row for row in conn.execute('PRAGMA index_list(continuation_results)')}
            for name, expected, unique in (
                    ('idx_continuation_command', ['command_id'], 1),
                    ('idx_continuation_page', ['session_id', 'result_cursor'], 0)):
                index = indexes.get(name)
                actual = [row['name'] for row in conn.execute(f"PRAGMA index_info('{name}')")]
                if (index is None or index['unique'] != unique or index['partial'] != 0 or actual != expected):
                    raise ReviewCommentError('review_result_unavailable', 503)
            row = conn.execute('SELECT result_cursor,command_id,session_id,machine_id,digest,'
                'length(CAST(result_json AS BLOB)) AS result_size,'
                'CASE WHEN length(CAST(result_json AS BLOB))<=153600 THEN result_json ELSE NULL END AS result_json '
                'FROM continuation_results WHERE session_id=? AND command_id=?',
                (session_id, command_id)).fetchone()
            if row is None:
                raise ReviewCommentError('review_not_found', 404)
            if (type(row['result_size']) is not int or not 1 <= row['result_size'] <= 150 * 1024
                    or not isinstance(row['result_json'], str)):
                raise ReviewCommentError('review_result_unavailable', 503)
            value = validate_result(json.loads(row['result_json']))
            encoded = json.dumps(value, sort_keys=True, ensure_ascii=False,
                                 separators=(',', ':'), allow_nan=False).encode('utf-8')
            if (value['session_id'] != row['session_id'] or value['command_id'] != row['command_id']
                    or hashlib.sha256(encoded).hexdigest() != row['digest']):
                raise ReviewCommentError('review_result_unavailable', 503)
            return {**value, 'cursor': str(row['result_cursor'])}, row['machine_id']
        except ReviewCommentError:
            raise
        except (sqlite3.Error, OSError, ValueError, TypeError, UnicodeError, RecursionError):
            raise ReviewCommentError('review_result_unavailable', 503) from None
        finally:
            if conn is not None:
                if conn.in_transaction:
                    conn.rollback()
                conn.close()
