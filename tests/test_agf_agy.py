"""AGF commands against real operator HTTP/SQLite; independent node receipts."""
import getpass
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from tests.test_agf_agy_identity import local_account  # noqa: F401
from tests.test_provider_accounts_cli import CODE, EMAIL, PASSWORD, live  # noqa: F401
from tools import agf, agf_agy
from tools import provider_accounts_cli as accounts


@pytest.fixture(autouse=True)
def fleet_login(request):
    if 'live' not in request.fixturenames:
        return
    from tools.agf_auth_store import AuthStore
    origin = request.getfixturevalue('live')[0]
    client = accounts.ProviderAccountClient(origin, persistent=True)
    client.request('/api/accounts/login', {'email': EMAIL, 'password': PASSWORD})
    with AuthStore(origin).locked() as cache:
        cache.write({'schema': 1, 'origin': origin, 'token': client.cookie.split('=', 1)[1]})


def invoke(live, monkeypatch, action, *extra):
    monkeypatch.setattr(getpass, 'getpass', lambda prompt: PASSWORD if 'Fleet' in prompt else CODE)
    return agf.main(['agy', action, *(['--acp'] if action == 'login' else []), '--hub', live[0], '--machine', 'fixture-mac',
                     '--operator', EMAIL, '--json', *extra])


def last_output(capsys):
    # OAuth URL/prompts precede the final JSON receipt.
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_single_login_receipt_does_not_claim_directory_total(capsys):
    agf_agy._emit({'ok': True, 'account': {'account_id': 'pa_' + 'a' * 32,
        'machine': 'mac', 'account_number': 3, 'state': 'ready', 'enabled': True}}, as_json=False)
    output = capsys.readouterr().out
    assert '[3]' in output
    assert '已添加' not in output


def test_named_second_login_preserves_first_and_website_state(live, monkeypatch, capsys, tmp_path):
    sentinel = tmp_path / '.gemini/antigravity/credentials.json'
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text('first-native-login-untouched')
    monkeypatch.setenv('HOME', str(tmp_path))
    assert invoke(live, monkeypatch, 'login', '--profile','first','--client-token','first-login') == 0
    first = last_output(capsys)['account']
    assert invoke(live, monkeypatch, 'login', '--profile','second','--client-token','second-login') == 0
    second = last_output(capsys)['account']
    assert first['account_id'] != second['account_id'] and second['state'] == 'ready'
    assert invoke(live, monkeypatch, 'status', '--profile','first') == 0
    assert last_output(capsys)['account'] == first
    assert sentinel.read_text() == 'first-native-login-untouched'
    assert not (tmp_path/'.config/agent-fleet/agy-profiles').exists()
    assert [w['payload']['operation'] for w in live[4]] == ['create','login','submit_login'] * 2
    assert invoke(live, monkeypatch, 'accounts') == 0
    assert len(last_output(capsys)['accounts']) == 2


def test_login_ready_without_token_is_read_only(live, monkeypatch, capsys):
    assert invoke(live, monkeypatch, 'login','--profile','second') == 0
    row = last_output(capsys)['account']
    count = len(live[4])
    assert invoke(live, monkeypatch, 'login','--profile','second') == 0
    assert last_output(capsys)['account'] == row
    assert len(live[4]) == count


def test_negative_login_index_reauthenticates_exact_existing_account(live, monkeypatch, capsys):
    ready_profiles(live, monkeypatch, capsys, 'first', 'second')
    assert invoke(live, monkeypatch, 'accounts') == 0
    directory = last_output(capsys)['accounts']
    selected, other = directory
    before = len(live[4])
    monkeypatch.setattr(getpass, 'getpass', lambda prompt: CODE)
    assert agf.main(['agy', 'login', '--acp', '-1', '--hub', live[0], '--machine', 'fixture-mac',
                     '--operator', EMAIL, '--json']) == 0
    result = last_output(capsys)['account']
    assert result['account_id'] == selected['account_id']
    assert result['state'] == 'ready'
    writes = [wire['payload'] for wire in live[4][before:]]
    assert [row['operation'] for row in writes] == ['login', 'submit_login']
    assert {row['account_id'] for row in writes} == {selected['account_id']}
    assert other['account_id'] not in {row['account_id'] for row in writes}


def test_negative_login_index_above_default_limit_does_not_create_or_login(live, monkeypatch, capsys):
    ready_profiles(live, monkeypatch, capsys, 'only')
    before = len(live[4])
    assert agf.main(['agy', 'login', '--acp', '-11', '--hub', live[0], '--machine', 'fixture-mac',
                     '--operator', EMAIL, '--json']) == 1
    assert last_output(capsys)['error'] == 'account_slots_full'
    assert len(live[4]) == before


def test_numbered_login_creates_sparse_tenth_slot_and_keeps_existing_numbers(live, monkeypatch, capsys):
    ready_profiles(live, monkeypatch, capsys, 'first', 'second')
    assert invoke(live, monkeypatch, 'accounts') == 0
    before = last_output(capsys)['accounts']
    assert invoke(live, monkeypatch, 'login', '-10') == 0
    created = last_output(capsys)['account']
    assert created['account_number'] == 10 and created['state'] == 'ready'
    assert invoke(live, monkeypatch, 'accounts') == 0
    after = last_output(capsys)['accounts']
    assert [(r['account_id'], r['account_number']) for r in after[:2]] == [
        (r['account_id'], i) for i, r in enumerate(before, 1)]
    assert len(after) == 3 and after[-1]['account_id'] == created['account_id']
    assert invoke(live, monkeypatch, 'login', '-10') == 0
    assert last_output(capsys)['account']['account_id'] == created['account_id']


def test_ten_slots_allow_tenth_login_but_reject_eleventh_creation(live, monkeypatch, capsys):
    for number in range(1, 11):
        assert invoke(live, monkeypatch, 'login', f'-{number}') == 0
        assert last_output(capsys)['account']['account_number'] == number
    before = len(live[4])
    for args in [('-11',), ('--profile', 'eleventh')]:
        assert invoke(live, monkeypatch, 'login', *args) == 1
        output = capsys.readouterr()
        assert json.loads(output.out)['error'] == 'account_slots_full'
        assert 'client_token=' not in output.err and '恢复结果' not in output.err
        assert len(live[4]) == before
    assert invoke(live, monkeypatch, 'login', '-10') == 0
    assert last_output(capsys)['account']['account_number'] == 10


def test_numbered_create_lost_response_reuses_reserved_token_and_tenth_slot(live, monkeypatch, capsys):
    ready_profiles(live, monkeypatch, capsys, 'first', 'second')
    original = accounts.ProviderAccountClient.request
    dropped = []
    def lose(self, path, body=None, **kwargs):
        result = original(self, path, body, **kwargs)
        if path.endswith('/provider-accounts') and body and not dropped:
            dropped.append(result['account']['account_id'])
            raise accounts.AccountCliError('transport_unknown')
        return result
    monkeypatch.setattr(accounts.ProviderAccountClient, 'request', lose)
    before = len(live[4])
    assert invoke(live, monkeypatch, 'login', '-10') == 1
    assert last_output(capsys)['error'] == 'transport_unknown'
    assert invoke(live, monkeypatch, 'accounts') == 0
    directory = last_output(capsys)['accounts']
    assert next(row for row in directory if row['account_id'] == dropped[0])['account_number'] is None
    assert invoke(live, monkeypatch, 'login', '-10') == 0
    result = last_output(capsys)['account']
    assert result['account_number'] == 10 and result['account_id'] == dropped[0]
    assert [wire['payload']['operation'] for wire in live[4][before:]] == ['create', 'login', 'submit_login']


def test_sparse_account_menu_uses_saved_slot_ten(live, monkeypatch, capsys):
    from tools.agf_auth import authenticated_client
    assert invoke(live, monkeypatch, 'login', '-10') == 0
    tenth = last_output(capsys)['account']
    client, user = authenticated_client(live[0])
    try:
        rows = agf_agy._directory(client, 'fixture-mac', user['id'])
        monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
        choices = iter(['2', '10'])
        monkeypatch.setattr('builtins.input', lambda: next(choices))
        chosen = agf_agy._pick_account(rows, 'fixture-mac')
        assert chosen['account_id'] == tenth['account_id']
        output = capsys.readouterr().err
        assert 'agf agy login -2' in output and output.index('[2]') < output.index('[10]')
    finally:
        client.close()


def test_negative_selection_enriches_only_selected_row(monkeypatch, capsys):
    rows = [
        {'account_id': 'pa_' + 'a' * 32, 'machine': 'fixture-mac', 'name': 'first',
         'state': 'ready', 'enabled': True},
        {'account_id': 'pa_' + 'b' * 32, 'machine': 'fixture-mac', 'name': 'second',
         'state': 'ready', 'enabled': True},
    ]
    calls = []
    monkeypatch.setattr(agf_agy, '_list', lambda *args: rows)

    def record(client, ns, machine, operator, selected):
        calls.append(selected)
        return selected

    monkeypatch.setattr(agf_agy, '_identities', record)
    ns = SimpleNamespace(account_number=-1)
    result = agf_agy._select(SimpleNamespace(origin='https://fleet.example.test'), ns, 'fixture-mac', 'operator')
    assert result == {**rows[0], 'account_number': 1}
    assert calls == [[result]]
    assert '已选择 [1]' in capsys.readouterr().err


def test_negative_selection_checks_range_before_identity_scan(monkeypatch):
    rows = [{'account_id': 'pa_' + 'a' * 32, 'machine': 'fixture-mac', 'name': 'only',
             'state': 'ready', 'enabled': True}]
    monkeypatch.setattr(agf_agy, '_list', lambda *args: rows)
    monkeypatch.setattr(agf_agy, '_identities',
                        lambda *args: pytest.fail('out-of-range selection scanned local identities'))
    with pytest.raises(accounts.AccountCliError, match='account_number_not_found'):
        agf_agy._select(SimpleNamespace(origin='https://fleet.example.test'), SimpleNamespace(account_number=-2),
                        'fixture-mac', 'operator')


@pytest.mark.parametrize('argv', [
    ['agy', 'login', '--acp', '-0'], ['agy', 'login', '--acp', '-01'], ['agy', 'login', '--acp', '-201'],
    ['agy', 'login', '--acp', '1'], ['agy', 'login', '--acp', '-1', '-2'],
    ['agy', 'login', '--acp', '-1', '--profile', 'second'],
    ['agy', 'login', '--acp', '-1', '--account', 'pa_' + 'a' * 32],
    ['agy', 'login', '--acp', '-1', '--client-token', 'original-login'],
    ['agy', 'login', '--acp', '-1', '--native-default'], ['agy', 'use', '-1'],
    ['agy', 'status', '-1'], ['codex', 'login', '-1'],
])
def test_negative_login_index_rejects_invalid_or_conflicting_selectors_before_io(monkeypatch, argv):
    monkeypatch.setattr(accounts.ProviderAccountClient, 'request', lambda *a, **kw: pytest.fail('invalid selector reached HTTP'))
    assert agf.main(argv) == 64


def test_negative_login_index_recovery_pins_original_id_after_directory_change(live, monkeypatch, capsys):
    import shlex
    ready_profiles(live, monkeypatch, capsys, 'first', '2')
    assert invoke(live, monkeypatch, 'accounts') == 0
    directory = last_output(capsys)['accounts']
    selected = directory[1]
    original = accounts.ProviderAccountClient.request
    dropped = []
    def lose(self, path, body=None, **kwargs):
        value = original(self, path, body, **kwargs)
        if body and body.get('operation') == 'login' and not dropped:
            dropped.append(value['operation']['command_id'])
            raise accounts.AccountCliError('transport_unknown')
        return value
    monkeypatch.setattr(accounts.ProviderAccountClient, 'request', lose)
    before = len(live[4])
    assert invoke(live, monkeypatch, 'login', '-2') == 1
    output = capsys.readouterr()
    assert json.loads(output.out)['error'] == 'transport_unknown'
    recovery = next(line.removeprefix('恢复登录请求：') for line in output.err.splitlines()
                    if line.startswith('恢复登录请求：'))
    argv = shlex.split(recovery)[1:]
    assert '--account' in argv and selected['account_id'] in argv and '-2' not in argv
    monkeypatch.setattr(agf_agy, '_list', lambda *a: list(reversed(directory)))
    assert agf.main([*argv, '--json']) == 0
    assert last_output(capsys)['account']['account_id'] == selected['account_id']
    writes = [wire['payload'] for wire in live[4][before:]]
    assert [row['operation'] for row in writes] == ['login', 'submit_login']
    assert {row['account_id'] for row in writes} == {selected['account_id']}


def test_negative_profile_name_and_task_text_keep_literal_meaning():
    ns = agf.build_parser().parse_args(['agy', 'login', '--acp', '--profile', '-1'])
    assert ns.profile == '-1' and ns.account_number is None
    ns = agf.build_parser().parse_args(['agy', 'use', '--native-default', '--', '-1'])
    assert ns.provider_args == ['-1'] and ns.account_number is None
    ns = agf.build_parser().parse_args([
        'agy', 'login', '--hub', 'https://fleet.example.test', '--json', '-2',
    ])
    assert ns.account_number == -2
    ns = agf.build_parser().parse_args([
        'agy', 'login', '-2', '--hub', 'https://fleet.example.test', '--json',
    ])
    assert ns.account_number == -2


def test_negative_login_index_retries_failed_account_without_creating_another(live, monkeypatch, capsys):
    live[5]['fail'] = True
    assert invoke(live, monkeypatch, 'login', '--profile', 'expired') == 1
    assert last_output(capsys)['error'] == 'provider_login_failed'
    assert invoke(live, monkeypatch, 'accounts') == 0
    failed = last_output(capsys)['accounts'][0]
    assert failed['state'] == 'failed'
    live[5]['fail'] = False
    before = len(live[4])
    assert invoke(live, monkeypatch, 'login', '-1') == 0
    assert last_output(capsys)['account']['account_id'] == failed['account_id']
    assert [wire['payload']['operation'] for wire in live[4][before:]] == ['login', 'submit_login']


def test_login_menu_selects_existing_account_without_new_oauth(live, monkeypatch, capsys):
    ready_profiles(live, monkeypatch, capsys, 'first', '2')
    assert invoke(live, monkeypatch, 'accounts') == 0
    directory = last_output(capsys)['accounts']
    before = len(live[4])
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: '2')
    assert invoke(live, monkeypatch, 'login') == 0
    output = capsys.readouterr()
    assert json.loads(output.out)['account']['account_id'] == directory[1]['account_id']
    assert '添加新的独立账号' in output.err and len(live[4]) == before


def test_login_menu_adds_selected_empty_slot_without_a_name_prompt(live, monkeypatch, capsys):
    ready_profiles(live, monkeypatch, capsys, 'first')
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    values = iter(['2'])
    monkeypatch.setattr('builtins.input', lambda: next(values))
    assert invoke(live, monkeypatch, 'login') == 0
    output = capsys.readouterr()
    assert json.loads(output.out)['account']['name'] == 'AGY 账号 2'
    assert json.loads(output.out)['account']['account_number'] == 2
    assert len(live[4]) == 6


def test_cancel_login_menu_sends_no_operations(live, monkeypatch, capsys):
    ready_profiles(live, monkeypatch, capsys, 'first')
    before = len(live[4])
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: 'q')
    assert invoke(live, monkeypatch, 'login') == 130
    output = capsys.readouterr()
    assert '未发起新操作' in output.err and len(live[4]) == before


@pytest.mark.parametrize('operation', ['create','login','submit_login'])
def test_named_login_lost_response_recovers_same_profile_and_flow(live, monkeypatch, capsys, operation):
    original = accounts.ProviderAccountClient.request
    dropped = []
    def lose(self, path, body=None, **kwargs):
        value = original(self, path, body, **kwargs)
        kind = body.get('operation','create') if body else None
        if '/provider-accounts' in path and body and kind == operation and not dropped:
            dropped.append(True)
            raise accounts.AccountCliError('transport_unknown')
        return value
    monkeypatch.setattr(accounts.ProviderAccountClient,'request',lose)
    assert invoke(live,monkeypatch,'login','--profile','second','--client-token','same-login') == 1
    output = capsys.readouterr()
    assert ('create_client_token=' if operation == 'create' else 'same-login') in output.err
    assert CODE not in output.out + output.err
    assert invoke(live,monkeypatch,'login','--profile','second','--client-token','same-login') == 0
    assert last_output(capsys)['account']['state'] == 'ready'
    assert [w['payload']['operation'] for w in live[4]] == ['create','login','submit_login']


def test_concurrent_named_create_and_login_have_one_persistent_account(live, monkeypatch, capsys):
    monkeypatch.setattr(getpass, 'getpass', lambda prompt: PASSWORD if 'Fleet' in prompt else CODE)
    args = ['agy','login','--acp','--hub',live[0],'--machine','fixture-mac','--operator',EMAIL,
            '--profile','second','--client-token','parallel-login']
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: agf.main(args), range(2)))
    assert results == [0, 0]
    capsys.readouterr()
    assert [w['payload']['operation'] for w in live[4]] == ['create','login','submit_login']


def test_named_creation_on_distinct_cli_installations_keeps_one_hub_account(live, tmp_path):
    from tools.agf_auth import authenticated_client
    from tools.agf_agy_slots import AccountSlots
    from threading import Barrier
    barrier = Barrier(2)
    def create(index):
        client, user = authenticated_client(live[0])
        store = AccountSlots(live[0], user['id'], 'fixture-mac', tmp_path / f'client-{index}')
        def fetch():
            rows = agf_agy._list(client, 'fixture-mac')
            barrier.wait(timeout=5)
            return rows
        try:
            return store.create(client, fetch, name='same-profile')['account_id']
        finally:
            client.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        identifiers = list(pool.map(create, (1, 2)))
    assert identifiers[0] == identifiers[1]
    assert [wire['payload']['operation'] for wire in live[4]] == ['create']


def test_duplicate_website_names_require_explicit_id(live, monkeypatch, capsys):
    from tests.test_provider_accounts_cli import invoke as old_invoke
    for token in ('duplicate-one','duplicate-two'):
        assert old_invoke(live,monkeypatch,['create','--machine','fixture-mac','--name','same'],token=token) == 0
    capsys.readouterr()
    assert invoke(live,monkeypatch,'login','--profile','same') == 1
    assert last_output(capsys)['error'] == 'profile_ambiguous_use_account_id'
    assert len(live[4]) == 2


def test_unknown_status_never_creates_account_or_triggers_login(live, monkeypatch, capsys):
    assert invoke(live,monkeypatch,'status','--profile','missing') == 1
    assert last_output(capsys)['error'] == 'profile_not_found_run_login'
    assert live[4] == []


def test_configuration_reads_only_metadata_not_credential_file(tmp_path, monkeypatch):
    cfg = tmp_path/'runner.yaml'
    cfg.write_text('hub: https://fleet.example.test\nmachine: mac\ncredential_file: /secret/never-read\n'
                   'projects:\n  project:\n    path: ' + str(tmp_path) + '\n',encoding='utf-8')
    monkeypatch.chdir(tmp_path)
    ns = agf.build_parser().parse_args(['agy','use','--config',str(cfg)])
    assert agf_agy._configuration(ns) == ('https://fleet.example.test','mac','project')


def test_configuration_prompts_for_registered_project_outside_project_directory(tmp_path, monkeypatch):
    cfg = tmp_path / 'runner.yaml'
    project_root = tmp_path / 'registered-project'
    project_root.mkdir()
    launch_dir = tmp_path / 'home'
    launch_dir.mkdir()
    cfg.write_text(
        'hub: https://fleet.example.test\n'
        'machine: mac\n'
        'projects:\n'
        '  registered: \n'
        f'    path: {project_root}\n',
        encoding='utf-8')
    monkeypatch.chdir(launch_dir)
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(agf_agy.sys.stdout, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: '1')
    ns = agf.build_parser().parse_args(['agy', 'chat', '-1', '--config', str(cfg)])
    assert agf_agy._configuration(ns) == ('https://fleet.example.test', 'mac', 'registered')


def test_oversized_or_broken_routing_file_is_bounded(tmp_path):
    cfg = tmp_path/'runner.yaml'
    cfg.write_bytes(b'x'*65537)
    ns = agf.build_parser().parse_args(['agy','login','--acp','--config',str(cfg)])
    with pytest.raises(accounts.AccountCliError,match='fleet_connection_required'):
        agf_agy._configuration(ns)


def test_agy_use_binds_ready_account_and_replays_task(live, monkeypatch, capsys):
    assert invoke(live,monkeypatch,'login','--profile','second') == 0
    row = last_output(capsys)['account']
    live[2]['tasks'].hosts._whitelist = {'fixture-mac':['fixture-project']}
    args = ['--profile','second','--project','fixture-project','--detach','--client-token','task-one',
            '--','literal ; $(echo danger) 中文']
    assert invoke(live,monkeypatch,'use',*args) == 0
    first = last_output(capsys)['task']
    assert first['provider_account_id'] == row['account_id'] and first['state'] == 'queued'
    assert invoke(live,monkeypatch,'use',*args) == 0
    assert last_output(capsys)['task'] == first


def test_event_display_uses_cursor_not_text_and_quotes_terminal_escape(capsys):
    rows = [{'cursor':str(i),'session_id':'sess_fixture','kind':'assistant_message',
             'payload':{'text':'same\x1b[2J'}} for i in (1,2)]
    class Client:
        def request(self,path,**kw):
            assert 'after_cursor=0' in path and kw['projection'] is True
            return {'events':rows,'next_cursor':'2','has_more':False}
    assert agf_agy._events(Client(),'sess_fixture',0,9999) == (2,False)
    out = capsys.readouterr().err
    assert len(out.splitlines()) == 2 and '\x1b' not in out and '\\u001b' in out


def test_events_reject_nonprogressing_cursor():
    class Client:
        def request(self,*args,**kw):
            return {'events':[{'session_id':'sess_fixture','cursor':'2'}],'next_cursor':'2'}
    with pytest.raises(accounts.AccountCliError,match='invalid_response'):
        agf_agy._events(Client(),'sess_fixture',2,9999)


def test_follow_stream_drains_cursor_pages_and_preserves_failure(monkeypatch, capsys):
    aid = 'pa_' + 'a'*32
    task = {'task_id':'t-123456789abc','machine':'mac','agent_type':'agy',
            'provider_account_id':aid,'state':'running','session_id':'sess_fixture'}
    calls = []
    class Client:
        def request(self,path,body=None,**kw):
            calls.append((path,body))
            if path == '/api/tasks':
                return {'ok':True,'task':dict(task)}
            if '/events?' in path:
                cursor = int(path.rsplit('=',1)[-1])
                if cursor < 2:
                    return {'events':[{'cursor':str(cursor+1),'session_id':'sess_fixture','kind':'assistant_message',
                                       'payload':{'text':'same'}}], 'next_cursor':str(cursor+1),'has_more':cursor == 0}
                return {'events':[],'next_cursor':str(cursor),'has_more':False}
            return {'ok':True,'task':{**task,'state':'failed'}}
    monkeypatch.setattr(agf_agy.time,'sleep',lambda _: None)
    ns = SimpleNamespace(provider_args=['task'],detach=False)
    assert agf_agy._use(Client(),ns,'mac','project',{'account_id':aid},'task-token') == 1
    out = capsys.readouterr()
    assert json.loads(out.out)['task']['state'] == 'failed'
    assert out.err.count('"text": "same"') == 2
    assert sum(path == '/api/tasks' for path,body in calls) == 1
    assert all(body is None for path,body in calls if path != '/api/tasks')


def test_cli_auth_revocation_and_sqlite_failures_are_redacted(live, monkeypatch, capsys):
    live[5]['revoke'] = True
    assert invoke(live,monkeypatch,'login','--profile','second') == 1
    output = capsys.readouterr()
    assert 'http_401' in output.out and CODE not in output.out + output.err
    assert not any(w['payload']['operation'] == 'login' for w in live[4])


def test_unsafe_origin_rejected_before_password(monkeypatch, capsys):
    monkeypatch.setattr(getpass,'getpass',lambda _: pytest.fail('password requested'))
    assert agf.main(['agy','login','--acp','--profile','second','--hub','http://evil.example',
                     '--machine','mac','--operator',EMAIL, '--json']) == 1
    assert last_output(capsys)['error'] == 'invalid_hub_origin'


def test_account_machine_mismatch_never_logs_in(live, monkeypatch, capsys):
    assert invoke(live,monkeypatch,'login','--profile','second') == 0
    aid = last_output(capsys)['account']['account_id']
    count = len(live[4])
    assert invoke(live,monkeypatch,'login','--account',aid,'--machine','different') == 1
    assert last_output(capsys)['error'] == 'account_machine_mismatch'
    assert len(live[4]) == count


def test_json_login_has_single_stdout_receipt(live, monkeypatch, capsys):
    assert invoke(live,monkeypatch,'login','--profile','second') == 0
    output = capsys.readouterr()
    assert json.loads(output.out)['account']['state'] == 'ready'
    assert CODE not in output.out + output.err and PASSWORD not in output.out + output.err
    assert 'https://accounts.google.com' in output.err


def test_lost_task_receipt_replays_same_task_without_new_dispatch(live,monkeypatch,capsys):
    assert invoke(live,monkeypatch,'login','--profile','second') == 0
    capsys.readouterr()
    live[2]['tasks'].hosts._whitelist = {'fixture-mac':['fixture-project']}
    original = accounts.ProviderAccountClient.request
    accepted = []
    def lose(self,path,body=None,**kw):
        result = original(self,path,body,**kw)
        if path == '/api/tasks' and body and not accepted:
            accepted.append(result['task']['task_id'])
            raise accounts.AccountCliError('transport_unknown')
        return result
    monkeypatch.setattr(accounts.ProviderAccountClient,'request',lose)
    args = ['--profile','second','--project','fixture-project','--detach','--client-token','lost-task','--','exact body']
    assert invoke(live,monkeypatch,'use',*args) == 1
    assert last_output(capsys)['error'] == 'transport_unknown'
    assert invoke(live,monkeypatch,'use',*args) == 0
    assert last_output(capsys)['task']['task_id'] == accepted[0]


def test_sqlite_unavailable_never_leaks_path_or_starts_login(live,monkeypatch,capsys):
    import sqlite3
    monkeypatch.setattr(live[2]['provider_accounts'].repository,'_connect',
        lambda: (_ for _ in ()).throw(sqlite3.OperationalError('/secret/PRIVATE_DATABASE')))
    assert invoke(live,monkeypatch,'login','--profile','second') == 1
    output = capsys.readouterr()
    assert 'http_503' in output.out and 'PRIVATE_DATABASE' not in output.out + output.err
    assert live[4] == []


def test_http_projection_accepts_four_bounded_unicode_events_without_relaxing_auth(capsys):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    rows = [{'cursor':str(i),'session_id':'sess_fixture','kind':'assistant_message',
             'payload':{'text':'中'*18000}} for i in range(1,5)]
    body = json.dumps({'events':rows,'next_cursor':'4','has_more':False}).encode()
    assert len(body) > 128*1024
    class Peer(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers()
            self.wfile.write(body)
        def log_message(self,*args): pass
    server = ThreadingHTTPServer(('127.0.0.1',0),Peer)
    thread = Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        client = accounts.ProviderAccountClient(f'http://127.0.0.1:{server.server_port}')
        assert agf_agy._events(client,'sess_fixture',0,agf_agy.time.monotonic()+10) == (4,False)
        assert len(capsys.readouterr().err.splitlines()) == 4
        with pytest.raises(accounts.AccountCliError,match='response_too_large'):
            client.request('/api/machines/mac/provider-accounts',projection=True)
    finally:
        server.shutdown();server.server_close();thread.join(timeout=3)


def test_multiple_accounts_commands_reuse_one_fleet_login(live, monkeypatch, capsys):
    monkeypatch.setattr(getpass, 'getpass', lambda _: pytest.fail('Fleet password requested'))
    args = ['agy','accounts','--hub',live[0],'--machine','fixture-mac']
    assert agf.main(args) == 0
    assert agf.main(args) == 0
    assert sum(path == '/api/accounts/login' for _,path,_ in live[3]) == 1
    assert not any(path == '/api/accounts/logout' for _,path,_ in live[3])


def ready_profiles(live, monkeypatch, capsys, *names):
    rows = []
    for name in names:
        assert invoke(live, monkeypatch, 'login', '--profile', name) == 0
        rows.append(last_output(capsys)['account'])
    return rows


def task_picker(live, monkeypatch, *extra):
    live[2]['tasks'].hosts._whitelist = {'fixture-mac': ['fixture-project']}
    return agf.main(['agy', 'use', '--hub', live[0], '--machine', 'fixture-mac',
                     '--project', 'fixture-project', '--detach', '--json', *extra,
                     '--', 'numbered selection'])


def test_human_account_directory_and_status_preserve_json_opt_in(live, monkeypatch, capsys):
    ready_profiles(live, monkeypatch, capsys, '工作账号', '2')
    before = len(live[3]), len(live[4])
    for action in ('accounts', 'status'):
        assert agf.main(['agy', action, '--hub', live[0], '--machine', 'fixture-mac']) == 0
        output = capsys.readouterr().out
        assert 'AGY 账号（fixture-mac）' in output
        assert '[1]' in output and '[2]' in output
        assert '工作账号' in output and '2' in output and '原生 Google 身份未确认' in output
        assert 'agf agy' in output and '--json' in output
        assert '独立原生目录' in output and '旧 ACP 登录状态与原生登录分开' in output
        assert 'account_id' not in output and '{' not in output
    assert invoke(live, monkeypatch, 'accounts') == 0
    assert len(last_output(capsys)['accounts']) == 2
    assert len(live[4]) == before[1]
    assert all(method == 'GET' for method, _, _ in live[3][before[0]:])


def test_actual_email_survives_http_directory_json_and_task_menu(live, local_account, monkeypatch, capsys):
    import hashlib

    from tools.agf_auth import authenticated_client

    ready_profiles(live, monkeypatch, capsys, 'first', '2')
    client, user = authenticated_client(live[0])
    try:
        selected = next(row for row in agf_agy._list(client, 'fixture-mac') if row['name'] == '2')
    finally:
        client.close()
    _, kwargs, directory, _ = local_account
    target = directory.with_name(hashlib.sha256(selected['account_id'].encode()).hexdigest())
    directory.rename(target)
    for name in ('state.json', 'operation.json'):
        path = target / name
        value = json.loads(path.read_text(encoding='utf-8'))
        value.update(account_id=selected['account_id'], revision=selected['revision'],
                     owner_digest=hashlib.sha256(user['id'].encode()).hexdigest())
        if name == 'state.json':
            value['last_revision'] = selected['revision']
        else:
            value['login_command_id'] = selected['login_command_id']
        path.write_text(json.dumps(value), encoding='utf-8')
    config = kwargs['config_path']
    config.write_text(f'hub: {live[0]}\nmachine: fixture-mac\nsupervisor:\n  enabled: true\n'
                      f'  manifest_dir: {target.parent.parent}\n', encoding='utf-8')
    before = len(live[3])
    assert invoke(live, monkeypatch, 'accounts', '--config', str(config)) == 0
    rows = last_output(capsys)['accounts']
    row = next(row for row in rows if row['name'] == '2')
    assert row['google_identity']['email'] == 'actual@example.test'
    assert 'google_identity' not in next(row for row in rows if row['name'] == 'first')
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: 'q')
    assert task_picker(live, monkeypatch, '--config', str(config)) == 130
    output = capsys.readouterr()
    assert 'actual@example.test（上次 Google 认证）' in output.err and '名称：2' in output.err
    assert all(method == 'GET' for method, _, _ in live[3][before:])


def test_human_account_status_is_readable(live, monkeypatch, capsys):
    row, = ready_profiles(live, monkeypatch, capsys, '工作账号')
    assert agf.main(['agy', 'status', '--hub', live[0], '--machine', 'fixture-mac',
                     '--profile', '工作账号']) == 0
    output = capsys.readouterr().out
    assert '工作账号' in output and '已登录' in output and row['account_id'] in output
    assert '{' not in output


def test_picker_number_binds_exact_id_even_with_numeric_profile_name(live, monkeypatch, capsys):
    ready_profiles(live, monkeypatch, capsys, '2', '工作账号')
    assert invoke(live, monkeypatch, 'accounts') == 0
    directory = last_output(capsys)['accounts']
    # Choose the row whose position differs from the numeric profile name.
    selected = next(row for row in directory if row['name'] != '2')
    index = directory.index(selected) + 1
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: str(index))
    assert task_picker(live, monkeypatch) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)['task']['provider_account_id'] == selected['account_id']
    assert '[1]' in output.err and '[2]' in output.err and '请选择账号编号' in output.err
    assert 'account_id' not in output.err
    assert task_picker(live, monkeypatch, '--profile', '2') == 0
    assert last_output(capsys)['task']['provider_account_id'] != selected['account_id']


def test_picker_retries_invalid_number_and_unready_account_before_one_task(live, monkeypatch, capsys):
    ready_profiles(live, monkeypatch, capsys, '可用账号')
    # Creating a profile leaves it signed out until an explicit login.
    client = accounts.ProviderAccountClient(live[0], persistent=True)
    client.request('/api/accounts/login', {'email': EMAIL, 'password': PASSWORD})
    client.request('/api/machines/fixture-mac/provider-accounts',
                   {'name': '未登录账号', 'client_token': 'picker-signed-out'})
    assert invoke(live, monkeypatch, 'accounts') == 0
    directory = last_output(capsys)['accounts']
    unavailable = next(row for row in directory if row['name'] == '未登录账号')
    available = next(row for row in directory if row['name'] == '可用账号')
    choices = iter(['0', '999', 'bad', str(directory.index(unavailable) + 1),
                    str(directory.index(available) + 1)])
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: next(choices))
    before = len(live[3])
    assert task_picker(live, monkeypatch) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)['task']['provider_account_id'] == available['account_id']
    assert '请输入列表中的编号' in output.err and '请先登录' in output.err
    assert sum(method == 'POST' and path == '/api/tasks' for method, path, _ in live[3][before:]) == 1


@pytest.mark.parametrize('choice', ['q', 'Q', ''])
def test_picker_cancellation_never_writes(live, monkeypatch, capsys, choice):
    ready_profiles(live, monkeypatch, capsys, 'first', 'second')
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: choice)
    before = len(live[3])
    assert task_picker(live, monkeypatch) == 130
    output = capsys.readouterr()
    assert '已取消账号选择' in output.err
    assert all(method == 'GET' for method, _, _ in live[3][before:])


def test_empty_directory_is_helpful_and_never_prompts_or_creates(live, monkeypatch, capsys):
    monkeypatch.setattr('builtins.input', lambda: pytest.fail('empty directory prompted'))
    assert agf.main(['agy', 'accounts', '--hub', live[0], '--machine', 'fixture-mac']) == 0
    assert '尚未添加' in capsys.readouterr().out
    before = len(live[3])
    assert task_picker(live, monkeypatch) == 1
    output = capsys.readouterr()
    assert json.loads(output.out)['error'] == 'profile_not_found_run_login'
    assert 'agf agy login' in output.err
    assert all(method == 'GET' for method, _, _ in live[3][before:])


def test_noninteractive_multiple_accounts_require_explicit_selector(live, monkeypatch, capsys):
    ready_profiles(live, monkeypatch, capsys, 'first', 'second')
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: False)
    assert task_picker(live, monkeypatch) == 1
    output = capsys.readouterr()
    assert json.loads(output.out)['error'] == 'interactive_input_required'
    assert '--profile' in output.err and '--account' in output.err


def test_picker_disambiguates_duplicate_names_by_number(live, monkeypatch, capsys):
    from tests.test_provider_accounts_cli import invoke as old_invoke
    rows = []
    for token in ('menu-one', 'menu-two'):
        assert old_invoke(live, monkeypatch, ['create', '--machine', 'fixture-mac', '--name', 'same'], token=token) == 0
        row = json.loads(capsys.readouterr().out)['account']
        assert invoke(live, monkeypatch, 'login', '--account', row['account_id']) == 0
        rows.append(last_output(capsys)['account'])
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: '1')
    assert invoke(live, monkeypatch, 'accounts') == 0
    first_id = last_output(capsys)['accounts'][0]['account_id']
    assert task_picker(live, monkeypatch) == 0
    assert last_output(capsys)['task']['provider_account_id'] == first_id


def test_account_labels_cannot_inject_terminal_controls(capsys):
    row = {'name': '危险\x1b[2J\n\u202e\u2028\u2029账号', 'state': 'failed', 'enabled': True,
           'error': 'login_expired', 'account_id': 'pa_' + 'a' * 32}
    agf_agy._print_accounts([row], 'mac', stream=agf_agy.sys.stdout)
    output = capsys.readouterr().out
    assert all(c not in output for c in ('\x1b', '\u202e', '\u2028', '\u2029'))
    assert '登录已过期' in output


@pytest.mark.parametrize('interruption', [KeyboardInterrupt, EOFError])
def test_picker_terminal_interruption_cancels_before_selection(monkeypatch, capsys, interruption):
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    def interrupted():
        raise interruption()
    monkeypatch.setattr('builtins.input', interrupted)
    rows = [{'name': 'one', 'state': 'ready', 'enabled': True}]
    with pytest.raises(agf_agy._SelectionCancelled):
        agf_agy._pick_account(rows, 'mac')
    assert '请选择账号编号' in capsys.readouterr().err


def test_picker_all_unready_never_prompts(monkeypatch, capsys):
    monkeypatch.setattr('builtins.input', lambda: pytest.fail('unready directory prompted'))
    rows = [{'name': 'disabled', 'state': 'ready', 'enabled': False},
            {'name': 'expired', 'state': 'failed', 'enabled': True, 'error': 'login_expired'}]
    with pytest.raises(accounts.AccountCliError, match='provider_account_not_ready'):
        agf_agy._pick_account(rows, 'mac')
    output = capsys.readouterr().err
    assert '已停用' in output and '登录已过期' in output and 'agf agy login' in output


@pytest.mark.parametrize('interruption', [KeyboardInterrupt, EOFError])
def test_cancel_task_input_before_any_dispatch(monkeypatch, capsys, interruption):
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    def interrupted():
        raise interruption()
    monkeypatch.setattr('builtins.input', interrupted)
    class Client:
        def request(self, *args, **kwargs):
            pytest.fail('cancelled task input reached HTTP')
    ns = SimpleNamespace(provider_args=[], json=True)
    assert agf_agy._use(Client(), ns, 'mac', 'project', {}, 'unused') == 130
    output = capsys.readouterr()
    assert json.loads(output.out)['error'] == 'task_input_cancelled'
    assert '未提交任务' in output.err


def test_explicit_unready_account_does_not_prompt_or_submit_task(live, monkeypatch, capsys):
    from tests.test_provider_accounts_cli import invoke as old_invoke
    assert old_invoke(live, monkeypatch, ['create', '--machine', 'fixture-mac', '--name', 'signed-out'],
                      token='signed-out-create') == 0
    capsys.readouterr()
    monkeypatch.setattr('builtins.input', lambda: pytest.fail('unready account prompted'))
    before = len(live[3])
    assert task_picker(live, monkeypatch, '--profile', 'signed-out') == 1
    output = capsys.readouterr()
    assert json.loads(output.out)['error'] == 'provider_account_not_ready'
    assert all(method == 'GET' for method, _, _ in live[3][before:])


def native_default_config(live, tmp_path, monkeypatch):
    config = tmp_path / 'runner.yaml'
    config.write_text(json.dumps({'hub': live[0], 'machine': 'fixture-mac'}), encoding='utf-8')
    home = tmp_path / '.gemini'
    (home / 'antigravity-cli').mkdir(parents=True)
    monkeypatch.setenv('GEMINI_HOME', str(home))
    return config


def test_native_default_directory_is_visible_separate_from_hub_profiles(live, tmp_path, monkeypatch, capsys):
    ready_profiles(live, monkeypatch, capsys, 'work')
    config = native_default_config(live, tmp_path, monkeypatch)
    marker = tmp_path / '.gemini/antigravity-cli/credentials.json'
    marker.write_text('DO_NOT_OPEN_OR_IMPORT', encoding='utf-8')
    before = len(live[3]), len(live[4]), marker.read_bytes()
    assert invoke(live, monkeypatch, 'accounts', '--config', str(config)) == 0
    data = last_output(capsys)
    assert len(data['accounts']) == 1 and data['accounts'][0]['name'] == 'work'
    assert data['native_default']['discovered'] is True
    assert data['native_default']['state'] == 'unknown'
    assert 'email' not in data['native_default'] and 'account_id' not in data['native_default']
    assert agf.main(['agy', 'accounts', '--hub', live[0], '--machine', 'fixture-mac',
                     '--config', str(config)]) == 0
    out = capsys.readouterr().out
    assert '[0] 本机原生默认账号' in out and '当前默认登录' in out
    assert 'Fleet 独立账号' in out and '[1]' in out
    assert 'DO_NOT_OPEN_OR_IMPORT' not in out + json.dumps(data)
    assert marker.read_bytes() == before[2] and len(live[4]) == before[1]
    assert all(method == 'GET' for method, _, _ in live[3][before[0]:])


@pytest.mark.parametrize('mismatch', ['hub', 'machine'])
def test_native_default_discovery_never_labels_another_target(live, tmp_path, monkeypatch, capsys, mismatch):
    config = native_default_config(live, tmp_path, monkeypatch)
    value = json.loads(config.read_text())
    value[mismatch] = 'https://elsewhere.example.test' if mismatch == 'hub' else 'other-node'
    config.write_text(json.dumps(value), encoding='utf-8')
    assert invoke(live, monkeypatch, 'accounts', '--config', str(config)) == 0
    assert 'native_default' not in last_output(capsys)
    assert agf.main(['agy', 'accounts', '--hub', live[0], '--machine', 'fixture-mac',
                     '--config', str(config)]) == 0
    assert '[0]' not in capsys.readouterr().out


def test_native_default_displays_email_from_native_success_log(live, tmp_path, monkeypatch, capsys):
    config = native_default_config(live, tmp_path, monkeypatch)
    log = tmp_path / '.gemini/antigravity-cli/cli.log'
    log.write_text('I1127 18:27:22.084609 322 server_oauth.go:226] '
                   'OAuth: authenticated successfully as native@example.test\n', encoding='utf-8')
    assert invoke(live, monkeypatch, 'accounts', '--config', str(config)) == 0
    value = last_output(capsys)
    assert value['native_default']['google_identity']['email'] == 'native@example.test'
    assert value['native_default']['state'] == 'unknown'
    assert agf.main(['agy', 'accounts', '--hub', live[0], '--machine', 'fixture-mac',
                     '--config', str(config)]) == 0
    output = capsys.readouterr().out
    assert '[0] 本机原生默认账号' in output and 'native@example.test（上次 Google 认证）' in output
    assert '登录态未核验' in output


@pytest.mark.parametrize('managed', [False, True])
def test_picker_native_zero_submits_default_without_creating_profile(live, tmp_path, monkeypatch, capsys, managed):
    if managed:
        ready_profiles(live, monkeypatch, capsys, 'only-profile')
    config = native_default_config(live, tmp_path, monkeypatch)
    before = len(live[3]), len(live[4])
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: '0')
    assert task_picker(live, monkeypatch, '--config', str(config)) == 0
    output = capsys.readouterr()
    assert '[0] 本机原生默认账号' in output.err
    assert 'provider_account_id' not in json.loads(output.out)['task']
    posts = [body for method, path, body in live[3][before[0]:] if method == 'POST' and path == '/api/tasks']
    assert len(posts) == 1 and 'provider_account_id' not in posts[0]
    assert len(live[4]) == before[1]


def test_native_default_explicit_flag_and_lost_receipt_recover_same_task(live, monkeypatch, capsys):
    original = accounts.ProviderAccountClient.request
    accepted = []
    def lose(self, path, body=None, **kwargs):
        value = original(self, path, body, **kwargs)
        if path == '/api/tasks' and body and not accepted:
            accepted.append(value['task']['task_id'])
            raise accounts.AccountCliError('transport_unknown')
        return value
    monkeypatch.setattr(accounts.ProviderAccountClient, 'request', lose)
    monkeypatch.setattr('builtins.input', lambda: pytest.fail('explicit default prompted'))
    args = ('--native-default', '--client-token', 'native-recovery')
    assert task_picker(live, monkeypatch, *args) == 1
    assert last_output(capsys)['error'] == 'transport_unknown'
    assert task_picker(live, monkeypatch, *args) == 0
    task = last_output(capsys)['task']
    assert task['task_id'] == accepted[0] and 'provider_account_id' not in task
    assert live[4] == []


@pytest.mark.parametrize('choice', ['q', ''])
def test_native_only_picker_cancellation_does_not_write(live, tmp_path, monkeypatch, capsys, choice):
    config = native_default_config(live, tmp_path, monkeypatch)
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: choice)
    before = len(live[3])
    assert task_picker(live, monkeypatch, '--config', str(config)) == 130
    assert '[0] 本机原生默认账号' in capsys.readouterr().err
    assert all(method == 'GET' for method, _, _ in live[3][before:])


@pytest.mark.parametrize('argv', [
    ['agy', '--native-default', '--profile', 'work'],
    ['agy', '--native-default', '--account', 'pa_' + 'a' * 32],
    ['agy', 'login', '--acp', '--native-default'], ['agy', 'accounts', '--native-default'],
    ['codex', '--native-default'], ['claude', 'status', '--native-default'],
    ['agy', 'info', '--native-default'],
])
def test_native_default_selector_rejects_conflicts_before_io(monkeypatch, argv):
    monkeypatch.setattr(accounts.ProviderAccountClient, 'request', lambda *a, **kw: pytest.fail('invalid selector reached HTTP'))
    assert agf.main(argv) in {1, 64}


def test_native_default_task_receipt_rejects_profile_substitution():
    value = {'task': {'task_id': 't-' + 'a' * 12, 'machine': 'mac', 'agent_type': 'agy',
                      'provider_account_id': 'pa_' + 'b' * 32}}
    with pytest.raises(accounts.AccountCliError, match='invalid_response'):
        agf_agy._check_task(value, 'mac', None)


def pending_profiles(live, monkeypatch, capsys, *names):
    """Leave fixture logins waiting; never call a vendor or real OAuth."""
    ready_profiles(live, monkeypatch, capsys, *names)
    def interrupt(_):
        raise KeyboardInterrupt
    monkeypatch.setattr(getpass, 'getpass', interrupt)
    for index, name in enumerate(names):
        assert agf.main(['agy', 'login', '--acp', '--hub', live[0], '--machine', 'fixture-mac',
                         '--profile', name, '--client-token', f'pending-{index}', '--json']) == 130
        output = capsys.readouterr()
        assert '本地等待已中断' in output.err
        assert 'agf agy cancel-login' in output.err
    assert invoke(live, monkeypatch, 'accounts') == 0
    return last_output(capsys)['accounts']


def test_pending_login_directory_explains_menu_cancellation(live, monkeypatch, capsys):
    pending_profiles(live, monkeypatch, capsys, 'first')
    assert agf.main(['agy', 'accounts', '--hub', live[0], '--machine', 'fixture-mac']) == 0
    assert 'agf agy cancel-login' in capsys.readouterr().out


def test_cancel_login_menu_binds_exact_pending_account_and_flow(live, monkeypatch, capsys):
    pending = pending_profiles(live, monkeypatch, capsys, 'first', '2')
    ready_profiles(live, monkeypatch, capsys, 'not-a-pending-login')
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: '2')
    original = accounts.ProviderAccountClient.request
    writes = []
    def record(self, path, body=None, **kwargs):
        if body is not None:
            writes.append((path, dict(body)))
        return original(self, path, body, **kwargs)
    monkeypatch.setattr(accounts.ProviderAccountClient, 'request', record)
    before = len(live[3]), len(live[4])
    assert invoke(live, monkeypatch, 'cancel-login') == 0
    output = capsys.readouterr()
    assert '取消 AGY 登录' in output.err and '[1]' in output.err and '[2]' in output.err
    assert 'not-a-pending-login' not in output.err and '[0]' not in output.err
    assert '恢复取消请求：agf agy cancel-login' in output.err
    receipt = json.loads(output.out)
    assert receipt['operation']['operation'] == 'cancel_login'
    assert receipt['operation']['account_id'] == pending[1]['account_id']
    assert len(writes) == 1 and len(live[4]) == before[1] + 1
    assert writes[0][0] == '/api/provider-accounts/' + pending[1]['account_id'] + '/operations'
    assert writes[0][1]['login_command_id'] == pending[1]['login_command_id']


@pytest.mark.parametrize('choice', ['q', '', KeyboardInterrupt, EOFError])
def test_cancel_login_menu_exit_never_mutates(live, monkeypatch, capsys, choice):
    pending_profiles(live, monkeypatch, capsys, 'first')
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    def choose():
        if isinstance(choice, str):
            return choice
        raise choice()
    monkeypatch.setattr('builtins.input', choose)
    before = len(live[3]), len(live[4])
    assert invoke(live, monkeypatch, 'cancel-login') == 130
    output = capsys.readouterr()
    assert json.loads(output.out)['error'] == 'account_selection_cancelled'
    assert '未发起新操作' in output.err
    assert len(live[4]) == before[1]
    assert all(method == 'GET' for method, _, _ in live[3][before[0]:])


@pytest.mark.parametrize('profiles', [(), ('ready',)])
def test_cancel_login_without_active_flows_is_read_only_noop(live, monkeypatch, capsys, profiles):
    ready_profiles(live, monkeypatch, capsys, *profiles)
    monkeypatch.setattr('builtins.input', lambda: pytest.fail('empty cancellation prompted'))
    before = len(live[3]), len(live[4])
    assert invoke(live, monkeypatch, 'cancel-login') == 0
    assert last_output(capsys) == {'ok': True, 'cancelled': False, 'reason': 'no_active_login'}
    assert agf.main(['agy', 'cancel-login', '--hub', live[0], '--machine', 'fixture-mac']) == 0
    output = capsys.readouterr()
    assert '没有正在进行的 Fleet 独立账号登录' in output.out
    assert 'agf agy login' in output.out and '{' not in output.out
    assert len(live[4]) == before[1]
    assert all(method == 'GET' for method, _, _ in live[3][before[0]:])


def test_cancel_login_noninteractive_requires_explicit_original_flow(live, monkeypatch, capsys):
    pending_profiles(live, monkeypatch, capsys, 'first')
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr('builtins.input', lambda: pytest.fail('noninteractive cancellation prompted'))
    before = len(live[3]), len(live[4])
    assert invoke(live, monkeypatch, 'cancel-login', '--profile', 'first') == 1
    output = capsys.readouterr()
    assert json.loads(output.out)['error'] == 'login_command_id_required'
    assert '--login-command-id' in output.err and '--account' in output.err
    assert len(live[4]) == before[1]
    assert all(method == 'GET' for method, _, _ in live[3][before[0]:])


def test_cancel_login_recovery_token_never_infers_a_different_flow(monkeypatch, capsys):
    monkeypatch.setattr(accounts.ProviderAccountClient, 'request', lambda *a, **kw: pytest.fail('invalid recovery reached HTTP'))
    assert agf.main(['agy', 'cancel-login', '--profile', 'work', '--client-token', 'retry', '--json']) == 1
    assert json.loads(capsys.readouterr().out)['error'] == 'login_command_id_required'


@pytest.mark.parametrize('changed', ['replaced', 'ready'])
def test_cancel_login_menu_revalidates_selected_flow_before_write(live, monkeypatch, capsys, changed):
    pending = pending_profiles(live, monkeypatch, capsys, 'first')[0]
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: '1')
    original = accounts.ProviderAccountClient.request
    def change(self, path, body=None, **kwargs):
        result = original(self, path, body, **kwargs)
        if path == '/api/provider-accounts/' + pending['account_id'] and body is None:
            row = dict(result['account'])
            row.update({'login_command_id': 'cmd_' + 'f' * 32} if changed == 'replaced' else {'state': 'ready'})
            return {**result, 'account': row}
        return result
    monkeypatch.setattr(accounts.ProviderAccountClient, 'request', change)
    before = len(live[3]), len(live[4])
    assert invoke(live, monkeypatch, 'cancel-login') == 1
    assert last_output(capsys)['error'] == 'provider_login_changed'
    assert len(live[4]) == before[1]
    assert all(method == 'GET' for method, _, _ in live[3][before[0]:])


def test_cancel_login_lost_menu_receipt_replays_exact_printed_command(live, monkeypatch, capsys):
    import shlex
    pending = pending_profiles(live, monkeypatch, capsys, 'first')[0]
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda: '1')
    original = accounts.ProviderAccountClient.request
    dropped = []
    def lose(self, path, body=None, **kwargs):
        result = original(self, path, body, **kwargs)
        if body and body.get('operation') == 'cancel_login' and not dropped:
            dropped.append(result['operation']['command_id'])
            raise accounts.AccountCliError('transport_unknown')
        return result
    monkeypatch.setattr(accounts.ProviderAccountClient, 'request', lose)
    before = len(live[4])
    assert invoke(live, monkeypatch, 'cancel-login') == 1
    output = capsys.readouterr()
    assert json.loads(output.out)['error'] == 'transport_unknown'
    command = next(line.removeprefix('恢复取消请求：') for line in output.err.splitlines()
                   if line.startswith('恢复取消请求：'))
    argv = shlex.split(command)[1:]
    assert pending['account_id'] in argv and pending['login_command_id'] in argv
    monkeypatch.setattr(agf_agy.sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr('builtins.input', lambda: pytest.fail('explicit recovery prompted'))
    assert agf.main([*argv, '--json']) == 0
    assert json.loads(capsys.readouterr().out)['operation']['command_id'] == dropped[0]
    assert len(live[4]) == before + 1


@pytest.mark.parametrize('flow', [None, 'cmd_invalid', 'cmd_' + 'a' * 32 + '\x1b[2J'])
def test_cancel_login_menu_ignores_missing_or_invalid_flow(monkeypatch, capsys, flow):
    from tools import agf_auth
    class Client:
        origin = 'https://fleet.example.test'
        def request(self, path, body=None, **kwargs):
            assert body is None
            return {'accounts': [{'account_id': 'pa_' + 'a' * 32, 'machine': 'mac',
                'name': 'incomplete', 'state': 'waiting', 'enabled': True, 'login_command_id': flow}]}
        def close(self):
            pass
    monkeypatch.setattr(agf_auth, 'authenticated_client', lambda *a, **kw: (Client(), {'id': 'owner', 'role': 'admin'}))
    monkeypatch.setattr('builtins.input', lambda: pytest.fail('invalid flow prompted'))
    assert agf.main(['agy', 'cancel-login', '--hub', Client.origin, '--machine', 'mac', '--json']) == 0
    assert last_output(capsys)['reason'] == 'no_active_login'
