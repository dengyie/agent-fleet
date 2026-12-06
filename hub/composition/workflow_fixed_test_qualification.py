"""Default-off composition for the reader-23 qualification HTTP service."""
from __future__ import annotations

from collections.abc import Callable

from hub.application.workflow_fixed_test_qualification import (
    WorkflowFixedTestQualificationService,
    WorkflowFixedTestQualificationServiceError,
)
from hub.infrastructure.workflow_fixed_test_qualification_repository import (
    WorkflowFixedTestQualificationRepository,
)
from hub.infrastructure.workflow_fixed_test_qualification_schema import (
    WorkflowFixedTestQualificationSchemaError,
    inspect_optional_schema,
)
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)
from hub.infrastructure.workflow_schema import WorkflowSchemaError, inspect_schema

_GATE = "platform_workflow_fixed_test_qualification_enabled"


def _fail(code: str, status: int = 503) -> None:
    raise WorkflowFixedTestQualificationServiceError(code, "", status)


def wire_workflow_fixed_test_qualification(app, config, repository, *, clock: Callable[[], float]):
    """Publish the qualification service when its explicit gate is enabled.

    This function only validates installed readers and wires objects. It never
    calls a migration method, creates a database, installs routes, or enables
    fixed-test execution.
    """
    enabled = getattr(config, _GATE, False)
    if type(enabled) is not bool:
        _fail("invalid_workflow_fixed_test_qualification_gate")
    services = app.extensions.setdefault("fleet", {}).setdefault("services", {})
    if not enabled:
        services.pop("workflow_fixed_test_qualification", None)
        return None
    if type(repository) is not WorkflowRepository:
        _fail("invalid_workflow_fixed_test_qualification_repository")
    if getattr(config, "platform_workflows_enabled", False) is not True:
        _fail("workflow_fixed_test_qualification_workflow_gate_required")
    artifact_store = services.get("platform_artifacts")
    if artifact_store is None:
        _fail("workflow_fixed_test_qualification_evidence_unavailable")
    try:
        with repository.transaction(write=False) as connection:
            metadata = inspect_schema(connection)
            if (metadata is None or metadata.get("minimum_reader_version") not in (23, 24)
                    or metadata.get("admission_mode") != "open"):
                _fail("workflow_fixed_test_qualification_reader_required")
            if not inspect_optional_schema(connection):
                _fail("workflow_fixed_test_qualification_schema_required")
    except WorkflowFixedTestQualificationServiceError:
        raise
    except (WorkflowRepositoryError, WorkflowSchemaError, WorkflowFixedTestQualificationSchemaError,
            OSError, TypeError, ValueError) as exc:
        _fail(getattr(exc, "code", "workflow_fixed_test_qualification_schema_required"))
    service = WorkflowFixedTestQualificationService(
        WorkflowFixedTestQualificationRepository(repository), artifact_store, clock=clock)
    services["workflow_fixed_test_qualification"] = service
    return service


__all__ = ["wire_workflow_fixed_test_qualification"]
