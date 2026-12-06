"""Original coordinator and signed Node receive flow for prior code outputs."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

import pytest

from fleet_core.workflow.contract import reference_values
from fleet_core.workflow.contract_types import (
    ArtifactReference,
    CodeRevisionReference,
    NamedReference,
)
from fleet_core.workflow.identity import canonical_json
from hub.domain.artifact_receive import ReceiveRequest
from hub.domain.workflow_contract import parse_resolved
from hub.domain.workflow_errors import WorkflowValidationError
from hub.infrastructure.artifact_input_repository import node_input_receipts_ready
from hub.infrastructure.workflow_dag_code_publications import (
    prepare_prepared_code_publications,
)
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_dag_preparation_reader import (
    WorkflowDagPreparationReader,
)
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from tests.test_workflow_dag import definition, parse, step
from tests.test_workflow_dag_migration import inventory
from tests.test_workflow_dag_preparation_integration import (
    EXECUTION_TABLES,
    make_original_slice,
)
from tests.test_workflow_dag_preparation_receipts import _regenerate_step
from tests.test_workflow_repository import OWNER, WORKSPACE


@dataclass
class PriorCodeSlice:
    value: object
    publication: ArtifactReference
    revision: CodeRevisionReference
    raw: bytes

    def history(self):
        reader = WorkflowDagPreparationReader(self.value.workflows)
        metadata = reader.read_metadata(
            OWNER, self.value.fixture.claim.workflow_id, step_key="root", generation=1
        )
        materials = prepare_prepared_code_publications(metadata, self.value.artifacts)
        return reader.read(
            OWNER,
            self.value.fixture.claim.workflow_id,
            step_key="root",
            generation=1,
            code_materials=materials,
        ), materials

    def readiness(self):
        history, materials = self.history()
        with self.value.workflows.transaction(write=False) as connection:
            return node_input_receipts_ready(
                connection,
                owner=OWNER,
                workflow=self.value.fixture.claim.workflow_id,
                generation=1,
                resolved=parse_resolved(history.consumer.step.resolved_snapshot),
                target="node-a",
                public_key=self.value.fixture.public_key,
                now=self.value.clock(),
                code_materials=materials,
            )

    def hide_publication(self):
        content = self.value.artifacts.root / self.publication.artifact_id / "content"
        content.rename(content.with_name("unavailable-content"))


def make_prior_code_slice(tmp_path):
    # ArtifactReceiver opens every path component with O_NOFOLLOW; on macOS
    # tempfile may return /var even though that path aliases /private/var.
    tmp_path = tmp_path.resolve()
    value = make_original_slice(tmp_path, family="prior_code")
    with value.workflows.transaction(write=False) as connection:
        source = connection.execute(
            "SELECT artifact_id,sha256,size FROM workflow_artifact_refs "
            "WHERE owner_id=? AND workflow_id=? AND step_key='producer-a' AND generation=1 "
            "AND output_key='output:source'",
            (OWNER, value.fixture.claim.workflow_id),
        ).fetchone()
    bundle = ArtifactReference(*tuple(source))
    revision = CodeRevisionReference(
        "fixture-repository", "a" * 40, "b" * 40, "c" * 40, bundle
    )
    raw = canonical_json(
        {
            "schema_version": 1,
            "executor_id": "fixture-executor",
            "source_revision": reference_values((NamedReference("source", revision),))[
                0
            ],
        }
    )
    path = tmp_path / "prior-code-publication.json"
    path.write_bytes(raw)
    manifest = value.artifacts.put_file(
        OWNER, WORKSPACE, path, content_type="application/json"
    )
    publication = ArtifactReference(
        manifest["artifact_id"], manifest["sha256"], manifest["size"]
    )
    with value.workflows.transaction() as connection:
        connection.execute(
            "UPDATE workflow_artifact_refs SET artifact_id=?,sha256=?,size=? "
            "WHERE owner_id=? AND workflow_id=? AND step_key='producer-a' AND generation=1 "
            "AND output_key='output:source'",
            (
                *tuple(
                    getattr(publication, key)
                    for key in ("artifact_id", "sha256", "size")
                ),
                OWNER,
                value.fixture.claim.workflow_id,
            ),
        )
    return PriorCodeSlice(value, publication, revision, raw)


def assert_no_execution(value):
    assert value.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}


def test_prior_code_original_coordinator_signed_receive_and_node_poll_freeze_exact_bundle(
    tmp_path,
):
    fixture = make_prior_code_slice(tmp_path)
    value = fixture.value
    assert fixture.publication != fixture.revision.source_bundle
    assert (
        value.artifacts.read(OWNER, WORKSPACE, fixture.publication.artifact_id)
        == fixture.raw
    )
    assert (
        value.artifacts.read(
            OWNER, WORKSPACE, fixture.revision.source_bundle.artifact_id
        )
        == value.source_bytes
    )

    result = asyncio.run(value.coordinator.tick(value.clock()))

    assert result.failures == ()
    assert value.step().state == "waiting_node"
    command = value.command()
    request = ReceiveRequest.parse(
        command,
        node_id="node-a",
        public_key=value.fixture.public_key,
        now=value.clock(),
        max_bytes=256 * 1024 * 1024,
    )
    assert request.artifact_id == fixture.revision.source_bundle.artifact_id
    assert (request.sha256, request.size) == (
        fixture.revision.source_bundle.sha256,
        fixture.revision.source_bundle.size,
    )
    assert command["arguments"]["artifact_id"] != fixture.publication.artifact_id
    history, materials = fixture.history()
    assert history.consumer.step.resolved_snapshot == value.step().resolved_snapshot
    resolved = parse_resolved(history.consumer.step.resolved_snapshot)
    assert resolved.contract.input_refs[0].reference == fixture.revision
    assert materials[0].producer.generation == 1
    assert materials[0].publication_artifact == fixture.publication
    assert history.input_artifacts[0].artifact == fixture.revision.source_bundle
    assert tuple(
        (edge.producer.step_key, edge.producer.generation) for edge in history.edges
    ) == (("producer-a", 1), ("producer-b", 1))
    assert fixture.readiness() is False
    assert value.node.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}

    assert value.command()["status"] == "succeeded"
    assert value.received_bytes() == value.source_bytes
    assert fixture.readiness() is True
    value.clock.now += 1
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    assert value.step().state == "ready"
    assert len(value.command_inventory()["platform_commands"]) == 1
    assert len(value.command_inventory()["platform_command_outbox"]) == 1
    assert_no_execution(value)


def test_regenerated_code_consumer_uses_new_generation_publication_and_source_bundle(
    tmp_path,
):
    fixture = make_prior_code_slice(tmp_path)
    value = fixture.value

    # Generation 1 freezes the original publication and source bundle before
    # either producer or consumer advances.
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    generation_one_command = value.command()
    history_one, materials_one = fixture.history()
    assert history_one.consumer.identity.generation == 1
    assert materials_one[0].producer.generation == 1
    assert materials_one[0].publication_artifact == fixture.publication
    assert materials_one[0].source_bundle == fixture.revision.source_bundle

    # Give the producer a real second-generation output whose publication
    # envelope and bundle both differ from generation 1.
    _regenerate_step(value.fixture, "producer-a")
    bundle_path = tmp_path / "prior-code-generation-2.tar"
    bundle_path.write_bytes(b"source-archive-generation-2")
    bundle_manifest = value.artifacts.put_file(
        OWNER, WORKSPACE, bundle_path, content_type="application/x-tar"
    )
    bundle_two = ArtifactReference(
        bundle_manifest["artifact_id"], bundle_manifest["sha256"], bundle_manifest["size"]
    )
    revision_two = CodeRevisionReference(
        "fixture-repository", "d" * 40, "e" * 40, "f" * 40, bundle_two
    )
    raw_two = canonical_json(
        {
            "schema_version": 1,
            "executor_id": "fixture-executor",
            "source_revision": reference_values((NamedReference("source", revision_two),))[0],
        }
    )
    publication_path = tmp_path / "prior-code-publication-generation-2.json"
    publication_path.write_bytes(raw_two)
    publication_manifest = value.artifacts.put_file(
        OWNER, WORKSPACE, publication_path, content_type="application/json"
    )
    publication_two = ArtifactReference(
        publication_manifest["artifact_id"],
        publication_manifest["sha256"],
        publication_manifest["size"],
    )
    with value.workflows.transaction() as connection:
        connection.execute(
            "UPDATE workflow_artifact_refs SET artifact_id=?,sha256=?,size=? "
            "WHERE owner_id=? AND workflow_id=? AND step_key='producer-a' "
            "AND generation=2 AND output_key='output:source'",
            (
                *tuple(getattr(publication_two, key) for key in ("artifact_id", "sha256", "size")),
                OWNER,
                value.fixture.claim.workflow_id,
            ),
        )

    # Regenerating the consumer creates a new unprepared generation while its
    # prior frozen generation remains available for exact history reads.
    _regenerate_step(value.fixture, "root")
    value.clock.now += 1
    for _ in range(3):
        result = asyncio.run(value.coordinator.tick(value.clock()))
        assert result.failures == ()
        with value.workflows.transaction(write=False) as connection:
            generation_two_commands = connection.execute(
                "SELECT * FROM platform_commands "
                "WHERE owner_id=? AND action='artifact.receive'",
                (OWNER,),
            ).fetchall()
        if len(generation_two_commands) >= 2:
            break
        value.clock.now += 1
    assert len(generation_two_commands) == 2

    history_two = WorkflowDagPreparationReader(value.workflows).read_metadata(
        OWNER,
        value.fixture.claim.workflow_id,
        step_key="root",
        generation=2,
    )
    materials_two = prepare_prepared_code_publications(history_two, value.artifacts)
    assert history_two.consumer.identity.generation == 2
    assert materials_two[0].producer.generation == 2
    assert materials_two[0].publication_artifact == publication_two
    assert materials_two[0].source_bundle == bundle_two
    assert materials_two[0].raw == raw_two
    assert publication_two != bundle_two
    assert publication_two != materials_one[0].publication_artifact
    assert bundle_two != materials_one[0].source_bundle

    generation_two_command = next(
        dict(row) for row in generation_two_commands
        if row["command_id"] != generation_one_command["command_id"]
    )
    generation_two_arguments = json.loads(generation_two_command["arguments"])
    generation_two_command["arguments"] = generation_two_arguments
    assert generation_two_arguments["generation"] == 2
    assert generation_two_arguments["artifact_id"] == bundle_two.artifact_id
    assert generation_two_arguments["sha256"] == bundle_two.sha256
    assert generation_two_arguments["size"] == bundle_two.size
    assert generation_two_arguments["artifact_id"] != publication_two.artifact_id
    signed_request = ReceiveRequest.parse(
        generation_two_command,
        node_id="node-a",
        public_key=value.fixture.public_key,
        now=value.clock(),
        max_bytes=256 * 1024 * 1024,
    )
    assert signed_request.artifact_id == bundle_two.artifact_id
    assert (signed_request.sha256, signed_request.size) == (bundle_two.sha256, bundle_two.size)

    # The retained generation-one preparation is unchanged and remains bound
    # to its original publication and source bundle after generation 2 commits.
    replay_one = WorkflowDagPreparationReader(value.workflows).read_metadata(
        OWNER,
        value.fixture.claim.workflow_id,
        step_key="root",
        generation=1,
    )
    retained_one, = prepare_prepared_code_publications(replay_one, value.artifacts)
    assert retained_one.producer.generation == 1
    assert retained_one.publication_artifact == fixture.publication
    assert retained_one.source_bundle == fixture.revision.source_bundle
    assert generation_one_command["arguments"]["artifact_id"] == fixture.revision.source_bundle.artifact_id
    assert_no_execution(value)


@pytest.mark.parametrize("restart", [False, True])
def test_prior_code_lost_ack_terminal_replay_survives_unavailable_envelope_and_new_generations(
    tmp_path, restart
):
    fixture = make_prior_code_slice(tmp_path)
    value = fixture.value
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    value.transport.lose_next_receipt_ack = True
    assert value.node.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 0}
    saved = value.command()
    assert saved["status"] == "succeeded"
    assert len(value.receiver.pending_receipts()) == 1
    _regenerate_step(value.fixture, "producer-a")
    _regenerate_step(value.fixture, "root")
    fixture.hide_publication()
    value.clock.now = saved["expires_at"] + 100
    if restart:
        value.restart_node()
    before = inventory(value.workflows.db_path)
    downloads = sum(method == "GET" for method, *_rest in value.transport.requests)

    assert value.node.poll_once(limit=1) == {"ok": True, "commands": 0, "receipts": 1}

    assert inventory(value.workflows.db_path) == before
    assert value.command() == saved
    assert value.receiver.pending_receipts() == ()
    assert (
        sum(method == "GET" for method, *_rest in value.transport.requests) == downloads
    )
    assert value.received_bytes() == value.source_bytes
    assert value.step().generation == 2 and value.step().resolved_snapshot is None
    metadata = WorkflowDagPreparationReader(value.workflows).read_metadata(
        OWNER, value.fixture.claim.workflow_id, step_key="root", generation=1
    )
    assert metadata.consumer.identity.generation == 1
    assert metadata.producers[0].identity.generation == 1
    assert not metadata.consumer.is_current and not metadata.producers[0].is_current
    assert_no_execution(value)


@pytest.mark.parametrize("key", ["producer-a", "root"])
def test_prior_code_same_step_newer_generation_cannot_substitute_for_live_signed_receive(
    tmp_path, key
):
    fixture = make_prior_code_slice(tmp_path)
    value = fixture.value
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    status, payload = value.transport.post_json(
        "https://hub.invalid/api/platform/v1/nodes/poll",
        {"worker_id": "integration-worker", "limit": 1, "lease_s": 60},
        {"X-Platform-Node-Credential": "node-a:" + "j" * 40},
    )
    assert status == 200
    command = payload["commands"][0]
    receipt = ReceiveRequest.parse(
        command,
        node_id="node-a",
        public_key=value.fixture.public_key,
        now=value.clock(),
        max_bytes=256 * 1024 * 1024,
    ).receipt()
    _regenerate_step(value.fixture, key)
    before = inventory(value.workflows.db_path)

    assert value.content_request(command).status_code == 409
    status, _payload = value.transport.post_json(
        "https://hub.invalid/api/platform/v1/nodes/receipts",
        {
            "command_id": command["command_id"],
            "status": "succeeded",
            "worker_id": "integration-worker",
            "result": receipt,
        },
        {"X-Platform-Node-Credential": "node-a:" + "j" * 40},
    )

    assert status == 409
    assert inventory(value.workflows.db_path) == before
    assert fixture.readiness() is False
    assert value.command()["status"] == "leased"
    assert not tuple(value.input_root.glob("*.tar"))
    assert_no_execution(value)


def test_prior_code_retry_requires_available_envelope_and_never_reissues_grant(
    tmp_path,
):
    fixture = make_prior_code_slice(tmp_path)
    value = fixture.value
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    command = value.command()
    claim = value.claim()
    facts = WorkflowDagExecutionReader(value.workflows).read(OWNER, claim.workflow_id)
    fixture.hide_publication()
    before = inventory(value.workflows.db_path)

    with pytest.raises(
        WorkflowRepositoryError, match="dag_code_publication_unavailable"
    ):
        asyncio.run(value.coordinator._advance(claim, facts))

    assert inventory(value.workflows.db_path) == before
    assert value.command() == command
    assert value.step().state == "waiting_node"
    assert value.transport.requests == []
    assert_no_execution(value)


@pytest.mark.parametrize(
    "reference",
    [
        {
            "ref_key": "source",
            "kind": "prior_step_output",
            "step_key": "producer",
            "output_key": "source",
        },
        {
            "ref_key": "source",
            "kind": "code_revision",
            "repository_id": "repo",
            "base_commit": "a" * 40,
            "head_commit": "b" * 40,
            "tree_id": "c" * 40,
            "source_bundle": {"artifact_id": "bundle", "sha256": "d" * 64, "size": 10},
        },
    ],
)
def test_context_only_code_reference_keeps_existing_contract_schema_refusal(reference):
    data = definition([step("producer"), step("root", ("producer",))])
    data["steps"][1]["contract"]["input_refs"] = []
    data["steps"][1]["contract"]["context_refs"] = [reference]
    with pytest.raises(WorkflowValidationError, match="invalid_context_kind"):
        parse(data)
