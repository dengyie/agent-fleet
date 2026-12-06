"""DAG command provider denial never proves terminal zero usage.

These tests exercise only the original Usage writer's admission boundary.
They neither install the future execution schema nor admit/execute a DAG,
authenticate a terminal receipt, settle a child/root, or create zero events.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from fleet_core.platform_command import PlatformCommand
from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION, remote_test_command_id
from hub.infrastructure.command_repository import CommandRepository
from hub.infrastructure.usage_repository import UsageLimitExceeded, UsageRepository

OWNER = "owner@example.test"
FIXED_COMMAND = remote_test_command_id("a" * 64)


@pytest.fixture
def usage(tmp_path: Path) -> UsageRepository:
    repository = UsageRepository(tmp_path / "platform.db", enforce_limits=False)
    repository.init()
    return repository


def _command(usage: UsageRepository, command_id: str = FIXED_COMMAND, **changes) -> None:
    repository = CommandRepository(usage.db_path, clock=lambda: 100)
    repository.init()
    values = dict(command_id=command_id, owner_id=OWNER, target_node="node-a",
        action=REMOTE_TEST_ACTION, resource_id="workspace-a", arguments={},
        retry_class="manual_only", expires_at=1000, run_id=None, grant_id=None)
    values.update(changes)
    # Seed isolated historical/corrupted source facts directly. The current
    # Command writer correctly refuses unqualified fixed-test execution; this
    # fixture must not bypass its guard or claim a successful DAG admission.
    command = PlatformCommand.create(**values)
    with sqlite3.connect(usage.db_path) as connection:
        connection.execute(
            "INSERT INTO platform_commands(command_id,owner_id,target_node,action,resource_id,arguments,"
            "retry_class,expires_at,args_hash,run_id,grant_id,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (command.command_id, command.owner_id, command.target_node, command.action,
             command.resource_id, json.dumps(command.arguments), command.retry_class,
             command.expires_at, command.args_digest, command.run_id, command.grant_id,
             "queued", 100, 100))


def _facts(usage: UsageRepository) -> tuple:
    with sqlite3.connect(usage.db_path) as connection:
        catalog = connection.execute("SELECT name,sql FROM sqlite_master ORDER BY name").fetchall()
        tables = connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
        rows = tuple((name, connection.execute(
            'SELECT * FROM "' + name.replace('"', '""') + '" ORDER BY rowid').fetchall())
            for (name,) in tables)
    return tuple(catalog), rows


def _deny(usage: UsageRepository, command_id, *, owner: str = OWNER) -> None:
    with pytest.raises(UsageLimitExceeded) as error:
        usage.admit(owner, "model", "provider-attempt", 1, 1, now=110,
                    estimated_tokens=1, command_id=command_id)
    assert error.value.dimension == "usage"


def test_exact_dag_fixed_command_denies_before_usage_or_authority_writes(usage) -> None:
    _command(usage)
    before = _facts(usage)

    _deny(usage, FIXED_COMMAND)

    assert _facts(usage) == before


@pytest.mark.parametrize("state", ["fresh", "pending", "settled"])
def test_fixed_command_denies_before_both_usage_replays(usage, state) -> None:
    if state != "fresh":
        pending = usage.admit(OWNER, "model", "provider-attempt", 1, 1,
                              now=100, estimated_tokens=3)
        if state == "settled":
            usage.settle(pending, {"input_tokens": 1, "output_tokens": 2},
                         "succeeded", now=101)
    _command(usage)
    before = _facts(usage)

    _deny(usage, FIXED_COMMAND)

    assert _facts(usage) == before


@pytest.mark.parametrize("source", ["missing_table", "missing_row", "partial_table"])
def test_reserved_fixed_command_fails_closed_without_complete_command_source(usage, source) -> None:
    if source == "missing_row":
        CommandRepository(usage.db_path).init()
    elif source == "partial_table":
        with sqlite3.connect(usage.db_path) as connection:
            connection.execute("CREATE TABLE platform_commands(command_id TEXT PRIMARY KEY)")
            connection.execute("INSERT INTO platform_commands VALUES(?)", (FIXED_COMMAND,))
    before = _facts(usage)

    _deny(usage, FIXED_COMMAND)

    assert _facts(usage) == before


@pytest.mark.parametrize("change", [
    {"owner_id": "other@example.test"}, {"action": "tool.other"},
    {"run_id": "unexpected-run"}, {"retry_class": "read_only"},
    {"grant_id": "unexpected-grant"},
])
def test_reserved_fixed_command_cannot_be_reclassified_by_damaged_source(usage, change) -> None:
    _command(usage, **change)
    before = _facts(usage)

    _deny(usage, FIXED_COMMAND)

    assert _facts(usage) == before


@pytest.mark.parametrize("command_id", [
    "workflow-test-", "workflow-test-short", "workflow-test-" + "A" * 64,
    "workflow-test-" + "a" * 63, "workflow-test-" + "a" * 65,
    "workflow-test-" + "a" * 64 + "\x00suffix",
])
def test_malformed_reserved_command_never_exposes_provider_route(usage, command_id) -> None:
    before = _facts(usage)

    _deny(usage, command_id)

    assert _facts(usage) == before


@pytest.mark.parametrize("owner", [OWNER, "other@example.test"])
def test_fixed_action_under_different_command_id_still_denies(usage, owner) -> None:
    _command(usage, "unexpected-command")
    before = _facts(usage)

    _deny(usage, "unexpected-command", owner=owner)

    assert _facts(usage) == before


@pytest.mark.parametrize("command_id", [None, "ordinary-command"])
def test_ordinary_provider_admission_and_replays_remain_compatible(usage, command_id) -> None:
    if command_id:
        _command(usage, command_id, action="tool.other", retry_class="read_only")
    first = usage.admit(OWNER, "model", "provider-attempt", 1, 1,
                        now=100, command_id=command_id)
    duplicate = usage.admit(OWNER, "model", "provider-attempt", 1, 1,
                            now=101, command_id=command_id)
    assert duplicate.reservation_id == first.reservation_id
    usage.settle(first, {"input_tokens": 1, "output_tokens": 2}, "succeeded", now=102)
    replay = usage.admit(OWNER, "model", "provider-attempt", 1, 1,
                         now=103, command_id=command_id)
    assert replay.reservation_id == first.reservation_id and replay.already_settled
    assert usage.get_run_usage(OWNER, "provider-attempt")["provider_requests"] == 1


def test_unknown_ordinary_command_does_not_change_existing_usage_contract(usage) -> None:
    reservation = usage.admit(OWNER, "model", "provider-attempt", 1, 1,
                              now=100, command_id="ordinary-command")
    assert not reservation.already_settled


def test_command_classification_uses_original_usage_writer_transaction(usage, monkeypatch) -> None:
    _command(usage, "unexpected-command")
    connect = usage._connect
    statements = []
    connections = []

    def traced_connect():
        connection = connect()
        connection.set_trace_callback(statements.append)
        connections.append(connection)
        return connection

    monkeypatch.setattr(usage, "_connect", traced_connect)
    before = _facts(usage)

    _deny(usage, "unexpected-command")

    assert len(connections) == 1
    begin = statements.index("BEGIN IMMEDIATE")
    classify = next(index for index, sql in enumerate(statements)
                    if "FROM platform_commands" in sql)
    assert begin < classify
    assert not any("FROM platform_usage_events e" in sql for sql in statements)
    assert _facts(usage) == before


def test_integrity_retry_retains_command_source_and_denies_new_fixed_classification(usage, monkeypatch) -> None:
    _command(usage, "ordinary-command", action="tool.other")
    connect = usage._connect
    first = True

    class CollisionConnection:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, parameters=()):
            if sql.startswith("INSERT INTO platform_usage_reservations"):
                raise sqlite3.IntegrityError("simulated concurrent key collision")
            result = self.connection.execute(sql, parameters)
            if sql == "ROLLBACK":
                # A changed source becomes visible only after the first
                # writer released its lock. The retry must classify it again.
                with sqlite3.connect(usage.db_path) as connection:
                    connection.execute("UPDATE platform_commands SET action=? WHERE command_id=?",
                        (REMOTE_TEST_ACTION, "ordinary-command"))
            return result

        def close(self):
            self.connection.close()

    def collide_once():
        nonlocal first
        connection = connect()
        if first:
            first = False
            return CollisionConnection(connection)
        return connection

    monkeypatch.setattr(usage, "_connect", collide_once)

    _deny(usage, "ordinary-command")

    with sqlite3.connect(usage.db_path) as connection:
        assert connection.execute("SELECT count(*) FROM platform_usage_reservations").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM platform_usage_events").fetchone()[0] == 0
