"""Narrow original Workflow admission without a second execution authority.

Provider-account fences always precede the original platform writer. Existing
input transfer, capability reservation and dispatch journals remain authoritative.
"""
from __future__ import annotations

from contextlib import nullcontext
from types import MappingProxyType

from fleet_core.engine_health import _family
from hub.application.engine_health_routing import (
    EngineHealthRoutingAdapter,
    _transaction_fence,
)
from hub.domain.artifact_receive import artifact_inputs
from hub.domain.capability import MAX_CANDIDATES, CapabilityStoreError, digest, identifier, integer, timestamp
from hub.domain.capability_routing import RegisteredCapabilityRoute
from hub.domain.workflow_contract_types import ResolvedContract
from hub.domain.workflow_records import CoordinatorClaim
from hub.infrastructure.capability_workflow import CapabilityWorkflowAdmission
from hub.infrastructure.engine_health_repository import EngineHealthStoreError


class _ProposalChanged(Exception):
    pass


class EngineHealthWorkflowAdmission:
    """An explicitly installed narrowing adapter around the original admission."""

    def __init__(self, original, routing, *, families):
        if (type(original) is not CapabilityWorkflowAdmission
                or type(routing) is not EngineHealthRoutingAdapter
                or routing.repository.capabilities is not original.capabilities):
            raise ValueError('engine_health_workflow_authority_conflict')
        if type(families) is not tuple or len(families) > MAX_CANDIDATES:
            raise ValueError('invalid_engine_health_registration')
        registered = {}
        for row in families:
            if type(row) is not tuple or len(row) != 5:
                raise ValueError('invalid_engine_health_registration')
            owner, workspace, definition, step, family = row
            for value in (owner, workspace, step):
                identifier(value)
            digest(definition)
            _family(family)
            key = owner, workspace, definition, step
            if key in registered:
                raise ValueError('duplicate_engine_health_registration')
            registered[key] = family
        self.original, self.routing = original, routing
        self.families = MappingProxyType(registered)

    @staticmethod
    def _matches(step, resolved):
        if step['resolved_snapshot'] is not None and (
                bytes(step['resolved_snapshot']), step['resolved_digest']) != (resolved.snapshot, resolved.digest):
            raise CapabilityStoreError('registration_conflict')

    def advance(self, claim, *, expected_revision, generation, resolved, registration, now):
        now = timestamp(now)
        integer(expected_revision, minimum=1)
        integer(generation, minimum=1)
        if (type(claim) is not CoordinatorClaim or type(resolved) is not ResolvedContract
                or type(registration) is not RegisteredCapabilityRoute
                or (claim.owner_id, claim.workspace_id) != (registration.owner_id, registration.workspace_id)):
            raise CapabilityStoreError('registration_conflict')
        family = self.families.get((registration.owner_id, registration.workspace_id,
            registration.definition_digest, registration.step_key))
        if family is None:
            raise EngineHealthStoreError('engine_health_registration_missing')
        original, routing = self.original, self.routing
        nodes = original._eligible(registration, resolved)
        has_inputs = bool(artifact_inputs(resolved))
        if has_inputs:
            original.inputs.validate_inputs(resolved)
        context = dict(expected_revision=expected_revision, generation=generation,
            resolved=resolved, registration=registration, now=now)
        with routing.repository.read() as connection:
            _, step, requirements = original._context(connection, claim, **context)
            self._matches(step, resolved)
            unresolved = step['resolved_snapshot'] is None
        if unresolved and not has_inputs:
            # Freezing a verified contract creates neither a command nor a
            # reservation. Final execution still requires the health fence.
            with original.capabilities._transaction() as connection:
                workflow, step, requirements = original._context(connection, claim, **context)
                self._matches(step, resolved)
                original._freeze(connection, claim, workflow, step, resolved, requirements,
                    nodes, expected_revision, generation, now)
            return
        if unresolved:
            self._prepare_inputs(claim, context, requirements, family, nodes)
            return

        def prepare(connection, node):
            original._context(connection, claim, **context)
            return original._prepare(connection, claim, resolved, node, expected_revision, generation, now)

        # No platform writer is held here. The router acquires the original
        # account fence, then reopens the one platform admission transaction.
        routing.admit(claim, step_key=resolved.step_key, generation=generation,
            expected_revision=expected_revision, requirements=requirements, family=family,
            reserve_tokens=registration.reserve_tokens, reserve_requests=registration.reserve_requests,
            now=now, eligible_nodes=nodes, prepare=prepare if has_inputs else None)

    def _prepare_inputs(self, claim, context, requirements, family, nodes):
        original, routing = self.original, self.routing
        now = context['now']
        for _attempt in range(3):
            with routing.repository.read() as reader:
                _, step, _ = original._context(reader, claim, **context)
                self._matches(step, context['resolved'])
                proposal = routing._explain(reader, requirements, family, now=now,
                    node_id=step['target_key'], eligible_nodes=nodes).selected
            scope = routing.accounts.admission(proposal.account) if proposal is not None else nullcontext(None)
            try:
                with scope as current:
                    if proposal is not None:
                        routing._check_account(current, proposal, expected=False)
                    with original.capabilities._transaction() as connection:
                        with _transaction_fence(connection) as transaction_ok:
                            workflow, step, _ = original._context(connection, claim, **context)
                            self._matches(step, context['resolved'])
                            fresh = routing._explain(connection, requirements, family, now=now,
                                node_id=step['target_key'], eligible_nodes=nodes).selected
                            if fresh != proposal:
                                raise _ProposalChanged
                            if fresh is None:
                                original.capabilities.workflows.defer_admission(claim,
                                    expected_revision=context['expected_revision'], reason_code='capability_unavailable',
                                    step_key=context['resolved'].step_key, now=now, connection=connection)
                                return
                            routing._check_account(current, fresh, expected=False, transaction_ok=transaction_ok)
                            original.capabilities.workflows._validate_resolved(workflow, claim,
                                context['resolved'].step_key, context['resolved'],
                                contract_snapshot=bytes(step['contract_snapshot']))
                            original._prepare(connection, claim, context['resolved'], fresh.health.node_id,
                                context['expected_revision'], context['generation'], now)
                            routing._check_account(current, fresh, expected=False, transaction_ok=transaction_ok)
                            return
            except _ProposalChanged:
                continue
        raise EngineHealthStoreError('engine_health_proposal_changed')
