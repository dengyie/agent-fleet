"""Opt-in concrete orchestration of one retained Linux fixed-test execution.

The Node owner supplies the original admission source and already acquired
controller. This module never acquires or qualifies a host, accepts argv,
registers a production provider, releases occupancy, or settles usage. The
public Node composition still injects no provider by default.

Execution requires the original consumed NodeJournal first claim and its live
thread-local kernel fence. Source is read through the authenticated receiver,
materialized through the controller's exact write handle, sealed, and executed
using the controller's fixed recipe. Captured bytes are validated before the
controller confirms closure. The existing publisher and two-pass composer
produce a terminal result only after durable publication lineage is recorded.
"""
from __future__ import annotations

import hashlib
import platform
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from fleet_core.capability_execution import CapabilityExecutionContext
from fleet_core.platform_command import canonical_command_bytes, verify_command
from fleet_core.process.linux_sandbox_controller import (
    FixedTestProcessResult,
    LinuxSandboxController,
    SandboxClosureEvidence,
    SandboxControllerError,
    SourceMaterializationHandle,
    StoppedExecutionEvidence,
)
from fleet_core.remote_workflow_test import (
    RemoteTestError,
    RemoteTestResult,
    remote_test_executor_id,
)
from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestAuthorityIssuedClosure,
    DagFixedTestClosureIssuerProvenance,
    DagFixedTestPhysicalClosureFacts,
    validate_authority_issued_closure_against_terminal_proof,
)
from fleet_core.workflow.dag_fixed_test_closure_codec import (
    parse_dag_fixed_test_authority_issued_closure_bytes,
)
from fleet_core.workflow.dag_fixed_test_codec import (
    DagFixedTestRequest,
    DagFixedTestResult,
)
from fleet_core.workflow.dag_fixed_test_stopped import (
    DagFixedTestStoppedResult, parse_dag_fixed_test_outcome,
    stopped_execution_result_digest, stopped_proof,
)
from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag_fixed_test_composition import (
    DagFixedTestProvisionalClosure,
    DagFixedTestResultFacts,
    DagFixedTestTwoPassComposer,
)
from fleet_core.workflow.dag_fixed_test_lineage import (
    DagFixedTestClosurePublicationLineage,
)
from fleet_core.workflow.dag_fixed_test_provider_authority_binding import (
    DagFixedTestProviderAuthorityBinding,
)
from fleet_core.workflow.dag_fixed_test_provider_lifecycle import (
    DagFixedTestProviderLifecycle,
)
from fleet_core.workflow.identity import canonical_digest, canonical_json
from fleet_core.workflow.node_sandbox_identity import compare_pinned_identity
from fleet_core.workflow.remote_test_codec import encode_test_result
from fleet_core.workflow.source import extract_source_stream_to_fd
from fleet_core.workflow.validators import (
    CODING_DELIVERY_TEST_RECIPE,
    FixedTestCapture,
    FixedTestRunner,
)
from tools.platform.artifact_transfer import ArtifactReceiver
from tools.platform.journal import NodeJournal, _FixedTestFirstClaim
from tools.platform.linux_sandbox_slot_authority import (
    LinuxSandboxSlotAnchors,
    observe_retained_linux_slot,
)
from tools.platform.workflow_fixed_test_admission import (
    FixedTestAdmissionSource,
    resolve_trusted_fixed_test_admission,
)
from tools.platform.workflow_fixed_test_closure import (
    RetainedClosurePublication,
    TerminalClosurePublisher,
)
from tools.platform.workflow_remote_test import FixedTestExecutionAdmission


def _linux_runtime() -> bool:
    return sys.platform.startswith("linux")


class _ControllerClosureAuthority:
    """Translate only the exact retained controller's confirmed closure."""

    def __init__(self, provider: RetainedLinuxFixedTestProvider, evidence: SandboxClosureEvidence,
                 *, stopped: StoppedExecutionEvidence | None = None):
        self._provider = provider
        self._controller = provider._controller
        self._evidence = evidence
        self._snapshot = self._values(evidence)
        self._proof = None
        self._facts = None
        self._envelope = None
        self._stopped = stopped

    @staticmethod
    def _values(value: SandboxClosureEvidence) -> tuple:
        value.__post_init__()
        return (value.scope_id, value.cgroup_digest, value.observation_digest,
                value.process_digest, value.resource_digest)

    def _check(self) -> None:
        self._provider.assert_active()
        if self._stopped is not None:
            self._controller.validate_stopped_execution(self._stopped)
            if self._stopped.closure is not self._evidence:
                self._provider._fail("dag_fixed_test_provider_stop_closure_conflict")
        evidence = self._controller.confirm_closed()
        if (type(evidence) is not SandboxClosureEvidence or evidence is not self._evidence
                or self._values(evidence) != self._snapshot):
            self._provider._fail("dag_fixed_test_provider_closure_identity_conflict")

    @property
    def issuer_provenance(self):
        self._check()
        return self._provider._issuer

    def issue_closure_facts(self, *, proof):
        self._check()
        if self._proof is not None:
            self._provider._fail("dag_fixed_test_provider_closure_duplicate")
        self._proof = proof
        self._facts = DagFixedTestPhysicalClosureFacts(*self._snapshot)
        return self._facts

    def assert_owns_closure_facts(self, *, proof, facts) -> None:
        self._check()
        if proof is not self._proof or facts is not self._facts:
            self._provider._fail("dag_fixed_test_provider_closure_facts_identity_conflict")
        if tuple(facts.payload().values()) != self._snapshot:
            self._provider._fail("dag_fixed_test_provider_closure_facts_changed")

    def assert_owns_closure(self, *, owner_id, workspace_id, closure_bytes) -> None:
        self._check()
        context = self._provider._source.admitted_context
        if (self._envelope is None or (owner_id, workspace_id, closure_bytes) != (
                context.owner_id, context.workspace_id, self._envelope.canonical_bytes)):
            self._provider._fail("dag_fixed_test_provider_closure_scope_conflict")


class RetainedLinuxFixedTestProvider:
    """One command, one acquired controller, no recovery dispatch.

    ``enabled`` defaults to false and is a trusted composition choice. Setting
    it cannot manufacture the controller's kernel authority or the original
    admission, first claim, source receipt, and fence required by execution.
    A new provider is required for a new command; terminal or unknown instances
    cannot retry. No operation calls ``controller.release``.
    """

    def __init__(self, *, source: FixedTestAdmissionSource, controller: LinuxSandboxController,
                 anchors: LinuxSandboxSlotAnchors, receiver: ArtifactReceiver,
                 journal: NodeJournal, publisher: TerminalClosurePublisher,
                 issuer: DagFixedTestClosureIssuerProvenance, staging_directory: Path,
                 clock: Callable[[], float] = time.time, enabled: bool = False) -> None:
        if (type(source) is not FixedTestAdmissionSource or type(controller) is not LinuxSandboxController
                or type(anchors) is not LinuxSandboxSlotAnchors or type(receiver) is not ArtifactReceiver
                or type(journal) is not NodeJournal or type(publisher) is not TerminalClosurePublisher
                or type(issuer) is not DagFixedTestClosureIssuerProvenance
                or type(enabled) is not bool or not callable(clock)):
            raise RemoteTestError("dag_fixed_test_provider_configuration_invalid")
        anchors.__post_init__()
        issuer.__post_init__()
        self._source, self._controller, self._anchors = source, controller, anchors
        self._receiver, self._journal, self._publisher = receiver, journal, publisher
        self._issuer, self._clock, self._enabled = issuer, clock, enabled
        self._staging = Path(staging_directory)
        self._resources = (source, controller, anchors, receiver, journal, publisher, issuer,
                           source.admitted_context, source.qualification, source.pin_resolver)
        self._snapshots = (source.admitted_context.canonical_bytes, source.qualification.canonical_bytes,
                           canonical_json(issuer.payload()),
                           (anchors.node_id, anchors.node_boot_id, anchors.host_ref, anchors.namespace_ref,
                            anchors.resource_anchor_digest, anchors.host_identity_digest, anchors.namespace_identity_digest))
        self._journal_identity = journal._execution_identity
        self._binding = DagFixedTestProviderAuthorityBinding(DagFixedTestProviderLifecycle())
        self._request = self._command = self._capability = self._admission = self._claim = None
        self._command_bytes = self._signature = self._initial_observation = self._sealed_observation = None
        self._root = self._controller_fd_identity = None
        self._command_digest = self._args_hash = None
        self._execution_witness_producer = None
        self._closure_authority = None
        self._lock = threading.RLock()

    @property
    def outcome(self):
        return self._binding.outcome

    @property
    def available(self) -> bool:
        return bool(self._enabled is True and _linux_runtime()
                    and self._receiver.available and self._publisher.enabled is True
                    and self._journal_identity is not None
                    and self._binding.phase not in {"unknown", "completed"})

    def closure_publication_for_receipt(self, *, journal: NodeJournal, command_id: str,
                                        result: Mapping[str, object]) -> dict[str, object]:
        """Read the exact published closure named by this command's journal.

        This is a read-only transport accessor.  It cannot create lineage,
        retry publication, or change provider occupancy.  Every value comes
        from the same NodeJournal row and owner-scoped ArtifactStore object
        used by the retained publisher.
        """
        if journal is not self._journal or type(command_id) is not str or command_id != self._request.command_id:
            raise RemoteTestError("dag_fixed_test_closure_lineage_unavailable", uncertain=True)
        if not isinstance(result, Mapping) or type(result.get("result")) is not dict:
            raise RemoteTestError("dag_fixed_test_closure_result_unavailable", uncertain=True)
        try:
            state = result.get("state")
            if state != "succeeded" or result.get("command_id") != command_id:
                raise ValueError("terminal_result_binding")
            parsed = parse_dag_fixed_test_outcome(canonical_json(result["result"]), request=self._request)
            lineage = journal.fixed_test_closure_lineage(command_id)
            if (lineage is None or lineage.publication_state != "published"
                    or lineage.command_id != command_id
                    or lineage.execution_result_digest != parsed.execution_result_digest
                    or lineage.source_receipt_digest != canonical_digest(
                        self._source.admitted_context.source_input.receive_receipt.payload())):
                raise ValueError("lineage_binding")
            if (type(lineage.artifact_digest) is not str or type(lineage.artifact_size) is not int
                    or lineage.artifact_id != "dag-fixed-test-closure-" + lineage.artifact_digest
                    or not 1 <= lineage.artifact_size <= 16384):
                raise ValueError("lineage_artifact")
            store = self._publisher.artifact_store
            context = self._source.admitted_context
            manifest = store.get(context.owner_id, context.workspace_id, lineage.artifact_id)
            expected_provenance = {
                "type": "dag-fixed-test-physical-closure",
                "owner_id": context.owner_id,
                "workspace_id": context.workspace_id,
                "closure_digest": lineage.artifact_digest,
            }
            if (type(manifest) is not dict
                    or (manifest.get("artifact_id"), manifest.get("owner_id"), manifest.get("workspace_id"),
                        manifest.get("name"), manifest.get("size"), manifest.get("sha256"),
                        manifest.get("content_type"), manifest.get("schema_version"),
                        manifest.get("provenance_ref")) != (
                            lineage.artifact_id, context.owner_id, context.workspace_id,
                            "dag-fixed-test-physical-closure.json", lineage.artifact_size,
                            lineage.artifact_digest, "application/json", 2, expected_provenance)):
                raise ValueError("artifact_manifest")
            closure_bytes = store.read(context.owner_id, context.workspace_id, lineage.artifact_id)
            if (type(closure_bytes) is not bytes or len(closure_bytes) != lineage.artifact_size
                    or hashlib.sha256(closure_bytes).hexdigest() != lineage.artifact_digest):
                raise ValueError("artifact_bytes")
            issued = parse_dag_fixed_test_authority_issued_closure_bytes(closure_bytes)
            if issued.canonical_bytes != closure_bytes:
                raise ValueError("artifact_canonical")
            validate_authority_issued_closure_against_terminal_proof(
                issued, parsed.terminal_proof,
            )
            evidence = parsed.terminal_proof.closure_evidence
            if (type(evidence) is not tuple or len(evidence) != 1
                    or (evidence[0].artifact_id, evidence[0].sha256, evidence[0].size) != (
                        lineage.artifact_id, lineage.artifact_digest, lineage.artifact_size)):
                raise ValueError("terminal_evidence")
            journal_witness = journal.fixed_test_execution_witness(command_id)
            if (not isinstance(journal_witness, Mapping)
                    or type(journal_witness.get("receipt_digest")) is not str
                    or len(journal_witness["receipt_digest"]) != 64
                    or any(char not in "0123456789abcdef"
                           for char in journal_witness["receipt_digest"])):
                raise ValueError("terminal_receipt")
            return {
                "closure_bytes": closure_bytes,
                "closure_digest": lineage.artifact_digest,
                "closure_size": lineage.artifact_size,
                "source_receipt_digest": journal_witness["receipt_digest"],
                "publication_state": "published",
            }
        except RemoteTestError:
            raise
        except Exception as exc:
            raise RemoteTestError("dag_fixed_test_closure_publication_unavailable", uncertain=True) from exc

    def execution_witness_for_receipt(self, *, journal: NodeJournal, command_id: str,
                                       result: Mapping[str, object]) -> dict[str, object]:
        """Read this provider's original pre-execution witness authority."""
        if self._execution_witness_producer is None:
            raise RemoteTestError("dag_fixed_test_execution_witness_unavailable", uncertain=True)
        return self._execution_witness_producer.for_receipt(
            journal=journal, command_id=command_id, result=result)

    def _fail(self, code: str) -> None:
        self._binding.mark_unknown(code)
        raise RemoteTestError(code, uncertain=True)

    def _check_resources(self) -> None:
        current = (self._source, self._controller, self._anchors, self._receiver, self._journal,
                   self._publisher, self._issuer, self._source.admitted_context,
                   self._source.qualification, self._source.pin_resolver)
        if any(before is not after for before, after in zip(self._resources, current)):
            self._fail("dag_fixed_test_provider_resource_identity_conflict")
        anchors = self._anchors
        snapshots = (self._source.admitted_context.canonical_bytes, self._source.qualification.canonical_bytes,
                     canonical_json(self._issuer.payload()),
                     (anchors.node_id, anchors.node_boot_id, anchors.host_ref, anchors.namespace_ref,
                      anchors.resource_anchor_digest, anchors.host_identity_digest, anchors.namespace_identity_digest))
        if snapshots != self._snapshots:
            self._fail("dag_fixed_test_provider_resource_snapshot_conflict")

    def assert_active(self) -> None:
        """Use the original live journal fence as the publication guard."""
        self._check_resources()
        if self._binding.phase in {"unknown", "completed"}:
            self._fail("dag_fixed_test_provider_terminal_duplicate")
        request = self._request
        if request is None or not NodeJournal._fence_is_held(self._journal, request.command_id):
            self._fail("dag_fixed_test_provider_execution_fence_lost")
        claim = self._journal._active_fixed_claims.get(request.command_id)
        if (type(claim) is not _FixedTestFirstClaim or claim is not self._claim
                or claim._journal is not self._journal or not claim._consumed or claim._revoked
                or (claim.command_digest, claim.args_hash) != (self._command_digest, self._args_hash)):
            self._fail("dag_fixed_test_provider_first_claim_unavailable")
        if (self._journal._execution_identity is not self._journal_identity
                or self._journal._load_execution_identity() != self._journal_identity):
            self._fail("dag_fixed_test_provider_journal_identity_conflict")

    def _guard(self, operation):
        try:
            return operation()
        except Exception as exc:
            code = getattr(exc, "code", "dag_fixed_test_provider_operation_uncertain")
            if type(code) is not str or not code or len(code) > 96:
                code = "dag_fixed_test_provider_operation_uncertain"
            self._binding.mark_unknown(code)
            raise RemoteTestError(code, uncertain=True) from exc

    def prepare(self, *, command: Mapping[str, Any], request: DagFixedTestRequest,
                context: CapabilityExecutionContext, command_digest: str,
                args_hash: str) -> FixedTestExecutionAdmission:
        with self._lock:
            return self._guard(lambda: self._prepare(command, request, context, command_digest, args_hash))

    def _prepare(self, command, request, context, command_digest, args_hash):
        if not self.available or self._binding.phase != "created":
            self._fail("dag_fixed_test_provider_execution_unavailable")
        self._check_resources()
        self._request, self._command, self._capability = request, command, context
        self._command_digest, self._args_hash = command_digest, args_hash
        self._claim = self._journal._active_fixed_claims.get(request.command_id)
        if type(self._claim) is not _FixedTestFirstClaim or not self._claim._consumed:
            self._fail("dag_fixed_test_provider_first_claim_unavailable")
        self.assert_active()
        if not verify_command(command, self._receiver.public_key):
            self._fail("invalid_signature")
        trusted = resolve_trusted_fixed_test_admission(
            self._source, command=command, request=request, capability_context=context,
            command_digest=command_digest, args_hash=args_hash, now=self._clock(),
            workspace=self._source.admitted_context.workspace_id,
            current_node_boot_id=self._anchors.node_boot_id,
        )
        if self._anchors.node_id != request.node_id or self._receiver.node_id != request.node_id:
            self._fail("dag_fixed_test_provider_node_conflict")
        initial = observe_retained_linux_slot(self._controller, self._anchors)
        compare_pinned_identity(trusted.pin, initial)
        qualified = trusted.qualification
        if (qualified.host_identity_digest, qualified.namespace_identity_digest, qualified.launcher_digest,
                qualified.profile_digest, qualified.runtime_digest, qualified.resource_limits) != (
                initial.host_identity_digest, initial.namespace_identity_digest, initial.launcher_digest,
                initial.profile_digest, initial.runtime_digest, initial.resource_limits):
            self._fail("dag_fixed_test_provider_qualification_conflict")
        self._initial_observation = canonical_json(initial.payload())
        self._root = self._controller.root_authority
        self._controller_fd_identity = self._controller.retained_slot_snapshot().controller_fd_identity
        self._command_bytes, self._signature = canonical_command_bytes(command), command["signature"]
        self._admission = FixedTestExecutionAdmission(trusted.admitted_context, qualified, trusted.pin)
        self._binding.prepare(authority=self, admission=self._admission)
        from .workflow_fixed_test_execution_witness import (
            RetainedFixedTestExecutionWitnessProducer,
        )
        self._execution_witness_producer = RetainedFixedTestExecutionWitnessProducer(provider=self)
        return self._admission

    def assert_retained_authority(self, *, admission, request, command_digest, args_hash) -> None:
        with self._lock:
            def check():
                self.assert_active()
                if (admission is not self._admission or request is not self._request
                        or admission.admitted_context is not self._source.admitted_context
                        or admission.qualification is not self._source.qualification
                        or (command_digest, args_hash) != (self._command_digest, self._args_hash)):
                    self._fail("dag_fixed_test_provider_admission_identity_conflict")
                pin = self._source.pin_resolver.resolve_pin(
                    admitted_context=admission.admitted_context, qualification=admission.qualification,
                    command_digest=command_digest)
                if pin is not admission.pin:
                    self._fail("dag_fixed_test_provider_pin_identity_conflict")
            self._guard(check)

    def _observe(self, *, sealed=False):
        self.assert_active()
        snapshot = self._controller.retained_slot_snapshot()
        if (snapshot.root_authority is not self._root
                or snapshot.controller_fd_identity != self._controller_fd_identity):
            self._fail("dag_fixed_test_provider_controller_identity_conflict")
        observation = observe_retained_linux_slot(self._controller, self._anchors)
        raw = canonical_json(observation.payload())
        expected = self._sealed_observation if sealed else self._initial_observation
        if raw != expected:
            self._fail("dag_fixed_test_provider_slot_changed")
        return observation

    def verify_admission(self, *, admission, request, command_digest, args_hash, now) -> None:
        with self._lock:
            def verify():
                self.assert_retained_authority(admission=admission, request=request,
                    command_digest=command_digest, args_hash=args_hash)
                qualified = admission.qualification
                if not qualified.qualified_at <= now < qualified.valid_until:
                    self._fail("dag_fixed_test_provider_qualification_expired")
                self._observe()
                if self._binding.phase == "prepared":
                    self._binding.verify_admission(authority=self, admission=admission)
                elif self._binding.phase != "admission_verified":
                    self._fail("dag_fixed_test_provider_admission_order_conflict")
            self._guard(verify)

    def _cancelled(self, should_cancel) -> None:
        self.assert_active()
        now = self._clock()
        qualification = self._admission.qualification
        if should_cancel() or now >= self._command["expires_at"]:
            self._fail("remote_test_cancelled")
        if not qualification.qualified_at <= now < qualification.valid_until:
            self._fail("dag_fixed_test_provider_qualification_expired")

    def _execute_capture(self, should_cancel):
        finished, cancelled = threading.Event(), threading.Event()
        errors = []
        execution_error = None
        capture = None
        # A recipe timeout is an explicit stop request at the original
        # controller, never an inference from exit code or missing output.
        deadline = time.monotonic() + self._controller.profile.limits.timeout_seconds

        def monitor():
            while not finished.wait(0.05):
                try:
                    now = self._clock()
                    reason = None
                    qualified = self._admission.qualification
                    if not qualified.qualified_at <= now < qualified.valid_until:
                        # Expired qualification is loss of authority, not a
                        # trusted cancellation result.
                        raise RemoteTestError("dag_fixed_test_provider_qualification_expired", uncertain=True)
                    if now >= self._command["expires_at"] or time.monotonic() >= deadline:
                        reason = "timeout"
                    elif should_cancel():
                        reason = "cancel"
                    if reason is not None:
                        cancelled.set()
                        self._controller.request_stop(reason)
                        return
                except Exception as exc:
                    errors.append(exc)
                    cancelled.set()
                    try:
                        self._controller.stop()
                    except Exception:
                        pass
                    return

        watcher = threading.Thread(target=monitor, name="fixed-test-cancellation", daemon=True)
        watcher.start()
        try:
            capture = self._controller.execute()
        except Exception as exc:
            execution_error = exc
        finally:
            finished.set()
            watcher.join(timeout=1)
        if watcher.is_alive() or errors:
            self._fail("dag_fixed_test_provider_cancellation_uncertain")
        if cancelled.is_set():
            if not isinstance(execution_error, SandboxControllerError):
                self._fail("dag_fixed_test_provider_cancellation_uncertain")
            stopped = self._controller.confirm_stopped_execution()
            self._controller.validate_stopped_execution(stopped)
            return stopped
        if execution_error is not None:
            raise execution_error
        return capture

    def execute(self, *, command, request, context, command_digest, args_hash,
                admission, should_cancel) -> DagFixedTestResult | DagFixedTestStoppedResult:
        with self._lock:
            return self._guard(lambda: self._execute(command, request, context, command_digest,
                                                     args_hash, admission, should_cancel))

    def _execute(self, command, request, context, command_digest, args_hash, admission, should_cancel):
        self.verify_admission(admission=admission, request=request, command_digest=command_digest,
                              args_hash=args_hash, now=self._clock())
        if (command is not self._command or context is not self._capability
                or canonical_command_bytes(command) != self._command_bytes
                or command["signature"] != self._signature):
            self._fail("dag_fixed_test_provider_command_identity_conflict")
        self._cancelled(should_cancel)
        receipt = admission.admitted_context.source_input.receive_receipt
        with self._receiver.open_received_for_step(
                receipt.payload(), workspace_id=admission.admitted_context.workspace_id,
                workflow_id=request.workflow_id, step_key=request.step_key,
                generation=request.generation, ref_key=request.source_alias,
                input_digest=admission.admitted_context.resolved_digest) as source_stream:
            self._cancelled(should_cancel)
            handle = self._controller.open_source_materialization()
            if type(handle) is not SourceMaterializationHandle:
                self._fail("dag_fixed_test_provider_materialization_handle_invalid")
            try:
                self._binding.open_materialization(authority=self, source_receipt=receipt,
                                                    materialization_handle=handle)
                entries = extract_source_stream_to_fd(source_stream, handle.fileno(),
                    expected=request.source_revision, should_cancel=should_cancel)
                self._cancelled(should_cancel)
                self._binding.record_materialized(authority=self, source_receipt=receipt,
                    materialization_handle=handle, entries=entries)
            finally:
                handle.close()
            self.assert_active()
            self._binding.close_materialization(authority=self, source_receipt=receipt,
                                               materialization_handle=handle)
        before = self._observe()
        self._controller.seal_source()
        after = observe_retained_linux_slot(self._controller, self._anchors)
        previous, current = before.payload(), after.payload()
        previous.pop("control_domain_digest")
        current.pop("control_domain_digest")
        if previous != current or before.control_domain_digest == after.control_domain_digest:
            self._fail("dag_fixed_test_provider_seal_transition_conflict")
        self._sealed_observation = canonical_json(after.payload())
        self._observe(sealed=True)
        self._binding.seal_reobserve(authority=self, source_receipt=receipt,
                                    materialization_handle=handle, observation=after)
        self._cancelled(should_cancel)
        capture = self._execution_witness_producer.execute_capture(should_cancel=should_cancel)
        self._binding.execute_once(authority=self, result=capture)
        if type(capture) is StoppedExecutionEvidence:
            return self._finish_stopped(capture, handle)
        self._cancelled(should_cancel)
        self._observe(sealed=True)
        if type(capture) is not FixedTestProcessResult:
            self._fail("dag_fixed_test_provider_capture_invalid")
        capture.__post_init__()
        recipe = CODING_DELIVERY_TEST_RECIPE
        if self._controller.profile.argv != recipe.argv:
            self._fail("dag_fixed_test_provider_recipe_conflict")
        environment = canonical_json({
            "scope": "adapter_host", "os": platform.system(), "architecture": platform.machine(),
            "python_version": platform.python_version(),
            "backend": "fleet_core.process.linux_sandbox_controller.LinuxSandboxController",
            "recipe_argv_sha256": canonical_digest(list(recipe.argv)),
            "launcher_sha256": admission.qualification.launcher_digest,
        })
        validated = FixedTestRunner().validate_captured(request.source_revision, request.subject_digest,
            FixedTestCapture(capture.returncode, capture.stdout, capture.stderr, capture.junit),
            recipe_id=recipe.recipe_id, executor_id=remote_test_executor_id(request.node_id),
            environment_snapshot=environment)
        self._binding.validate_captured(authority=self, result=capture)
        self._cancelled(should_cancel)
        self._controller.stop()
        evidence = self._controller.confirm_closed()
        if type(evidence) is not SandboxClosureEvidence or evidence.scope_id != self._controller.scope_id:
            self._fail("dag_fixed_test_provider_closure_invalid")
        self.assert_active()
        self._binding.close(authority=self, materialization_handle=handle)
        closure_authority = _ControllerClosureAuthority(self, evidence)
        self._closure_authority = closure_authority
        wire = RemoteTestResult.parse(encode_test_result(validated, request.source_revision))
        facts = DagFixedTestResultFacts.from_request(request, wire, command_digest=command_digest,
                                                   args_hash=args_hash)
        provisional = DagFixedTestProvisionalClosure.from_retained_authority(facts, closure_authority)
        closure_authority._envelope = provisional.issued_closure
        self._binding.issue_closure(authority=self, closure=provisional.issued_closure)
        self._cancelled(should_cancel)
        publication = self._publisher.publish(RetainedClosurePublication(
            admission.admitted_context.owner_id, admission.admitted_context.workspace_id,
            provisional.issued_closure.canonical_bytes, closure_authority, self, self._staging,
            provisional.issued_closure, provisional.provisional_proof,
        ))
        self.assert_active()
        artifact = publication.artifact
        lineage = DagFixedTestClosurePublicationLineage(
            1, "dag-fixed-test-closure-publication-lineage", request.command_id, command_digest,
            args_hash, request.context_digest, request.binding_digest, request.node_id,
            request.node_boot_id, request.physical_resource_key, request.qualification_digest,
            facts.execution_result_digest, publication.state,
            None if artifact is None else artifact.artifact_id,
            None if artifact is None else artifact.sha256,
            None if artifact is None else artifact.size, canonical_digest(receipt.payload()),
            publication.error_code,
        )
        self._journal.record_fixed_test_closure_lineage(self._claim, lineage, now=self._clock())
        self._binding.publish(authority=self, publication=publication)
        self._cancelled(should_cancel)
        result = DagFixedTestTwoPassComposer(provisional).compose(publication)
        self.assert_active()
        self._execution_witness_producer.seal(
            result=result, closure=provisional.issued_closure,
            closure_authority=closure_authority,
            authority_proof=provisional.provisional_proof)
        # The lifecycle's exact-result identity tracks the controller capture
        # from execute_once through validate_captured.  The DAG result is a
        # new immutable envelope produced by the two-pass composer, so pass
        # the original capture to the lifecycle while returning the composed
        # terminal result through the provider protocol.
        self._binding.assemble(authority=self, result=capture)
        return result

    def _finish_stopped(self, stopped: StoppedExecutionEvidence, handle) -> DagFixedTestStoppedResult:
        """Publish a stop outcome using only the retained in-flight authority."""
        self.assert_active()
        self._check_stopped_qualification()
        self._controller.validate_stopped_execution(stopped)
        request = self._request
        reason = {"cancel": "cancelled", "timeout": "timed_out"}[stopped.reason]
        self._binding.confirm_stopped(authority=self, result=stopped)
        self._binding.close_stopped(authority=self, materialization_handle=handle)
        authority = _ControllerClosureAuthority(self, stopped.closure, stopped=stopped)
        self._closure_authority = authority
        result_digest = stopped_execution_result_digest(request, reason=reason)
        provisional = stopped_proof(request, reason=reason, command_digest=self._command_digest,
            args_hash=self._args_hash, artifact=ArtifactReference(
                "provisional-dag-fixed-test-closure-" + result_digest, "0" * 64, 0))
        closure = DagFixedTestAuthorityIssuedClosure.from_retained_authority(provisional, authority)
        authority._envelope = closure
        self._binding.issue_closure(authority=self, closure=closure)
        context = self._source.admitted_context
        publication = self._publisher.publish(RetainedClosurePublication(
            context.owner_id, context.workspace_id, closure.canonical_bytes,
            authority, self, self._staging, closure, provisional))
        self.assert_active()
        self._check_stopped_qualification()
        artifact = publication.artifact
        lineage = DagFixedTestClosurePublicationLineage(
            1, "dag-fixed-test-closure-publication-lineage", request.command_id,
            self._command_digest, self._args_hash, request.context_digest,
            request.binding_digest, request.node_id, request.node_boot_id,
            request.physical_resource_key, request.qualification_digest, result_digest,
            publication.state, None if artifact is None else artifact.artifact_id,
            None if artifact is None else artifact.sha256, None if artifact is None else artifact.size,
            canonical_digest(context.source_input.receive_receipt.payload()), publication.error_code)
        self._journal.record_fixed_test_closure_lineage(self._claim, lineage, now=self._clock())
        self._binding.publish(authority=self, publication=publication)
        self.assert_active()
        self._check_stopped_qualification()
        if (publication.state != "published" or artifact is None
                or artifact.artifact_id != "dag-fixed-test-closure-" + closure.closure_digest
                or artifact.sha256 != closure.closure_digest
                or artifact.size != len(closure.canonical_bytes)):
            self._fail("dag_fixed_test_provider_stop_publication_uncertain")
        proof = stopped_proof(request, reason=reason, command_digest=self._command_digest,
            args_hash=self._args_hash, artifact=artifact)
        result = DagFixedTestStoppedResult.from_request(request, reason=reason, proof=proof)
        self._execution_witness_producer.seal_stopped(result=result, stopped=stopped,
            closure=closure, closure_authority=authority, authority_proof=provisional)
        self._binding.assemble(authority=self, result=stopped)
        return result

    def _check_stopped_qualification(self) -> None:
        qualified = self._admission.qualification
        if not qualified.qualified_at <= self._clock() < qualified.valid_until:
            self._fail("dag_fixed_test_provider_qualification_expired")


__all__ = ["RetainedLinuxFixedTestProvider"]
