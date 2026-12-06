"""Fresh source-authorized GET receipt verification, without business replay."""
from __future__ import annotations

import re

from hub.domain.workbench import WorkbenchError, actor_scope
from hub.infrastructure import workbench_receipts as storage
from hub.infrastructure.prompt_queue_read_context import read_context as queue_read_context

_PROTOCOLS = {'platform_turn': 'platform', 'native_message': 'native',
    'native_queue_submission': 'native', 'native_queue_mutation': 'native'}
_DIGEST = re.compile(r'[a-f0-9]{64}\Z')


class WorkbenchReceiptService:
    def __init__(self, *, codec, platform=None, sessions=None, queue=None,
                 actor_authorized=None, native_authorized=None):
        self.codec, self.platform, self.sessions, self.queue = codec, platform, sessions, queue
        self.actor_authorized = actor_authorized or (lambda actor: False)
        self.native_authorized = native_authorized or (lambda actor: False)

    def _actor(self, actor, kind):
        actor_scope(actor)
        try:
            active = self.actor_authorized(actor)
            native = self.native_authorized(actor) if kind == 'native' else True
        except Exception:
            raise storage.unavailable() from None
        if active is not True or native is not True:
            raise WorkbenchError('forbidden', 403)

    def _native(self, actor, session_id):
        if self.sessions is None:
            raise storage.unavailable()
        try:
            return self.sessions.inbox_read_context(session_id, actor)
        except Exception as exc:
            if getattr(exc, 'status', 503) in {403, 404, 409}:
                raise storage.not_found() from None
            raise storage.unavailable() from None

    def _queue(self, actor, session_id, native, connection, proof=None):
        if self.queue is None:
            raise storage.unavailable()
        try:
            scope = queue_read_context(connection, self.queue, native, actor)
            if not scope.can_read or not scope.can_control or scope.actor != actor or scope.session_id != session_id:
                raise storage.not_found()
            if proof is not None and (scope.machine_id != proof.machine_id or scope.attempt_id != proof.attempt_id
                                      or scope.target_digest != proof.target_digest):
                raise storage.not_found()
            return scope
        except WorkbenchError:
            raise
        except Exception as exc:
            if getattr(exc, 'status', 503) in {403, 404, 409}:
                raise storage.not_found() from None
            raise storage.unavailable() from None

    def get(self, actor, ref, *, kind, protocol, token_digest):
        # All externally controlled syntax is validated before any callbacks or
        # source I/O. No caller digest becomes proof merely by being echoed.
        if (not isinstance(kind, str) or kind not in {'platform', 'native'}
                or not isinstance(protocol, str) or _PROTOCOLS.get(protocol) != kind
                or not isinstance(token_digest, str) or _DIGEST.fullmatch(token_digest) is None):
            raise WorkbenchError('invalid_receipt_query')
        session_id = self.codec.decode_ref(actor, kind, ref)
        self._actor(actor, kind)
        try:
            if protocol == 'platform_turn':
                if self.platform is None:
                    raise storage.unavailable()
                with storage.read(self.platform.db_path) as connection:
                    proof = storage.platform_receipt(connection, actor, session_id, token_digest)
                with storage.read(self.platform.db_path) as connection:
                    storage.platform_authority(connection, actor, session_id)
            else:
                original = self._native(actor, session_id)
                queue_protocol = protocol in {'native_queue_submission', 'native_queue_mutation'}
                repository = (getattr(self.queue, 'repository', None) if queue_protocol
                    else getattr(getattr(self.sessions, 'supervisor', None), '_repository', None))
                if repository is None:
                    raise storage.unavailable()
                with storage.read(repository.db_path) as connection:
                    if queue_protocol:
                        before = self._queue(actor, session_id, original, connection)
                        proof = (storage.queue_submission_receipt(connection, actor, session_id, token_digest)
                            if protocol == 'native_queue_submission' else
                            storage.queue_mutation_receipt(connection, actor, session_id, token_digest))
                    else:
                        proof = storage.native_message_receipt(connection, actor, session_id, token_digest)
                row = self._native(actor, session_id)
                if queue_protocol:
                    # A separate source snapshot observes revocation, account
                    # changes and boot retirement committed after the proof read.
                    with storage.read(repository.db_path) as connection:
                        after = self._queue(actor, session_id, row, connection,
                            proof if protocol == 'native_queue_submission' else None)
                    if any(getattr(before, key) != getattr(after, key)
                           for key in ('machine_id', 'attempt_id', 'target_digest')):
                        raise storage.not_found()
                if (any(original.get(key) != row.get(key) for key in ('machine_id', 'attempt_id'))
                        or (protocol != 'native_queue_mutation' and (
                            row.get('machine_id') != proof.machine_id
                            or row.get('attempt_id') != proof.attempt_id))):
                    raise storage.not_found()
            self._actor(actor, kind)
            result = {'state': 'confirmed' if proof.accepted else 'rejected', 'accepted': proof.accepted,
                'kind': kind, 'protocol': protocol,
                'ref': {'kind': kind, 'id': ref}, 'token_digest': token_digest,
                'proof': {'algorithm': proof.algorithm, 'digest': proof.digest},
                'execution_state': proof.execution_state}
            if proof.proof_scope is not None:
                result['proof_scope'] = proof.proof_scope
            if not proof.accepted:
                result.update(http_status=proof.http_status, error_code=proof.error_code)
            return result
        except WorkbenchError:
            raise
        except Exception:
            raise storage.unavailable() from None
