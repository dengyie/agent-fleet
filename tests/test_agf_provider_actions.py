"""Native auth subprocess contracts; never invoke an installed Agent/OAuth."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tools import agf, agf_provider as provider


@pytest.fixture
def native(tmp_path, monkeypatch):
    marker = tmp_path / 'trace.json'
    script = tmp_path / 'native.py'
    script.write_text('''import json,sys,os
from pathlib import Path
Path(%r).write_text(json.dumps({'argv':sys.argv[1:], 'env':dict(os.environ)}))
if sys.argv[1:] == ['--version']:
    print('2.1.318 (Claude Code)')
elif sys.argv[1:] == ['auth','status','--json']:
    print(json.dumps({'loggedIn':True,'apiKey':'DO_NOT_PRINT','email':'PRIVATE_EMAIL'}))
elif sys.argv[1:] == ['login','status']:
    print('Logged in using an API key - DO_NOT_PRINT',file=sys.stderr)
elif sys.argv[1:] == ['auth','login'] or sys.argv[1:] == ['login','--device-auth']:
    pass
else: sys.exit(19)
''' % str(marker), encoding='utf-8')
    monkeypatch.setattr(provider, 'command_for', lambda family, env: [sys.executable, str(script)])
    monkeypatch.setenv('AGENT_FLEET_TOKEN', 'DO_NOT_INHERIT')
    monkeypatch.setattr(agf, '_load_cfg', lambda *_: pytest.fail('auth loaded node credentials'))
    return marker


def test_info_uses_full_launcher_and_safe_version(native, capsys):
    assert agf.main(['claude', 'info', '--json']) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['version'] == '2.1.318 (Claude Code)'
    trace = json.loads(native.read_text())
    assert trace['argv'] == ['--version'] and 'AGENT_FLEET_TOKEN' not in trace['env']


@pytest.mark.parametrize('family', ['claude', 'codex'])
def test_status_projects_native_auth_without_secrets(native, capsys, family):
    assert agf.main([family, 'status', '--json']) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)['auth_state'] == 'authenticated'
    assert 'DO_NOT_PRINT' not in output.out + output.err and 'PRIVATE_EMAIL' not in output.out + output.err


def test_native_login_uses_auth_subcommand_no_capture(native, monkeypatch):
    if os.name == 'nt':
        from tools.interactive.windows_terminal import WindowsTerminalSession as Terminal
    else:
        from tools.interactive.posix_terminal import PosixTerminalSession as Terminal
    with open(os.devnull, 'rb') as source, open(os.devnull, 'wb') as sink:
        terminal = Terminal(stdin=source, stdout=sink)
        assert provider.login('claude_code', terminal=terminal) == 0
    trace = json.loads(native.read_text())
    assert trace['argv'] == ['auth', 'login']
    assert 'AGENT_FLEET_TOKEN' not in trace['env']


def test_codex_device_login_closes_terminal_on_spawn_failure(native):
    seen = []
    class Terminal:
        def spawn(self, argv, *args, **kw):
            seen.append(argv)
            raise OSError('private message')
        def close(self):
            seen.append('closed')
    with pytest.raises(OSError):
        provider.login('codex', terminal=Terminal(), device_auth=True)
    assert seen[0][-2:] == ['login', '--device-auth'] and seen[-1] == 'closed'


@pytest.mark.parametrize('args', [
    ['claude','login','--profile','second'], ['codex','status','--device-auth'],
    ['claude','login','--','--api-key','SECRET'], ['agy','login','--mode=managed'],
    ['agy','status','--mode=local-only'], ['codex','--profile','second'],
    ['run','pi','login'], ['claude','login','--config','SECRET'],
    ['agy','info','--client-token','SECRET'], ['agy','accounts','--profile','SECRET'],
])
def test_invalid_auth_options_never_spawn_or_network(monkeypatch, capsys, args):
    from tools.provider_accounts_cli import ProviderAccountClient
    monkeypatch.setattr(agf, '_terminal', lambda: pytest.fail('spawn'))
    monkeypatch.setattr(ProviderAccountClient, 'request', lambda *a, **kw: pytest.fail('network'))
    assert agf.main([*args, '--json']) != 0
    output = capsys.readouterr()
    assert 'SECRET' not in output.out + output.err


def test_unknown_native_status_never_claims_authentication(monkeypatch, capsys):
    monkeypatch.setattr(provider, 'command_for', lambda *a: [sys.executable, '-c', "print('broken')"])
    assert agf.main(['codex', 'status', '--json']) != 0
    assert json.loads(capsys.readouterr().out)['auth_state'] == 'unknown'


def test_missing_executable_is_bounded(monkeypatch, capsys):
    monkeypatch.setattr(provider.shutil, 'which', lambda *a, **kw: None)
    assert agf.main(['claude','login','--json']) == 69
    assert json.loads(capsys.readouterr().out)['error'] == 'provider_executable_missing'


def test_status_timeout_is_bounded(native, monkeypatch, capsys):
    monkeypatch.setattr(provider, 'run_bounded', lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired('SECRET', 10)))
    assert agf.main(['codex','status','--json']) == 69
    out = capsys.readouterr()
    assert json.loads(out.out)['error'] == 'provider_status_timeout' and 'SECRET' not in out.out + out.err


def test_direct_agf_help_describes_actions_outside_checkout(tmp_path):
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    env['PYTHONIOENCODING'] = 'cp1252'
    result = subprocess.run([sys.executable, str(Path(agf.__file__)), 'agy', '--help'], cwd=tmp_path,
                            env=env, capture_output=True, timeout=20)
    assert result.returncode == 0
    assert '独立账号' in result.stdout.decode('utf-8')
    assert all(word in result.stdout for word in (b'login', b'accounts', b'use', b'status', b'--profile'))


@pytest.mark.parametrize('family,stdout,stderr', [
    ('claude',b'{"loggedIn":false}',b''),('codex',b'',b'Not logged in\n'),
])
def test_signed_out_status_has_exit_one(native,monkeypatch,capsys,family,stdout,stderr):
    monkeypatch.setattr(provider,'run_bounded',lambda *a,**kw: subprocess.CompletedProcess([],1,stdout,stderr))
    assert agf.main([family,'status','--json']) == 1
    assert json.loads(capsys.readouterr().out)['auth_state'] == 'signed_out'
