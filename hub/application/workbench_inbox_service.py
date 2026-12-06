"""Bounded source orchestration; inbox authority is limited to read markers."""
from __future__ import annotations

from urllib.parse import parse_qsl, quote, unquote, urlsplit
import re

from hub.domain.workbench_inbox import (
    InboxCursor, InboxError, InboxObservationPage, InboxPage, SOURCE_KINDS,
    actor_scope, canonical_digest, validate_actor, validate_item_id,
    validate_request_id,
)

_DISCOVERY_LIMIT = 16
_PAGE_LIMIT = 16
_ORDER = ('platform', 'native', 'queue', 'workflow')
_OPEN_PATHS = {
    'platform': re.compile(r'/conversation/[A-Za-z0-9._~-]{1,128}\Z'),
    'native': re.compile(r'/session/[A-Za-z0-9._~-]{1,128}\Z'),
    'queue': re.compile(r'/session/[A-Za-z0-9._~-]{1,128}\Z'),
    'workflow': re.compile(r'/assistant\Z'),
}
_WORKFLOW_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:~-]{0,127}\Z')


class WorkbenchInboxService:
    def __init__(self, *, repository, codec, observers, actor_authorized,
                 allowed_source_kinds, openers):
        self.repository, self.codec = repository, codec
        self.observers, self.openers = dict(observers), dict(openers)
        self.actor_authorized, self.source_authorized = actor_authorized, allowed_source_kinds
        if set(self.observers) - SOURCE_KINDS or set(self.openers) - SOURCE_KINDS:
            raise ValueError('invalid inbox source')

    def _actor(self, actor):
        validate_actor(actor)
        try:
            active = self.actor_authorized(actor)
        except Exception:
            raise InboxError('inbox_authorization_unavailable', 503) from None
        if active is not True:
            raise InboxError('forbidden', 403)

    def allowed_source_kinds(self, actor):
        self._actor(actor)
        try:
            kinds = tuple(self.source_authorized(actor))
        except Exception:
            raise InboxError('inbox_authorization_unavailable', 503) from None
        if any(not isinstance(kind, str) or kind not in SOURCE_KINDS for kind in kinds):
            raise InboxError('inbox_authorization_unavailable', 503)
        return tuple(kind for kind in _ORDER if kind in kinds)

    @staticmethod
    def _check_page(page, actor, kind, *, limit, occurrence=None):
        if (type(page) is not InboxObservationPage
                or len(page.occurrences) + len(page.resolutions) > limit
                or any(row.owner_id != actor or row.source_kind != kind for row in page.occurrences)
                or any(row.source_kind != kind for row in page.resolutions)
                or occurrence is not None and (page.next_scan_cursor is not None
                    or any(row.key != occurrence.key for row in page.occurrences)
                    or any(row.key != occurrence.key[1:] for row in page.resolutions))):
            raise InboxError('inbox_source_unavailable', 503)
        return page

    def _authorize(self, actor, item, allowed):
        occurrence = item.occurrence
        if occurrence.source_kind not in allowed:
            return False
        observer = self.observers.get(occurrence.source_kind)
        if observer is None:
            raise InboxError('inbox_source_unavailable', 503)
        try:
            return observer.authorize_item(actor, occurrence) is True
        except InboxError:
            raise
        except Exception:
            raise InboxError('inbox_source_unavailable', 503) from None

    def _inspect(self, actor, item, allowed):
        if not self._authorize(actor, item, allowed):
            raise InboxError('inbox_item_not_found', 404)
        occurrence = item.occurrence
        try:
            page = self.observers[occurrence.source_kind].inspect_occurrence(actor, occurrence)
            self._check_page(page, actor, occurrence.source_kind, limit=1, occurrence=occurrence)
        except InboxError:
            raise
        except Exception:
            raise InboxError('inbox_source_unavailable', 503) from None
        self._actor(actor)
        if not self._authorize(actor, item, self.allowed_source_kinds(actor)):
            raise InboxError('inbox_item_not_found', 404)
        state = self.repository.projection_state(actor, occurrence.source_kind)
        self.repository.reconcile_occurrence(actor, occurrence.source_kind, page,
            expected_scan_revision=state['revision'])
        return self.repository.get(actor, item.item_id), page

    def page(self, actor, *, limit=50, cursor=None):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise InboxError('invalid_inbox_limit')
        kinds = self.allowed_source_kinds(actor)
        digest = canonical_digest({'sources': list(kinds)})
        decoded = self.codec.decode_cursor(cursor, actor=actor, filter_digest=digest) if cursor is not None else None
        statuses, warnings = {}, set()
        # Three sources scan <=16 metadata candidates each. Workflow reserves
        # eight notice slots for one workflow, leaving seven exact workflow
        # inspections within its separate eight-workflow request budget.
        for kind in kinds:
            observer = self.observers.get(kind)
            if observer is None:
                statuses[kind] = 'unavailable'
                warnings.add('source_unavailable')
                continue
            state = self.repository.projection_state(actor, kind)
            try:
                discovery_limit = 8 if kind == 'workflow' else _DISCOVERY_LIMIT
                page = observer.observe(actor, after_cursor=state['scan_cursor'], limit=discovery_limit)
                self._check_page(page, actor, kind, limit=discovery_limit)
                self._actor(actor)
                if kind not in self.allowed_source_kinds(actor):
                    raise InboxError('forbidden', 403)
                self.repository.reconcile_page(actor, kind, page, expected_scan_revision=state['revision'])
                statuses[kind] = page.source_status
                if page.warning_code:
                    warnings.add(page.warning_code)
            except Exception as exc:
                if isinstance(exc, InboxError) and exc.code == 'forbidden':
                    raise
                statuses[kind] = 'unavailable'
                warnings.add('source_unavailable')
        stored = self.repository.page(actor, limit=min(limit, _PAGE_LIMIT),
            snapshot_cursor=decoded.snapshot_cursor if decoded else None,
            before_cursor=decoded.before_cursor if decoded else None)
        items, workflow_inspections = [], 0
        next_before = stored['next_before_cursor']
        consumed_cursor = None
        for item in stored['items']:
            kind = item.occurrence.source_kind
            if kind == 'workflow' and workflow_inspections >= 7:
                # Seek from the last consumed row, never past an uninspected
                # occurrence. A bounded page must not silently drop its tail.
                next_before = consumed_cursor
                warnings.add('scan_incomplete')
                if statuses.get(kind) != 'unavailable':
                    statuses[kind] = 'partial'
                break
            consumed_cursor = item.inbox_cursor
            if kind not in kinds:
                continue
            if kind == 'workflow':
                workflow_inspections += 1
            try:
                current, inspected = self._inspect(actor, item, kinds)
                if inspected.source_status == 'unavailable':
                    statuses[kind] = 'unavailable'
                    warnings.add('source_unavailable')
                    continue
                if inspected.source_status != 'ok' and statuses.get(kind) != 'unavailable':
                    statuses[kind] = 'partial'
                if inspected.warning_code:
                    warnings.add(inspected.warning_code)
                # Never downgrade a source page's aggregate uncertainty merely
                # because one exact occurrence was inspected successfully.
                items.append(self.codec.public_item(actor, current))
            except InboxError as exc:
                if exc.code == 'forbidden':
                    raise
                if exc.code != 'inbox_item_not_found':
                    statuses[kind] = 'unavailable'
                    warnings.add('authorization_unavailable')
        self._actor(actor)
        if self.allowed_source_kinds(actor) != kinds:
            raise InboxError('inbox_source_changed', 409)
        next_cursor = None
        if next_before is not None:
            next_cursor = self.codec.encode_cursor(InboxCursor(actor_scope(actor), digest,
                stored['snapshot_cursor'], next_before))
        partial = tuple(kind for kind in kinds if statuses.get(kind, 'unavailable') != 'ok')
        status = ('unavailable' if kinds and not items and all(statuses.get(kind) == 'unavailable' for kind in kinds)
                  else 'partial' if partial else 'ok')
        return InboxPage(tuple(items), next_cursor, status, partial, tuple(sorted(warnings)))

    def _current(self, actor, item_id):
        validate_item_id(item_id)
        kinds = self.allowed_source_kinds(actor)
        stored = self.repository.get(actor, item_id)
        current, page = self._inspect(actor, stored, kinds)
        if page.source_status == 'unavailable':
            raise InboxError('inbox_source_unavailable', 503)
        return current

    def mark_read(self, actor, item_id, request_id):
        validate_request_id(request_id)
        item = self._current(actor, item_id)
        self._actor(actor)
        if not self._authorize(actor, item, self.allowed_source_kinds(actor)):
            raise InboxError('inbox_item_not_found', 404)
        return self.codec.public_item(actor, self.repository.mark_read(actor, item_id, request_id))

    def open_item(self, actor, item_id):
        item = self._current(actor, item_id)
        kind = item.occurrence.source_kind
        try:
            link = self.openers[kind](actor, item.occurrence)
            parsed = urlsplit(link)
            query = parse_qsl(parsed.query, keep_blank_values=True)
            workflow_query = (kind == 'workflow' and len(query) == 1 and query[0][0] == 'workflow'
                and _WORKFLOW_ID.fullmatch(query[0][1]) and query[0][1] == item.occurrence.source_id
                and parsed.query == 'workflow=' + quote(query[0][1], safe=''))
            if (not isinstance(link, str) or any(ord(char) < 32 or ord(char) == 127 for char in link)
                    or parsed.scheme or parsed.netloc or parsed.fragment or '\\' in link
                    or '%' in parsed.path or unquote(parsed.path) != parsed.path
                    or not _OPEN_PATHS[kind].fullmatch(parsed.path)
                    or any(part in ('.', '..') for part in parsed.path.split('/'))
                    or (not workflow_query if kind == 'workflow' else parsed.query not in ('', 'view=chat'))
                    or kind == 'platform' and parsed.query):
                raise ValueError()
        except InboxError:
            raise
        except Exception:
            raise InboxError('inbox_source_unavailable', 503) from None
        self._actor(actor)
        if not self._authorize(actor, item, self.allowed_source_kinds(actor)):
            raise InboxError('inbox_item_not_found', 404)
        return {'deep_link': link}
