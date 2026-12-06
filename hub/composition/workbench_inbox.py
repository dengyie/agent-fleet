"""Independent default-off inbox assembly; no background discovery worker."""
from contextlib import closing
import re
import secrets
from urllib.parse import quote

from hub.domain.workbench_inbox import InboxError

_ID = re.compile(r'[A-Za-z0-9._~-]{1,128}\Z')


def _path(kind, identifier):
    if (not isinstance(identifier, str) or not _ID.fullmatch(identifier)
            or identifier in ('.', '..')):
        raise InboxError('inbox_source_unavailable', 503)
    return ('/conversation/' if kind == 'platform' else '/session/') + identifier + (
        '' if kind == 'platform' else '?view=chat')


def wire_workbench_inbox(app, config):
    if not config.workbench_inbox_enabled and not config.workbench_inbox_migrations_enabled:
        return
    from hub.infrastructure.workbench_inbox_repository import WorkbenchInboxRepository, inspect_inbox_schema
    from hub.infrastructure.platform_run_inbox import PlatformRunInboxObserver
    from hub.infrastructure.workbench_inbox_migration import migrate_platform_inbox

    fleet = app.extensions['fleet']
    services = fleet['services']
    platform = fleet.get('platform_repository')
    if platform is None:
        raise InboxError('inbox_platform_schema_required', 503)
    if config.workbench_inbox_migrations_enabled:
        config.platform_artifact_root.mkdir(parents=True, exist_ok=True)
        migrate_platform_inbox(platform, enabled=True, artifact_root=config.platform_artifact_root,
            backup_root=config.state_dir / 'workbench-migrations' / ('platform-inbox-v1-' + secrets.token_hex(8)))
        queue = services.get('prompt_queue')
        if queue is not None:
            queue.repository.migrate_inbox(enabled=True,
                backup_root=config.state_dir / 'workbench-migrations' / ('queue-inbox-v1-' + secrets.token_hex(8)))
        sessions = services.get('sessions')
        if sessions is not None:
            sessions.session_repo.migrate_inbox(enabled=True,
                backup_root=config.state_dir / 'workbench-migrations' / ('native-inbox-v1-' + secrets.token_hex(8)))
    if not config.workbench_inbox_enabled:
        return
    from fleet_core.session.crypto import load_encryption_key
    from hub.application.workbench_inbox_service import WorkbenchInboxService
    from hub.domain.workbench_inbox import InboxTokenCodec

    key = load_encryption_key(config)
    if key is None:
        raise InboxError('inbox_key_required', 503)
    repository = WorkbenchInboxRepository(platform.db_path)
    with closing(repository._connect(read_only=True)) as connection:
        inspect_inbox_schema(connection)

    def active(actor):
        accounts = app.extensions.get('accounts')
        return accounts.is_active(actor) if accounts is not None else True

    def native_authorized(actor):
        accounts = app.extensions.get('accounts')
        return accounts.is_active_admin(actor) if accounts is not None else True

    observers = {'platform': PlatformRunInboxObserver(platform)}
    openers = {}

    def platform_open(actor, occurrence):
        # Source authorization checks both Run owner and conversation owner.
        # The service repeats authorization after this bounded mapping read.
        with closing(observers['platform']._source_connect()) as connection:
            row = connection.execute('SELECT r.conversation_id FROM runs r JOIN conversations c '
                'ON c.conversation_id=r.conversation_id WHERE r.owner_id=? AND r.run_id=? AND c.owner_id=?',
                (actor, occurrence.source_id, actor)).fetchone()
        if row is None:
            raise InboxError('inbox_item_not_found', 404)
        return _path('platform', row[0])

    openers['platform'] = platform_open
    sessions = services.get('sessions')
    if sessions is not None:
        sessions.inbox_authorize = native_authorized
        sessions.session_repo.inbox_cursor_key = key
        observers['native'] = sessions

        def native_open(actor, occurrence):
            if not sessions.authorize_item(actor, occurrence):
                raise InboxError('inbox_item_not_found', 404)
            result = sessions.session_repo.inspect_inbox(actor, occurrence)
            if result.candidate is None:
                raise InboxError('inbox_item_not_found', 404)
            return _path('native', result.candidate.session_id)

        openers['native'] = native_open
    queue = services.get('prompt_queue')
    if queue is not None:
        observers['queue'] = queue

        def queue_open(actor, occurrence):
            if not queue.authorize_item(actor, occurrence):
                raise InboxError('inbox_item_not_found', 404)
            result = queue.repository.inspect_inbox(actor, occurrence)
            if result.candidate is None:
                raise InboxError('inbox_source_unavailable', 503)
            return _path('queue', result.candidate.session_id)

        openers['queue'] = queue_open

    workflows = services.get('workflows')
    if config.platform_workflows_enabled and workflows is not None:
        from hub.infrastructure.workflow_inbox import WorkflowInboxObserver
        observers['workflow'] = WorkflowInboxObserver(workflows.repository,
            authorize_actor=native_authorized)

        def workflow_open(actor, occurrence):
            if not observers['workflow'].authorize_item(actor, occurrence):
                raise InboxError('inbox_item_not_found', 404)
            return '/assistant?workflow=' + quote(occurrence.source_id, safe='')

        openers['workflow'] = workflow_open

    def allowed(actor):
        kinds = ['platform']
        if native_authorized(actor):
            # Configured sources stay visible as partial/unavailable when
            # their observer is absent; a missing adapter is never success.
            if services.get('sessions') is not None:
                kinds.append('native')
            if queue is not None:
                kinds.append('queue')
            if config.platform_workflows_enabled:
                kinds.append('workflow')
        return tuple(kinds)

    fleet['repositories']['workbench_inbox'] = repository
    services['workbench_inbox'] = WorkbenchInboxService(repository=repository, codec=InboxTokenCodec(key),
        observers=observers, actor_authorized=active, allowed_source_kinds=allowed, openers=openers)
    app.config['WORKBENCH_INBOX_ENABLED'] = True
