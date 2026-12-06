"""Installed Chrome, original shell/client, real account cookies and Hub stores.

Only terminal source evidence is seeded. No model, background dispatcher,
external push subscription or provider request is started by this acceptance.
"""
import json
import os
from pathlib import Path
import subprocess
from threading import Thread

import pytest
from werkzeug.serving import make_server

from hub.bootstrap import create_app
from hub.config import FleetConfig

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = 'Notification-shell-fixture-123!'


def _app(root, *, notifications):
    return create_app(FleetConfig.from_root(root, frontend_dir=ROOT / 'frontend',
        platform_enabled=True, workbench_enabled=True, workbench_migrations_enabled=True,
        workbench_inbox_enabled=True, workbench_inbox_migrations_enabled=True,
        workbench_notifications_enabled=notifications,
        workbench_notifications_migrations_enabled=notifications,
        workbench_notifications_allowed_origins=('https://push.example.test',) if notifications else (),
        session_encryption_raw=b'n' * 32,
        accounts={'enabled': True, 'origin': 'http://127.0.0.1', 'registration': 'open'}))


def _ordinary_accounts(app, prefix):
    accounts = app.extensions['accounts']
    accounts.bootstrap_admin(prefix + '-admin@example.test', PASSWORD)
    answer = []
    for suffix in ('a', 'b'):
        email, mail = prefix + '-' + suffix + '@example.test', []
        accounts.issue_code(email, 'register', 'open', lambda *args: mail.append(args))
        accounts.complete_code(email, 'register', mail[-1][2], PASSWORD, registration='open')
        token, user = accounts.login(email, PASSWORD)
        assert user['role'] == 'user'
        answer.append({'id': user['id'], 'token': token})
    return answer


@pytest.mark.parametrize('scenario', ['identity', 'resume'])
def test_notification_original_hub_shell_chrome(tmp_path, scenario):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for installed Chrome notification shell acceptance')
    app, off = _app(tmp_path / 'on', notifications=True), _app(tmp_path / 'off', notifications=False)
    users, off_users = _ordinary_accounts(app, 'notification'), _ordinary_accounts(off, 'notification-off')
    repository = app.extensions['fleet']['platform_repository']
    for entry, identities in ((app, users), (off, off_users)):
        source = entry.extensions['fleet']['platform_repository']
        for index, user in enumerate(identities):
            suffix = 'owner_' + str(index)
            source.create_conversation(user['id'], 'notification_shell_' + suffix,
                title='Notification acceptance ' + suffix, workspace_id=None)
            source.append_turn(user['id'], 'notification_shell_' + suffix,
                'notification_message_' + suffix, 'notification_run_' + suffix,
                text='Original source transcript ' + suffix, client_token='source_fixture_' + suffix,
                config_snapshot={}, now=1)
            source.set_run_state(user['id'], 'notification_run_' + suffix, 'succeeded', now=2,
                result_text='Original completed response ' + suffix)
    refs = []
    for entry, user in ((app, users[0]), (off, off_users[0])):
        client = entry.test_client()
        client.set_cookie('fleet_session', user['token'])
        refs.append(client.get('/api/workbench/sessions?kind=platform').json['items'][0]['ref']['id'])
    servers = [make_server('127.0.0.1', 0, entry, threaded=True) for entry in (app, off)]
    threads = [Thread(target=server.serve_forever, daemon=True) for server in servers]
    for entry, server, thread in zip((app, off), servers, threads, strict=True):
        entry.config['ACCOUNT_ORIGIN'] = f'http://127.0.0.1:{server.server_port}'
        thread.start()
    settings = {'users': users, 'off_user': off_users[0],
        'ref': refs[0], 'off_ref': refs[1],
        'off_origin': f'http://127.0.0.1:{servers[1].server_port}',
        'evidence': str(tmp_path / 'notification-workbench' / scenario)}
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/notification_workbench_integration.cjs'),
            f'http://127.0.0.1:{servers[0].server_port}', scenario], cwd=ROOT, env=os.environ,
            input=json.dumps(settings), text=True, capture_output=True, timeout=150, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        assert json.loads(result.stdout)['passed'] is True
        with repository._connect() as connection:
            assert connection.execute('SELECT COUNT(*) FROM runs').fetchone()[0] == 2
            assert connection.execute("SELECT COUNT(*) FROM runs WHERE state='succeeded'").fetchone()[0] == 2
            assert connection.execute('SELECT COUNT(*) FROM notification_devices').fetchone()[0] == 0
            assert connection.execute('SELECT COUNT(*) FROM notification_outbox').fetchone()[0] == 0
            expected = 2 if scenario == 'identity' else 0
            assert connection.execute('SELECT COUNT(*) FROM notification_operation_receipts').fetchone()[0] == expected
            assert connection.execute('SELECT COUNT(*) FROM notification_preferences WHERE owner_id=?',
                (users[1]['id'],)).fetchone()[0] == 0
        assert 'notification_worker' not in app.extensions['fleet']['services']
        assert 'notifications' not in off.extensions['fleet']['services']
        with off.extensions['fleet']['platform_repository']._connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='notification_devices'").fetchone()[0] == 0
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(5)
