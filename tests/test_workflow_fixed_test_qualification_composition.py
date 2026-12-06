"""Explicit qualification configuration at the real application entry points."""
from __future__ import annotations

import sqlite3
from dataclasses import replace

import pytest

from hub.bootstrap import create_app
from hub.config import FleetConfig

GATE = "platform_workflow_fixed_test_qualification_enabled"


def test_qualification_gate_defaults_off(tmp_path):
    config = FleetConfig.from_root(tmp_path)
    assert getattr(config, GATE) is False


@pytest.mark.parametrize("value", [None, 0, 1, "true", "false"])
def test_qualification_gate_rejects_non_boolean_values(tmp_path, value):
    with pytest.raises(ValueError, match="qualification.*gate"):
        FleetConfig.from_root(tmp_path, **{GATE: value})


@pytest.mark.parametrize("platform,workflows", [(False, False), (False, True), (True, False)])
def test_qualification_gate_requires_original_domains(tmp_path, platform, workflows):
    with pytest.raises(ValueError, match="qualification.*requires"):
        FleetConfig.from_root(tmp_path, platform_enabled=platform,
            platform_workflows_enabled=workflows, **{GATE: True})


def test_enabled_qualification_does_not_enable_execution_or_dispatch(tmp_path):
    config = FleetConfig.from_root(tmp_path, platform_enabled=True,
        platform_workflows_enabled=True, **{GATE: True})
    assert getattr(config, GATE) is True
    assert config.platform_workflow_dispatch_enabled is False
    assert config.platform_remote_execution_enabled is False


@pytest.mark.parametrize("value", [1, "true", None])
def test_direct_config_cannot_bypass_bootstrap_gate_type_check(tmp_path, value):
    config = replace(FleetConfig.from_root(tmp_path), **{GATE: value})
    with pytest.raises(ValueError, match="qualification.*gate"):
        create_app(config)


def test_direct_config_cannot_bypass_bootstrap_dependencies(tmp_path):
    config = replace(FleetConfig.from_root(tmp_path), **{GATE: True})
    with pytest.raises(ValueError, match="qualification.*requires"):
        create_app(config)


def test_real_app_gate_off_has_no_qualification_service_routes_or_schema(tmp_path):
    config = FleetConfig.from_root(tmp_path, platform_enabled=True,
        platform_workflows_enabled=True, serve_frontend=False)
    app = create_app(config)
    assert "workflow_fixed_test_qualification" not in app.extensions["fleet"]["services"]
    assert not any("fixed_test_qualification" in name for name in app.blueprints)
    with sqlite3.connect(config.platform_db) as connection:
        assert not connection.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'platform_fixed_test_qualification_%'"
        ).fetchall()
    assert app.test_client().post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations", json={}
    ).status_code == 404


def test_real_app_enabled_gate_requires_explicit_migration(tmp_path):
    from hub.application.workflow_fixed_test_qualification import (
        WorkflowFixedTestQualificationServiceError,
    )

    config = FleetConfig.from_root(tmp_path, platform_enabled=True,
        platform_workflows_enabled=True, serve_frontend=False, **{GATE: True})
    with pytest.raises(WorkflowFixedTestQualificationServiceError) as failure:
        create_app(config)
    assert failure.value.code == "workflow_fixed_test_qualification_reader_required"
    with sqlite3.connect(config.platform_db) as connection:
        assert not connection.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'platform_fixed_test_qualification_%'"
        ).fetchall()


@pytest.mark.parametrize("frozen", [False, True])
def test_real_app_uses_original_reader23_or_refuses_frozen_restore(tmp_path, frozen):
    from hub.application.workflow_fixed_test_qualification import (
        WorkflowFixedTestQualificationServiceError,
    )
    from tests.test_workflow_fixed_test_qualification_integration import (
        migrate,
        reader22,
    )

    repository, artifacts, _artifact = reader22(tmp_path)
    assert migrate(repository, artifacts, tmp_path / "qualification-backup")
    if frozen:
        with repository.transaction() as connection:
            connection.execute("UPDATE workflow_schema_meta SET admission_mode='frozen'")
    config = FleetConfig.from_root(tmp_path, platform_enabled=True,
        platform_db=repository.db_path, platform_artifact_root=artifacts,
        platform_workflows_enabled=True, serve_frontend=False, **{GATE: True})
    if frozen:
        with pytest.raises(WorkflowFixedTestQualificationServiceError) as failure:
            create_app(config, repositories={"workflows": repository})
        assert failure.value.code == "workflow_fixed_test_qualification_reader_required"
        return
    app = create_app(config, repositories={"workflows": repository})
    fleet = app.extensions["fleet"]
    service = fleet["services"]["workflow_fixed_test_qualification"]
    assert service.repository.repository is repository
    assert service.artifact_store is fleet["services"]["platform_artifacts"]
    assert "workflow_fixed_test_qualification_operator" in app.blueprints
    assert "workflow_fixed_test_qualification_node" in app.blueprints
    assert app.test_client().post(
        "/api/platform/v1/nodes/fixed-test-qualifications/missing/observations", json={}
    ).status_code == 403
