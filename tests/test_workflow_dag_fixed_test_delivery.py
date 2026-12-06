"""Boundary probes for generation-pinned fixed-test delivery.

These tests use the original store, source exporter, frozen inputs and delivery
service.  DirectoryBackend supplies real recipe/report bytes only; it is not
Linux sandbox qualification. The v1 probe isolates current-head substitution.
The legacy service is also characterized as refusing schema-2; the dedicated
schema-2 consumer's positive publication path is covered separately.
"""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import pytest
from test_workflow_coding_delivery import (
    OWNER,
    REVIEWER,
    WORKSPACE,
    DeliveryFixture,
    review,
    run_tests,
)
from test_workflow_dag_preparation_receipts import _regenerate_step
from test_workflow_dag_prior_code_integration import make_prior_code_slice
from test_workflow_source import git, repo_with_commit

from hub.application.workflow_coding_delivery import (
    WorkflowCodingDeliveryError,
    WorkflowCodingDeliveryService,
)
from hub.domain.workflow_contract import parse_resolved, reference_values
from hub.domain.workflow_contract_types import ArtifactReference, NamedReference
from hub.domain.workflow_delivery import DeliveryOutput, DeliveryTarget, source_subject
from hub.domain.workflow_execution import ExecutionBinding
from hub.domain.workflow_identity import canonical_json, dispatch_token
from hub.domain.workflow_json import decode_snapshot
from hub.infrastructure.workflow_dag_code_publications import (
    prepare_prepared_code_publications,
)
from hub.infrastructure.workflow_dag_preparation_reader import (
    WorkflowDagPreparationReader,
)
from hub.infrastructure.workflow_delivery_repository import WorkflowDeliveryRepository
from hub.platform.workflow_source import extract_source_bundle
from hub.platform.workflow_validators import test_report_bytes as encode_test_report


def _export_generation(service, repo, base):
    return asyncio.run(service.export_source(
        repo, OWNER, WORKSPACE, repository_id="repo-a", base_commit=base,
        head_commit=git(repo, "rev-parse", "HEAD"),
        tree_id=git(repo, "rev-parse", "HEAD^{tree}"),
    ))


def _publish_source(service, path, exported, executor):
    raw = canonical_json({
        "schema_version": 1,
        "source_revision": reference_values((NamedReference("source", exported.revision),))[0],
        "executor_id": executor,
    })
    path.write_bytes(raw)
    manifest = service.artifacts.put_file(OWNER, WORKSPACE, path, content_type="application/json")
    publication = ArtifactReference(manifest["artifact_id"], manifest["sha256"], manifest["size"])
    outputs = (DeliveryOutput("source", "code_revision", publication),
               DeliveryOutput("source_bundle", "artifact", exported.revision.source_bundle))
    return publication, outputs, raw


def _replace_source_output(connection, workflow, step, generation, publication):
    connection.execute(
        "UPDATE workflow_artifact_refs SET artifact_id=?,sha256=?,size=? "
        "WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=? AND output_key='output:source'",
        (publication.artifact_id, publication.sha256, publication.size,
         OWNER, workflow, step, generation),
    )


def _advance_v1_producer(fixture: DeliveryFixture, tmp_path: Path):
    """Retain a legitimate old publication and install a legitimate new one."""
    repo = tmp_path / "repo"
    (repo / "generation.txt").write_text("generation two\n", encoding="utf-8")
    git(repo, "add", "generation.txt")
    git(repo, "commit", "-qm", "second producer generation")
    exported = _export_generation(fixture.service, repo, fixture.exported.revision.base_commit)
    publication, outputs, _ = _publish_source(
        fixture.service, tmp_path / "generation-two-publication.json", exported, "developer-2")
    source_contract = decode_snapshot(fixture.definition.steps[0].contract.snapshot)
    semantics = {key: source_contract[key] for key in ("input_refs", "context_refs")}
    subject = source_subject(exported.revision, outputs, semantics)
    with fixture.repository.transaction() as connection:
        # This is a retained-history fixture, not a new execution admission.
        row = dict(connection.execute(
            "SELECT * FROM workflow_steps WHERE owner_id=? AND workflow_id='workflow-a' "
            "AND step_key='develop' AND generation=1", (OWNER,),
        ).fetchone())
        connection.execute(
            "UPDATE workflow_steps SET is_current=0 WHERE owner_id=? AND workflow_id='workflow-a' "
            "AND step_key='develop'", (OWNER,),
        )
        row.update(generation=2, is_current=1, state="succeeded", subject_digest=subject)
        columns = ",".join(row)
        marks = ",".join("?" for _ in row)
        connection.execute(f"INSERT INTO workflow_steps({columns}) VALUES({marks})", tuple(row.values()))
        for output in outputs:
            ref = output.artifact
            connection.execute(
                "INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)",
                (OWNER, WORKSPACE, "workflow-a", "develop", 2, "output:" + output.output_key,
                 ref.artifact_id, ref.sha256, ref.size),
            )
    return exported, publication, subject


def _recipe_result(service, tmp_path, exported, subject):
    checkout = tmp_path / "historical-checkout"
    extract_source_bundle(service.artifacts, OWNER, WORKSPACE,
        exported.revision.source_bundle.artifact_id, checkout, expected_revision=exported.revision)
    result = run_tests(checkout, exported.revision, subject)
    assert result.passed and result.junit is not None
    assert encode_test_report(result, exported.revision) == result.raw_report
    assert hashlib.sha256(result.raw_report).hexdigest() == result.report_hash
    return result


def _assert_original_publication(fixture, target, result, receipt):
    """A GREEN result must include full original artifacts and evidence."""
    outputs = {item.output_key: item.artifact for item in receipt.outputs}
    assert set(outputs) == {"test_report", "junit"}
    assert receipt.subject_digest == result.subject_digest
    assert receipt.evidence_key is not None
    for key, raw in (("test_report", result.raw_report), ("junit", result.junit)):
        ref = outputs[key]
        assert fixture.store.read(OWNER, WORKSPACE, ref.artifact_id) == raw
        assert (ref.sha256, ref.size) == (hashlib.sha256(raw).hexdigest(), len(raw))
    with fixture.repository.transaction(write=False) as connection:
        evidence = connection.execute(
            "SELECT subject_digest,validator_ref,result,report_artifact_id,report_hash,report_size "
            "FROM workflow_evidence WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?",
            (OWNER, target.workflow_id, target.step_key, target.generation),
        ).fetchone()
        stored = connection.execute(
            "SELECT output_key,artifact_id,sha256,size FROM workflow_artifact_refs "
            "WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=? AND output_key LIKE 'output:%' "
            "ORDER BY output_key",
            (OWNER, target.workflow_id, target.step_key, target.generation),
        ).fetchall()
    report = outputs["test_report"]
    assert tuple(evidence) == (result.subject_digest, "test-report@1", "passed",
                               report.artifact_id, report.sha256, report.size)
    assert [tuple(row) for row in stored] == [
        ("output:" + key, ref.artifact_id, ref.sha256, ref.size)
        for key, ref in sorted(outputs.items())
    ]
    assert asyncio.run(fixture.service.record_test(target, result)) == receipt


def test_v1_delivery_refuses_current_source_that_differs_from_frozen_consumer(tmp_path: Path):
    """Characterize the existing v1 guard; this is not a DAG RED requirement."""
    fixture = DeliveryFixture(tmp_path)
    develop = fixture.start("develop")
    source_receipt = asyncio.run(fixture.service.record_source(
        develop, fixture.exported, executor_id="developer-1"))
    fixture.finish(develop)
    reviewer = fixture.start("review")
    asyncio.run(fixture.service.record_review(reviewer,
        review(fixture.exported.revision, subject=source_receipt.subject_digest), executor=REVIEWER))
    fixture.finish(reviewer)
    target = fixture.start("test")
    original, reference, _ = asyncio.run(fixture.service.source_context(target))
    assert original.source_generation == 1 and reference == fixture.exported.revision
    original_publication = next(item.artifact for item in original.source_outputs if item.output_key == "source")
    result = _recipe_result(fixture.service, tmp_path, fixture.exported, source_receipt.subject_digest)

    second, publication_two, subject_two = _advance_v1_producer(fixture, tmp_path)
    assert second.revision != fixture.exported.revision
    assert publication_two != original_publication and subject_two != source_receipt.subject_digest
    with fixture.repository.transaction(write=False) as connection:
        current = fixture.delivery._source(connection, target)
        frozen = connection.execute(
            "SELECT resolved_snapshot FROM workflow_steps WHERE owner_id=? AND workflow_id='workflow-a' "
            "AND step_key='test' AND generation=1", (OWNER,),
        ).fetchone()
        history = connection.execute(
            "SELECT generation,is_current FROM workflow_steps WHERE owner_id=? AND workflow_id='workflow-a' "
            "AND step_key='develop' ORDER BY generation", (OWNER,),
        ).fetchall()
    # Both generations are valid.  The failure is selection of the current
    # source, not a forged subject, corrupt publication or invalid archive.
    assert current[:2] == (2, subject_two)
    assert [(row[0], row[1]) for row in history] == [(1, 0), (2, 1)]
    assert parse_resolved(bytes(frozen[0])).contract.input_refs[0].reference == reference
    assert fixture.store.read(OWNER, WORKSPACE, original_publication.artifact_id)
    assert fixture.store.read(OWNER, WORKSPACE, reference.source_bundle.artifact_id)
    extract_source_bundle(fixture.store, OWNER, WORKSPACE, second.revision.source_bundle.artifact_id,
        tmp_path / "current-checkout", expected_revision=second.revision)

    # V1 binds the source to its own current linear delivery contract.  It
    # refuses the manually advanced producer/current-head mismatch and must
    # leave the original writer and ArtifactStore untouched.  DAG historical
    # delivery is covered separately by the schema-2 RED below.
    artifact_entries_before = tuple(sorted(path.name for path in fixture.store.root.iterdir()))
    with fixture.repository.transaction(write=False) as connection:
        revision_before = connection.execute(
            "SELECT revision FROM workflow_runs WHERE owner_id=? AND workflow_id='workflow-a'",
            (OWNER,),
        ).fetchone()[0]
        output_count_before = connection.execute(
            "SELECT count(*) FROM workflow_artifact_refs WHERE owner_id=? AND workflow_id='workflow-a' "
            "AND step_key='test' AND generation=1 AND output_key LIKE 'output:%'", (OWNER,),
        ).fetchone()[0]
        evidence_count_before = connection.execute(
            "SELECT count(*) FROM workflow_evidence WHERE owner_id=? AND workflow_id='workflow-a' "
            "AND step_key='test' AND generation=1", (OWNER,),
        ).fetchone()[0]
    with pytest.raises(WorkflowCodingDeliveryError, match="source_revision_mismatch"):
        asyncio.run(fixture.service.record_test(target, result))
    assert tuple(sorted(path.name for path in fixture.store.root.iterdir())) == artifact_entries_before
    with fixture.repository.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT revision FROM workflow_runs WHERE owner_id=? AND workflow_id='workflow-a'",
            (OWNER,),
        ).fetchone()[0] == revision_before
        assert connection.execute(
            "SELECT count(*) FROM workflow_artifact_refs WHERE owner_id=? AND workflow_id='workflow-a' "
            "AND step_key='test' AND generation=1 AND output_key LIKE 'output:%'", (OWNER,),
        ).fetchone()[0] == output_count_before == 0
        assert connection.execute(
            "SELECT count(*) FROM workflow_evidence WHERE owner_id=? AND workflow_id='workflow-a' "
            "AND step_key='test' AND generation=1", (OWNER,),
        ).fetchone()[0] == evidence_count_before == 0


def test_legacy_v1_delivery_service_refuses_schema2_workflow(tmp_path: Path):
    fixture = make_prior_code_slice(tmp_path)
    value = fixture.value
    delivery = WorkflowDeliveryRepository(value.workflows)
    service = WorkflowCodingDeliveryService(delivery, value.artifacts, clock=value.clock)
    repo, base, _, _ = repo_with_commit(tmp_path)
    (repo / "test_history.py").write_text("def test_history():\n    assert 6 * 7 == 42\n", encoding="utf-8")
    git(repo, "add", "test_history.py")
    git(repo, "commit", "-qm", "real historical fixed-test source")
    exported = _export_generation(service, repo, base)
    publication, _, raw = _publish_source(service, tmp_path / "historical-publication.json", exported, "developer-1")
    workflow = value.fixture.claim.workflow_id
    with value.workflows.transaction() as connection:
        _replace_source_output(connection, workflow, "producer-a", 1, publication)

    # The original coordinator and writer freeze the publication/source pin;
    # no hand-constructed DagProducerPin is used as authority.
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    reader = WorkflowDagPreparationReader(value.workflows)
    prepared = reader.read_metadata(OWNER, workflow, step_key="root", generation=1)
    material, = prepare_prepared_code_publications(prepared, value.artifacts)
    retained = reader.read(OWNER, workflow, step_key="root", generation=1, code_materials=(material,))
    frozen_snapshot = retained.consumer.step.resolved_snapshot
    subject = retained.producers[0].step.subject_digest
    _regenerate_step(value.fixture, "producer-a")
    (repo / "generation.txt").write_text("current producer generation two\n", encoding="utf-8")
    git(repo, "add", "generation.txt")
    git(repo, "commit", "-qm", "advance current DAG producer")
    second = _export_generation(service, repo, base)
    publication_two, _, _ = _publish_source(service, tmp_path / "current-publication.json", second, "developer-2")
    with value.workflows.transaction() as connection:
        _replace_source_output(connection, workflow, "producer-a", 2, publication_two)
    metadata = reader.read_metadata(OWNER, workflow, step_key="root", generation=1)
    historical, = prepare_prepared_code_publications(metadata, value.artifacts)
    retained = reader.read(OWNER, workflow, step_key="root", generation=1, code_materials=(historical,))
    assert not next(row for row in retained.producers if row.identity.step_key == "producer-a").is_current
    assert historical.producer.generation == 1
    assert historical.publication_artifact == publication and historical.raw == raw
    assert historical.source_bundle == exported.revision.source_bundle
    assert retained.consumer.step.resolved_snapshot == frozen_snapshot
    assert parse_resolved(frozen_snapshot).contract.input_refs[0].reference == exported.revision
    assert retained.input_artifacts[0].artifact == exported.revision.source_bundle
    assert publication_two != publication and second.revision != exported.revision

    # The schema-1 delivery repository must reject the schema-2 Workflow
    # marker. The dedicated fixed-test consumer owns that path and is tested
    # separately with original admission, command, journal and artifact facts.
    target = DeliveryTarget(workflow, "root", 1, metadata.scope.workflow_revision,
        ExecutionBinding(OWNER, WORKSPACE, "node-a", dispatch_token(OWNER, workflow, "root", 1),
                         retained.consumer.step.resolved_digest, "external", "fixed-test-boundary-probe"))
    before = tuple(sorted(path.name for path in value.artifacts.root.iterdir()))
    with pytest.raises(WorkflowCodingDeliveryError, match="workflow_schema_unsupported"):
        asyncio.run(service.source_context(target))
    assert tuple(sorted(path.name for path in value.artifacts.root.iterdir())) == before
