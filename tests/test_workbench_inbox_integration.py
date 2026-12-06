"""Real shell inbox integration, independent gates and GET-only restoration.

The fixture records source-owned failed Runs after the explicit migrations.
It starts no model, worker, provider request or native process. Browser actions
use the ordinary account cookie, production route cache and production client.
"""
import json
import os
import subprocess
from pathlib import Path
from threading import Thread

import pytest
from werkzeug.serving import make_server

from hub.bootstrap import create_app
from hub.config import FleetConfig

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = 'Inbox-shell-fixture-123!'


def _app(root, *, inbox):
    app = create_app(FleetConfig.from_root(root, frontend_dir=ROOT / 'frontend',
        platform_enabled=True, workbench_enabled=True, workbench_migrations_enabled=True,
        workbench_inbox_enabled=inbox, workbench_inbox_migrations_enabled=inbox,
        session_encryption_raw=b's' * 32,
        accounts={'enabled': True, 'origin': 'http://127.0.0.1', 'registration': 'open'}))
    app.config['ACCOUNT_COOKIE_SECURE'] = False
    return app


def test_workbench_inbox_real_shell_owner_deeplink_cache_and_restoration(tmp_path):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for installed Chrome shell acceptance')
    app, off = _app(tmp_path / 'on', inbox=True), _app(tmp_path / 'off', inbox=False)
    accounts = app.extensions['accounts']
    accounts.bootstrap_admin('inbox-shell-admin@example.test', PASSWORD)
    _, admin = accounts.login('inbox-shell-admin@example.test', PASSWORD)
    mail = []
    accounts.issue_code('inbox-shell-user@example.test', 'register', 'open', lambda *args: mail.append(args))
    accounts.complete_code('inbox-shell-user@example.test', 'register', mail[-1][2], PASSWORD, registration='open')
    user_token, user = accounts.login('inbox-shell-user@example.test', PASSWORD)
    off_accounts = off.extensions['accounts']
    off_accounts.bootstrap_admin('inbox-shell-off@example.test', PASSWORD)
    off_token, _ = off_accounts.login('inbox-shell-off@example.test', PASSWORD)
    repository = app.extensions['fleet']['platform_repository']
    for owner, prefix, count in ((user['id'], 'owner', 36), (admin['id'], 'foreign', 2)):
        for index in range(count):
            suffix = f'{prefix}_{index:02}'
            conversation = 'shell_inbox_conversation_' + suffix
            repository.create_conversation(owner, conversation,
                title='Private conversation ' + suffix, workspace_id=None)
            repository.append_turn(owner, conversation, 'message_' + suffix, 'run_' + suffix,
                text='Private failure body ' + suffix, client_token='private_token_' + suffix,
                config_snapshot={}, now=1)
            repository.set_run_state(owner, 'run_' + suffix, 'failed', now=2)

    # Materialize all source evidence through the bounded production observer,
    # so the deep link names a real occurrence outside the first 16-row page.
    service = app.extensions['fleet']['services']['workbench_inbox']
    for _ in range(3):
        service.page(user['id'], limit=16)
    first = service.page(user['id'], limit=16)
    assert len(first.items) == 16 and first.next_cursor is not None
    with repository._connect() as connection:
        rows = connection.execute('SELECT item_id,source_id FROM workbench_inbox_items '
            'WHERE owner_id=? ORDER BY inbox_cursor DESC', (user['id'],)).fetchall()
    assert len(rows) == 36
    first_ids = {row.item_id for row in first.items}
    assert rows[0][0] in first_ids and rows[-1][0] not in first_ids
    targets = {}
    for index, width in enumerate((1440, 390)):
        item_id, run_id = rows[index]
        suffix = run_id.removeprefix('run_')
        targets[str(width)] = {'item_id': item_id, 'outside_id': rows[-1 - index][0],
            'source_link': '/conversation/shell_inbox_conversation_' + suffix,
            'source_title': 'Private conversation ' + suffix,
            'source_body': 'Private failure body ' + suffix}
    servers = [make_server('127.0.0.1', 0, entry, threaded=True) for entry in (app, off)]
    threads = [Thread(target=server.serve_forever, daemon=True) for server in servers]
    for entry, server, thread in zip((app, off), servers, threads, strict=True):
        entry.config['ACCOUNT_ORIGIN'] = f'http://127.0.0.1:{server.server_port}'
        thread.start()
    settings = {'user_token': user_token, 'off_token': off_token,
        'owner_item_ids': [row[0] for row in rows],
        'off_origin': f'http://127.0.0.1:{servers[1].server_port}', 'targets': targets,
        'evidence': os.environ.get('FLEET_WORKBENCH_INBOX_INTEGRATION_EVIDENCE', str(tmp_path / 'evidence'))}
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/workbench_inbox_integration.cjs'),
            f'http://127.0.0.1:{servers[0].server_port}'], cwd=ROOT,
            env={**os.environ, 'FLEET_WORKBENCH_INBOX_INTEGRATION_FIXTURE': json.dumps(settings)},
            text=True, capture_output=True, timeout=150, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        with repository._connect() as connection:
            assert connection.execute('SELECT COUNT(*) FROM runs').fetchone()[0] == 38
            assert connection.execute("SELECT COUNT(*) FROM runs WHERE state='failed'").fetchone()[0] == 38
            assert connection.execute('SELECT COUNT(*) FROM workbench_inbox_read_receipts').fetchone()[0] == 2
            assert connection.execute('SELECT COUNT(*) FROM workbench_inbox_items WHERE resolved_at IS NOT NULL').fetchone()[0] == 0
        assert 'workbench_inbox' not in off.extensions['fleet']['services']
        with off.extensions['fleet']['platform_repository']._connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='workbench_inbox_items'").fetchone()[0] == 0
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(5)
