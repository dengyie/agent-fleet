"""Independent, default-off W5 Muse workbench composition."""
from __future__ import annotations

import secrets


def wire_workbench_muse(app, config, platform, muse_service):
    """Migrate explicit units and wire W5 only after both schemas are ready.

    The existing Muse service is injected so the workbench shares the exact
    original source authority and its leases/receipt implementation.
    """
    enabled = getattr(config, 'workbench_muse_enabled', False)
    migrations = getattr(config, 'workbench_muse_migrations_enabled', False)
    if type(enabled) is not bool or type(migrations) is not bool:
        raise ValueError('invalid Workbench Muse gates')
    if not enabled and not migrations:
        return
    if not getattr(config, 'platform_enabled', False):
        raise ValueError('Workbench Muse requires platform store')
    platform_repository = getattr(platform, 'platform_repository', None)
    if platform_repository is None or muse_service is None:
        raise ValueError('Workbench Muse source stores are unavailable')

    from hub.domain.workbench_muse import MuseWorkbenchError
    from hub.integrations.muse.client import MuseError
    from hub.infrastructure.platform_db_base import PlatformRepositoryError
    from hub.infrastructure.platform_db_workbench_muse import WorkbenchMuseRepository, migrate_platform_muse

    private = muse_service.repository
    repository = WorkbenchMuseRepository(platform_repository.db_path)
    try:
        # Preflight both existing databases before a migration can alter either
        # unit. In particular, private migration refuses to initialize a
        # missing Muse database or credential key.
        platform_ready = repository.inspect()
        private_ready = private.inspect_workbench_receipts()
        if migrations:
            # Migration permission always requires the original private key
            # file, even if this unit's proof schema was installed earlier.
            private._workbench_paths(key=True)
            if not private_ready:
                private_backup = config.state_dir / 'workbench-migrations' / ('private-muse-v1-' + secrets.token_hex(8))
                private_backup.parent.mkdir(parents=True, exist_ok=True)
                private.migrate_workbench_receipts(
                    enabled=True,
                    backup_root=private_backup,
                )
            if not platform_ready:
                config.platform_artifact_root.mkdir(parents=True, exist_ok=True)
                platform_backup = config.state_dir / 'workbench-migrations' / ('platform-muse-v1-' + secrets.token_hex(8))
                platform_backup.parent.mkdir(parents=True, exist_ok=True)
                migrate_platform_muse(
                    platform_repository,
                    enabled=True,
                    artifact_root=config.platform_artifact_root,
                    backup_root=platform_backup,
                )
            platform_ready = repository.inspect()
            private_ready = private.inspect_workbench_receipts()
        if not enabled:
            return
        if not platform_ready or not private_ready:
            raise ValueError('Workbench Muse schemas require explicit migration')

        from fleet_core.session.crypto import load_encryption_key
        from hub.application.workbench_muse_service import WorkbenchMuseService
        from hub.domain.workbench_muse import MuseWorkbenchTokenCodec

        key = load_encryption_key(config)
        if key is None:
            raise ValueError('Workbench Muse token key is required')
        codec = MuseWorkbenchTokenCodec(key)

        def actor_authorized(actor):
            accounts = app.extensions.get('accounts')
            return accounts.is_active(actor) if accounts is not None else True

        workbench = WorkbenchMuseService(codec=codec, repository=repository,
                                         muse=muse_service, actor_authorized=actor_authorized)
        fleet = app.extensions['fleet']
        fleet['repositories']['workbench_muse'] = repository
        fleet['services']['workbench_muse'] = workbench
        app.config['WORKBENCH_MUSE_ENABLED'] = True
    except (MuseWorkbenchError, MuseError, PlatformRepositoryError, OSError):
        # Source/store errors may contain private details. Startup exposes
        # only a fixed failure message while configuration ValueErrors stay
        # distinct from unexpected programming errors.
        raise ValueError('Workbench Muse store validation or migration failed') from None
