"""Original-class loopback integration for DAG preparation and Node input receipt."""
from __future__ import annotations

import asyncio
import threading
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from fleet_core.workflow.contract_types import CatalogRef
from hub.application.workflow_coordinator import (
    RegisteredDagPreparation,
    WorkflowCoordinator,
)
from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.domain.artifact_receive import (
    ReceiveRequest,
    RegisteredNodeInputs,
    artifact_inputs,
)
from hub.domain.workflow_contract import parse_contract, parse_resolved
from hub.domain.workflow_records import CoordinatorClaim
from hub.infrastructure.artifact_input_repository import (
    ArtifactInputRepository,
    node_input_receipts_ready,
)
from hub.infrastructure.command_repository import (
    CommandRepository,
    CommandRepositoryError,
)
from hub.infrastructure.platform_backup import PlatformBackupService
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_dag_preparation_reader import (
    WorkflowDagPreparationReader,
)
from hub.infrastructure.workflow_input_resolver import WorkflowArtifactInputResolver
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)
from hub.platform.artifacts import ArtifactStore
from tests.test_workflow_dag import definition, parse, prior, step
from tests.test_workflow_dag_migration import inventory
from tests.test_workflow_dag_preparation_receipts import (
    _regenerate_step,
    make_dag_inputs,
)
from tests.test_workflow_repository import OWNER, WORKSPACE
from tools.platform.artifact_transfer import ArtifactReceiver, InputDirectory
from tools.platform.journal import NodeJournal
from tools.platform.node_client import NodeClient
from tools.platform.node_executor import NodeToolExecutor
from tools.transport import Transport

EXECUTION_TABLES = (
    "workflow_dispatches",
    "workflow_budget_reservations",
    "workflow_dag_root_reservations",
    "capability_reservations",
    "workflow_dag_writer_leases",
)
OPTIONAL_EXECUTION_TABLES = ("capability_step_bindings",)


class _StreamResponse:
    def __init__(self, response):
        self.status = response.status_code
        self.headers = response.headers
        self._response = response
        self._chunks = iter(response.response)
        self._buffer = bytearray()
        self._finished = False

    def read(self, size: int) -> bytes:
        while len(self._buffer) < size and not self._finished:
            try:
                self._buffer.extend(next(self._chunks))
            except StopIteration:
                self._finished = True
        chunk = bytes(self._buffer[:size])
        del self._buffer[:size]
        return chunk

    def close(self):
        self._response.close()


class FlaskLoopbackTransport:
    """Carry original Node HTTP calls through Flask without opening sockets."""

    def __init__(self, client):
        self.client = client
        self.requests: list[tuple[str, str, object, dict[str, str]]] = []
        self.responses: list[tuple[str, int, object]] = []
        self.lose_next_receipt_ack = False

    @staticmethod
    def _path(url: str) -> str:
        parsed = urlsplit(url)
        return parsed.path + ("?" + parsed.query if parsed.query else "")

    def post_json(self, url, body, headers):
        path = self._path(url)
        request_body = dict(body)
        request_headers = dict(headers)
        self.requests.append(("POST", path, request_body, request_headers))
        response = self.client.post(path, json=request_body, headers=request_headers)
        payload = response.get_json()
        self.responses.append((path, response.status_code, payload))
        if path.endswith("/receipts") and self.lose_next_receipt_ack:
            self.lose_next_receipt_ack = False
            assert response.status_code == 200, payload
            raise ConnectionError("loopback receipt acknowledgement lost")
        return response.status_code, payload

    def post_bytes(self, url, body, headers):
        path = self._path(url)
        request_headers = dict(headers)
        payload = bytes(body)
        self.requests.append(("POST", path, payload, request_headers))
        response = self.client.post(path, data=payload, headers=request_headers)
        result = response.get_json()
        self.responses.append((path, response.status_code, result))
        return response.status_code, result

    @contextmanager
    def get_stream(self, url, headers, *, deadline, should_cancel):
        del deadline, should_cancel
        path = self._path(url)
        request_headers = dict(headers)
        self.requests.append(("GET", path, None, request_headers))
        response = self.client.get(path, headers=request_headers, buffered=False)
        self.responses.append((path, response.status_code, {
            "content_length": response.headers.get("Content-Length"),
        }))
        stream = _StreamResponse(response)
        try:
            yield stream
        finally:
            stream.close()


@dataclass
class OriginalDagInputSlice:
    fixture: object
    app: object
    clock: object
    workflows: WorkflowRepository
    artifacts: ArtifactStore
    coordinator: object
    transport: FlaskLoopbackTransport
    node: NodeClient
    node_journal: NodeJournal
    receiver: ArtifactReceiver
    input_root: Path
    source_bytes: bytes
    command_id: str

    def step(self):
        facts = WorkflowDagExecutionReader(self.workflows).read(
            OWNER, self.fixture.claim.workflow_id,
        )
        return next(item for item in facts.steps if item.step_key == "root")

    def command(self):
        return self.app.extensions["fleet"]["platform_commands"].get(self.command_id)

    def command_inventory(self):
        logical = inventory(self.workflows.db_path)
        return {table: logical[table] for table in ("platform_commands", "platform_command_outbox")}

    def workflow_inventory(self):
        return {
            table: rows for table, rows in inventory(self.workflows.db_path).items()
            if table.startswith("workflow_")
        }

    def readiness(self):
        row = self.step()
        with self.workflows.transaction(write=False) as connection:
            return node_input_receipts_ready(
                connection,
                owner=OWNER,
                workflow=self.fixture.claim.workflow_id,
                generation=row.generation,
                resolved=parse_resolved(row.resolved_snapshot),
                target="node-a",
                public_key=self.fixture.public_key,
                now=self.clock(),
            )

    def claim(self, worker="integration-direct-check"):
        self.clock.now += 1
        claims = self.workflows.claim_fair_due(
            worker_id=worker, now=self.clock(), limit=32, lease_seconds=60,
        )
        assert len(claims) == 1
        assert claims[0].workflow_id == self.fixture.claim.workflow_id
        return claims[0]

    def content_request(self, command):
        return self.app.test_client().get(
            "/api/platform/v1/node/artifact-inputs/" + command["grant_id"] + "/content",
            headers={
                "X-Platform-Node-Credential": "node-a:" + "j" * 40,
                "X-Platform-Command-ID": command["command_id"],
                "X-Platform-Worker-ID": "integration-worker",
            },
        )

    def execution_inventory(self):
        with self.workflows.transaction(write=False) as connection:
            present = tuple(
                table for table in OPTIONAL_EXECUTION_TABLES
                if connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,),
                ).fetchone()
            )
            result = {
                table: connection.execute(
                    f"SELECT count(*) FROM {table} WHERE owner_id=? AND workflow_id=?",
                    (OWNER, self.fixture.claim.workflow_id),
                ).fetchone()[0]
                for table in EXECUTION_TABLES
            }
            for table in present:
                assert connection.execute(
                    f"SELECT count(*) FROM {table} WHERE owner_id=? AND workflow_id=?",
                    (OWNER, self.fixture.claim.workflow_id),
                ).fetchone()[0] == 0
            return result

    def received_bytes(self):
        receive_path = next(
            path for method, path, _arguments, _headers in self.transport.requests
            if method == "GET" and path.startswith("/api/platform/v1/node/artifact-inputs/")
        )
        grant_id = receive_path.removeprefix("/api/platform/v1/node/artifact-inputs/").partition("/")[0]
        return (self.input_root / (grant_id + ".tar")).read_bytes()

    def restart_node(self):
        self.node_journal = NodeJournal(self.node_journal.path)
        self.node_journal.init()
        self.receiver = ArtifactReceiver(
            node_id="node-a",
            credential="node-a:" + "j" * 40,
            worker_id="integration-worker",
            hub_url="https://hub.invalid",
            public_key=self.fixture.public_key,
            inputs={"source": InputDirectory(self.input_root, frozenset({".tar"}))},
            journal_path=self.fixture.workflows.db_path.parent / "node-receive-journal.db",
            transport=self.transport,
            clock=self.clock,
        )
        executor = NodeToolExecutor(None, artifact_receiver=self.receiver)
        self.node = NodeClient(
            self.node_journal,
            executor=executor,
            node_id="node-a",
            credential="node-a:" + "j" * 40,
            hub_url="https://hub.invalid",
            transport=self.transport,
            public_key=self.fixture.public_key,
            require_signature=True,
            worker_id="integration-worker",
            clock=self.clock,
        )


def make_original_slice(tmp_path, *, family="direct_artifact", ancestors=False, hub=False):
    from fleet_core.artifact_receive import receive_grant_id

    fixture = make_dag_inputs(tmp_path, ancestors=ancestors or family in {"prior_artifact", "prior_code"})
    clock = fixture.clock
    workflows = fixture.workflows
    artifacts = fixture.artifacts
    _ref_key, source_artifact = artifact_inputs(fixture.candidate.resolution.resolved)[0]
    source = {key: getattr(source_artifact, key) for key in ("artifact_id", "sha256", "size")}
    data = step("root", ("producer-a", "producer-b") if ancestors or family in {"prior_artifact", "prior_code"} else ())
    data["contract"]["budget"]["max_wait_seconds"] = 60
    if family == "no_input":
        data["contract"]["input_refs"] = []
    elif family == "direct_code":
        data["contract"]["input_refs"] = [{
            "ref_key": "source", "kind": "code_revision", "repository_id": "fixture-repository",
            "base_commit": "a" * 40, "head_commit": "b" * 40, "tree_id": "c" * 40,
            "source_bundle": source,
        }]
    elif family in {"prior_artifact", "prior_code"}:
        data["contract"]["input_refs"] = [prior("producer-a")]
    else:
        assert family == "direct_artifact"
        data["contract"]["input_refs"] = [{"ref_key": "source", "kind": "artifact", **source}]
    producers = [step("producer-a"), step("producer-b")] if data["requires"] else []
    if family == "prior_code":
        producers[0]["contract"]["output_specs"] = [{
            "output_key": "source", "kind": "code_revision", "required": True,
            "result_schema": {"type": "object"},
        }]
    graph = parse(definition([*producers, data]))
    with workflows.transaction() as connection:
        connection.execute(
            "UPDATE workflow_runs SET execution_state='succeeded',lease_owner=NULL,lease_expires_at=NULL",
        )
    run = workflows.create_dag(
        OWNER, WORKSPACE, "dag-integration", client_token="dag-integration", definition=graph, now=clock(),
    )
    fixture.claim = CoordinatorClaim(OWNER, WORKSPACE, run.workflow_id, "unused-fixture-claim", 0, 0)
    if producers:
        with workflows.transaction() as connection:
            for producer in graph.steps:
                if producer.step_key == "root":
                    continue
                connection.execute(
                    "UPDATE workflow_steps SET state='succeeded',subject_digest=? "
                    "WHERE workflow_id=? AND step_key=?",
                    ("a" * 64, run.workflow_id, producer.step_key),
                )
                for output in producer.contract.output_specs:
                    connection.execute(
                        "INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)",
                        (OWNER, WORKSPACE, run.workflow_id, producer.step_key, 1,
                         "output:" + output.output_key, source_artifact.artifact_id,
                         source_artifact.sha256, source_artifact.size),
                    )
                for index, validator in enumerate(producer.contract.validator_refs):
                    connection.execute(
                        "INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (OWNER, WORKSPACE, run.workflow_id, producer.step_key, 1,
                         f"integration-proof-{producer.step_key}-{index}", f"{validator.id}@{validator.revision}",
                         "a" * 64, "fixture", "passed", source_artifact.artifact_id,
                         source_artifact.sha256, source_artifact.size, "d" * 64, 1, clock()),
                    )
    current = WorkflowDagExecutionReader(workflows).read(OWNER, fixture.claim.workflow_id)
    contract = parse_contract(next(item for item in current.steps if item.step_key == "root").contract_snapshot)
    preparation = RegisteredDagPreparation(
        OWNER,
        WORKSPACE,
        current.scope.definition_digest,
        "root",
        CatalogRef("executor", 1),
        contract.policy_ref,
        None if hub else "node-a",
    )
    target = RegisteredNodeInputs(OWNER, WORKSPACE, "node-a", (("source", "source", ".tar"),))

    config = FleetConfig.from_root(
        tmp_path / "hub",
        ingest_token="integration-ingest",
        dev_operator=OWNER,
        tasks_enabled=False,
        serve_frontend=False,
        platform_enabled=True,
        platform_db=workflows.db_path,
        platform_artifact_root=artifacts.root,
        platform_workflows_enabled=True,
        platform_artifact_transfer_enabled=True,
        platform_command_signing_raw=fixture.repository.signing_key,
        platform_require_command_signature=True,
    )
    app = create_app(config, repositories={
        "workflows": workflows,
        "platform_commands": fixture.commands,
        "workflow_clock": clock,
        "workflow_dag_preparation_enabled": True,
        "workflow_dag_preparations": (preparation,),
        "workflow_node_inputs": (target,),
    })
    client = app.test_client()
    transport = FlaskLoopbackTransport(client)
    input_root = tmp_path / "node-inputs"
    input_root.mkdir()
    node_journal = NodeJournal(tmp_path / "node-journal.db")
    node_journal.init()
    receiver = ArtifactReceiver(
        node_id="node-a",
        credential="node-a:" + "j" * 40,
        worker_id="integration-worker",
        hub_url="https://hub.invalid",
        public_key=fixture.public_key,
        inputs={"source": InputDirectory(input_root, frozenset({".tar"}))},
        journal_path=tmp_path / "node-receive-journal.db",
        transport=transport,
        clock=clock,
    )
    executor = NodeToolExecutor(None, artifact_receiver=receiver)
    node = NodeClient(
        node_journal,
        executor=executor,
        node_id="node-a",
        credential="node-a:" + "j" * 40,
        hub_url="https://hub.invalid",
        transport=transport,
        public_key=fixture.public_key,
        require_signature=True,
        worker_id="integration-worker",
        clock=clock,
    )
    source_bytes = artifacts.read(OWNER, WORKSPACE, source_artifact.artifact_id)
    command_id = "receive-" + receive_grant_id(
        OWNER, fixture.claim.workflow_id, "root", 1, "node-a", "source",
    )
    return OriginalDagInputSlice(
        fixture,
        app,
        clock,
        workflows,
        artifacts,
        app.extensions["fleet"]["services"]["workflow_coordinator"],
        transport,
        node,
        node_journal,
        receiver,
        input_root,
        source_bytes,
        command_id,
    )


@pytest.fixture
def full_p0(tmp_path):
    return make_original_slice(tmp_path)


def test_original_coordinator_node_receive_round_trip_stops_at_ready(full_p0):
    first = asyncio.run(full_p0.coordinator.tick(full_p0.clock()))

    assert first.failures == ()
    assert full_p0.step().state == "waiting_node"
    command = full_p0.command()
    assert command["status"] == "queued"
    assert len(full_p0.command_inventory()["platform_commands"]) == 1
    assert len(full_p0.command_inventory()["platform_command_outbox"]) == 1
    assert full_p0.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}

    result = full_p0.node.poll_once(limit=1)

    assert result == {"ok": True, "commands": 1, "receipts": 1}
    assert full_p0.command()["status"] == "succeeded"
    assert full_p0.step().state == "waiting_node"
    assert full_p0.received_bytes() == full_p0.source_bytes
    assert full_p0.receiver.pending_receipts() == ()

    full_p0.clock.now += 1
    second = asyncio.run(full_p0.coordinator.tick(full_p0.clock()))

    assert second.failures == ()
    assert full_p0.step().state == "ready"
    assert full_p0.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}


@pytest.mark.parametrize("restart", [False, True])
def test_lost_ack_replays_original_durable_receipt_without_download_or_hub_mutation(full_p0, restart):
    assert asyncio.run(full_p0.coordinator.tick(full_p0.clock())).failures == ()
    full_p0.transport.lose_next_receipt_ack = True

    assert full_p0.node.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 0}

    command = full_p0.command()
    before = full_p0.command_inventory(), full_p0.workflow_inventory()
    assert command["status"] == "succeeded"
    assert full_p0.step().state == "waiting_node"
    assert len(full_p0.receiver.pending_receipts()) == 1
    assert full_p0.receiver.journal.get(full_p0.command_id)["attempts"] == 1
    if restart:
        full_p0.restart_node()

    assert full_p0.node.poll_once(limit=1) == {"ok": True, "commands": 0, "receipts": 1}

    assert (full_p0.command_inventory(), full_p0.workflow_inventory()) == before
    assert full_p0.command() == command
    assert full_p0.receiver.pending_receipts() == ()
    assert full_p0.receiver.journal.get(full_p0.command_id)["attempts"] == 1
    assert sum(method == "GET" for method, _path, _body, _headers in full_p0.transport.requests) == 1
    assert full_p0.received_bytes() == full_p0.source_bytes
    full_p0.clock.now += 1
    assert asyncio.run(full_p0.coordinator.tick(full_p0.clock())).failures == ()
    assert full_p0.step().state == "ready"
    assert full_p0.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}


def test_expired_active_lease_becomes_unknown_without_reissuing_receive_or_marking_ready(full_p0):
    assert asyncio.run(full_p0.coordinator.tick(full_p0.clock())).failures == ()
    claimed = full_p0.transport.post_json(
        "https://hub.invalid/api/platform/v1/nodes/poll",
        {"worker_id": "integration-worker", "limit": 1, "lease_s": 1},
        {"X-Platform-Node-Credential": "node-a:" + "j" * 40},
    )
    assert claimed[0] == 200
    command = claimed[1]["commands"][0]
    envelope = {key: full_p0.command()[key] for key in (
        "command_id", "grant_id", "signature", "expires_at", "arguments", "args_hash",
    )}
    full_p0.clock.now += 2

    assert full_p0.node.poll_once(limit=1) == {"ok": True, "commands": 0, "receipts": 0}

    assert full_p0.command()["status"] == "unknown"
    assert full_p0.content_request(command).status_code == 409
    assert full_p0.readiness() is False
    for _ in range(2):
        assert asyncio.run(full_p0.coordinator.tick(full_p0.clock())).failures == ()
        assert full_p0.step().state == "waiting_node"
        full_p0.clock.now += 1
    assert {key: full_p0.command()[key] for key in envelope} == envelope
    assert len(full_p0.command_inventory()["platform_commands"]) == 1
    assert len(full_p0.command_inventory()["platform_command_outbox"]) == 1
    assert not tuple(full_p0.input_root.glob("*.tar"))
    assert full_p0.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}


@pytest.mark.parametrize("family", ["direct_artifact", "prior_artifact", "direct_code"])
def test_original_receive_families_freeze_and_transfer_exact_artifact(tmp_path, family):
    value = make_original_slice(tmp_path, family=family)

    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    assert value.step().state == "waiting_node"
    assert value.node.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    assert value.received_bytes() == value.source_bytes
    assert value.readiness() is True
    history = WorkflowDagPreparationReader(value.workflows).read(
        OWNER, value.fixture.claim.workflow_id, step_key="root", generation=1,
    )
    assert len(history.input_artifacts) == 1
    assert len(history.edges) == (2 if family == "prior_artifact" else 0)
    value.clock.now += 1
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    assert value.step().state == "ready"
    assert value.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}


@pytest.mark.parametrize("family,hub", [("no_input", False), ("no_input", True), ("direct_artifact", True)])
def test_zero_command_roots_use_real_freeze_and_never_poll_node(tmp_path, family, hub):
    value = make_original_slice(tmp_path, family=family, hub=hub)

    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()

    row = value.step()
    assert row.state == "ready"
    assert row.resolved_snapshot is not None
    assert row.target_key == (None if hub else "node-a")
    assert row.wait_deadline > value.clock()
    history = WorkflowDagPreparationReader(value.workflows).read(
        OWNER, value.fixture.claim.workflow_id, step_key="root", generation=1,
    )
    assert len(history.input_artifacts) == (1 if family == "direct_artifact" else 0)
    assert history.consumer.step.resolved_snapshot == row.resolved_snapshot
    assert value.command_inventory() == {"platform_commands": [], "platform_command_outbox": []}
    assert value.transport.requests == []
    before = value.command_inventory(), row.resolved_snapshot, row.resolved_digest
    value.clock.now += 1
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    assert (value.command_inventory(), value.step().resolved_snapshot, value.step().resolved_digest) == before
    assert value.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}


def test_malformed_prior_code_publication_refuses_before_any_persistent_preparation_change(tmp_path):
    value = make_original_slice(tmp_path, family="prior_code")
    claim = value.claim()
    facts = WorkflowDagExecutionReader(value.workflows).read(OWNER, claim.workflow_id)
    before = inventory(value.workflows.db_path)

    with pytest.raises(WorkflowRepositoryError, match="dag_code_publication_invalid"):
        asyncio.run(value.coordinator._advance(claim, facts))

    assert inventory(value.workflows.db_path) == before
    assert value.step().resolved_snapshot is None
    assert value.command_inventory() == {"platform_commands": [], "platform_command_outbox": []}
    assert value.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}


@pytest.mark.parametrize("key", ["root", "producer-b"])
def test_regenerated_consumer_or_unused_ancestor_refuses_http_receipt_and_ready_zero_delta(tmp_path, key):
    value = make_original_slice(tmp_path, family="prior_artifact")
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    status, payload = value.transport.post_json(
        "https://hub.invalid/api/platform/v1/nodes/poll",
        {"worker_id": "integration-worker", "limit": 1, "lease_s": 60},
        {"X-Platform-Node-Credential": "node-a:" + "j" * 40},
    )
    assert status == 200
    command = payload["commands"][0]
    receipt = ReceiveRequest.parse(
        command, node_id="node-a", public_key=value.fixture.public_key,
        now=value.clock(), max_bytes=1024 * 1024,
    ).receipt()
    _regenerate_step(value.fixture, key)
    claim = value.claim()
    before = inventory(value.workflows.db_path)

    response = value.content_request(command)

    assert response.status_code == 409
    assert inventory(value.workflows.db_path) == before
    status, _payload = value.transport.post_json(
        "https://hub.invalid/api/platform/v1/nodes/receipts",
        {"command_id": command["command_id"], "status": "succeeded",
         "worker_id": "integration-worker", "result": receipt},
        {"X-Platform-Node-Credential": "node-a:" + "j" * 40},
    )
    assert status == 409
    assert inventory(value.workflows.db_path) == before
    with value.workflows.transaction(write=False) as connection:
        frozen_row = connection.execute(
            "SELECT resolved_snapshot FROM workflow_steps WHERE workflow_id=? AND step_key='root' AND generation=1",
            (claim.workflow_id,),
        ).fetchone()
        assert node_input_receipts_ready(
            connection, owner=OWNER, workflow=claim.workflow_id, generation=1,
            resolved=parse_resolved(frozen_row[0]), target="node-a",
            public_key=value.fixture.public_key, now=value.clock(),
        ) is False
    revision = value.workflows.get(OWNER, claim.workflow_id).revision
    with pytest.raises(WorkflowRepositoryError, match="dag_generation_conflict"):
        value.workflows.mark_dag_inputs_ready(
            claim, step_key="root", generation=1, expected_revision=revision, now=value.clock(),
        )
    assert inventory(value.workflows.db_path) == before
    assert value.command()["status"] == "leased"
    assert value.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}


@pytest.mark.parametrize("revocation", ["credential", "node", "workspace", "cancel", "pause", "deadline"])
def test_live_http_scope_revocation_denies_bytes_and_readiness(full_p0, revocation):
    value = full_p0
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    status, payload = value.transport.post_json(
        "https://hub.invalid/api/platform/v1/nodes/poll",
        {"worker_id": "integration-worker", "limit": 1, "lease_s": 60},
        {"X-Platform-Node-Credential": "node-a:" + "j" * 40},
    )
    assert status == 200
    command = payload["commands"][0]
    claim = value.claim()
    with value.workflows.transaction() as connection:
        if revocation == "credential":
            connection.execute("UPDATE node_credentials SET enabled=0 WHERE node_id='node-a'")
        elif revocation == "node":
            connection.execute("UPDATE nodes SET enabled=0 WHERE node_id='node-a'")
        elif revocation == "workspace":
            connection.execute("UPDATE workspaces SET enabled=0 WHERE workspace_id=?", (WORKSPACE,))
        elif revocation in {"cancel", "pause"}:
            connection.execute(
                f"UPDATE workflow_runs SET {revocation}_requested=1 WHERE workflow_id=?", (claim.workflow_id,),
            )
        else:
            connection.execute(
                "UPDATE workflow_steps SET wait_deadline=? WHERE workflow_id=? AND step_key='root'",
                (value.clock(), claim.workflow_id),
            )
    before = inventory(value.workflows.db_path)

    response = value.content_request(command)

    assert response.status_code == (403 if revocation in {"credential", "node"} else 409)
    assert value.readiness() is False
    assert inventory(value.workflows.db_path) == before
    revision = value.workflows.get(OWNER, claim.workflow_id).revision
    with pytest.raises(WorkflowRepositoryError):
        value.workflows.mark_dag_inputs_ready(
            claim, step_key="root", generation=1, expected_revision=revision, now=value.clock(),
        )
    assert inventory(value.workflows.db_path) == before
    assert value.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}


def test_coordinator_restart_preserves_prepared_pins_and_original_commands(full_p0):
    value = full_p0
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    frozen = WorkflowDagPreparationReader(value.workflows).read(
        OWNER, value.fixture.claim.workflow_id, step_key="root", generation=1,
    )
    commands = value.command_inventory()
    restarted = WorkflowCoordinator(
        value.workflows, worker_id="integration-restarted-coordinator", clock=value.clock,
        dag_preparation_enabled=True, dag_preparations=tuple(value.coordinator.dag_preparations.values()),
        input_resolver=WorkflowArtifactInputResolver(value.workflows, value.artifacts),
        artifact_input_service=value.app.extensions["fleet"]["services"]["artifact_inputs"],
    )
    value.clock.now += 1
    assert asyncio.run(restarted.tick(value.clock())).failures == ()
    again = WorkflowDagPreparationReader(value.workflows).read(
        OWNER, value.fixture.claim.workflow_id, step_key="root", generation=1,
    )
    assert replace(again, workflow=frozen.workflow) == frozen
    assert again.workflow.revision == frozen.workflow.revision
    assert value.command_inventory() == commands
    assert value.node.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    value.clock.now += 1
    assert asyncio.run(restarted.tick(value.clock())).failures == ()
    assert value.step().state == "ready"
    assert value.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}


def test_restored_frozen_store_accepts_only_exact_historical_terminal_receipt(full_p0, tmp_path):
    value = full_p0
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    assert value.node.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    saved = value.command()
    backup, restored = tmp_path / "post-receive-backup", tmp_path / "restored-receive"
    service = PlatformBackupService()
    service.create_backup(value.workflows.db_path, value.artifacts.root, backup)
    service.restore_backup(backup, restored)
    workflows = WorkflowRepository(restored / "platform.db", dag_preparation_enabled=True)
    commands = CommandRepository(workflows.db_path, clock=value.clock)
    inputs = ArtifactInputRepository(
        workflows, commands, signing_key=value.fixture.repository.signing_key,
        public_key=value.fixture.public_key,
    )
    commands.artifact_receive_guard = inputs.receipt_guard
    value.clock.now = saved["expires_at"] + 100
    before = inventory(workflows.db_path)

    replay = commands.record_receipt(
        saved["command_id"], "succeeded", result=saved["result"],
        owner_id=OWNER, node_id="node-a", worker_id="integration-worker",
        credential_fingerprint=value.fixture.fingerprint,
    )

    assert replay == saved
    assert inventory(workflows.db_path) == before
    with pytest.raises(CommandRepositoryError, match="invalid_receive_receipt"):
        commands.record_receipt(
            saved["command_id"], "succeeded", result=saved["result"] | {"extra": True},
            owner_id=OWNER, node_id="node-a", worker_id="integration-worker",
            credential_fingerprint=value.fixture.fingerprint,
        )
    assert inventory(workflows.db_path) == before
    history = WorkflowDagPreparationReader(workflows).read(
        OWNER, value.fixture.claim.workflow_id, step_key="root", generation=1,
    )
    assert history.consumer.step.state == "waiting_node"
    assert history.consumer.step.resolved_snapshot == value.step().resolved_snapshot
    with workflows.transaction(write=False) as connection:
        assert connection.execute("SELECT admission_mode FROM workflow_schema_meta").fetchone()[0] == "frozen"


def test_original_real_loopback_http_transport_round_trip_and_shutdown(full_p0):
    from werkzeug.serving import make_server

    value = full_p0
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    before_threads = {thread.ident for thread in threading.enumerate()}
    server = make_server("127.0.0.1", 0, value.app)
    serving = threading.Thread(target=server.serve_forever, name="dag-preparation-http-loopback")
    transport = Transport(mode="direct", attempts=1, timeout=5)
    receiver = ArtifactReceiver(
        node_id="node-a", credential="node-a:" + "j" * 40, worker_id="integration-worker",
        hub_url=f"http://127.0.0.1:{server.server_port}", public_key=value.fixture.public_key,
        inputs={"source": InputDirectory(value.input_root, frozenset({".tar"}))},
        journal_path=value.receiver.journal.path, transport=transport, clock=value.clock,
    )
    node = NodeClient(
        value.node_journal, executor=NodeToolExecutor(None, artifact_receiver=receiver),
        node_id="node-a", credential="node-a:" + "j" * 40,
        hub_url=f"http://127.0.0.1:{server.server_port}", transport=transport,
        public_key=value.fixture.public_key, require_signature=True,
        worker_id="integration-worker", clock=value.clock,
    )
    serving.start()
    try:
        assert node.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
        command = value.command()
        assert command["status"] == "succeeded"
        assert value.step().state == "waiting_node"
        assert (value.input_root / (command["grant_id"] + ".tar")).read_bytes() == value.source_bytes
        assert receiver.pending_receipts() == ()
        value.clock.now += 1
        assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
        assert value.step().state == "ready"
    finally:
        server.shutdown()
        server.server_close()
        serving.join(timeout=5)
    assert not serving.is_alive()
    assert {thread.ident for thread in threading.enumerate()} == before_threads
    with value.workflows.transaction(write=False) as connection:
        assert not connection.execute(
            "SELECT 1 FROM workflow_runs WHERE lease_owner IS NOT NULL OR lease_expires_at IS NOT NULL",
        ).fetchone()
    assert value.transport.requests == []
    assert value.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}


def test_two_original_coordinators_race_for_one_preparation_fence(full_p0):
    value = full_p0
    contender = WorkflowCoordinator(
        value.workflows, worker_id="integration-contender", clock=value.clock,
        dag_preparation_enabled=True, dag_preparations=tuple(value.coordinator.dag_preparations.values()),
        input_resolver=WorkflowArtifactInputResolver(value.workflows, value.artifacts),
        artifact_input_service=value.app.extensions["fleet"]["services"]["artifact_inputs"],
    )

    async def race():
        return await asyncio.gather(
            value.coordinator.tick(value.clock()), contender.tick(value.clock()),
        )

    results = asyncio.run(race())

    assert all(result.failures == () for result in results)
    assert sum(result.claimed for result in results) == 1
    assert value.step().state == "waiting_node"
    assert len(value.command_inventory()["platform_commands"]) == 1
    assert len(value.command_inventory()["platform_command_outbox"]) == 1
    with value.workflows.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT lease_owner,lease_expires_at FROM workflow_runs WHERE workflow_id=?",
            (value.fixture.claim.workflow_id,),
        ).fetchone()[:] == (None, None)
    assert value.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}


def test_original_resolver_generation_race_cannot_freeze_stale_ancestor(tmp_path):
    value = make_original_slice(tmp_path, family="prior_artifact")
    resolver = WorkflowArtifactInputResolver(value.workflows, value.artifacts)

    class PausedOriginalResolver:
        """Hold an original outside-writer result at its actual race boundary."""

        def __init__(self):
            self.resolved = asyncio.Event()
            self.release = asyncio.Event()

        async def resolve_dag(self, facts, key, adapter):
            result = await resolver.resolve_dag(facts, key, adapter)
            self.resolved.set()
            await self.release.wait()
            return result

    async def race():
        paused = PausedOriginalResolver()
        value.coordinator.input_resolver = paused
        task = asyncio.create_task(value.coordinator.tick(value.clock()))
        await asyncio.wait_for(paused.resolved.wait(), timeout=5)
        _regenerate_step(value.fixture, "producer-b")
        paused.release.set()
        return await asyncio.wait_for(task, timeout=5)

    result = asyncio.run(race())

    assert len(result.failures) == 1
    assert result.failures[0].code == "dag_generation_conflict"
    assert value.step().state == "pending"
    assert value.step().resolved_snapshot is None
    assert value.command_inventory() == {"platform_commands": [], "platform_command_outbox": []}
    with value.workflows.transaction(write=False) as connection:
        assert not connection.execute(
            "SELECT 1 FROM workflow_dag_edges WHERE workflow_id=?", (value.fixture.claim.workflow_id,),
        ).fetchone()
        assert connection.execute(
            "SELECT lease_owner,lease_expires_at FROM workflow_runs WHERE workflow_id=?",
            (value.fixture.claim.workflow_id,),
        ).fetchone()[:] == (None, None)
    assert value.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}


def test_cancelled_original_preparation_tick_releases_claim_and_node_stops_before_poll(full_p0):
    value = full_p0
    resolver = WorkflowArtifactInputResolver(value.workflows, value.artifacts)
    before_threads = {thread.ident for thread in threading.enumerate()}

    class PausedOriginalResolver:
        def __init__(self):
            self.resolved = asyncio.Event()

        async def resolve_dag(self, facts, key, adapter):
            result = await resolver.resolve_dag(facts, key, adapter)
            self.resolved.set()
            await asyncio.Event().wait()
            return result

    async def cancel():
        paused = PausedOriginalResolver()
        value.coordinator.input_resolver = paused
        task = asyncio.create_task(value.coordinator.tick(value.clock()))
        await asyncio.wait_for(paused.resolved.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())

    value.node.should_cancel = lambda: True
    assert value.node.poll_once(limit=1) == {"ok": True, "commands": 0, "receipts": 0}
    assert value.transport.requests == []
    assert value.step().state == "pending"
    assert value.step().resolved_snapshot is None
    assert value.command_inventory() == {"platform_commands": [], "platform_command_outbox": []}
    with value.workflows.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT lease_owner,lease_expires_at FROM workflow_runs WHERE workflow_id=?",
            (value.fixture.claim.workflow_id,),
        ).fetchone()[:] == (None, None)
    assert {thread.ident for thread in threading.enumerate()} == before_threads
    assert value.execution_inventory() == {table: 0 for table in EXECUTION_TABLES}
