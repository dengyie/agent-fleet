import inspect
import json
from dataclasses import replace
from pathlib import Path
from time import time
from types import SimpleNamespace

import pytest

from fleet_core.artifact_contract import ArtifactError
from fleet_core.workflow.contract_types import ArtifactReference
from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.infrastructure.platform_db import PlatformRepository
from hub.platform.artifacts import ArtifactStore
from tests.test_workflow_dag_fixed_test_contract import qualification, registration
from tests.test_workflow_fixed_test_qualification_integration import reader22
from tests.test_workflow_repository import OWNER, WORKSPACE

GATE = "platform_workflow_fixed_test_qualification_enabled"
ADMIN_HEADERS = {"Origin": "http://localhost"}


def test_public_http_and_composition_interfaces_exist():
    from hub.application.workflow_fixed_test_qualification import (
        WorkflowFixedTestQualificationService,
    )
    from hub.composition.workflow_fixed_test_qualification import (
        wire_workflow_fixed_test_qualification,
    )
    from hub.http.workflow_fixed_test_qualification_routes import node_bp, operator_bp

    assert inspect.signature(WorkflowFixedTestQualificationService).parameters.keys() >= {
        "repository", "artifact_store", "clock",
    }
    assert operator_bp.name == "workflow_fixed_test_qualification_operator"
    assert node_bp.name == "workflow_fixed_test_qualification_node"
    assert inspect.signature(wire_workflow_fixed_test_qualification).parameters.keys() >= {
        "app", "config", "repository", "clock",
    }


@pytest.fixture
def http_authority(tmp_path: Path):
    workflows, artifacts, _ = reader22(tmp_path)
    platform = PlatformRepository(workflows.db_path)
    enrollment = platform.enroll_node(OWNER, {"node_id": "node-a", "label": "http-node"})
    source = tmp_path / "qualification-evidence.txt"
    source.write_bytes(b"real qualification evidence")
    store = ArtifactStore(artifacts)
    manifest = store.put_file(OWNER, WORKSPACE, source)
    now = time()
    policy = replace(qualification(), qualification_evidence=(ArtifactReference(
        manifest["artifact_id"], manifest["sha256"], manifest["size"]),),
        qualified_at=now - 10, valid_until=now + 3600)
    registered = replace(registration(), owner_id=OWNER, workspace_id=WORKSPACE)
    assert workflows.migrate_workflow_fixed_test_qualification(
        enabled=True, artifact_root=artifacts, backup_root=tmp_path / "pre-qualification")
    auth = platform.authenticate_node_credential("node-a", enrollment["credential"].split(":", 1)[1])
    assert auth is not None
    config = FleetConfig.from_root(
        tmp_path, dev_operator=OWNER, platform_enabled=True,
        platform_db=workflows.db_path, platform_artifact_root=artifacts,
        platform_workflows_enabled=True,
        platform_workflow_fixed_test_qualification_enabled=True,
        serve_frontend=False,
    )
    app = create_app(config, repositories={
        "workflows": workflows,
        "platform": platform,
        "workflow_clock": lambda: now,
    })
    service = app.extensions["fleet"]["services"]["workflow_fixed_test_qualification"]
    return SimpleNamespace(
        app=app, config=config, client=app.test_client(), platform=platform,
        store=app.extensions["fleet"]["services"]["platform_artifacts"],
        service=service, registered=registered, policy=policy,
        fingerprint=auth["credential_fingerprint"], credential=enrollment["credential"],
        now=now, artifacts_root=artifacts,
    )


def _registration_body(value):
    return {
        "registration": value.registered.payload(),
        "qualification_policy": value.policy.payload(),
        "expected_issuer": "controller-a",
    }


def _observation_body(value):
    return {
        "registration": value.registered.payload(),
        "issuer_id": "controller-a",
        "qualification": value.policy.payload(),
    }


def test_operator_registration_and_node_observation_use_real_auth_and_evidence(http_authority):
    value = http_authority
    response = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=_registration_body(value), headers=ADMIN_HEADERS, base_url="http://localhost")
    assert response.status_code == 201, response.get_json()
    assert response.headers["Cache-Control"] == "no-store"
    result = response.get_json()["qualification"]
    assert result["owner_id"] == OWNER
    assert result["execution_authorized"] is False
    serialized = response.get_data(as_text=True)
    assert value.policy.qualification_evidence[0].artifact_id not in serialized
    observed = value.client.post(
        "/api/platform/v1/nodes/fixed-test-qualifications/registration-a/observations",
        json=_observation_body(value),
        headers={"X-Platform-Node-Credential": value.credential}, base_url="http://localhost")
    assert observed.status_code == 201, observed.get_json()
    assert observed.headers["Cache-Control"] == "no-store"
    payload = observed.get_json()
    assert payload["execution_authorized"] is False
    assert payload["observation"]["observation"]["observation_sequence"] == 1
    assert value.fingerprint not in observed.get_data(as_text=True)
    with value.service.repository.repository.transaction() as connection:
        current = value.service.repository.read_current_in_writer(
            connection, registration=value.registered, expected_issuer="controller-a",
            owner_id=OWNER, workspace_id=WORKSPACE, node_id="node-a",
            node_boot_id=value.policy.node_boot_id,
            credential_fingerprint=value.fingerprint,
            source_alias=value.registered.source_alias, now=value.now,
        )
    assert current.observation is not None
    assert current.observation.observation_sequence == 1
    assert current.observation.credential_fingerprint == value.fingerprint


def test_gate_off_and_auth_domains_fail_before_service_or_store(http_authority, monkeypatch):
    value = http_authority
    calls = []
    monkeypatch.setattr(value.service, "register", lambda *_args: calls.append("register"))
    services = value.app.extensions["fleet"]["services"]
    saved_service = services.pop("workflow_fixed_test_qualification")
    value.app.config["PLATFORM_WORKFLOW_FIXED_TEST_QUALIFICATION_ENABLED"] = False
    response = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=_registration_body(value), headers=ADMIN_HEADERS, base_url="http://localhost")
    assert response.status_code == 404
    assert calls == []
    services["workflow_fixed_test_qualification"] = saved_service
    value.app.config["PLATFORM_WORKFLOW_FIXED_TEST_QUALIFICATION_ENABLED"] = True
    node_as_operator = value.client.post(
        "/api/platform/v1/nodes/fixed-test-qualifications/registration-a/observations",
        json=_observation_body(value), headers=ADMIN_HEADERS, base_url="http://localhost")
    assert node_as_operator.status_code == 403
    operator_as_node = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=_registration_body(value), headers={
            **ADMIN_HEADERS, "X-Platform-Node-Credential": value.credential,
        }, base_url="http://localhost")
    assert operator_as_node.status_code == 401

    cross_origin = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=_registration_body(value), headers={"Origin": "https://attacker.example"},
        base_url="http://localhost")
    assert cross_origin.status_code == 403
    non_json = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        data="not-json", content_type="text/plain", headers=ADMIN_HEADERS,
        base_url="http://localhost")
    assert non_json.status_code == 400


@pytest.mark.parametrize("body_change", [
    {"owner_id": "other@example.test"},
    {"actor_id": "other@example.test"},
    {"credential_fingerprint": "0" * 64},
])
def test_authority_fields_cannot_be_injected_in_body(http_authority, body_change):
    value = http_authority
    body = _registration_body(value)
    body.update(body_change)
    response = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        data=json.dumps(body), content_type="application/json",
        headers=ADMIN_HEADERS, base_url="http://localhost")
    assert response.status_code == 400


def test_duplicate_and_oversized_json_are_bounded(http_authority):
    value = http_authority
    body = json.dumps(_registration_body(value), separators=(",", ":"))
    duplicate = body[:-1] + ',"expected_issuer":"controller-b"}'
    response = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        data=duplicate, content_type="application/json",
        headers=ADMIN_HEADERS, base_url="http://localhost")
    assert response.status_code == 400
    oversized = b"{" + b'"x":"' + b"a" * 65540 + b'"}'
    response = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        data=oversized, content_type="application/json",
        headers=ADMIN_HEADERS, base_url="http://localhost")
    assert response.status_code == 413


def test_cross_owner_revoke_is_hidden_and_owner_revoke_is_scoped(http_authority):
    value = http_authority
    registered = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=_registration_body(value), headers=ADMIN_HEADERS, base_url="http://localhost")
    assert registered.status_code == 201
    value.app.config["DEV_OPERATOR"] = "other@example.test"
    response = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations/registration-a/revoke",
        json={"workspace_id": WORKSPACE, "reason": "operator"},
        headers=ADMIN_HEADERS, base_url="http://localhost")
    assert response.status_code == 404
    value.app.config["DEV_OPERATOR"] = OWNER
    response = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations/registration-a/revoke",
        json={"workspace_id": WORKSPACE, "reason": "operator"},
        headers=ADMIN_HEADERS, base_url="http://localhost")
    assert response.status_code == 200


def test_observation_path_registration_id_is_bound_to_body(http_authority):
    value = http_authority
    registered = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=_registration_body(value), headers=ADMIN_HEADERS, base_url="http://localhost")
    assert registered.status_code == 201
    response = value.client.post(
        "/api/platform/v1/nodes/fixed-test-qualifications/registration-other/observations",
        json=_observation_body(value),
        headers={"X-Platform-Node-Credential": value.credential}, base_url="http://localhost")
    assert response.status_code == 404
    with value.service.repository.repository.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM platform_fixed_test_qualification_observations"
        ).fetchone()[0] == 0


@pytest.mark.parametrize("field,value", [
    ("owner_id", "other@example.test"),
    ("node_id", "other-node"),
    ("credential_fingerprint", "0" * 64),
])
def test_node_observation_rejects_body_authority_injection(http_authority, field, value):
    fixture = http_authority
    registered = fixture.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=_registration_body(fixture), headers=ADMIN_HEADERS, base_url="http://localhost")
    assert registered.status_code == 201
    body = _observation_body(fixture)
    body[field] = value
    response = fixture.client.post(
        "/api/platform/v1/nodes/fixed-test-qualifications/registration-a/observations",
        json=body, headers={"X-Platform-Node-Credential": fixture.credential},
        base_url="http://localhost")
    assert response.status_code == 400
    with fixture.service.repository.repository.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM platform_fixed_test_qualification_observations"
        ).fetchone()[0] == 0


def test_registration_requires_real_scoped_evidence_and_maps_store_failure(http_authority, monkeypatch):
    fixture = http_authority
    missing = replace(
        fixture.policy,
        qualification_evidence=(ArtifactReference("missing-evidence", "a" * 64, 12),),
    )
    missing_body = {
        "registration": fixture.registered.payload(),
        "qualification_policy": missing.payload(),
        "expected_issuer": "controller-a",
    }
    response = fixture.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=missing_body, headers=ADMIN_HEADERS, base_url="http://localhost")
    assert response.status_code == 400
    assert response.get_json()["error"] == "workflow_fixed_test_qualification_evidence_unavailable"

    original_get = fixture.store.get

    def fail_store(*_args, **_kwargs):
        raise ArtifactError("read_failed")

    monkeypatch.setattr(fixture.store, "get", fail_store)
    unavailable = fixture.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=_registration_body(fixture), headers=ADMIN_HEADERS, base_url="http://localhost")
    assert unavailable.status_code == 503
    assert fixture.artifacts_root.as_posix() not in unavailable.get_data(as_text=True)
    monkeypatch.setattr(fixture.store, "get", original_get)


@pytest.mark.parametrize("scope", ["foreign-owner", "foreign-workspace"])
def test_registration_rejects_real_evidence_outside_owner_workspace_scope(http_authority, scope):
    fixture = http_authority
    if scope == "foreign-owner":
        evidence_owner, evidence_workspace = "other@example.test", WORKSPACE
    else:
        fixture.platform.upsert_workspace(OWNER, {
            "workspace_id": "workspace-b", "name": "Workspace B", "backend": "local",
            "root_path": "/unused/workspace-b", "default_node_id": None, "enabled": True,
        })
        evidence_owner, evidence_workspace = OWNER, "workspace-b"
    source = fixture.store.root.parent / f"{scope}-evidence.txt"
    source.write_bytes(f"{scope} evidence".encode())
    manifest = fixture.store.put_file(evidence_owner, evidence_workspace, source)
    policy = replace(fixture.policy, qualification_evidence=(ArtifactReference(
        manifest["artifact_id"], manifest["sha256"], manifest["size"]),))
    body = {
        "registration": fixture.registered.payload(),
        "qualification_policy": policy.payload(),
        "expected_issuer": "controller-a",
    }
    response = fixture.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=body, headers=ADMIN_HEADERS, base_url="http://localhost")
    assert response.status_code == 400
    assert response.get_json()["error"] == "workflow_fixed_test_qualification_evidence_unavailable"
    with fixture.service.repository.repository.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM platform_fixed_test_sandbox_registrations"
        ).fetchone()[0] == 0


def test_registration_rejects_unready_evidence(http_authority):
    fixture = http_authority
    artifact_id = fixture.policy.qualification_evidence[0].artifact_id
    manifest_path = fixture.store.root / artifact_id / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["ready"] = False
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    response = fixture.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=_registration_body(fixture), headers=ADMIN_HEADERS, base_url="http://localhost")
    assert response.status_code == 400
    assert response.get_json()["error"] == "workflow_fixed_test_qualification_evidence_unavailable"


def test_evidence_snapshot_barrier_covers_reads_and_registration_writer(http_authority, monkeypatch):
    from contextlib import contextmanager

    import hub.application.workflow_fixed_test_qualification as service_module

    fixture = http_authority
    state = {"held": False, "events": []}

    @contextmanager
    def observed_barrier(_root):
        assert state["held"] is False
        state["held"] = True
        state["events"].append("barrier-enter")
        try:
            yield
        finally:
            state["events"].append("barrier-exit")
            state["held"] = False

    original_get = fixture.store.get
    original_read = fixture.store.read
    original_register = fixture.service.repository.register_admin_policy

    def checked_get(*args, **kwargs):
        assert state["held"]
        state["events"].append("get")
        return original_get(*args, **kwargs)

    def checked_read(*args, **kwargs):
        assert state["held"]
        state["events"].append("read")
        return original_read(*args, **kwargs)

    def checked_register(*args, **kwargs):
        assert state["held"]
        state["events"].append("writer")
        return original_register(*args, **kwargs)

    monkeypatch.setattr(service_module, "artifact_snapshot_barrier", observed_barrier)
    monkeypatch.setattr(fixture.store, "get", checked_get)
    monkeypatch.setattr(fixture.store, "read", checked_read)
    monkeypatch.setattr(fixture.service.repository, "register_admin_policy", checked_register)

    result = fixture.service.register(OWNER, _registration_body(fixture))
    assert result["registration_id"] == fixture.registered.registration_id
    assert state == {
        "held": False,
        "events": ["barrier-enter", "get", "read", "get", "writer", "barrier-exit"],
    }

    state["events"].clear()
    replacement_registration = replace(fixture.registered, registration_id="registration-b")
    replacement_values = {
        "registration": replacement_registration.payload(),
        "qualification_policy": fixture.policy.payload(),
        "expected_issuer": "controller-a",
    }
    result = fixture.service.replace(OWNER, "registration-a", replacement_values)
    assert result["registration_id"] == "registration-b"
    assert state == {
        "held": False,
        "events": ["barrier-enter", "get", "read", "get", "writer", "barrier-exit"],
    }


def test_register_observe_read_replace_observe_revoke_lifecycle(http_authority):
    from hub.infrastructure.workflow_fixed_test_qualification_repository import (
        WorkflowFixedTestQualificationRepositoryError,
    )

    fixture = http_authority
    registered = fixture.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=_registration_body(fixture), headers=ADMIN_HEADERS, base_url="http://localhost")
    assert registered.status_code == 201
    observed = fixture.client.post(
        "/api/platform/v1/nodes/fixed-test-qualifications/registration-a/observations",
        json=_observation_body(fixture),
        headers={"X-Platform-Node-Credential": fixture.credential}, base_url="http://localhost")
    assert observed.status_code == 201
    with fixture.service.repository.repository.transaction() as connection:
        current = fixture.service.repository.read_current_in_writer(
            connection, registration=fixture.registered, expected_issuer="controller-a",
            owner_id=OWNER, workspace_id=WORKSPACE, node_id="node-a",
            node_boot_id=fixture.policy.node_boot_id,
            credential_fingerprint=fixture.fingerprint,
            source_alias=fixture.registered.source_alias, now=fixture.now,
        )
    assert current.observation is not None

    replacement_registration = replace(fixture.registered, registration_id="registration-b")
    replacement_body = {
        "registration": replacement_registration.payload(),
        "qualification_policy": fixture.policy.payload(),
        "expected_issuer": "controller-a",
    }
    replaced = fixture.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations/registration-a/replace",
        json=replacement_body, headers=ADMIN_HEADERS, base_url="http://localhost")
    assert replaced.status_code == 201, replaced.get_json()
    assert replaced.get_json()["qualification"]["registration_id"] == "registration-b"

    replacement_observation_body = {
        **_observation_body(fixture),
        "registration": replacement_registration.payload(),
    }
    replacement_observation = fixture.client.post(
        "/api/platform/v1/nodes/fixed-test-qualifications/registration-b/observations",
        json=replacement_observation_body,
        headers={"X-Platform-Node-Credential": fixture.credential}, base_url="http://localhost")
    assert replacement_observation.status_code == 201, replacement_observation.get_json()

    revoked = fixture.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations/registration-b/revoke",
        json={"workspace_id": WORKSPACE, "reason": "replaced after validation"},
        headers=ADMIN_HEADERS, base_url="http://localhost")
    assert revoked.status_code == 200, revoked.get_json()
    assert revoked.get_json()["qualification"]["lifecycle"] == "revoked"
    with (fixture.service.repository.repository.transaction() as connection,
          pytest.raises(WorkflowFixedTestQualificationRepositoryError,
                        match="registration_(inactive|missing)")):
        fixture.service.repository.read_current_in_writer(
            connection, registration=replacement_registration, expected_issuer="controller-a",
            owner_id=OWNER, workspace_id=WORKSPACE, node_id="node-a",
            node_boot_id=fixture.policy.node_boot_id,
            credential_fingerprint=fixture.fingerprint,
            source_alias=replacement_registration.source_alias, now=fixture.now,
        )


def test_rotation_rejects_old_http_credential_and_old_current_fingerprint(http_authority):
    from hub.infrastructure.workflow_fixed_test_qualification_repository import (
        WorkflowFixedTestQualificationRepositoryError,
    )

    fixture = http_authority
    registered = fixture.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=_registration_body(fixture), headers=ADMIN_HEADERS, base_url="http://localhost")
    assert registered.status_code == 201
    first = fixture.client.post(
        "/api/platform/v1/nodes/fixed-test-qualifications/registration-a/observations",
        json=_observation_body(fixture),
        headers={"X-Platform-Node-Credential": fixture.credential}, base_url="http://localhost")
    assert first.status_code == 201

    rotated_secret = "rotated-node-credential-0123456789"
    rotated = fixture.platform.provision_node_credential(OWNER, "node-a", secret=rotated_secret)
    old = fixture.client.post(
        "/api/platform/v1/nodes/fixed-test-qualifications/registration-a/observations",
        json=_observation_body(fixture),
        headers={"X-Platform-Node-Credential": fixture.credential}, base_url="http://localhost")
    assert old.status_code == 403
    auth = fixture.platform.authenticate_node_credential("node-a", rotated_secret)
    assert auth is not None
    new = fixture.client.post(
        "/api/platform/v1/nodes/fixed-test-qualifications/registration-a/observations",
        json=_observation_body(fixture),
        headers={"X-Platform-Node-Credential": rotated["credential"]},
        base_url="http://localhost")
    assert new.status_code == 201, new.get_json()
    assert new.get_json()["observation"]["observation"]["observation_sequence"] == 2
    with (fixture.service.repository.repository.transaction() as connection,
          pytest.raises(WorkflowFixedTestQualificationRepositoryError, match="credential_stale")):
        fixture.service.repository.read_current_in_writer(
            connection, registration=fixture.registered, expected_issuer="controller-a",
            owner_id=OWNER, workspace_id=WORKSPACE, node_id="node-a",
            node_boot_id=fixture.policy.node_boot_id,
            credential_fingerprint=fixture.fingerprint,
            source_alias=fixture.registered.source_alias, now=fixture.now,
        )


def test_revoke_requires_owner_and_exact_workspace_scope(http_authority):
    value = http_authority
    value.platform.upsert_workspace(OWNER, {
        "workspace_id": "workspace-b", "name": "Workspace B", "backend": "local",
        "root_path": "/unused/workspace-b", "default_node_id": None, "enabled": True,
    })
    evidence_path = value.store.root.parent / "workspace-b-evidence.txt"
    evidence_path.write_bytes(b"evidence for workspace b")
    manifest_b = value.store.put_file(OWNER, "workspace-b", evidence_path)
    first = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=_registration_body(value), headers=ADMIN_HEADERS, base_url="http://localhost")
    assert first.status_code == 201
    second_registration = replace(value.registered, workspace_id="workspace-b")
    second_policy = replace(value.policy, qualification_evidence=(ArtifactReference(
        manifest_b["artifact_id"], manifest_b["sha256"], manifest_b["size"]),))
    second_body = {
        "registration": second_registration.payload(),
        "qualification_policy": second_policy.payload(),
        "expected_issuer": "controller-a",
    }
    second = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json=second_body, headers=ADMIN_HEADERS, base_url="http://localhost")
    assert second.status_code == 201, second.get_json()

    wrong_workspace = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations/registration-a/revoke",
        json={"workspace_id": "workspace-missing", "reason": "wrong scope"},
        headers=ADMIN_HEADERS, base_url="http://localhost")
    assert wrong_workspace.status_code == 404
    with value.service.repository.repository.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM platform_fixed_test_sandbox_registrations "
            "WHERE owner_id=? AND lifecycle='active'", (OWNER,),
        ).fetchone()[0] == 2

    revoke_second = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations/registration-a/revoke",
        json={"workspace_id": "workspace-b", "reason": "workspace-b retirement"},
        headers=ADMIN_HEADERS, base_url="http://localhost")
    assert revoke_second.status_code == 200, revoke_second.get_json()
    with value.service.repository.repository.transaction(write=False) as connection:
        states = connection.execute(
            "SELECT workspace_id,lifecycle FROM platform_fixed_test_sandbox_registrations "
            "WHERE owner_id=? ORDER BY workspace_id", (OWNER,),
        ).fetchall()
    assert [tuple(row) for row in states] == [("workspace-a", "active"), ("workspace-b", "revoked")]

    revoke_first = value.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations/registration-a/revoke",
        json={"workspace_id": WORKSPACE, "reason": "workspace-a retirement"},
        headers=ADMIN_HEADERS, base_url="http://localhost")
    assert revoke_first.status_code == 200
