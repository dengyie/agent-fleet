"""Real inert CLI processes for status; never execute installed Agents or OAuth."""
import json
import sys
import time
from types import SimpleNamespace

import pytest

from tools import agf_inventory as inventory, agf_provider as provider, agf_status


@pytest.fixture
def native(tmp_path, monkeypatch):
    script = tmp_path / 'native.py'
    script.write_text('''import json,sys,time
family,mode=sys.argv[1:3]
argv=sys.argv[3:]
if mode=='timeout': time.sleep(10)
if argv==['--version']:
 print('2.1.318 (Claude Code)' if family=='claude_code' else '1.2.3')
elif family=='claude_code' and argv==['auth','status','--json']:
 if mode=='garbage': print('DO_NOT_PRINT');sys.exit(2)
 print(json.dumps({'loggedIn':mode!='signed_out','email':'person@example.test',
 'authMethod':'claude.ai','apiProvider':'firstParty','subscriptionType':'max',
 'apiKey':'DO_NOT_PRINT','accessToken':'DO_NOT_PRINT'}))
 sys.exit(1 if mode=='signed_out' else 0)
elif family=='codex' and argv==['login','status']:
 if mode=='configured':
  print('API key configured - DO_NOT_PRINT\\nAuthentication uses the configured provider.',file=sys.stderr);sys.exit(0)
 print('Not logged in' if mode=='signed_out' else 'Logged in using an API key - DO_NOT_PRINT',file=sys.stderr)
 sys.exit(1 if mode=='signed_out' else 0)
else:
 print('UNEXPECTED_SUBCOMMAND');sys.exit(97)
''', encoding='utf-8')
    modes = {}
    monkeypatch.setattr(provider, 'command_for', lambda family, env: [sys.executable, str(script), family, modes.get(family, 'ready')])
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    monkeypatch.setenv('GEMINI_HOME', str(tmp_path / '.gemini'))
    monkeypatch.setattr('tools.agf.DEFAULT_CONFIG_PATH', tmp_path / 'runner.yaml')
    return modes


def test_inventory_collects_native_versions_and_logins_without_credentials(native, capsys):
    rows = inventory.collect()
    assert tuple(rows) == inventory.FAMILIES
    assert all(row['installed'] is True for row in rows.values())
    assert rows['codex']['version'] == '1.2.3'
    assert rows['claude_code']['login_state'] == 'authenticated'
    assert rows['claude_code']['account']['email'] == 'person@example.test'
    assert rows['codex']['account'] == {'authMethod': 'api_key'}
    assert rows['agy']['login_state'] == 'unsupported'
    assert rows['pi']['login_state'] == 'unsupported'
    assert all(row['scope'] == 'local_native' for row in rows.values())
    assert 'DO_NOT_PRINT' not in json.dumps(rows) + capsys.readouterr().out


@pytest.mark.parametrize('family', ['claude_code', 'codex'])
def test_native_signed_out_does_not_publish_account_identity(native, family):
    native[family] = 'signed_out'
    row = inventory._probe(family)
    assert row['login_state'] == 'signed_out'
    assert 'account' not in row


def test_unrecognized_native_response_is_unknown(native):
    native['claude_code'] = 'garbage'
    row = inventory._probe('claude_code')
    assert row['login_state'] == 'unknown'
    assert 'DO_NOT_PRINT' not in json.dumps(row)


def test_missing_launcher_is_not_a_signed_out_account(monkeypatch):
    monkeypatch.setattr(provider.shutil, 'which', lambda *a, **kw: None)
    row = inventory._probe('codex')
    assert row['installed'] is False
    assert row['installation_state'] == 'missing'
    assert row['login_state'] == 'not_installed'


def test_windows_batch_is_installed_but_not_executed(monkeypatch):
    def batch(*args):
        raise provider.ProviderActionError('windows_batch_unsupported')
    monkeypatch.setattr(provider, 'command_for', batch)
    row = inventory._probe('agy')
    assert row['installed'] is True
    assert row['installation_state'] == 'unsupported_launcher'
    assert row['version'] is None
    assert row['login_state'] == 'unknown'


def test_slow_version_uses_one_provider_deadline_and_reaps_process(native, monkeypatch):
    native['codex'] = 'timeout'
    monkeypatch.setattr(inventory, 'PROBE_BUDGET_S', .15)
    started = time.monotonic()
    row = inventory._probe('codex')
    assert time.monotonic() - started < 3
    assert row['installed'] is True
    assert row['version'] is None
    assert row['login_state'] == 'unknown'


def test_auth_failure_retains_proven_installation(native, monkeypatch):
    monkeypatch.setattr(provider, 'status', lambda *a, **kw: (_ for _ in ()).throw(OSError('DO_NOT_PRINT')))
    row = inventory._probe('claude_code')
    assert row['installed'] is True
    assert row['version'] == '2.1.318 (Claude Code)'
    assert row['login_state'] == 'unknown'
    assert 'DO_NOT_PRINT' not in json.dumps(row)


def test_native_agy_directory_is_not_login_evidence(native, tmp_path):
    profile = tmp_path / '.gemini/antigravity-cli'
    profile.mkdir(parents=True)
    marker = profile / 'credential'
    marker.write_text('DO_NOT_READ')
    before = marker.read_bytes()
    row = inventory._probe('agy')
    assert row['native_default']['discovered'] is True
    assert row['native_default']['state'] == 'unknown'
    assert marker.read_bytes() == before
    assert 'DO_NOT_READ' not in json.dumps(row)


def test_status_keeps_local_native_identity_separate_from_target_node(native, monkeypatch):
    value = {'fleet': {'state': 'signed_out', 'users': []}, 'client': {}, 'runtime': {},
             'machine': {'name': 'remote', 'reachable': False, 'state': 'reported'},
             'provider_accounts': [], 'provider_accounts_state': 'available'}
    monkeypatch.setattr(agf_status, '_client_statuses', inventory.collect)
    result = agf_status._decorate(value, 'https://fleet.example.test', 'remote')
    assert result['agent_accounts']['agy']['machine'] == 'remote'
    assert result['agent_accounts']['agy']['scope'] == 'target_node'
    assert result['agent_accounts']['claude_code']['scope'] == 'local_native'
    assert result['agent_accounts']['claude_code']['email'] == 'person@example.test'
    assert result['machine']['reachable'] is False


@pytest.mark.parametrize('target', ['local', 'other-machine', 'other-hub'])
def test_status_native_zero_matches_only_the_local_account_menu(tmp_path, monkeypatch, capsys, target):
    origin = 'https://fleet.example.test'
    config = tmp_path / 'runner.yaml'
    config.write_text(json.dumps({'hub': origin, 'machine': 'local'}), encoding='utf-8')
    clients = {family: {'name': inventory.DISPLAY_NAMES[family], 'installed': False,
                       'login_state': 'unknown'} for family in inventory.FAMILIES}
    clients['agy']['native_default'] = {'state': 'unknown', 'discovered': True}
    monkeypatch.setattr(agf_status, '_client_statuses', lambda *a: clients)
    machine = 'other-machine' if target == 'other-machine' else 'local'
    hub = 'https://other.example.test' if target == 'other-hub' else origin
    value = {'fleet': {'state': 'signed_out', 'users': []}, 'client': {}, 'runtime': {},
             'machine': {'name': machine, 'reachable': None, 'state': 'unknown'},
             'provider_accounts': [], 'provider_accounts_state': 'available'}
    result = agf_status._decorate(value, hub, machine, config)
    assert result['agent_accounts']['agy']['native_default']['matches_target'] is (target == 'local')
    agf_status.display(result)
    output = capsys.readouterr().out
    assert ('[0] 本机原生默认账号' in output) is (target == 'local')
    assert '登录态未核验' in output
    assert 'matches_target' not in clients['agy']['native_default']  # Do not mutate inventory evidence.


def test_status_uses_the_same_agy_expiry_and_disabled_labels(monkeypatch, capsys):
    clients = {family: {'name': inventory.DISPLAY_NAMES[family], 'installed': False,
                       'login_state': 'unknown'} for family in inventory.FAMILIES}
    monkeypatch.setattr(agf_status, '_client_statuses', lambda *a: clients)
    rows = [{'name': 'expired', 'state': 'failed', 'enabled': True, 'error': 'login_expired'},
            {'name': 'disabled', 'state': 'ready', 'enabled': False},
            {'name': 'waiting', 'state': 'waiting', 'enabled': True}]
    value = {'fleet': {'state': 'signed_out', 'users': []}, 'client': {}, 'runtime': {},
             'machine': {'name': 'local', 'reachable': None, 'state': 'unknown'},
             'provider_accounts': rows, 'provider_accounts_state': 'available'}
    result = agf_status._decorate(value, 'https://fleet.example.test', 'local')
    agf_status.display(result)
    output = capsys.readouterr().out
    assert '登录已过期，请重新登录' in output and '已停用' in output and '等待授权' in output
    assert '已登录并通过验证' not in output
    assert 'agf agy' in output and 'agf agy cancel-login' in output


def test_status_unconfigured_still_returns_five_sections(native, tmp_path, monkeypatch):
    monkeypatch.setattr('tools.agf.DEFAULT_CONFIG_PATH', tmp_path / 'missing.yaml')
    value = agf_status.collect(SimpleNamespace(hub=None, machine=None, config=None, user=None))
    assert value['fleet']['state'] == 'unconfigured'
    assert value['agent_accounts']['codex']['login_state'] == 'authenticated'
    assert value['agf']['hub'] is None


def test_local_cli_status_default_still_omits_identity(native):
    row = provider.status('claude_code')
    assert row['auth_state'] == 'authenticated'
    assert 'account' not in row


def test_new_codex_key_configuration_is_not_claimed_as_authenticated(native, capsys):
    from tools import agf
    native['codex'] = 'configured'
    row = inventory._probe('codex')
    assert row['login_state'] == 'configured'
    assert row['account']['authMethod'] == 'api_key'
    assert agf.main(['codex', 'status', '--json']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['auth_state'] == 'configured'
    assert 'DO_NOT_PRINT' not in json.dumps(result) + json.dumps(row)


def test_registered_zcode_bundle_is_detected_when_path_has_no_shim(native, tmp_path, monkeypatch):
    script = tmp_path / 'ZCode with spaces/resources/glm/zcode.cjs'
    script.parent.mkdir(parents=True)
    script.write_text("import sys; assert sys.argv[1:]==['--version']; print('0.18.0')", encoding='utf-8')
    config = tmp_path / 'runner.yaml'
    config.write_text(json.dumps({'agents': {'zcode': {'interactive_command': ['node', str(script)]}}}), encoding='utf-8')
    original = provider.command_for
    def resolve(family, env):
        if family == 'zcode':
            raise provider.ProviderActionError('provider_executable_missing')
        return original(family, env)
    monkeypatch.setattr(provider, 'command_for', resolve)
    monkeypatch.setattr(provider.shutil, 'which', lambda value, **kw: sys.executable if value == 'node' else None)
    rows = inventory.collect(config)
    assert rows['zcode']['installed'] is True
    assert rows['zcode']['version'] == '0.18.0'
    assert rows['zcode']['launcher_source'] == 'registered_zcode_bundle'
    assert rows['zcode']['login_state'] == 'unsupported'


@pytest.mark.parametrize('recipe', [
    ['node', '/tmp/unknown.cjs'], ['sh', '/tmp/resources/glm/zcode.cjs'],
    ['node', 'relative/resources/glm/zcode.cjs'], ['node', '/tmp/resources/glm/zcode.cjs', '--print'],
])
def test_status_never_executes_unreviewed_runner_recipe(monkeypatch, recipe):
    monkeypatch.setattr(provider, 'run_bounded', lambda *a, **kw: pytest.fail('unreviewed command executed'))
    value = provider.info('zcode', zcode_command=recipe)
    assert value['installed'] is False


@pytest.mark.parametrize('executable', ['absolute', 'relative', 'windows', 'posix_backslash'])
def test_status_rejects_path_qualified_node_recipe(tmp_path, monkeypatch, executable):
    script = tmp_path / 'resources/glm/zcode.cjs'
    script.parent.mkdir(parents=True)
    script.write_text('DO_NOT_EXECUTE', encoding='utf-8')
    launcher = {'absolute': str(tmp_path / 'node'), 'relative': 'bin/node',
                'windows': r'C:\untrusted\node.exe', 'posix_backslash': r'bin\node'}[executable]
    monkeypatch.setattr(provider.shutil, 'which', lambda value, **kw: sys.executable)
    monkeypatch.setattr(provider, 'run_bounded', lambda *a, **kw: pytest.fail('path-qualified command executed'))
    value = provider.info('zcode', zcode_command=[launcher, str(script)])
    assert value['installed'] is False


def test_agy_public_account_error_is_allowlisted():
    row = {'account_id': 'pa_' + 'a' * 32, 'machine': 'local', 'name': 'old',
           'provider': 'agy', 'state': 'failed', 'enabled': True, 'error': 'login_expired',
           'updated_at': '2026-12-01T09:09:42Z', 'credential': 'DO_NOT_PRINT'}
    projected = agf_status._account(row, 'local')
    assert projected['error'] == 'login_expired'
    assert projected['updated_at'] == row['updated_at']
    row['error'] = 'DO_NOT_PRINT'
    assert 'error' not in agf_status._account(row, 'local')
    assert 'DO_NOT_PRINT' not in json.dumps(projected)
