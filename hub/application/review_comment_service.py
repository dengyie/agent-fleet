"""Current-source admission for immutable review coordinates and explicit backsend."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict

from fleet_core.prompt_queue import QueueError
from hub.domain.prompt_queue import QueueScope
from hub.domain.result_review import ResultReviewError, parse_result_review, select_review_lines
from hub.domain.review_comments import (
    CreateComment, DeliverComments, EditComment, ReviewCommentError, ReviewScope,
    canonical_digest, parse_lookup, valid_digest, validate_comment_id,
)


class ReviewCommentService:
    def __init__(self, repository, sessions, results, *, prompt_queue=None, authorize=None):
        self.repository, self.sessions, self.results = repository, sessions, results
        self.prompt_queue = prompt_queue
        self.authorize = authorize or (lambda _actor: False)

    def _read(self, actor, session_id, command_id):
        try:
            if self.authorize(actor) is not True:
                raise ReviewCommentError('review_not_found', 404)
            row = self.sessions.inbox_read_context(session_id, actor)
            if (not isinstance(row, Mapping) or row.get('session_id') != session_id
                    or not (type(row.get('managed')) in (bool, int) and row['managed'] == 1)
                    or not session_id.startswith('runner_') or row.get('adoption_status')
                    or row.get('launch_origin') == 'agf' or row.get('quarantined')
                    or row.get('native_identity_revoked') or row.get('native_identity_state') != 'verified'
                    or self.authorize(actor) is not True):
                raise ReviewCommentError('review_not_found', 404)
            source = {key: row.get(key) for key in ('session_id', 'machine_id', 'attempt_id', 'process_group_id')}
            if type(source['process_group_id']) is not str or not source['process_group_id']:
                raise ReviewCommentError('review_source_unavailable', 503)
            for key in ('provider_account_id', 'workspace_registration_identity', 'native_binding_revision'):
                if key in row:
                    source[key] = row[key]
            return dict(row), ReviewScope(actor, session_id, command_id,
                row.get('machine_id'), row.get('attempt_id'), canonical_digest(source))
        except ReviewCommentError:
            raise
        except Exception as exc:
            status = 404 if getattr(exc, 'status', 503) in {403, 404, 409} else 503
            raise ReviewCommentError('review_not_found' if status == 404 else 'review_source_unavailable', status) from None

    def _target(self, row, scope, *, connection=None):
        if self.prompt_queue is None:
            return scope
        try:
            _queue_row, target = self.prompt_queue.read_context(scope.session_id, scope.actor, connection=connection)
            if (type(target) is not QueueScope or target.can_read is not True
                    or target.actor != scope.actor or not valid_digest(target.target_digest)
                    or any(getattr(target, key) != row.get(key) for key in ('session_id', 'machine_id', 'attempt_id'))):
                return scope
            return ReviewScope(scope.actor, scope.session_id, scope.command_id,
                scope.machine_id, scope.attempt_id, scope.source_digest, target.target_digest)
        except QueueError:
            # Saving a comment does not require queue capability. Missing or
            # unavailable target provenance stays explicit and cannot upgrade
            # the saved comment to a different target during later delivery.
            return scope

    def _review(self, scope):
        try:
            raw, machine_id = self.results.snapshot(scope.session_id, scope.command_id)
            if (not isinstance(raw, Mapping) or raw.get('session_id') != scope.session_id
                    or raw.get('command_id') != scope.command_id or machine_id != scope.machine_id):
                raise ReviewCommentError('review_not_found', 404)
            review = parse_result_review(raw)
            return review
        except ReviewCommentError:
            raise
        except (ResultReviewError, ValueError, TypeError):
            raise ReviewCommentError('review_result_unavailable', 503) from None

    def _context(self, actor, session_id, command_id, *, target=False, connection=None):
        row, scope = self._read(actor, session_id, command_id)
        if target:
            scope = self._target(row, scope, connection=connection)
        return scope

    @staticmethod
    def _selection(review, value):
        if review.result_digest != value.result_digest:
            raise ReviewCommentError('review_result_changed', 409)
        try:
            return select_review_lines(review, value.file_key, value.side,
                                      value.start_line, value.end_line, value.hunk_digest)
        except (ResultReviewError, ValueError, TypeError):
            raise ReviewCommentError('invalid_review_selection') from None

    def files(self, actor, session_id, command_id):
        scope = self._context(actor, session_id, command_id)
        self.repository.validate_source(scope)
        view = self._review(scope)
        if self.authorize(actor) is not True:
            raise ReviewCommentError('review_not_found', 404)
        return asdict(view)

    def list(self, actor, session_id, command_id):
        scope = self._context(actor, session_id, command_id)
        value = self.repository.list(scope)
        if self.authorize(actor) is not True:
            raise ReviewCommentError('review_not_found', 404)
        return value

    def create(self, actor, session_id, command_id, raw):
        value = CreateComment.parse(raw)
        scope = self._context(actor, session_id, command_id, target=True)
        selection = self._selection(self._review(scope), value)

        def admission(conn):
            fresh = self._context(actor, session_id, command_id, target=True, connection=conn)
            if self._selection(self._review(fresh), value) != selection or self.authorize(actor) is not True:
                raise ReviewCommentError('review_target_changed', 409)
            return fresh

        result = self.repository.create(scope, value, selection, admission)
        if self.authorize(actor) is not True:
            raise ReviewCommentError('review_not_found', 404)
        return result

    def edit(self, actor, session_id, command_id, comment_id, raw):
        validate_comment_id(comment_id)
        value = EditComment.parse(raw)
        scope = self._context(actor, session_id, command_id, target=True)
        comment = self.repository.metadata(scope, comment_id)
        coordinates = CreateComment(value.client_token, comment['result_digest'], comment['file_key'],
            comment['hunk_digest'], comment['side'], comment['start_line'], comment['end_line'], value.body)
        selection = self._selection(self._review(scope), coordinates)

        def admission(conn):
            fresh = self._context(actor, session_id, command_id, target=True, connection=conn)
            if self._selection(self._review(fresh), coordinates) != selection or self.authorize(actor) is not True:
                raise ReviewCommentError('review_target_changed', 409)
            return fresh

        result = self.repository.edit(scope, comment_id, value, selection, admission)
        if self.authorize(actor) is not True:
            raise ReviewCommentError('review_not_found', 404)
        return result

    def deliver(self, actor, session_id, command_id, raw):
        value = DeliverComments.parse(raw)
        scope = self._context(actor, session_id, command_id, target=True)
        if self.prompt_queue is None:
            raise ReviewCommentError('review_queue_unavailable', 503)

        def admission(conn):
            fresh = self._context(actor, session_id, command_id, target=True, connection=conn)
            view = self._review(fresh)
            for member in value.comments:
                # This metadata reader must use the existing writer snapshot;
                # opening another writer here would deadlock the original lane.
                comment = self.repository._comment(conn, fresh, member.comment_id)
                coordinates = CreateComment(value.client_token, comment['result_digest'], comment['file_key'],
                    comment['hunk_digest'], comment['side'], comment['start_line'], comment['end_line'], 'selection only')
                selection = self._selection(view, coordinates)
                if selection.quote_digest != comment['quote_digest']:
                    raise ReviewCommentError('review_selection_changed', 409)
            _row, target = self.prompt_queue.read_context(session_id, actor, connection=conn)
            if self.authorize(actor) is not True:
                raise ReviewCommentError('review_not_found', 404)
            return fresh, target

        result = self.repository.deliver(scope, value, self.prompt_queue.repository, admission)
        if self.authorize(actor) is not True:
            raise ReviewCommentError('review_not_found', 404)
        return result

    def lookup(self, actor, session_id, command_id, raw):
        token = parse_lookup(raw)
        scope = self._context(actor, session_id, command_id)
        value = self.repository.lookup(scope, token)
        if self.authorize(actor) is not True:
            raise ReviewCommentError('review_not_found', 404)
        return value
