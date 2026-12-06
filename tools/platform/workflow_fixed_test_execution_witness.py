"""Execution witness from the original fixed-recipe Node invocation boundary.

This producer is created by the concrete provider while its consumed first
claim and execution fence are live, before source materialization or execution.
It owns the sole fixed-recipe call through capture and retained-controller
closure. No generic invocation surface, caller zero count, or post-result
counter can issue a witness. The recipe has no provider adapter; adding one
must enter this boundary and permanently invalidate its zero-use witness.
"""
from __future__ import annotations

import hashlib
import threading
from collections.abc import Mapping

from fleet_core.process.linux_sandbox_controller import FixedTestProcessResult, StoppedExecutionEvidence
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestResult
from fleet_core.workflow.dag_fixed_test_stopped import DagFixedTestStoppedResult, parse_dag_fixed_test_outcome
from fleet_core.workflow.dag_fixed_test_execution_witness import (
    DagFixedTestExecutionScope,
    DagFixedTestExecutionWitness,
    DagFixedTestExecutionWitnessError,
    DagFixedTestProviderZeroWitness,
    NoProviderInvocationSnapshot,
    identity_from_retained_result,
    identity_from_retained_stopped_result,
    issue_physical_stop_witness,
)
from fleet_core.workflow.identity import canonical_digest, canonical_json


def _fail(code: str) -> None:
    raise DagFixedTestExecutionWitnessError(code)


class RetainedFixedTestExecutionWitnessProducer:
    """One producer retained by one concrete provider, never reconstructed."""

    def __init__(self, *, provider) -> None:
        from tools.platform.workflow_fixed_test_provider import RetainedLinuxFixedTestProvider

        if (type(provider) is not RetainedLinuxFixedTestProvider
                or provider._binding.phase != "prepared"
                or getattr(provider, "_execution_witness_producer", None) is not None):
            _fail("fixed_test_usage_preexecution_authority_required")
        provider.assert_active()
        self._provider = provider
        self._journal = provider._journal
        self._claim = provider._claim
        self._controller = provider._controller
        self._binding = provider._binding
        self._admission = provider._admission
        self._request = provider._request
        self._credential = provider._receiver.credential
        self._scope = self._current_scope()
        self._lock = threading.RLock()
        self._started = False
        self._finished = False
        self._unknown = False
        self._attempted = False
        self._capture = None
        self._result = None
        self._witness = None
        self._closure_bytes = None
        # Bind before the original recipe begins while the journal fence is live.
        self._journal._retain_fixed_test_witness_producer(self._claim, self)

    @staticmethod
    def for_journal_commit(producer, *, journal, claim, result):
        if (type(producer) is not RetainedFixedTestExecutionWitnessProducer
                or producer._journal is not journal or producer._claim is not claim
                or producer._witness is None or producer._binding.phase != "completed"
                or claim._witness_producer is not producer):
            _fail("fixed_test_usage_journal_commit_unavailable")
        producer._retained(active=False)
        if (not journal._fence_is_held(claim.command_id) or not claim._consumed or claim._revoked
                or journal._active_fixed_claims.get(claim.command_id) is not claim
                or not isinstance(result, Mapping) or result.get("command_id") != claim.command_id
                or result.get("state") != "succeeded" or type(result.get("result")) is not dict):
            _fail("fixed_test_usage_journal_result_conflict")
        parsed = parse_dag_fixed_test_outcome(canonical_json(result["result"]), request=producer._request)
        if parsed != producer._result:
            _fail("fixed_test_usage_journal_result_conflict")
        return producer._witness

    @staticmethod
    def closure_for_journal_commit(producer, *, journal, claim, result) -> bytes:
        """Return only the original sealed bytes under the terminal commit guard."""
        witness = RetainedFixedTestExecutionWitnessProducer.for_journal_commit(
            producer, journal=journal, claim=claim, result=result)
        raw = producer._closure_bytes
        if (type(raw) is not bytes or not 1 <= len(raw) <= 16384
                or len(raw) != witness.identity.closure_size
                or hashlib.sha256(raw).hexdigest() != witness.identity.closure_digest):
            _fail("fixed_test_usage_journal_closure_conflict")
        return raw

    def _current_scope(self) -> DagFixedTestExecutionScope:
        provider, request = self._provider, self._provider._request
        credential = provider._receiver.credential
        if type(credential) is not str or not credential:
            _fail("fixed_test_usage_credential_unavailable")
        return DagFixedTestExecutionScope(
            request.command_id, provider._command_digest, provider._args_hash,
            request.context_digest, request.dispatch_token, request.node_id,
            request.node_boot_id, hashlib.sha256(credential.encode("utf-8")).hexdigest(),
            canonical_digest(provider._source.admitted_context.source_input.receive_receipt.payload()),
            request.physical_resource_key, request.qualification_digest,
        )

    def _retained(self, *, active: bool = True) -> None:
        provider = self._provider
        if (getattr(provider, "_execution_witness_producer", None) is not self
                or provider._journal is not self._journal or provider._claim is not self._claim
                or provider._controller is not self._controller or provider._binding is not self._binding
                or provider._admission is not self._admission or provider._request is not self._request
                or provider._receiver.credential != self._credential or self._current_scope() != self._scope):
            self._unknown = True
            _fail("fixed_test_usage_retained_authority_conflict")
        if self._unknown:
            _fail("fixed_test_usage_boundary_unknown")
        if active:
            provider.assert_active()

    @property
    def scope(self) -> DagFixedTestExecutionScope:
        return self._scope

    def provider_invocation_attempt(self) -> None:
        """Any future provider adapter must enter here before external I/O."""
        with self._lock:
            self._attempted = True
            self._unknown = True
            _fail("fixed_test_usage_provider_invocation_forbidden")

    def execute_capture(self, *, should_cancel):
        """Own the actual fixed-recipe call, before recording a result exists."""
        with self._lock:
            self._retained()
            if self._started or self._binding.phase != "sealed_reobserved":
                self._unknown = True
                _fail("fixed_test_usage_execution_order_conflict")
            self._started = True
            try:
                # Use the concrete method, not a caller supplied callback or
                # arbitrary protocol implementing a claimed zero surface.
                from tools.platform.workflow_fixed_test_provider import RetainedLinuxFixedTestProvider
                capture = RetainedLinuxFixedTestProvider._execute_capture(
                    self._provider, should_cancel,
                )
                self._retained()
                if type(capture) is StoppedExecutionEvidence:
                    self._controller.validate_stopped_execution(capture)
                elif type(capture) is FixedTestProcessResult:
                    capture.__post_init__()
                else:
                    _fail("fixed_test_usage_capture_unavailable")
                self._capture = capture
                self._finished = True
                return capture
            except Exception:
                self._unknown = True
                raise

    def seal(self, *, result, closure, closure_authority, authority_proof):
        """Bind the completed result to the same preexecution boundary."""
        if type(result) is not DagFixedTestResult or type(self._capture) is not FixedTestProcessResult:
            _fail("fixed_test_usage_closure_authority_conflict")
        return self._seal(result=result, closure=closure, closure_authority=closure_authority,
                          authority_proof=authority_proof)

    def seal_stopped(self, *, result, stopped, closure, closure_authority, authority_proof):
        """Keep explicit stop authority disjoint from captured-report authority."""
        if (type(result) is not DagFixedTestStoppedResult or type(stopped) is not StoppedExecutionEvidence
                or stopped is not self._capture or closure_authority._stopped is not stopped):
            _fail("fixed_test_usage_stop_authority_conflict")
        self._controller.validate_stopped_execution(stopped)
        if result.terminal_reason != {"cancel": "cancelled", "timeout": "timed_out"}[stopped.reason]:
            _fail("fixed_test_usage_stop_reason_conflict")
        return self._seal(result=result, closure=closure, closure_authority=closure_authority,
                          authority_proof=authority_proof, stopped=True)

    def _seal(self, *, result, closure, closure_authority, authority_proof, stopped=False):
        with self._lock:
            try:
                self._retained()
                from tools.platform.workflow_fixed_test_provider import _ControllerClosureAuthority
                lifecycle = self._binding._lifecycle
                if (not self._started or not self._finished or self._attempted
                        or self._witness is not None or self._binding.phase != "published"
                        or type(result) is not (DagFixedTestStoppedResult if stopped else DagFixedTestResult)
                        or lifecycle._result is not self._capture or lifecycle._closure is not closure
                        or type(closure_authority) is not _ControllerClosureAuthority
                        or closure_authority is not getattr(self._provider, "_closure_authority", None)
                        or closure_authority._provider is not self._provider
                        or closure_authority._controller is not self._controller
                        or closure_authority._proof is not authority_proof
                        or closure_authority._envelope is not closure):
                    _fail("fixed_test_usage_closure_authority_conflict")
                proof = result.terminal_proof
                identity_builder = identity_from_retained_stopped_result if stopped else identity_from_retained_result
                identity = identity_builder(
                    proof=proof, result=result, closure=closure,
                    controller_authority=closure_authority,
                    credential_digest=self._scope.credential_digest,
                    source_receipt_digest=self._scope.source_receipt_digest,
                    authority_proof=authority_proof,
                )
                self._scope.bind(identity)
                physical = issue_physical_stop_witness(
                    identity=identity, proof=proof, closure=closure,
                    controller_authority=closure_authority,
                    authority_proof=authority_proof,
                )
                snapshot = NoProviderInvocationSnapshot(
                    self._scope.scope_digest, "dag-fixed-test-no-provider", 1, 0, 0, True,
                )
                zero = DagFixedTestProviderZeroWitness(
                    1, "dag-fixed-test-provider-zero-witness", identity,
                    "dag-fixed-test-no-provider", 1, self._scope.scope_digest,
                    hashlib.sha256(canonical_json(snapshot.payload())).hexdigest(), 0, 0,
                )
                self._witness = DagFixedTestExecutionWitness(
                    1, "dag-fixed-test-execution-witness", identity, physical, zero,
                )
                self._closure_bytes = closure.canonical_bytes
                self._result = result
                return self._witness
            except Exception:
                self._unknown = True
                raise

    def for_receipt(self, *, journal, command_id: str, result: Mapping[str, object]):
        """Read the retained witness only after this original journal succeeds."""
        with self._lock:
            self._retained(active=False)
            if (journal is not self._journal or command_id != self._scope.command_id
                    or self._binding.phase != "completed" or self._witness is None
                    or not isinstance(result, Mapping) or result.get("command_id") != command_id
                    or result.get("state") != "succeeded" or type(result.get("result")) is not dict):
                _fail("fixed_test_execution_witness_receipt_unavailable")
            parsed = parse_dag_fixed_test_outcome(canonical_json(result["result"]), request=self._request)
            stored = journal.get(command_id)
            if (parsed != self._result or stored is None or stored["state"] != "succeeded"
                    or stored["result"] != result):
                _fail("fixed_test_execution_witness_receipt_conflict")
            raw = self._witness.canonical_bytes
            return {"witness_bytes": raw, "witness_digest": hashlib.sha256(raw).hexdigest(),
                    "witness_size": len(raw)}


__all__ = ["RetainedFixedTestExecutionWitnessProducer"]
