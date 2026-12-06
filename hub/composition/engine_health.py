"""Independent health assembly over explicitly injected original authorities."""
from __future__ import annotations

import time
from types import MappingProxyType

from hub.application.engine_health_accounts import EngineProviderAccountAuthority
from hub.application.engine_health_routing import EngineHealthRoutingAdapter
from hub.domain.capability import MAX_CANDIDATES, digest, identifier
from hub.domain.capability_routing import RegisteredCapabilityRoute
from hub.infrastructure.capability_repository import CapabilityRepository
from hub.infrastructure.engine_health_repository import (
    EngineHealthRepository,
    EngineHealthStoreError,
)

_GATES = ('reporting', 'migration', 'routing', 'explain')


class RegisteredEngineHealthExplanation:
    """Resolve only original registered requirements, never request candidates."""
    def __init__(self, routing, *, registrations, families, clock):
        if (type(registrations) is not tuple or len(registrations) > MAX_CANDIDATES
                or type(families) is not tuple or len(families) > MAX_CANDIDATES):
            raise ValueError('invalid_engine_health_registration')
        routes = {}
        for route in registrations:
            if type(route) is not RegisteredCapabilityRoute:
                continue
            key = (route.owner_id, route.workspace_id, route.definition_digest, route.step_key)
            if key in routes:
                raise ValueError('duplicate_engine_health_registration')
            routes[key] = route
        selected, seen = {}, set()
        for row in families:
            if type(row) is not tuple or len(row) != 5:
                raise ValueError('invalid_engine_health_registration')
            owner, workspace, definition, step, family = row
            for value in (owner, workspace, step):
                identifier(value)
            digest(definition)
            if family != 'agy':
                raise ValueError('invalid_engine_health_registration')
            key = owner, workspace, definition, step
            if key in seen:
                raise ValueError('duplicate_engine_health_registration')
            seen.add(key)
            if key in routes:
                selected[key] = routes[key], family
        self.routing, self.clock = routing, clock
        self._registrations = MappingProxyType(selected)

    def explain(self, owner, workspace, definition_digest, step_key):
        key = owner, workspace, definition_digest, step_key
        registration = self._registrations.get(key)
        if registration is None:
            raise EngineHealthStoreError('engine_health_registration_missing')
        route, family = registration
        return self.routing.explain(route.selection, family, now=self.clock())


def wire_engine_health(app, config, dependencies):
    """Publish explicit services; the shared root owns HTTP registration.

    Defaults perform no I/O. Reporting does not migrate or route; migration
    does not enable reporting; explanation never opens an admission writer.
    """
    gates = {name: getattr(config, f'platform_engine_health_{name}_enabled', False) for name in _GATES}
    if any(type(value) is not bool for value in gates.values()):
        raise ValueError('invalid_engine_health_gate')
    if not any(gates.values()):
        return None
    if (getattr(config, 'platform_enabled', False) is not True
            or getattr(config, 'platform_workflows_enabled', False) is not True
            or any(gates[name] for name in ('migration', 'routing', 'explain'))
            and getattr(config, 'platform_capability_routing_enabled', False) is not True):
        raise ValueError('engine_health_gate_dependencies')
    fleet = app.extensions['fleet']
    repositories, services = fleet['repositories'], fleet['services']
    capabilities = repositories.get('capabilities')
    if (type(capabilities) is not CapabilityRepository
            or capabilities.workflows is not repositories.get('workflows')):
        raise ValueError('engine_health_authority_missing')
    repository = dependencies.get('engine_health')
    if repository is None:
        repository = EngineHealthRepository(capabilities, boot_id=capabilities.boot_id)
    if type(repository) is not EngineHealthRepository or repository.capabilities is not capabilities:
        raise ValueError('engine_health_authority_conflict')
    clock = dependencies.get('workflow_clock', fleet.get('capability_clock', time.time))
    if not callable(clock):
        raise TypeError('invalid_engine_health_clock')
    if gates['migration']:
        repository.migrate(enabled=True, backup_root=getattr(config, 'platform_engine_health_backup_root', None),
            artifact_root=getattr(config, 'platform_artifact_root', None))
    routing = explanation = None
    if gates['routing'] or gates['explain']:
        repository.validate_read()
        accounts = EngineProviderAccountAuthority(services.get('provider_accounts'),
            mappings=dependencies.get('engine_health_account_mappings', ()))
        routing = EngineHealthRoutingAdapter(repository, accounts=accounts)
        if gates['explain']:
            explanation = RegisteredEngineHealthExplanation(routing,
                registrations=dependencies.get('workflow_steps', ()),
                families=dependencies.get('engine_health_route_families', ()), clock=clock)
    repositories['engine_health'] = repository
    fleet['engine_health_clock'] = clock
    if gates['routing']:
        services['engine_health_routing'] = routing
        admission = services.get('capability_admission')
        if admission is not None:
            from hub.infrastructure.engine_health_workflow import EngineHealthWorkflowAdmission

            narrowed = EngineHealthWorkflowAdmission(admission, routing,
                families=dependencies.get('engine_health_route_families', ()))
            services['capability_admission'] = narrowed
            services['workflow_coordinator'].capability_admission = narrowed
    if gates['explain']:
        services['engine_health_explain'] = explanation
    for name, enabled in gates.items():
        app.config[f'PLATFORM_ENGINE_HEALTH_{name.upper()}_ENABLED'] = enabled
    return repository
