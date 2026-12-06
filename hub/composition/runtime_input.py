"""Explicit native-input assembly in the original Supervisor command store.

No observation can supply original account/workspace authority. The caller must
explicitly install its original read-only binding source; this adapter does not
manufacture account or writer authority. API rollout alone cannot enable writes.
"""
import secrets

from fleet_core.runtime_input import RuntimeInputError

_GATES = ('native_input_enabled', 'native_input_migrations_enabled',
    'codex_app_server_input_enabled', 'claude_stream_input_enabled',
    'pi_rpc_input_enabled', 'agy_acp_input_enabled')


def prepare_runtime_input(config):
    """Validate before other assembly can lazily create an original store."""
    if any(type(getattr(config, name)) is not bool for name in _GATES):
        raise ValueError('invalid native input gate')
    if not config.native_input_enabled and not config.native_input_migrations_enabled:
        return None
    from fleet_core.session.crypto import load_encryption_key
    from hub.auth import load_supervisor_signing_key
    from hub.infrastructure.runtime_input_repository import RuntimeInputRepository

    key = load_encryption_key(config)
    if key is None:
        raise RuntimeInputError('runtime_input_key_unavailable', 503)
    if config.native_input_enabled:
        signing = (config.supervisor_signing_raw if config.supervisor_signing_raw is not None
                   else load_supervisor_signing_key())
        if (config.supervisor_enabled is not True or config.supervisor_command_db is None
                or config.session_repositories_enabled is not True or config.session_db is None
                or type(signing) is not bytes or len(signing) != 32):
            raise ValueError('native input requires durable supervisor, signing and session stores')
    # Migration-only startup may intentionally disable all HTTP/control planes.
    # Its original DB still must already exist and satisfy the original schema.
    path = config.supervisor_command_db or config.root/'var'/'supervisor'/'commands.db'
    repository = RuntimeInputRepository(path, key=key)
    if config.native_input_migrations_enabled:
        repository.migrate(enabled=True, backup_root=config.state_dir/'runtime-input-migrations'/
            ('runtime-input-v1-'+secrets.token_hex(8)))
    if config.native_input_enabled:
        # Pure read validation: no DDL or WAL negotiation on API-only startup.
        with repository._transaction():
            pass
    return repository


def wire_runtime_input(app, config, repository):
    if not config.native_input_enabled:
        return
    from hub.application.runtime_input_service import RuntimeInputService
    from hub.infrastructure.runtime_input_binding_repository import (
        CODEX_INPUT_VERSION,
        RuntimeInputBindingRepository,
    )

    fleet = app.extensions['fleet']
    services = fleet['services']
    sessions, supervisor = services.get('sessions'), services.get('supervisor')
    if (repository is None or sessions is None or supervisor is None
            or supervisor.public_key() is None):
        raise RuntimeInputError('runtime_input_unavailable', 503)

    def native_authorized(actor):
        accounts = app.extensions.get('accounts')
        return accounts.is_active_admin(actor) if accounts is not None else True

    sessions.inbox_authorize = native_authorized
    versions = (frozenset({CODEX_INPUT_VERSION})
                if config.codex_app_server_input_enabled else frozenset())
    # Only the original launch/account/attachment owner may supply this port.
    # Missing production provenance remains closed; no alternate account DB,
    # observation reader, process probe or family fallback is constructed.
    binding_reader = RuntimeInputBindingRepository(
        fleet['repositories'].get('runtime_input_binding_source'),
        enabled=config.codex_app_server_input_enabled)
    service = RuntimeInputService(repository, sessions, supervisor,
        authorize=native_authorized, binding_reader=binding_reader, protocol_versions=versions,
        prompt_queue=services.get('prompt_queue'))
    services['runtime_input'] = service
    fleet['repositories']['runtime_input'] = repository
    sessions.runtime_input = service
    app.config['NATIVE_INPUT_ENABLED'] = True
