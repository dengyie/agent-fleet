"""Terminal routing must fail before authentication when its input is unsafe."""
import sys

import pytest

from tools import agf, agf_agy


@pytest.mark.parametrize('argv', [['agy', '-1'], ['agy', 'chat'], ['agy', 'resume']])
def test_explicit_chat_requires_both_terminal_streams(monkeypatch, argv):
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr('tools.agf_auth.authenticated_client',
                        lambda *a, **kw: pytest.fail('non-terminal chat reached authentication'))
    assert agf.main(argv) == 1


@pytest.mark.parametrize('argv,action,number', [
    (['agy'], 'chat', None), (['agy', '-2'], 'chat', -2),
    (['agy', 'chat', '--native-default'], 'chat', None),
    (['agy', 'resume'], 'resume', None), (['agy', 'login', '-1'], 'login', -1),
    (['agy', 'use'], 'use', None), (['agy', '--json'], None, None),
    (['agy', '--detach'], None, None), (['agy', '--', '-1'], None, None),
    (['agy', '--profile', '-1'], 'chat', None),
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
