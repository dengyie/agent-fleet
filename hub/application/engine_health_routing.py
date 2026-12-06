"""Health narrowing over original authority and one atomic Workflow writer.

The injected accounts port must independently prove a precise ready account.
There is intentionally no production provider/OAuth adapter or runtime wiring.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass

from fleet_core.engine_health import (
    MAX_CANDIDATES,
    EngineAccountBinding,
    EngineHealthCandidate,
    EngineHealthExclusion,
    EngineHealthExplanation,
    _family,
    _time,
    explain_engine_candidates,
)
from hub.domain.capability import (
    CandidateExclusion,
    CapabilityAdmission,
    CapabilityStoreError,
    SelectionRequirements,
    SelectionResult,
    identifier,
    integer,
)
from hub.domain.workflow_records import CoordinatorClaim
from hub.infrastructure.engine_health_repository import (
    EngineHealthRepository,
    EngineHealthRoute,
    EngineHealthStoreError,
)
from hub.infrastructure.platform_db import node_credential_is_current


@dataclass(frozen=True, slots=True)
class EngineHealthRoutingExplanation:
    health: EngineHealthExplanation
    routes: tuple[EngineHealthRoute, ...]

    @property
    def selected(self):
        return self.routes[0] if self.routes else None


class _RetryHealthRoute(Exception):
    pass


@contextmanager
def _transaction_fence(connection):
    """Account hooks cannot commit or roll back the original writer early."""
    denied = [False]

    def authorizer(action, _first, _second, _database, _trigger):
        if action == sqlite3.SQLITE_TRANSACTION:
            denied[0] = True
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    connection.set_authorizer(authorizer)
    try:
        yield lambda: not denied[0] and connection.in_transaction
        if denied[0] or not connection.in_transaction:
            raise EngineHealthStoreError('engine_health_transaction_changed')
    finally:
        connection.set_authorizer(None)


class EngineHealthRoutingAdapter:
    def __init__(self, repository: EngineHealthRepository, *, accounts=None):
        if type(repository) is not EngineHealthRepository:
            raise EngineHealthStoreError('invalid_engine_health_authority')
        self.repository = repository
        self.accounts = accounts

    def _account(self, owner, node, family, account_ref):
        binding = None if self.accounts is None else self.accounts.read_ready(owner, node, family, account_ref)
        if binding is not None and (type(binding) is not EngineAccountBinding or
                (binding.owner_id, binding.node_id, binding.family, binding.account_ref) !=
                (owner, node, family, account_ref)):
            raise EngineHealthStoreError('engine_account_changed')
        return binding

    def _explain(self, connection, requirements, family, *, now, node_id=None,
                 manual_target=None, acknowledge_unknown_quota=False, eligible_nodes=None):
        if type(requirements) is not SelectionRequirements:
            raise EngineHealthStoreError('invalid_engine_health_requirements')
        _family(family)
        now = _time(now)
        caps = self.repository.capabilities
        # Original owner/workspace/template/residency/capability policy runs
        # first. No rejected target reaches the account authority port.
        qualified = caps._qualified(connection, requirements, now=now, node_id=node_id,
            eligible_nodes=eligible_nodes)
        eligible = tuple(item for item in qualified if item.binding is not None)
        stored = self.repository._observations(connection, requirements.owner_id,
            tuple(item.candidate.policy.node_id for item in eligible), family)
        by_node = {}
        for item in stored:
            by_node.setdefault(item.node_id, []).append(item)
        exclusions, candidates, proofs = [], [], {}
        for item in qualified:
            candidate, binding = item.candidate, item.binding
            policy = candidate.policy
            if binding is None:
                exclusions.append(EngineHealthExclusion(policy.node_id, None, item.reason_code))
                continue
            facts = by_node.get(policy.node_id, ())
            if not facts:
                exclusions.append(EngineHealthExclusion(policy.node_id, None, 'engine_health_missing'))
                continue
            current_boot = self.repository.current_boot(connection, policy.owner_id, policy.node_id)
            for saved in facts:
                observation = saved.observation
                health = observation.health
                if (saved.hub_boot_id != self.repository.boot_id or not node_credential_is_current(connection,
                        owner=policy.owner_id, node=policy.node_id, fingerprint=saved.credential_fingerprint)):
                    exclusions.append(EngineHealthExclusion(policy.node_id, health.account_ref, 'engine_health_stale'))
                    continue
                account = self._account(policy.owner_id, policy.node_id, family, health.account_ref)
                candidates.append(EngineHealthCandidate(policy.owner_id, policy.node_id, family, health.account_ref,
                    current_boot, policy.priority, candidate.held_slots, min(policy.slot_limit, candidate.offer.slots),
                    account is not None, observation))
                proofs[(policy.node_id, health.account_ref)] = (binding, account, health.active_slots)
        if len(candidates) + len(exclusions) > MAX_CANDIDATES:
            raise EngineHealthStoreError('engine_health_candidate_limit')
        health = explain_engine_candidates(requirements.owner_id, family, tuple(candidates), now=now,
            manual_target=manual_target, acknowledge_unknown_quota=acknowledge_unknown_quota)
        combined = tuple(sorted((*health.exclusions, *exclusions),
            key=lambda item: (item.node_id or '', item.account_ref or '', item.reason_code)))
        explanation = EngineHealthExplanation(health.proposals, combined)
        routes = []
        for proposal in health.proposals:
            binding, account, active = proofs[(proposal.node_id, proposal.account_ref)]
            routes.append(EngineHealthRoute(proposal, account, binding, proposal.capacity - active))
        return EngineHealthRoutingExplanation(explanation, tuple(routes))

    def explain(self, requirements, family, *, now, manual_target=None, acknowledge_unknown_quota=False):
        with self.repository.read() as connection:
            return self._explain(connection, requirements, family, now=now, manual_target=manual_target,
                acknowledge_unknown_quota=acknowledge_unknown_quota)

    def _ready(self, connection, claim, step_key, generation, expected_revision, requirements, now):
        caps = self.repository.capabilities
        workflow = caps.workflows._fenced(connection, claim, now, expected_revision)
        caps.workflows._creation_open(connection, workflow)
        step = connection.execute('SELECT state,resolved_snapshot,resolved_digest,target_key FROM workflow_steps '
            'WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=? AND is_current=1',
            (claim.owner_id, claim.workflow_id, step_key, generation)).fetchone()
        if step is None or step['state'] not in {'ready', 'waiting_node'} or step['resolved_snapshot'] is None:
            raise EngineHealthStoreError('step_not_ready')
        caps._validate_requirements(workflow, step, claim, requirements)
        return step['target_key']

    @staticmethod
    def _check_account(current, route, *, expected, transaction_ok=None):
        actual = current()
        if actual != route.account or transaction_ok is not None and not transaction_ok():
            code = 'engine_health_proposal_changed' if expected else 'engine_account_changed'
            raise EngineHealthStoreError(code)

    def admit(self, claim, *, step_key, generation, expected_revision, requirements, family,
              reserve_tokens, reserve_requests, now, expected_proposal=None, manual_target=None,
              acknowledge_unknown_quota=False, eligible_nodes=None, prepare=None):
        identifier(step_key)
        integer(generation, minimum=1)
        integer(expected_revision, minimum=1)
        integer(reserve_tokens)
        integer(reserve_requests)
        _family(family)
        now = _time(now)
        if type(claim) is not CoordinatorClaim or type(requirements) is not SelectionRequirements:
            raise EngineHealthStoreError('invalid_engine_health_requirements')
        if (requirements.owner_id, requirements.workspace_id) != (claim.owner_id, claim.workspace_id):
            raise EngineHealthStoreError('requirements_conflict')
        if expected_proposal is not None and type(expected_proposal) is not EngineHealthRoute:
            raise EngineHealthStoreError('invalid_engine_health_route')
        caps = self.repository.capabilities
        original_args = {'step_key': step_key, 'generation': generation, 'expected_revision': expected_revision,
            'requirements': requirements, 'reserve_tokens': reserve_tokens, 'reserve_requests': reserve_requests, 'now': now}
        for _attempt in range(3):
            with self.repository.read() as reader:
                replay = self.repository.replay(reader, claim, step_key, generation)
                if replay is None:
                    node = self._ready(reader, claim, step_key, generation, expected_revision, requirements, now)
                    proposed = self._explain(reader, requirements, family, now=now, node_id=node,
                        manual_target=manual_target, acknowledge_unknown_quota=acknowledge_unknown_quota,
                        eligible_nodes=eligible_nodes).selected
                else:
                    proposed = None
            if replay is not None:
                if replay.health.family != family or expected_proposal is not None and replay != expected_proposal:
                    raise EngineHealthStoreError('engine_health_binding_conflict')
                with caps._transaction() as connection:
                    self.repository._require_schema(connection)
                    if self.repository.replay(connection, claim, step_key, generation) != replay:
                        raise EngineHealthStoreError('engine_health_binding_corrupt')
                    return caps.admit(claim, connection=connection, **original_args)
            if expected_proposal is not None and proposed != expected_proposal:
                raise EngineHealthStoreError('engine_health_proposal_changed')
            scope = self.accounts.admission(proposed.account) if proposed is not None else nullcontext(None)
            try:
                with scope as current:
                    if proposed is not None:
                        self._check_account(current, proposed, expected=expected_proposal is not None)
                    with caps._transaction() as connection:
                        self.repository._require_schema(connection)
                        with _transaction_fence(connection) as transaction_ok:
                            # Another process may have admitted this exact step
                            # while the outer account fence was acquired.
                            concurrent = self.repository.replay(connection, claim, step_key, generation)
                            if concurrent is not None:
                                if (concurrent.health.family != family or expected_proposal is not None
                                        and concurrent != expected_proposal):
                                    raise EngineHealthStoreError('engine_health_binding_conflict')
                                return caps.admit(claim, connection=connection, **original_args)
                            node = self._ready(connection, claim, step_key, generation, expected_revision, requirements, now)
                            fresh = self._explain(connection, requirements, family, now=now, node_id=node,
                                manual_target=manual_target, acknowledge_unknown_quota=acknowledge_unknown_quota,
                                eligible_nodes=eligible_nodes)
                            selected = fresh.selected
                            if expected_proposal is not None and selected != expected_proposal:
                                raise EngineHealthStoreError('engine_health_proposal_changed')
                            if selected is None:
                                caps.workflows.defer_admission(claim, expected_revision=expected_revision, step_key=step_key,
                                    reason_code='capability_unavailable', now=now, connection=connection)
                                excluded = tuple(CandidateExclusion(item.node_id, item.reason_code)
                                    for item in fresh.health.exclusions[:32])
                                return CapabilityAdmission(SelectionResult(None, excluded, len(fresh.health.exclusions)), None)
                            if selected != proposed:
                                raise _RetryHealthRoute
                            self._check_account(current, selected, expected=expected_proposal is not None, transaction_ok=transaction_ok)
                            if prepare is not None and prepare(connection, selected.health.node_id) is not True:
                                self._check_account(current, selected, expected=False, transaction_ok=transaction_ok)
                                return CapabilityAdmission(SelectionResult(selected.capability), None)
                            outcome = caps.admit(claim, connection=connection, eligible_nodes=(selected.health.node_id,),
                                expected_binding=selected.capability, capacity_limit=selected.admission_capacity, **original_args)
                            if outcome.intent is None:
                                raise EngineHealthStoreError('engine_health_proposal_changed')
                            self.repository._pin(connection, claim, step_key, generation, selected)
                            self._check_account(current, selected, expected=False, transaction_ok=transaction_ok)
                            return outcome
            except _RetryHealthRoute:
                continue
            except CapabilityStoreError as exc:
                if exc.code == 'binding_conflict':
                    raise EngineHealthStoreError('engine_health_proposal_changed') from exc
                raise
        raise EngineHealthStoreError('engine_health_proposal_changed')
