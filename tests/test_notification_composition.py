"""Default-off notification assembly and one existing lifecycle callback."""
from dataclasses import replace
import base64
import socket
import sqlite3
import threading

import pytest

from hub.bootstrap import create_app, start_background_jobs
from hub.config import FleetConfig
from hub.domain.notifications import NotificationError

OWNER = 'notify@example.test'
GATES = ('workbench_notifications_enabled', 'workbench_notifications_migrations_enabled',
    'workbench_notifications_dispatch_enabled')


def config(root, **overrides):
    values = dict(platform_enabled=True, dev_operator=OWNER, session_encryption_raw=b'i' * 32,
        workbench_inbox_enabled=True, workbench_inbox_migrations_enabled=True,
        workbench_notifications_enabled=True, workbench_notifications_migrations_enabled=True,
        workbench_notifications_allowed_origins=('https://push.example.test',))
    values.update(overrides)
    return FleetConfig.from_root(root, **values)


def dispatch_config(root, **overrides):
    values = dict(workbench_notifications_dispatch_enabled=True,
        workbench_notifications_vapid_key_src={'b64': base64.b64encode(b'v' * 32).decode('ascii')},
        workbench_notifications_subject='mailto:ops@example.test')
    values.update(overrides)
    return config(root, **values)


def pending_claim(app):
    from hub.domain.notifications import NotificationPreferences
    from tests.test_notification_http import DEVICE, subscription
    services = app.extensions['fleet']['services']
    service, inbox = services['notifications'], services['workbench_inbox']
    repository = app.extensions['fleet']['platform_repository']
    now = service.repository._now()
    service.bind(OWNER, DEVICE, client_token='bind', expected_revision=None, subscription=subscription())
    service.save(OWNER, client_token='enable', expected_revision='0',
        preferences=NotificationPreferences(OWNER, enabled=True))
    repository.create_conversation(OWNER, 'conversation-one', title='PRIVATE', workspace_id=None)
    repository.append_turn(OWNER, 'conversation-one', 'message-one', 'run-one', text='PRIVATE',
        client_token='run-one', config_snapshot={}, now=now - 2)
    repository.set_run_state(OWNER, 'run-one', 'failed', now=now - 1)
    inbox.page(OWNER)
    assert service.project(OWNER) == 1
    return service.repository.claim(limit=1)[0]


@pytest.mark.parametrize('change', ['restart', 'runtime', 'dev_changed'])
def test_pending_delivery_is_closed_after_identity_mode_or_dev_owner_changes(tmp_path, change):
    original = create_app(dispatch_config(tmp_path))
    claim = pending_claim(original)
    if change == 'restart':
        app = create_app(dispatch_config(tmp_path, dev_operator=None,
            workbench_inbox_migrations_enabled=False, workbench_notifications_migrations_enabled=False))
    else:
        app = original
        app.config['DEV_OPERATOR'] = None if change == 'runtime' else 'changed@example.test'
    worker = app.extensions['fleet']['services']['notification_worker']
    calls = []
    worker.transport.send = lambda material: calls.append(material) or 'accepted'
    worker.deliver({**claim, 'owner_id': 'changed@example.test'})
    assert not calls
    with sqlite3.connect(worker.service.repository.db_path) as connection:
        assert connection.execute('SELECT state,reason_code FROM notification_outbox').fetchone() == (
            'suppressed', 'notification_forbidden')
    assert worker.tick(limit=1).claimed == 0


@pytest.mark.parametrize('gate', GATES)
@pytest.mark.parametrize('bad', [0, 1, 'false', None])
def test_strict_gate_and_direct_dataclass_bypass_are_pre_io(tmp_path, gate, bad):
    with pytest.raises(ValueError, match='notification'):
        FleetConfig.from_root(tmp_path, **{gate: bad})
    with pytest.raises(ValueError, match='notification'):
        create_app(replace(FleetConfig.from_root(tmp_path), **{gate: bad}))
    assert not tmp_path.exists() or not list(tmp_path.iterdir())


def test_default_off_does_not_load_key_construct_or_create_notification_state(tmp_path, monkeypatch):
    import hub.composition.notifications as composition
    from hub.infrastructure.notification_repository import NotificationRepository
    monkeypatch.setattr(composition, 'load_encryption_key', lambda *_: pytest.fail('notification key read'))
    monkeypatch.setattr(NotificationRepository, '__init__', lambda *_a, **_k: pytest.fail('notification store'))
    app = create_app(FleetConfig.from_root(tmp_path))
    assert not (tmp_path / 'var').exists()
    assert 'notifications' not in app.extensions['fleet']['services']
    for suffix in ('capabilities', 'devices', 'preferences', 'operations', 'devices/unknown/bind'):
        response = app.test_client().get('/api/workbench/notification-' + suffix)
        assert response.status_code == 404 and response.headers['Cache-Control'] == 'no-store'


def test_migration_only_no_routes_key_transport_or_worker(tmp_path, monkeypatch):
    import hub.composition.notifications as composition
    monkeypatch.setattr(composition, 'load_encryption_key', lambda *_: pytest.fail('key read'))
    app = create_app(config(tmp_path, workbench_notifications_enabled=False))
    assert 'notifications' not in app.extensions['fleet']['services']
    assert 'notification_worker' not in app.extensions['fleet']['services']
    assert app.test_client().get('/api/workbench/notification-devices').status_code == 404
    with sqlite3.connect(app.extensions['fleet']['config'].platform_db) as db:
        assert db.execute('SELECT COUNT(*) FROM notification_devices').fetchone() == (0,)
    assert len(list((tmp_path / 'state' / 'notification-migrations').glob('*/backup.json'))) == 1


def test_api_only_has_no_worker_or_transport_and_unmigrated_fails_closed(tmp_path, monkeypatch):
    import hub.composition.notifications as composition
    monkeypatch.setattr(composition.WebPushTransport, '__init__', lambda *_a, **_k: pytest.fail('transport'))
    app = create_app(config(tmp_path))
    assert app.config['WORKBENCH_NOTIFICATIONS_ENABLED'] is True
    assert app.config['WORKBENCH_NOTIFICATIONS_DISPATCH_ENABLED'] is False
    assert 'notification_worker' not in app.extensions['fleet']['services']
    with pytest.raises(NotificationError, match='notification_store_unavailable'):
        create_app(config(tmp_path / 'unmigrated', workbench_notifications_migrations_enabled=False))


@pytest.mark.parametrize('changes', [
    {'platform_enabled': False}, {'workbench_inbox_enabled': False},
    {'workbench_notifications_enabled': False}, {'workbench_notifications_vapid_key_src': None},
    {'workbench_notifications_allowed_origins': ()},
    {'workbench_notifications_vapid_key_src': {'b64': 'PRIVATE BAD KEY'}},
    {'workbench_notifications_vapid_key_src': {'raw': b'i' * 32}},
    {'workbench_notifications_subject': 'PRIVATE BAD SUBJECT'},
    {'workbench_notifications_allowed_origins': ()},
    {'workbench_notifications_allowed_origins': ('http://private',)},
])
def test_dispatch_requires_independent_authority_and_explicit_provider_config(tmp_path, changes):
    with pytest.raises((ValueError, NotificationError)) as error:
        create_app(dispatch_config(tmp_path, **changes))
    assert 'PRIVATE' not in str(error.value)
    assert not tmp_path.exists() or not list(tmp_path.iterdir())


def test_dispatch_constructor_no_dns_tls_threads_and_long_lived_transport(tmp_path, monkeypatch):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *_a, **_k: pytest.fail('DNS'))
    monkeypatch.setattr(socket, 'create_connection', lambda *_a, **_k: pytest.fail('TCP'))
    monkeypatch.setattr(threading.Thread, 'start', lambda *_: pytest.fail('thread'))
    app = create_app(dispatch_config(tmp_path))
    worker = app.extensions['fleet']['services']['notification_worker']
    assert worker.transport.public_key == app.test_client().get('/api/workbench/notification-capabilities', headers={'X-Expected-Operator': OWNER}).json['public_key']
    assert tuple(worker.actors()) == (OWNER,)
    assert worker is app.extensions['fleet']['services']['notification_worker']


def test_current_account_registry_paginates_and_never_uses_outbox_owners(tmp_path):
    app = create_app(dispatch_config(tmp_path))
    class Accounts:
        def users(self, after=''):
            return [{'id': str(index).zfill(3), 'active': True} for index in range(205)
                if str(index).zfill(3) > after][:100]
        def is_active(self, actor):
            return actor != '101'
    app.extensions['accounts'] = Accounts()
    actors = tuple(app.extensions['fleet']['services']['notification_worker'].actors())
    # Every registry candidate consumes the original worker's scan quota;
    # current account authorization is repeated by the original inbox actor.
    assert len(actors) == 205 and '204' in actors and '101' in actors
    app.extensions.pop('accounts')
    app.config['DEV_OPERATOR'] = None
    assert tuple(app.extensions['fleet']['services']['notification_worker'].actors()) == ()


def test_worker_trust_tracks_current_accounts_and_exact_dev_operator(tmp_path):
    app = create_app(dispatch_config(tmp_path))
    worker = app.extensions['fleet']['services']['notification_worker']
    assert worker._actor_is_trusted(OWNER)
    app.config['DEV_OPERATOR'] = 'changed@example.test'
    assert not worker._actor_is_trusted(OWNER)
    app.config['DEV_OPERATOR'] = None
    assert not worker._actor_is_trusted(OWNER)

    class Accounts:
        active = True
        def is_active(self, actor):
            return self.active and actor == OWNER
    accounts = Accounts()
    app.extensions['accounts'] = accounts
    assert worker._actor_is_trusted(OWNER)
    accounts.active = False
    assert not worker._actor_is_trusted(OWNER)


def test_inactive_registry_cannot_turn_one_tick_into_unbounded_account_scan(tmp_path):
    app = create_app(dispatch_config(tmp_path))
    class Accounts:
        calls = 0
        def users(self, after=''):
            self.calls += 1
            return [{'id': str(index).zfill(5), 'active': False} for index in range(100)]
        def is_active(self, actor):
            return False
    accounts = Accounts()
    app.extensions['accounts'] = accounts
    app.extensions['fleet']['services']['notification_worker'].tick(limit=32)
    assert accounts.calls == 1


def test_migration_only_without_inbox_api_or_key_uses_original_explicit_schema(tmp_path):
    app = create_app(config(tmp_path, workbench_inbox_enabled=False,
        workbench_notifications_enabled=False, session_encryption_raw=None))
    assert 'notifications' not in app.extensions['fleet']['services']
    assert 'workbench_inbox' not in app.extensions['fleet']['services']
    with sqlite3.connect(app.extensions['fleet']['config'].platform_db) as db:
        assert db.execute('SELECT COUNT(*) FROM notification_devices').fetchone() == (0,)


def test_existing_lease_callback_runs_original_then_bounded_tick_without_new_job(tmp_path, monkeypatch):
    import hub.application.reconciliation_service as lifecycle
    app = create_app(dispatch_config(tmp_path))
    services = app.extensions['fleet']['services']
    calls, callbacks = [], {}
    monkeypatch.setattr(services['reconciliation'], 'reconcile_observation', lambda: calls.append('observe'))
    monkeypatch.setattr(services['reconciliation'], 'reconcile_leases', lambda: calls.append('leases') or ['lease-result'])
    monkeypatch.setattr(services['notification_worker'], 'tick', lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(lifecycle, 'start_reconciliation', lambda fn, **kwargs: threading.Event())
    def capture(fn, **kwargs):
        callbacks.update(fn=fn, **kwargs)
        return threading.Event()
    monkeypatch.setattr(lifecycle, 'start_lease_reconciler', capture)
    stops = start_background_jobs(app, lease_reconciler_interval_s=17)
    assert set(stops) == {'reconciliation', 'lease_reconciler'}
    assert calls == ['observe'] and callbacks['interval_s'] == 17
    assert callbacks['fn']() == ['lease-result']
    assert calls == ['observe', 'leases', {'limit': 1}]


def test_pending_batch_adds_at_most_one_transport_deadline_per_lease_callback(tmp_path, monkeypatch):
    import hub.application.reconciliation_service as lifecycle
    from hub.domain.notifications import NotificationPreferences
    from tests.test_notification_http import DEVICE, subscription
    app = create_app(dispatch_config(tmp_path))
    fleet = app.extensions['fleet']
    services = fleet['services']
    service, inbox = services['notifications'], services['workbench_inbox']
    worker, platform = services['notification_worker'], fleet['platform_repository']
    clock = [service.repository._now()]
    monkeypatch.setattr(service.repository, '_clock', lambda: clock[0])
    monkeypatch.setattr(inbox.repository, 'clock', lambda: clock[0])
    service.bind(OWNER, DEVICE, client_token='bind', expected_revision=None, subscription=subscription())
    service.save(OWNER, client_token='enable', expected_revision='0',
        preferences=NotificationPreferences(OWNER, enabled=True))
    for index in range(32):
        suffix = str(index)
        platform.create_conversation(OWNER, 'conversation-' + suffix, title='PRIVATE', workspace_id=None)
        platform.append_turn(OWNER, 'conversation-' + suffix, 'message-' + suffix, 'run-' + suffix,
            text='PRIVATE', client_token='run-' + suffix, config_snapshot={}, now=clock[0] - 2)
        platform.set_run_state(OWNER, 'run-' + suffix, 'failed', now=clock[0] - 1)
    # Discover through the existing source's bounded pagination before delivery;
    # do not inject rows or preclaim a batch outside the lifecycle callback.
    for _ in range(4):
        inbox.page(OWNER)
    assert len(inbox.repository.page(OWNER, limit=100)['items']) == 32
    assert service.project(OWNER, limit=32) == 32
    with sqlite3.connect(service.repository.db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM notification_outbox WHERE state='pending'").fetchone() == (32,)

    calls, callbacks = [], []
    monkeypatch.setattr(services['reconciliation'], 'reconcile_observation', lambda: None)
    def leases():
        calls.append(('leases', clock[0]))
        return ['original']
    def send(_material):
        calls.append(('send', clock[0]))
        clock[0] += 10
        return 'accepted'
    monkeypatch.setattr(services['reconciliation'], 'reconcile_leases', leases)
    monkeypatch.setattr(worker.transport, 'send', send)
    monkeypatch.setattr(lifecycle, 'start_reconciliation', lambda *_a, **_k: threading.Event())
    monkeypatch.setattr(lifecycle, 'start_lease_reconciler', lambda fn, **_k: callbacks.append(fn) or threading.Event())
    start_background_jobs(app, lease_reconciler_interval_s=60)

    first = clock[0]
    assert callbacks[0]() == ['original']
    assert calls == [('leases', first), ('send', first)]
    assert clock[0] - first == 10
    # The original daemon waits after a completed callback. Its configured
    # interval remains 60 seconds, while a slow send extends the sweep gap.
    clock[0] += 60
    second = clock[0]
    assert callbacks[0]() == ['original']
    assert calls == [('leases', first), ('send', first), ('leases', second), ('send', second)]
    assert second - first == 70 and clock[0] - second == 10
    with sqlite3.connect(service.repository.db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM notification_outbox WHERE state='accepted'").fetchone() == (2,)
        assert connection.execute("SELECT COUNT(*) FROM notification_outbox WHERE state='pending'").fetchone() == (30,)
        assert connection.execute("SELECT COUNT(*) FROM notification_outbox WHERE state='leased'").fetchone() == (0,)


def test_original_lease_failure_keeps_original_semantics_and_skips_notification(tmp_path, monkeypatch):
    import hub.application.reconciliation_service as lifecycle
    app = create_app(dispatch_config(tmp_path))
    services = app.extensions['fleet']['services']
    callbacks = []
    monkeypatch.setattr(services['reconciliation'], 'reconcile_observation', lambda: None)
    monkeypatch.setattr(services['reconciliation'], 'reconcile_leases', lambda: (_ for _ in ()).throw(RuntimeError('original')))
    monkeypatch.setattr(services['notification_worker'], 'tick', lambda **_k: pytest.fail('tick after lease failure'))
    monkeypatch.setattr(lifecycle, 'start_reconciliation', lambda *_a, **_k: threading.Event())
    monkeypatch.setattr(lifecycle, 'start_lease_reconciler', lambda fn, **_k: callbacks.append(fn) or threading.Event())
    start_background_jobs(app)
    with pytest.raises(RuntimeError, match='original'):
        callbacks[0]()


def test_notification_tick_failure_does_not_change_existing_lease_result(tmp_path, monkeypatch, caplog):
    import hub.application.reconciliation_service as lifecycle
    app = create_app(dispatch_config(tmp_path))
    services = app.extensions['fleet']['services']
    callbacks = []
    monkeypatch.setattr(services['reconciliation'], 'reconcile_observation', lambda: None)
    monkeypatch.setattr(services['reconciliation'], 'reconcile_leases', lambda: ['original'])
    monkeypatch.setattr(services['notification_worker'], 'tick',
        lambda **_k: (_ for _ in ()).throw(RuntimeError('PRIVATE ENDPOINT')))
    monkeypatch.setattr(lifecycle, 'start_reconciliation', lambda *_a, **_k: threading.Event())
    monkeypatch.setattr(lifecycle, 'start_lease_reconciler', lambda fn, **_k: callbacks.append(fn) or threading.Event())
    start_background_jobs(app)
    with caplog.at_level('WARNING', logger=app.logger.name):
        assert callbacks[0]() == ['original']
    assert 'notification_tick_unavailable' in caplog.text
    assert 'PRIVATE ENDPOINT' not in caplog.text


def test_production_env_configuration_and_explicit_false_override(tmp_path, monkeypatch):
    from hub import web
    monkeypatch.setattr(web, 'FLEET_HOME', tmp_path)
    monkeypatch.setattr(web, 'HOSTS_FILE', tmp_path / 'hosts.yaml')
    for name in ('PLATFORM_ENABLED', 'WORKBENCH_INBOX_ENABLED', 'WORKBENCH_INBOX_MIGRATIONS_ENABLED',
            'WORKBENCH_NOTIFICATIONS_ENABLED', 'WORKBENCH_NOTIFICATIONS_MIGRATIONS_ENABLED'):
        monkeypatch.setenv('AGENT_FLEET_' + name, '1')
    monkeypatch.setenv('AGENT_FLEET_WORKBENCH_NOTIFICATIONS_ALLOWED_ORIGINS', 'https://push.example.test')
    app = web.make_app(ingest_token='fixture', dev_operator=OWNER, session_encryption_raw=b'i' * 32, serve_frontend=False)
    assert app.config['WORKBENCH_NOTIFICATIONS_ENABLED'] is True
    off = web.make_app(ingest_token='fixture', dev_operator=OWNER, session_encryption_raw=b'i' * 32,
        workbench_notifications_enabled=False, workbench_notifications_migrations_enabled=False, serve_frontend=False)
    assert off.config['WORKBENCH_NOTIFICATIONS_ENABLED'] is False


def test_dispatch_environment_loads_only_explicit_separate_key_and_provider(tmp_path, monkeypatch):
    from hub import web
    monkeypatch.setattr(web, 'FLEET_HOME', tmp_path)
    monkeypatch.setattr(web, 'HOSTS_FILE', tmp_path / 'hosts.yaml')
    monkeypatch.setenv('AGENT_FLEET_WORKBENCH_NOTIFICATIONS_DISPATCH_ENABLED', '1')
    monkeypatch.setenv('AGENT_FLEET_WORKBENCH_NOTIFICATIONS_VAPID_KEY_B64',
        base64.b64encode(b'v' * 32).decode('ascii'))
    monkeypatch.setenv('AGENT_FLEET_WORKBENCH_NOTIFICATIONS_SUBJECT', 'mailto:ops@example.test')
    monkeypatch.setenv('AGENT_FLEET_WORKBENCH_NOTIFICATIONS_ALLOWED_ORIGINS', 'https://push.example.test')
    options = dict(ingest_token='fixture', dev_operator=OWNER, session_encryption_raw=b'i' * 32,
        platform_enabled=True, workbench_inbox_enabled=True, workbench_inbox_migrations_enabled=True,
        workbench_notifications_enabled=True, workbench_notifications_migrations_enabled=True, serve_frontend=False)
    app = web.make_app(**options)
    assert app.config['WORKBENCH_NOTIFICATIONS_DISPATCH_ENABLED'] is True
    off = web.make_app(**options, workbench_notifications_dispatch_enabled=False)
    assert 'notification_worker' not in off.extensions['fleet']['services']
    assert off.config['WORKBENCH_NOTIFICATIONS_DISPATCH_ENABLED'] is False


@pytest.mark.parametrize('gate', GATES)
def test_wrapper_explicit_gate_never_coerces_non_boolean(tmp_path, monkeypatch, gate):
    from hub import web
    monkeypatch.setattr(web, 'FLEET_HOME', tmp_path)
    with pytest.raises(ValueError):
        web.make_app(ingest_token='fixture', **{gate: 'false'})
    assert not tmp_path.exists() or not list(tmp_path.iterdir())
