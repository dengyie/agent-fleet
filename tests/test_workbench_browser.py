"""W1 Chrome acceptance against real gated Flask/account/SQLite sources.

Fault tests delay or throttle real read responses in Playwright. Both viewports
require a single visible shell heading. Fixtures create metadata only: no
provider request, native process, or Agent model is started.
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
PASSWORD = 'Workbench-browser-fixture-123!'
XSS_TITLE = '<img src=x onerror=window.__workbenchXss=1>'


@pytest.mark.parametrize('scenario', ['directory', 'authority', 'lifecycle', 'rate-limit'])
def test_workbench_real_browser(tmp_path, scenario):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE to use the installed Chrome runtime')
    app = create_app(FleetConfig.from_root(tmp_path / 'on', frontend_dir=ROOT / 'frontend',
        platform_enabled=True, workbench_enabled=True, workbench_migrations_enabled=True,
        session_repositories_enabled=True, session_encryption_raw=b'w' * 32,
        accounts={'enabled': True, 'origin': 'http://127.0.0.1', 'registration': 'open'}))
    app.config['ACCOUNT_COOKIE_SECURE'] = False
    accounts = app.extensions['accounts']
    accounts.bootstrap_admin('workbench-admin@example.test', PASSWORD)
    admin_token, admin = accounts.login('workbench-admin@example.test', PASSWORD)
    mail = []
    accounts.issue_code('workbench-user@example.test', 'register', 'open', lambda *args: mail.append(args))
    accounts.complete_code('workbench-user@example.test', 'register', mail[-1][2], PASSWORD, registration='open')
    user_token, user = accounts.login('workbench-user@example.test', PASSWORD)
    repository = app.extensions['fleet']['platform_repository']
    for index in range(55):
        repository.create_conversation(admin['id'], f'conv_workbench_{index:03}',
            title=f'Workbench platform {index:03}', workspace_id=None)
    repository.create_conversation(admin['id'], 'conv_workbench_xss', title=XSS_TITLE, workspace_id=None)
    for index in range(2):
        repository.create_conversation(user['id'], f'conv_workbench_user_{index}',
            title=f'User private platform {index}', workspace_id=None)
    sessions = app.extensions['fleet']['services']['sessions'].session_repo
    for index in range(55):
        sid = f'sess_workbench_{index:03}'
        sessions.upsert_session({'session_id': sid, 'machine_id': 'fixture-node',
            'managed': False, 'agent_family': 'codex', 'capture_quality': 'best_effort'})
        sessions.update_session_metadata(sid, 1, {'title': f'Workbench native {index:03}'})

    off = create_app(FleetConfig.from_root(tmp_path / 'off', frontend_dir=ROOT / 'frontend',
        platform_enabled=True, dev_operator='gate-off@example.test'))
    on_server = make_server('127.0.0.1', 0, app, threaded=True)
    off_server = make_server('127.0.0.1', 0, off, threaded=True)
    servers = (on_server, off_server)
    threads = [Thread(target=server.serve_forever, daemon=True) for server in servers]
    for thread in threads:
        thread.start()
    evidence = os.environ.get('FLEET_WORKBENCH_EVIDENCE', '/tmp/agent-fleet-workbench-evidence')
    settings = {'admin_token': admin_token, 'user_token': user_token,
        'admin_id': admin['id'], 'user_id': user['id'], 'user_display': user['name'] or user['email'], 'xss_title': XSS_TITLE,
        'platform_count': 56, 'native_count': 55,
        'off_origin': f'http://127.0.0.1:{off_server.server_port}', 'evidence': evidence}
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/workbench_browser.cjs'),
            f'http://127.0.0.1:{on_server.server_port}', scenario], cwd=ROOT,
            env={**os.environ, 'FLEET_WORKBENCH_FIXTURE': json.dumps(settings)},
            text=True, capture_output=True, timeout=110, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        # This acceptance never asks a source to submit or run work.
        with repository._connect() as conn:
            assert conn.execute('SELECT COUNT(*) FROM runs').fetchone()[0] == 0
        supervisor = app.extensions['fleet']['services'].get('supervisor')
        # Poll claims commands and is gated while signing is disabled. Inspect
        # an existing outbox directly instead of creating or consuming one.
        command_repository = getattr(supervisor, '_repository', None)
        if command_repository is not None:
            with command_repository._connect() as conn:
                assert conn.execute('SELECT COUNT(*) FROM supervisor_commands').fetchone()[0] == 0
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(5)
