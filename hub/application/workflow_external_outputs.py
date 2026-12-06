"""Verify already-published external outputs through the existing ArtifactStore."""
from __future__ import annotations

import hashlib
import io
from typing import Any, BinaryIO, Protocol

from hub.domain.external_agent import ExternalTaskRef
from hub.domain.external_outputs import (
    MAX_RESULT_BYTES,
    ExternalOutputSet,
    VerifiedExternalOutputs,
    validate_external_outputs,
)
from hub.domain.workflow_contract_types import (
    ArtifactReference,
    CodeRevisionReference,
    NamedReference,
    OutputSpec,
    ResolvedContract,
)
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_external_output_parser import (
    WorkflowExternalOutputsError,
    parse_code_revision_output,
)
from hub.domain.workflow_external_output_parser import (
    validate_output_schema as _validate_schema,
)
from hub.domain.workflow_json import decode_snapshot
from hub.platform.workflow_source import verify_source_stream


class ExternalOutputArtifacts(Protocol):
    def get(self, owner_id: str, workspace_id: str, artifact_id: str) -> dict[str, Any] | None: ...

    def open_verified(self, owner_id: str, workspace_id: str, artifact_id: str) -> BinaryIO: ...


class _VerifiedReader:
    """Hash each byte consumed by the archive parser and its remaining tail."""
    def __init__(self, handle: BinaryIO, reference: ArtifactReference) -> None:
        self.handle = handle
        self.reference = reference
        self.digest = hashlib.sha256()
        self.size = 0
        self.eof = False

    def seek(self, offset: int, whence: int = 0) -> int:
        if offset != 0 or whence != 0 or self.size != 0:
            raise WorkflowExternalOutputsError("artifact_corrupt")
        return self.handle.seek(0)

    def read(self, size: int = 65536) -> bytes:
        if type(size) is not int or size <= 0:
            raise WorkflowExternalOutputsError("artifact_corrupt")
        if self.eof:
            return b""
        limit = min(size, 65536, self.reference.size + 1 - self.size)
        chunk = self.handle.read(limit)
        if type(chunk) is not bytes or len(chunk) > limit:
            raise WorkflowExternalOutputsError("artifact_corrupt")
        self.size += len(chunk)
        if self.size > self.reference.size:
            raise WorkflowExternalOutputsError("artifact_hash_mismatch")
        self.digest.update(chunk)
        self.eof = not chunk
        return chunk

    def finish(self) -> None:
        while self.read():
            continue
        if self.size != self.reference.size or self.digest.hexdigest() != self.reference.sha256:
            raise WorkflowExternalOutputsError("artifact_hash_mismatch")


class WorkflowExternalOutputs:
    def __init__(self, artifacts: ExternalOutputArtifacts) -> None:
        self.artifacts = artifacts

    def _open(self, resolved: ResolvedContract, reference: ArtifactReference) -> BinaryIO:
        manifest = self.artifacts.get(resolved.owner_id, resolved.workspace_id, reference.artifact_id)
        expected = (reference.artifact_id, resolved.owner_id, resolved.workspace_id, reference.sha256, reference.size)
        if (type(manifest) is not dict or type(manifest.get("size")) is not int
                or manifest.get("ready", True) is not True
                or tuple(manifest.get(key) for key in ("artifact_id", "owner_id", "workspace_id", "sha256", "size")) != expected):
            raise WorkflowExternalOutputsError("reference_forbidden")
        return self.artifacts.open_verified(resolved.owner_id, resolved.workspace_id, reference.artifact_id)

    def _read(self, resolved: ResolvedContract, reference: ArtifactReference, *, capture: bool) -> bytes | None:
        with self._open(resolved, reference) as handle:
            reader = _VerifiedReader(handle, reference)
            raw = bytearray(reference.size) if capture else None
            offset = 0
            while chunk := reader.read():
                if raw is not None:
                    raw[offset:offset + len(chunk)] = chunk
                offset += len(chunk)
            reader.finish()
            return bytes(raw) if raw is not None else None

    @staticmethod
    def _source(raw: bytes, spec: OutputSpec) -> CodeRevisionReference:
        return parse_code_revision_output(raw, spec)

    def _bundle(self, resolved: ResolvedContract, source: CodeRevisionReference) -> None:
        with self._open(resolved, source.source_bundle) as handle:
            reader = _VerifiedReader(handle, source.source_bundle)
            verify_source_stream(reader, expected=source)
            reader.finish()

    def verify(self, resolved: ResolvedContract, task: ExternalTaskRef, exported: ExternalOutputSet) -> VerifiedExternalOutputs:
        try:
            validate_external_outputs(exported, resolved, task)
            specs = {item.output_key: item for item in resolved.contract.output_specs}
            cache: dict[str, bytes | None] = {}
            sources: list[NamedReference] = []
            for output in exported.outputs:
                spec, reference = specs[output.output_key], output.artifact
                if spec.kind == "artifact":
                    continue
                if reference.artifact_id not in cache:
                    cache[reference.artifact_id] = self._read(resolved, reference, capture=True)
                raw = cache[reference.artifact_id]
                if raw is None:
                    raise WorkflowExternalOutputsError("invalid_external_output")
                if spec.kind == "structured":
                    _validate_schema(spec, decode_snapshot(raw, max_bytes=MAX_RESULT_BYTES))
                    continue
                sources.append(NamedReference(output.output_key, self._source(raw, spec)))
            proof = VerifiedExternalOutputs(exported, tuple(sources))
            _ = proof.snapshot  # Bound the complete private proof before reading bundles.
            bundles: dict[str, CodeRevisionReference] = {}
            for named in proof.source_revisions:
                source = named.reference
                prior = bundles.setdefault(source.source_bundle.artifact_id, source)
                if prior != source:
                    raise WorkflowExternalOutputsError("external_output_conflict")
            for source in bundles.values():
                identity = source.source_bundle.artifact_id
                if identity in cache:
                    with io.BytesIO(cache[identity]) as handle:
                        verify_source_stream(handle, expected=source)
                    continue
                self._bundle(resolved, source)
                cache[identity] = None
            for output in exported.outputs:
                identity = output.artifact.artifact_id
                if identity not in cache:
                    cache[identity] = self._read(resolved, output.artifact, capture=False)
            return proof
        except WorkflowExternalOutputsError:
            raise
        except Exception as exc:
            code = exc.code if isinstance(exc, WorkflowValidationError) else "external_output_invalid"
            raise WorkflowExternalOutputsError(code, cause=exc) from exc
