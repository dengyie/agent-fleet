"""One bounded notification tick; lifecycle and real transport are injected."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from itertools import islice

from hub.application.notification_service import NotificationService
from hub.domain.notifications import MAX_BATCH, NotificationError

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class NotificationTickResult:
    claimed: int
    sent: int


class NotificationWorker:
    def __init__(self, service, transport, *, actors, trusted_actor=None):
        if (type(service) is not NotificationService or not callable(actors)
                or not callable(getattr(transport, 'send', None))
                or (trusted_actor is not None and not callable(trusted_actor))):
            raise NotificationError('invalid_notification_worker', 503)
        self.service, self.transport, self.actors = service, transport, actors
        self.trusted_actor = trusted_actor
        self._actor_iterator = None

    def _actor_is_trusted(self, actor):
        if self.trusted_actor is None:
            return True
        try:
            return self.trusted_actor(actor) is True
        except Exception:
            _LOG.warning('notification_actor_authorization_unavailable')
            raise NotificationError('notification_authorization_unavailable', 503) from None

    def _project(self, limit):
        # The operator registry is injected by composition, never sourced from
        # outbox owner fields or model/state-cache output. Enumeration is also
        # bounded for a lazy registry; every actual project rechecks identity.
        if self._actor_iterator is None:
            actors = self.actors()
            if isinstance(actors, (str, bytes)):
                raise NotificationError('invalid_notification_actors', 503)
            self._actor_iterator = iter(actors)
        owners = tuple(islice(self._actor_iterator, limit))
        if len(owners) < limit:
            self._actor_iterator = None
        if not owners:
            return
        count = len(owners)
        remaining = limit
        for position, actor in enumerate(owners):
            quota = max(1, remaining // (count - position))
            remaining -= quota
            try:
                if not self._actor_is_trusted(actor):
                    continue
                self.service.project(actor, limit=quota)
            except NotificationError:
                _LOG.warning('notification_projection_unavailable')

    def deliver(self, claim):
        repository = self.service.repository
        try:
            metadata = repository.read_claim(claim)
            if metadata is None:
                return 'skipped'
            actor = metadata['owner_id']
            if not self._actor_is_trusted(actor):
                self.service.suppress_untrusted_actor(claim)
                return 'skipped'
            material = self.service.prepare(claim)
            if material is None:
                return 'skipped'
            if not self.service.authorized_for_send(claim):
                if self._actor_is_trusted(actor):
                    repository.finish(claim, 'failed')
                else:
                    self.service.suppress_untrusted_actor(claim)
                return 'skipped'
            # Recheck trusted registry authority after the slow source and
            # policy reads and directly before invoking the provider.
            if not self._actor_is_trusted(actor):
                self.service.suppress_untrusted_actor(claim)
                return 'skipped'
            if repository.read_claim(claim) != metadata:
                return 'skipped'
        except NotificationError:
            # Includes a corrupt subscription before prepare can record its
            # send attempt. The original ledger consumes a bounded failed
            # attempt and persists deterministic backoff on this same lease.
            repository.finish(claim, 'failed')
            _LOG.warning('notification_prepare_unavailable')
            return 'failed'
        try:
            outcome = self.transport.send(material)
        except (NotificationError, OSError):
            outcome = 'failed'
        except Exception:
            # A programming failure is visible, with no provider response or
            # subscription included in logs; still release its current lease.
            repository.finish(claim, 'failed')
            _LOG.error('notification_transport_error')
            raise
        if type(outcome) is not str or outcome not in ('accepted', 'gone', 'failed'):
            outcome = 'failed'
        finalized = repository.finish(claim, outcome)
        return outcome if finalized else 'skipped'

    def tick(self, *, limit=MAX_BATCH):
        if type(limit) is not int or not 1 <= limit <= MAX_BATCH:
            raise NotificationError('invalid_notification_limit')
        try:
            self._project(limit)
            claims = self.service.repository.claim(limit=limit)
            sent = 0
            for claim in claims:
                try:
                    sent += self.deliver(claim) == 'accepted'
                except NotificationError:
                    # A damaged record/store operation cannot grant a send or
                    # starve other already claimed candidates in this batch.
                    _LOG.warning('notification_delivery_unavailable')
            return NotificationTickResult(len(claims), sent)
        except Exception:
            _LOG.error('notification_tick_error')
            raise
