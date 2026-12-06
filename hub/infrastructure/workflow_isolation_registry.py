"""Append-only platform isolation observations, without execution authority."""
from __future__ import annotations

import sqlite3

from hub.domain.workflow_errors import WorkflowPersistenceError, WorkflowValidationError
from hub.domain.workflow_isolation import (
    MAX_RESOURCE_REGISTRATIONS,
    IsolationRegistration,
    IsolationTargetBinding,
    require_distinct_directory_roots,
)

from .platform_db_catalog import PlatformCatalogMixin, catalog_digest
from .workflow_isolation_schema import (
    ROW_COLUMNS,
    WorkflowIsolationSchemaError,
    _guard_connection,
    _one,
    registration_columns,
    registration_from_row,
)
from .workflow_repository import WorkflowRepositoryError
from .workflow_schema import WorkflowSchemaError, inspect_schema


class WorkflowIsolationRegistryError(WorkflowPersistenceError):
    """Bounded observation-storage failure, never a permission decision."""


def _binding(value):
    if type(value) is not IsolationTargetBinding:
        raise WorkflowIsolationRegistryError("invalid_isolation")
    try:
        IsolationTargetBinding.__post_init__(value)
    except WorkflowValidationError as exc:
        raise WorkflowIsolationRegistryError(exc.code) from exc
    return value


class WorkflowIsolationRegistry:
    def __init__(self, repository, *, registration_enabled=False):
        if type(registration_enabled) is not bool:
            raise WorkflowIsolationRegistryError("invalid_workflow_isolation_gate")
        self.repository = repository
        self.registration_enabled = registration_enabled

    def _ready(self, connection):
        _guard_connection(connection, self.repository.db_path)
        metadata = inspect_schema(connection)
        if metadata is None or metadata["minimum_reader_version"] not in (19, 20, 21, 22, 23, 24):
            raise WorkflowIsolationRegistryError("workflow_isolation_schema_required")

    @staticmethod
    def _workspace_current(connection, binding):
        row = _one(connection, "SELECT owner_id,workspace_id,name,backend,root_path,default_node_id,enabled "
            "FROM main.workspaces WHERE owner_id=? AND workspace_id=?", (binding.owner_id, binding.workspace_id))
        if row is None:
            return False
        columns = ("owner_id", "workspace_id", "name", "backend", "root_path", "default_node_id", "enabled")
        values = dict(zip(columns, row))
        if type(values["enabled"]) is not int or values["enabled"] != 1:
            return False
        return catalog_digest(PlatformCatalogMixin._row_workspace(values)) == binding.workspace_catalog_digest

    def register(self, registration: IsolationRegistration) -> IsolationRegistration:
        if type(self.registration_enabled) is not bool:
            raise WorkflowIsolationRegistryError("invalid_workflow_isolation_gate")
        if not self.registration_enabled:
            raise WorkflowIsolationRegistryError("workflow_isolation_registration_disabled")
        try:
            values = registration_columns(registration)
            with self.repository.transaction() as connection:
                self._ready(connection)
                if not self._workspace_current(connection, registration.binding):
                    raise WorkflowIsolationRegistryError("workflow_isolation_workspace_changed")
                existing = _one(connection, "SELECT " + ",".join(ROW_COLUMNS) +
                    " FROM main.workflow_isolation_registrations WHERE owner_id=? AND workspace_id=? "
                    "AND isolation_ref_id=? AND isolation_ref_revision=?", values[:4])
                if existing is not None:
                    stored = registration_from_row(existing)
                    if any(type(left) is not type(right) or left != right for left, right in zip(existing, values)):
                        raise WorkflowIsolationRegistryError("workflow_isolation_registration_conflict")
                    return stored
                cursor = connection.execute("INSERT INTO main.workflow_isolation_registrations(" +
                    ",".join(ROW_COLUMNS) + ") VALUES(" + ",".join("?" for _ in values) + ")", values)
                cursor.close()
            return registration
        except (WorkflowIsolationSchemaError, WorkflowSchemaError, WorkflowRepositoryError) as exc:
            raise WorkflowIsolationRegistryError(exc.code) from exc
        except (sqlite3.Error, ValueError, TypeError) as exc:
            raise WorkflowIsolationRegistryError("workflow_isolation_store") from exc

    def resolve(self, connection, *, binding: IsolationTargetBinding) -> IsolationRegistration | None:
        binding = _binding(binding)
        try:
            self._ready(connection)
            return self._resolve_current(connection, binding)
        except (WorkflowIsolationSchemaError, WorkflowSchemaError, WorkflowRepositoryError) as exc:
            raise WorkflowIsolationRegistryError(exc.code) from exc
        except (sqlite3.Error, TypeError, ValueError) as exc:
            raise WorkflowIsolationRegistryError("workflow_isolation_store") from exc

    def _resolve_current(self, connection, binding):
        # Private same-call participant; public entry points validate all inputs
        # and inspect the original transaction before reaching it.
        if not self._workspace_current(connection, binding):
            return None
        parameters = (binding.owner_id, binding.workspace_id, binding.isolation_ref.id, binding.isolation_ref.revision,
            binding.mode, binding.backend, binding.target_key, binding.adapter_ref.id, binding.adapter_ref.revision,
            binding.policy_ref.id, binding.policy_ref.revision, binding.workspace_catalog_digest, binding.target_digest)
        row = _one(connection, "SELECT " + ",".join(ROW_COLUMNS) +
            " FROM main.workflow_isolation_registrations WHERE " +
            " AND ".join(column + "=?" for column in ROW_COLUMNS[:13]), parameters)
        if row is None:
            return None
        registration = registration_from_row(row)
        if registration.binding != binding:
            raise WorkflowIsolationRegistryError("invalid_workflow_isolation_snapshot")
        return registration

    def resolve_distinct(self, connection, *, bindings: tuple[IsolationTargetBinding, ...]) -> tuple[IsolationRegistration, ...]:
        if type(bindings) is not tuple or not 1 <= len(bindings) <= MAX_RESOURCE_REGISTRATIONS:
            raise WorkflowIsolationRegistryError("invalid_isolation_collection")
        for binding in bindings:
            _binding(binding)
        try:
            self._ready(connection)
            registrations = tuple(self._resolve_current(connection, binding) for binding in bindings)
            if any(item is None for item in registrations):
                raise WorkflowIsolationRegistryError("workflow_isolation_registration_missing")
            require_distinct_directory_roots(tuple(item.resource for item in registrations))
        except WorkflowValidationError as exc:
            raise WorkflowIsolationRegistryError(exc.code) from exc
        except (WorkflowIsolationSchemaError, WorkflowSchemaError, WorkflowRepositoryError) as exc:
            raise WorkflowIsolationRegistryError(exc.code) from exc
        except (sqlite3.Error, TypeError, ValueError) as exc:
            raise WorkflowIsolationRegistryError("workflow_isolation_store") from exc
        return registrations
