"""Production task callback and exact provider admission across real SQLite."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import os
import sqlite3
import threading
from types import SimpleNamespace
import uuid

import pytest

from hub.application.errors import ApplicationError
from hub.application.provider_account_service import ProviderAccountService
from hub.application.task_service import TaskHostPolicy, TaskService
from hub.domain.agent_profiles import NativeProjectRegistration, ProfileDefinition, ProfileError, ProfileLaunch
from hub.domain.task import DomainError
from hub.infrastructure.agent_profile_repository import AgentProfileRepository
from hub.infrastructure.provider_account_repository import ProviderAccountRepository, ProviderAccountStoreError
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
from hub.infrastructure.task_repository import SqliteTaskRepository


OWNER = "owner@example.test"
ACCOUNT = "pa_" + "a" * 32
MACHINE = "mac-local"
NOW = 1796173323.0
TASK = {"machine": MACHINE, "agent_type": "codex", "project": "agent-fleet", "instruction": "inspect",
        "requested_by": OWNER, "client_token": "direct-task"}


@pytest.fixture
def tasks(tmp_path):
    repository = SqliteTaskRepository(tmp_path / "fleet.db")
    repository.init()
    return repository


@pytest.fixture
def profiles(tasks, tmp_path):
    repository = AgentProfileRepository(tasks.db_path, clock=lambda: NOW)
    repository.migrate(enabled=True, backup_root=tmp_path / "profile-backup")
    return repository


@pytest.fixture
def accounts(tmp_path):
    if os.name == 'nt':
        pytest.skip('Hub supervisor store requires POSIX ownership; task participation tests are portable')
    path = tmp_path / "supervisor" / "commands.db"
    SupervisorCommandRepository(path).init()
    repository = ProviderAccountRepository(path, clock=lambda: NOW)
    repository.init()
    with closing(repository._connect()) as connection:
        connection.execute("INSERT INTO provider_accounts VALUES(?,?,?,?,?,7,'ready',1,NULL,NULL,0,'',?,?)",
                           (ACCOUNT, OWNER, MACHINE, "Fixture", "agy", NOW, NOW))
    observations = SimpleNamespace(read_current=lambda machine: {"reachable": True,
        "agents": {"agy": {"installed": True, "provider_accounts": {"schema_version": 1}}}})
    service = ProviderAccountService(repository, None, observations)
    service.authorize = lambda actor: actor == OWNER
    return service, repository, observations


def definition(*, family="codex"):
    target = NativeProjectRegistration("rproj_" + "b" * 64, OWNER, "c" * 64, MACHINE, "agent-fleet")
    return ProfileDefinition("Fixture", target, family,
                             ACCOUNT if family == "agy" else None, 7 if family == "agy" else None)


def request(profile):
    return ProfileLaunch(profile.profile_id, profile.revision, "inspect", "launch-profile")


def snapshot(path):
    with sqlite3.connect(path) as connection:
        return "\n".join(connection.iterdump())


def enqueue(connection, machine, account, payload, key):
    command_id = "cmd_" + uuid.uuid4().hex
    connection.execute("INSERT INTO supervisor_commands(command_id,machine_id,session_id,action,nonce,wire_json,"
                       "issued_s,expires_s,status) VALUES(?,?,?,'manage_provider_account',?,'{}',?,?,'queued')",
                       (command_id, machine, account, uuid.uuid4().hex, NOW, NOW + 300))
    return {"command_id": command_id, "expires_at": "2026-12-02T03:47:03Z"}


def test_production_task_insertion_keeps_caller_transaction_and_audit_uncommitted(tasks):
    with closing(tasks._connect()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("INSERT INTO audit(ts,actor,action) VALUES('now',?,'caller-sentinel')", (OWNER,))
        task, created = tasks.create_task(connection=connection, **TASK)
        assert created and connection.in_transaction
        assert connection.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
        with sqlite3.connect(tasks.db_path) as reader:
            assert reader.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
            assert reader.execute("SELECT count(*) FROM audit").fetchone()[0] == 0
        connection.execute("ROLLBACK")
        assert connection.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM audit").fetchone()[0] == 0
    assert tasks.get_task(task["task_id"]) is None


@pytest.mark.parametrize("kind", ["not-connection", "not-in-transaction", "wrong-main", "attached-only", "foreign-keys-off", "tuple-rows"])
def test_task_participation_rejects_invalid_connection_without_writes(tasks, tmp_path, kind):
    if kind == "not-connection":
        connection = object()
    elif kind in {"not-in-transaction", "foreign-keys-off", "tuple-rows"}:
        connection = tasks._connect()
        if kind == "foreign-keys-off":
            connection.execute("PRAGMA foreign_keys=OFF")
            connection.execute("BEGIN IMMEDIATE")
        elif kind == "tuple-rows":
            connection.row_factory = None
            connection.execute("BEGIN IMMEDIATE")
    else:
        connection = sqlite3.connect(tmp_path / "different.db", isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        if kind == "attached-only":
            connection.execute("ATTACH DATABASE ? AS task_storage", (str(tasks.db_path),))
        connection.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(sqlite3.ProgrammingError, match="task transaction"):
            tasks.create_task(connection=connection, **TASK)
        assert tasks.list_tasks() == []
        if isinstance(connection, sqlite3.Connection):
            assert connection.execute("SELECT 1").fetchone()[0] == 1
            assert connection.in_transaction is (kind not in {"not-in-transaction"})
    finally:
        if isinstance(connection, sqlite3.Connection):
            connection.close()


def test_task_savepoint_failure_preserves_caller_work_and_transaction(tasks):
    with closing(tasks._connect()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("INSERT INTO audit(ts,actor,action) VALUES('now',?,'caller-sentinel')", (OWNER,))
        with pytest.raises(DomainError, match="invalid_legacy_origin"):
            tasks.create_task(connection=connection, legacy_origin={"owner_id": "wrong"}, **TASK)
        assert connection.in_transaction
        assert connection.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
        assert [row[0] for row in connection.execute("SELECT action FROM audit")] == ["caller-sentinel"]
        task, _ = tasks.create_task(connection=connection, **TASK)
        connection.execute("COMMIT")
    assert tasks.get_task(task["task_id"])["instruction"] == "inspect"


def test_task_savepoint_sits_inside_caller_savepoint_and_can_be_reversed(tasks):
    with closing(tasks._connect()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("SAVEPOINT caller_scope")
        tasks.create_task(connection=connection, **TASK)
        connection.execute("ROLLBACK TO caller_scope")
        connection.execute("RELEASE caller_scope")
        assert connection.in_transaction
        assert connection.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
        connection.commit()
    assert tasks.list_tasks() == []


@pytest.mark.parametrize("bindings", [
    {"confirm": True},
    {"handoff": {"request_digest": "a" * 64, "source_session_id": "fixture-source"}},
    {"legacy_origin": {"owner_id": OWNER, "run_id": "run-fixture", "repository_id": None}},
    {"agent_type": "agy", "provider_account_id": ACCOUNT},
])
def test_external_task_path_retains_original_receipt_and_optional_children(tasks, bindings):
    with closing(tasks._connect()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        original, created = tasks.create_task(connection=connection, **{**TASK, **bindings})
        duplicate, created_again = tasks.create_task(connection=connection, **{**TASK, **bindings})
        assert created and not created_again and duplicate == original
        assert connection.in_transaction
        connection.commit()
    assert tasks.get_task(original["task_id"])["instruction"] == "inspect"


def test_real_task_callback_and_profile_commit_exactly_one_atomic_unit(profiles, tasks):
    profile, _ = profiles.create(OWNER, "create-profile", definition())
    result = profiles.launch(OWNER, request(profile), create_task=tasks.create_task, validate_profile=lambda _: None)
    assert result["created"]
    task = tasks.get_task(result["task_id"])
    assert task["machine"] == result["snapshot"]["machine_id"] == MACHINE
    assert task["requested_by"] == OWNER and task["agent_type"] == "codex"
    with sqlite3.connect(tasks.db_path) as connection:
        assert connection.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM audit WHERE action='create_task'").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM task_profile_snapshots").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM agent_profile_mutations WHERE operation='launch'").fetchone()[0] == 1
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert profiles.launch(OWNER, request(profile), create_task=tasks.create_task,
                           validate_profile=lambda _: pytest.fail("replay has no live admission")) == {**result, "created": False}


@pytest.mark.parametrize("failure", ["after-task", "snapshot", "receipt"])
def test_production_callback_profile_failures_rollback_task_audit_snapshot_receipt(profiles, tasks, failure):
    profile, _ = profiles.create(OWNER, "create-profile", definition())
    before = snapshot(tasks.db_path)

    def callback(*, connection, **values):
        result = tasks.create_task(connection=connection, **values)
        if failure == "after-task":
            raise RuntimeError("fixture_after_task")
        table = "task_profile_snapshots" if failure == "snapshot" else "agent_profile_mutations"
        connection.execute(f"CREATE TEMP TRIGGER injected_launch_failure BEFORE INSERT ON main.{table} "
                           "BEGIN SELECT RAISE(ABORT,'fixture_failure'); END")
        return result

    with pytest.raises((RuntimeError, ProfileError)):
        profiles.launch(OWNER, request(profile), create_task=callback, validate_profile=lambda _: None)
    assert snapshot(tasks.db_path) == before


def test_task_callback_validates_profile_connection_main_file(profiles, tasks, tmp_path):
    unrelated = SqliteTaskRepository(tmp_path / "unrelated.db")
    unrelated.init()
    profile, _ = profiles.create(OWNER, "create-profile", definition())
    before = snapshot(tasks.db_path)
    with pytest.raises(ProfileError, match="profile_store_unavailable"):
        profiles.launch(OWNER, request(profile), create_task=unrelated.create_task, validate_profile=lambda _: None)
    assert snapshot(tasks.db_path) == before and unrelated.list_tasks() == []


def test_provider_admission_yields_immutable_exact_secret_free_binding(accounts):
    service, repository, _ = accounts
    with service.task_admission(ACCOUNT, MACHINE, OWNER, expected_revision=7) as binding:
        assert dict(binding) == {"account_id": ACCOUNT, "owner_id": OWNER, "machine": MACHINE, "revision": 7}
        with pytest.raises(TypeError):
            binding["revision"] = 8
        with closing(sqlite3.connect(repository.db_path, timeout=0, isolation_level=None)) as other:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.execute("BEGIN IMMEDIATE")


@pytest.mark.parametrize("revision", [True, False, 0, -1, 1.0, "7", None, 2**53, 2**53 + 1])
def test_provider_admission_revision_requires_exact_positive_integer(accounts, revision):
    with pytest.raises(ApplicationError) as failure:
        with accounts[0].task_admission(ACCOUNT, MACHINE, OWNER, expected_revision=revision):
            pytest.fail("invalid revision admitted")
    assert (failure.value.code, failure.value.status) == ("invalid_provider_account_revision", 400)


def test_provider_admission_repository_rejects_unsafe_json_integer(accounts):
    with pytest.raises(ProviderAccountStoreError) as failure:
        with accounts[1].task_admission(ACCOUNT, MACHINE, OWNER, expected_revision=2**53):
            pytest.fail("unsafe revision admitted by repository")
    assert (failure.value.code, failure.value.status) == ("invalid_provider_account_revision", 400)


def test_provider_admission_accepts_largest_safe_json_integer(accounts):
    service, repository, _ = accounts
    with sqlite3.connect(repository.db_path) as connection:
        connection.execute("UPDATE provider_accounts SET revision=? WHERE account_id=?", (2**53 - 1, ACCOUNT))
    with service.task_admission(ACCOUNT, MACHINE, OWNER, expected_revision=2**53 - 1) as binding:
        assert binding["revision"] == 2**53 - 1


@pytest.mark.parametrize("change,expected,status", [
    ({"expected_revision": 6}, "provider_account_revision_conflict", 409),
    ({"machine": "other"}, "provider_account_not_found", 404),
    ({"actor": "other-owner"}, "forbidden", 403),
    ({"identifier": "pa_" + "d" * 32}, "provider_account_not_found", 404),
])
def test_provider_admission_rejects_wrong_exact_binding(accounts, change, expected, status):
    values = {"identifier": ACCOUNT, "machine": MACHINE, "actor": OWNER, "expected_revision": 7, **change}
    with pytest.raises(ApplicationError) as failure:
        with accounts[0].task_admission(**values):
            pytest.fail("wrong binding admitted")
    assert (failure.value.code, failure.value.status) == (expected, status)


@pytest.mark.parametrize("column,value", [("enabled", 0), ("state", "disabled"), ("state", "signed_out"), ("state", "starting")])
def test_provider_admission_rejects_not_ready_without_account_fallback(accounts, column, value):
    service, repository, _ = accounts
    with closing(repository._connect()) as connection:
        connection.execute(f"UPDATE provider_accounts SET {column}=? WHERE account_id=?", (value, ACCOUNT))
        connection.execute("INSERT INTO provider_accounts VALUES(?,?,?,?,?,7,'ready',1,NULL,NULL,0,'',?,?)",
                           ("pa_" + "b" * 32, OWNER, MACHINE, "Alternative", "agy", NOW, NOW))
    with pytest.raises(ApplicationError) as failure:
        with service.task_admission(ACCOUNT, MACHINE, OWNER, expected_revision=7):
            pytest.fail("unready exact account admitted")
    assert failure.value.code == "provider_account_not_ready"


@pytest.mark.parametrize("snapshot_value", [None, {"reachable": False},
    {"reachable": True, "agents": {"agy": {"installed": None}}},
    {"reachable": True, "agents": {"agy": {"installed": True, "provider_accounts": {"schema_version": True}}}}])
def test_provider_admission_requires_current_exact_provider_support(accounts, snapshot_value):
    service, _, observations = accounts
    observations.read_current = lambda _: snapshot_value
    with pytest.raises(ApplicationError):
        with service.task_admission(ACCOUNT, MACHINE, OWNER, expected_revision=7):
            pytest.fail("unsupported provider admitted")


def test_provider_fence_preserves_downstream_profile_error_and_releases_lock(accounts):
    service, repository, _ = accounts
    error = ProfileError("profile_revision_conflict", 409)
    with pytest.raises(ProfileError) as failure:
        with service.task_admission(ACCOUNT, MACHINE, OWNER, expected_revision=7):
            raise error
    assert failure.value is error
    with closing(repository._connect()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("ROLLBACK")


def test_provider_authorization_is_rechecked_for_each_admission(accounts):
    service, _, _ = accounts
    with service.task_admission(ACCOUNT, MACHINE, OWNER, expected_revision=7):
        pass
    service.authorize = lambda _: False
    with pytest.raises(ApplicationError) as failure:
        with service.task_admission(ACCOUNT, MACHINE, OWNER, expected_revision=7):
            pytest.fail("revoked owner admitted")
    assert failure.value.code == "forbidden"


def test_provider_admission_rejects_future_database_schema_without_repair(accounts):
    service, repository, _ = accounts
    with closing(repository._connect()) as connection:
        connection.execute("UPDATE supervisor_meta SET value='9' WHERE key='provider_accounts_schema'")
    before = snapshot(repository.db_path)
    with pytest.raises(ApplicationError) as failure:
        with service.task_admission(ACCOUNT, MACHINE, OWNER, expected_revision=7):
            pytest.fail("future provider DB schema admitted")
    assert (failure.value.code, failure.value.status) == ("provider_account_schema", 503)
    assert snapshot(repository.db_path) == before


def test_provider_repository_direct_admission_still_checks_owner(accounts):
    _, repository, _ = accounts
    with pytest.raises(ProviderAccountStoreError) as failure:
        with repository.task_admission(ACCOUNT, MACHINE, "other-owner", expected_revision=7):
            pytest.fail("other owner admitted")
    assert (failure.value.code, failure.value.status) == ("provider_account_not_found", 404)


@pytest.mark.parametrize("error", [RuntimeError("caller"), ValueError("caller"), sqlite3.OperationalError("caller"), KeyboardInterrupt()])
def test_provider_admission_preserves_arbitrary_downstream_errors(accounts, error):
    service, repository, _ = accounts
    with pytest.raises(type(error)) as failure:
        with service.task_admission(ACCOUNT, MACHINE, OWNER, expected_revision=7):
            raise error
    assert failure.value is error
    with closing(repository._connect()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("ROLLBACK")


@pytest.mark.parametrize("operation", ["disable", "logout"])
def test_provider_outer_fence_serializes_mutation_after_profile_task_commit(profiles, tasks, accounts, operation):
    service, repository, _ = accounts
    profile, _ = profiles.create(OWNER, "create-profile", definition(family="agy"))
    entered, attempting, release = threading.Event(), threading.Event(), threading.Event()
    events, results = [], {}

    def launch():
        with service.task_admission(ACCOUNT, MACHINE, OWNER, expected_revision=7) as binding:
            events.append("provider_enter")
            entered.set()
            assert release.wait(5)

            def callback(*, connection, **values):
                events.append("task_begin")
                assert binding["revision"] == profile.definition.provider_account_revision
                return tasks.create_task(connection=connection, **values)

            result = profiles.launch(OWNER, request(profile), create_task=callback, validate_profile=lambda _: None)
            events.append("task_commit")
            results["launch"] = result
        events.append("provider_exit")

    def mutate():
        assert entered.wait(5)
        # A real independent writer proves the outer admission fence is held.
        with closing(sqlite3.connect(repository.db_path, timeout=0, isolation_level=None)) as contender:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                contender.execute("BEGIN IMMEDIATE")
        attempting.set()
        results["mutation"] = repository.submit(machine=MACHINE, actor=OWNER, operation=operation,
            token="race-" + operation, identifier=ACCOUNT, enqueue=enqueue)
        events.append("mutation_commit")

    with ThreadPoolExecutor(max_workers=2) as pool:
        launch_future = pool.submit(launch)
        mutate_future = pool.submit(mutate)
        try:
            assert attempting.wait(5)
        finally:
            release.set()
        launch_future.result(timeout=10)
        mutate_future.result(timeout=10)
    assert events.index("provider_enter") < events.index("task_begin") < events.index("task_commit") < events.index("provider_exit")
    assert events.index("task_commit") < events.index("mutation_commit")
    assert results["mutation"][0]["revision"] == 8
    assert profiles.snapshot(OWNER, results["launch"]["task_id"])["provider_account_revision"] == 7
    with pytest.raises(ApplicationError) as failure:
        with service.task_admission(ACCOUNT, MACHINE, OWNER, expected_revision=7):
            pytest.fail("old revision admitted after account change")
    assert failure.value.code == "provider_account_revision_conflict"
    replay = profiles.lookup_launch(OWNER, request(profile))
    assert replay == {**results["launch"], "created": False}
    assert len(tasks.list_tasks()) == 1


def test_real_ordinary_task_receipt_still_replays_after_provider_disable(tasks, accounts):
    provider, repository, observations = accounts
    service = TaskService(tasks, observations, None, TaskHostPolicy(project_whitelist={MACHINE: ["agent-fleet"]}))
    service.provider_accounts = provider
    payload = {key: value for key, value in {**TASK, "agent_type": "agy", "provider_account_id": ACCOUNT}.items() if key != "requested_by"}
    original = service.create(payload, OWNER)
    repository.submit(machine=MACHINE, actor=OWNER, operation="disable", token="disable-original", identifier=ACCOUNT, enqueue=enqueue)
    assert service.create(payload, OWNER) == {**original, "created": False}
    with pytest.raises(ApplicationError) as failure:
        service.create({**payload, "client_token": "new-after-disable"}, OWNER)
    assert failure.value.code == "provider_account_not_ready"
    assert len(tasks.list_tasks()) == 1
