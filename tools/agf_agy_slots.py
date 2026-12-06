"""Stable local menu references, never Google credentials or provider profiles."""
from __future__ import annotations

import hashlib
import json
import secrets
import sys
import time
from contextlib import contextmanager, ExitStack

from fleet_core.provider_accounts import account_id, client_token
from tools.agf_auth_store import auth_root
from tools.private_json_store import PrivateJsonStore
from tools.provider_accounts_cli import AccountCliError

DEFAULT_SLOTS = 10
MAX_EXISTING_SLOTS = 200


class AccountSlots(PrivateJsonStore):
    def __init__(self, origin, operator, machine, root=None):
        self.scope = [origin, operator, machine]
        key = hashlib.sha256(json.dumps(self.scope, separators=(',', ':')).encode()).hexdigest()
        super().__init__(root if root is not None else auth_root() / 'agy-slots', key + '.json',
                         max_bytes=65536, error_prefix='account_slots_store', busy_code='account_slots_busy')

    def empty(self):
        return {'schema': 1, 'scope': self.scope, 'slots': [None] * DEFAULT_SLOTS}

    @contextmanager
    def locked(self):
        # Retry acquisition only, never replay the body or its HTTP request.
        deadline = time.monotonic() + 3
        with ExitStack() as stack:
            while True:
                try:
                    stack.enter_context(super().locked())
                    break
                except AccountCliError as exc:
                    if str(exc) != 'account_slots_busy' or time.monotonic() >= deadline:
                        raise
                    time.sleep(.05)
            yield self

    def _validate(self, value):
        if (not isinstance(value, dict) or set(value) != {'schema', 'scope', 'slots'}
                or type(value['schema']) is not int or value['schema'] != 1 or value['scope'] != self.scope
                or not isinstance(value['slots'], list) or not DEFAULT_SLOTS <= len(value['slots']) <= MAX_EXISTING_SLOTS):
            raise ValueError('invalid_account_slots')
        identifiers, tokens = set(), set()
        for entry in value['slots']:
            if entry is None:
                continue
            if not isinstance(entry, dict):
                raise ValueError('invalid_account_slot')
            if set(entry) == {'account_id'}:
                identifier = account_id(entry['account_id'])
                if identifier in identifiers:
                    raise ValueError('duplicate_account_slot')
                identifiers.add(identifier)
            elif set(entry) == {'name', 'token'}:
                token = client_token(entry['token'])
                name = entry['name']
                if (token in tokens or not isinstance(name, str) or not 1 <= len(name) <= 80
                        or name != name.strip() or any(ord(c) < 32 or ord(c) == 127 for c in name)):
                    raise ValueError('invalid_pending_slot')
                tokens.add(token)
            else:
                raise ValueError('invalid_account_slot')

    def reconcile(self, value, rows):
        """Preserve old bindings, including missing IDs and unresolved creations."""
        identifiers = [account_id(row.get('account_id')) for row in rows]
        if len(identifiers) != len(set(identifiers)) or len(rows) > MAX_EXISTING_SLOTS:
            raise AccountCliError('invalid_response')
        slots = value['slots']
        known = {entry['account_id'] for entry in slots if entry and 'account_id' in entry}
        # A lost create response may already appear in the live directory. Only
        # replaying its saved token can prove which account belongs to that slot.
        if not any(entry and 'token' in entry for entry in slots):
            for identifier in identifiers:
                if identifier not in known:
                    if None in slots:
                        slots[slots.index(None)] = {'account_id': identifier}
                    elif len(slots) < MAX_EXISTING_SLOTS:
                        slots.append({'account_id': identifier})
                    else:
                        raise AccountCliError('account_slots_full')
                    known.add(identifier)
        numbers = {entry['account_id']: i for i, entry in enumerate(slots, 1)
                   if entry and 'account_id' in entry}
        return sorted([{**row, 'account_number': numbers.get(row['account_id'])} for row in rows],
                      key=lambda row: row['account_number'] or MAX_EXISTING_SLOTS + 1)

    def bind_rows(self, rows):
        with self.locked():
            value = self.read()
            before = json.dumps(value, sort_keys=True)
            result = self.reconcile(value, rows)
            if json.dumps(value, sort_keys=True) != before:
                self.write(value)
            return result

    def create(self, client, fetch_rows, *, number=None, name=None):
        """Reserve before POST; serialize local creates, not the OAuth wait."""
        with self.locked():
            value = self.read()
            rows = self.reconcile(value, fetch_rows())
            slots = value['slots']
            if number is None:
                pending = [i for i, entry in enumerate(slots, 1)
                           if entry and entry.get('name') == name and 'token' in entry]
                matches = [row for row in rows if row.get('name') == name]
                if pending:
                    number = pending[0]
                elif len(matches) > 1:
                    raise AccountCliError('profile_ambiguous_use_account_id')
                elif matches:
                    self.write(value)
                    return matches[0]
                else:
                    number = next((i for i, entry in enumerate(slots[:DEFAULT_SLOTS], 1) if entry is None), None)
            if number is None or not 1 <= number <= len(slots):
                raise AccountCliError('account_slots_full')
            entry = slots[number - 1]
            if entry and 'account_id' in entry:
                self.write(value)
                match = next((row for row in rows if row['account_id'] == entry['account_id']), None)
                if match is None:
                    raise AccountCliError('account_slot_unavailable')
                return match
            if entry is None:
                if number > DEFAULT_SLOTS or len(rows) >= DEFAULT_SLOTS:
                    raise AccountCliError('account_slots_full')
                if any(item and 'token' in item for item in slots):
                    raise AccountCliError('account_creation_pending')
                if name is not None:
                    # Preserve named creation's existing cross-client idempotency contract.
                    identity = json.dumps([self.scope[0], self.scope[1].lower(), self.scope[2], name],
                                          ensure_ascii=False).encode()
                    token = 'agf-profile-' + hashlib.sha256(identity).hexdigest()
                else:
                    token = 'agf-slot-' + secrets.token_hex(16)
                entry = {'name': name or f'AGY 账号 {number}', 'token': token}
                slots[number - 1] = entry
            self.write(value)
            print(f'创建账号 [{number}]；回执未知时可重新运行 agf agy login -{number} 恢复创建。', file=sys.stderr)
            print('create_client_token=' + entry['token'], file=sys.stderr, flush=True)
            response = client.request('/api/machines/' + self.scope[2] + '/provider-accounts',
                                      {'name': entry['name'], 'client_token': entry['token']})
            row = response.get('account')
            if (not isinstance(row, dict) or row.get('machine') != self.scope[2]
                    or row.get('name') != entry['name']):
                raise AccountCliError('invalid_response')
            try:
                identifier = account_id(row.get('account_id'))
            except ValueError:
                raise AccountCliError('invalid_response') from None
            if any(item and item.get('account_id') == identifier for item in slots):
                raise AccountCliError('invalid_response')
            slots[number - 1] = {'account_id': identifier}
            self.write(value)
            return {**row, 'account_number': number}
