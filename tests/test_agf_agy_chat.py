"""Terminal routing must fail before authentication when its input is unsafe."""
import sys

import pytest

from tools import agf, agf_agy


@pytest.fixture
def project_config(tmp_path, monkeypatch):
    import json
    home = tmp_path / 'home'
    home.mkdir()
    first, second = tmp_path / 'first', tmp_path / '第二个项目'
    first.mkdir()
    second.mkdir()
    config = tmp_path / 'runner.yaml'
    config.write_text(json.dumps({'hub': 'https://fleet.example.test', 'machine': 'mac',
        'credential_file': '/private/never-open', 'projects': {
            'first': {'path': str(first)}, 'second': {'path': str(second)}}}), encoding='utf-8')
    monkeypatch.chdir(home)
    return config, first, second


@pytest.mark.parametrize('args', [['chat'], ['chat', '-1']])
def test_home_project_menu_reaches_chat_with_exact_project_and_account(project_config, monkeypatch, capsys, args):
    from types import SimpleNamespace
    config, first, second = project_config
    answers = iter(['0', '3', '2'])
    monkeypatch.setattr('builtins.input', lambda: next(answers))
    calls = []
    client = SimpleNamespace(origin='https://fleet.example.test', close=lambda: calls.append('closed'))
    monkeypatch.setattr('tools.agf_auth.authenticated_client',
        lambda *a, **kw: (client, {'id': 'owner', 'role': 'admin'}))
    monkeypatch.setattr('tools.agf_agy_chat.run_chat',
        lambda client, ns, machine, project, operator:
            calls.append((ns.action, ns.account_number, machine, project, operator)) or 0)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: True)
    assert agf.main(['agy', *args, '--config', str(config)]) == 0
    assert calls == [('chat', -1 if args == ['chat', '-1'] else None, 'mac', 'second', 'owner'), 'closed']
    output = capsys.readouterr()
    assert '[1] first' in output.err and '[2] second' in output.err and '第二个项目' in output.err
    assert '请输入列表中的编号' in output.err and '已选择项目：second' in output.err
    assert 'client_token' not in output.err


@pytest.mark.parametrize('choice', ['q', '', KeyboardInterrupt, EOFError])
def test_cancel_home_project_menu_never_authenticates_or_creates_task(project_config, monkeypatch, capsys, choice):
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: True)
    def answer():
        if isinstance(choice, type):
            raise choice()
        return choice
    monkeypatch.setattr('builtins.input', answer)
    monkeypatch.setattr('tools.agf_auth.authenticated_client',
        lambda *a, **kw: pytest.fail('cancelled project selection reached authentication'))
    assert agf.main(['agy', 'chat', '-1', '--config', str(project_config[0])]) == 130
    output = capsys.readouterr()
    assert '已取消项目选择，未提交任务' in output.err and 'client_token' not in output.err


@pytest.mark.parametrize('args', [['use', '--json'], ['use', '--detach'], ['use'], ['use', '--', 'prompt']])
def test_one_shot_calls_do_not_guess_project_even_on_tty(project_config, monkeypatch, capsys, args):
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: pytest.fail('one-shot call prompted for project'))
    monkeypatch.setattr('tools.agf_auth.authenticated_client', lambda *a, **kw: pytest.fail('unbound project authenticated'))
    assert agf.main(['agy', '--config', str(project_config[0]), *args]) == 1
    output = capsys.readouterr()
    assert 'project_unregistered_or_ambiguous' in output.out + output.err
    assert 'client_token' not in output.out + output.err


@pytest.mark.parametrize('args', [['--hub', 'https://other.example.test'], ['--machine', 'remote']])
def test_local_project_menu_cannot_be_used_for_other_hub_or_machine(project_config, monkeypatch, capsys, args):
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: pytest.fail('remote target showed local project menu'))
    monkeypatch.setattr('tools.agf_auth.authenticated_client', lambda *a, **kw: pytest.fail('remote target authenticated'))
    assert agf.main(['agy', 'chat', '-1', '--config', str(project_config[0]), *args]) == 1
    assert 'chat_local_machine_required' in capsys.readouterr().err


def test_invalid_local_hub_fails_before_project_menu(project_config, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: pytest.fail('invalid hub showed project menu'))
    config = project_config[0]
    config.write_text(config.read_text(encoding='utf-8').replace(
        'https://fleet.example.test', 'not-a-hub'), encoding='utf-8')
    assert agf.main(['agy', 'chat', '-1', '--config', str(config)]) == 1
    output = capsys.readouterr().err
    assert 'fleet_connection_required' in output and 'client_token' not in output


@pytest.mark.parametrize('project', [None, 'second'])
def test_unique_cwd_or_explicit_project_never_opens_menu(project_config, monkeypatch, project):
    config, first, _ = project_config
    monkeypatch.chdir(first)
    monkeypatch.setattr('builtins.input', lambda: pytest.fail('known project prompted'))
    ns = agf.build_parser().parse_args(['agy', 'chat', '-1', '--config', str(config),
        *(['--project', project] if project else [])])
    assert agf_agy._configuration(ns)[2] == (project or 'first')


def test_ambiguous_cwd_menu_uses_registered_matching_projects(project_config, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: True)
    import json
    config, first, _ = project_config
    data = json.loads(config.read_text(encoding='utf-8'))
    data['projects']['nested'] = {'path': str(first / 'nested')}
    config.write_text(json.dumps(data), encoding='utf-8')
    (first / 'nested').mkdir()
    monkeypatch.chdir(first / 'nested')
    monkeypatch.setattr('builtins.input', lambda: '2')
    ns = agf.build_parser().parse_args(['agy', 'chat', '-1', '--config', str(config)])
    assert agf_agy._configuration(ns)[2] == 'nested'
    output = capsys.readouterr()
    assert '[1] first' in output.err and '[2] nested' in output.err and 'second' not in output.err


@pytest.mark.parametrize('projects', [{}, {'bad/key': {'path': '/tmp'}}, {'relative': {'path': 'relative'}}, []])
def test_unusable_registry_fails_without_recovery_advice(project_config, monkeypatch, capsys, projects):
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: True)
    import json
    config = project_config[0]
    data = json.loads(config.read_text(encoding='utf-8'))
    data['projects'] = projects
    config.write_text(json.dumps(data), encoding='utf-8')
    monkeypatch.setattr('builtins.input', lambda: pytest.fail('unusable registry prompted'))
    monkeypatch.setattr('tools.agf_auth.authenticated_client', lambda *a, **kw: pytest.fail('unusable registry authenticated'))
    assert agf.main(['agy', 'chat', '-1', '--config', str(config)]) == 1
    output = capsys.readouterr()
    assert 'project_unregistered' in output.err and 'client_token' not in output.err


@pytest.mark.parametrize('argv', [['agy', '-1'], ['agy', 'chat'], ['agy', 'resume']])
def test_explicit_chat_requires_both_terminal_streams(monkeypatch, argv):
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr('tools.agf_auth.authenticated_client',
                        lambda *a, **kw: pytest.fail('non-terminal chat reached authentication'))
    assert agf.main(argv) == 1


@pytest.mark.parametrize('argv,action,number', [
    (['agy'], 'terminal', None), (['agy', '-2'], 'terminal', -2),
    (['agy', 'chat', '--native-default'], 'chat', None),
    (['agy', 'resume'], 'resume', None), (['agy', 'login', '-1'], 'login', -1),
    (['agy', 'use'], 'use', None), (['agy', '--json'], 'terminal', None),
    (['agy', '--detach'], 'terminal', None), (['agy', '--', '-1'], 'terminal', None),
    (['agy', '--profile', '-1'], 'terminal', None),
])
def test_chat_routes_preserve_existing_single_task_contract(monkeypatch, argv, action, number):
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: True)
    ns = agf.build_parser().parse_args(argv)
    assert agf_agy.chat_action(ns) == action
    assert ns.account_number == number


@pytest.mark.parametrize('extra', [['--json'], ['--detach'], ['--', 'task'], ['--client-token', 'x']])
def test_chat_rejects_single_task_flags(extra):
    ns = agf.build_parser().parse_args(['agy', 'chat', *extra])
    with pytest.raises(ValueError):
        agf_agy._validate(ns)


def test_other_providers_cannot_use_chat_or_resume():
    for family in ('codex', 'claude'):
        with pytest.raises(agf.CliError):
            agf.build_parser().parse_args([family, 'chat'])
