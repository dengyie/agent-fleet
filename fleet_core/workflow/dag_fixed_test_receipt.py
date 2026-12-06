"""Strict node-journal provenance receipt for DAG fixed-test commands.

This is an integrity and provenance value only. It does not attest to physical
Linux qualification, stop capability, publication, or resource settlement.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, fields

from fleet_core.capability import CapabilityError, identifier
from fleet_core.workflow.contract import _id
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import validate_reference
from fleet_core.workflow.json import decode_snapshot

_MAX_BYTES = 65536
_MAX_DEPTH = 32
_DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")
_ASSOCIATION_FIELDS = (
    "command_id", "command_digest", "args_hash", "context_digest",
    "capability_context_digest", "binding_digest", "node_id", "node_boot_id",
    "physical_resource_key", "qualification_digest", "workflow_id", "step_key",
    "generation", "dispatch_token", "request_digest",
)
_RECEIPT_FIELDS = frozenset({
    "version", "type", *_ASSOCIATION_FIELDS, "association_digest", "journal_state",
    "result_digest",
})
_DIGEST_FIELDS = frozenset({
    "command_digest", "args_hash", "context_digest", "capability_context_digest",
    "binding_digest", "physical_resource_key", "qualification_digest",
    "dispatch_token", "request_digest", "association_digest", "result_digest",
})
_REFERENCE_FIELDS = frozenset({"command_id", "node_id", "node_boot_id", "workflow_id", "step_key"})
_JOURNAL_STATES = frozenset({"succeeded", "failed", "unknown"})


class DagFixedTestJournalReceiptError(ValueError):
    """Malformed, non-canonical, or inconsistent journal provenance."""


def _invalid() -> None:
    raise DagFixedTestJournalReceiptError("invalid_dag_fixed_test_journal_receipt")


def _check_reference(value: object) -> None:
    if type(value) is not str:
        _invalid()
    try:
        validate_reference(value)
    except WorkflowValidationError as exc:
        raise DagFixedTestJournalReceiptError(
            "invalid_dag_fixed_test_journal_receipt"
        ) from exc


def _check_payload(payload: Mapping[str, object]) -> None:
    if set(payload) != _RECEIPT_FIELDS:
        _invalid()
    if type(payload["version"]) is not int or payload["version"] != 1:
        _invalid()
    if type(payload["type"]) is not str or payload["type"] != "dag-fixed-test":
        _invalid()
    for name in _REFERENCE_FIELDS:
        _check_reference(payload[name])
    for name in ("node_id", "node_boot_id"):
        try:
            identifier(payload[name])
        except (CapabilityError, TypeError) as exc:
            raise DagFixedTestJournalReceiptError(
                "invalid_dag_fixed_test_journal_receipt"
            ) from exc
    try:
        _id(payload["step_key"])
    except WorkflowValidationError as exc:
        raise DagFixedTestJournalReceiptError(
            "invalid_dag_fixed_test_journal_receipt"
        ) from exc
    for name in _DIGEST_FIELDS:
        value = payload[name]
        if type(value) is not str or _DIGEST_RE.fullmatch(value) is None:
            _invalid()
    generation = payload["generation"]
    if type(generation) is not int or not 1 <= generation <= 9007199254740991:
        _invalid()
    state = payload["journal_state"]
    if type(state) is not str or state not in _JOURNAL_STATES:
        _invalid()
    if dag_fixed_test_association_digest(payload) != payload["association_digest"]:
        _invalid()


def _json_bytes(value: object, *, max_bytes: int = _MAX_BYTES) -> bytes:
    """Encode bounded JSON using the exact Node command-result spelling."""
    remaining = [max_bytes]

    def check(item: object, depth: int = 0) -> None:
        if depth > _MAX_DEPTH:
            _invalid()
        kind = type(item)
        if kind is dict:
            # Validate keys and values before json.dumps can allocate a large
            # output string. Container counts are charged conservatively.
            remaining[0] -= 2 + max(0, len(item) - 1) + len(item)
            if remaining[0] < 0 or len(item) > remaining[0]:
                _invalid()
            for key, child in item.items():
                if type(key) is not str:
                    _invalid()
                check(key, depth + 1)
                check(child, depth + 1)
        elif kind is list:
            remaining[0] -= 2 + max(0, len(item) - 1)
            if remaining[0] < 0 or len(item) > remaining[0]:
                _invalid()
            for child in item:
                check(child, depth + 1)
        elif kind is str:
            # Count the ensure_ascii JSON token without materializing a second
            # potentially unbounded encoded string. JSON short escapes cover
            # five controls; other controls use six bytes, and non-ASCII
            # scalars expand to one or two \uXXXX escapes.
            size = 2
            for char in item:
                codepoint = ord(char)
                if 0xD800 <= codepoint <= 0xDFFF:
                    _invalid()
                if char in {'"', "\\", "\b", "\f", "\n", "\r", "\t"}:
                    size += 2
                elif codepoint < 0x20:
                    size += 6
                elif codepoint <= 0x7F:
                    size += 1
                elif codepoint <= 0xFFFF:
                    size += 6
                else:
                    size += 12
                if size > remaining[0]:
                    _invalid()
            remaining[0] -= size
            if remaining[0] < 0:
                _invalid()
        elif kind is int:
            if item.bit_length() > max_bytes * 4:
                _invalid()
            try:
                number_size = len(str(item))
            except ValueError:
                _invalid()
            remaining[0] -= number_size
            if remaining[0] < 0:
                _invalid()
        elif kind is float:
            if not math.isfinite(item):
                _invalid()
            remaining[0] -= len(repr(item))
            if remaining[0] < 0:
                _invalid()
        elif kind is bool or item is None:
            remaining[0] -= 5 if item is False else 4
            if remaining[0] < 0:
                _invalid()
        else:
            _invalid()

    check(value)
    try:
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False).encode("ascii")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as exc:
        raise DagFixedTestJournalReceiptError(
            "invalid_dag_fixed_test_journal_receipt"
        ) from exc
    if len(raw) > max_bytes:
        _invalid()
    return raw


def dag_fixed_test_association_digest(value: Mapping[str, object]) -> str:
    """Hash the original versioned first-claim association fields."""
    try:
        association = {
            "version": value["version"],
            "type": value["type"],
            **{name: value[name] for name in _ASSOCIATION_FIELDS},
        }
    except (KeyError, TypeError) as exc:
        raise DagFixedTestJournalReceiptError(
            "invalid_dag_fixed_test_journal_receipt"
        ) from exc
    if type(association["version"]) is not int or association["version"] != 1:
        _invalid()
    if type(association["type"]) is not str or association["type"] != "dag-fixed-test":
        _invalid()
    for name in _REFERENCE_FIELDS:
        _check_reference(association[name])
    for name in _DIGEST_FIELDS - {"association_digest", "result_digest"}:
        field_value = association[name]
        if type(field_value) is not str or _DIGEST_RE.fullmatch(field_value) is None:
            _invalid()
    if (type(association["generation"]) is not int
            or not 1 <= association["generation"] <= 9007199254740991):
        _invalid()
    try:
        raw = json.dumps(association, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False).encode("ascii")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as exc:
        raise DagFixedTestJournalReceiptError(
            "invalid_dag_fixed_test_journal_receipt"
        ) from exc
    if len(raw) > _MAX_BYTES:
        _invalid()
    return hashlib.sha256(raw).hexdigest()


def dag_fixed_test_result_digest(result: Mapping[str, object]) -> str:
    """Hash the exact bounded outer result object sent in the Node receipt."""
    if not isinstance(result, Mapping) or type(result) is not dict:
        _invalid()
    raw = _json_bytes(result)
    return hashlib.sha256(raw).hexdigest()


def dag_fixed_test_outer_result(
    command_id: str, state: str, result: dict[str, object],
) -> dict[str, object]:
    """Normalize legacy bare terminal outcomes to the signed command envelope.

    NodeJournal's historic unknown recovery row stores the inner reason object
    so replay behavior remains stable. The HTTP receipt still needs an outer
    command/state identity, which this deterministic wrapper provides.
    """
    if (type(result) is dict and set(result) == {"command_id", "state", "result"}
            and result.get("command_id") == command_id and result.get("state") == state
            and type(result.get("result")) is dict):
        return dict(result)
    return {"command_id": command_id, "state": state, "result": result}


@dataclass(frozen=True, slots=True)
class DagFixedTestJournalReceipt:
    version: int
    type: str
    command_id: str
    command_digest: str
    args_hash: str
    context_digest: str
    capability_context_digest: str
    binding_digest: str
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    qualification_digest: str
    workflow_id: str
    step_key: str
    generation: int
    dispatch_token: str
    request_digest: str
    association_digest: str
    journal_state: str
    result_digest: str

    def __post_init__(self) -> None:
        payload = self._raw_payload()
        _check_payload(payload)
        if len(_json_bytes(payload)) > _MAX_BYTES:
            _invalid()

    def _raw_payload(self) -> dict[str, object]:
        try:
            return {field.name: getattr(self, field.name) for field in fields(self)}
        except AttributeError as exc:
            raise DagFixedTestJournalReceiptError(
                "invalid_dag_fixed_test_journal_receipt"
            ) from exc

    def payload(self) -> dict[str, object]:
        payload = self._raw_payload()
        _check_payload(payload)
        _json_bytes(payload)
        return payload

    @property
    def canonical_bytes(self) -> bytes:
        return _json_bytes(self.payload())

    @property
    def receipt_digest(self) -> str:
        return hashlib.sha256(self.canonical_bytes).hexdigest()


def parse_dag_fixed_test_journal_receipt(raw: bytes) -> DagFixedTestJournalReceipt:
    """Parse only the exact canonical bounded receipt representation."""
    if type(raw) is not bytes or len(raw) > _MAX_BYTES:
        _invalid()
    try:
        payload = decode_snapshot(raw, max_bytes=_MAX_BYTES)
        if set(payload) != _RECEIPT_FIELDS:
            _invalid()
        receipt = DagFixedTestJournalReceipt(**payload)
        if receipt.canonical_bytes != raw:
            _invalid()
        return receipt
    except DagFixedTestJournalReceiptError:
        raise
    except (TypeError, WorkflowValidationError, ValueError, KeyError, AttributeError) as exc:
        raise DagFixedTestJournalReceiptError(
            "invalid_dag_fixed_test_journal_receipt"
        ) from exc


__all__ = [
    "DagFixedTestJournalReceipt",
    "DagFixedTestJournalReceiptError",
    "dag_fixed_test_association_digest",
    "dag_fixed_test_outer_result",
    "dag_fixed_test_result_digest",
    "parse_dag_fixed_test_journal_receipt",
]
