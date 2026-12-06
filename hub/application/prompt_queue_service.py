"""Authenticated prompt management without node I/O or implicit replay."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
import sqlite3
import re
import time

from fleet_core.prompt_queue import (FRESHNESS_S, QueueError, parse_submission,
                                     parse_mutation, validate_token)
from hub.domain.prompt_queue import queue_scope, completion_evidence, target_digest_from_session


class PromptQueueService:
    def __init__(self, repository, sessions, supervisor, observations, *, results=None,
                 authorize=None, clock=time.time):
        self.repository, self.sessions, self.supervisor = repository, sessions, supervisor
        self.telemetry = repository.telemetry
        self.observations, self.results = observations, results
        self.authorize = authorize or (lambda actor: bool(actor))
        self.clock = clock

    def _row(self, session_id):
        try:
            row = self.sessions.session_repo.get_session(session_id)
            if not row:
                raise QueueError('session_not_found',404)
            return {**row, 'capabilities': self.sessions.session_repo.get_capabilities(session_id)}
        except QueueError:
            raise
        except Exception:
            raise QueueError('queue_unavailable',503) from None

    @staticmethod
    def _admission_error(exc):
        code = getattr(exc, 'code', '')
        status = getattr(exc, 'status', 0)
        if (isinstance(code, str) and code in {
                'provider_account_forbidden', 'provider_account_not_ready',
                'provider_accounts_unavailable', 'tasks_unavailable',
                'native_session_unbound'}
                and status in {403, 409, 503}):
            return QueueError(code, status)
        return QueueError('queue_unavailable', 503)

    def _account_binding(self, row, actor, *, connection=None,
                         task_connection=None, supervisor_connection=None):
        if connection is not None and supervisor_connection is not None:
            raise QueueError('queue_unavailable', 503)
        if row.get('agent_family') != 'agy':
            return None
        split_handles = task_connection is not None or supervisor_connection is not None
        provider_connection = supervisor_connection if supervisor_connection is not None else connection
        # Source-fenced admission cannot fall back to a legacy callback that
        # drops T or opens S while T is already held. Ordinary Q keeps its
        # current SessionService callback and enters no Task resource.
        if task_connection is not None and (provider_connection is None or provider_connection is task_connection):
            raise QueueError('queue_unavailable', 503)
        checker = getattr(self.sessions,
            'account_admission' if split_handles else '_check_personal_account', None)
        if not callable(checker):
            raise QueueError('native_session_unbound', 409)
        try:
            if split_handles:
                binding = checker(row, actor, task_connection=task_connection,
                                  supervisor_connection=provider_connection)
            else:
                binding = checker(row, actor, connection=connection) if connection is not None else checker(row, actor)
        except Exception as exc:
            raise self._admission_error(exc) from None
        required = {'machine_id', 'session_id', 'attempt_id', 'owner_id', 'provider_account_id'}
        if not isinstance(binding, Mapping) or not required.issubset(binding):
            raise QueueError('native_session_unbound', 409)
        for key in ('machine_id', 'session_id', 'attempt_id', 'owner_id'):
            if not isinstance(binding[key], str) or not 1 <= len(binding[key]) <= 512:
                raise QueueError('native_session_unbound', 409)
        if any(binding[key] != row.get(key) for key in ('machine_id', 'session_id', 'attempt_id')):
            raise QueueError('native_session_unbound', 409)
        if binding['owner_id'] != actor:
            raise QueueError('provider_account_forbidden', 403)
        account = binding['provider_account_id']
        if (not isinstance(account, str)
                or not re.fullmatch(r'pa_[a-f0-9]{32}', account)):
            raise QueueError('native_session_unbound', 409)
        # The original Task account owns the launch. A machine observation
        # proves the runtime identity, but cannot replace that account grant.
        observed_account = row.get('provider_account_id')
        if account != observed_account:
            raise QueueError('queue_target_changed', 409)
        return binding

    def _observed_row(self, row):
        try:
            observed = self.observations.get(row['session_id'])
        except Exception:
            # Observation storage is part of the admission authority. A
            # transient/corrupt store must never become a generic HTTP 500 or
            # silently fall back to browser/session metadata.
            raise QueueError('queue_unavailable', 503) from None
        caps = set(row.get('capabilities',[])) - {'queued_followup_v1'}
        merged = {**row, 'fresh':False}
        if observed is not None and all(observed.get(key) == row.get(key) for key in
                ('machine_id','session_id','attempt_id','process_group_id')):
            # The supervisor-authenticated observation owns these opaque native
            # facts; browser input and retained transcript metadata never do.
            for key in ('workspace_registration_identity','provider_account_id',
                        'native_binding_revision','node_boot_id','native_identity_state'):
                merged[key] = observed[key]
            age = self.clock() - observed['received_s']
            merged['fresh'] = 0 <= age <= FRESHNESS_S
            merged['queue_observation'] = observed
            if observed['queued_followup_v1']:
                caps.add('queued_followup_v1')
            merged['current_state'] = ('running' if observed['state']=='busy' else
                                       'completed' if observed['state']=='idle' and observed['end_observed'] else 'unknown')
        merged['capabilities'] = sorted(caps)
        return merged

    def read_context(self, session_id, actor, *, connection=None):
        row = self._observed_row(self._row(session_id))
        try:
            can_control = bool(self.authorize(actor))
        except Exception:
            raise QueueError('queue_unavailable',503) from None
        # Existing operator authentication owns read visibility. An inactive
        # background submitter can still be reconciled, but cannot promote.
        scope = queue_scope(row, actor=actor, can_read=True,
            can_control=can_control,
            available='append_user_turn' in self.supervisor.available_actions())
        try:
            self._account_binding(row, actor, connection=connection)
        except QueueError as exc:
            # Retained token recovery and operational cancellation remain
            # available. A lost account grant only disables new native use.
            row['_account_error'] = exc
            scope = replace(scope, can_read=exc.code == 'provider_account_not_ready',
                            can_enqueue=False, reason_code=exc.code)
        return row, scope

    @staticmethod
    def _inbox_page(occurrences=(), resolutions=(), *, watermark='queue:0', status='partial', warning='source_unavailable'):
        from hub.domain.workbench_inbox import InboxObservationPage
        return InboxObservationPage(tuple(occurrences), tuple(resolutions), None, watermark,
                                    status, warning)

    def _inbox_grant(self, actor, candidate, connection):
        """Recheck operator/session/account admission from current authorities."""
        from hub.domain.workbench_inbox import InboxError
        from hub.infrastructure.prompt_queue_read_context import read_context
        try:
            if not self.authorize(actor):
                return False
            row = self.sessions.inbox_read_context(candidate.session_id, actor)
            scope = read_context(connection, self, row, actor)
        except Exception as exc:
            if getattr(exc, 'status', 503) in {403, 404, 409}:
                return False
            raise InboxError('inbox_source_unavailable', 503) from None
        return bool(scope.can_read and scope.can_control
                    and not row.get('native_identity_revoked') and not row.get('quarantined')
                    and row.get('session_id') == candidate.session_id
                    and row.get('machine_id') == candidate.machine_id
                    and row.get('attempt_id') == candidate.attempt_id
                    and scope.target_digest == candidate.target_digest
                    and candidate.occurrence.owner_id == actor)

    def observe_inbox(self, actor, *, after_cursor=None, limit=32):
        """Return fresh, owner-scoped queue unknown metadata only."""
        from hub.domain.workbench_inbox import InboxError, InboxObservationPage, validate_actor
        try:
            validate_actor(actor)
            if not self.authorize(actor):
                return self._inbox_page(warning='authorization_unavailable')
            with self.repository.inbox_read() as connection:
                batch = self.repository.observe_inbox(actor, after_cursor=after_cursor,
                                                      limit=limit, connection=connection)
                occurrences, warning = [], batch.warning_code
                partial = batch.source_status != 'ok'
                for candidate in batch.candidates:
                    if self._inbox_grant(actor, candidate, connection):
                        occurrences.append(candidate.occurrence)
                    else:
                        # A checker outage and revocation both suppress the
                        # occurrence; neither can preserve cached evidence.
                        partial = True
                        warning = warning or 'authorization_unavailable'
                return InboxObservationPage(tuple(occurrences), (), batch.next_scan_cursor,
                    batch.snapshot_watermark, 'partial' if partial else 'ok', warning)
        except InboxError as exc:
            if exc.code in {'invalid_inbox_cursor', 'invalid_inbox_limit', 'invalid_inbox_actor'}:
                raise QueueError('invalid_cursor', 400) from None
            warning = 'source_unavailable' if exc.code == 'inbox_source_unavailable' else 'evidence_unavailable'
            return self._inbox_page(warning=warning)
        except Exception:
            return self._inbox_page(warning='authorization_unavailable')

    def authorize_inbox_item(self, actor, occurrence):
        from hub.domain.workbench_inbox import InboxError
        try:
            with self.repository.inbox_read() as connection:
                inspected = self.repository.inspect_inbox(actor, occurrence, connection=connection)
                if inspected.source_status != 'ok':
                    raise InboxError('inbox_source_unavailable', 503)
                return bool(inspected.candidate is not None
                            and self._inbox_grant(actor, inspected.candidate, connection))
        except InboxError:
            raise
        except Exception:
            raise InboxError('inbox_source_unavailable', 503) from None

    def inspect_inbox_occurrence(self, actor, occurrence):
        from hub.domain.workbench_inbox import InboxError, InboxObservationPage, validate_actor
        try:
            validate_actor(actor)
            with self.repository.inbox_read() as connection:
                inspected = self.repository.inspect_inbox(actor, occurrence, connection=connection)
                if inspected.source_status != 'ok':
                    return InboxObservationPage((), (), None, inspected.snapshot_watermark,
                                                'partial', inspected.warning_code or 'evidence_unavailable')
                if inspected.candidate is None:
                    return InboxObservationPage((), (), None, inspected.snapshot_watermark, 'ok', None)
                if not self._inbox_grant(actor, inspected.candidate, connection):
                    return InboxObservationPage((), (), None, inspected.snapshot_watermark,
                                                'partial', 'authorization_unavailable')
                resolutions = (inspected.resolution,) if inspected.resolution is not None else ()
                occurrences = () if resolutions else (inspected.candidate.occurrence,)
                return InboxObservationPage(occurrences, resolutions, None,
                                            inspected.snapshot_watermark, 'ok', None)
        except InboxError as exc:
            warning = 'source_unavailable' if exc.code == 'inbox_source_unavailable' else 'evidence_unavailable'
            return self._inbox_page(warning=warning)
        except Exception:
            return self._inbox_page(warning='authorization_unavailable')

    # Match the source observer protocol used by WorkbenchInboxService.
    observe = observe_inbox
    authorize_item = authorize_inbox_item
    inspect_occurrence = inspect_inbox_occurrence

    def project_capability(self, row):
        try:
            observed = self._observed_row(row)
            # ``supported`` describes the verified protocol and native
            # binding. ``available`` additionally includes current policy,
            # Supervisor action availability and freshness. Do not conflate a
            # temporarily disabled action set with a node that cannot ever
            # participate in this queue family.
            protocol_scope = queue_scope(observed, actor='', can_read=True,
                can_control=True, available=True)
            policy_scope = queue_scope(observed, actor='', can_read=True,
                can_control=True,
                available='append_user_turn' in self.supervisor.available_actions())
            supported = protocol_scope.reason_code not in {
                'queue_unsupported', 'native_session_unbound', 'queue_target_changed',
                'control_unavailable', 'queue_key_unavailable', 'queue_unavailable'}
            return {'supported':supported, 'available':bool(policy_scope.can_enqueue),
                    'reason_code':policy_scope.reason_code, 'schema_version':1}
        except Exception:
            return {'supported':False,'available':False,'reason_code':'queue_unavailable','schema_version':1}

    def submit(self, session_id, raw, actor):
        value = parse_submission(raw)
        row,scope = self.read_context(session_id,actor)
        if row.get('_account_error') is not None:
            if not scope.can_read:
                raise row['_account_error']
            # The repository validates the original content digest on replay.
            # A lookup here gates fresh tokens without creating a new item.
            self._recover_or_raise(scope, row['_account_error'], client_token=value.client_token)
        return self.repository.submit(scope,value)

    def mutate(self, session_id, raw, actor):
        value = parse_mutation(raw)
        row,scope = self.read_context(session_id,actor)
        if row.get('_account_error') is not None:
            if not scope.can_read:
                raise row['_account_error']
            if value.action['type'] != 'cancel':
                self._recover_or_raise(scope, row['_account_error'], request_id=value.request_id)
                # Receipt replay still validates the immutable request digest;
                # this scope cannot authorize a new mutation in any race.
                scope = replace(scope, can_control=False)
        return self.repository.mutate(scope,value)

    def _recover_or_raise(self, scope, error, **token):
        try:
            return self.repository.find_operation(scope, **token)
        except QueueError as exc:
            if exc.code != 'queue_operation_not_found':
                raise
            raise error from None

    def snapshot(self, session_id, actor):
        _,scope = self.read_context(session_id,actor)
        return self.repository.snapshot(scope)

    def find_operation(self, session_id, raw, actor):
        if not isinstance(raw,Mapping) or set(raw) not in ({'client_token'},{'request_id'}):
            raise QueueError('invalid_queue_action',400)
        key = next(iter(raw)); value = validate_token(raw[key])
        _,scope = self.read_context(session_id,actor)
        result = self.repository.find_operation(scope,**{key:value})
        from hub.application.prompt_queue_telemetry import record
        record(self.telemetry, 'increment', 'recovered_operation')
        return result

    def history(self, session_id, actor, *, limit=20, before=None):
        _,scope = self.read_context(session_id,actor)
        return self.repository.history(scope,limit=limit,before=before)

    def events(self, session_id, actor, *, after=None, limit=100):
        _,scope = self.read_context(session_id,actor)
        return self.repository.events(scope,after=after,limit=limit)

    def ingest_observations(self, machine, raw):
        from fleet_core.prompt_queue_node import validate_queue_observations
        try:
            values = validate_queue_observations(raw)
        except (ValueError,TypeError):
            raise QueueError('invalid_queue_observations',400) from None
        # Reject an entire malformed batch before touching the queue database.
        for value in values:
            if value['machine_id'] != machine:
                raise QueueError('machine_mismatch',403)
            row = self._row(value['session_id'])
            if not row.get('managed') or any(row.get(key)!=value[key] for key in
                    ('machine_id','attempt_id','process_group_id')):
                raise QueueError('queue_target_changed',409)
        try:
            self.observations.put(machine,values)
        except (sqlite3.Error,OSError):
            raise QueueError('queue_unavailable',503) from None

    def read_evidence(self, session_id, actor):
        row,scope = self.read_context(session_id,actor)
        active = self.repository.active_binding(session_id)
        command = (self.observations.commands.find_command(active['command_id']) if active
                   else self.observations.latest_command(session_id,scope.attempt_id))
        if command is not None:
            command = {**command, 'machine_id':command['machine']}
        result = None
        if command is not None and self.results is not None:
            result = self.results.get(session_id,command['command_id'])
        evidence_row=row
        completion=result.get('completion') if result else None
        if isinstance(completion,Mapping) and completion.get('node_boot_id') != row.get('node_boot_id'):
            prior=self.observations.binding_for_boot(session_id,completion.get('node_boot_id'))
            if prior is not None and prior['queued_followup_v1'] and all(prior.get(key)==row.get(key) for key in (
                    'machine_id','session_id','attempt_id','process_group_id','provider_account_id',
                    'workspace_registration_identity','native_binding_revision')):
                # Historical machine-authenticated binding proves the old
                # generation; the CURRENT observation still owns freshness.
                evidence_row={**row,'node_boot_id':prior['node_boot_id']}
        evidence = completion_evidence(evidence_row,command,result,fresh=row['fresh'],target_digest=scope.target_digest)
        if evidence.execution in {'succeeded','failed','rejected'}:
            self.observations.record_completion(scope,evidence)
            if (evidence.execution in {'failed','rejected'} and row['fresh']
                    and row.get('current_state') == 'completed'
                    and self.observations.completion_acknowledged(evidence.command_id,scope.target_digest)):
                evidence=replace(evidence,execution='idle',reason_code='')
        return scope,evidence

    def issue(self, conn, scope, text, item_id, *, task_connection=None):
        # This executes inside the command writer transaction, after the
        # dispatcher sample. Recheck the original Task owner/account just
        # before issuing a command; cross-store failures roll promotion back.
        row = self._observed_row(self._row(scope.session_id))
        if task_connection is None:
            self._account_binding(row, scope.actor, connection=conn)
        else:
            self._account_binding(row, scope.actor, task_connection=task_connection,
                                  supervisor_connection=conn)
        if (any(row.get(key) != getattr(scope, key) for key in ('machine_id', 'session_id', 'attempt_id'))
                or target_digest_from_session(row) != scope.target_digest):
            raise QueueError('queue_target_changed', 409)
        return self.supervisor.enqueue(scope.machine_id,scope.session_id,scope.attempt_id,
            'append_user_turn','queued_followup',payload={'text':text},
            idempotency_key='prompt-queue:'+item_id,connection=conn,queue_item_id=item_id)
