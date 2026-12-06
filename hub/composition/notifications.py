"""Explicit default-off durable notification assembly.

This module does not start a lifecycle worker. The single bounded worker is
joined to the existing lease reconciler by ``hub.bootstrap``.
"""
from __future__ import annotations

import secrets
from contextlib import closing

from fleet_core.session.crypto import load_encryption_key
from hub.domain.notifications import NotificationError
from hub.infrastructure.web_push import WebPushTransport


def validate_notification_config(config):
    """Reject direct dataclass bypasses before platform/store construction."""
    names = (
        'workbench_notifications_enabled',
        'workbench_notifications_migrations_enabled',
        'workbench_notifications_dispatch_enabled',
    )
    gates = tuple(getattr(config, name, False) for name in names)
    if any(type(value) is not bool for value in gates):
        raise ValueError('invalid workbench notification gate')
    api, migrations, dispatch = gates
    origins = getattr(config, 'workbench_notifications_allowed_origins', ())
    if any(gates) and getattr(config, 'platform_enabled', False) is not True:
        raise ValueError('workbench notifications require platform store')
    if (api or dispatch) and getattr(config, 'workbench_inbox_enabled', False) is not True:
        raise ValueError('workbench notifications require inbox API')
    if api and not origins:
        raise ValueError('workbench notifications require push origin allowlist')
    if dispatch and not api:
        raise ValueError('workbench notification dispatch requires API')
    key_source = getattr(config, 'workbench_notifications_vapid_key_src', None)
    subject = getattr(config, 'workbench_notifications_subject', None)
    if type(origins) not in (tuple, list) or len(origins) > 32:
        raise ValueError('invalid workbench notification origin configuration')
    if dispatch:
        try:
            if type(key_source) is not dict or set(key_source) not in ({'raw'}, {'b64'}):
                raise ValueError()
            from hub.infrastructure.notification_codec import validate_push_origin
            from hub.infrastructure.web_push import _subject
            canonical = tuple(validate_push_origin(value) for value in origins)
            if not canonical or len(set(canonical)) != len(canonical):
                raise ValueError()
            _subject(subject)
        except Exception:
            raise ValueError('invalid workbench notification provider configuration') from None
    elif key_source is not None or subject is not None:
        raise ValueError('notification provider config requires dispatch gate')
    else:
        # The endpoint allowlist is still validated for API binding, even
        # while transport dispatch remains independently disabled.
        try:
            from hub.infrastructure.notification_codec import validate_push_origin
            canonical = tuple(validate_push_origin(value) for value in origins)
            if len(set(canonical)) != len(canonical):
                raise ValueError()
        except Exception:
            raise ValueError('invalid workbench notification origin configuration') from None


def prepare_notifications(config):
    """Validate explicit provider configuration before opening any store."""
    validate_notification_config(config)
    if not config.workbench_notifications_dispatch_enabled:
        return None
    at_rest_key = load_encryption_key(config)
    vapid_key = load_encryption_key({
        'session_encryption_key_src': config.workbench_notifications_vapid_key_src,
    })
    if at_rest_key is None or vapid_key is None or vapid_key == at_rest_key:
        raise NotificationError('invalid_web_push_configuration', 503)
    return WebPushTransport(vapid_key, config.workbench_notifications_subject,
        tuple(config.workbench_notifications_allowed_origins))


def _actors(app, config):
    """Yield only principals from the original trusted identity registry."""
    accounts = app.extensions.get('accounts')
    if accounts is None:
        actor = app.config.get('DEV_OPERATOR')
        if config.dev_operator and actor == config.dev_operator:
            yield actor
        return
    after = ''
    while True:
        rows = accounts.users(after=after)
        if type(rows) is not list or not rows:
            return
        previous = after
        for row in rows:
            if type(row) is not dict or type(row.get('id')) is not str:
                return
            actor = row['id']
            if actor <= previous:
                return
            previous = actor
            # Yield registry candidates including inactive accounts so every
            # candidate consumes the worker's bounded scan allowance. The
            # original inbox actor rechecks current account authority before
            # projection and again before every send.
            yield actor
        if len(rows) < 100:
            return
        after = previous


def _trusted_actor(app, config, actor):
    accounts = app.extensions.get('accounts')
    if accounts is not None:
        return accounts.is_active(actor) is True
    return bool(config.dev_operator and actor == config.dev_operator
        and app.config.get('DEV_OPERATOR') == config.dev_operator)


def wire_notifications(app, config, *, transport=None):
    """Wire explicitly migrated ledger, owner API and optional dispatch worker."""
    validate_notification_config(config)
    api = config.workbench_notifications_enabled
    migrations = config.workbench_notifications_migrations_enabled
    dispatch = config.workbench_notifications_dispatch_enabled
    if not api and not migrations and not dispatch:
        return

    from hub.infrastructure.notification_repository import NotificationRepository
    from hub.infrastructure.notification_schema import inspect_schema

    fleet = app.extensions['fleet']
    platform = fleet.get('platform_repository')
    if platform is None:
        raise NotificationError('notification_store_unavailable', 503)

    at_rest_key = load_encryption_key(config) if api else None
    if api and at_rest_key is None:
        raise NotificationError('notification_key_unavailable', 503)
    if dispatch and transport is None:
        transport = prepare_notifications(config)
    repository = NotificationRepository(
        platform.db_path,
        key=at_rest_key,
        allowed_push_origins=tuple(config.workbench_notifications_allowed_origins),
    )
    if migrations:
        config.platform_artifact_root.mkdir(parents=True, exist_ok=True)
        repository.migrate(
            enabled=True,
            artifact_root=config.platform_artifact_root,
            backup_root=config.state_dir / 'notification-migrations'
            / ('platform-notifications-v1-' + secrets.token_hex(8)),
        )
    fleet['repositories']['notifications'] = repository
    if not api:
        return

    inbox = fleet['services'].get('workbench_inbox')
    if inbox is None:
        raise NotificationError('notification_inbox_unavailable', 503)
    from hub.application.notification_service import NotificationService

    with closing(repository._connect(read_only=True)) as connection:
        if not inspect_schema(connection):
            raise NotificationError('notification_store_unavailable', 503)
    service = NotificationService(repository, inbox)
    fleet['services']['notifications'] = service
    app.config['WORKBENCH_NOTIFICATIONS_ENABLED'] = True

    if dispatch:
        from hub.application.notification_worker import NotificationWorker
        fleet['services']['notification_worker'] = NotificationWorker(
            service, transport, actors=lambda: _actors(app, config),
            trusted_actor=lambda actor: _trusted_actor(app, config, actor),
        )
        app.config['WORKBENCH_NOTIFICATIONS_DISPATCH_ENABLED'] = True
