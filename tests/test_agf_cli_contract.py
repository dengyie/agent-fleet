"""The local command boundary never runs a real provider in these tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import agf
from tools.interactive.provider_args import (
    ProviderArgumentError,
    validate_provider_argv,
)


def test_alias_and_run_parse_fleet_options_before_separator():
    alias = agf.build_parser().parse_args(['claude', '--mode', 'local-only', '--', '--model', '中文'])
    explicit = agf.build_parser().parse_args(['run', 'claude', '--mode', 'local-only', '--', '--model', '中文'])
    assert alias.mode == explicit.mode == 'local-only'
    assert alias.provider_args == explicit.provider_args == ['--model', '中文']
    assert alias.family == explicit.family == 'claude_code'
    assert agf.build_parser().parse_args(['codex']).mode == 'managed'


def test_top_level_status_is_distinct_from_provider_status():
    args = agf.build_parser().parse_args(['status', '--hub', 'https://fleet.example.test', '--user', 'a@example.test', '--json'])
    assert args.command == 'status'
    assert args.hub == 'https://fleet.example.test'
    assert args.user == 'a@example.test'
    assert args.json is True


def test_status_signed_out_is_read_only_and_stable(monkeypatch, capsys):
    from tools.provider_accounts_cli import AccountCliError
    monkeypatch.setattr('tools.agf_auth.authenticated_client',
                        lambda *args, **kwargs: (_ for _ in ()).throw(AccountCliError('fleet_login_required')))
    monkeypatch.setattr('tools.agf.webbrowser', None, raising=False)
    monkeypatch.setattr('getpass.getpass', lambda *args: pytest.fail('status prompted for password'))
    assert agf.main(['status', '--hub', 'https://fleet.example.test', '--json']) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['fleet'] == {'state': 'signed_out'}
    assert payload['command'] == 'status'
    assert 'token' not in json.dumps(payload).lower()


def test_status_human_output_lists_multiple_users_without_network_side_effects(monkeypatch, capsys):
    from tools import agf_auth
    from tools.provider_accounts_cli import AccountCliError
    monkeypatch.setattr(agf_auth, 'authenticated_client', lambda *args, **kwargs: (
        (_ for _ in ()).throw(AccountCliError('fleet_login_required'))))
    monkeypatch.setattr('webbrowser.open', lambda *args, **kwargs: pytest.fail('status opened browser'))
    assert agf.main(['status', '--hub', 'https://fleet.example.test']) == 0
    output = capsys.readouterr()
    assert 'Fleet: signed_out' in output.out
    assert output.err == ''


def test_status_authenticated_projects_users_and_provider_accounts(monkeypatch, capsys):
    from tools import agf_auth

    class Client:
        def __init__(self):
            self.closed = False

        def request(self, path, body=None, **kwargs):
            assert kwargs.get('allow_without_ok') is True or path.endswith('provider-accounts')
            if path == '/api/accounts/me':
                return {'user': {'id': 'acct_admin', 'email': 'admin@example.test', 'name': 'Admin',
                                 'role': 'admin', 'active': True, 'password': 'PRIVATE'}}
            if path == '/api/accounts/users':
                return {'users': [
                    {'id': 'acct_admin', 'email': 'admin@example.test', 'name': 'Admin', 'role': 'admin', 'active': True},
                    {'id': 'acct_user', 'email': 'user@example.test', 'name': 'User', 'role': 'user', 'active': True},
                ]}
            if path == '/api/machines/mac-local/provider-accounts':
                return {'ok': True, 'accounts': [{
                    'account_id': 'pa_0123456789abcdef0123456789abcdef', 'machine': 'mac-local',
                    'name': 'main', 'provider': 'agy', 'state': 'ready', 'enabled': True,
                    'revision': 2, 'password': 'PRIVATE', 'credential': 'PRIVATE',
                }]}
            raise AssertionError(path)

        def close(self):
            self.closed = True

    client = Client()
    monkeypatch.setattr(agf_auth, 'authenticated_client', lambda *args, **kwargs: (
        client, {'id': 'acct_admin', 'email': 'admin@example.test', 'role': 'admin'}))
    assert agf.main(['status', '--hub', 'https://fleet.example.test', '--machine', 'mac-local', '--json']) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['fleet']['state'] == 'authenticated'
    assert {row['email'] for row in payload['fleet']['users']} == {'admin@example.test', 'user@example.test'}
    assert payload['provider_accounts'][0]['name'] == 'main'
    assert 'PRIVATE' not in json.dumps(payload)
    assert client.closed is True


def test_status_user_filter_rejects_unknown_without_leaking_identifier(monkeypatch, capsys):
    from tools import agf_auth
    class Client:
        def request(self, path, body=None, **kwargs):
            return {'users': [{'id': 'acct_admin', 'email': 'admin@example.test', 'role': 'admin'}]}
        def close(self):
            pass
    monkeypatch.setattr(agf_auth, 'authenticated_client', lambda *args, **kwargs: (
        Client(), {'id': 'acct_admin', 'email': 'admin@example.test', 'role': 'admin'}))
    assert agf.main(['status', '--hub', 'https://fleet.example.test', '--user', 'secret@example.test', '--json']) == 69
    output = capsys.readouterr()
    assert 'secret@example.test' not in output.out + output.err
    assert json.loads(output.out)['error'] == 'unknown_user'


def test_separator_keeps_provider_options_and_literal_code():
    values = ['--model', 'native-model', '修复 $(echo x); `code` && x > y\n第二行']
    assert validate_provider_argv('claude_code', values) == tuple(values)
    args = agf.build_parser().parse_args(['codex', '--json', '--', '--model', 'm', '--', '--json'])
    assert args.json is True
    assert args.provider_args == ['--model', 'm', '--', '--json']


@pytest.mark.parametrize('family,args', [
    ('codex', ['-cfoo=bar']), ('codex', ['-C/tmp']),
    ('codex', ['--config=x']), ('codex', ['--cd', '/tmp']),
    ('codex', ['--config-file', '/tmp']), ('codex', ['--profile=p']),
    ('codex', ['--resume', 'id']), ('codex', ['resume', 'id']),
    ('codex', ['login']), ('claude', ['auth', 'login']),
    ('claude', ['--settings', '/tmp']), ('claude', ['--session-id=id']),
    ('claude', ['--mcp-config', '/tmp']), ('pi', ['--session', '/tmp']),
    ('pi', ['--provider', 'other']), ('hermes', ['--home=/tmp']),
    ('zcode', ['--credential-file=/tmp']), ('codex', ['--new-unreviewed-flag']),
    ('codex', ['--model']), ('codex', ['--model', '--profile=x']),
    ('codex', ['--model=']), ('codex', ['a\x00b']), ('codex', ['a' * 4097]),
])
def test_unsafe_provider_options_have_bounded_error(family, args):
    with pytest.raises(ProviderArgumentError) as error:
        validate_provider_argv(family, args)
    assert str(error.value) == 'invalid_provider_option'


def test_project_admission_requires_unique_registered_root(tmp_path):
    sub = tmp_path / 'sub'
    sub.mkdir()
    cfg = SimpleNamespace(projects={'one': tmp_path})
    assert agf._project_for(sub.resolve(), cfg, None) == ('one', tmp_path.resolve())
    with pytest.raises(ValueError, match='project_unregistered'):
        agf._project_for(tmp_path.parent.resolve(), cfg, None)
    cfg.projects['two'] = tmp_path
    with pytest.raises(ValueError, match='project_ambiguous'):
        agf._project_for(sub.resolve(), cfg, None)
    assert agf._project_for(sub.resolve(), cfg, 'one')[0] == 'one'


def test_invalid_cli_errors_do_not_echo_values(capsys):
    assert agf.main(['run', 'not-registered', '--json']) == 64
    assert json.loads(capsys.readouterr().out)['error'] == 'unknown_agent_family'
    assert agf.main(['claude', '--json', '--unknown', 'sensitive-value']) == 64
    output = capsys.readouterr()
    assert 'sensitive-value' not in output.out + output.err
    assert json.loads(output.out)['error'] == 'invalid_arguments'


def test_no_capture_is_explicit_local_only_alias_and_managed_conflict(capsys, monkeypatch):
    assert agf.build_parser().parse_args(['codex', '--no-capture']).mode == 'local-only'
    assert agf.main(['codex', '--no-capture', '--mode', 'managed', '--json']) == 64
    assert json.loads(capsys.readouterr().out)['error'] == 'no_capture_requires_local_only'


def test_local_only_skips_runner_credentials_and_keeps_agent_exit(monkeypatch, capsys, tmp_path):
    from tools.interactive import launcher
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(agf, '_load_cfg', lambda path: pytest.fail('local-only read credentials'))
    monkeypatch.setattr(agf, '_terminal', lambda: SimpleNamespace())
    seen = []
    def launch(request, **kwargs):
        seen.append((request, kwargs))
        return SimpleNamespace(session_id=None, family=request.family, mode=request.mode,
                               capture='disabled', exit_code=23, reason=None)
    monkeypatch.setattr(launcher, 'launch', launch)
    assert agf.main(['claude', '--mode', 'local-only', '--json', '--', '--model', '中文']) == 23
    request, options = seen[0]
    assert request.family == 'claude_code' and request.argv == ('--model', '中文')
    assert options['supervisor'] is None and options['capture'] is None
    assert json.loads(capsys.readouterr().out)['exit_code'] == 23


def test_local_only_rejects_misleading_fleet_binding_flags(capsys):
    assert agf.main(['codex', '--mode', 'local-only', '--project', 'anything', '--json']) == 64
    assert json.loads(capsys.readouterr().out)['error'] == 'local_only_binding_forbidden'


def test_agy_explicit_local_only_does_not_bypass_account_binding(monkeypatch, capsys):
    monkeypatch.setattr(agf, '_terminal', lambda: pytest.fail('Agy must use ACP, not PTY'))
    assert agf.main(['agy', '--mode', 'local-only', '--json']) == 64
    assert json.loads(capsys.readouterr().out)['error'] == 'local_only_binding_forbidden'


def test_managed_missing_config_and_unregistered_cwd_fail_before_terminal(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(agf, '_terminal', lambda: pytest.fail('terminal started'))
    monkeypatch.setattr(agf, '_load_cfg', lambda path: (_ for _ in ()).throw(ValueError('sensitive config')))
    assert agf.main(['codex', '--json']) == 65
    assert json.loads(capsys.readouterr().out)['error'] == 'managed_config_unavailable'
    monkeypatch.setattr(agf, '_load_cfg', lambda path: SimpleNamespace(managed_enabled=True, projects={}))
    assert agf.main(['codex', '--json']) == 65
    assert json.loads(capsys.readouterr().out)['error'] == 'project_unregistered'


def test_direct_script_help_works_outside_repo_without_pythonpath(tmp_path):
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    result = subprocess.run([sys.executable, '-X', 'utf8', str(Path(agf.__file__).resolve()), '--help'],
                            cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    output = result.stdout or result.stderr or ''
    if not output and os.name == 'nt':
        # Some hosted Windows pytest runners return empty decoded streams for
        # a successful child process; the real wrapper/launch contract is
        # covered by test_direct_script_managed_launch... below.
        assert result.returncode == 0
    else:
        assert 'usage: agf' in output


def test_direct_script_managed_launch_outside_repo_keeps_stdlib_imports(tmp_path):
    """Real inert process proves more than --help or in-process import mocks."""
    credential = tmp_path / 'credential'
    credential.write_text('inert-fixture', encoding='utf-8')
    marker = tmp_path / 'started'
    config = tmp_path / 'runner.json'
    config.write_text(json.dumps({
        'hub': 'https://127.0.0.1:1', 'machine': 'fixture',
        'credential_file': str(credential),
        'projects': {'fixture': {'path': str(tmp_path)}},
        'supervisor': {'enabled': True, 'manifest_dir': str(tmp_path / 'manifests')},
        'cache_dir': str(tmp_path / 'cache'),
        'transport': {'mode': 'direct'},
        'agents': {'codex': {'interactive_command': [sys.executable, '-c',
            "from pathlib import Path; Path('started').write_text('once'); print('inert fixture')"]}},
    }), encoding='utf-8')
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    result = subprocess.run([sys.executable, str(Path(agf.__file__).resolve()),
        'codex', '--config', str(config), '--json'], cwd=tmp_path, env=env,
        capture_output=True, text=True, encoding='utf-8', timeout=25, check=False)
    assert result.returncode == 74, (result.stdout, result.stderr)
    receipt = json.loads(result.stdout)
    assert receipt['phase'] == 'finished' and receipt['agent_exit_code'] == 0
    assert receipt['reason'] == 'capture_pending'
    assert marker.read_text() == 'once'
    manifests = list((tmp_path / 'manifests').glob('runner_*.json'))
    assert len(manifests) == 1
    assert json.loads(manifests[0].read_text())['reason'] == 'completed'


@pytest.mark.parametrize('platform', ['posix', 'nt'])
def test_interactive_command_does_not_reuse_batch_defaults(monkeypatch, platform):
    from agent_profiles import PROFILES
    from tools.agent_command import resolve_interactive_command
    monkeypatch.setattr('tools.agent_command.resolve_command', lambda family, command, environment, **kw: list(command))
    # Recipe selection is independent of the machine's installed native/npm
    # launchers. Dedicated resolver tests cover their real filesystem layouts.
    monkeypatch.setattr('tools.agent_command.shutil.which', lambda *a, **kw: None)
    for family, expected in [('codex', 'codex'), ('claude_code', 'claude'), ('pi', 'pi'), ('zcode', 'zcode')]:
        assert resolve_interactive_command(family, {'command': list(PROFILES[family].default_command)},
                                           {}, platform=platform) == [expected]


def test_explicit_custom_interactive_command_and_disabled_command(monkeypatch):
    from tools.agent_command import InteractiveCommandError, resolve_interactive_command
    fixture = [sys.executable, '/fixture/terminal.py']
    assert resolve_interactive_command('codex', {'interactive_command': fixture}, {}) == fixture
    with pytest.raises(InteractiveCommandError, match='interactive_command_required'):
        resolve_interactive_command('codex', {'command': ['custom', '--batch', '{instruction}']}, {})
    with pytest.raises(InteractiveCommandError, match='agent_command_unavailable'):
        resolve_interactive_command('codex', {'command': None}, {})


def test_windows_interactive_refuses_batch_targets(monkeypatch):
    from tools.agent_command import InteractiveCommandError, resolve_interactive_command
    monkeypatch.setattr('tools.agent_command.shutil.which', lambda *a, **kw: 'C:\\bin\\custom.cmd')
    with pytest.raises(InteractiveCommandError, match='windows_batch_unsupported'):
        resolve_interactive_command('codex', {'interactive_command': ['custom']}, {}, platform='nt')


def test_doctor_never_probes_process_network_or_writes_config(monkeypatch, tmp_path, capsys):
    config = tmp_path / 'missing.yaml'
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **kw: pytest.fail('doctor spawned process'))
    monkeypatch.setattr(agf, '_load_cfg', lambda path: (_ for _ in ()).throw(ValueError('PRIVATE')))
    assert agf.main(['doctor', '--config', str(config), '--json']) == 65
    payload = json.loads(capsys.readouterr().out)
    assert payload['checks']['config'] == 'unavailable'
    assert 'PRIVATE' not in json.dumps(payload)
    assert not config.exists()


def _runner_config_fixture(tmp_path, *, agent=None):
    import yaml
    project = tmp_path / 'project'
    project.mkdir(exist_ok=True)
    credential = tmp_path / 'runner-credential'
    credential.write_text('private-runner-credential', encoding='utf-8')
    config = tmp_path / 'runner.yaml'
    config.write_text(yaml.safe_dump({
        'hub': 'https://hub.example.test', 'machine': 'fixture-machine',
        'credential_file': str(credential),
        'projects': {'fixture-project': {'path': str(project)}},
        'agents': {'codex': agent or {'command': None}},
        'supervisor': {'enabled': True, 'manifest_dir': str(tmp_path / 'manifests')},
        'cache_dir': str(tmp_path / 'cache'),
    }), encoding='utf-8')
    return config, project


def test_doctor_valid_config_is_read_only_and_does_not_claim_liveness(monkeypatch, tmp_path, capsys):
    import socket

    from tools.client_update import runtime
    config, project = _runner_config_fixture(tmp_path)
    monkeypatch.chdir(project)
    monkeypatch.setenv('AGENT_FLEET_CLIENT_HOME', str(tmp_path / 'client'))
    receipt = runtime.receipt_path('runner')
    receipt.parent.mkdir(parents=True)
    receipt.write_text('{"pid": -1, "credential": "never-display"}', encoding='utf-8')
    before = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **kw: pytest.fail('doctor spawned process'))
    monkeypatch.setattr(socket, 'create_connection', lambda *a, **kw: pytest.fail('doctor opened network'))
    status = agf.main(['doctor', '--config', str(config), '--json'])
    payload = json.loads(capsys.readouterr().out)
    assert status == (0 if payload['checks']['terminal'] == 'supported' else 65)
    assert payload['checks']['config'] == 'ready'
    assert payload['checks']['project'] == 'registered'
    assert payload['checks']['supervisor'] == 'configured'
    assert payload['runtime_records']['runner'] == 'present'
    assert 'alive' not in json.dumps(payload) and 'never-display' not in json.dumps(payload)
    assert 'private-runner-credential' not in json.dumps(payload)
    assert {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()} == before


@pytest.mark.parametrize('interactive', [None, [sys.executable, '/fixture/interactive.py']])
def test_runner_config_preserves_explicit_interactive_recipe(tmp_path, interactive):
    from tools.runner_config import load_config
    batch = ['custom-batch', '{instruction}']
    config, _ = _runner_config_fixture(tmp_path, agent={
        'command': batch, 'interactive_command': interactive,
    })
    cfg = load_config(config)
    assert cfg.agents['codex']['command'] == batch
    assert cfg.agents['codex']['interactive_command'] == interactive


@pytest.mark.parametrize('interactive', ['shell command', [], [''], ['cmd', '{instruction}'], ['cmd\x00']])
def test_runner_config_rejects_invalid_interactive_recipe(tmp_path, interactive):
    from tools.runner_config import ConfigError, load_config
    config, _ = _runner_config_fixture(tmp_path, agent={
        'command': None, 'interactive_command': interactive,
    })
    with pytest.raises(ConfigError, match='interactive_command must'):
        load_config(config)


def _session_fixture(tmp_path, **overrides):
    from tools.supervisor.model import ManagedSessionManifest
    session_id = 'runner_0123456789abcdef_cli_0123456789abcdef'
    manifest = ManagedSessionManifest(
        session_id=session_id, machine_id='fixture-machine', process_group_id='pg_fixture',
        agent='codex', capability_manifest={'launch_origin': 'agf', 'native_identity_state': 'verified'},
    )
    for key, value in overrides.items():
        setattr(manifest, key, value)
    path = tmp_path / (session_id + '.json')
    path.write_text(manifest.to_json(), encoding='utf-8')
    cfg = SimpleNamespace(managed_enabled=True, supervisor_manifest_dir=tmp_path, machine='fixture-machine')
    return session_id, path, cfg


def test_session_show_reads_manifest_without_supervisor_side_effects(monkeypatch, tmp_path, capsys):
    session_id, path, cfg = _session_fixture(tmp_path)
    before = path.read_bytes()
    monkeypatch.setattr(agf, '_load_cfg', lambda p: cfg)
    monkeypatch.setattr('tools.supervisor.supervisor.Supervisor', lambda *a, **kw: pytest.fail('show created supervisor'))
    assert agf.main(['session', 'show', session_id, '--json']) == 0
    session = json.loads(capsys.readouterr().out)['session']
    assert session['session_id'] == session_id
    assert session['native_identity_state'] == 'verified'
    assert set(session) == {'session_id', 'machine_id', 'agent', 'state', 'managed',
                            'process_group_id', 'native_identity_state'}
    assert path.read_bytes() == before


@pytest.mark.parametrize('overrides', [
    {'machine_id': 'other-machine'}, {'session_id': 'runner_cli_ffffffffffffffff'},
    {'capability_manifest': {'launch_origin': 'runner'}},
])
def test_session_stop_rejects_identity_mismatch_before_supervisor(monkeypatch, tmp_path, capsys, overrides):
    session_id, _, cfg = _session_fixture(tmp_path, **overrides)
    monkeypatch.setattr(agf, '_load_cfg', lambda p: cfg)
    monkeypatch.setattr('tools.supervisor.supervisor.Supervisor', lambda *a, **kw: pytest.fail('stop crossed identity boundary'))
    assert agf.main(['session', 'stop', session_id, '--json']) == 69
    assert json.loads(capsys.readouterr().out) == {'ok': False, 'error': 'session_identity_mismatch'}


def test_session_stop_uses_supervisor_authority_and_bounded_result(monkeypatch, tmp_path, capsys):
    session_id, _, cfg = _session_fixture(tmp_path)
    monkeypatch.setattr(agf, '_load_cfg', lambda p: cfg)
    calls = []
    class FixtureSupervisor:
        def __init__(self, root, machine):
            assert root == tmp_path and machine == cfg.machine
        def get(self, target):
            calls.append(('get', target))
        def terminate_session(self, target):
            calls.append(('stop', target))
            return 'terminated'
    monkeypatch.setattr('tools.supervisor.supervisor.Supervisor', FixtureSupervisor)
    assert agf.main(['session', 'stop', session_id, '--json']) == 0
    assert calls == [('get', session_id), ('stop', session_id)]
    assert json.loads(capsys.readouterr().out)['status'] == 'terminated'


@pytest.mark.parametrize('content', ['{"private": ', 'x' * 32769], ids=['corrupt', 'oversized'])
def test_session_corrupt_or_oversized_manifest_has_bounded_error(monkeypatch, tmp_path, capsys, content):
    session_id, path, cfg = _session_fixture(tmp_path)
    path.write_text(content, encoding='utf-8')
    monkeypatch.setattr(agf, '_load_cfg', lambda p: cfg)
    assert agf.main(['session', 'show', session_id, '--json']) == 69
    assert json.loads(capsys.readouterr().out) == {'ok': False, 'error': 'unknown_session'}
