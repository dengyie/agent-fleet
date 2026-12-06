# DAG Fixed-Test Physical Resource Closure Contract Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Define and validate a bounded, versioned physical-resource closure envelope that a retained Node controller can produce and an authenticated receipt consumer can later bind to one schema-2 fixed-test command without granting settlement by itself.

**Architecture:** The pure contract records the exact command, context, dispatch, Node boot/resource/qualification, fixed recipe, terminal result digest, no-provider architecture, and retained controller closure digests. Its codec accepts only canonical bounded UTF-8 JSON and its validator checks cross-object identity against the existing `DagFixedTestTerminalProof`; it performs no I/O, authentication, controller calls, ArtifactStore reads, persistence, or settlement. The eventual Node producer must construct this envelope only after the original retained controller confirms closure, while the original authenticated receipt consumer must independently authenticate and persist it before any writer/projector consumes it.

**Tech Stack:** Python 3.14, frozen slots dataclasses, canonical bounded JSON, SHA-256, pytest.

## Global Constraints

- Do not modify Node runtime, Linux controller, coordinator, Hub settlement writer, database schemas, or gate wiring in this change.
- A DTO, Boolean, artifact reference, empty provider ledger, or parser success is not physical-stop authority.
- The contract must remain pure and side-effect free; it only validates shape, canonical encoding, and cross-object consistency.
- The fixed recipe is `coding-delivery-tests@1`; the no-provider architecture is `dag-fixed-test-no-provider@1`.
- All identity digests are lowercase 64-character SHA-256 values; all wire payloads are canonical UTF-8 JSON with duplicate-key and size/depth rejection.
- Existing intentional settlement RED tests remain RED and no gate is opened.
- Do not stage or commit in the implementation session.

---

### Task 1: Freeze the closure wire contract

**Files:**
- Create: `fleet_core/workflow/dag_fixed_test_closure.py`
- Test: `tests/test_dag_fixed_test_physical_closure.py`

**Interfaces:**
- Consumes: `DagFixedTestTerminalProof`, `CatalogRef`, existing workflow identifier and canonical JSON validators.
- Produces: `DagFixedTestPhysicalClosureFacts`, `DagFixedTestPhysicalClosure`, `DagFixedTestClosureError`, and `validate_closure_against_terminal_proof`.

- [ ] **Step 1: Write failing constructor and binding tests**

```python
from dataclasses import replace

import pytest

from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestClosureError,
    DagFixedTestPhysicalClosure,
    DagFixedTestPhysicalClosureFacts,
    validate_closure_against_terminal_proof,
)


def test_matching_closure_binds_all_terminal_identity_fields(proof):
    closure = make_closure(proof)
    assert validate_closure_against_terminal_proof(closure, proof) is None


@pytest.mark.parametrize("field", [
    "command_id", "command_digest", "args_hash", "context_digest", "dispatch_token",
    "node_id", "node_boot_id", "physical_resource_key", "qualification_digest",
    "execution_result_digest", "terminal_reason",
])
def test_identity_mutation_is_rejected(field, proof):
    closure = make_closure(proof)
    replacement = replacement_for(field, closure)
    with pytest.raises(DagFixedTestClosureError):
        validate_closure_against_terminal_proof(replace(closure, **{field: replacement}), proof)


def test_closure_facts_digest_cannot_be_replaced_by_a_boolean(proof):
    with pytest.raises(DagFixedTestClosureError):
        DagFixedTestPhysicalClosureFacts("scope-a", "1" * 64, "2" * 64, "3" * 64, True)
```

- [ ] **Step 2: Run the focused test to verify it fails**

Run: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider tests/test_dag_fixed_test_physical_closure.py`

Expected: FAIL because the closure module and types do not exist.

- [ ] **Step 3: Implement the immutable facts and envelope**

```python
@dataclass(frozen=True, slots=True)
class DagFixedTestPhysicalClosureFacts:
    controller_scope_id: str
    cgroup_digest: str
    observation_digest: str
    process_digest: str
    resource_digest: str

@dataclass(frozen=True, slots=True)
class DagFixedTestPhysicalClosure:
    schema_version: Literal[1]
    closure_type: Literal["dag_fixed_test_physical_resource_closure"]
    command_id: str
    command_digest: str
    args_hash: str
    context_digest: str
    dispatch_token: str
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    qualification_digest: str
    recipe_id: Literal["coding-delivery-tests"]
    recipe_revision: Literal[1]
    execution_result_digest: str
    terminal_reason: Literal["completed", "cancelled", "timed_out"]
    controller_facts: DagFixedTestPhysicalClosureFacts
    provider_architecture_revision: CatalogRef
    provider_tokens: Literal[0]
    provider_requests: Literal[0]
```

The constructor must validate identifiers, lowercase SHA-256 fields, exact recipe/architecture constants, terminal reason, zero provider counters, nested facts, and bounded canonical payload. `controller_closure_digest` is derived as SHA-256 of the canonical nested facts payload; it is exposed as a property for receipt binding but is not trusted without an authenticated producer/consumer path.

- [ ] **Step 4: Run the focused test to verify constructor and validator behavior**

Run: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider tests/test_dag_fixed_test_physical_closure.py`

Expected: all constructor and proof-binding tests pass.

---

### Task 2: Add canonical codec boundaries

**Files:**
- Create: `fleet_core/workflow/dag_fixed_test_closure_codec.py`
- Modify: `fleet_core/workflow/dag_fixed_test_closure.py`
- Test: `tests/test_dag_fixed_test_physical_closure.py`

**Interfaces:**
- Consumes: `DagFixedTestPhysicalClosure` and canonical JSON snapshot decoder.
- Produces: `encode_dag_fixed_test_physical_closure`, `parse_dag_fixed_test_physical_closure`, `encode_dag_fixed_test_physical_closure_bytes`, `parse_dag_fixed_test_physical_closure_bytes`.

- [ ] **Step 1: Add canonical round-trip and malformed-wire tests**

```python
from fleet_core.workflow.dag_fixed_test_closure_codec import (
    encode_dag_fixed_test_physical_closure,
    parse_dag_fixed_test_physical_closure,
    parse_dag_fixed_test_physical_closure_bytes,
)


def test_closure_round_trip_is_byte_exact(proof):
    value = make_closure(proof)
    raw = encode_dag_fixed_test_physical_closure_bytes(value)
    assert parse_dag_fixed_test_physical_closure_bytes(raw) == value
    assert parse_dag_fixed_test_physical_closure(value.payload()) == value


@pytest.mark.parametrize("wire", [
    {"extra": 1},
    {"schema_version": 2},
    {"provider_tokens": 1},
    {"terminal_reason": "running"},
])
def test_closure_wire_rejects_unknown_or_unsupported_values(wire, proof):
    payload = make_closure(proof).payload()
    payload.update(wire)
    with pytest.raises(DagFixedTestClosureError):
        parse_dag_fixed_test_physical_closure(payload)


def test_closure_wire_rejects_noncanonical_bytes(proof):
    value = make_closure(proof)
    raw = json.dumps(value.payload(), indent=2).encode("utf-8")
    with pytest.raises(DagFixedTestClosureError):
        parse_dag_fixed_test_physical_closure_bytes(raw)
```

- [ ] **Step 2: Run the new codec tests to verify the missing API fails**

Run: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider tests/test_dag_fixed_test_physical_closure.py`

Expected: FAIL at the new codec imports until implementation is present.

- [ ] **Step 3: Implement parse/encode with exact field sets and canonical byte checks**

Use `decode_snapshot` before constructing the DTO, reject non-bytes and payloads over 16 KiB, require the exact payload field set, parse `controller_facts` and `provider_architecture_revision`, then require `value.canonical_bytes == raw` for byte input. Encode only a validated DTO’s canonical bytes; do not accept mappings as an encode shortcut.

- [ ] **Step 4: Run codec and purity tests**

Run: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider tests/test_dag_fixed_test_physical_closure.py tests/test_fixed_test_terminal_proof.py tests/test_workflow_dag_fixed_test_contract.py`

Expected: all selected tests pass and no test starts a process, accesses SQLite, or enables a gate.

---

### Task 3: Record the producer/consumer handoff without opening authority

**Files:**
- Modify: `docs/development/agent-workbench/README.md` only if the existing fixed-test future-plan section has a direct closure-contract entry; otherwise leave it unchanged.
- Modify: `docs/superpowers/plans/2026-12-05-dag-fixed-test-physical-closure-contract.md`

**Interfaces:**
- Consumes: the contract and codec APIs from Tasks 1–2.
- Produces: a reviewable handoff specification for root and Node integration.

- [ ] **Step 1: Document the exact Node producer call**

The retained controller producer must call:

```python
closure = make_dag_fixed_test_physical_closure(
    command_id=receipt.command_id,
    command_digest=receipt.command_digest,
    args_hash=receipt.args_hash,
    context_digest=context.context_digest,
    dispatch_token=context.dispatch_token,
    node_id=context.node_id,
    node_boot_id=context.node_boot_id,
    physical_resource_key=context.physical_resource_key,
    qualification_digest=context.qualification_digest,
    execution_result_digest=result.execution_result_digest,
    terminal_reason=proof.terminal_reason,
    controller_facts=controller.confirm_closed(),
)
raw = encode_dag_fixed_test_physical_closure_bytes(closure)
```

The producer must construct the facts from the same retained controller object after `stop()` and independently confirmed closure. It must never construct them from `scope_id`, closure booleans, artifact metadata, or a copied JSON DTO.

- [ ] **Step 2: Document the exact authenticated receipt consumer call**

The original receipt consumer must parse the raw closure, verify its authenticated source association and retained command/context identity, then call:

```python
validate_closure_against_terminal_proof(closure, proof)
```

It must persist the raw canonical closure snapshot/digest in the original receipt transaction. Settlement remains a separate root-owned writer step and must re-read this persisted authority in the same transaction.

- [ ] **Step 3: Document explicit boundaries and negative cases**

Record that parser success, proof `closure_evidence`, empty provider tables, result success, and `resource_closed=True` are insufficient. Missing/unknown closure, receipt association mismatch, controller scope mismatch, boot/resource/qualification mismatch, recipe mismatch, non-zero provider declaration, stale replay, and crash before persistence all fail closed and retain occupancy.

- [ ] **Step 4: Run documentation and focused code verification**

Run: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider tests/test_dag_fixed_test_physical_closure.py tests/test_workflow_fixed_test_settlement_authority.py`

Expected: new closure tests pass and the pre-existing settlement authority RED remains one failure at `dag_fixed_test_settlement_unavailable`.

No gate, writer, Node, Linux, coordinator, schema, or settlement test is changed by this plan.

## Implementation evidence (2026-12-05)

The pure contract and codec are now present in:

- `fleet_core/workflow/dag_fixed_test_closure.py`
- `fleet_core/workflow/dag_fixed_test_closure_codec.py`
- `tests/test_dag_fixed_test_physical_closure.py`

The implementation exposes these review points:

```python
facts = DagFixedTestPhysicalClosureFacts(
    controller_scope_id=controller.scope_id,
    cgroup_digest=closure.cgroup_digest,
    observation_digest=closure.observation_digest,
    process_digest=closure.process_digest,
    resource_digest=closure.resource_digest,
)
envelope = DagFixedTestPhysicalClosure.from_terminal_proof(proof, facts)
raw = encode_dag_fixed_test_physical_closure_bytes(envelope)
parsed = parse_dag_fixed_test_physical_closure_bytes(raw)
validate_closure_against_terminal_proof(parsed, proof)
```

The first two lines above are an example of the future Node producer's
mapping. They are deliberately not wired here: creating `facts` from a
controller object and establishing that `confirm_closed()` was called remains
the Node owner’s responsibility. The codec does not accept a Boolean or an
artifact reference in place of any digest, and it does not expose a settlement
or execution authorization result.

Fresh evidence:

- `tests/test_dag_fixed_test_physical_closure.py`: **28 passed**.
- Closure, terminal proof, and DAG contract selection: **359 passed, 3 skipped**.
- Closure plus the original settlement authority probe: **28 passed, 1 intentional RED**; the RED remains `dag_fixed_test_settlement_unavailable` in `hub/infrastructure/workflow_fixed_test_settlement.py`.
- `git diff --check` and Python compilation passed for the new source and test files.

Required future wiring remains explicit:

1. Node must call `controller.stop()` and then the original retained controller's `confirm_closed()`; only the returned facts may populate this envelope.
2. The Node result/Journal producer must encode the envelope and carry its bytes and digest through the existing authenticated receipt transaction.
3. The Hub receipt reader must parse the retained bytes, verify the authenticated command/context association, and call `validate_closure_against_terminal_proof` before making the closure available to any settlement reader.
4. The settlement writer must still independently re-read that persisted authority in the original transaction. This contract alone never opens the settlement gate.
