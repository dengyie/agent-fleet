"""Default-off facade; Workflow remains the sole execution authority."""
from __future__ import annotations


def validate_collaboration_config(config):
    if type(config.platform_collaboration_enabled) is not bool:
        raise ValueError('invalid collaboration gate')
    if config.platform_collaboration_enabled and not (
            config.platform_enabled is True and config.platform_workflows_enabled is True):
        raise ValueError('collaboration requires original platform and workflow stores')


def wire_collaboration(app, config, dependencies):
    validate_collaboration_config(config)
    if not config.platform_collaboration_enabled:
        return
    from hub.application.collaboration_workbench import CollaborationWorkbenchService
    from hub.infrastructure.collaboration_workbench_reader import CollaborationWorkflowReader

    fleet = app.extensions['fleet']
    services, repositories = fleet['services'], fleet['repositories']
    operator, coordinator, repository = services.get('workflows'), services.get('workflow_coordinator'), repositories.get('workflows')
    if operator is None or coordinator is None or repository is None:
        raise ValueError('collaboration requires original workflow authority')
    services['collaboration'] = CollaborationWorkbenchService(operator,
        CollaborationWorkflowReader(repository.db_path), coordinator=coordinator,
        registrations=dependencies.get('collaboration_registrations', ()))
