"""Top-level status must not substitute an ACP identity for a native account."""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from tests.test_agf_agy_identity import local_account
from tools import agf, agf_status


@pytest.mark.parametrize('native_login', [False, True], ids=['not-initialized', 'native-email'])
def test_status_preserves_native_identity_and_separates_acp_state(
        local_account, monkeypatch, tmp_path, capsys, native_login):
    row, options, directory, _ = local_account
    row['provider'] = 'agy'
    (directory / 'profile').chmod(0o700)
    if native_login:
        home = directory / 'profile' / 'native-home'
        cli = home / '.gemini' / 'antigravity-cli'
        cli.mkdir(parents=True)
        home.chmod(0o700)
        (cli / 'cli.log').write_text(
            'I1206 12:00:00.000000 322 server_oauth.go:226] '
            'OAuth: authenticated successfully as native@example.test\n', encoding='utf-8')

    user = {'id': options['owner_id'], 'email': 'owner@example.test', 'role': 'admin'}
    store = SimpleNamespace(read=lambda: {'schema': 1, 'token': 'fixture-token'})
    monkeypatch.setattr(agf_status, 'AuthStore', lambda origin:
                        SimpleNamespace(reading=lambda: nullcontext(store)))
    monkeypatch.setattr('tools.agf_agy_slots.auth_root', lambda: tmp_path / 'cli-auth')

    class Client:
        origin = options['origin']

        def request(self, path, **kwargs):
            if path == '/api/machines/local':
                return {'machine': 'local', 'current': {'reachable': True}}
            assert path == '/api/machines/local/provider-accounts'
            return {'accounts': [row]}

    monkeypatch.setattr(agf_status.auth, '_client', lambda *args: Client())
    monkeypatch.setattr(agf_status.auth, '_user', lambda *args, **kwargs: user)
    monkeypatch.setattr(agf_status, '_runtime', lambda: {})
    monkeypatch.setattr(agf_status.runtime, 'client_info', lambda: {})
    monkeypatch.setattr(agf_status, '_client_statuses', lambda *args: {
        family: {'name': agf_status._DISPLAY_NAMES[family], 'installed': None,
                 'login_state': 'unknown', 'scope': 'local_native'}
        for family in agf_status._STATUS_FAMILIES})
    ns = agf.build_parser().parse_args(['status', '--config', str(options['config_path'])])
    result = agf_status.collect(ns)
    projected = result['agent_accounts']['agy']['accounts'][0]
    assert projected == result['provider_accounts'][0]
    assert projected['state'] == 'ready'  # Legacy JSON field remains ACP state.
    assert projected['google_identity']['email'] == 'actual@example.test'
    expected = 'last_authenticated' if native_login else 'uninitialized'
    assert projected['native_profile_state'] == expected
    if native_login:
        assert projected['native_google_identity']['email'] == 'native@example.test'
    else:
        assert 'native_google_identity' not in projected

    agf_status.display(result)
    output = capsys.readouterr().out
    account_line = next(line for line in output.splitlines() if row['account_id'] in line)
    assert 'ACP 管理状态（与原生登录分开）：已登录' in output
    assert '已登录' not in account_line
    if native_login:
        assert 'native@example.test' in account_line
        assert 'actual@example.test' not in account_line
        assert '登录态由原生 AGY 核验' in account_line
    else:
        assert '原生待登录 · ACP 上次认证：actual@example.test' in account_line
        assert '首次启动后由原生 AGY 登录' in account_line
