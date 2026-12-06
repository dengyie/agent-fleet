"""Human CLI behavior through actual command boundaries; no vendor calls."""
import json

import pytest

from tools import agf, agf_agy, agf_auth, agf_ui
from tests.test_agf_auth import auth_server, password_login, PASSWORD  # noqa: F401
from tests.test_agf_multiuser import other_user
from tests.test_agf_cli_contract import _session_fixture


def test_bare_menu_cancel_never_starts_provider_or_auth(monkeypatch, capsys):
    monkeypatch.setattr(agf.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: 'q')
    monkeypatch.setattr(agf, '_terminal', lambda: pytest.fail('menu cancellation started provider'))
    monkeypatch.setattr(agf_auth, 'authenticated_client', lambda *a, **kw: pytest.fail('menu cancellation authenticated'))
    assert agf.main([]) == 130
    output = capsys.readouterr()
    assert '[1]' in output.err and 'AGY' in output.err and '检查' in output.err
    assert '{' not in output.out + output.err


def test_bare_noninteractive_help_never_prompts(monkeypatch, capsys):
    monkeypatch.setattr(agf.sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr('builtins.input', lambda: pytest.fail('pipe prompted'))
    assert agf.main([]) == 0
    assert 'usage: agf' in capsys.readouterr().out


def test_bare_menu_exposes_login_cancellation(monkeypatch, capsys):
    monkeypatch.setattr(agf.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: '10')
    actions = []
    def run(ns):
        actions.append(ns.action)
        return 0
    monkeypatch.setattr(agf_agy, 'run', run)
    assert agf.main([]) == 0
    assert actions == ['cancel-login']
    assert '[10] 取消等待中的 AGY 登录' in capsys.readouterr().err


@pytest.mark.parametrize('state', ['starting', 'waiting', 'verifying'])
def test_cancel_login_works_at_the_command_boundary_on_every_platform(monkeypatch, capsys, state):
    from tools.provider_accounts_cli import ProviderAccountClient
    row = {'account_id': 'pa_' + 'a' * 32, 'machine': 'local', 'name': '2', 'state': state,
           'enabled': True, 'login_command_id': 'cmd_' + 'b' * 32}
    calls = []
    def request(self, path, body=None, **kwargs):
        calls.append((path, body))
        if body is not None:
            assert body['operation'] == 'cancel_login' and body['login_command_id'] == row['login_command_id']
            return {'ok': True, 'operation': {'command_id': 'cmd_' + 'c' * 32,
                'account_id': row['account_id'], 'operation': 'cancel_login', 'state': 'starting'}}
        return {'account': dict(row)} if path.startswith('/api/provider-accounts/') else {'accounts': [dict(row)]}
    monkeypatch.setattr(ProviderAccountClient, 'request', request)
    monkeypatch.setattr(agf_auth, 'authenticated_client', lambda *a, **kw:
                        (ProviderAccountClient('https://fleet.example.test', persistent=True), {'id': 'fixture-owner', 'role': 'admin'}))
    monkeypatch.setattr(agf.sys.stdin, 'isatty', lambda: True)
    choices = iter(['0', '1'])
    monkeypatch.setattr('builtins.input', lambda: next(choices))
    assert agf.main(['agy', 'cancel-login', '--hub', 'https://fleet.example.test', '--machine', 'local']) == 0
    output = capsys.readouterr()
    assert '请输入列表中的编号' in output.err and '恢复取消请求：' in output.err
    assert '已提交取消登录请求' in output.out and '{' not in output.out
    assert sum(body is not None for _, body in calls) == 1
    assert any(path == '/api/provider-accounts/' + row['account_id'] and body is None for path, body in calls)


def test_native_status_and_info_have_human_output_and_stable_json(monkeypatch, capsys):
    from tools import agf_provider
    monkeypatch.setattr(agf_provider, 'info', lambda _: {'ok': True, 'agent_family': 'codex',
        'installed': True, 'version': '1.2.3'})
    monkeypatch.setattr(agf_provider, 'status', lambda _: {'ok': False, 'command': 'status',
        'agent_family': 'codex', 'auth_state': 'signed_out', 'provider_exit_code': 1})
    assert agf.main(['codex', 'info']) == 0
    output = capsys.readouterr().out
    assert 'Codex' in output and '已安装' in output and '1.2.3' in output and '{' not in output
    assert agf.main(['codex', 'status']) == 1
    output = capsys.readouterr()
    assert '未登录' in output.out + output.err and 'agf codex login' in output.out + output.err
    assert '{' not in output.out + output.err
    assert agf.main(['codex', 'status', '--json']) == 1
    assert json.loads(capsys.readouterr().out)['auth_state'] == 'signed_out'


def test_doctor_human_diagnosis_and_error_do_not_dump_config(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(agf, '_load_cfg', lambda _: (_ for _ in ()).throw(ValueError('SECRET')))
    monkeypatch.setattr(agf, '_terminal', lambda: pytest.fail('doctor started terminal'))
    assert agf.main(['doctor', '--config', str(tmp_path / 'missing')]) == 65
    output = capsys.readouterr()
    assert '本机检查' in output.out + output.err and '配置' in output.out + output.err
    assert '{' not in output.out + output.err and 'SECRET' not in output.out + output.err
    assert agf.main(['codex', '--unknown', 'SECRET']) == 64
    output = capsys.readouterr()
    assert '参数不正确' in output.err and 'agf --help' in output.err and 'SECRET' not in output.err


def test_session_list_show_picker_preserve_foreign_manifest(monkeypatch, tmp_path, capsys):
    sid, path, cfg = _session_fixture(tmp_path)
    foreign = json.loads(path.read_text())
    foreign['session_id'] = 'runner_0123456789abcdef_cli_ffffffffffffffff'
    foreign['machine_id'] = 'other-machine'
    (tmp_path / (foreign['session_id'] + '.json')).write_text(json.dumps(foreign), encoding='utf-8')
    before = {p: p.read_bytes() for p in tmp_path.glob('*.json')}
    monkeypatch.setattr(agf, '_load_cfg', lambda _: cfg)
    assert agf.main(['session', 'list']) == 0
    output = capsys.readouterr().out
    assert '[1]' in output and 'Codex' in output and 'other-machine' not in output and '{' not in output
    monkeypatch.setattr(agf.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: '1')
    assert agf.main(['session', 'show']) == 0
    assert sid in capsys.readouterr().out
    assert {p: p.read_bytes() for p in tmp_path.glob('*.json')} == before


def test_fleet_saved_account_menu_switches_exact_identity_without_login(auth_server, monkeypatch, capsys):
    import getpass
    origin, app = auth_server
    password_login(origin, monkeypatch, capsys)
    other_user(app)
    monkeypatch.setattr(getpass, 'getpass', lambda _: PASSWORD)
    assert agf.main(['login', '--hub', origin, '--method', 'password',
                     '--operator', 'other@example.test', '--json']) == 0
    capsys.readouterr()
    monkeypatch.setattr(agf.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: '1')
    monkeypatch.setattr(agf_auth.webbrowser, 'open', lambda *a, **kw: pytest.fail('switch opened browser'))
    assert agf.main(['login', '--hub', origin, '--select']) == 0
    output = capsys.readouterr()
    assert '[1]' in output.err and 'cli@example.test' in output.out and '{' not in output.out
    assert agf.main(['whoami', '--hub', origin, '--json']) == 0
    assert json.loads(capsys.readouterr().out)['user']['email'] == 'cli@example.test'


@pytest.mark.parametrize('choice', ['q', ''])
def test_cancel_saved_account_menu_preserves_cached_identity(auth_server, monkeypatch, capsys, choice):
    from tools.agf_auth_store import AuthStore
    origin, _ = auth_server
    password_login(origin, monkeypatch, capsys)
    with AuthStore(origin).locked() as cache:
        before = cache.read()
    monkeypatch.setattr(agf.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: choice)
    assert agf.main(['login', '--hub', origin, '--select']) == 130
    with AuthStore(origin).locked() as cache:
        assert cache.read() == before
    assert '已取消' in capsys.readouterr().err


def test_noninteractive_session_choice_explains_required_input(monkeypatch, tmp_path, capsys):
    _, _, cfg = _session_fixture(tmp_path)
    monkeypatch.setattr(agf, '_load_cfg', lambda _: cfg)
    monkeypatch.setattr(agf.sys.stdin, 'isatty', lambda: False)
    assert agf.main(['session', 'show', '--json']) == 69
    assert json.loads(capsys.readouterr().out)['error'] == 'interactive_input_required'


def test_agy_human_receipt_and_events_never_dump_wire_json(capsys):
    agf_agy._emit({'ok': True, 'task': {'task_id': 't-123456789abc', 'state': 'queued',
        'machine': 'mac', 'project': 'test'}}, as_json=False)
    agf_ui.event({'kind': 'assistant_message', 'payload': {'text': '完成\n测试通过\x1b[2J'}})
    agf_ui.event({'kind': 'tool_call', 'payload': {'tool_name': 'Bash', 'arguments': 'SECRET'}})
    agf_ui.event({'kind': 'unknown', 'payload': {'secret': 'SECRET'}})
    output = capsys.readouterr()
    assert '排队中' in output.out and '完成\n测试通过' in output.err and '执行工具：Bash' in output.err
    assert '{' not in output.out + output.err and '\x1b' not in output.err and 'SECRET' not in output.err


def test_native_verification_banner_explains_required_action(capsys):
    agf_ui.event({'kind': 'assistant_message', 'payload': {'text': '\n⚠ Verification Required\n'}})
    output = capsys.readouterr().err
    assert 'Verification Required' in output
    assert 'Google 账号验证' in output and '重新登录' in output


def test_ready_account_only_claims_login_not_model_access():
    assert agf_ui.agy_account_state({'state': 'ready', 'enabled': True}) == '已登录'


def test_human_errors_and_fleet_identity_escape_terminal_text(capsys):
    agf_ui.display({'ok': True, 'user': {'name': '名字\u202e\x1b[2J', 'email': 'a@test', 'role': 'admin'},
                    'hub': 'https://fleet.example.test'})
    agf_ui.error('transport_unknown')
    output = capsys.readouterr()
    assert '\x1b' not in output.out and '\u202e' not in output.out
    assert '--client-token' in output.err and '{' not in output.out + output.err


def test_google_account_label_prioritizes_proven_email_and_keeps_name_as_remark(capsys):
    row = {'account_id': 'pa_' + 'a' * 32, 'name': '2', 'state': 'ready', 'enabled': True,
           'google_identity': {'email': 'actual@example.test', 'source': 'native_login_log',
                               'state': 'last_authenticated'}}
    agf_agy._print_accounts([row], 'local', stream=agf.sys.stdout)
    output = capsys.readouterr().out
    assert '[1] actual@example.test（上次 Google 认证）' in output
    assert '名称：2' in output and 'Fleet ID：pa_' + 'a' * 32 in output and '已登录' in output
    for identity in [None, {'email': 'forged@example.test'},
                     {'email': 'secret\x1b[2J@example.test', 'source': 'native_login_log',
                      'state': 'last_authenticated'}]:
        row['google_identity'] = identity
        label = agf_ui.google_account_label(row)
        assert label.startswith('Google 身份未确认') and '\x1b' not in label


def test_google_account_label_uses_fleet_id_when_email_is_unconfirmed():
    label = agf_ui.google_account_label({'account_id': 'pa_' + 'b' * 32, 'name': 'second'})
    assert 'Google 身份未确认' in label
    assert '名称：second' in label
    assert 'Fleet ID：pa_' + 'b' * 32 in label
