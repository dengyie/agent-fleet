"""Node-local AGY observation and bounded, metadata-only reporting."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from tools.platform.node_engine_health import (
    NodeEngineHealthConfig,
    NodeEngineHealthRegistration,
    NodeEngineHealthReporter,
    NodeEngineHealthReportError,
    observe_registered_agy_account,
)


ACCOUNT = 'pa_' + '0' * 32
OWNER_DIGEST = hashlib.sha256(b'local-owner').hexdigest()
BOOT = 'boot-20261202'


def state(*, revision=4, generation=7, state='ready', logged_in=True, owner=OWNER_DIGEST, account=ACCOUNT):
    return {'schema': 1, 'account_id': account, 'owner_digest': owner, 'revision': revision,
        'generation': generation, 'state': state, 'logged_in': logged_in,
        'last_operation': 'login', 'last_revision': revision}


def registration(*, account_id=ACCOUNT, account_ref='agy_account_01', owner=OWNER_DIGEST,
        revision=4, generation=7, boot_id=BOOT):
    return NodeEngineHealthRegistration(account_ref, account_id, owner, revision, generation, boot_id)


def write_state(root: Path, value, *, mode=0o600):
    account_dir = root / hashlib.sha256(ACCOUNT.encode('ascii')).hexdigest()
    account_dir.mkdir(parents=True, mode=0o700)
    path = account_dir / 'state.json'
    path.write_text(json.dumps(value), encoding='utf-8')
    path.chmod(mode)
    return path


def test_static_reader_is_readonly_and_never_constructs_or_reads_legacy_instance(tmp_path, monkeypatch):
    root = tmp_path / 'missing-root'
    before = list(tmp_path.iterdir())
    monkeypatch.setattr('tools.providers.agy_accounts.AgyAccounts.__init__',
        lambda *_: pytest.fail('observation constructor must not create or chmod'))
    monkeypatch.setattr('tools.providers.agy_accounts.AgyAccounts.read',
        lambda *_: pytest.fail('legacy read creates missing account directories'))
    with pytest.raises(ValueError, match='provider_account_unavailable'):
        observe_registered_agy_account(root, registration())
    assert list(tmp_path.iterdir()) == before and not root.exists()


def test_static_reader_pins_state_and_checks_full_trusted_registration(tmp_path):
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    path = write_state(root, state())
    before = (path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns)
    observation = observe_registered_agy_account(root, registration())
    assert observation.auth_state == 'ready'
    assert observation.account_ref == 'agy_account_01'
    assert observation.owner_digest is None and observation.generation == 7
    assert (path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns) == before


def test_observation_does_not_initialize_scan_mutate_lock_spawn_or_contact_provider(tmp_path, monkeypatch):
    import socket
    import subprocess
    from tools.providers import agy_accounts
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    write_state(root, state())
    def forbidden(*_args, **_kwargs):
        pytest.fail('passive observation may only read explicitly registered metadata')
    monkeypatch.setattr(agy_accounts, '_directory', forbidden)
    monkeypatch.setattr(agy_accounts.AgyAccounts, '_directory', forbidden)
    monkeypatch.setattr(agy_accounts, 'OwnedLock', forbidden)
    monkeypatch.setattr(os, 'chmod', forbidden)
    monkeypatch.setattr(os, 'mkdir', forbidden)
    monkeypatch.setattr(os, 'scandir', forbidden)
    monkeypatch.setattr(socket, 'socket', forbidden)
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    assert observe_registered_agy_account(root, registration()).auth_state == 'ready'


@pytest.mark.parametrize('change', [
    {'owner': 'a' * 64}, {'account': 'pa_' + '1' * 32}, {'revision': 5}, {'generation': 8},
    {'state': 'starting', 'logged_in': False}, {'state': 'ready', 'logged_in': False},
])
def test_static_reader_fails_closed_on_identity_revision_generation_or_auth_state(tmp_path, change):
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    value = state(**change)
    write_state(root, value)
    if change.get('state') == 'starting':
        observation = observe_registered_agy_account(root,
            registration(revision=4, generation=7))
        assert observation.auth_state == 'unknown'
    else:
        with pytest.raises(ValueError, match='provider_account'):
            observe_registered_agy_account(root, registration())


def test_static_reader_missing_account_does_not_create_store_or_account_directories(tmp_path):
    root = tmp_path / 'new-store'
    with pytest.raises(ValueError, match='provider_account_unavailable'):
        observe_registered_agy_account(root, registration())
    assert not root.exists()


@pytest.mark.parametrize('root_mode', [0o755, 0o700])
def test_static_reader_rejects_untrusted_store_root_and_symlinked_root(tmp_path, root_mode):
    root = tmp_path / 'accounts'
    root.mkdir(mode=root_mode)
    root.chmod(root_mode)
    if root_mode == 0o700:
        target = tmp_path / 'real'
        target.mkdir(mode=0o700)
        link = tmp_path / 'link'
        link.symlink_to(target, target_is_directory=True)
        root = link
    with pytest.raises(ValueError, match='provider_account_store'):
        observe_registered_agy_account(root, registration())


@pytest.mark.parametrize('mode', [0o400, 0o600, 0o640])
def test_static_reader_never_repairs_metadata_permissions(tmp_path, mode):
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    path = write_state(root, state(), mode=mode)
    before = path.stat().st_mode & 0o777
    try:
        observation = observe_registered_agy_account(root, registration())
    except ValueError:
        assert mode == 0o640
    else:
        assert observation.auth_state == 'ready'
        assert mode in {0o400, 0o600}
    assert path.stat().st_mode & 0o777 == before


@pytest.mark.skipif(os.name == 'nt', reason='POSIX pinned-fd fixture; native NTFS acceptance is separate')
@pytest.mark.parametrize('mutation', ['fifo', 'directory', 'account_mode', 'file_owner', 'account_owner',
    'root_owner', 'changed_during_read'])
def test_posix_static_reader_rejects_special_files_owners_and_read_races(tmp_path, monkeypatch, mutation):
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    path = write_state(root, state())
    if mutation == 'fifo':
        path.unlink()
        os.mkfifo(path, 0o600)
    elif mutation == 'directory':
        path.unlink()
        path.mkdir(mode=0o700)
    elif mutation == 'account_mode':
        path.parent.chmod(0o755)
    elif mutation.endswith('_owner'):
        original = os.fstat
        target = path if mutation == 'file_owner' else path.parent if mutation == 'account_owner' else root
        inode = target.stat().st_ino
        class WrongOwner:
            def __init__(self, source): self.source = source
            def __getattr__(self, name):
                return self.source.st_uid + 1 if name == 'st_uid' else getattr(self.source, name)
        def fstat(descriptor):
            info = original(descriptor)
            return WrongOwner(info) if info.st_ino == inode else info
        monkeypatch.setattr(os, 'fstat', fstat)
    else:
        original = os.read
        changed = [False]
        def read(descriptor, size):
            raw = original(descriptor, size)
            if raw and not changed[0]:
                changed[0] = True
                path.chmod(0o640)
            return raw
        monkeypatch.setattr(os, 'read', read)
    with pytest.raises(ValueError, match='provider_account_store'):
        observe_registered_agy_account(root, registration())


def test_observation_checks_stop_during_metadata_collection(tmp_path):
    from tools.providers.agy_accounts import read_agy_state_readonly
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    path = write_state(root, state())
    checks = []
    def cancel():
        checks.append(True)
        return len(checks) == 4
    before = path.read_bytes()
    with pytest.raises(ValueError, match='provider_account'):
        read_agy_state_readonly(root, ACCOUNT, should_cancel=cancel)
    assert len(checks) == 4 and path.read_bytes() == before


@pytest.mark.parametrize('change', [
    {'account_ref': 'email@example.test'}, {'account_id': '../other'}, {'owner': 'A' * 64},
    {'revision': True}, {'revision': 0}, {'generation': True}, {'generation': 0},
    {'boot_id': 'https://invalid'},
])
def test_registration_uses_original_account_contract_and_strict_local_identity(change):
    with pytest.raises(ValueError, match='invalid_engine_health_registration'):
        registration(**change)


@pytest.mark.parametrize('registrations,boot', [
    ((registration(), registration(account_id='pa_' + '1' * 32)), BOOT),
    ((registration(), registration(account_ref='other')), BOOT),
    ((registration(),), 'different-boot'),
])
def test_config_rejects_ambiguous_local_account_or_boot_registration(tmp_path, registrations, boot):
    with pytest.raises(ValueError, match='invalid_engine_health_configuration'):
        NodeEngineHealthConfig(tmp_path, registrations, boot)


@pytest.mark.parametrize('mutation', ['symlink_parent', 'symlink_leaf', 'hardlink_leaf', 'oversize', 'mode', 'duplicate_field',
    'wrong_schema', 'wrong_last_revision', 'wrong_type'])
def test_static_reader_rejects_unsafe_or_malformed_metadata(tmp_path, mutation):
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    value = state()
    if mutation == 'symlink_parent':
        victim = tmp_path / 'victim'
        victim.mkdir(mode=0o700)
        write_state(victim, value)
        root.joinpath(hashlib.sha256(ACCOUNT.encode('ascii')).hexdigest()).symlink_to(
            victim / hashlib.sha256(ACCOUNT.encode('ascii')).hexdigest(), target_is_directory=True)
    elif mutation == 'symlink_leaf':
        path = write_state(root, value)
        target = path.with_name('target')
        target.write_text(json.dumps(value), encoding='utf-8')
        path.unlink()
        path.symlink_to(target)
    elif mutation == 'hardlink_leaf':
        path = write_state(root, value)
        os.link(path, path.with_name('linked'))
    elif mutation == 'oversize':
        path = write_state(root, value)
        path.write_bytes(b' ' * 8193)
    elif mutation == 'mode':
        path = write_state(root, value, mode=0o644)
    elif mutation == 'duplicate_field':
        path = write_state(root, value)
        path.write_text('{"schema":1,"schema":1}', encoding='utf-8')
    elif mutation == 'wrong_schema':
        value['schema'] = True
        write_state(root, value)
    elif mutation == 'wrong_last_revision':
        value['last_revision'] = 3
        write_state(root, value)
    else:
        value['generation'] = True
        write_state(root, value)
    with pytest.raises(ValueError):
        observe_registered_agy_account(root, registration())


@pytest.mark.parametrize('registrations', [(), tuple(registration(account_ref=f'a{i}', account_id='pa_' + f'{i:032x}')
    for i in range(33)), (registration(), registration())])
def test_config_requires_one_to_32_unique_explicit_registrations(registrations):
    with pytest.raises(ValueError):
        NodeEngineHealthConfig(Path('/unused'), registrations, BOOT)


def test_reporter_sends_one_account_metadata_only_and_unknown_capacity(tmp_path):
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    write_state(root, state())

    class Transport:
        def __init__(self):
            self.calls = []

        def request_bounded_json(self, method, url, body, headers, *, deadline, should_cancel,
                max_response_bytes):
            self.calls.append((method, url, body, headers, deadline, should_cancel(), max_response_bytes))
            raw = json.loads(body)
            return 200, {'ok': True, 'report': {'node_id': 'node-a', 'family': 'agy',
                'account_ref': raw['account_ref'], 'revision': '4', 'received_at': '2026-12-02T00:00:00Z'}}

    transport = Transport()
    config = NodeEngineHealthConfig(root, (registration(),), BOOT)
    reporter = NodeEngineHealthReporter(config, node_id='node-a', credential='node-a:secret',
        hub_url='https://hub.invalid', transport=transport, should_cancel=lambda: False,
        wall_clock=lambda: 1796169600, monotonic=lambda: 50)
    receipt = reporter.report_next()
    assert receipt.account_ref == 'agy_account_01' and receipt.revision == '4'
    assert len(transport.calls) == 1
    method, url, body, headers, deadline, stopped, response_limit = transport.calls[0]
    payload = json.loads(body)
    assert method == 'POST' and url == 'https://hub.invalid/api/platform/v1/nodes/engine-health'
    assert len(body) <= 4096 and response_limit == 4096 and deadline == 65 and not stopped
    assert headers['X-Platform-Node-Credential'] == 'node-a:secret'
    assert payload == {'schema_version': 1, 'family': 'agy', 'account_ref': 'agy_account_01',
        'observed_at': '2026-12-02T00:00:00Z', 'boot_id': BOOT, 'auth_state': 'ready',
        'health_state': 'unknown', 'quota_state': 'unknown', 'active_slots': 0, 'capacity': 0}
    assert OWNER_DIGEST not in body.decode() and ACCOUNT not in body.decode() and str(root) not in body.decode()


def test_cursor_advances_after_transport_error_and_reports_next_registered_account(tmp_path):
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    registrations = []
    for index in range(2):
        identifier = 'pa_' + f'{index:032x}'
        account_ref = f'agy_{index}'
        registrations.append(registration(account_id=identifier, account_ref=account_ref))
        directory = root / hashlib.sha256(identifier.encode()).hexdigest()
        directory.mkdir(mode=0o700)
        (directory / 'state.json').write_text(json.dumps(state(account=identifier)), encoding='utf-8')
        (directory / 'state.json').chmod(0o600)

    class Transport:
        def __init__(self): self.accounts = []
        def request_bounded_json(self, method, url, body, headers, **kwargs):
            account_ref = json.loads(body)['account_ref']
            self.accounts.append(account_ref)
            if len(self.accounts) == 1:
                raise TimeoutError()
            return 200, {'ok': True, 'report': {'node_id': 'node-a', 'family': 'agy',
                'account_ref': account_ref, 'revision': '4', 'received_at': '2026-12-02T00:00:00Z'}}

    transport = Transport()
    reporter = NodeEngineHealthReporter(NodeEngineHealthConfig(root, tuple(registrations), BOOT),
        node_id='node-a', credential='node-a:secret', hub_url='https://hub.invalid', transport=transport,
        should_cancel=lambda: False, wall_clock=lambda: 1796169600, monotonic=lambda: 0)
    with pytest.raises(NodeEngineHealthReportError, match='engine_health_transport'):
        reporter.report_next()
    assert reporter.report_next().account_ref == 'agy_1'
    assert transport.accounts == ['agy_0', 'agy_1']


@pytest.mark.parametrize('status,payload', [(409, {}), (200, {}), (200, {'ok': True, 'report': {'node_id': 'other',
    'family': 'agy', 'account_ref': 'agy_account_01', 'revision': '4', 'received_at': '2026-12-02T00:00:00Z'}})])
def test_reporter_rejects_conflict_or_out_of_scope_receipt(tmp_path, status, payload):
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    write_state(root, state())

    class Transport:
        def request_bounded_json(self, *_args, **_kwargs): return status, payload

    reporter = NodeEngineHealthReporter(NodeEngineHealthConfig(root, (registration(),), BOOT),
        node_id='node-a', credential='node-a:secret', hub_url='https://hub.invalid', transport=Transport(),
        should_cancel=lambda: False, wall_clock=lambda: 1796169600, monotonic=lambda: 0)
    with pytest.raises(NodeEngineHealthReportError):
        reporter.report_next()


def test_reporter_checks_stop_before_read_and_transport_and_after_response(tmp_path):
    root = tmp_path / 'missing'
    stopped = [True]
    class Transport:
        def request_bounded_json(self, *_args, **_kwargs): pytest.fail('stopped before request')
    reporter = NodeEngineHealthReporter(NodeEngineHealthConfig(root, (registration(),), BOOT),
        node_id='node-a', credential='node-a:secret', hub_url='https://hub.invalid', transport=Transport(),
        should_cancel=lambda: stopped[0], wall_clock=lambda: 1796169600, monotonic=lambda: 0)
    with pytest.raises(NodeEngineHealthReportError, match='node_stopped'):
        reporter.report_next()


def test_reporter_advances_cursor_when_local_registration_is_stale(tmp_path):
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    first = registration()
    second_id = 'pa_' + '2' * 32
    second = registration(account_id=second_id, account_ref='agy_account_02')
    second_dir = root / hashlib.sha256(second_id.encode()).hexdigest()
    second_dir.mkdir(mode=0o700)
    second_state = state(account=second_id)
    (second_dir / 'state.json').write_text(json.dumps(second_state), encoding='utf-8')
    (second_dir / 'state.json').chmod(0o600)

    class Transport:
        def request_bounded_json(self, _method, _url, body, _headers, **_kwargs):
            account_ref = json.loads(body)['account_ref']
            return 200, {'ok': True, 'report': {'node_id': 'node-a', 'family': 'agy',
                'account_ref': account_ref, 'revision': '1', 'received_at': '2026-12-02T00:00:00Z'}}

    reporter = NodeEngineHealthReporter(NodeEngineHealthConfig(root, (first, second), BOOT),
        node_id='node-a', credential='node-a:secret', hub_url='https://hub.invalid', transport=Transport(),
        should_cancel=lambda: False, wall_clock=lambda: 1796169600, monotonic=lambda: 0)
    with pytest.raises(NodeEngineHealthReportError, match='engine_health_observation'):
        reporter.report_next()
    assert reporter.report_next().account_ref == 'agy_account_02'


@pytest.mark.parametrize('credential,url', [('other:secret', 'https://hub.invalid'),
    ('node-a:secret', 'https://hub.invalid/path'), ('node-a:secret', 'https://user@hub.invalid')])
def test_reporter_requires_node_scoped_credential_and_origin(credential, url, tmp_path):
    class Transport:
        def request_bounded_json(self, *_args, **_kwargs):
            pytest.fail('invalid configuration must fail before network')
    with pytest.raises(ValueError):
        NodeEngineHealthReporter(NodeEngineHealthConfig(tmp_path, (registration(),), BOOT),
            node_id='node-a', credential=credential, hub_url=url, transport=Transport(),
            should_cancel=lambda: False)


def test_reporter_rejects_oversize_payload_without_transport(tmp_path, monkeypatch):
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    write_state(root, state())
    # Account refs are bounded by the protocol; ensure encoding guard remains explicit.
    class Transport:
        def request_bounded_json(self, *_args, **_kwargs): pytest.fail('payload should be bounded locally')
    reporter = NodeEngineHealthReporter(NodeEngineHealthConfig(root, (registration(),), BOOT),
        node_id='node-a', credential='node-a:secret', hub_url='https://hub.invalid', transport=Transport(),
        should_cancel=lambda: False, wall_clock=lambda: 1796169600, monotonic=lambda: 0)
    monkeypatch.setattr(reporter, '_payload', lambda *_: {'x': 'y' * 4097})
    with pytest.raises(NodeEngineHealthReportError, match='engine_health_request_too_large'):
        reporter.report_next()


@pytest.mark.parametrize('point', ['after_observation', 'before_request', 'after_response'])
def test_reporter_stop_is_checked_throughout_one_report(tmp_path, monkeypatch, point):
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    write_state(root, state())
    stopped = [False]
    transport_calls = []
    reporter = None

    class Transport:
        def request_bounded_json(self, _method, _url, _body, _headers, **_kwargs):
            transport_calls.append(True)
            if point == 'after_response':
                stopped[0] = True
            return 200, {'ok': True, 'report': {'node_id': 'node-a', 'family': 'agy',
                'account_ref': 'agy_account_01', 'revision': '1', 'received_at': '2026-12-02T00:00:00Z'}}

    if point == 'after_observation':
        def clock():
            stopped[0] = True
            return 1796169600
    else:
        clock = lambda: 1796169600
    reporter = NodeEngineHealthReporter(NodeEngineHealthConfig(root, (registration(),), BOOT),
        node_id='node-a', credential='node-a:secret', hub_url='https://hub.invalid', transport=Transport(),
        should_cancel=lambda: stopped[0], wall_clock=clock, monotonic=lambda: 0)
    if point == 'before_request':
        payload = reporter._payload
        def stop_payload(*args):
            stopped[0] = True
            return payload(*args)
        monkeypatch.setattr(reporter, '_payload', stop_payload)
    with pytest.raises(NodeEngineHealthReportError, match='node_stopped'):
        reporter.report_next()
    assert len(transport_calls) == (1 if point == 'after_response' else 0)


@pytest.mark.parametrize('point', ['observation', 'response'])
def test_reporter_deadline_includes_observation_and_response(tmp_path, point):
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    write_state(root, state())
    now = [0]
    calls = []

    def clock():
        if point == 'observation':
            now[0] = 15
        return 1796169600

    class Transport:
        def request_bounded_json(self, *_args, **_kwargs):
            calls.append(True)
            now[0] = 15
            return 200, {'ok': True, 'report': {'node_id': 'node-a', 'family': 'agy',
                'account_ref': 'agy_account_01', 'revision': '1', 'received_at': '2026-12-02T00:00:00Z'}}

    reporter = NodeEngineHealthReporter(NodeEngineHealthConfig(root, (registration(),), BOOT),
        node_id='node-a', credential='node-a:secret', hub_url='https://hub.invalid', transport=Transport(),
        should_cancel=lambda: False, wall_clock=clock, monotonic=lambda: now[0])
    with pytest.raises(NodeEngineHealthReportError, match='engine_health_deadline'):
        reporter.report_next()
    assert len(calls) == (1 if point == 'response' else 0)


def test_reporter_deadline_includes_receipt_validation(tmp_path, monkeypatch):
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    write_state(root, state())
    now = [0]
    class Transport:
        def request_bounded_json(self, *_args, **_kwargs):
            return 200, {'ok': True, 'report': {'node_id': 'node-a', 'family': 'agy',
                'account_ref': 'agy_account_01', 'revision': '1', 'received_at': '2026-12-02T00:00:00Z'}}
    reporter = NodeEngineHealthReporter(NodeEngineHealthConfig(root, (registration(),), BOOT),
        node_id='node-a', credential='node-a:secret', hub_url='https://hub.invalid', transport=Transport(),
        should_cancel=lambda: False, wall_clock=lambda: 1796169600, monotonic=lambda: now[0])
    receipt = reporter._receipt
    def validate(*args):
        result = receipt(*args)
        now[0] = 15
        return result
    monkeypatch.setattr(reporter, '_receipt', validate)
    with pytest.raises(NodeEngineHealthReportError, match='engine_health_deadline'):
        reporter.report_next()


@pytest.mark.parametrize('point', ['stop', 'deadline'])
def test_reporter_interrupts_bounded_file_collection_before_transport(tmp_path, monkeypatch, point):
    from tools.providers import agy_accounts
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    write_state(root, state())
    stopped, now = [False], [0]
    original = os.read
    def read(descriptor, size):
        raw = original(descriptor, size)
        if point == 'stop':
            stopped[0] = True
        else:
            now[0] = 15
        return raw
    monkeypatch.setattr(agy_accounts.os, 'read', read)
    class Transport:
        def request_bounded_json(self, *_args, **_kwargs):
            pytest.fail('collection window expired before transport')
    reporter = NodeEngineHealthReporter(NodeEngineHealthConfig(root, (registration(),), BOOT),
        node_id='node-a', credential='node-a:secret', hub_url='https://hub.invalid', transport=Transport(),
        should_cancel=lambda: stopped[0], wall_clock=lambda: 1796169600, monotonic=lambda: now[0])
    with pytest.raises(NodeEngineHealthReportError, match='node_stopped' if point == 'stop' else 'engine_health_deadline'):
        reporter.report_next()


@pytest.mark.parametrize('revision', ['01', '0', '-1', '1.0', str(2**53), 1, True, None])
def test_reporter_receipt_requires_hub_decimal_revision_not_local_revision(tmp_path, revision):
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    write_state(root, state())

    class Transport:
        def request_bounded_json(self, *_args, **_kwargs):
            return 200, {'ok': True, 'report': {'node_id': 'node-a', 'family': 'agy',
                'account_ref': 'agy_account_01', 'revision': revision, 'received_at': '2026-12-02T00:00:00Z'}}

    reporter = NodeEngineHealthReporter(NodeEngineHealthConfig(root, (registration(),), BOOT),
        node_id='node-a', credential='node-a:secret', hub_url='https://hub.invalid', transport=Transport(),
        should_cancel=lambda: False, wall_clock=lambda: 1796169600, monotonic=lambda: 0)
    with pytest.raises(NodeEngineHealthReportError, match='invalid_engine_health_receipt'):
        reporter.report_next()


def test_reporter_roundtrip_uses_original_authenticated_hub_health_route(tmp_path):
    from tests.test_engine_health_http import setup
    hub_root = tmp_path / 'hub'
    hub_root.mkdir()
    app, repository, _, _, credential, requirements, _, hub_clock = setup(hub_root)
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    write_state(root, state())

    class FlaskTransport:
        def __init__(self):
            self.requests = []
        def request_bounded_json(self, method, url, body, headers, **kwargs):
            self.requests.append((method, url, body, headers, kwargs))
            response = app.test_client().post('/api/platform/v1/nodes/engine-health', data=body, headers=headers)
            return response.status_code, response.json

    transport = FlaskTransport()
    reporter = NodeEngineHealthReporter(NodeEngineHealthConfig(root, (registration(),), BOOT),
        node_id='node-a', credential=credential['credential'], hub_url='https://hub.invalid',
        transport=transport, should_cancel=lambda: False, wall_clock=lambda: 100, monotonic=lambda: 0)
    receipt = reporter.report_next()
    # Hub report revision is independent of the registered local revision 4.
    assert receipt.revision == '1' and receipt.received_at == '1970-01-01T00:01:40Z'
    stored = repository.observations(requirements.owner_id, ('node-a',), 'agy')[0].observation
    assert stored.health.auth_state == 'ready' and stored.health.quota_state == 'unknown'
    assert stored.health.health_state == 'unknown' and stored.health.capacity == 0
    hub_clock[0] = 110
    assert reporter.report_next() == receipt
    assert len(transport.requests) == 2
    assert repository.observations(requirements.owner_id, ('node-a',), 'agy')[0].observation.received_s == 100


def test_windows_reader_reuses_pinned_source_and_private_read_acl_protocol(tmp_path, monkeypatch):
    """A port fixture, not proof of Windows/NTFS owner, ACL or reparse behavior."""
    from contextlib import contextmanager
    from types import SimpleNamespace
    from tools.platform import artifact_windows
    from tools.providers import agy_accounts
    root = tmp_path / 'accounts'
    root.mkdir(mode=0o700)
    path = write_state(root, state())
    events = []

    @contextmanager
    def root_handle(actual):
        assert actual == root
        events.append('root')
        yield 11
        events.append('root_closed')

    @contextmanager
    def source_handle(actual, relative):
        assert actual == root and relative == path.parent.name + '/state.json'
        assert 'account_closed' not in events and 'root_closed' not in events
        events.append('source')
        with path.open('rb') as stream:
            yield stream, {'size': str(path.stat().st_size), 'nlink': '1', 'ino': 'fixture'}
        events.append('source_closed')

    class Native:
        def child(self, parent, name, **kwargs):
            assert parent == 11 and name == path.parent.name and kwargs == {'access': 0x81, 'directory': True}
            events.append('account')
            return 12
        def close(self, descriptor):
            assert descriptor == 12
            events.append('account_closed')
        def validate_acl(self, descriptor):
            assert descriptor == 12
            events.append('writer_acl')

    monkeypatch.setattr(agy_accounts, 'os', SimpleNamespace(name='nt'))
    monkeypatch.setattr(artifact_windows, 'root_handle', root_handle)
    monkeypatch.setattr(artifact_windows, 'source_handle', source_handle)
    monkeypatch.setattr(artifact_windows, '_native', Native)
    monkeypatch.setattr(artifact_windows, '_handle', lambda descriptor: descriptor)
    monkeypatch.setattr(artifact_windows, 'source_identity',
        lambda _descriptor: {'size': str(path.stat().st_size), 'nlink': '1', 'ino': 'fixture'})
    monkeypatch.setattr(agy_accounts, '_private_windows_state_handle', lambda handle: events.append(('private_read_acl', handle)))
    assert observe_registered_agy_account(root, registration()).auth_state == 'ready'
    assert events[:4] == ['root', ('private_read_acl', 11), 'account', 'writer_acl']
    assert ('private_read_acl', 12) in events and len([item for item in events if isinstance(item, tuple)]) == 3
    assert events[-3:] == ['source_closed', 'account_closed', 'root_closed']


def test_windows_private_acl_fixture_rejects_broad_read_allow(tmp_path, monkeypatch):
    """Exercise allow-list decisions with fake WinAPI; native CI is still needed."""
    from types import SimpleNamespace
    from tools.platform import artifact_windows
    from tools.providers.agy_accounts import _private_windows_state_handle

    class Security:
        def GetSecurityInfo(self, _handle, _kind, _flags, _owner, _group, acl, _sacl, descriptor):
            acl._obj.value = 101
            descriptor._obj.value = 102
            return 0
        def GetAclInformation(self, _acl, size, _bytes, _kind):
            size._obj.AceCount = 1
            return 1

    native = SimpleNamespace(security=Security(), kernel=SimpleNamespace(LocalFree=lambda *_: None),
        current_user=lambda: 'current-user', checked=lambda result: None,
        _validate_ace=lambda *_: (0, 0, 1, 'everyone-read'))
    monkeypatch.setattr(artifact_windows, '_native', lambda: native)
    with pytest.raises(ValueError, match='provider_account_store'):
        _private_windows_state_handle(11)
    native._validate_ace = lambda *_: (0, 0, 1, 'current-user')
    _private_windows_state_handle(11)
