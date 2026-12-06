"""Pure external-output envelope parsing shared by verification and DAG reads."""
from __future__ import annotations

from typing import Any, NoReturn

from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.exceptions import NoSuchResource

from fleet_core.artifact_contract import ARTIFACT_MAX_BYTES
from fleet_core.workflow.contract import parse_input_references
from fleet_core.workflow.contract_types import CodeRevisionReference, OutputSpec
from fleet_core.workflow.external_outputs import MAX_RESULT_BYTES
from fleet_core.workflow.identity import validate_reference
from fleet_core.workflow.json import decode_snapshot


class WorkflowExternalOutputsError(RuntimeError):
    def __init__(self, code: str, *, cause: BaseException | None = None) -> None:
        self.code = code
        super().__init__(code)
        if cause is not None:
            self.__cause__ = cause


def _reject_resource(uri: str) -> NoReturn:
    raise NoSuchResource(ref=uri)


def validate_output_schema(spec: OutputSpec, value: dict[str, Any]) -> None:
    if spec.result_schema is None:
        raise WorkflowExternalOutputsError("invalid_output_schema")
    schema = decode_snapshot(spec.result_schema, max_bytes=MAX_RESULT_BYTES)
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema, registry=Registry(retrieve=_reject_resource))
    error = next(validator.iter_errors(value), None)
    if error is not None:
        raise WorkflowExternalOutputsError("external_output_schema_mismatch", cause=error) from error


def parse_code_revision_output(raw: bytes, spec: OutputSpec) -> CodeRevisionReference:
    value = decode_snapshot(raw, max_bytes=MAX_RESULT_BYTES)
    if (set(value) != {"schema_version", "source_revision", "executor_id"}
            or type(value["schema_version"]) is not int or value["schema_version"] != 1):
        raise WorkflowExternalOutputsError("invalid_code_revision_output")
    validate_reference(value["executor_id"])
    parsed = parse_input_references([value["source_revision"]])[0].reference
    if type(parsed) is not CodeRevisionReference or not 1 <= parsed.source_bundle.size <= ARTIFACT_MAX_BYTES:
        raise WorkflowExternalOutputsError("invalid_code_revision_output")
    validate_output_schema(spec, value["source_revision"])
    return parsed
