"""Expand explicitly trusted fixed presets into the original Workflow root."""
from __future__ import annotations

from dataclasses import dataclass

from hub.application.collaboration_execution import register_collaboration_execution
from hub.application.workflow_templates import WorkflowTemplateCatalog
from hub.domain.collaboration_workbench import validate_preset_definition
from hub.domain.workflow_contract_types import WorkflowDefinition
from hub.infrastructure.workflow_run_executor import RegisteredRunTarget


@dataclass(frozen=True, slots=True)
class CollaborationPresetTargets:
    definition: WorkflowDefinition
    targets: tuple[RegisteredRunTarget, ...]
    node_labels: tuple[str, ...] = ()

    def __post_init__(self):
        validate_preset_definition(self.definition)
        if (self.definition.template_id not in ('investigation-plan', 'implementation-test')
                or type(self.targets) is not tuple
                or len(self.targets) != len(self.definition.steps)
                or any(type(target) is not RegisteredRunTarget for target in self.targets)
                or type(self.node_labels) is not tuple
                or self.node_labels and len(self.node_labels) != len(self.targets)):
            raise ValueError('invalid collaboration preset targets')


def expand_collaboration_execution(config, dependencies, *, repository, artifacts,
                                   coding_delivery, test_execution, legacy_control, clock):
    """No discovery, model-selected target, new store or background worker."""
    specs = dependencies.get('collaboration_presets', ())
    if type(specs) is not tuple or len(specs) > 32:
        raise ValueError('invalid collaboration presets')
    if not specs:
        return dependencies
    if config.platform_collaboration_enabled is not True:
        raise ValueError('collaboration presets require collaboration gate')
    from hub.domain.workflow_identity import validate_reference

    registrations, seen = [], set()
    for spec in specs:
        if type(spec) is not CollaborationPresetTargets:
            raise ValueError('invalid collaboration preset')
        owner, workspace = spec.targets[0].owner_id, spec.targets[0].workspace_id
        for value in (owner, workspace):
            validate_reference(value)
        key = owner, workspace, spec.definition.template_id, spec.definition.revision
        if key in seen:
            raise ValueError('duplicate collaboration preset')
        seen.add(key)
        registrations.append(register_collaboration_execution(spec.definition, spec.targets,
            workflows=repository, artifacts=artifacts, clock=clock, coding_delivery=coding_delivery,
            test_execution=test_execution, legacy_control=legacy_control, node_labels=spec.node_labels))
    catalog = dependencies.get('workflow_templates', WorkflowTemplateCatalog())
    if type(catalog) is not WorkflowTemplateCatalog:
        raise ValueError('invalid collaboration template catalog')
    expanded = dict(dependencies)
    expanded['workflow_templates'] = WorkflowTemplateCatalog(tuple(catalog.templates.values())
        + tuple(registration.template for registration in registrations))
    for name, attribute in (('workflow_steps', 'plans'), ('workflow_executors', 'executors')):
        original = dependencies.get(name, ())
        if type(original) is not tuple:
            raise ValueError('invalid collaboration execution registrations')
        expanded[name] = original + tuple(item for registration in registrations
            for item in getattr(registration, attribute))
    original = dependencies.get('collaboration_registrations', ())
    if type(original) is not tuple:
        raise ValueError('invalid collaboration registrations')
    expanded['collaboration_registrations'] = original + tuple(item.workbench for item in registrations)
    return expanded
