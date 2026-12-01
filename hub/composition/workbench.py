"""Default-off W1 assembly using already constructed source repositories."""
from __future__ import annotations


def wire_workbench(app, config):
    if not config.workbench_enabled and not config.workbench_migrations_enabled:
        return
    services = app.extensions['fleet']['services']
    platform = app.extensions['fleet'].get('platform_repository')
    if config.workbench_enabled:
        from fleet_core.session.crypto import load_encryption_key
        key = load_encryption_key(config)
        if key is None:
            raise ValueError('workbench requires explicit encryption key')
    if config.workbench_migrations_enabled:
        if platform is None:
            raise ValueError('workbench migration requires platform source')
        # ArtifactStore publishes lazily. An explicitly requested migration
        # backs up the empty artifact closure of a fresh platform too.
        config.platform_artifact_root.mkdir(parents=True, exist_ok=True)
        import secrets
        backup_root = config.state_dir / 'workbench-migrations' / ('platform-directory-v1-' + secrets.token_hex(8))
        platform.migrate_workbench_directory(enabled=True,
            artifact_root=config.platform_artifact_root, backup_root=backup_root)
    if not config.workbench_enabled:
        return
    from hub.application.workbench_service import WorkbenchService
    from hub.domain.workbench import WorkbenchTokenCodec

    def accounts():
        return app.extensions.get('accounts')

    # These callbacks run per operation, after account-mode initialization.
    # Owner fields or inventory visibility cannot grant native privileges.
    service = WorkbenchService(codec=WorkbenchTokenCodec(key), platform=platform,
        sessions=services.get('sessions'),
        actor_authorized=lambda actor: accounts().is_active(actor) if accounts() is not None else True,
        native_authorized=lambda actor: accounts().is_active_admin(actor) if accounts() is not None else True)
    services['workbench'] = service
    app.config['WORKBENCH_ENABLED'] = True
