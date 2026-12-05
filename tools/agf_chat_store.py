"""Bounded operator-scoped references, never native credentials or transcripts."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import hashlib
import json
from pathlib import Path
import re

from fleet_core.provider_accounts import account_id as validate_account
from session_schema import is_valid_session_id
from tools.agf_auth_store import auth_root
from tools.private_json_store import PrivateJsonStore
from tools.provider_accounts_cli import AccountCliError

MAX_RECORDS, MAX_BYTES = 100, 65536
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
_RECORD = re.compile(r'chat_[a-f0-9]{32}\Z')
_TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_:.-]{0,127}\Z')
_TASK = re.compile(r't-[a-f0-9]{12,32}\Z')
_COMMAND = re.compile(r'cmd_[a-f0-9]{32}\Z')


@dataclass(frozen=True)
class ChatRecord:
    record_id: str
    machine: str
    project: str
    account_id: str | None
    task_id: str | None = None
    session_id: str | None = None
    cursor: str = '0'
    phase: str = 'new'
    pending: dict | None = None
    turn_command: str | None = None
    revision: int = 0

    @classmethod
    def parse(cls, raw: dict) -> ChatRecord:
        if not isinstance(raw, dict) or set(raw) != set(cls.__dataclass_fields__):
            raise ValueError('invalid_chat_record')
        value = cls(**raw)
        if (not isinstance(value.record_id, str) or not _RECORD.fullmatch(value.record_id)
                or any(not isinstance(v, str) or not _ID.fullmatch(v) for v in (value.machine, value.project))
                or type(value.revision) is not int or not 0 <= value.revision < 2**53
                or not isinstance(value.phase, str)
                or value.phase not in {'new', 'active', 'idle', 'unknown', 'closed'}
                or not isinstance(value.cursor, str) or not value.cursor.isascii()
                or not value.cursor.isdecimal() or len(value.cursor) > 19
                or str(int(value.cursor)) != value.cursor or int(value.cursor) > 2**63 - 1):
            raise ValueError('invalid_chat_record')
        if value.account_id is not None:
            validate_account(value.account_id)
        if value.task_id is not None and (not isinstance(value.task_id, str) or not _TASK.fullmatch(value.task_id)):
            raise ValueError('invalid_chat_record')
        if value.session_id is not None and (not value.task_id or not is_valid_session_id(value.session_id)):
            raise ValueError('invalid_chat_record')
        if value.turn_command is not None and (not value.session_id or not isinstance(value.turn_command, str)
                                               or not _COMMAND.fullmatch(value.turn_command)):
            raise ValueError('invalid_chat_record')
        pending = value.pending
        if pending is not None:
            if (not isinstance(pending, dict) or set(pending) - {'kind', 'token', 'digest', 'request_id', 'selected', 'command_id'}
                    or not {'kind', 'token', 'digest'}.issubset(pending)
                    or pending['kind'] not in {'task', 'message', 'answer', 'cancel'}
                    or not isinstance(pending['token'], str) or not _TOKEN.fullmatch(pending['token'])
                    or not isinstance(pending['digest'], str) or not re.fullmatch('[a-f0-9]{64}', pending['digest'])):
                raise ValueError('invalid_chat_record')
            for key in ('request_id', 'selected'):
                if key in pending and (not isinstance(pending[key], str) or not _TOKEN.fullmatch(pending[key])):
                    raise ValueError('invalid_chat_record')
            if pending['kind'] == 'answer' and not {'request_id', 'selected'}.issubset(pending):
                raise ValueError('invalid_chat_record')
            if 'command_id' in pending and (not isinstance(pending['command_id'], str)
                                             or not _COMMAND.fullmatch(pending['command_id'])):
                raise ValueError('invalid_chat_record')
        return value


class ChatStore(PrivateJsonStore):
    def __init__(self, origin: str, operator_id: str, root: Path | None = None):
        if not isinstance(operator_id, str) or not 1 <= len(operator_id) <= 128:
            raise AccountCliError('chat_store_invalid')
        self.origin, self.operator_id = origin, operator_id
        key = hashlib.sha256(json.dumps([origin, operator_id], separators=(',', ':')).encode()).hexdigest()
        super().__init__(root if root is not None else auth_root() / 'chat', key + '.json',
                         max_bytes=MAX_BYTES, error_prefix='chat_store', busy_code='chat_store_busy')

    def empty(self) -> dict:
        return {'schema': 1, 'origin': self.origin, 'operator_id': self.operator_id, 'records': []}

    def _validate(self, value: dict) -> None:
        if (not isinstance(value, dict) or set(value) != set(self.empty())
                or type(value['schema']) is not int or value['schema'] != 1
                or value['origin'] != self.origin or value['operator_id'] != self.operator_id
                or not isinstance(value['records'], list) or len(value['records']) > MAX_RECORDS):
            raise ValueError('invalid_chat_store')
        ids = {ChatRecord.parse(raw).record_id for raw in value['records']}
        if len(ids) != len(value['records']):
            raise ValueError('invalid_chat_store')

    def list(self) -> list[ChatRecord]:
        with self.reading():
            return [ChatRecord.parse(raw) for raw in self.read()['records']]

    def load(self, record_id: str) -> ChatRecord:
        result = next((row for row in self.list() if row.record_id == record_id), None)
        if result is None:
            raise AccountCliError('chat_record_missing')
        return result

    def save(self, record: ChatRecord, *, expected_revision: int | None) -> ChatRecord:
        ChatRecord.parse(asdict(record))
        with self.locked():
            value = self.read()
            rows = {row['record_id']: row for row in value['records']}
            old = rows.get(record.record_id)
            if (old['revision'] if old else None) != expected_revision:
                raise AccountCliError('chat_record_changed')
            if old and any(old[key] != getattr(record, key) for key in ('machine', 'project', 'account_id')):
                raise AccountCliError('chat_binding_changed')
            if old and any(old[key] is not None and old[key] != getattr(record, key) for key in ('task_id', 'session_id')):
                raise AccountCliError('chat_binding_changed')
            updated = replace(record, revision=(expected_revision or 0) + 1)
            rows.pop(record.record_id, None)
            rows[record.record_id] = asdict(updated)
            value['records'] = list(rows.values())
            while (len(value['records']) > MAX_RECORDS or
                   len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()) > MAX_BYTES):
                victim = next((row for row in value['records'] if row['record_id'] != record.record_id
                               and row['phase'] == 'closed' and row['pending'] is None), None)
                if victim is None:
                    raise AccountCliError('chat_store_full')
                value['records'].remove(victim)
            self.write(value)
            return updated
