"""Explicit review assembly with default-off API and migration gates."""
from __future__ import annotations

import secrets


def prepare_review_comments(config):
    """Validate the existing command ledger before any lazy store creation."""
    if any(type(value) is not bool for value in
           (config.result_review_enabled, config.result_review_migrations_enabled)):
        raise ValueError('invalid result review gate')
    if not config.result_review_enabled and not config.result_review_migrations_enabled:
        return None
    from fleet_core.session.crypto import load_encryption_key
    from hub.domain.review_comments import ReviewCommentError
    from hub.infrastructure.review_comment_repository import ReviewCommentRepository

    if config.result_review_enabled and (config.supervisor_enabled is not True
            or config.supervisor_command_db is None
            or config.session_repositories_enabled is not True or config.session_db is None):
        raise ValueError('result review requires original supervisor and session stores')
    key = load_encryption_key(config)
    if key is None:
        raise ReviewCommentError('review_key_unavailable', 503)
    path = config.supervisor_command_db or config.root/'var'/'supervisor'/'commands.db'
    repository = ReviewCommentRepository(path, key=key)
    if config.result_review_migrations_enabled:
        repository.migrate(enabled=True, backup_root=config.state_dir/'result-review-migrations'/
            ('review-comment-v1-'+secrets.token_hex(8)))
    if config.result_review_enabled:
        repository.validate_read()
    return repository


def wire_review_comments(app, config, repository):
    if not config.result_review_enabled:
        return
    from hub.application.review_comment_service import ReviewCommentService
    from hub.domain.review_comments import ReviewCommentError
    from hub.infrastructure.review_result_reader import ReviewResultReader

    fleet = app.extensions['fleet']
    services = fleet['services']
    sessions = services.get('sessions')
    original_results = services.get('continuation_results')
    if (repository is None or sessions is None or original_results is None
            or original_results.repository.db_path.resolve() != config.session_db.resolve()):
        raise ReviewCommentError('review_result_unavailable', 503)

    def authorized(actor):
        accounts = app.extensions.get('accounts')
        return accounts.is_active_admin(actor) if accounts is not None else True

    sessions.inbox_authorize = authorized
    service = ReviewCommentService(repository, sessions,
        ReviewResultReader(config.session_db), prompt_queue=services.get('prompt_queue'),
        authorize=authorized)
    services['review_comments'] = service
    fleet['repositories']['review_comments'] = repository
    app.config['RESULT_REVIEW_ENABLED'] = True
