"""Authenticated prompt management without node I/O or implicit replay."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
import sqlite3
import time

from fleet_core.prompt_queue import (FRESHNESS_S, QueueError, parse_submission,
                                     parse_mutation, validate_token)
from hub.domain.prompt_queue import queue_scope, completion_evidence


class PromptQueueService:
    def __init__(self, repository, sessions, supervisor, observations, *, results=None,
                 authorize=None, clock=time.time):
        self.repository, self.sessions, self.supervisor = repository, sessions, supervisor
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

    def read_context(self, session_id, actor):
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
        return row, scope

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
        _,scope = self.read_context(session_id,actor)
        return self.repository.submit(scope,value)

    def mutate(self, session_id, raw, actor):
        value = parse_mutation(raw)
        _,scope = self.read_context(session_id,actor)
        return self.repository.mutate(scope,value)

    def snapshot(self, session_id, actor):
        _,scope = self.read_context(session_id,actor)
        return self.repository.snapshot(scope)

    def find_operation(self, session_id, raw, actor):
        if not isinstance(raw,Mapping) or set(raw) not in ({'client_token'},{'request_id'}):
            raise QueueError('invalid_queue_action',400)
        key = next(iter(raw)); value = validate_token(raw[key])
        _,scope = self.read_context(session_id,actor)
        return self.repository.find_operation(scope,**{key:value})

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

    def issue(self, conn, scope, text, item_id):
        return self.supervisor.enqueue(scope.machine_id,scope.session_id,scope.attempt_id,
            'append_user_turn','queued_followup',payload={'text':text},
            idempotency_key='prompt-queue:'+item_id,connection=conn,queue_item_id=item_id)
