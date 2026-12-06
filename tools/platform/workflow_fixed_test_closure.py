"""Default-off publication seam for retained DAG fixed-test closure bytes.

This module is deliberately narrower than the Node provider.  A caller that
already owns a retained controller may hand its exact canonical closure bytes
and an explicit publication transaction to :class:`TerminalClosurePublisher`.
The publisher verifies the immutable ArtifactStore manifest and stored bytes;
it never authenticates or creates Linux authority and never assembles a
terminal proof.  Any failed publication returns unknown occupancy so a caller
cannot treat a partial artifact as a completed execution.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from platform_schema import validate_id, validate_owner_id

from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestAuthorityIssuedClosure,
    DagFixedTestClosureError,
    RetainedFixedTestClosureAuthority,
    validate_authority_issued_closure,
    validate_authority_issued_closure_against_terminal_proof,
)
from fleet_core.workflow.dag_fixed_test_closure_codec import (
    parse_dag_fixed_test_authority_issued_closure_bytes,
    parse_dag_fixed_test_physical_closure_bytes,
)
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestTerminalProof
from fleet_core.workflow.json import decode_snapshot


_MAX_CLOSURE_BYTES = 16 * 1024
_CLOSURE_NAME = "dag-fixed-test-physical-closure.json"
_CLOSURE_CONTENT_TYPE = "application/json"
_ARTIFACT_PREFIX = "dag-fixed-test-closure-"


class FixedTestClosurePublicationError(RuntimeError):
    """A malformed request or unverifiable publication boundary."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@runtime_checkable
class RetainedClosureAuthority(Protocol):
    """Original provider authority which owns one exact closure byte string.

    The provider implementation must bind this check to its retained
    controller, current boot and original command.  A copied DTO or a
    caller-created digest is not an authority implementation.
    """

    def assert_owns_closure(self, *, owner_id: str, workspace_id: str,
                            closure_bytes: bytes) -> None: ...


@runtime_checkable
class ClosurePublicationTransaction(Protocol):
    """Caller-owned transaction/lifecycle guard for ArtifactStore I/O."""

    def assert_active(self) -> None: ...


@dataclass(frozen=True, slots=True)
class RetainedClosurePublication:
    """Exact bytes and scope offered by a retained provider authority.

    Construction validates only the bounded canonical value.  Authority
    ownership is checked again by the publisher immediately before I/O so a
    frozen DTO mutated through an unsafe caller cannot cross the boundary.
    ``staging_directory`` is supplied by the caller and is never inferred
    from an artifact id or a host path owned by this module.
    """

    owner_id: str
    workspace_id: str
    closure_bytes: bytes
    authority: object
    transaction: object
    staging_directory: Path
    issued_closure: DagFixedTestAuthorityIssuedClosure | None = None
    terminal_proof: DagFixedTestTerminalProof | None = None

    def __post_init__(self) -> None:
        try:
            validate_owner_id(self.owner_id)
            validate_id(self.workspace_id, "workspace_id")
        except (TypeError, ValueError) as exc:
            raise FixedTestClosurePublicationError("closure_publication_scope_invalid") from exc
        if (type(self.closure_bytes) is not bytes
                or not 1 <= len(self.closure_bytes) <= _MAX_CLOSURE_BYTES):
            raise FixedTestClosurePublicationError("closure_publication_bytes_invalid")
        try:
            payload = decode_snapshot(self.closure_bytes, max_bytes=_MAX_CLOSURE_BYTES)
            if type(payload) is not dict:
                raise FixedTestClosurePublicationError("closure_publication_invalid")
            if type(payload.get("schema_version")) is int and payload["schema_version"] == 2:
                closure = parse_dag_fixed_test_authority_issued_closure_bytes(self.closure_bytes)
                if (type(self.issued_closure) is not DagFixedTestAuthorityIssuedClosure
                        or type(self.terminal_proof) is not DagFixedTestTerminalProof):
                    raise FixedTestClosurePublicationError("closure_publication_issuance_invalid")
                validate_authority_issued_closure_against_terminal_proof(
                    self.issued_closure, self.terminal_proof,
                )
                if self.issued_closure.canonical_bytes != self.closure_bytes:
                    raise FixedTestClosurePublicationError("closure_publication_issuance_invalid")
            else:
                closure = parse_dag_fixed_test_physical_closure_bytes(self.closure_bytes)
                if self.issued_closure is not None or self.terminal_proof is not None:
                    raise FixedTestClosurePublicationError("closure_publication_issuance_invalid")
            if closure.canonical_bytes != self.closure_bytes:
                raise FixedTestClosurePublicationError("closure_publication_noncanonical")
        except FixedTestClosurePublicationError:
            raise
        except (DagFixedTestClosureError, TypeError, ValueError, AttributeError) as exc:
            raise FixedTestClosurePublicationError("closure_publication_invalid") from exc
        if not isinstance(self.staging_directory, Path) or not self.staging_directory.is_absolute():
            raise FixedTestClosurePublicationError("closure_publication_staging_invalid")

    @property
    def closure_digest(self) -> str:
        return hashlib.sha256(self.closure_bytes).hexdigest()


@dataclass(frozen=True, slots=True)
class TerminalClosurePublication:
    """Outcome deliberately carrying no terminal proof or settlement grant."""

    state: Literal["published", "unknown"]
    occupancy_retained: Literal[True]
    closure_digest: str | None
    artifact: ArtifactReference | None
    error_code: str | None

    def __post_init__(self) -> None:
        if self.state not in {"published", "unknown"} or self.occupancy_retained is not True:
            raise FixedTestClosurePublicationError("closure_publication_outcome_invalid")
        if self.state == "published" and type(self.artifact) is not ArtifactReference:
            raise FixedTestClosurePublicationError("closure_publication_outcome_invalid")
        if self.state == "unknown" and self.artifact is not None:
            raise FixedTestClosurePublicationError("closure_publication_outcome_invalid")
        if self.closure_digest is not None and (
                type(self.closure_digest) is not str or len(self.closure_digest) != 64
                or any(char not in "0123456789abcdef" for char in self.closure_digest)):
            raise FixedTestClosurePublicationError("closure_publication_outcome_invalid")
        if self.error_code is not None and (
                type(self.error_code) is not str or not self.error_code or len(self.error_code) > 96):
            raise FixedTestClosurePublicationError("closure_publication_outcome_invalid")


class TerminalClosurePublisher:
    """Publish one retained closure through an explicit caller boundary.

    ``enabled`` is false by default.  When enabled, the caller must provide a
    transaction guard and the original authority object.  The publisher uses
    the content-addressed ``put_stream`` API with a deterministic artifact id,
    then rereads the exact scoped bytes and manifest before returning a
    reference.  It never returns a proof and never changes execution state.
    """

    def __init__(self, artifact_store: object, *, enabled: bool = False):
        if type(enabled) is not bool:
            raise FixedTestClosurePublicationError("closure_publication_configuration_invalid")
        self.artifact_store = artifact_store
        self.enabled = enabled

    @staticmethod
    def _unknown(code: str, digest: str | None = None) -> TerminalClosurePublication:
        return TerminalClosurePublication("unknown", True, digest, None, code)

    @staticmethod
    def _expected_manifest(request: RetainedClosurePublication) -> dict[str, object]:
        digest = request.closure_digest
        return {
            "artifact_id": _ARTIFACT_PREFIX + digest,
            "owner_id": request.owner_id,
            "workspace_id": request.workspace_id,
            "name": _CLOSURE_NAME,
            "size": len(request.closure_bytes),
            "sha256": digest,
            "content_type": _CLOSURE_CONTENT_TYPE,
            "schema_version": 2,
            "provenance_ref": {
                "type": "dag-fixed-test-physical-closure",
                "owner_id": request.owner_id,
                "workspace_id": request.workspace_id,
                "closure_digest": digest,
            },
        }

    @classmethod
    def _validate_manifest(cls, request: RetainedClosurePublication,
                           manifest: object, stored: bytes) -> ArtifactReference:
        expected = cls._expected_manifest(request)
        if type(manifest) is not dict or any(manifest.get(key) != value for key, value in expected.items()):
            raise FixedTestClosurePublicationError("closure_publication_manifest_conflict")
        if type(stored) is not bytes or stored != request.closure_bytes:
            raise FixedTestClosurePublicationError("closure_publication_bytes_conflict")
        if len(stored) != expected["size"] or hashlib.sha256(stored).hexdigest() != expected["sha256"]:
            raise FixedTestClosurePublicationError("closure_publication_bytes_conflict")
        return ArtifactReference(expected["artifact_id"], expected["sha256"], expected["size"])

    @staticmethod
    def _assert_authority(request: RetainedClosurePublication) -> None:
        if not isinstance(request.transaction, ClosurePublicationTransaction):
            raise FixedTestClosurePublicationError("closure_publication_transaction_unavailable")
        if not isinstance(request.authority, RetainedClosureAuthority):
            raise FixedTestClosurePublicationError("closure_publication_authority_unavailable")
        request.transaction.assert_active()
        if request.issued_closure is not None:
            if not isinstance(request.authority, RetainedFixedTestClosureAuthority):
                raise FixedTestClosurePublicationError("closure_publication_issuance_authority_unavailable")
            validate_authority_issued_closure(
                request.issued_closure, request.terminal_proof, request.authority,
            )
        request.authority.assert_owns_closure(
            owner_id=request.owner_id, workspace_id=request.workspace_id,
            closure_bytes=request.closure_bytes,
        )

    def publish(self, request: RetainedClosurePublication) -> TerminalClosurePublication:
        """Publish or return unknown occupancy without assembling a proof."""
        digest: str | None = None
        try:
            if type(request) is not RetainedClosurePublication:
                raise FixedTestClosurePublicationError("closure_publication_input_invalid")
            request.__post_init__()
            digest = request.closure_digest
            if not self.enabled:
                return self._unknown("closure_publication_disabled", digest)
            self._assert_authority(request)
            original_values = (request.owner_id, request.workspace_id,
                               request.closure_bytes, request.staging_directory)
            original_objects = (request.authority, request.transaction,
                                request.issued_closure, request.terminal_proof)
            expected = self._expected_manifest(request)
            put_stream = getattr(self.artifact_store, "put_stream", None)
            mark_ready = getattr(self.artifact_store, "mark_ready", None)
            read = getattr(self.artifact_store, "read", None)
            if not callable(put_stream) or not callable(mark_ready) or not callable(read):
                raise FixedTestClosurePublicationError("closure_publication_store_unavailable")
            manifest = put_stream(
                request.owner_id, request.workspace_id, (request.closure_bytes,),
                name=expected["name"], content_type=expected["content_type"],
                artifact_id=expected["artifact_id"], expected_size=expected["size"],
                expected_sha256=expected["sha256"], provenance_ref=expected["provenance_ref"],
                staging_directory=request.staging_directory,
            )
            manifest = mark_ready(request.owner_id, request.workspace_id, expected["artifact_id"])
            request.transaction.assert_active()
            stored = read(request.owner_id, request.workspace_id, expected["artifact_id"])
            artifact = self._validate_manifest(request, manifest, stored)
            # Store callbacks and slow I/O cannot extend a revoked lifecycle or
            # substitute another request/issuance after the initial authority
            # check. A retained artifact remains unknown if this recheck fails.
            request.__post_init__()
            if (original_values != (request.owner_id, request.workspace_id,
                                    request.closure_bytes, request.staging_directory)
                    or any(before is not after for before, after in zip(original_objects,
                        (request.authority, request.transaction,
                         request.issued_closure, request.terminal_proof)))):
                raise FixedTestClosurePublicationError("closure_publication_request_changed")
            self._assert_authority(request)
            return TerminalClosurePublication("published", True, digest, artifact, None)
        except FixedTestClosurePublicationError as exc:
            return self._unknown(exc.code, digest)
        except Exception as exc:
            code = getattr(exc, "code", "closure_publication_failed")
            if type(code) is not str or not code or len(code) > 96:
                code = "closure_publication_failed"
            return self._unknown(code, digest)


__all__ = [
    "ClosurePublicationTransaction",
    "FixedTestClosurePublicationError",
    "RetainedClosureAuthority",
    "RetainedClosurePublication",
    "TerminalClosurePublication",
    "TerminalClosurePublisher",
]
