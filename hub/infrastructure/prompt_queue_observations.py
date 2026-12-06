"""Machine-authenticated, ordered observations and verified command endings.

The Hub receive clock owns freshness. Transcript timestamps never refresh this
store. These records share the command database and cannot imply a new command.
"""
from __future__ import annotations

from contextlib import closing
import json
import time
from pathlib import Path

from fleet_core.prompt_queue import QueueError
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository

_DDL = {
    'native_followup_observations': '''CREATE TABLE native_followup_observations (
        session_id TEXT NOT NULL PRIMARY KEY, machine_id TEXT NOT NULL,
        node_boot_id TEXT NOT NULL, observation_sequence INTEGER NOT NULL CHECK(observation_sequence>0),
        received_s REAL NOT NULL CHECK(received_s>=0), observation_json TEXT NOT NULL)''',
    'native_followup_boots': '''CREATE TABLE native_followup_boots (
        machine_id TEXT NOT NULL, node_boot_id TEXT NOT NULL, retired INTEGER NOT NULL CHECK(retired IN (0,1)),
        PRIMARY KEY(machine_id,node_boot_id))''',
    'native_followup_bindings': '''CREATE TABLE native_followup_bindings (
        session_id TEXT NOT NULL, node_boot_id TEXT NOT NULL, machine_id TEXT NOT NULL,
        observation_json TEXT NOT NULL, PRIMARY KEY(session_id,node_boot_id))''',
    'native_followup_completions': '''CREATE TABLE native_followup_completions (
        command_id TEXT NOT NULL PRIMARY KEY REFERENCES supervisor_commands(command_id),
        execution TEXT NOT NULL CHECK(execution IN ('succeeded','failed','rejected')),
        target_digest TEXT NOT NULL CHECK(length(target_digest)=64),
        acknowledged INTEGER NOT NULL DEFAULT 0 CHECK(acknowledged IN (0,1)))''',
}


class PromptQueueObservations:
    def __init__(self, db_path: Path, *, clock=time.time):
        self.commands = SupervisorCommandRepository(db_path)
        self.clock = clock

    def init(self):
        with closing(self.commands._connect()) as conn:
            conn.execute('BEGIN IMMEDIATE')
            version = conn.execute("SELECT value FROM supervisor_meta WHERE key='native_followup_schema'").fetchone()
            if version is None:
                for name, ddl in _DDL.items():
                    if conn.execute('SELECT 1 FROM sqlite_master WHERE name=?',(name,)).fetchone():
                        raise QueueError('queue_unavailable',503)
                    conn.execute(ddl)
                conn.execute("INSERT INTO supervisor_meta VALUES ('native_followup_schema','1')")
            elif version['value'] != '1':
                raise QueueError('queue_unavailable',503)
            for name, ddl in _DDL.items():
                stored = conn.execute('SELECT sql FROM sqlite_master WHERE name=?',(name,)).fetchone()
                if not stored or ''.join(stored['sql'].split()).lower() != ''.join(ddl.split()).lower():
                    raise QueueError('queue_unavailable',503)
            conn.commit()

    def put(self, machine: str, observations: list[dict]):
        now = self.clock()
        with closing(self.commands._connect()) as conn:
            conn.execute('BEGIN IMMEDIATE')
            for value in observations:
                boot = value['node_boot_id']
                known = conn.execute('SELECT retired FROM native_followup_boots WHERE machine_id=? AND node_boot_id=?', (machine,boot)).fetchone()
                if known and known['retired']:
                    continue
                if known is None:
                    conn.execute('UPDATE native_followup_boots SET retired=1 WHERE machine_id=?',(machine,))
                    conn.execute('INSERT INTO native_followup_boots VALUES (?,?,0)',(machine,boot))
                old = conn.execute('SELECT * FROM native_followup_observations WHERE session_id=?',(value['session_id'],)).fetchone()
                if old and old['machine_id'] != machine:
                    raise QueueError('queue_target_changed',409)
                if old and old['node_boot_id'] == boot and old['observation_sequence'] >= value['observation_sequence']:
                    continue
                # The first machine-authenticated queue-capable observation
                # permanently establishes participation in the queue lane.
                # A later revoked/unsupported observation may make admission
                # fail closed, but cannot make legacy direct admission bypass
                # the lane guard by deleting the durable participation row.
                if value.get('queued_followup_v1') is True:
                    from hub.domain.prompt_queue import target_digest_from_session
                    conn.execute(
                        'INSERT OR IGNORE INTO prompt_queue_sessions '
                        '(session_id,target_digest,revision,next_position,updated_s) '
                        'VALUES (?,?,1,1,?)',
                        (value['session_id'], target_digest_from_session(value), now),
                    )
                conn.execute('INSERT INTO native_followup_bindings VALUES (?,?,?,?) '
                    'ON CONFLICT(session_id,node_boot_id) DO UPDATE SET observation_json=excluded.observation_json',
                    (value['session_id'],boot,machine,json.dumps(value,sort_keys=True,separators=(',',':'))))
                conn.execute('INSERT INTO native_followup_observations VALUES (?,?,?,?,?,?) '
                    'ON CONFLICT(session_id) DO UPDATE SET machine_id=excluded.machine_id,node_boot_id=excluded.node_boot_id,'
                    'observation_sequence=excluded.observation_sequence,received_s=excluded.received_s,observation_json=excluded.observation_json',
                    (value['session_id'],machine,boot,value['observation_sequence'],now,json.dumps(value,sort_keys=True,separators=(',',':'))))
            conn.commit()

    def get(self, session_id: str):
        with closing(self.commands._connect()) as conn:
            row = conn.execute('SELECT o.* FROM native_followup_observations o JOIN native_followup_boots b '
                'ON b.machine_id=o.machine_id AND b.node_boot_id=o.node_boot_id WHERE o.session_id=? AND b.retired=0',(session_id,)).fetchone()
            return {**json.loads(row['observation_json']), 'received_s':row['received_s']} if row else None

    def binding_for_boot(self, session_id: str, boot: str):
        with closing(self.commands._connect()) as conn:
            row=conn.execute('SELECT observation_json FROM native_followup_bindings WHERE session_id=? AND node_boot_id=?',(session_id,boot)).fetchone()
            return json.loads(row['observation_json']) if row else None

    def completion_acknowledged(self, command_id: str, target_digest: str):
        with closing(self.commands._connect()) as conn:
            return conn.execute("SELECT 1 FROM native_followup_completions WHERE command_id=? AND target_digest=? AND acknowledged=1 AND execution IN ('failed','rejected')",(command_id,target_digest)).fetchone() is not None

    def latest_command(self, session_id: str, attempt_id: str):
        with closing(self.commands._connect()) as conn:
            row = conn.execute("SELECT * FROM supervisor_commands WHERE session_id=? AND attempt_id=? AND action='append_user_turn' ORDER BY issued_s DESC,rowid DESC LIMIT 1", (session_id,attempt_id)).fetchone()
            return self.commands._decode(row)

    def record_completion(self, scope, evidence):
        if evidence.command_id is None or evidence.execution not in {'succeeded','failed','rejected'}:
            return
        with closing(self.commands._connect()) as conn:
            conn.execute('BEGIN IMMEDIATE')
            cmd = conn.execute('SELECT * FROM supervisor_commands WHERE command_id=?',(evidence.command_id,)).fetchone()
            if (cmd is None or cmd['session_id'] != scope.session_id or cmd['attempt_id'] != evidence.attempt_id
                    or cmd['machine_id'] != scope.machine_id or cmd['action'] != 'append_user_turn'):
                raise QueueError('queue_target_changed',409)
            old = conn.execute('SELECT * FROM native_followup_completions WHERE command_id=?',(evidence.command_id,)).fetchone()
            if old and (old['execution'] != evidence.execution or old['target_digest'] != evidence.target_digest):
                raise QueueError('execution_evidence_conflict',409)
            if old and old['acknowledged']:
                conn.commit()
                return
            conn.execute('INSERT OR IGNORE INTO native_followup_completions(command_id,execution,target_digest) VALUES (?,?,?)',
                         (evidence.command_id,evidence.execution,evidence.target_digest))
            if evidence.execution in {'failed','rejected'}:
                conn.execute("INSERT OR IGNORE INTO prompt_queue_sessions(session_id,target_digest,revision,next_position,updated_s) VALUES (?,?,1,1,?)", (scope.session_id,scope.target_digest,self.clock()))
                changed=conn.execute("UPDATE prompt_queue_sessions SET barrier_code='review_required',barrier_command_id=?,revision=revision+1,updated_s=? WHERE session_id=? AND barrier_code=''", (evidence.command_id,self.clock(),scope.session_id))
                if changed.rowcount:
                    revision=conn.execute('SELECT revision FROM prompt_queue_sessions WHERE session_id=?',(scope.session_id,)).fetchone()[0]
                    conn.execute("INSERT INTO prompt_queue_events(session_id,revision,item_id,kind,reason_code,actor_id,submitter_id,created_s) VALUES (?,?,NULL,'review_required',?,'','',?)",(scope.session_id,revision,evidence.reason_code,self.clock()))
            conn.commit()
