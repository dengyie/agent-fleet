"""Canonical bounded codec for the schema-2 physical closure envelope."""
from __future__ import annotations

from fleet_core.workflow.contract_types import CatalogRef
from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestClosureError,
    DagFixedTestAuthorityIssuedClosure,
    DagFixedTestClosureIssuerProvenance,
    DagFixedTestPhysicalClosure,
    _CLOSURE_FIELDS,
    _canonical,
    _facts_from_payload,
)
from fleet_core.workflow.identity import canonical_json
from fleet_core.workflow.json import decode_snapshot


_MAX_BYTES = 16 * 1024
_AUTHORITY_CLOSURE_FIELDS = frozenset({
    "schema_version", "closure_type", "closure", "issuer_provenance",
})
_ISSUER_FIELDS = frozenset({"issuer_type", "issuer_id", "issuer_epoch", "issuer_digest"})


def _invalid(code: str) -> None:
    raise DagFixedTestClosureError(code)


def _catalog(value: object) -> CatalogRef:
    if type(value) is not dict or set(value) != {"id", "revision"}:
        _invalid("invalid_dag_fixed_test_closure_architecture")
    if value["id"] != "dag-fixed-test-no-provider" or type(value["revision"]) is not int or value["revision"] != 1:
        _invalid("invalid_dag_fixed_test_closure_architecture")
    return CatalogRef(value["id"], value["revision"])


def encode_dag_fixed_test_physical_closure(value: DagFixedTestPhysicalClosure) -> dict[str, object]:
    if type(value) is not DagFixedTestPhysicalClosure:
        _invalid("invalid_dag_fixed_test_closure")
    try:
        value._validate()
        payload = value.payload()
        _canonical(payload)
        return payload
    except DagFixedTestClosureError:
        raise
    except (TypeError, ValueError, AttributeError) as exc:
        raise DagFixedTestClosureError("invalid_dag_fixed_test_closure") from exc


def encode_dag_fixed_test_physical_closure_bytes(value: DagFixedTestPhysicalClosure) -> bytes:
    return canonical_json(encode_dag_fixed_test_physical_closure(value))


def _parse(value: object) -> DagFixedTestPhysicalClosure:
    if type(value) is not dict or set(value) != _CLOSURE_FIELDS:
        _invalid("invalid_dag_fixed_test_closure_fields")
    if type(value["controller_facts"]) is not dict:
        _invalid("invalid_dag_fixed_test_closure_controller_facts")
    try:
        facts = _facts_from_payload(value["controller_facts"])
        result = DagFixedTestPhysicalClosure(
            value["schema_version"], value["closure_type"], value["command_id"],
            value["command_digest"], value["args_hash"], value["context_digest"],
            value["dispatch_token"], value["node_id"], value["node_boot_id"],
            value["physical_resource_key"], value["qualification_digest"],
            value["recipe_id"], value["recipe_revision"], value["execution_result_digest"],
            value["terminal_reason"], facts, _catalog(value["provider_architecture_revision"]),
            value["provider_tokens"], value["provider_requests"],
        )
    except DagFixedTestClosureError:
        raise
    except (TypeError, ValueError, AttributeError, KeyError) as exc:
        raise DagFixedTestClosureError("invalid_dag_fixed_test_closure") from exc
    if result.payload() != value:
        _invalid("noncanonical_dag_fixed_test_closure")
    return result


def parse_dag_fixed_test_physical_closure(value: object) -> DagFixedTestPhysicalClosure:
    result = _parse(value)
    try:
        if canonical_json(result.payload()) != canonical_json(value):
            _invalid("noncanonical_dag_fixed_test_closure")
    except DagFixedTestClosureError:
        raise
    except Exception as exc:
        raise DagFixedTestClosureError("invalid_dag_fixed_test_closure_json") from exc
    return result


def parse_dag_fixed_test_physical_closure_bytes(raw: bytes) -> DagFixedTestPhysicalClosure:
    if type(raw) is not bytes or len(raw) > _MAX_BYTES:
        _invalid("dag_fixed_test_closure_too_large")
    try:
        value = decode_snapshot(raw, max_bytes=_MAX_BYTES)
    except Exception as exc:
        if isinstance(exc, DagFixedTestClosureError):
            raise
        raise DagFixedTestClosureError("invalid_dag_fixed_test_closure_json") from exc
    result = _parse(value)
    try:
        if result.canonical_bytes != raw:
            _invalid("noncanonical_dag_fixed_test_closure")
    except DagFixedTestClosureError:
        raise
    except Exception as exc:
        raise DagFixedTestClosureError("invalid_dag_fixed_test_closure_json") from exc
    return result


def encode_dag_fixed_test_authority_issued_closure(
    value: DagFixedTestAuthorityIssuedClosure,
) -> dict[str, object]:
    """Encode the schema-2 authority-issued envelope without adding authority."""
    if type(value) is not DagFixedTestAuthorityIssuedClosure:
        _invalid("invalid_dag_fixed_test_closure")
    try:
        value._validate()
        payload = value.payload()
        _canonical(payload)
        return payload
    except DagFixedTestClosureError:
        raise
    except (TypeError, ValueError, AttributeError) as exc:
        raise DagFixedTestClosureError("invalid_dag_fixed_test_closure") from exc


def encode_dag_fixed_test_authority_issued_closure_bytes(
    value: DagFixedTestAuthorityIssuedClosure,
) -> bytes:
    return canonical_json(encode_dag_fixed_test_authority_issued_closure(value))


def _parse_authority_issued(value: object) -> DagFixedTestAuthorityIssuedClosure:
    if type(value) is not dict or set(value) != _AUTHORITY_CLOSURE_FIELDS:
        _invalid("invalid_dag_fixed_test_closure_fields")
    issuer_payload = value["issuer_provenance"]
    if type(issuer_payload) is not dict or set(issuer_payload) != _ISSUER_FIELDS:
        _invalid("invalid_dag_fixed_test_closure_issuer")
    try:
        issuer = DagFixedTestClosureIssuerProvenance(
            issuer_payload["issuer_type"], issuer_payload["issuer_id"],
            issuer_payload["issuer_epoch"], issuer_payload["issuer_digest"],
        )
        base = _parse(value["closure"])
        result = DagFixedTestAuthorityIssuedClosure(
            value["schema_version"], value["closure_type"], base, issuer,
        )
    except DagFixedTestClosureError:
        raise
    except (TypeError, ValueError, AttributeError, KeyError) as exc:
        raise DagFixedTestClosureError("invalid_dag_fixed_test_closure") from exc
    if result.payload() != value:
        _invalid("noncanonical_dag_fixed_test_closure")
    return result


def parse_dag_fixed_test_authority_issued_closure(
    value: object,
) -> DagFixedTestAuthorityIssuedClosure:
    return _parse_authority_issued(value)


def parse_dag_fixed_test_authority_issued_closure_bytes(
    raw: bytes,
) -> DagFixedTestAuthorityIssuedClosure:
    if type(raw) is not bytes or len(raw) > _MAX_BYTES:
        _invalid("dag_fixed_test_closure_too_large")
    try:
        value = decode_snapshot(raw, max_bytes=_MAX_BYTES)
    except Exception as exc:
        if isinstance(exc, DagFixedTestClosureError):
            raise
        raise DagFixedTestClosureError("invalid_dag_fixed_test_closure_json") from exc
    result = _parse_authority_issued(value)
    try:
        if result.canonical_bytes != raw:
            _invalid("noncanonical_dag_fixed_test_closure")
    except DagFixedTestClosureError:
        raise
    except Exception as exc:
        raise DagFixedTestClosureError("invalid_dag_fixed_test_closure_json") from exc
    return result


__all__ = [
    "encode_dag_fixed_test_authority_issued_closure",
    "encode_dag_fixed_test_authority_issued_closure_bytes",
    "encode_dag_fixed_test_physical_closure",
    "encode_dag_fixed_test_physical_closure_bytes",
    "parse_dag_fixed_test_authority_issued_closure",
    "parse_dag_fixed_test_authority_issued_closure_bytes",
    "parse_dag_fixed_test_physical_closure",
    "parse_dag_fixed_test_physical_closure_bytes",
]
