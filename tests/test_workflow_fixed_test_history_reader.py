"""Bounded all-generation fixed-test history observation tests."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from test_workflow_dag_fixed_test_integration import OWNER, STEP, WORKFLOW, WORKSPACE
from test_workflow_fixed_test_reader21_aggregate import _fixture

from hub.infrastructure.workflow_fixed_test_history_reader import (
    WorkflowFixedTestHistoryError,
    read_fixed_test_history,
)


def test_history_reader_inventory_is_immutable_and_fixed_deny(tmp_path: Path):
    setup, context, _registration, _inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            before = connection.total_changes
            trace = []
            connection.set_trace_callback(trace.append)
            first = read_fixed_test_history(connection, repository=value.workflows,
                owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=4)
            second = read_fixed_test_history(connection, repository=value.workflows,
                owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=4)
            assert first == second
            assert first.scope.workflow_revision == context.admission_revision
            assert first.current_generations == ((STEP, 1),)
            assert len(first.generations) == 1
            item = first.generations[0]
            assert item.context.context == context
            assert item.occupied is True
            assert item.terminal_proof_present is False
            assert first.execution_authorized is False
            assert first.release_authorized is False
            assert first.settlement_authorized is False
            assert first.terminal_receipt_authenticated is False
            assert connection.total_changes == before
            assert connection.in_transaction
            statements = [sql.lstrip().upper() for sql in trace]
            assert statements and all(sql.startswith(("SELECT", "PRAGMA")) for sql in statements)
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["unknown-budget", "unknown-dispatch", "released-capability", "released-lease"])
def test_history_reader_rejects_or_retains_unknown_footprints(tmp_path: Path, mutation: str):
    setup, _context, _registration, _inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            if mutation == "unknown-budget":
                connection.execute("UPDATE workflow_budget_reservations SET settlement='unknown' WHERE workflow_id=?", (WORKFLOW,))
            elif mutation == "unknown-dispatch":
                connection.execute("UPDATE workflow_dispatches SET stage='unknown' WHERE workflow_id=?", (WORKFLOW,))
            elif mutation == "released-capability":
                connection.execute("UPDATE capability_reservations SET state='released',release_evidence_digest=? WHERE workflow_id=?", ('a' * 64, WORKFLOW))
            else:
                connection.execute("UPDATE workflow_dag_writer_leases SET state='released' WHERE workflow_id=?", (WORKFLOW,))
            result = read_fixed_test_history(connection, repository=value.workflows,
                owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=4)
            assert result.generations[0].occupied is True
            assert result.release_authorized is False
            assert result.settlement_authorized is False
            assert connection.in_transaction
    finally:
        value.runtime.close_all()


def test_history_reader_rejects_scope_orphan_and_bad_transaction(tmp_path: Path):
    setup, _context, _registration, _inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            connection.execute("PRAGMA ignore_check_constraints=ON")
            connection.execute("UPDATE workflow_fixed_test_contexts SET context_digest=? WHERE workflow_id=?", ('f' * 64, WORKFLOW))
            with pytest.raises(WorkflowFixedTestHistoryError):
                read_fixed_test_history(connection, repository=value.workflows,
                    owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=4)
        connection = sqlite3.connect(value.workflows.db_path)
        with pytest.raises(WorkflowFixedTestHistoryError, match="transaction_invalid"):
            read_fixed_test_history(connection, repository=value.workflows,
                owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=4)
        connection.close()
    finally:
        value.runtime.close_all()


def _clone(connection, table, *, workflow=WORKFLOW, generation=1, changes=None):
    cursor = connection.cursor()
    cursor.row_factory = sqlite3.Row
    try:
        row = dict(cursor.execute(f'SELECT * FROM main.{table} WHERE workflow_id=? AND generation=? LIMIT 1',
            (workflow, generation)).fetchone())
        row.update(changes or {})
        columns = ','.join('"' + name + '"' for name in row)
        cursor.execute(f'INSERT INTO main.{table} ({columns}) VALUES ({",".join("?" for _ in row)})', tuple(row.values()))
    finally:
        cursor.close()


def _history(connection, context):
    """Retained-data fixture only; never executes admission or releases resources.

    The historical 'released' lease and reused receive receipt are inventory
    inputs. They are deliberately not physical stop/authenticated receive proof.
    """
    from dataclasses import replace

    from fleet_core.remote_workflow_test import remote_test_command_id
    from fleet_core.workflow.identity import dispatch_token

    token = dispatch_token(OWNER, WORKFLOW, STEP, 2)
    newer = replace(context, generation=2, workflow_revision=5, admission_revision=6, dispatch_token=token)
    connection.execute("UPDATE workflow_runs SET revision=6 WHERE workflow_id=?", (WORKFLOW,))
    connection.execute("UPDATE workflow_steps SET is_current=0,state='unknown' WHERE workflow_id=?", (WORKFLOW,))
    connection.execute("UPDATE workflow_dispatches SET stage='unknown' WHERE workflow_id=?", (WORKFLOW,))
    connection.execute("UPDATE workflow_budget_reservations SET settlement='unknown' WHERE workflow_id=?", (WORKFLOW,))
    connection.execute("UPDATE workflow_dag_root_reservations SET settlement='unknown' WHERE workflow_id=?", (WORKFLOW,))
    connection.execute("UPDATE workflow_dag_writer_leases SET state='released' WHERE workflow_id=?", (WORKFLOW,))
    _clone(connection, 'workflow_steps', changes={"generation": 2, "is_current": 1, "state": 'dispatching'})
    _clone(connection, 'workflow_dispatches', changes={"generation": 2, "token": token, "stage": 'intent'})
    _clone(connection, 'workflow_budget_reservations', changes={"generation": 2, "settlement": 'reserved'})
    _clone(connection, 'capability_reservations', changes={"generation": 2})
    _clone(connection, 'capability_step_bindings', changes={"generation": 2, "admission_revision": 6})
    _clone(connection, 'workflow_dag_writer_leases', changes={"generation": 2, "dispatch_token": token, "state": 'held'})
    _clone(connection, 'workflow_fixed_test_contexts', changes={"generation": 2, "dispatch_token": token,
        "context_snapshot": newer.canonical_bytes, "context_digest": newer.context_digest,
        "command_id": remote_test_command_id(token)})
    return newer


def test_multigeneration_history_retains_unknown_occupancy_and_current_generation(tmp_path):
    setup, context, _registration, _inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            newer = _history(connection, context)
            connection.execute("INSERT INTO workflow_budget_checks(owner_id,workflow_id,step_key,generation) VALUES(?,?,?,1)",
                (OWNER, WORKFLOW, STEP))
            before = connection.total_changes
            result = read_fixed_test_history(connection, repository=value.workflows,
                owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=6)
            assert result.current_generations == ((STEP, 2),)
            assert [(fact.generation, fact.is_current) for fact in result.generations] == [(1, False), (2, True)]
            old, new = result.generations
            assert old.dispatch.stage == 'unknown'
            assert old.budget.settlement == 'unknown'
            assert old.lease_state == 'released'
            assert old.occupied and new.occupied
            assert result.root_budget.settlement == 'unknown'
            assert new.context.context == newer
            assert len(result.active_checks) == 1
            assert result.execution_authorized is result.release_authorized is result.settlement_authorized is False
            assert connection.total_changes == before
    finally:
        value.runtime.close_all()


def test_multistep_inventory_includes_pristine_current_sibling_without_erasing_history(tmp_path):
    import copy
    import hashlib
    import json
    from dataclasses import replace

    from fleet_core.workflow.dag import parse_dag_definition
    from fleet_core.workflow.identity import canonical_json

    setup, context, _registration, _inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            row = connection.execute("SELECT definition_snapshot FROM workflow_runs WHERE workflow_id=?", (WORKFLOW,)).fetchone()
            raw = json.loads(row[0])
            sibling = copy.deepcopy(raw['steps'][0])
            sibling['step_key'] = 'zz-followup'
            sibling['isolation']['workspace_ref']['id'] = 'followup-slot'
            raw['steps'].append(sibling)
            definition = parse_dag_definition(canonical_json(raw))
            digest = hashlib.sha256(definition.snapshot).hexdigest()
            connection.execute("UPDATE workflow_runs SET definition_snapshot=?,definition_digest=? WHERE workflow_id=?",
                (definition.snapshot, digest, WORKFLOW))
            updated = replace(context, definition_digest=digest)
            connection.execute("UPDATE workflow_fixed_test_contexts SET context_snapshot=?,context_digest=? WHERE workflow_id=?",
                (updated.canonical_bytes, updated.context_digest, WORKFLOW))
            _history(connection, updated)
            _clone(connection, 'workflow_steps', changes={"step_key": 'zz-followup', "generation": 1,
                "is_current": 1, "state": 'pending', "position": 1, "resolved_snapshot": None, "resolved_digest": None,
                "target_key": None, "active_deadline": None, "wait_deadline": None})
            result = read_fixed_test_history(connection, repository=value.workflows,
                owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=6)
            assert result.current_generations == ((STEP, 2), ('zz-followup', 1))
            assert [(fact.step_key, fact.generation) for fact in result.generations] == [
                (STEP, 1), (STEP, 2), ('zz-followup', 1)]
            assert result.generations[-1].occupied is False
            assert all(fact.occupied for fact in result.generations[:2])
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", [
    "template", "max-active", "owner-role", "adapter", "operating-system",
    "input-alias", "residency", "result-limit", "memory", "disk", "requirements-capability", "bound-capability",
])
def test_history_rejects_rewritten_fixed_test_requirements_and_capability_binding(tmp_path, mutation):
    """Recomputed snapshot digests do not turn a different admission into history."""
    import hashlib
    from dataclasses import replace

    from fleet_core.capability import (
        BoundCapability,
        CapabilityRequirement,
        SelectionRequirements,
        TargetBinding,
    )
    from fleet_core.workflow.contract_types import CatalogRef

    setup, context, _registration, _inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            row = connection.execute(
                "SELECT snapshot,requirements_snapshot FROM capability_step_bindings WHERE workflow_id=?",
                (WORKFLOW,)).fetchone()
            binding = TargetBinding.from_snapshot(row[0])
            requirements = SelectionRequirements.from_snapshot(row[1])
            if mutation == "template":
                requirements = replace(requirements, template=CatalogRef("unrelated-template", 1))
            elif mutation == "max-active":
                requirements = replace(requirements, max_active_seconds=86400)
            elif mutation == "owner-role":
                requirements = replace(requirements, owner_role="other-role")
            elif mutation == "adapter":
                requirements = replace(requirements, adapter_id="other-adapter")
            elif mutation == "operating-system":
                requirements = replace(requirements, operating_systems=("windows",))
            elif mutation == "input-alias":
                requirements = replace(requirements, input_aliases=("other-input",))
            elif mutation == "residency":
                requirements = replace(requirements, residency_aliases=("public",))
            elif mutation == "result-limit":
                requirements = replace(requirements, result_limit_bytes=1)
            elif mutation == "memory":
                requirements = replace(requirements, memory_bytes=1)
                binding = replace(binding, memory_bytes=1)
            elif mutation == "disk":
                requirements = replace(requirements, disk_bytes=1)
                binding = replace(binding, disk_bytes=1)
            elif mutation == "requirements-capability":
                requirements = replace(requirements,
                    capabilities=(CapabilityRequirement("unrelated-capability", (1,)),))
            else:
                original = binding.capabilities[0]
                binding = replace(binding, capabilities=(BoundCapability(
                    "unrelated-capability", original.revision, original.definition_digest),))
            binding = replace(binding,
                requirements_digest=hashlib.sha256(requirements.snapshot).hexdigest())
            binding_digest = hashlib.sha256(binding.snapshot).hexdigest()
            rewritten = replace(context, binding_digest=binding_digest)
            connection.execute(
                "UPDATE capability_step_bindings SET snapshot=?,digest=?,requirements_snapshot=?,memory_bytes=?,disk_bytes=? WHERE workflow_id=?",
                (binding.snapshot, binding_digest, requirements.snapshot, binding.memory_bytes, binding.disk_bytes, WORKFLOW))
            connection.execute(
                "UPDATE workflow_fixed_test_contexts SET context_snapshot=?,context_digest=? WHERE workflow_id=?",
                (rewritten.canonical_bytes, rewritten.context_digest, WORKFLOW))
            with pytest.raises(WorkflowFixedTestHistoryError):
                read_fixed_test_history(connection, repository=value.workflows,
                    owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=4)
    finally:
        value.runtime.close_all()


def test_history_rejects_missing_edge_for_definition_ancestor(tmp_path):
    """Resolved consumers must retain exactly one generation edge per ancestor."""
    import copy
    import hashlib
    import json
    from dataclasses import replace

    from fleet_core.workflow.dag import parse_dag_definition
    from fleet_core.workflow.identity import canonical_json

    setup, context, _registration, _inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            row = connection.execute("SELECT definition_snapshot FROM workflow_runs WHERE workflow_id=?", (WORKFLOW,)).fetchone()
            raw = json.loads(row[0])
            prerequisite = copy.deepcopy(raw["steps"][0])
            prerequisite["step_key"] = "aa-prerequisite"
            prerequisite["isolation"]["workspace_ref"]["id"] = "prerequisite-slot"
            raw["steps"][0]["requires"] = ["aa-prerequisite"]
            raw["steps"].append(prerequisite)
            definition = parse_dag_definition(canonical_json(raw))
            digest = hashlib.sha256(definition.snapshot).hexdigest()
            connection.execute("UPDATE workflow_runs SET definition_snapshot=?,definition_digest=? WHERE workflow_id=?",
                (definition.snapshot, digest, WORKFLOW))
            rewritten = replace(context, definition_digest=digest)
            connection.execute("UPDATE workflow_fixed_test_contexts SET context_snapshot=?,context_digest=? WHERE workflow_id=?",
                (rewritten.canonical_bytes, rewritten.context_digest, WORKFLOW))
            _clone(connection, "workflow_steps", changes={"step_key": "aa-prerequisite", "generation": 1,
                "is_current": 1, "state": "pending", "position": 0, "resolved_snapshot": None,
                "resolved_digest": None, "target_key": None, "active_deadline": None, "wait_deadline": None})
            connection.execute("UPDATE workflow_steps SET position=1 WHERE workflow_id=? AND step_key=?",
                (WORKFLOW, STEP))
            with pytest.raises(WorkflowFixedTestHistoryError):
                read_fixed_test_history(connection, repository=value.workflows,
                    owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=4)
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize('mutation', ['generation-gap', 'no-current', 'newer-history', 'position',
    'bad-contract', 'bad-resolved', 'bad-binding', 'bad-lease-token', 'missing-context', 'missing-budget',
    'missing-root', 'wrong-revision', 'wrong-digest', 'owner-scope', 'workspace-scope', 'orphan-budget',
    'partial-released', 'oversized-target', 'oversized-contract', 'future-admission'])
def test_history_rejects_adversarial_retained_associations_without_writes(tmp_path, mutation):
    from dataclasses import replace
    setup, context, _registration, _inputs = _fixture(tmp_path)
    value = setup[0]
    connection = sqlite3.connect(value.workflows.db_path, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys=OFF')
    connection.execute('PRAGMA ignore_check_constraints=ON')
    connection.execute('BEGIN IMMEDIATE')
    try:
        if mutation == 'generation-gap':
            connection.execute('UPDATE workflow_steps SET generation=3 WHERE workflow_id=?', (WORKFLOW,))
        elif mutation == 'no-current':
            connection.execute('UPDATE workflow_steps SET is_current=0 WHERE workflow_id=?', (WORKFLOW,))
        elif mutation == 'newer-history':
            _clone(connection, 'workflow_steps', changes={"generation": 2, "is_current": 0, "state": 'pending',
                "active_deadline": None, "resolved_snapshot": None, "resolved_digest": None, "target_key": None})
        elif mutation == 'position':
            connection.execute('UPDATE workflow_steps SET position=2 WHERE workflow_id=?', (WORKFLOW,))
        elif mutation == 'bad-contract':
            connection.execute("UPDATE workflow_steps SET contract_snapshot=X'7B7D' WHERE workflow_id=?", (WORKFLOW,))
        elif mutation == 'bad-resolved':
            connection.execute('UPDATE workflow_steps SET resolved_digest=? WHERE workflow_id=?', ('f' * 64, WORKFLOW))
        elif mutation == 'bad-binding':
            connection.execute('UPDATE capability_step_bindings SET memory_bytes=memory_bytes+1 WHERE workflow_id=?', (WORKFLOW,))
        elif mutation == 'bad-lease-token':
            connection.execute('UPDATE workflow_dag_writer_leases SET dispatch_token=? WHERE workflow_id=?', ('f' * 64, WORKFLOW))
        elif mutation in {'missing-context', 'missing-budget', 'missing-root'}:
            table = {'missing-context': 'workflow_fixed_test_contexts', 'missing-budget': 'workflow_budget_reservations',
                'missing-root': 'workflow_dag_root_reservations'}[mutation]
            connection.execute(f'DELETE FROM {table} WHERE workflow_id=?', (WORKFLOW,))
        elif mutation == 'wrong-revision':
            connection.execute('UPDATE workflow_runs SET revision=5 WHERE workflow_id=?', (WORKFLOW,))
        elif mutation == 'wrong-digest':
            connection.execute('UPDATE workflow_runs SET definition_digest=? WHERE workflow_id=?', ('f' * 64, WORKFLOW))
        elif mutation in {'owner-scope', 'workspace-scope'}:
            field = 'owner_id' if mutation == 'owner-scope' else 'workspace_id'
            connection.execute(f'UPDATE capability_reservations SET {field}=? WHERE workflow_id=?', ('other', WORKFLOW))
        elif mutation == 'orphan-budget':
            _clone(connection, 'workflow_budget_reservations', changes={"step_key": 'orphan'})
        elif mutation == 'partial-released':
            connection.execute("UPDATE capability_reservations SET state='released' WHERE workflow_id=?", (WORKFLOW,))
        elif mutation == 'oversized-target':
            connection.execute('UPDATE workflow_dispatches SET target_key=? WHERE workflow_id=?', ('x' * 1000000, WORKFLOW))
        elif mutation == 'oversized-contract':
            connection.execute('UPDATE workflow_steps SET contract_snapshot=? WHERE workflow_id=?', (b'x' * 1000000, WORKFLOW))
        else:
            newer = replace(context, admission_revision=8)
            connection.execute('UPDATE workflow_fixed_test_contexts SET context_snapshot=?,context_digest=? WHERE workflow_id=?',
                (newer.canonical_bytes, newer.context_digest, WORKFLOW))
        connection.commit()
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('BEGIN IMMEDIATE')
        before = connection.total_changes
        with pytest.raises(WorkflowFixedTestHistoryError):
            read_fixed_test_history(connection, repository=value.workflows,
                owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=4)
        assert connection.total_changes == before
        assert connection.in_transaction
    finally:
        connection.rollback()
        connection.close()
        value.runtime.close_all()


@pytest.mark.parametrize('factory', [None, sqlite3.Row, lambda cursor, row: {'unexpected': row}])
def test_history_preserves_original_factories_and_does_not_open_connection(tmp_path, monkeypatch, factory):
    setup, _context, _registration, _inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            connection.row_factory = factory
            original_text = connection.text_factory
            monkeypatch.setattr(sqlite3, 'connect', lambda *a, **kw: pytest.fail('second connection opened'))
            result = read_fixed_test_history(connection, repository=value.workflows,
                owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=4)
            assert result.generations
            assert connection.row_factory is factory
            assert connection.text_factory is original_text
            assert connection.in_transaction
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize('mutation', ['attach', 'temp', 'query-only', 'foreign-keys', 'text-factory', 'foreign-main'])
def test_history_rejects_unsafe_original_transaction_without_lifecycle_changes(tmp_path, mutation):
    setup, _context, _registration, _inputs = _fixture(tmp_path)
    value = setup[0]
    connection = sqlite3.connect(value.workflows.db_path if mutation != 'foreign-main' else tmp_path / 'foreign.db',
        isolation_level=None)
    connection.execute('PRAGMA foreign_keys=ON')
    if mutation == 'attach':
        connection.execute("ATTACH DATABASE ':memory:' AS other")
    elif mutation == 'temp':
        connection.execute('CREATE TEMP TABLE workflow_runs AS SELECT * FROM main.workflow_runs')
    elif mutation == 'query-only':
        connection.execute('PRAGMA query_only=ON')
    elif mutation == 'foreign-keys':
        connection.execute('PRAGMA foreign_keys=OFF')
    elif mutation == 'text-factory':
        connection.text_factory = bytes
    connection.execute('BEGIN')
    try:
        before = connection.total_changes
        with pytest.raises(WorkflowFixedTestHistoryError, match='transaction_invalid'):
            read_fixed_test_history(connection, repository=value.workflows,
                owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=4)
        assert connection.in_transaction
        assert connection.total_changes == before
    finally:
        connection.rollback()
        connection.close()
        value.runtime.close_all()


@pytest.mark.parametrize('revision', [True, False, 1.5, '4', -1, 0, 9007199254740992])
def test_history_rejects_nonexact_revision(tmp_path, revision):
    setup, _context, _registration, _inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            with pytest.raises(WorkflowFixedTestHistoryError):
                read_fixed_test_history(connection, repository=value.workflows,
                    owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=revision)
            assert connection.in_transaction
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize('table', ['workflow_steps', 'workflow_artifact_refs', 'workflow_evidence'])
def test_history_rejects_inventory_overflow_before_materializing_all_rows(tmp_path, table):
    from hub.infrastructure.workflow_fixed_test_history_reader import MAX_HISTORY_ROWS

    setup, _context, _registration, _inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            if table == 'workflow_steps':
                for generation in range(2, MAX_HISTORY_ROWS + 2):
                    _clone(connection, table, changes={'generation': generation, 'is_current': 0, 'state': 'pending', 'active_deadline': None, 'resolved_snapshot': None, 'resolved_digest': None, 'target_key': None})
            elif table == 'workflow_artifact_refs':
                for index in range(MAX_HISTORY_ROWS + 1):
                    connection.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
                        (OWNER, WORKSPACE, WORKFLOW, STEP, 1, 'output:k' + str(index), 'artifact', 'a' * 64, 0))
            else:
                # Evidence table has multiple facts per generation; the row cap
                # must count rows, not deduplicate to generation identities.
                for index in range(MAX_HISTORY_ROWS + 1):
                    connection.execute('INSERT INTO workflow_evidence(owner_id,workspace_id,workflow_id,step_key,generation,'
                        'evidence_key,validator_ref,subject_digest,result,source,report_artifact_id,report_hash,report_size,content_digest,is_current,created_at) '
                        'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (OWNER, WORKSPACE, WORKFLOW, STEP, 1, 'e' + str(index), 'validator', 'a' * 64,
                         'passed', 'agent_reported', 'artifact', 'c' * 64, 0, 'b' * 64, 0, 1))
            before = connection.total_changes
            with pytest.raises(WorkflowFixedTestHistoryError, match='history_limit'):
                read_fixed_test_history(connection, repository=value.workflows,
                    owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=4)
            assert connection.total_changes == before
    finally:
        value.runtime.close_all()


def test_history_multiple_output_refs_and_no_write_authorizer(tmp_path):
    from dataclasses import FrozenInstanceError
    setup, _context, _registration, _inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            for index in range(2):
                connection.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
                    (OWNER, WORKSPACE, WORKFLOW, STEP, 1, 'output:k' + str(index), 'artifact', 'a' * 64, 0))
            writes = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_DELETE, sqlite3.SQLITE_UPDATE,
                      sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_INDEX,
                      sqlite3.SQLITE_DROP_TABLE, sqlite3.SQLITE_DROP_INDEX, sqlite3.SQLITE_TRANSACTION}
            rejected = []

            def read_only(action, table, column, database, source):
                read_pragmas = {'foreign_keys', 'query_only', 'database_list', 'table_info', 'table_xinfo',
                               'index_list', 'index_xinfo', 'index_info', 'foreign_key_list'}
                if action in writes or (action == sqlite3.SQLITE_PRAGMA and table not in read_pragmas):
                    rejected.append((action, table))
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            connection.set_authorizer(read_only)
            result = read_fixed_test_history(connection, repository=value.workflows,
                owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, expected_revision=4)
            connection.set_authorizer(None)
            assert rejected == []
            with pytest.raises((FrozenInstanceError, AttributeError)):
                result.generations = ()
            assert result.generations[0].occupied
    finally:
        value.runtime.close_all()
