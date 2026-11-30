"""AGF commands against real operator HTTP/SQLite; independent node receipts."""
from concurrent.futures import ThreadPoolExecutor
import getpass
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_provider_accounts_cli import live, PASSWORD, EMAIL, CODE  # noqa: F401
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
    return agf.main(['agy', action, '--hub', live[0], '--machine', 'fixture-mac',
                     '--operator', EMAIL, '--json', *extra])


def last_output(capsys):
    # OAuth URL/prompts precede the final JSON receipt.
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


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
    assert 'same-login' in output.err and CODE not in output.out + output.err
    assert invoke(live,monkeypatch,'login','--profile','second','--client-token','same-login') == 0
    assert last_output(capsys)['account']['state'] == 'ready'
    assert [w['payload']['operation'] for w in live[4]] == ['create','login','submit_login']


def test_concurrent_named_create_and_login_have_one_persistent_account(live, monkeypatch, capsys):
    monkeypatch.setattr(getpass, 'getpass', lambda prompt: PASSWORD if 'Fleet' in prompt else CODE)
    args = ['agy','login','--hub',live[0],'--machine','fixture-mac','--operator',EMAIL,
            '--profile','second','--client-token','parallel-login']
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: agf.main(args), range(2)))
    assert results == [0, 0]
    capsys.readouterr()
    assert [w['payload']['operation'] for w in live[4]] == ['create','login','submit_login']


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


def test_oversized_or_broken_routing_file_is_bounded(tmp_path):
    cfg = tmp_path/'runner.yaml'
    cfg.write_bytes(b'x'*65537)
    ns = agf.build_parser().parse_args(['agy','login','--config',str(cfg)])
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
    assert agf.main(['agy','login','--profile','second','--hub','http://evil.example',
                     '--machine','mac','--operator',EMAIL]) == 1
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
