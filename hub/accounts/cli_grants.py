"""Short-lived device approval; standard revocable account sessions remain authoritative.

The device chooses a random session secret before sending a request. Only its
hash is stored. Approval activates that exact credential, so a lost response
cannot strand a generated bearer token or create another session on replay.
"""
import re
import secrets

from hub.accounts.store import REVOCABLE_SESSION_EXPIRY, digest, fail

TTL = 300
INTERVAL = 2
_SECRET = re.compile(r'[A-Za-z0-9_-]{43}\Z')
_CODE = re.compile(r'[A-HJ-NP-Z2-9]{8}\Z')
_COLUMNS = {'secret', 'code', 'created', 'expires', 'state', 'user_id'}


def migrate(db):
    """Called inside AccountStore's serialized migration transaction."""
    db.execute('CREATE TABLE IF NOT EXISTS cli_auth_schema (id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL)')
    versions = db.execute('SELECT id,version FROM cli_auth_schema').fetchall()
    if versions and (len(versions) != 1 or tuple(versions[0]) != (1, 1)):
        raise ValueError('unsupported_cli_auth_schema')
    db.execute('''CREATE TABLE IF NOT EXISTS cli_auth_grants (
        secret TEXT PRIMARY KEY, code TEXT NOT NULL UNIQUE,
        created REAL NOT NULL, expires REAL NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('pending','approved','cancelled')),
        user_id TEXT REFERENCES users(id))''')
    columns = {r['name']: r for r in db.execute('PRAGMA table_info(cli_auth_grants)')}
    expected = {'secret': ('TEXT', 0, 1), 'code': ('TEXT', 1, 0), 'created': ('REAL', 1, 0),
                'expires': ('REAL', 1, 0), 'state': ('TEXT', 1, 0), 'user_id': ('TEXT', 0, 0)}
    if (set(columns) != _COLUMNS or any((columns[k]['type'], columns[k]['notnull'], columns[k]['pk']) != v
            for k, v in expected.items())):
        raise ValueError('invalid_cli_auth_schema')
    # Explicit indexes also repair databases upgraded from the earliest schema.
    db.execute('CREATE UNIQUE INDEX IF NOT EXISTS cli_auth_code ON cli_auth_grants(code)')
    db.execute('CREATE INDEX IF NOT EXISTS cli_auth_expiry ON cli_auth_grants(expires)')
    db.execute('INSERT OR IGNORE INTO cli_auth_schema VALUES (1,1)')


def _secret(value):
    if not isinstance(value, str) or not _SECRET.fullmatch(value):
        fail('invalid_device_secret', '登录请求无效')
    return digest(value)


def _code(value):
    if not isinstance(value, str) or len(value) > 9:
        fail('invalid_user_code', '授权链接无效，请从 agf login 打开')
    value = value.upper().replace('-', '')
    if not _CODE.fullmatch(value):
        fail('invalid_user_code', '授权链接无效，请从 agf login 打开')
    return value


class CliGrants:
    def __init__(self, store):
        self.store = store

    def start(self, secret):
        key, now = _secret(secret), self.store.clock()
        with self.store.connect() as db:
            row = db.execute('SELECT * FROM cli_auth_grants WHERE secret=?', (key,)).fetchone()
            if row:
                if row['expires'] <= now or row['state'] == 'cancelled':
                    fail('device_authorization_expired', '本次登录已结束，请重新执行 agf login', 410)
            else:
                db.execute('DELETE FROM cli_auth_grants WHERE expires<=?', (now,))
                if db.execute('SELECT COUNT(*) FROM cli_auth_grants').fetchone()[0] >= 1000:
                    fail('rate_limited', '登录请求过多，请稍后重试', 429)
                if db.execute('SELECT 1 FROM sessions WHERE token=?', (key,)).fetchone():
                    fail('invalid_device_secret', '登录请求无效', 409)
                for _ in range(8):
                    code = ''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(8))
                    if not db.execute('SELECT 1 FROM cli_auth_grants WHERE code=?', (code,)).fetchone():
                        break
                else:
                    fail('login_unavailable', '登录暂不可用', 503)
                db.execute('INSERT INTO cli_auth_grants VALUES (?,?,?,?,?,NULL)',
                           (key, code, now, now + TTL, 'pending'))
                row = db.execute('SELECT * FROM cli_auth_grants WHERE secret=?', (key,)).fetchone()
            code = row['code']
            grant = code[:4] + '-' + code[4:]
            return {'ok': True, 'grant': grant, 'user_code': grant,
                    'expires_in': max(0, int(row['expires'] - now)), 'interval': INTERVAL}

    @staticmethod
    def _choice(row):
        return {key: row[key] for key in ('id', 'email', 'name', 'role')}

    def _browser(self, db, browser_token, now):
        user = self._identity(db, digest(browser_token), now)
        if not user:
            fail('unauthorized', '请先登录 Fleet 网页', 401)
        return user

    def options(self, grant, browser_token):
        code, now = _code(grant), self.store.clock()
        with self.store.connect(write=False) as db:
            row = db.execute('SELECT * FROM cli_auth_grants WHERE code=?', (code,)).fetchone()
            if not row or row['expires'] <= now:
                fail('device_authorization_expired', '登录请求已过期，请重新执行 agf login', 410)
            browser = self._browser(db, browser_token, now)
            if row['state'] != 'pending':
                fail('device_authorization_finished', '本次登录已结束', 409)
            # An admin catalog is not proof of another user's authentication.
            # Only the browser's authenticated identity may authorize a token.
            return {'ok': True, 'accounts': [self._choice(browser)]}

    def poll(self, secret):
        key, now = _secret(secret), self.store.clock()
        with self.store.connect(write=False) as db:
            row = db.execute('SELECT * FROM cli_auth_grants WHERE secret=?', (key,)).fetchone()
            if not row or row['expires'] <= now:
                return {'ok': True, 'state': 'expired'}
            if row['state'] == 'pending':
                return {'ok': True, 'state': 'pending'}
            user = self._identity(db, key, now) if row['state'] == 'approved' else None
            return ({'ok': True, 'state': 'authorized', 'user': self.store.public(user)} if user
                    else {'ok': True, 'state': 'revoked'})

    @staticmethod
    def _identity(db, key, now):
        return db.execute('SELECT users.* FROM sessions JOIN users ON users.id=sessions.user_id '
                          'WHERE token=? AND expires>? AND active=1', (key, now)).fetchone()

    def approve(self, code, browser_token, expected_user):
        code, now = _code(code), self.store.clock()
        if not isinstance(expected_user, str) or not 1 <= len(expected_user) <= 128:
            fail('invalid_arguments', '登录请求字段无效')
        with self.store.connect() as db:
            # Revalidate inside the same write transaction as activation.
            browser = self._browser(db, browser_token, now)
            if browser['id'] != expected_user:
                fail('account_changed', '网页账号已改变，请刷新身份并重新确认', 409)
            user = db.execute('SELECT * FROM users WHERE id=? AND active=1', (expected_user,)).fetchone()
            if not user:
                fail('account_changed', '所选 Fleet 账号已不可用，请刷新页面', 409)
            row = db.execute('SELECT * FROM cli_auth_grants WHERE code=?', (code,)).fetchone()
            if not row or row['expires'] <= now:
                fail('device_authorization_expired', '授权链接无效或已过期', 410)
            if row['state'] != 'pending':
                # Idempotent approval never resurrects a revoked credential.
                if (row['state'] == 'approved' and row['user_id'] == user['id']
                        and self._identity(db, row['secret'], now)):
                    return {'ok': True, 'state': 'authorized'}
                fail('device_authorization_finished', '本次登录已结束', 409)
            db.execute('INSERT INTO sessions VALUES (?,?,?,?)',
                       (row['secret'], user['id'], now, REVOCABLE_SESSION_EXPIRY))
            db.execute("UPDATE cli_auth_grants SET state='approved',user_id=? WHERE secret=?",
                       (user['id'], row['secret']))
            return {'ok': True, 'state': 'authorized'}

    def cancel(self, secret):
        key = _secret(secret)
        with self.store.connect() as db:
            row = db.execute('SELECT * FROM cli_auth_grants WHERE secret=?', (key,)).fetchone()
            if row:
                db.execute("UPDATE cli_auth_grants SET state='cancelled' WHERE secret=?", (key,))
            # Grant expiry/GC must not prevent the device from revoking its
            # already activated credential after an interrupted login.
            db.execute('DELETE FROM sessions WHERE token=?', (key,))
        return {'ok': True, 'state': 'revoked'}
