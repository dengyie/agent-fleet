# Trusted Node Fixed-Test Admission Resolver Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a pure, default-off Node seam that binds a signed schema-2 request to caller-owned original admission context, qualification, and retained pin resolution without rebuilding authority from wire data.

**Architecture:** A frozen `FixedTestAdmissionSource` holds the original `DagAdmittedTestContext`, its exact `NodeSandboxQualification`, and an administrator-owned pin resolver object. `resolve_trusted_fixed_test_admission()` reparses and validates those source values, compares the wire `DagFixedTestRequest` and signed command fields against the original context, checks current boot/resource/qualification identity and validity, and asks only the original resolver for the retained `SandboxPin`. It returns an immutable resolution DTO; it performs no database, filesystem, process, network, runner, settlement, controller, or gate operation.

**Tech Stack:** Python frozen/slotted dataclasses and protocols, existing DAG contracts/codecs, `CapabilityExecutionContext`, signed platform command digests, pytest.

## Global Constraints

- Do not reconstruct `DagAdmittedTestContext` or `NodeSandboxQualification` from wire request fields.
- The wire request is an equality check only; the original context and qualification remain caller-owned authority inputs.
- Require the original pin resolver object; an equal copied DTO, a callable that returns a fabricated pin, or a missing resolver fails closed.
- Do not enable `_supported_controller`, the Node provider availability gate, production runtime assembly, Hub settlement, Linux controller, database schema, or coordinator behavior.
- No I/O is permitted in the pure resolver; tests must prove no SQLite or filesystem access.
- Revalidate frozen DTOs after construction so `object.__setattr__` forgery fails closed.
- Preserve existing `dag_fixed_test_execution_unavailable` behavior and all existing intentional RED probes.
- All code and documentation use UTF-8 without BOM; do not stage or commit unrelated files.

---

### Task 1: Freeze the caller-owned source and pure resolution DTO

**Files:**

- Create: `tools/platform/workflow_fixed_test_admission.py`
- Test: `tests/test_workflow_fixed_test_admission_resolver.py`

**Interfaces:**

```python
@runtime_checkable
class OriginalFixedTestPinResolver(Protocol):
    def resolve_pin(
        self, *, admitted_context: DagAdmittedTestContext,
        qualification: NodeSandboxQualification,
        command_digest: str,
    ) -> SandboxPin: ...

@dataclass(frozen=True, slots=True)
class FixedTestAdmissionSource:
    admitted_context: DagAdmittedTestContext
    qualification: NodeSandboxQualification
    pin_resolver: OriginalFixedTestPinResolver

@dataclass(frozen=True, slots=True)
class TrustedFixedTestAdmission:
    admitted_context: DagAdmittedTestContext
    qualification: NodeSandboxQualification
    pin: SandboxPin

def resolve_trusted_fixed_test_admission(
    source: FixedTestAdmissionSource, *,
    command: Mapping[str, Any], request: DagFixedTestRequest,
    capability_context: CapabilityExecutionContext,
    command_digest: str, args_hash: str, now: float,
    workspace: str,
) -> TrustedFixedTestAdmission: ...
```

- [ ] **Step 1: Write failing tests** for a matching source, exact request equality, command/args digest binding, and the immutable resolution shape.
- [ ] **Step 2: Run the focused module** and record the expected import failure before implementation.
- [ ] **Step 3: Implement bounded source validation** with exact DTO types, canonical reparse equality, current qualification freshness, and resolver protocol checks.
- [ ] **Step 4: Implement command/context checks**: action `tool.workflow.test`, `manual_only`, null Run/grant, exact workspace, target node, command ID, `args_hash(command["arguments"])`, SHA-256 of `canonical_command_bytes(command)`, capability `coding.test`/`fixed-tests`, binding node/input/binding digest, and original request equality.
- [ ] **Step 5: Call only `source.pin_resolver.resolve_pin(...)`** with source-owned context/qualification and the supplied authenticated command digest; require an exact `SandboxPin` whose node, boot, physical key, context digest, and command digest match the source/request.

### Task 2: Fail-closed drift and forged DTO matrix

**Files:**

- Modify: `tests/test_workflow_fixed_test_admission_resolver.py`
- Modify: `docs/superpowers/plans/2026-12-05-node-fixed-test-admission-resolver.md`

- [ ] **Step 1: Cover missing and drifted original source**: missing source, wrong DTO type, request/context inequality, qualification snapshot/digest mismatch, changed node boot, physical resource or qualification digest, expired/not-yet-valid qualification, and wrong architecture.
- [ ] **Step 2: Cover command and pin conflicts**: command ID/target/workspace/action/retry/run/grant changes, args hash and complete command digest changes, capability binding drift, resolver omission/wrong protocol, resolver exception, copied pin, malformed pin, and pin field drift.
- [ ] **Step 3: Mutate frozen source DTOs** with `object.__setattr__` and prove nested revalidation rejects forged context, qualification, and returned pin values.
- [ ] **Step 4: Prove purity** by monkeypatching `sqlite3.connect`, `open`, and resolver-side I/O sentinels; assert the resolver never calls them and does not mutate caller objects.
- [ ] **Step 5: Record that the resolver remains an uninstalled/default-off seam** and does not alter `_provider_available`, `_supported_controller`, `FixedTestExecutionAdmission`, settlement, or controller paths.

### Task 3: Verification and commit

**Files:**

- Owned source/test/plan files above only.

- [ ] **Step 1: Run focused tests** for the new resolver.
- [ ] **Step 2: Run Node safety regression** covering `tests/test_workflow_dag_command_consumer.py`, `tests/test_workflow_dag_node_runtime_seam.py`, `tests/test_workflow_dag_node_runtime_assembly.py`, `tests/test_workflow_node_sandbox_identity.py`, and the relevant existing qualification tests.
- [ ] **Step 3: Run `py_compile` and `git diff --check`; inspect the diff for scope and UTF-8/no-BOM.
- [ ] **Step 4: Commit only the resolver source, test, and dedicated plan with a focused message; leave all other shared changes untouched.

## Deferred wiring

This slice intentionally does not install a production resolver into
`NodeRemoteTestExecutor`, implement a concrete provider, open
`_supported_controller`, or change `FixedTestExecutionAdmission`. A later owner
may call this pure seam from a provider whose caller supplies the original
admission source and retained controller/pin resolver. Until that caller is
reviewed and physically qualified, `dag_available` remains default-off and the
existing `dag_fixed_test_execution_unavailable` path remains authoritative.
