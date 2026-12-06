"""Independent default-off native profile composition over existing task state."""
from __future__ import annotations


def wire_workbench_profiles(app, config):
    if not config.workbench_profiles_enabled and not config.workbench_profile_migrations_enabled:
        return
    from hub.domain.agent_profiles import ProfileError
    from hub.infrastructure.agent_profile_repository import AgentProfileRepository

    fleet = app.extensions['fleet']
    tasks = fleet['services'].get('tasks')
    repository = getattr(tasks, 'task_repo', None)
    path = getattr(repository, 'db_path', None)
    # Task initialization may degrade at runtime while the static config
    # remains enabled. Profile composition requires the live atomicity gate.
    if (not config.tasks_enabled or app.config.get('TASKS_ENABLED') is not True
            or path is None or tasks is None):
        raise ProfileError('profile_task_atomicity_unavailable', 503)
    from pathlib import Path
    if Path(path).resolve() != config.task_db.resolve():
        raise ProfileError('profile_task_atomicity_unavailable', 503)
    profiles = AgentProfileRepository(config.task_db)
    if config.workbench_profile_migrations_enabled:
        import secrets
        backup = config.state_dir / 'workbench-migrations' / ('task-profiles-v1-' + secrets.token_hex(8))
        profiles.migrate(enabled=True, backup_root=backup)
    if not config.workbench_profiles_enabled:
        return
    from hub.application.native_target_registry import NativeTargetRegistry
    from hub.application.workbench_profile_service import WorkbenchProfileService

    def authorized(actor):
        accounts = app.extensions.get('accounts')
        return accounts.is_active_admin(actor) if accounts is not None else True

    # Validation is a read; enabling the API never supplies implicit migration
    # permission. The callback resolves account-mode authority per operation,
    # after account initialization, rather than capturing a startup role.
    registry = NativeTargetRegistry(tasks.hosts, tasks.observation_repo, native_authorized=authorized)
    profiles.list('__profile_schema_probe__', limit=1)
    fleet['repositories']['agent_profiles'] = profiles
    fleet['services']['workbench_profiles'] = WorkbenchProfileService(profiles, registry, tasks,
        provider_accounts=fleet['services'].get('provider_accounts'), native_authorized=authorized)
    app.config['WORKBENCH_PROFILES_ENABLED'] = True
