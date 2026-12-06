"""Real same-database tests for the fixed-test qualification authority."""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import replace

import pytest

from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.workflow_fixed_test_qualification_repository import (
    RegisteredFixedTestQualification,
    WorkflowFixedTestQualificationRepository,
    WorkflowFixedTestQualificationRepositoryError,
)
from hub.infrastructure.workflow_repository import WorkflowRepository
from tests.test_workflow_dag_fixed_test_contract import qualification, registration
from tests.test_workflow_fixed_test_qualification_integration import reader22


OWNER = "owner@example.test"
WORKSPACE = "workspace-a"
NODE = "node-a"
ISSUER = "node-agent-a"
ACTOR = "admin-a"


@pytest.fixture
def authority(tmp_path):
    workflows, artifacts, _artifact = reader22(tmp_path)
    platform = PlatformRepository(workflows.db_path)
    enrollment = platform.enroll_node(OWNER, {"node_id": NODE, "label": "fixture-node"})
    assert workflows.migrate_workflow_fixed_test_qualification(
        enabled=True, artifact_root=artifacts, backup_root=tmp_path / "before-qualification",
    )
    secret = enrollment["credential"].split(":", 1)[1]
    auth = platform.authenticate_node_credential(NODE, secret, remote_addr="127.0.0.1")
    assert auth is not None
    authority = WorkflowFixedTestQualificationRepository(WorkflowRepository(workflows.db_path))
    return authority, workflows, platform, auth["credential_fingerprint"]


def _policy(*, node_id: str = NODE, qualified_at: float = 10.0,
            valid_until: float = 100.0, **changes):
    return replace(qualification(), node_id=node_id, qualified_at=qualified_at,
                   valid_until=valid_until, **changes)


def _registration(*, registration_id: str = "registration-a"):
    return replace(registration(), registration_id=registration_id, owner_id=OWNER,
                   workspace_id=WORKSPACE)


def _install(authority, *, now: float = 11.0, policy=None, registration_value=None):
    registration_value = registration_value or _registration()
    policy = policy or _policy()
    return authority.register_admin_policy(
        registration_value, qualification_policy=policy, expected_issuer=ISSUER,
        actor_id=ACTOR, now=now,
    )


def _observe(authority, workflows, fingerprint, *, now: float = 12.0,
             registration_id: str = "registration-a", policy=None, **changes):
    policy = policy or _policy()
    values = {
        "registration_id": registration_id, "issuer_id": ISSUER,
        "owner_id": OWNER, "workspace_id": WORKSPACE, "node_id": NODE,
        "node_boot_id": policy.node_boot_id, "qualification": policy,
        "credential_fingerprint": fingerprint, "now": now,
    }
    values.update(changes)
    with workflows.transaction() as connection:
        return authority.record_node_observation(connection, **values)


def test_real_registration_authenticated_observation_and_same_writer_read(authority):
    store, workflows, _platform, fingerprint = authority
    retained = _install(store)
    observation = _observe(store, workflows, fingerprint)
    assert isinstance(retained, RegisteredFixedTestQualification)
    assert observation.observation_sequence == 1
    assert observation.credential_fingerprint == fingerprint
    with workflows.transaction() as connection:
        current = store.read_current_in_writer(
            connection, registration=retained.registration, expected_issuer=ISSUER,
            owner_id=OWNER, workspace_id=WORKSPACE, node_id=NODE,
            node_boot_id=retained.qualification_policy.node_boot_id,
            credential_fingerprint=fingerprint, source_alias="source", now=12.0,
        )
    assert current.observation == observation
    assert current.qualification_policy == retained.qualification_policy


def test_observation_exact_replay_is_idempotent_without_extra_row(authority):
    store, workflows, _platform, fingerprint = authority
    retained = _install(store)
    first = _observe(store, workflows, fingerprint)
    second = _observe(store, workflows, fingerprint)
    assert second == first
    with workflows.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM platform_fixed_test_qualification_observations"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM platform_fixed_test_sandbox_registrations"
        ).fetchone()[0] == 1
    assert retained.registration.registration_digest == hashlib.sha256(
        retained.registration.canonical_bytes).hexdigest()


def test_registration_replay_is_exact_and_changed_policy_conflicts(authority):
    store, workflows, _platform, _fingerprint = authority
    first = _install(store)
    assert _install(store) == first
    changed = _policy(physical_resource_key="0" * 64)
    with pytest.raises(WorkflowFixedTestQualificationRepositoryError, match="registration_conflict"):
        _install(store, policy=changed)
    with workflows.transaction(write=False) as connection:
        rows = connection.execute(
            "SELECT registration_id,lifecycle,qualification_policy_digest "
            "FROM platform_fixed_test_sandbox_registrations"
        ).fetchall()
        assert len(rows) == 1
        assert tuple(rows[0]) == ("registration-a", "active", first.qualification_policy.qualification_digest)


def test_authentication_fingerprint_rotation_requires_new_observation(authority):
    store, workflows, platform, old_fingerprint = authority
    retained = _install(store)
    _observe(store, workflows, old_fingerprint)
    platform.provision_node_credential(OWNER, NODE, secret="y" * 40)
    with workflows.transaction() as connection:
        with pytest.raises(WorkflowFixedTestQualificationRepositoryError, match="credential_stale"):
            store.read_current_in_writer(
                connection, registration=retained.registration, expected_issuer=ISSUER,
                owner_id=OWNER, workspace_id=WORKSPACE, node_id=NODE,
                node_boot_id=retained.qualification_policy.node_boot_id,
                credential_fingerprint=old_fingerprint, source_alias="source", now=13.0,
            )
    auth = platform.authenticate_node_credential(NODE, "y" * 40)
    assert auth is not None
    new = _observe(store, workflows, auth["credential_fingerprint"], now=14.0)
    assert new.observation_sequence == 2
    with workflows.transaction() as connection:
        current = store.read_current_in_writer(
            connection, registration=retained.registration, expected_issuer=ISSUER,
            owner_id=OWNER, workspace_id=WORKSPACE, node_id=NODE,
            node_boot_id=retained.qualification_policy.node_boot_id,
            credential_fingerprint=auth["credential_fingerprint"], source_alias="source", now=14.0,
        )
    assert current.observation == new


def test_scope_issuer_boot_and_policy_drift_do_not_write_observation(authority):
    store, workflows, _platform, fingerprint = authority
    _install(store)
    cases = (
        {"issuer_id": "other-issuer"},
        {"node_id": "other-node"},
        {"node_boot_id": "other-boot"},
        {"qualification": _policy(physical_resource_key="0" * 64)},
    )
    for changes in cases:
        with pytest.raises(WorkflowFixedTestQualificationRepositoryError, match="conflict"):
            _observe(store, workflows, fingerprint, **changes)
    with workflows.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM platform_fixed_test_qualification_observations"
        ).fetchone()[0] == 0


def test_revocation_blocks_current_read_and_preserves_history(authority):
    store, workflows, _platform, fingerprint = authority
    retained = _install(store)
    observation = _observe(store, workflows, fingerprint)
    store.revoke("registration-a", actor_id="admin-b", reason="operator", now=15.0)
    with workflows.transaction() as connection:
        with pytest.raises(WorkflowFixedTestQualificationRepositoryError, match="inactive"):
            store.read_current_in_writer(
                connection, registration=retained.registration, expected_issuer=ISSUER,
                owner_id=OWNER, workspace_id=WORKSPACE, node_id=NODE,
                node_boot_id=retained.qualification_policy.node_boot_id,
                credential_fingerprint=fingerprint, source_alias="source", now=15.0,
            )
    assert observation.observation_sequence == 1
    with workflows.transaction(write=False) as connection:
        row = connection.execute(
            "SELECT lifecycle,retired_actor_id,retirement_reason FROM platform_fixed_test_sandbox_registrations"
        ).fetchone()
        assert tuple(row) == ("revoked", "admin-b", "operator")


def test_replacement_retains_old_history_and_new_policy_is_independent(authority):
    store, workflows, _platform, fingerprint = authority
    old = _install(store, now=11.0)
    _observe(store, workflows, fingerprint, now=12.0)
    new_registration = _registration(registration_id="registration-b")
    new_policy = _policy(qualified_at=16.0, valid_until=200.0)
    replacement = store.register_admin_policy(
        new_registration, qualification_policy=new_policy, expected_issuer=ISSUER,
        actor_id=ACTOR, now=16.0, replace_registration_id=old.registration_id,
    )
    assert replacement.registration_id == "registration-b"
    with workflows.transaction(write=False) as connection:
        rows = connection.execute(
            "SELECT registration_id,lifecycle,retired_at,replacement_registration_id "
            "FROM platform_fixed_test_sandbox_registrations ORDER BY registration_id"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            ("registration-a", "replaced", 16.0, "registration-b"),
            ("registration-b", "active", None, None),
        ]
    with pytest.raises(WorkflowFixedTestQualificationRepositoryError, match="inactive"):
        _observe(store, workflows, fingerprint, registration_id="registration-a", now=17.0)
    # The new policy has a fresh boot and interval, and cannot reuse old proof.
    with pytest.raises(WorkflowFixedTestQualificationRepositoryError, match="missing"):
        with workflows.transaction() as connection:
            store.read_current_in_writer(
                connection, registration=new_registration, expected_issuer=ISSUER,
                owner_id=OWNER, workspace_id=WORKSPACE, node_id=NODE,
                node_boot_id=new_policy.node_boot_id, credential_fingerprint=fingerprint,
                source_alias="source", now=17.0,
            )


def test_failed_replacement_preserves_active_registration(authority):
    store, workflows, _platform, _fingerprint = authority
    original = _install(store, now=11.0)
    replacement = _registration(registration_id="registration-b")
    with pytest.raises(WorkflowFixedTestQualificationRepositoryError, match="replacement_time"):
        store.register_admin_policy(
            replacement, qualification_policy=_policy(qualified_at=10.0, valid_until=200.0),
            expected_issuer=ISSUER, actor_id="admin-b", now=10.5,
            replace_registration_id=original.registration_id,
        )
    with workflows.transaction(write=False) as connection:
        rows = connection.execute(
            "SELECT registration_id,lifecycle FROM platform_fixed_test_sandbox_registrations"
        ).fetchall()
        assert [tuple(row) for row in rows] == [("registration-a", "active")]


@pytest.mark.parametrize("field,value", [
    ("owner_id", "other@example.test"),
    ("workspace_id", "workspace-other"),
    ("node_id", "node-other"),
    ("source_alias", "other-source"),
])
def test_current_read_rejects_scope_or_alias_drift(authority, field, value):
    store, workflows, _platform, fingerprint = authority
    retained = _install(store)
    _observe(store, workflows, fingerprint)
    arguments = {
        "registration": retained.registration, "expected_issuer": ISSUER,
        "owner_id": OWNER, "workspace_id": WORKSPACE, "node_id": NODE,
        "node_boot_id": retained.qualification_policy.node_boot_id,
        "credential_fingerprint": fingerprint, "source_alias": "source", "now": 12.0,
    }
    arguments[field] = value
    with workflows.transaction() as connection:
        with pytest.raises(WorkflowFixedTestQualificationRepositoryError):
            store.read_current_in_writer(connection, **arguments)


@pytest.mark.parametrize("method", ["record", "read"])
def test_original_transaction_and_schema_are_required(authority, method):
    store, workflows, _platform, fingerprint = authority
    retained = _install(store)
    if method == "read":
        _observe(store, workflows, fingerprint)
    with workflows.transaction() as original:
        if method == "record":
            result = store.record_node_observation(
                original, registration_id=retained.registration_id, issuer_id=ISSUER,
                owner_id=OWNER, workspace_id=WORKSPACE, node_id=NODE,
                node_boot_id=retained.qualification_policy.node_boot_id,
                qualification=retained.qualification_policy,
                credential_fingerprint=fingerprint, now=12.0,
            )
            assert result.observation_sequence == 1
        else:
            writes = []
            original.set_trace_callback(writes.append)
            before = original.total_changes
            current = store.read_current_in_writer(
                original, registration=retained.registration, expected_issuer=ISSUER,
                owner_id=OWNER, workspace_id=WORKSPACE, node_id=NODE,
                node_boot_id=retained.qualification_policy.node_boot_id,
                credential_fingerprint=fingerprint, source_alias="source", now=12.0,
            )
            original.set_trace_callback(None)
            assert current.observation is not None
            assert original.total_changes == before
            assert not any(statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE"))
                           for statement in writes)
            assert original.in_transaction
            assert original.row_factory is sqlite3.Row


def test_same_database_caller_transaction_is_accepted_and_rollback_is_atomic(authority):
    store, workflows, _platform, fingerprint = authority
    retained = _install(store)
    connection = sqlite3.connect(workflows.db_path, isolation_level=None)
    original_row_factory = connection.row_factory
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("BEGIN IMMEDIATE")
    try:
        result = store.record_node_observation(
            connection, registration_id=retained.registration_id, issuer_id=ISSUER,
            owner_id=OWNER, workspace_id=WORKSPACE, node_id=NODE,
            node_boot_id=retained.qualification_policy.node_boot_id,
            qualification=retained.qualification_policy,
            credential_fingerprint=fingerprint, now=12.0,
        )
        assert result.observation_sequence == 1
        current = store.read_current_in_writer(
            connection, registration=retained.registration, expected_issuer=ISSUER,
            owner_id=OWNER, workspace_id=WORKSPACE, node_id=NODE,
            node_boot_id=retained.qualification_policy.node_boot_id,
            credential_fingerprint=fingerprint, source_alias="source", now=12.0,
        )
        assert current.observation == result
        assert connection.in_transaction
        assert connection.row_factory is original_row_factory
        connection.rollback()
    finally:
        connection.close()
    with workflows.transaction(write=False) as reader:
        assert reader.execute(
            "SELECT COUNT(*) FROM platform_fixed_test_qualification_observations"
        ).fetchone()[0] == 0


def test_wrong_database_attached_database_and_query_only_are_rejected(authority, tmp_path):
    store, workflows, _platform, fingerprint = authority
    retained = _install(store)

    def record(connection):
        return store.record_node_observation(
            connection, registration_id=retained.registration_id, issuer_id=ISSUER,
            owner_id=OWNER, workspace_id=WORKSPACE, node_id=NODE,
            node_boot_id=retained.qualification_policy.node_boot_id,
            qualification=retained.qualification_policy,
            credential_fingerprint=fingerprint, now=12.0,
        )

    other_path = tmp_path / "other.sqlite"
    with sqlite3.connect(other_path, isolation_level=None) as other:
        other.row_factory = sqlite3.Row
        other.execute("PRAGMA foreign_keys=ON")
        other.execute("BEGIN")
        with pytest.raises(WorkflowFixedTestQualificationRepositoryError, match="transaction"):
            record(other)
        other.rollback()

    connection = sqlite3.connect(workflows.db_path, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("ATTACH DATABASE ? AS side", (str(tmp_path / "side.sqlite"),))
    connection.execute("BEGIN")
    with pytest.raises(WorkflowFixedTestQualificationRepositoryError, match="transaction"):
        record(connection)
    connection.rollback()
    connection.execute("DETACH DATABASE side")
    connection.execute("BEGIN")
    connection.execute("PRAGMA query_only=ON")
    with pytest.raises(WorkflowFixedTestQualificationRepositoryError, match="transaction"):
        record(connection)
    connection.execute("PRAGMA query_only=OFF")
    connection.rollback()
    connection.close()


@pytest.mark.parametrize("bad_now", [True, float("nan"), float("inf"), 10**1000])
def test_invalid_administrator_time_is_rejected_before_persistence(authority, bad_now):
    store, workflows, _platform, _fingerprint = authority
    with pytest.raises(WorkflowFixedTestQualificationRepositoryError, match="time"):
        store.register_admin_policy(
            _registration(), qualification_policy=_policy(), expected_issuer=ISSUER,
            actor_id=ACTOR, now=bad_now,
        )
    with workflows.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM platform_fixed_test_sandbox_registrations"
        ).fetchone()[0] == 0


@pytest.mark.parametrize("disabled", ["workspace", "node"])
def test_disabled_workspace_or_node_cannot_record_current_observation(authority, disabled):
    store, workflows, platform, fingerprint = authority
    retained = _install(store)
    if disabled == "workspace":
        platform.upsert_workspace(OWNER, {"workspace_id": WORKSPACE, "root_path": "/unused", "enabled": False})
    else:
        platform.upsert_node(OWNER, {"node_id": NODE, "enabled": False})
    with workflows.transaction() as connection:
        with pytest.raises(WorkflowFixedTestQualificationRepositoryError, match="scope_unavailable"):
            store.record_node_observation(
                connection, registration_id=retained.registration_id, issuer_id=ISSUER,
                owner_id=OWNER, workspace_id=WORKSPACE, node_id=NODE,
                node_boot_id=retained.qualification_policy.node_boot_id,
                qualification=retained.qualification_policy,
                credential_fingerprint=fingerprint, now=12.0,
            )
    with workflows.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM platform_fixed_test_qualification_observations"
        ).fetchone()[0] == 0


def test_expired_policy_and_forged_fingerprint_cannot_be_observed(authority):
    store, workflows, _platform, fingerprint = authority
    retained = _install(store)
    for now, credential in ((100.0, fingerprint), (12.0, "0" * 64)):
        with workflows.transaction() as connection:
            with pytest.raises(WorkflowFixedTestQualificationRepositoryError):
                store.record_node_observation(
                    connection, registration_id=retained.registration_id, issuer_id=ISSUER,
                    owner_id=OWNER, workspace_id=WORKSPACE, node_id=NODE,
                    node_boot_id=retained.qualification_policy.node_boot_id,
                    qualification=retained.qualification_policy,
                    credential_fingerprint=credential, now=now,
                )
    with workflows.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM platform_fixed_test_qualification_observations"
        ).fetchone()[0] == 0
