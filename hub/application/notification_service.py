"""Original inbox authority over a separate, metadata-only delivery ledger.

Source inspection and local preparation are ordered fences, not a cross-store
transaction or a grant held during network I/O. Every send needs fresh original
authority, and the provider can never mutate an inbox source through this API.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from hub.application.workbench_inbox_service import WorkbenchInboxService
from hub.domain.notifications import (
    MAX_BATCH,
    NotificationError,
    NotificationFacts,
    NotificationPreferences,
    assess_notification,
    source_event_id,
    source_scope_id,
)
from hub.domain.workbench_inbox import InboxError
from hub.infrastructure.notification_codec import decode_preferences
from hub.infrastructure.notification_repository import NotificationRepository
from hub.infrastructure.workbench_inbox_repository import WorkbenchInboxRepository


@dataclass(frozen=True, repr=False)
class _SourceFacts:
    metadata: dict
    actor_authorized: bool
    source_authorized: bool
    source_current: bool
    item: object = None


class NotificationService:
    def __init__(self, repository, inbox):
        if (type(repository) is not NotificationRepository
                or type(inbox) is not WorkbenchInboxService
                or type(inbox.repository) is not WorkbenchInboxRepository
                or repository.db_path.resolve() != inbox.repository.db_path.resolve()):
            raise NotificationError('invalid_notification_service', 503)
        self.repository, self.inbox = repository, inbox

    def _actor(self, actor):
        try:
            self.inbox._actor(actor)
        except InboxError as exc:
            if exc.status == 403:
                raise NotificationError('notification_forbidden', 403) from None
            if exc.status == 400:
                raise NotificationError('invalid_notification_owner') from None
            raise NotificationError('notification_authorization_unavailable', 503) from None

    def _operation(self, actor, operation, *args, **kwargs):
        self._actor(actor)
        result = operation(actor, *args, **kwargs)
        self._actor(actor)
        return result

    def read_preferences(self, actor):
        return self._operation(actor, self.repository.preferences)

    def read_devices(self, actor):
        return self._operation(actor, self.repository.devices)

    def bind(self, actor, device_id, *, client_token, expected_revision, subscription):
        return self._operation(actor, self.repository.bind_device, device_id,
            client_token=client_token, expected_revision=expected_revision, subscription=subscription)

    def revoke(self, actor, device_id, *, client_token, expected_revision):
        return self._operation(actor, self.repository.revoke_device, device_id,
            client_token=client_token, expected_revision=expected_revision)

    def save(self, actor, *, client_token, expected_revision, preferences):
        self._actor(actor)
        if type(preferences) is not NotificationPreferences or preferences.owner_id != actor:
            raise NotificationError()
        return self._operation(actor, self.repository.save_preferences, client_token=client_token,
            expected_revision=expected_revision, preferences=preferences)

    def lookup(self, actor, client_token):
        return self._operation(actor, self.repository.lookup_operation, client_token)

    def suppress_untrusted_actor(self, claim):
        """Permanently suppress one current claim after trusted identity loss.

        The owner is taken from the repository's current lease metadata. This
        only settles the notification ledger and cannot mutate an inbox source.
        """
        metadata = self.repository.read_claim(claim)
        if metadata is None:
            return False
        now = self.repository._now()
        with self.repository._transaction(write=True) as connection:
            row = self.repository._claimed_row(connection, claim, now)
            if row is None or row['owner_id'] != metadata['owner_id']:
                return False
            self.repository._settle(connection, row, state='suppressed',
                reason='notification_forbidden', now=now)
            return True

    def project(self, actor, *, limit=MAX_BATCH):
        # This is a bounded projection of the existing inbox. A projection is
        # never source authority; each claimed row is inspected before send.
        return self._operation(actor, self.repository.project, limit=limit)

    @staticmethod
    def _identity_matches(metadata, item):
        occurrence = item.occurrence
        return (item.item_id == metadata['item_id'] and occurrence.owner_id == metadata['owner_id']
            and source_event_id(*occurrence.key) == metadata['source_event_id']
            and source_scope_id(*occurrence.key[:3]) == metadata['source_scope_id']
            and occurrence.notice_class == metadata['notice_class']
            and datetime.fromisoformat(occurrence.occurred_at[:-1] + '+00:00').timestamp()
                == metadata['occurred_s'])

    def _fresh_source(self, claim):
        # Only notification ID + lease token/generation select the original
        # stored row. None of the caller's owner/item/class fields are grants.
        metadata = self.repository.read_claim(claim)
        if metadata is None:
            return None
        actor = metadata['owner_id']
        try:
            kinds = self.inbox.allowed_source_kinds(actor)
            stored = self.inbox.repository.get(actor, metadata['item_id'])
            if not self._identity_matches(metadata, stored):
                return _SourceFacts(metadata, True, False, False)
            current, page = self.inbox._inspect(actor, stored, kinds)
            if not self._identity_matches(metadata, current):
                return _SourceFacts(metadata, True, False, False)
            exact_occurrence = (len(page.occurrences) == 1
                and page.occurrences[0] == current.occurrence)
            exact_resolution = (len(page.resolutions) == 1 and current.resolved_at is not None
                and page.resolutions[0].key == current.occurrence.key[1:])
            fresh = (page.source_status == 'ok' and page.warning_code is None
                and page.next_scan_cursor is None and (exact_occurrence or exact_resolution))
            return _SourceFacts(metadata, True, True, fresh, current)
        except InboxError as exc:
            if exc.status == 403:
                return _SourceFacts(metadata, False, False, False)
            if exc.status == 404:
                return _SourceFacts(metadata, True, False, False)
            if exc.status in (409, 503):
                return _SourceFacts(metadata, True, True, False)
            raise NotificationError('notification_record_invalid', 503) from None

    def prepare(self, claim):
        facts = self._fresh_source(claim)
        if facts is None:
            return None
        return self.repository.prepare_send(claim, actor_authorized=facts.actor_authorized,
            source_authorized=facts.source_authorized, source_current=facts.source_current)

    def authorized_for_send(self, claim):
        """Repeat original source and current local policy after preparation.

        Read snapshots cannot promise atomicity with a later provider request.
        They close known interleavings without holding a SQLite writer during
        I/O, inventing source grants, or copying the policy into this service.
        """
        source = self._fresh_source(claim)
        if (source is None or not source.actor_authorized or not source.source_authorized
                or not source.source_current or source.item is None):
            return False
        metadata, item = source.metadata, source.item
        actor = metadata['owner_id']
        public = self.repository.preferences(actor)
        preferences = decode_preferences(actor,
            {key: value for key, value in public.items() if key not in ('owner_id', 'revision')})
        device = next((row for row in self.repository.devices(actor)['devices']
            if row['device_id'] == metadata['device_id']), None)
        # Local read/resolution can change while device/preferences snapshots
        # are read. Refresh the original inbox row rather than treating the
        # earlier observer result as a lasting unread/unresolved grant.
        try:
            item = self.inbox.repository.get(actor, metadata['item_id'])
        except InboxError:
            return False
        if (not self._identity_matches(metadata, item) or item.source_status != 'ok'
                or item.occurrence.source_revision != source.item.occurrence.source_revision):
            return False
        now = self.repository._now()
        local = datetime.fromtimestamp(now, timezone.utc).astimezone(  # noqa: UP017 - Python 3.10
            ZoneInfo(preferences.timezone))
        facts = NotificationFacts(metadata['notification_id'], actor, metadata['device_id'],
            str(metadata['device_revision']), metadata['item_id'], metadata['source_event_id'],
            metadata['source_scope_id'], metadata['notice_class'], metadata['occurred_s'],
            True, True, True, item.resolved_at is None, item.read_at is None,
            device is not None and device['enabled'] is True
                and device['revision'] == str(metadata['device_revision']),
            local.hour * 60 + local.minute)
        if assess_notification(facts, preferences, now=now).action != 'send':
            return False
        # The slow source inspection may outlive the lease or change identity.
        # Recheck the original account immediately before returning to sender.
        if self.repository.read_claim(claim) != metadata:
            return False
        try:
            kinds = self.inbox.allowed_source_kinds(actor)
            authorized = self.inbox._authorize(actor, item, kinds)
            self.inbox._actor(actor)
            return authorized
        except InboxError:
            return False
