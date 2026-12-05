"""Origin-scoped private Fleet CLI credentials; no provider or runner secrets."""
import hashlib
import os
from pathlib import Path
import re

from tools.private_json_store import PrivateJsonStore

_SECRET = re.compile(r'[A-Za-z0-9_-]{43}\Z')
MAX_ACCOUNTS = 16
MAX_BYTES = 32768


def public_user(value):
    """A scalar-only identity projection shared by login and status."""
    if not isinstance(value, dict) or value.get('role') not in ('admin', 'user'):
        raise ValueError('invalid_user')
    for key, size in (('id', 128), ('email', 254), ('name', 80)):
        field = value.get(key, '' if key == 'name' else None)
        if not isinstance(field, str) or len(field) > size or (key != 'name' and not field):
            raise ValueError('invalid_user')
    return {key: value.get(key, '') for key in ('id', 'email', 'name', 'role')}


def auth_root():
    return Path(os.environ.get('AGF_AUTH_DIR') or Path.home() / '.config' / 'agent-fleet' / 'cli-auth').absolute()


class AuthStore(PrivateJsonStore):
    def __init__(self, origin, root=None):
        self.origin = origin
        super().__init__(root if root is not None else auth_root(),
                         hashlib.sha256(origin.encode('utf-8')).hexdigest() + '.json',
                         max_bytes=MAX_BYTES, error_prefix='fleet_auth_store', busy_code='fleet_login_busy')

    def empty(self):
        return {'schema': 1, 'origin': self.origin}

    def _validate(self, value):
        if (not isinstance(value, dict) or type(value.get('schema')) is not int
                or value['schema'] not in (1, 2) or value.get('origin') != self.origin
                or set(value) - {'schema', 'origin', 'token', 'pending', 'accounts'}):
            raise ValueError()
        for key in ('token', 'pending'):
            if key in value and (not isinstance(value[key], str) or not _SECRET.fullmatch(value[key])):
                raise ValueError()
        if value['schema'] == 1:
            if 'accounts' in value:
                raise ValueError()
            return
        entries = value.get('accounts')
        if not isinstance(entries, list) or len(entries) > MAX_ACCOUNTS:
            raise ValueError()
        ids, tokens = set(), set()
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {'token', 'user'}:
                raise ValueError()
            token = entry['token']
            if not isinstance(token, str) or not _SECRET.fullmatch(token) or token in tokens:
                raise ValueError()
            user = public_user(entry['user'])
            if entry['user'] != user or user['id'] in ids:
                raise ValueError()
            ids.add(user['id'])
            tokens.add(token)
        if value.get('token') and value['token'] not in tokens:
            raise ValueError()
