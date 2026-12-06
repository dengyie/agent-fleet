"""Read only the Google email of the exact current, owned native login flow."""
import hashlib
import json
import os
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from tools import agf_agy_identity as identity


@pytest.fixture
def local_account(tmp_path):
    owner = 'fixture-owner'
    identifier = 'pa_' + 'a' * 32
    command = 'cmd_' + 'b' * 32
    root = tmp_path / 'manifests' / 'provider-accounts'
    directory = root / hashlib.sha256(identifier.encode()).hexdigest()
    logs = directory / 'profile' / 'antigravity-acp' / 'log'
    logs.mkdir(parents=True)
    root.chmod(0o700)
    directory.chmod(0o700)
    digest = hashlib.sha256(owner.encode()).hexdigest()
    state = {'schema': 1, 'account_id': identifier, 'owner_digest': digest,
             'revision': 5, 'last_revision': 5, 'generation': 3, 'state': 'ready',
             'logged_in': True, 'last_operation': 'submit_login'}
    operation = {'account_id': identifier, 'owner_digest': digest, 'revision': 5,
                 'operation': 'submit_login', 'command_id': 'cmd_' + 'c' * 32,
                 'login_command_id': command, 'pid': 123, 'expires_at': 1000.0}
    for name, value in [('state.json', state), ('operation.json', operation)]:
        path = directory / name
        path.write_text(json.dumps(value), encoding='utf-8')
        path.chmod(0o600)
    log = logs / 'acp-login-20261201_170909-123.log'
    log.write_text('[2026-12-01T17:09:09Z] consumerOAuth: authenticated successfully as actual@example.test\n'
                   'SECRET_REFRESH_TOKEN_MUST_NOT_ESCAPE\n', encoding='utf-8')
    os.utime(log, (900, 900))
    config = tmp_path / 'runner.yaml'
    config.write_text('hub: https://fleet.example.test\nmachine: local\n'
                      f'supervisor:\n  enabled: true\n  manifest_dir: {root.parent}\n', encoding='utf-8')
    row = {'account_id': identifier, 'machine': 'local', 'name': '2', 'revision': 5,
           'state': 'ready', 'enabled': True, 'login_command_id': command}
    kwargs = dict(config_path=config, origin='https://fleet.example.test', machine='local', owner_id=owner)
    return row, kwargs, directory, log


def test_owned_current_login_shows_actual_email_and_never_tokens(local_account):
    row, kwargs, directory, _ = local_account
    before = {p: p.read_bytes() for p in directory.rglob('*') if p.is_file()}
    result = identity.enrich([row], **kwargs)
    assert result[0]['google_identity'] == {'email': 'actual@example.test',
        'source': 'native_login_log', 'state': 'last_authenticated'}
    assert 'google_identity' not in row
    assert 'SECRET' not in json.dumps(result)
    assert {p: p.read_bytes() for p in directory.rglob('*') if p.is_file()} == before


def test_account_usage_is_read_only_scoped_and_has_no_process_metadata(local_account):
    from tools.supervisor.execution_capacity import ExecutionCapacity, CapacityKey
    row, kwargs, directory, _ = local_account
    pool = ExecutionCapacity(directory.parent.parent / 'execution-capacity', 2)
    lease = pool.try_acquire(CapacityKey('local', 'agy', row['account_id']), 'fixture-usage')
    try:
        before = (pool.root / 'capacity.json').read_bytes()
        value = identity.enrich([row], **kwargs)[0]
        assert value['execution_state'] == 'busy'
        assert 'pid' not in value and 'owner' not in value
        assert (pool.root / 'capacity.json').read_bytes() == before
        forged = {**row, 'execution_state': 'busy'}
        assert 'execution_state' not in identity.enrich([forged], **{**kwargs, 'machine': 'remote'})[0]
    finally:
        lease.release()
    assert identity.enrich([row], **kwargs)[0]['execution_state'] == 'idle'


def test_identity_log_scanner_uses_bounded_reads_and_handles_split_marker(monkeypatch):
    marker = 'consumerOAuth: authenticated successfully as split@example.test\n'
    data = ('x' * (identity._LOG_CHUNK_SIZE - len(marker) + 5) + '\n' + marker).encode('utf-8')
    reads = []

    class Stream:
        def __init__(self):
            self.offset = 0

        def read(self, size=-1):
            assert size >= 0
            reads.append(size)
            chunk = data[self.offset:self.offset + size]
            self.offset += len(chunk)
            return chunk

    @contextmanager
    def fake_open(path, limit, *, private=False):
        yield Stream(), SimpleNamespace(st_size=len(data))

    monkeypatch.setattr(identity, '_open_bounded', fake_open, raising=False)
    emails = identity._scan_emails(identity.Path('ignored.log'), 1 << 20, identity._SUCCESS)
    assert emails == {'split@example.test'}
    assert reads and max(reads) <= identity._LOG_CHUNK_SIZE


def test_identity_log_scanner_stops_after_second_email(monkeypatch):
    first = 'consumerOAuth: authenticated successfully as first@example.test\n'
    second = 'consumerOAuth: authenticated successfully as second@example.test\n'
    data = (first + second + ('x' * identity._LOG_CHUNK_SIZE * 4)).encode('utf-8')
    reads = []

    class Stream:
        def __init__(self):
            self.offset = 0

        def read(self, size=-1):
            assert size >= 0
            reads.append(size)
            chunk = data[self.offset:self.offset + size]
            self.offset += len(chunk)
            return chunk

    @contextmanager
    def fake_open(path, limit, *, private=False):
        yield Stream(), SimpleNamespace(st_size=len(data))

    monkeypatch.setattr(identity, '_open_bounded', fake_open, raising=False)
    emails = identity._scan_emails(identity.Path('ignored.log'), 1 << 20, identity._SUCCESS)
    assert len(emails) == 2
    assert sum(reads) < len(data)


def test_identity_log_scanner_does_not_accept_provisional_chunk_end_marker(monkeypatch):
    marker = 'consumerOAuth: authenticated successfully as split@example.test'
    data = (marker + '!').encode('utf-8')

    class Stream:
        def __init__(self):
            self.offset = 0

        def read(self, size=-1):
            chunk = data[self.offset:self.offset + size]
            self.offset += len(chunk)
            return chunk

    @contextmanager
    def fake_open(path, limit, *, private=False):
        yield Stream(), SimpleNamespace(st_size=len(data))

    monkeypatch.setattr(identity, '_open_bounded', fake_open, raising=False)
    assert identity._scan_emails(identity.Path('ignored.log'), 1 << 20, identity._SUCCESS) == set()


@pytest.mark.parametrize('mismatch', ['owner', 'hub', 'machine', 'revision', 'login', 'state', 'mtime', 'pid'])
def test_identity_never_crosses_account_node_owner_or_login_generation(local_account, mismatch):
    row, kwargs, directory, log = local_account
    if mismatch in {'owner', 'hub', 'machine'}:
        key = {'owner': 'owner_id', 'hub': 'origin', 'machine': 'machine'}[mismatch]
        kwargs[key] = 'other'
    elif mismatch == 'revision':
        row['revision'] += 1
    elif mismatch == 'login':
        row['login_command_id'] = 'cmd_' + 'd' * 32
    elif mismatch == 'state':
        row['state'] = 'failed'
    elif mismatch == 'mtime':
        os.utime(log, (1100, 1100))
    else:
        operation = json.loads((directory / 'operation.json').read_text())
        operation['pid'] = 456
        (directory / 'operation.json').write_text(json.dumps(operation), encoding='utf-8')
    assert 'google_identity' not in identity.enrich([row], **kwargs)[0]


@pytest.mark.parametrize('content', ['unrelated@example.test\n',
    'consumerOAuth: authenticated successfully as first@example.test\n'
    'consumerOAuth: authenticated successfully as second@example.test\n', 'x' * 1_048_577])
def test_missing_ambiguous_or_oversized_proof_remains_unknown(local_account, content):
    row, kwargs, _, log = local_account
    log.write_text(content, encoding='utf-8')
    os.utime(log, (900, 900))
    assert 'google_identity' not in identity.enrich([row], **kwargs)[0]


@pytest.mark.skipif(os.name == 'nt', reason='POSIX symlink fixture; Windows read guards are covered by CI')
def test_symlinked_login_log_is_not_followed(local_account, tmp_path):
    row, kwargs, _, log = local_account
    actual = tmp_path / 'other-owner.log'
    log.rename(actual)
    log.symlink_to(actual)
    assert 'google_identity' not in identity.enrich([row], **kwargs)[0]


def test_upstream_label_or_forged_identity_cannot_become_google_email(local_account):
    row, kwargs, _, _ = local_account
    row.update(name='fake@example.test', google_identity={'email': 'fake@example.test'})
    result = identity.enrich([row], **kwargs)[0]
    assert result['google_identity']['email'] == 'actual@example.test'
    kwargs['machine'] = 'remote'
    assert 'google_identity' not in identity.enrich([row], **kwargs)[0]


def test_excessive_matching_logs_do_not_use_partial_evidence(local_account):
    row, kwargs, _, log = local_account
    for number in range(17):
        (log.parent / f'acp-login-20261201_1709{number:02d}-123.log').write_text('', encoding='utf-8')
    assert 'google_identity' not in identity.enrich([row], **kwargs)[0]


@pytest.mark.parametrize('rows', [[None], ['bad'], {'accounts': []}])
def test_malformed_directory_is_rejected(local_account, rows):
    _, kwargs, _, _ = local_account
    with pytest.raises(ValueError):
        identity.enrich(rows, **kwargs)


@pytest.mark.parametrize('symlink', [False, pytest.param(True,
    marks=pytest.mark.skipif(os.name == 'nt', reason='POSIX symlink fixture'))])
def test_default_log_identity_is_only_historical_email(tmp_path, symlink):
    directory = tmp_path / 'antigravity-cli'
    logs = directory / 'log'
    logs.mkdir(parents=True)
    log = logs / 'cli-20261127_182721.log'
    log.write_text('I1127 18:27:22.084609     322 server_oauth.go:226] '
                   'OAuth: authenticated successfully as native@example.test\n'
                   'SECRET_REFRESH_TOKEN_MUST_NOT_ESCAPE\n', encoding='utf-8')
    before = log.read_bytes()
    if symlink:
        (directory / 'cli.log').symlink_to('log/' + log.name)
    else:
        log.rename(directory / 'cli.log')
        log = directory / 'cli.log'
    result = identity.native_default(tmp_path)
    assert result == {'email': 'native@example.test', 'source': 'native_login_log',
                      'state': 'last_authenticated'}
    assert log.read_bytes() == before and 'SECRET' not in json.dumps(result)


@pytest.mark.parametrize('content', [
    'account: forged@example.test\n',
    'prompt says OAuth: authenticated successfully as forged@example.test\n',
    'I1127 18:27:22.084609 322 server_oauth.go:226] OAuth: authenticated successfully as a@example.test\n'
    'I1127 18:28:22.084609 322 server_oauth.go:226] OAuth: authenticated successfully as b@example.test\n',
    'x' * 1_048_577, '\udcff',
], ids=['missing', 'prompt', 'ambiguous', 'oversized', 'encoding'])
def test_default_identity_missing_ambiguous_invalid_or_oversized_is_unknown(tmp_path, content):
    directory = tmp_path / 'antigravity-cli'
    logs = directory / 'log'
    logs.mkdir(parents=True)
    log = logs / 'cli-20261127_182721.log'
    log.write_bytes(content.encode('utf-8', 'surrogateescape'))
    log.rename(directory / 'cli.log')
    assert identity.native_default(tmp_path) is None


@pytest.mark.skipif(os.name == 'nt', reason='POSIX symlink fixture')
def test_default_identity_rejects_escaping_symlink(tmp_path):
    directory = tmp_path / 'antigravity-cli'
    logs = directory / 'log'
    logs.mkdir(parents=True)
    log = logs / 'cli-20261127_182721.log'
    log.write_text('I1127 18:27:22.084609 322 server_oauth.go:226] '
                   'OAuth: authenticated successfully as other@example.test\n', encoding='utf-8')
    outside = tmp_path / 'outside.log'
    log.rename(outside)
    (directory / 'cli.log').symlink_to(outside)
    assert identity.native_default(tmp_path) is None


@pytest.mark.skipif(os.name == 'nt', reason='POSIX symlink fixture')
def test_default_identity_rejects_symlink_chain(tmp_path):
    directory = tmp_path / 'antigravity-cli'
    logs = directory / 'log'
    logs.mkdir(parents=True)
    target = logs / 'cli-20261127_182721.log'
    target.write_text('I1127 18:27:22.084609 322 server_oauth.go:226] '
                      'OAuth: authenticated successfully as native@example.test\n', encoding='utf-8')
    indirect = logs / 'other.log'
    indirect.symlink_to(target)
    (directory / 'cli.log').symlink_to('log/other.log')
    assert identity.native_default(tmp_path) is None


def test_native_profile_identity_is_separate_from_acp_and_owner_bound(local_account):
    row, kwargs, directory, _ = local_account
    native = directory / 'profile' / 'native-home' / '.gemini' / 'antigravity-cli'
    logs = native / 'log'
    logs.mkdir(parents=True)
    (directory / 'profile').chmod(0o700)
    (directory / 'profile' / 'native-home').chmod(0o700)
    log = logs / 'cli-20261206_120000.log'
    log.write_text('I1206 12:00:00.000000 322 server_oauth.go:226] '
                   'OAuth: authenticated successfully as native@example.test\n', encoding='utf-8')
    log.rename(native / 'cli.log')
    value = identity.enrich([row], **kwargs)[0]
    assert value['native_profile_state'] == 'last_authenticated'
    assert value['native_google_identity'] == {
        'email': 'native@example.test', 'source': 'native_login_log',
        'state': 'last_authenticated'}
    # ACP's historical login evidence remains a distinct field.
    assert value['google_identity']['email'] == 'actual@example.test'
    assert identity.native_google_identity(directory.parent, row, 'wrong-owner') is None


def test_native_profile_reports_uninitialized_without_creating_or_reading_tokens(local_account):
    row, kwargs, directory, _ = local_account
    (directory / 'profile').chmod(0o700)
    before = {p: p.read_bytes() for p in directory.rglob('*') if p.is_file()}
    value = identity.enrich([row], **kwargs)[0]
    assert value['native_profile_state'] == 'uninitialized'
    assert 'native_google_identity' not in value
    assert {p: p.read_bytes() for p in directory.rglob('*') if p.is_file()} == before


@pytest.fixture
def native_account(local_account):
    row, kwargs, directory, _ = local_account
    profile = directory / 'profile'
    home = profile / 'native-home'
    native = home / '.gemini' / 'antigravity-cli'
    native.mkdir(parents=True)
    profile.chmod(0o700)
    home.chmod(0o700)
    log = native / 'cli.log'
    log.write_text('I1206 12:00:00.000000 322 server_oauth.go:226] '
                   'OAuth: authenticated successfully as native@example.test\n', encoding='utf-8')
    return row, kwargs, directory, log


@pytest.mark.parametrize('acp_state', ['signed_out', 'failed', 'disabled', 'waiting'])
def test_native_identity_does_not_depend_on_acp_ready(native_account, acp_state):
    row, kwargs, directory, _ = native_account
    row['state'] = acp_state
    state = json.loads((directory / 'state.json').read_text(encoding='utf-8'))
    state.update(state=acp_state, logged_in=False)
    (directory / 'state.json').write_text(json.dumps(state), encoding='utf-8')
    value = identity.enrich([row], **kwargs)[0]
    assert 'google_identity' not in value
    assert value['native_profile_state'] == 'last_authenticated'
    assert value['native_google_identity']['email'] == 'native@example.test'
    assert value['state'] == acp_state


def test_native_identity_reads_only_state_and_allowlisted_log(native_account, monkeypatch):
    row, kwargs, directory, log = native_account
    token = log.parent / 'oauth_creds.json'
    token.write_text('TOKEN_MUST_NOT_BE_READ', encoding='utf-8')
    token.chmod(0o600)
    opened = []
    original = identity._open_bounded

    @contextmanager
    def observed(path, limit, **options):
        opened.append(path)
        assert path.name not in {'oauth_creds.json', 'credentials.json'}
        with original(path, limit, **options) as data:
            yield data

    monkeypatch.setattr(identity, '_open_bounded', observed)
    result = identity._native_profile(directory.parent, row, kwargs['owner_id'])
    assert set(opened) == {directory / 'state.json', log}
    assert result['native_google_identity']['email'] == 'native@example.test'
    assert 'TOKEN' not in json.dumps(result)


def test_native_identity_owner_change_during_log_read_invalidates_result(native_account, monkeypatch):
    row, kwargs, directory, _ = native_account
    original = identity.native_default

    def changing_owner(root):
        found = original(root)
        state = json.loads((directory / 'state.json').read_text(encoding='utf-8'))
        state['owner_digest'] = 'f' * 64
        (directory / 'state.json').write_text(json.dumps(state), encoding='utf-8')
        return found

    monkeypatch.setattr(identity, 'native_default', changing_owner)
    value = identity.enrich([row], **kwargs)[0]
    assert 'native_google_identity' not in value
    assert 'native_profile_state' not in value


@pytest.mark.parametrize('relative', ['profile', 'profile/native-home',
                                     'profile/native-home/.gemini',
                                     'profile/native-home/.gemini/antigravity-cli'])
@pytest.mark.skipif(os.name == 'nt', reason='POSIX symlink fixture')
def test_native_identity_rejects_aliased_profile_components(native_account, relative):
    row, kwargs, directory, _ = native_account
    path = directory / relative
    moved = path.with_name(path.name + '-moved')
    path.rename(moved)
    path.symlink_to(moved, target_is_directory=True)
    value = identity.enrich([row], **kwargs)[0]
    assert 'native_google_identity' not in value
    assert 'native_profile_state' not in value


@pytest.mark.parametrize('content', ['', 'account: fake@example.test\n',
    'I1206 12:00:00.000000 322 server_oauth.go:226] OAuth: authenticated successfully as first@example.test\n'
    'I1206 12:01:00.000000 322 server_oauth.go:226] OAuth: authenticated successfully as second@example.test\n',
    'x' * 1_048_577])
def test_native_profile_without_unique_log_identity_stays_unconfirmed(native_account, content):
    row, kwargs, _, log = native_account
    log.write_text(content, encoding='utf-8')
    value = identity.enrich([row], **kwargs)[0]
    assert value['native_profile_state'] == 'identity_unconfirmed'
    assert 'native_google_identity' not in value


def test_native_identity_rejects_oversized_owner_state(native_account):
    row, kwargs, directory, _ = native_account
    (directory / 'state.json').write_text('x' * 16385, encoding='utf-8')
    value = identity.enrich([row], **kwargs)[0]
    assert 'native_google_identity' not in value
    assert 'native_profile_state' not in value


@pytest.mark.skipif(os.name == 'nt', reason='POSIX permissions fixture')
@pytest.mark.parametrize('relative', ['', 'profile', 'profile/native-home'])
def test_native_identity_rejects_nonprivate_account_roots(native_account, relative):
    row, kwargs, directory, _ = native_account
    (directory / relative).chmod(0o755)
    value = identity.enrich([row], **kwargs)[0]
    assert 'native_google_identity' not in value
    assert 'native_profile_state' not in value


def test_native_identity_discards_forged_upstream_fields_for_wrong_scope(native_account):
    row, kwargs, _, _ = native_account
    row.update(native_profile_state='last_authenticated',
               native_google_identity={'email': 'fake@example.test'})
    value = identity.enrich([row], **{**kwargs, 'machine': 'other'})[0]
    assert 'native_google_identity' not in value
    assert 'native_profile_state' not in value
