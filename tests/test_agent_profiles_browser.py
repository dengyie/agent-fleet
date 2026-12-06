"""W2 acceptance uses real Chrome, account auth, profile/AGY/task SQLite.

Only metadata is created: no model provider request, runner claim, native CLI,
agent process or deployment is executed by this suite.
"""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from threading import Thread

import pytest
from werkzeug.serving import make_server

from hub.bootstrap import create_app
from hub.config import FleetConfig

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = 'Profile-browser-fixture-123!'
ACCOUNT_ID = 'pa_' + 'd' * 32
XSS = '<img src=x onerror=window.__profileXss=1>'


@pytest.mark.parametrize('scenario', ['editor', 'agy', 'recovery', 'identity', 'journal'])
def test_agent_profiles_real_browser(tmp_path, scenario):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for installed Chrome acceptance')
    app = create_app(FleetConfig.from_root(tmp_path / 'on', frontend_dir=ROOT / 'frontend',
        platform_enabled=True, workbench_profiles_enabled=True,
        workbench_profile_migrations_enabled=True, project_whitelist={'profile-node': ['agent-fleet']},
        supervisor_enabled=True, supervisor_signing_raw=b'p' * 32, session_encryption_raw=b'p' * 32,
        accounts={'enabled': True, 'origin': 'http://127.0.0.1', 'registration': 'open'}))
    app.config['ACCOUNT_COOKIE_SECURE'] = False
    accounts = app.extensions['accounts']
    accounts.bootstrap_admin('profile-admin@example.test', PASSWORD)
    admin_token, admin = accounts.login('profile-admin@example.test', PASSWORD)
    mail = []
    for email in ('profile-other@example.test', 'profile-user@example.test'):
        accounts.issue_code(email, 'register', 'open', lambda *args: mail.append(args))
        accounts.complete_code(email, 'register', mail[-1][2], PASSWORD, registration='open')
    other_token, other = accounts.login('profile-other@example.test', PASSWORD)
    user_token, user = accounts.login('profile-user@example.test', PASSWORD)
    with accounts.connect() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?", (other['id'],))
    services = app.extensions['fleet']['services']
    services['tasks'].observation_repo.read_current = lambda machine: {'reachable': True,
        'timestamp': datetime.now(timezone.utc).isoformat(), 'agents': {
            'codex': {'installed': True}, 'agy': {'installed': True, 'provider_accounts': {'schema_version': 1}}}}
    provider_repo = app.extensions['fleet']['repositories']['provider_accounts']
    with closing(provider_repo._connect()) as connection:
        connection.execute("INSERT INTO provider_accounts VALUES(?,?,?,?,?,7,'ready',1,NULL,NULL,0,'',?,?)",
            (ACCOUNT_ID, admin['id'], 'profile-node', 'Browser Google account', 'agy', 1796173323, 1796173323))
    service = services['workbench_profiles']
    registration = service.targets(admin['id'])['targets'][0]
    definition = {'display_name': XSS, 'registered_project_id': registration['registered_project_id'],
        'registered_project_revision': registration['registered_project_revision'], 'family': 'codex'}
    profile = service.create(admin['id'], {'client_token': 'seed-codex', 'profile': definition})['profile']
    agy = service.create(admin['id'], {'client_token': 'seed-agy', 'profile': {**definition,
        'display_name': 'AGY exact account', 'family': 'agy', 'provider_account_id': ACCOUNT_ID,
        'provider_account_revision': 7}})['profile']
    other_target = service.targets(other['id'])['targets'][0]
    service.create(other['id'], {'client_token': 'seed-other', 'profile': {**definition,
        'display_name': 'Other admin private profile', 'registered_project_id': other_target['registered_project_id'],
        'registered_project_revision': other_target['registered_project_revision']}})
    off = create_app(FleetConfig.from_root(tmp_path / 'off', frontend_dir=ROOT / 'frontend',
        dev_operator='off@example.test', platform_enabled=True))
    servers = (make_server('127.0.0.1', 0, app, threaded=True), make_server('127.0.0.1', 0, off, threaded=True))
    # Account mutation CSRF boundary compares the exact browser origin,
    # including the ephemeral fixture port.
    app.config['ACCOUNT_ORIGIN'] = f'http://127.0.0.1:{servers[0].server_port}'
    threads = [Thread(target=server.serve_forever, daemon=True) for server in servers]
    for thread in threads:
        thread.start()
    settings = {'admin_token': admin_token, 'other_token': other_token, 'user_token': user_token,
        'admin_id': admin['id'], 'other_id': other['id'], 'user_id': user['id'], 'profile': profile, 'agy': agy,
        'account_id': ACCOUNT_ID, 'xss': XSS, 'off_origin': f'http://127.0.0.1:{servers[1].server_port}',
        'evidence': os.environ.get('FLEET_PROFILE_EVIDENCE', '/tmp/agent-fleet-profile-browser-evidence')}
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/agent_profiles_browser.cjs'),
            f'http://127.0.0.1:{servers[0].server_port}', scenario], cwd=ROOT,
            env={**os.environ, 'FLEET_PROFILE_FIXTURE': json.dumps(settings)},
            text=True, capture_output=True, timeout=150, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        with sqlite3.connect(app.extensions['fleet']['config'].task_db) as connection:
            assert not connection.execute("SELECT 1 FROM tasks WHERE state!='queued'").fetchone()
            assert connection.execute('SELECT count(*) FROM tasks').fetchone()[0] == connection.execute('SELECT count(*) FROM task_profile_snapshots').fetchone()[0]
        platform = app.extensions['fleet']['platform_repository']
        with platform._connect() as connection:
            assert connection.execute('SELECT count(*) FROM runs').fetchone()[0] == 0
        supervisor_repo = services['supervisor']._repository
        with supervisor_repo._connect() as connection:
            assert connection.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 0
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(5)
