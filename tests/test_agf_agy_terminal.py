"""Native AGY keeps stdin/model ownership; Fleet only selects and observes."""
from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import agf, agf_agy
from tools.provider_accounts_cli import ProviderAccountClient


def terminal_namespace(*args):
    return agf.build_parser().parse_args(['agy', *args])


def test_bare_numbered_entry_uses_native_terminal_without_project_or_task(monkeypatch, tmp_path):
    from tools import agf_auth
    calls = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(agf.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(agf.sys.stdout, 'isatty', lambda: True)
    monkeypatch.setattr(agf_auth, 'authenticated_client', lambda *a, **kw:
        (ProviderAccountClient('https://fleet.example.test', persistent=True), {'id': 'owner', 'role': 'admin'}))
    monkeypatch.setattr(agf_agy, '_configuration', lambda ns:
        ('https://fleet.example.test', 'mac', None) if ns.action == 'terminal' else pytest.fail('legacy project routing'))
    monkeypatch.setattr('tools.agf_agy_terminal.run_terminal',
        lambda client, ns, machine, operator: calls.append((ns.action, ns.account_number, machine, operator)) or 0)
    monkeypatch.setattr('tools.agf_agy_chat.run_chat', lambda *a: pytest.fail('Fleet chat loop started'))
    assert agf.main(['agy', '-3', '--hub', 'https://fleet.example.test', '--machine', 'mac']) == 0
    assert calls == [('terminal', -3, 'mac', 'owner')]


def test_native_route_forwards_native_options_and_has_no_task_text_limit(monkeypatch):
    monkeypatch.setattr(agf.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(agf.sys.stdout, 'isatty', lambda: True)
    ns = terminal_namespace('-3', '--', '--model', 'gemini-native', '--effort', 'high', '--continue')
    agf_agy._validate(ns)
    assert agf_agy.chat_action(ns) == 'terminal'
    assert ns.provider_args == ['--model', 'gemini-native', '--effort', 'high', '--continue']


def test_explicit_legacy_task_and_chat_paths_remain_explicit(monkeypatch):
    monkeypatch.setattr(agf.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(agf.sys.stdout, 'isatty', lambda: True)
    assert agf_agy.chat_action(terminal_namespace('use', '--', 'task')) == 'use'
    assert agf_agy.chat_action(terminal_namespace('chat')) == 'chat'
    with pytest.raises(ValueError):
        agf_agy._validate(terminal_namespace('--json', '--', 'task'))


def test_native_configuration_does_not_prompt_or_require_registered_cwd(monkeypatch, tmp_path):
    import yaml
    config = tmp_path / 'runner.yaml'
    project = tmp_path / 'registered'
    project.mkdir()
    config.write_text(yaml.safe_dump({'hub': 'https://fleet.example.test', 'machine': 'mac',
        'projects': {'project': {'path': str(project)}}}), encoding='utf-8')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(agf.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(agf.sys.stdout, 'isatty', lambda: True)
    monkeypatch.setattr(agf_agy.ui, 'choose', lambda *a, **kw: pytest.fail('unexpected project menu'))
    ns = terminal_namespace('-1', '--config', str(config))
    ns.action = agf_agy.chat_action(ns)
    assert agf_agy._configuration(ns) == ('https://fleet.example.test', 'mac', None)


def test_regular_agy_command_is_available_separately_from_acp():
    from tools.agent_command import resolve_interactive_command
    command = resolve_interactive_command('agy', {'command': ['agy', 'acp']}, {'PATH': '/bin'})
    assert command == ['agy']


@pytest.mark.parametrize('args', [('--gemini-dir', '/other'), ('--app-data-dir=other',),
    ('--settings', '{"auth":{}}'), ('acp',), ('--print', 'task')])
def test_native_passthrough_rejects_identity_and_batch_overrides(args):
    from tools.interactive.provider_args import validate_provider_argv, ProviderArgumentError
    with pytest.raises(ProviderArgumentError):
        validate_provider_argv('agy', args)


def test_native_resume_switch_arity_is_forwarded_and_missing_value_rejected():
    from tools.interactive.provider_args import ProviderArgumentError, validate_provider_argv
    assert validate_provider_argv('agy', ['--continue']) == ('--continue',)
    assert validate_provider_argv('agy', ['--resume', 'chat-42']) == ('--resume', 'chat-42')
    assert validate_provider_argv('agy', ['-r', 'chat-42']) == ('-r', 'chat-42')
    with pytest.raises(ProviderArgumentError):
        validate_provider_argv('agy', ['--resume'])
    with pytest.raises(ProviderArgumentError):
        validate_provider_argv('agy', ['-r'])


class _FakeChild:
    pid = 77
    def __init__(self):
        self.alive = True
    def poll(self):
        return None if self.alive else 0
    def kill(self):
        self.alive = False


class _FakeTerminal:
    child = _FakeChild()
    def __init__(self):
        self.child = _FakeChild()
        self.calls = []
    def spawn(self, command, cwd, env, *, size=(80, 24)):
        self.calls.append(('spawn', command, cwd, env))
        self.size = size
    def pump(self):
        self.calls.append(('pump',))
        return 0
    def terminate(self):
        self.calls.append(('terminate',))
        self.child.alive = False
    def close(self):
        self.calls.append(('close',))


class _FakeLease:
    def __init__(self, cancelled=False):
        self.value = cancelled
    def cancelled(self):
        return self.value


def test_native_terminal_keeps_io_on_native_process_and_closes_sidecar_after_child():
    from tools.agf_agy_terminal import _run_native
    terminal = _FakeTerminal()
    closed = []
    status = _run_native(terminal, ['agy', '--continue'], Path.cwd(), {'PATH': '/bin'},
                          lease=_FakeLease(), sync_factory=lambda pid: type(
                              'Sync', (), {'close': lambda self: closed.append(pid)})())
    assert status == 0
    assert terminal.calls[:2] == [('spawn', ['agy', '--continue'], Path.cwd(), {'PATH': '/bin'}), ('pump',)]
    assert terminal.calls[-1] == ('close',)
    assert closed == [77]


@pytest.mark.skipif(os.name == 'nt', reason='POSIX PTY fixture')
def test_real_pty_forwards_input_output_arguments_and_exit_code(tmp_path):
    import io
    from tools.interactive.posix_terminal import PosixTerminalSession
    from tools.agf_agy_terminal import _run_native

    child = tmp_path / 'native_fixture.py'
    child.write_text(
        'import json,sys\n'
        'print("AGY fixture ready", flush=True)\n'
        'value=sys.stdin.readline().rstrip("\\n")\n'
        'print(json.dumps({"argv":sys.argv[1:],"input":value},ensure_ascii=False), flush=True)\n'
        'raise SystemExit(7)\n', encoding='utf-8')
    read_fd, write_fd = os.pipe()
    os.write(write_fd, '你好 native\n'.encode('utf-8'))
    os.close(write_fd)
    with os.fdopen(read_fd, 'rb', buffering=0) as stdin:
        output = io.BytesIO()
        terminal = PosixTerminalSession(stdin=stdin, stdout=output,
                                        isatty=lambda stream: False)
        status = _run_native(terminal,
            [os.sys.executable, str(child), '--model', 'fixture-model', '--continue'],
            tmp_path, dict(os.environ))
    text = output.getvalue().decode('utf-8', errors='replace')
    assert status == 7
    assert 'AGY fixture ready' in text
    assert '"argv": ["--model", "fixture-model", "--continue"]' in text
    assert '"input": "你好 native"' in text


def test_native_terminal_watchdog_terminates_only_owned_process_when_lease_fenced(monkeypatch):
    from tools.agf_agy_terminal import _run_native
    terminal = _FakeTerminal()
    lease = _FakeLease()
    # A pump that waits until the watchdog fences this launch.
    def pump():
        lease.value = True
        time.sleep(.35)
        return 143
    terminal.pump = pump
    status = _run_native(terminal, ['agy'], Path.cwd(), {'PATH': '/bin'}, lease=lease)
    assert status == 143
    assert ('terminate',) in terminal.calls
    assert terminal.child.alive is False


def test_revoked_native_lease_does_not_spawn_or_start_sidecar():
    from tools.agf_agy_terminal import _run_native
    from tools.provider_accounts_cli import AccountCliError
    terminal = _FakeTerminal()
    with pytest.raises(AccountCliError, match='provider_account_unavailable'):
        _run_native(terminal, ['agy'], Path.cwd(), {}, lease=_FakeLease(cancelled=True),
                    sync_factory=lambda pid: pytest.fail('revoked launch started sidecar'))
    assert terminal.calls == [('close',)]


@pytest.mark.skipif(os.name == 'nt', reason='numbered native isolation is explicitly unsupported on Windows')
def test_native_env_uses_private_home_never_gemini_home_or_acp_credentials(tmp_path):
    from tools.providers.agy_accounts import AgyAccounts
    accounts = AgyAccounts(tmp_path / 'accounts')
    identifier = 'pa_' + 'a' * 32
    env = accounts.native_environment(identifier, {'GEMINI_HOME': '/ambient',
        'HOME': '/ambient-home', 'BROWSER': 'open', 'GOOGLE_API_KEY': 'secret',
        'AGY_ACP_FORCE_FILE_STORAGE': '1', 'ELECTRON_RUN_AS_NODE': '1', 'TMPDIR': '/ambient-tmp',
        'COLORTERM': 'truecolor', 'TERM_PROGRAM': 'iTerm.app', 'TERM_PROGRAM_VERSION': '3.6',
        'NO_COLOR': '', 'FORCE_COLOR': '1', 'AGY_TOKEN': 'secret'})
    native_home = accounts.profile(identifier) / 'native-home'
    assert env['HOME'] == env['USERPROFILE'] == str(native_home)
    assert env['XDG_CONFIG_HOME'] == str(native_home / '.config')
    assert env['XDG_DATA_HOME'] == str(native_home / '.local' / 'share')
    assert env['XDG_CACHE_HOME'] == str(native_home / '.cache')
    assert env['TMPDIR'] == str(native_home / 'tmp')
    assert env['BROWSER'] == 'open'
    assert env['COLORTERM'] == 'truecolor' and env['TERM_PROGRAM'] == 'iTerm.app'
    assert env['TERM_PROGRAM_VERSION'] == '3.6' and env['NO_COLOR'] == '' and env['FORCE_COLOR'] == '1'
    assert env['SSH_CONNECTION'] == '127.0.0.1 0 127.0.0.1 0'
    assert not {'GEMINI_HOME', 'GOOGLE_API_KEY', 'AGY_ACP_FORCE_FILE_STORAGE', 'ELECTRON_RUN_AS_NODE', 'AGY_TOKEN'} & env.keys()
    assert (native_home / '.gemini' / 'antigravity-cli').is_dir()
    assert list((native_home / '.gemini' / 'antigravity-cli').iterdir()) == []


@pytest.mark.skipif(os.name == 'nt', reason='numbered native isolation is explicitly unsupported on Windows')
def test_selected_signed_out_fleet_account_launches_native_without_acp_auth(monkeypatch, tmp_path):
    from tools import agf_agy_terminal
    from tools.providers.agy_accounts import AgyAccounts
    from tools.provider_accounts_cli import AccountCliError

    identifier, operator = 'pa_' + 'a' * 32, 'owner@example.test'
    owner = __import__('hashlib').sha256(operator.encode()).hexdigest()
    root = tmp_path / 'provider-accounts'
    accounts = AgyAccounts(root)
    accounts.apply(identifier, 'create', 1, owner_digest=owner)
    monkeypatch.setattr(agf_agy_terminal, '_config', lambda ns: (tmp_path / 'runner.yaml', {
        'hub': 'https://fleet.example.test', 'machine': 'mac',
        'supervisor': {'manifest_dir': str(tmp_path / 'supervisor')},
    }))
    monkeypatch.setattr(agf_agy, '_local_target', lambda *args: True)
    monkeypatch.setattr(agf_agy, '_select', lambda *args: {'account_id': identifier, 'state': 'signed_out', 'enabled': True})
    monkeypatch.setattr(agf_agy_terminal, '_account_root', lambda config: root)
    monkeypatch.setattr(agf_agy_terminal, '_sync_config', lambda path: None)
    terminal = _FakeTerminal()
    monkeypatch.setattr(agf_agy_terminal, '_terminal', lambda: terminal)
    ns = terminal_namespace('-1')
    ns.action = 'terminal'
    ns.hub, ns.machine, ns.project = 'https://fleet.example.test', 'mac', None
    assert agf_agy_terminal.run_terminal(type('Client', (), {'origin': 'https://fleet.example.test',
        'request': lambda *args, **kwargs: pytest.fail('native launch sent ACP request')})(), ns, 'mac', operator) == 0
    assert terminal.calls[0][1] == ['agy']
    assert terminal.calls[0][3]['HOME'] == str(accounts.profile(identifier) / 'native-home')
    assert accounts.read(identifier)['state'] == 'signed_out'
    assert accounts.read(identifier)['logged_in'] is False


def test_native_default_selects_once_then_only_native_terminal_runs(monkeypatch, tmp_path):
    from tools import agf_agy_terminal

    calls = []
    config = {'hub': 'https://fleet.example.test', 'machine': 'mac', 'agents': {'agy': {'command': ['agy', 'acp']}}}
    monkeypatch.setattr(agf_agy_terminal, '_config', lambda ns: (tmp_path / 'runner.yaml', config))
    monkeypatch.setattr(agf_agy, '_local_target', lambda *args: True)
    monkeypatch.setattr(agf_agy, '_select', lambda *args: calls.append('select') or None)
    monkeypatch.setattr(agf_agy_terminal, '_sync_config', lambda path: pytest.fail('unexpected uploader credentials'))
    terminal = _FakeTerminal()
    monkeypatch.setattr(agf_agy_terminal, '_terminal', lambda: terminal)
    monkeypatch.chdir(tmp_path)
    client = SimpleNamespace(origin='https://fleet.example.test',
        request=lambda *args, **kw: pytest.fail('Hub entered native IO path'))
    ns = terminal_namespace('--native-default', '--', '--continue')
    ns.action = 'terminal'
    assert agf_agy_terminal.run_terminal(client, ns, 'mac', 'operator') == 0
    assert calls == ['select']
    assert terminal.calls[0][1] == ['agy', '--continue']
    assert terminal.calls[0][2] == tmp_path
    assert terminal.calls[0][3] == dict(os.environ)


def test_explicit_native_project_checks_current_directory_without_changing_it(monkeypatch, tmp_path):
    from tools.agf_agy_terminal import _project_check
    from tools.provider_accounts_cli import AccountCliError

    project = tmp_path / 'project'
    project.mkdir()
    nested = project / 'nested'
    nested.mkdir()
    config = {'projects': {'project': {'path': str(project)}}}
    monkeypatch.chdir(tmp_path)
    _project_check(config, None, tmp_path)
    _project_check(config, 'project', nested)
    with pytest.raises(AccountCliError, match='project_mismatch'):
        _project_check(config, 'project', tmp_path)
    with pytest.raises(AccountCliError, match='unknown_project'):
        _project_check(config, 'missing', tmp_path)
    assert Path.cwd() == tmp_path


def test_native_launch_inherits_actual_terminal_dimensions(monkeypatch):
    from tools.agf_agy_terminal import _run_native
    terminal = _FakeTerminal()
    monkeypatch.setattr('tools.agf_agy_terminal.sys.stdin', SimpleNamespace(fileno=lambda: 4))
    monkeypatch.setattr(os, 'get_terminal_size', lambda fd: os.terminal_size((143, 47)))
    assert _run_native(terminal, ['agy'], Path.cwd(), {}) == 0
    assert terminal.size == (143, 47)


def test_native_lease_ignores_acp_auth_but_fences_disable_and_owner(tmp_path):
    import hashlib
    from tools.providers.agy_accounts import AgyAccounts
    identifier = 'pa_' + 'b' * 32
    owner = hashlib.sha256(b'owner').hexdigest()
    accounts = AgyAccounts(tmp_path / 'accounts')
    accounts.apply(identifier, 'create', 1, owner_digest=owner)
    with accounts.native_runtime(identifier, owner_digest=owner) as lease:
        assert not lease.cancelled()
        assert accounts.read(identifier)['logged_in'] is False
        accounts.apply(identifier, 'disable', 2, owner_digest=owner)
        assert lease.cancelled()
    with pytest.raises(ValueError, match='provider_account_disabled'):
        with accounts.native_runtime(identifier, owner_digest=owner):
            pytest.fail('disabled native profile admitted')
    with pytest.raises(ValueError, match='provider_account_owner_mismatch'):
        with accounts.native_runtime(identifier, owner_digest='c' * 64):
            pytest.fail('wrong owner admitted')


def test_logout_fences_native_lease_even_when_acp_state_is_signed_out(tmp_path):
    import hashlib
    from tools.providers.agy_accounts import AgyAccounts
    identifier = 'pa_' + 'b' * 32
    owner = hashlib.sha256(b'owner').hexdigest()
    accounts = AgyAccounts(tmp_path / 'accounts')
    created = accounts.apply(identifier, 'create', 1, owner_digest=owner)
    with accounts.native_runtime(identifier, owner_digest=owner) as lease:
        assert not lease.cancelled()
        logged_out = accounts.apply(identifier, 'logout', 2, owner_digest=owner)
        assert logged_out['generation'] == created['generation'] + 1
        assert logged_out['state'] == 'signed_out'
        assert lease.cancelled()
        assert accounts.apply(identifier, 'logout', 2, owner_digest=owner) == logged_out
    accounts.quiesce(identifier, timeout=0)


@pytest.mark.parametrize('link_part', ['.gemini', '.gemini/antigravity-cli', '.local', '.local/share', '.config', '.cache', 'tmp'])
@pytest.mark.skipif(os.name == 'nt', reason='POSIX symlink containment')
def test_native_env_rejects_redirected_native_storage(tmp_path, link_part):
    from tools.providers.agy_accounts import AgyAccounts
    identifier = 'pa_' + 'a' * 32
    accounts = AgyAccounts(tmp_path / 'accounts')
    native_home = accounts.profile(identifier) / 'native-home'
    native_home.mkdir()
    target = tmp_path / 'default-native'
    target.mkdir()
    marker = target / 'default-credential-marker'
    marker.write_text('must remain unchanged')
    link = native_home / link_part
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match='provider_account_store'):
        accounts.native_environment(identifier, {})
    assert marker.read_text() == 'must remain unchanged'


@pytest.mark.skipif(os.name == 'nt', reason='POSIX symlink containment')
def test_native_env_rejects_account_root_ancestor_alias(tmp_path):
    from tools.providers.agy_accounts import AgyAccounts
    root = tmp_path / 'actual'
    root.mkdir()
    alias = tmp_path / 'alias'
    alias.symlink_to(root, target_is_directory=True)
    accounts = AgyAccounts(alias / 'accounts')
    with pytest.raises(ValueError, match='provider_account_store'):
        accounts.native_environment('pa_' + 'a' * 32, {})


def test_native_login_route_never_invokes_acp_login(monkeypatch, tmp_path):
    from tools import agf_auth, agf_agy_terminal
    calls = []
    monkeypatch.setattr(agf.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(agf.sys.stdout, 'isatty', lambda: True)
    monkeypatch.setattr(agf_auth, 'authenticated_client', lambda *a, **kw:
        (SimpleNamespace(origin='https://fleet.example.test', close=lambda: None), {'id': 'owner', 'role': 'admin'}))
    monkeypatch.setattr(agf_agy, '_configuration', lambda ns: ('https://fleet.example.test', 'mac', None))
    monkeypatch.setattr(agf_agy_terminal, 'run_terminal', lambda client, ns, machine, owner:
        calls.append((ns.action, ns.account_number)) or 0)
    monkeypatch.setattr(agf_agy.accounts, 'login_account', lambda *a, **kw: pytest.fail('native login reached ACP'))
    assert agf.main(['agy', 'login', '-3']) == 0
    assert calls == [('login', -3)]


@pytest.mark.skipif(os.name == 'nt', reason='numbered native isolation is explicitly unsupported on Windows')
def test_native_login_creates_slot_waits_for_signed_state_then_runs_native(monkeypatch, tmp_path):
    import hashlib
    from tools import agf_agy_terminal, agf_agy_slots
    from tools.providers.agy_accounts import AgyAccounts

    identifier, operator = 'pa_' + 'c' * 32, 'owner@example.test'
    owner = hashlib.sha256(operator.encode()).hexdigest()
    root = tmp_path / 'provider-accounts'
    store = AgyAccounts(root)
    calls, waits = [], []
    row = {'account_id': identifier, 'name': 'AGY 账号 4', 'machine': 'mac',
           'enabled': True, 'state': 'signed_out'}

    class Client:
        origin = 'https://fleet.example.test'
        def request(self, path, body=None, **kwargs):
            calls.append((path, body))
            assert path == '/api/machines/mac/provider-accounts'
            return {'account': row} if body is not None else {'accounts': []}

    monkeypatch.setattr(agf_agy_slots, 'auth_root', lambda: tmp_path / 'auth')
    monkeypatch.setattr(agf_agy, '_identities', lambda client, ns, machine, operator, rows: rows)
    monkeypatch.setattr(agf_agy, '_local_target', lambda *args: True)
    monkeypatch.setattr(agf_agy_terminal, '_config', lambda ns: (tmp_path / 'runner.yaml', {}))
    monkeypatch.setattr(agf_agy_terminal, '_account_root', lambda config: root)
    monkeypatch.setattr(agf_agy_terminal, '_sync_config', lambda path: None)
    def receive_signed_create(delay):
        waits.append(delay)
        store.apply(identifier, 'create', 1, owner_digest=owner)
    monkeypatch.setattr(agf_agy_terminal, 'time', SimpleNamespace(
        monotonic=time.monotonic, sleep=receive_signed_create))
    terminal = _FakeTerminal()
    monkeypatch.setattr(agf_agy_terminal, '_terminal', lambda: terminal)
    ns = terminal_namespace('login', '-4')
    assert agf_agy_terminal.run_terminal(Client(), ns, 'mac', operator) == 0
    assert waits == [.25]
    assert len(calls) == 2
    assert calls[0][1] is None
    assert set(calls[1][1]) == {'name', 'client_token'}
    assert terminal.calls[0][1] == ['agy']
    assert terminal.calls[0][3]['HOME'] == str(store.profile(identifier) / 'native-home')
    state = store.read(identifier)
    assert (state['state'], state['logged_in'], state['revision']) == ('signed_out', False, 1)


@pytest.mark.skipif(os.name == 'nt', reason='POSIX symlink containment')
def test_native_launch_rejects_redirected_storage_before_spawning(monkeypatch, tmp_path):
    import hashlib
    from tools import agf_agy_terminal
    from tools.providers.agy_accounts import AgyAccounts
    from tools.provider_accounts_cli import AccountCliError

    identifier, operator = 'pa_' + 'd' * 32, 'owner'
    root = tmp_path / 'provider-accounts'
    store = AgyAccounts(root)
    store.apply(identifier, 'create', 1, owner_digest=hashlib.sha256(operator.encode()).hexdigest())
    native_home = store.profile(identifier) / 'native-home'
    native_home.mkdir(mode=0o700)
    default = tmp_path / 'default-native'
    default.mkdir()
    marker = default / 'credential-marker'
    marker.write_text('unchanged', encoding='utf-8')
    (native_home / '.gemini').symlink_to(default, target_is_directory=True)
    monkeypatch.setattr(agf_agy, '_local_target', lambda *args: True)
    monkeypatch.setattr(agf_agy, '_select', lambda *args: {'account_id': identifier, 'enabled': True})
    monkeypatch.setattr(agf_agy_terminal, '_config', lambda ns: (tmp_path / 'runner.yaml', {}))
    monkeypatch.setattr(agf_agy_terminal, '_account_root', lambda config: root)
    monkeypatch.setattr(agf_agy_terminal, '_sync_config', lambda path: None)
    monkeypatch.setattr(agf_agy_terminal, '_terminal', lambda: pytest.fail('redirected account spawned a child'))
    ns = terminal_namespace('-1')
    ns.action = 'terminal'
    with pytest.raises(AccountCliError, match='provider_account_store'):
        agf_agy_terminal.run_terminal(SimpleNamespace(origin='https://fleet.example.test'), ns, 'mac', operator)
    assert marker.read_text(encoding='utf-8') == 'unchanged'


def test_unverified_windows_native_isolation_is_rejected_before_child(monkeypatch, tmp_path):
    from tools import agf_agy_terminal
    from tools.provider_accounts_cli import AccountCliError
    identifier = 'pa_' + 'd' * 32
    monkeypatch.setattr(agf_agy, '_local_target', lambda *args: True)
    monkeypatch.setattr(agf_agy, '_select', lambda *args: {'account_id': identifier, 'enabled': True})
    monkeypatch.setattr(agf_agy_terminal, '_config', lambda ns: (tmp_path / 'runner.yaml', {}))
    monkeypatch.setattr(agf_agy_terminal, 'os', SimpleNamespace(name='nt', environ={}))
    monkeypatch.setattr(agf_agy_terminal, '_terminal', lambda: pytest.fail('unverified isolation spawned a child'))
    ns = terminal_namespace('-1')
    ns.action = 'terminal'
    with pytest.raises(AccountCliError, match='provider_account_native_isolation_unsupported'):
        agf_agy_terminal.run_terminal(SimpleNamespace(origin='https://fleet.example.test'), ns, 'mac', 'owner')


def test_native_menu_identifies_old_acp_email_without_claiming_native_login(capsys):
    row = {'account_id': 'pa_' + 'a' * 32, 'account_number': 1, 'name': 'first', 'enabled': True,
           'state': 'ready', 'native_profile_state': 'uninitialized',
           'google_identity': {'email': 'old@example.test', 'source': 'native_login_log', 'state': 'last_authenticated'}}
    assert '原生待登录 · ACP 上次认证：old@example.test' in agf_agy._native_label(row)
    agf_agy._print_accounts([row], 'mac', stream=agf.sys.stdout, native_mode=True)
    text = capsys.readouterr().out
    assert '首次启动后由原生 AGY 登录' in text
    assert 'Fleet ID：' + row['account_id'] in text
    assert '可用' not in text
    row['native_google_identity'] = {'email': 'native@example.test', 'source': 'native_login_log', 'state': 'last_authenticated'}
    assert 'native@example.test' in agf_agy._native_label(row)
    assert 'old@example.test' not in agf_agy._native_label(row)


def test_native_picker_accepts_enabled_slot_without_acp_ready(monkeypatch):
    row = {'account_id': 'pa_' + 'a' * 32, 'account_number': 1, 'enabled': True,
           'state': 'failed', 'name': 'native account', 'native_profile_state': 'uninitialized'}
    monkeypatch.setattr(agf_agy, '_input', lambda prompt: '1')
    assert agf_agy._pick_account([row], 'mac', native_mode=True) == row


@pytest.mark.parametrize('argv', [['agy', '--json'], ['agy', '--detach'], ['agy', 'login', '-1', '--json']])
def test_json_never_silently_selects_acp_flow(argv):
    with pytest.raises(ValueError):
        agf_agy._validate(agf.build_parser().parse_args(argv))
