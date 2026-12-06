"""Application boundary for the reader-23 fixed-test qualification authority.

This service accepts canonical DTO payloads from authenticated HTTP callers and
keeps all policy/storage decisions in the existing qualification repository.
It never grants execution authority and never performs artifact I/O while a
Workflow writer transaction is open.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from contextlib import contextmanager

from fleet_core.artifact_contract import ArtifactError
from fleet_core.workflow.dag_fixed_test_contract import (
    NodeSandboxQualification,
    RegisteredDagFixedTest,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json
from hub.application.errors import ApplicationError
from hub.infrastructure.workflow_fixed_test_qualification_repository import (
    QualificationObservationRecord,
    RegisteredFixedTestQualification,
    WorkflowFixedTestQualificationRepositoryError,
)
from hub.platform.artifact_lock import artifact_snapshot_barrier

_MAX_REASON_BYTES = 128


class WorkflowFixedTestQualificationServiceError(ApplicationError):
    """Bounded service failure that carries no storage or credential details."""


def _error(code: str, status: int = 400) -> None:
    raise WorkflowFixedTestQualificationServiceError(code, "", status)


def _bounded_text(value: object, code: str) -> str:
    if type(value) is not str or not value or "\x00" in value:
        _error(code)
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        _error(code)
    if size > _MAX_REASON_BYTES:
        _error(code)
    return value


def _dto(value: object, parser, code: str):
    if type(value) is not dict:
        _error(code)
    try:
        return parser.parse(canonical_json(value))
    except (WorkflowValidationError, TypeError, ValueError, AttributeError, UnicodeError):
        _error(code)


def _repository_error(exc: WorkflowFixedTestQualificationRepositoryError) -> WorkflowFixedTestQualificationServiceError:
    code = exc.code
    if code in {
        "workflow_fixed_test_qualification_registration_missing",
        "workflow_fixed_test_qualification_registration_ambiguous",
        "workflow_fixed_test_qualification_scope_unavailable",
        "workflow_fixed_test_qualification_identity_conflict",
        "workflow_fixed_test_qualification_replacement_scope",
    }:
        return WorkflowFixedTestQualificationServiceError("not_found", "", 404)
    if code.startswith("invalid_") or code in {
        "workflow_fixed_test_qualification_policy_expired",
        "workflow_fixed_test_qualification_observation_time",
        "workflow_fixed_test_qualification_replacement_time",
        "workflow_fixed_test_qualification_revocation_time",
    }:
        return WorkflowFixedTestQualificationServiceError(code, "", 400)
    if code in {
        "workflow_fixed_test_qualification_registration_conflict",
        "workflow_fixed_test_qualification_registration_inactive",
        "workflow_fixed_test_qualification_observation_conflict",
        "workflow_fixed_test_qualification_observation_stale",
        "workflow_fixed_test_qualification_observation_missing",
        "workflow_fixed_test_qualification_credential_stale",
        "workflow_fixed_test_qualification_replacement",
    }:
        return WorkflowFixedTestQualificationServiceError(code, "", 409)
    return WorkflowFixedTestQualificationServiceError(code, "", 503)


def _public_observation(value: QualificationObservationRecord | None) -> dict[str, object] | None:
    if value is None:
        return None
    return {
        "observation_sequence": value.observation_sequence,
        "issuer_id": value.issuer_id,
        "node_id": value.node_id,
        "node_boot_id": value.node_boot_id,
        "qualification_digest": value.qualification_digest,
        "observed_at": value.observed_at,
    }


def _public(value: RegisteredFixedTestQualification) -> dict[str, object]:
    policy = value.qualification_policy
    # Deliberately omit evidence references, snapshots and every credential
    # fingerprint. The qualification leaf is storage/audit authority only.
    return {
        "registration_id": value.registration.registration_id,
        "owner_id": value.registration.owner_id,
        "workspace_id": value.registration.workspace_id,
        "node_id": policy.node_id,
        "node_boot_id": policy.node_boot_id,
        "source_alias": value.registration.source_alias,
        "expected_issuer": value.expected_issuer,
        "qualification_digest": policy.qualification_digest,
        "qualified_at": policy.qualified_at,
        "valid_until": policy.valid_until,
        "lifecycle": value.lifecycle,
        "created_at": value.created_at,
        "observation": _public_observation(value.observation),
        "execution_authorized": False,
    }


class WorkflowFixedTestQualificationService:
    """Transport-facing use cases over the trusted qualification repository."""

    def __init__(self, repository, artifact_store, *, clock: Callable[[], float]):
        if not callable(clock):
            _error("invalid_workflow_fixed_test_qualification_clock")
        if repository is None or not hasattr(repository, "register_admin_policy"):
            _error("invalid_workflow_fixed_test_qualification_repository", 503)
        if artifact_store is None or not hasattr(artifact_store, "get") or not hasattr(artifact_store, "read"):
            _error("workflow_fixed_test_qualification_evidence_unavailable", 503)
        self.repository = repository
        self.artifact_store = artifact_store
        self.clock = clock

    @staticmethod
    def _exact(values: dict[str, object], fields: frozenset[str]) -> None:
        if type(values) is not dict or set(values) != fields:
            _error("invalid_workflow_fixed_test_qualification_request")

    def _parse_registration_values(self, values: dict[str, object]):
        self._exact(values, frozenset({"registration", "qualification_policy", "expected_issuer"}))
        registration = _dto(values["registration"], RegisteredDagFixedTest, "invalid_workflow_fixed_test_registration")
        policy = _dto(values["qualification_policy"], NodeSandboxQualification,
                      "invalid_workflow_fixed_test_qualification")
        expected_issuer = _bounded_text(values["expected_issuer"], "invalid_workflow_fixed_test_qualification_issuer")
        if policy.node_id == "" or registration.workspace_id == "":
            _error("invalid_workflow_fixed_test_qualification_scope")
        return registration, policy, expected_issuer

    @contextmanager
    def _evidence_snapshot(self, registration: RegisteredDagFixedTest,
                           policy: NodeSandboxQualification):
        """Pin verified evidence until its registration writer transaction commits.

        Publication, deletion and backup use this same barrier. Keeping it
        through the short Workflow transaction prevents a concurrent deletion
        from slipping between byte verification and durable reference insert.
        Artifact reads finish before the database writer transaction begins.
        """
        root = getattr(self.artifact_store, "root", None)
        if root is None:
            _error("workflow_fixed_test_qualification_evidence_unavailable", 503)
        if not policy.qualification_evidence:
            yield
            return
        try:
            barrier = artifact_snapshot_barrier(root)
            with barrier:
                for evidence in policy.qualification_evidence:
                    manifest = self.artifact_store.get(
                        registration.owner_id, registration.workspace_id, evidence.artifact_id)
                    if (manifest is None
                            or manifest.get("owner_id") != registration.owner_id
                            or manifest.get("workspace_id") != registration.workspace_id
                            or manifest.get("artifact_id") != evidence.artifact_id
                            or manifest.get("size") != evidence.size
                            or manifest.get("sha256") != evidence.sha256):
                        _error("workflow_fixed_test_qualification_evidence_unavailable", 400)
                    raw = self.artifact_store.read(
                        registration.owner_id, registration.workspace_id, evidence.artifact_id)
                    if (type(raw) is not bytes or len(raw) != evidence.size
                            or hashlib.sha256(raw).hexdigest() != evidence.sha256):
                        _error("workflow_fixed_test_qualification_evidence_unavailable", 400)
                yield
        except WorkflowFixedTestQualificationServiceError:
            raise
        except ArtifactError as exc:
            status = 400 if exc.code in {"not_found", "invalid_scope", "artifact_corrupt"} else 503
            _error("workflow_fixed_test_qualification_evidence_unavailable", status)
        except (OSError, TypeError, ValueError, UnicodeError, AttributeError):
            _error("workflow_fixed_test_qualification_evidence_unavailable", 503)

    def register(self, actor_id: str, values: dict[str, object]) -> dict[str, object]:
        registration, policy, expected_issuer = self._parse_registration_values(values)
        actor_id = _bounded_text(actor_id, "invalid_workflow_fixed_test_qualification_actor")
        if registration.owner_id != actor_id:
            _error("not_found", 404)
        with self._evidence_snapshot(registration, policy):
            try:
                retained = self.repository.register_admin_policy(
                    registration, qualification_policy=policy, expected_issuer=expected_issuer,
                    actor_id=actor_id, now=float(self.clock()),
                )
            except WorkflowFixedTestQualificationRepositoryError as exc:
                raise _repository_error(exc) from exc
        return _public(retained)

    def replace(self, actor_id: str, old_registration_id: str, values: dict[str, object]) -> dict[str, object]:
        registration, policy, expected_issuer = self._parse_registration_values(values)
        actor_id = _bounded_text(actor_id, "invalid_workflow_fixed_test_qualification_actor")
        old_registration_id = _bounded_text(old_registration_id, "invalid_workflow_fixed_test_qualification_identifier")
        if registration.owner_id != actor_id:
            _error("not_found", 404)
        with self._evidence_snapshot(registration, policy):
            try:
                retained = self.repository.register_admin_policy(
                    registration, qualification_policy=policy, expected_issuer=expected_issuer,
                    actor_id=actor_id, now=float(self.clock()),
                    replace_registration_id=old_registration_id,
                )
            except WorkflowFixedTestQualificationRepositoryError as exc:
                raise _repository_error(exc) from exc
        return _public(retained)

    def revoke(self, actor_id: str, registration_id: str,
               workspace_id: str, reason: str) -> None:
        actor_id = _bounded_text(actor_id, "invalid_workflow_fixed_test_qualification_actor")
        registration_id = _bounded_text(registration_id, "invalid_workflow_fixed_test_qualification_identifier")
        workspace_id = _bounded_text(workspace_id, "invalid_workflow_fixed_test_qualification_workspace")
        reason = _bounded_text(reason, "invalid_workflow_fixed_test_qualification_reason")
        try:
            # Registration IDs are unique within owner and workspace, so both
            # scope dimensions are required to avoid ambiguous revocation.
            self.repository.revoke(registration_id, actor_id=actor_id, reason=reason,
                                   now=float(self.clock()), owner_id=actor_id,
                                   workspace_id=workspace_id)
        except WorkflowFixedTestQualificationRepositoryError as exc:
            raise _repository_error(exc) from exc

    def observe(self, *, registration_id: str, owner_id: str, node_id: str,
                credential_fingerprint: str, values: dict[str, object]) -> dict[str, object]:
        self._exact(values, frozenset({"registration", "issuer_id", "qualification"}))
        registration = _dto(values["registration"], RegisteredDagFixedTest,
                            "invalid_workflow_fixed_test_registration")
        qualification = _dto(values["qualification"], NodeSandboxQualification,
                              "invalid_workflow_fixed_test_qualification")
        registration_id = _bounded_text(
            registration_id, "invalid_workflow_fixed_test_qualification_identifier")
        issuer_id = _bounded_text(values["issuer_id"], "invalid_workflow_fixed_test_qualification_issuer")
        owner_id = _bounded_text(owner_id, "invalid_workflow_fixed_test_qualification_owner")
        node_id = _bounded_text(node_id, "invalid_workflow_fixed_test_qualification_node")
        credential_fingerprint = _bounded_text(
            credential_fingerprint, "invalid_workflow_fixed_test_qualification_credential")
        if (registration.registration_id != registration_id
                or registration.owner_id != owner_id or qualification.node_id != node_id):
            _error("not_found", 404)
        try:
            with self.repository.repository.transaction() as connection:
                observation = self.repository.record_node_observation(
                    connection, registration_id=registration.registration_id,
                    issuer_id=issuer_id, owner_id=owner_id, workspace_id=registration.workspace_id,
                    node_id=node_id, node_boot_id=qualification.node_boot_id,
                    qualification=qualification, credential_fingerprint=credential_fingerprint,
                    now=float(self.clock()),
                )
                # The writer API returns only the observation. Build a bounded
                # response without opening another connection or reading files.
                return {
                    "registration_id": registration.registration_id,
                    "owner_id": owner_id,
                    "workspace_id": registration.workspace_id,
                    "node_id": node_id,
                    "node_boot_id": qualification.node_boot_id,
                    "issuer_id": issuer_id,
                    "observation": _public_observation(observation),
                    "qualification_digest": qualification.qualification_digest,
                    "execution_authorized": False,
                }
        except WorkflowFixedTestQualificationServiceError:
            raise
        except WorkflowFixedTestQualificationRepositoryError as exc:
            raise _repository_error(exc) from exc


__all__ = [
    "WorkflowFixedTestQualificationService",
    "WorkflowFixedTestQualificationServiceError",
]
