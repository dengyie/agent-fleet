"""Input grants reuse signed Commands, their leases and durable terminal receipts."""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import Any

from fleet_core.platform_command import PlatformCommand, args_hash
from hub.domain.artifact_receive import (
    RECEIVE_ACTION,
    ArtifactReceiveError,
    ReceiveRequest,
    RegisteredNodeInputs,
    artifact_inputs,
    receive_grant_id,
    validate_receipt,
)
from hub.domain.artifact_transfer import TransferLimits
from hub.domain.workflow_contract import parse_resolved
from hub.domain.workflow_contract_types import ResolvedContract
from hub.domain.workflow_dag_preparation import (
    DagPreparationCandidate,
    DagPreparationResult,
    DagPreparedCodeMaterial,
    validate_live_preparation,
    validate_persisted_preparation,
)
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.domain.workflow_records import CoordinatorClaim
from hub.platform.artifact_lock import ArtifactSlotError, artifact_io_slot
from hub.platform.artifacts import ArtifactStore

from .artifact_capacity import (
    ArtifactCapacityError,
    capacity_directory,
    check_capacity,
    node_download_key,
)
from .command_repository import CommandRepository
from .platform_db import node_credential_is_current
from .workflow_repository import WorkflowRepository

_DEFAULT_LIMITS = TransferLimits()

_COMMAND_COLUMNS = ("command_id,owner_id,target_node,action,resource_id,arguments,retry_class,expires_at,"
                    "args_hash,run_id,grant_id,signature,status,lease_owner,lease_until,result,idempotency_key")


def _rows(connection, sql, parameters=()):
    cursor = connection.cursor()
    try:
        cursor.row_factory = sqlite3.Row
        return cursor.execute(sql, parameters).fetchall()
    finally:
        cursor.close()


def _one(connection, sql, parameters=()):
    rows = _rows(connection, sql, parameters)
    return rows[0] if rows else None


def node_input_receipts_ready(connection: sqlite3.Connection, *, owner: str, workflow: str,
                              generation: int, resolved: ResolvedContract, target: str,
                              public_key: bytes | None = None, now: float | None = None,
                              code_materials: tuple[DagPreparedCodeMaterial, ...] = ()) -> bool:
    """One bounded batch and O(n) validation; a Hub ArtifactRef is no Node receipt."""
    version = WorkflowRepository._schema_version(connection, owner, workflow)
    if version == 2:
        return _node_input_receipts_ready_versioned(connection, owner=owner, workflow=workflow,
            generation=generation, resolved=resolved, target=target, public_key=public_key, now=now,
            code_materials=code_materials)
    WorkflowRepository._require_v1(connection, owner, workflow)
    return _node_input_receipts_ready_v1(connection, owner=owner, workflow=workflow,
        generation=generation, resolved=resolved, target=target, public_key=public_key)


def _node_input_receipts_ready_v1(connection: sqlite3.Connection, *, owner: str, workflow: str,
                                   generation: int, resolved: ResolvedContract, target: str,
                                   public_key: bytes | None = None) -> bool:
    inputs = artifact_inputs(resolved)
    if not inputs:
        return True
    node = connection.execute("SELECT n.enabled AND ws.enabled FROM nodes n JOIN workspaces ws ON ws.owner_id=n.owner_id WHERE n.owner_id=? AND n.node_id=? AND ws.workspace_id=? LIMIT 1", (owner, target, resolved.workspace_id)).fetchone()
    if node is None:
        return False
    if not node[0]:
        return False
    if public_key is None:
        return False
    exists = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='platform_commands'").fetchone()
    if exists is None:
        return False
    grants = tuple(receive_grant_id(owner, workflow, resolved.step_key, generation, target, ref_key) for ref_key, _artifact in inputs)
    placeholders = ",".join("?" for _grant in grants)
    rows = connection.execute(f"SELECT {_COMMAND_COLUMNS} FROM platform_commands WHERE command_id IN ({placeholders}) LIMIT ?",
                              tuple("receive-" + grant for grant in grants) + (len(grants),)).fetchall()
    commands = {row["command_id"]: row for row in rows}
    for (ref_key, artifact), grant_id in zip(inputs, grants):
        row = commands.get("receive-" + grant_id)
        if row is None or row["status"] != "succeeded" or row["grant_id"] != grant_id:
            return False
        try:
            arguments, result = json.loads(row["arguments"]), json.loads(row["result"])
            if type(arguments) is not dict or type(result) is not dict:
                raise ArtifactReceiveError("receive_grant_corrupt")
            request = ReceiveRequest.parse(dict(row) | {"arguments": arguments}, node_id=target,
                public_key=public_key, now=0, max_bytes=256 * 1024 * 1024, allow_expired=True)
            validate_receipt(request, result)
            expected = {"grant_id": grant_id, "artifact_id": artifact.artifact_id, "sha256": artifact.sha256,
                "size": artifact.size, "input_alias": arguments["input_alias"]}
            actual = tuple(arguments[key] for key in ("artifact_id", "sha256", "size", "workflow_id", "step_key", "generation", "ref_key", "input_digest"))
        except (TypeError, ValueError, KeyError) as exc:
            raise ArtifactReceiveError("receive_grant_corrupt") from exc
        if (actual != (artifact.artifact_id, artifact.sha256, artifact.size, workflow, resolved.step_key, generation, ref_key, resolved.digest)
                or args_hash(arguments) != row["args_hash"] or result != expected or type(result.get("size")) is not int
                or (row["target_node"], row["resource_id"], row["owner_id"], row["action"], row["retry_class"]) !=
                    (target, resolved.workspace_id, owner, RECEIVE_ACTION, "idempotent_with_key")):
            raise ArtifactReceiveError("receive_grant_corrupt")
    return True


def _time_valid(now: object) -> bool:
    return type(now) in (int, float) and 0 <= now <= 253402300799


def _node_enabled(connection, owner, workspace, target) -> bool:
    node = _one(connection, 'SELECT n.enabled,ws.enabled FROM nodes n JOIN workspaces ws '
        'ON ws.owner_id=n.owner_id WHERE n.owner_id=? AND n.node_id=? AND ws.workspace_id=? LIMIT 1',
        (owner, target, workspace))
    return node is not None and tuple(node) == (1, 1)


def _current_node_credential_exists(connection, owner, target) -> bool:
    # Readiness has no caller identity. Exact fingerprint authentication remains
    # in authorize/receipt_guard; this only refuses a revoked current Node key.
    return _one(connection, 'SELECT 1 FROM node_credentials WHERE owner_id=? AND node_id=? AND enabled=1 LIMIT 1',
                (owner, target)) is not None


def _dag_prepared(connection, repository, *, owner, workflow, step_key, generation, now=None, live=True,
                  code_materials: tuple[DagPreparedCodeMaterial, ...] = (), metadata_only: bool = False):
    from fleet_core.workflow.errors import WorkflowValidationError

    from .workflow_dag_execution_reader import WorkflowDagExecutionReader
    from .workflow_dag_preparation_reader import WorkflowDagPreparationReader

    try:
        repository._require_preparation_version(connection, owner, workflow, 2)
        allow_root = False
        reader = WorkflowDagPreparationReader(repository)
        if metadata_only:
            facts = reader.read_metadata(owner, workflow, step_key=step_key, generation=generation,
                                         connection=connection)
        else:
            facts = reader.read(owner, workflow, step_key=step_key, generation=generation,
                                connection=connection, code_materials=code_materials)
            allow_root = facts.footprint.root_budgets == 1
            validate_persisted_preparation(facts, code_materials=code_materials,
                allow_root_budget=allow_root)
        if live and not metadata_only:
            if not _time_valid(now):
                raise ArtifactReceiveError('receive_scope_unavailable')
            current = WorkflowDagExecutionReader(repository).read(owner, workflow, connection=connection)
            validate_live_preparation(facts, current, now=now, code_materials=code_materials,
                allow_root_budget=allow_root)
        return facts
    except (WorkflowValidationError, WorkflowPersistenceError) as exc:
        raise ArtifactReceiveError('receive_scope_unavailable') from exc


def _command_set(connection, *, owner, workflow, generation, resolved, target, public_key,
                 aliases=None, required=True):
    """Read the complete deterministic command/outbox set without re-signing."""
    try:
        return _stored_command_set(connection, owner=owner, workflow=workflow, generation=generation,
            resolved=resolved, target=target, public_key=public_key, aliases=aliases, required=required)
    except sqlite3.Error as exc:
        raise ArtifactReceiveError('receive_grant_corrupt') from exc


def _stored_command_set(connection, *, owner, workflow, generation, resolved, target, public_key,
                        aliases, required):
    artifacts = artifact_inputs(resolved)
    grants = tuple(receive_grant_id(owner, workflow, resolved.step_key, generation, target, key)
                   for key, _artifact in artifacts)
    ids = tuple('receive-' + grant for grant in grants)
    placeholders = ','.join('?' for _item in ids) or 'NULL'
    # Deterministic IDs catch corrupt owner/action/target on expected rows.
    # Extra rows are scoped to this tenant so identical names stay independent.
    rows = _rows(connection, f'SELECT {_COMMAND_COLUMNS} FROM platform_commands WHERE command_id IN ({placeholders}) '
        "OR (owner_id=? AND CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.workflow_id') END=? "
        "AND CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.step_key') END=? "
        "AND CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.generation') END=?) LIMIT ?",
        (*ids, owner, workflow, resolved.step_key, generation, len(ids) + 1))
    if not required:
        if rows:
            raise ArtifactReceiveError('receive_grant_corrupt')
        return ()
    commands = {row['command_id']: dict(row) for row in rows}
    if len(rows) != len(ids) or set(commands) != set(ids):
        raise ArtifactReceiveError('receive_grant_corrupt')
    if ids and type(public_key) is not bytes:
        raise ArtifactReceiveError('receive_grant_corrupt')
    validated = []
    for (ref_key, artifact), grant in zip(artifacts, grants):
        row = commands['receive-' + grant]
        try:
            raw_arguments = row['arguments']
            if type(raw_arguments) is not str or len(raw_arguments) > 65536:
                raise ArtifactReceiveError('receive_grant_corrupt')
            arguments = json.loads(raw_arguments)
            request = ReceiveRequest.parse(row | {'arguments': arguments}, node_id=target, public_key=public_key,
                now=0, max_bytes=256 * 1024 * 1024, allow_expired=True)
            expected = {'workflow_id': workflow, 'step_key': resolved.step_key, 'generation': generation,
                'ref_key': ref_key, 'input_digest': resolved.digest, 'artifact_id': artifact.artifact_id,
                'sha256': artifact.sha256, 'size': artifact.size, 'input_alias': request.input_alias,
                'suffix': request.suffix}
            if (arguments != expected or raw_arguments != json.dumps(arguments, sort_keys=True, separators=(',', ':'))
                    or row['grant_id'] != grant or row['owner_id'] != owner or row['resource_id'] != resolved.workspace_id
                    or row['target_node'] != target or row['run_id'] is not None
                    or row['idempotency_key'] != row['command_id']
                    or row['status'] not in {'queued', 'leased', 'accepted', 'running', 'succeeded', 'failed', 'unknown', 'expired'}
                    or args_hash(arguments) != row['args_hash']
                    or aliases is not None and aliases.get(ref_key) != (request.input_alias, request.suffix)):
                raise ArtifactReceiveError('receive_grant_corrupt')
            outbox = _rows(connection, 'SELECT event_type,payload FROM platform_command_outbox WHERE command_id=? LIMIT 2',
                           (row['command_id'],))
            payload = {'command_id': row['command_id'], 'target_node': target, 'owner_id': owner}
            if (len(outbox) != 1 or outbox[0]['event_type'] != 'command_queued'
                    or outbox[0]['payload'] != json.dumps(payload, sort_keys=True, separators=(',', ':'))):
                raise ArtifactReceiveError('receive_grant_corrupt')
            if row['result'] is not None:
                if type(row['result']) is not str or len(row['result']) > 65536:
                    raise ArtifactReceiveError('receive_grant_corrupt')
                row['result'] = json.loads(row['result'])
            if row['status'] == 'succeeded':
                validate_receipt(request, row['result'])
            row['arguments'] = arguments
            validated.append(row)
        except (TypeError, ValueError, KeyError, OverflowError) as exc:
            raise ArtifactReceiveError('receive_grant_corrupt') from exc
    return tuple(validated)


def _node_input_receipts_ready_versioned(connection: sqlite3.Connection, *, owner: str, workflow: str,
                                         generation: int, resolved: ResolvedContract, target: str,
                                         public_key: bytes | None, now: float | None,
                                         code_materials: tuple[DagPreparedCodeMaterial, ...] = ()) -> bool:
    if not _time_valid(now):
        return False
    try:
        if (not _node_enabled(connection, owner, resolved.workspace_id, target)
                or not _current_node_credential_exists(connection, owner, target)):
            return False
        repository = WorkflowRepository(_one(connection, 'PRAGMA database_list')[2])
        facts = _dag_prepared(connection, repository, owner=owner, workflow=workflow, step_key=resolved.step_key,
                              generation=generation, now=now, code_materials=code_materials)
        row = facts.consumer.step
        if (row.resolved_snapshot, row.resolved_digest, row.target_key) != (resolved.snapshot, resolved.digest, target):
            return False
        commands = _command_set(connection, owner=owner, workflow=workflow, generation=generation,
                                resolved=resolved, target=target, public_key=public_key)
        return all(command['status'] == 'succeeded' for command in commands)
    except (ArtifactReceiveError, sqlite3.Error, WorkflowPersistenceError):
        return False


class ArtifactInputRepository:
    def __init__(self, workflows: WorkflowRepository, commands: CommandRepository, *, signing_key: bytes,
                 public_key: bytes, limits: TransferLimits = _DEFAULT_LIMITS) -> None:
        self.workflows, self.commands = workflows, commands
        self.signing_key, self.public_key = signing_key, public_key
        self.limits = limits
        self.workflows.artifact_input_public_key = public_key

    def artifact_receive_preflight(self, artifacts: ArtifactStore, *,
                                   command: dict[str, Any], status: str, result: dict[str, Any],
                                   worker: str | None, now: float,
                                   credential_fingerprint: str | None) -> tuple[DagPreparedCodeMaterial, ...]:
        """Read exact frozen code envelopes before the command writer.

        The command repository supplies only a read transaction and never owns
        the artifact store.  This callback returns immutable materials; the
        receipt guard repeats all authorization and history checks in the
        subsequent writer transaction.
        """
        if type(artifacts) is not ArtifactStore or command.get('action') != RECEIVE_ACTION:
            raise ArtifactReceiveError('receive_scope_unavailable')
        arguments = command.get('arguments')
        if type(arguments) is not dict or arguments.get('workflow_id') is None:
            raise ArtifactReceiveError('receive_scope_unavailable')
        from .workflow_dag_code_publications import (
            code_publication_snapshot,
            prepare_prepared_code_publications,
        )
        from .workflow_dag_preparation_reader import WorkflowDagPreparationReader

        with self.workflows.transaction(write=False) as connection:
            if not node_credential_is_current(connection, owner=command['owner_id'],
                                              node=command['target_node'], fingerprint=credential_fingerprint):
                raise ArtifactReceiveError('receive_credential_revoked')
            if command['status'] not in {'leased', 'accepted', 'running'} or command.get('lease_owner') != worker:
                raise ArtifactReceiveError('receive_lease_unavailable')
            lease_until, expires_at = command.get('lease_until'), command.get('expires_at')
            if (type(lease_until) not in (int, float) or lease_until <= now
                    or type(expires_at) not in (int, float) or expires_at <= now):
                raise ArtifactReceiveError('receive_lease_unavailable')
            version = self.workflows._schema_version(connection, command['owner_id'], arguments['workflow_id'])
            if version != 2:
                self.workflows._require_v1(connection, command['owner_id'], arguments['workflow_id'])
                return ()
            facts = WorkflowDagPreparationReader(self.workflows).read_metadata(
                command['owner_id'], arguments['workflow_id'], step_key=arguments['step_key'],
                generation=arguments['generation'], connection=connection)
            # Validate deterministic command/workflow linkage without reading
            # envelope bytes; the writer repeats this with materials.
            self._dag_command(connection, command, now=now, live=False, metadata_only=True)
            from .workflow_dag_execution_reader import WorkflowDagExecutionReader

            current = WorkflowDagExecutionReader(self.workflows).read(
                command['owner_id'], arguments['workflow_id'], connection=connection)
            consumer = next((item for item in current.steps if item.step_key == arguments['step_key']), None)
            if (current.admission_mode != 'open' or current.workflow.cancel_requested
                    or current.workflow.pause_requested or consumer is None
                    or consumer.generation != arguments['generation'] or consumer.state != 'waiting_node'
                    or consumer.target_key != command['target_node']
                    or consumer.resolved_digest != arguments['input_digest']
                    or consumer.wait_deadline is None or consumer.wait_deadline <= now):
                raise ArtifactReceiveError('receive_scope_unavailable')
        try:
            with code_publication_snapshot(artifacts):
                return prepare_prepared_code_publications(facts, artifacts, barrier_held=True)
        except (ArtifactReceiveError, WorkflowPersistenceError):
            raise
        except Exception as exc:
            raise ArtifactReceiveError('dag_code_publication_unavailable') from exc

    @contextmanager
    def download_slot(self, owner: str, node: str) -> Iterator[None]:
        try:
            with capacity_directory(self.workflows.db_path) as descriptor, ExitStack() as slots:
                with self.workflows.transaction(write=True) as connection:
                    check_capacity(connection, descriptor, owner=owner, node=node, limits=self.limits)
                    slots.enter_context(artifact_io_slot(descriptor, "artifact-download-global", 4))
                    slots.enter_context(artifact_io_slot(descriptor, node_download_key(owner, node), 2))
                yield
        except (ArtifactCapacityError, ArtifactSlotError) as exc:
            raise ArtifactReceiveError(exc.code) from exc

    def prepare(self, claim: CoordinatorClaim, *, expected_revision: int, resolved: ResolvedContract,
                generation: int, target: RegisteredNodeInputs, now: float,
                connection: sqlite3.Connection | None = None) -> bool:
        with self.workflows._connection(connection) as connection:  # noqa: PLR1704 -- Preserve original v1 transaction body.
            workflow = self.workflows._fenced(connection, claim, now, expected_revision)
            self.workflows._creation_open(connection, workflow)
            node = connection.execute("SELECT n.enabled,ws.enabled FROM nodes n JOIN workspaces ws ON ws.owner_id=n.owner_id WHERE n.owner_id=? AND n.node_id=? AND ws.workspace_id=? LIMIT 1",
                (claim.owner_id, target.node_id, claim.workspace_id)).fetchone()
            if node is None or tuple(node) != (1, 1):
                raise ArtifactReceiveError("receive_node_unavailable")
            step = connection.execute("SELECT resolved_snapshot,resolved_digest,target_key,wait_deadline,state FROM workflow_steps WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=? AND is_current=1 LIMIT 1",
                (claim.owner_id, claim.workflow_id, resolved.step_key, generation)).fetchone()
            if step is None or step["state"] not in {"pending", "waiting_node", "ready", "waiting_approval", "paused"}:
                raise ArtifactReceiveError("receive_scope_unavailable")
            was_unresolved = step["resolved_snapshot"] is None
            if was_unresolved:
                self.workflows.freeze_inputs(claim, step_key=resolved.step_key, generation=generation, resolved=resolved,
                    expected_revision=expected_revision, now=now, connection=connection, input_target=target.node_id, inputs_pending=True)
            elif (bytes(step["resolved_snapshot"]), step["resolved_digest"], step["target_key"]) != (resolved.snapshot, resolved.digest, target.node_id):
                raise ArtifactReceiveError("receive_conflict")
            expiry = min(now + 1800, step["wait_deadline"] or now + resolved.contract.budget.max_wait_seconds)
            if expiry <= now:
                raise ArtifactReceiveError("receive_expired")
            aliases = {key: (alias, suffix) for key, alias, suffix in target.aliases}
            for ref_key, artifact in artifact_inputs(resolved):
                if ref_key not in aliases:
                    raise WorkflowPersistenceError("input_alias_unregistered")
                alias, suffix = aliases[ref_key]
                grant = receive_grant_id(claim.owner_id, claim.workflow_id, resolved.step_key, generation, target.node_id, ref_key)
                command = PlatformCommand.create(command_id="receive-" + grant, grant_id=grant,
                    owner_id=claim.owner_id, target_node=target.node_id, action=RECEIVE_ACTION,
                    resource_id=claim.workspace_id, retry_class="idempotent_with_key", expires_at=expiry,
                    arguments={"workflow_id": claim.workflow_id, "step_key": resolved.step_key, "generation": generation,
                        "ref_key": ref_key, "input_digest": resolved.digest, "artifact_id": artifact.artifact_id,
                        "sha256": artifact.sha256, "size": artifact.size, "input_alias": alias, "suffix": suffix}).signed(self.signing_key)
                self.commands.enqueue(command, idempotency_key=command.command_id, require_signature=True, connection=connection)
            ready = node_input_receipts_ready(connection, owner=claim.owner_id, workflow=claim.workflow_id,
                generation=generation, resolved=resolved, target=target.node_id, public_key=self.public_key)
            if not ready or was_unresolved:
                return False
            if step["state"] != "ready":
                connection.execute("UPDATE workflow_steps SET state='ready',reason_code=NULL,updated_at=? WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?",
                    (now, claim.owner_id, claim.workflow_id, resolved.step_key, generation))
                connection.execute("UPDATE workflow_runs SET revision=revision+1,execution_state='running',reason_code=NULL,updated_at=? WHERE owner_id=? AND workflow_id=?", (now, claim.owner_id, claim.workflow_id))
                self.workflows._event(connection, claim.owner_id, claim.workflow_id, "step.inputs_received", {"step_key": resolved.step_key, "generation": generation, "target_key": target.node_id}, now)
                return False
            return True

    def prepare_dag(self, claim: CoordinatorClaim, *, expected_revision: int,
                    candidate: DagPreparationCandidate, target: RegisteredNodeInputs, now: float,
                    connection: sqlite3.Connection | None = None,
                    code_materials: tuple[DagPreparedCodeMaterial, ...] = ()) -> DagPreparationResult:
        return self._prepare_dag_bound(claim, expected_revision=expected_revision, candidate=candidate,
                                       target=target, now=now, connection=connection,
                                       code_materials=code_materials)

    def _prepare_dag_bound(self, claim, *, expected_revision, candidate, target, now, connection,
                           code_materials: tuple[DagPreparedCodeMaterial, ...] = ()):
        from hub.domain.workflow_dag_preparation import (
            _shape,
            validate_preparation_candidate,
        )

        from .workflow_dag_execution_reader import WorkflowDagExecutionReader

        _shape(candidate, DagPreparationCandidate)
        if code_materials and code_materials != candidate.code_materials:
            raise ArtifactReceiveError('dag_code_publication_invalid')
        code_materials = candidate.code_materials
        if (type(target) is not RegisteredNodeInputs
                or any(not hasattr(target, key) for key in ('owner_id', 'workspace_id', 'node_id', 'aliases'))
                or any(type(getattr(target, key)) is not str or not 1 <= len(getattr(target, key)) <= 256
                       for key in ('owner_id', 'workspace_id', 'node_id'))
                or type(target.aliases) is not tuple or not 1 <= len(target.aliases) <= 64
                or any(type(item) is not tuple or len(item) != 3
                       or any(type(value) is not str or len(value) > 256 for value in item)
                       for item in target.aliases)):
            raise ArtifactReceiveError('invalid_input_registration')
        RegisteredNodeInputs(target.owner_id, target.workspace_id, target.node_id, target.aliases)
        if (not _time_valid(now) or type(claim) is not CoordinatorClaim
                or (target.owner_id, target.workspace_id, target.node_id) !=
                (claim.owner_id, claim.workspace_id, candidate.input_target)):
            raise ArtifactReceiveError('receive_scope_unavailable')
        aliases = {key: (alias, suffix) for key, alias, suffix in target.aliases}
        resolved = candidate.resolution.resolved
        inputs = artifact_inputs(resolved)
        if any(key not in aliases for key, _artifact in inputs):
            raise WorkflowPersistenceError('input_alias_unregistered')
        if self.workflows.dag_preparation_enabled is not True:
            raise WorkflowPersistenceError('dag_preparation_disabled')
        with self.workflows._connection(connection) as conn:
            self.workflows._fenced(conn, claim, now, expected_revision, workflow_schema_version=2)
            current = WorkflowDagExecutionReader(self.workflows).read(claim.owner_id, claim.workflow_id, connection=conn)
            if current.root_budget is not None:
                from .workflow_fixed_test_history_reader import verify_sequential_history_in_writer
                verify_sequential_history_in_writer(conn, repository=self.workflows,
                    owner_id=claim.owner_id, workspace_id=claim.workspace_id, workflow_id=claim.workflow_id,
                    expected_revision=expected_revision,
                    selected=(candidate.consumer.step_key, candidate.consumer.generation))
            validate_preparation_candidate(candidate, current, allow_root_budget=current.root_budget is not None)
            if (not _node_enabled(conn, claim.owner_id, claim.workspace_id, target.node_id)
                    or not _current_node_credential_exists(conn, claim.owner_id, target.node_id)):
                raise ArtifactReceiveError('receive_node_unavailable')
            row = next(item for item in current.steps if item.step_key == candidate.consumer.step_key)
            first = row.resolved_snapshot is None
            if first:
                _command_set(conn, owner=claim.owner_id, workflow=claim.workflow_id,
                    generation=candidate.consumer.generation, resolved=resolved, target=target.node_id,
                    public_key=self.public_key, required=False)
            else:
                _dag_prepared(conn, self.workflows, owner=claim.owner_id, workflow=claim.workflow_id,
                    step_key=resolved.step_key, generation=candidate.consumer.generation, now=now,
                    code_materials=code_materials)
                _command_set(conn, owner=claim.owner_id, workflow=claim.workflow_id,
                    generation=candidate.consumer.generation, resolved=resolved, target=target.node_id,
                    public_key=self.public_key, aliases=aliases)
                return DagPreparationResult(candidate.consumer, current.scope.workflow_revision,
                                            resolved.digest, row.state, False)
            run = self.workflows.freeze_inputs(claim, step_key=resolved.step_key,
                generation=candidate.consumer.generation, resolved=resolved, expected_revision=expected_revision,
                now=now, connection=conn, input_target=target.node_id, inputs_pending=bool(inputs),
                dag_candidate=candidate, code_materials=code_materials)
            step = conn.execute('SELECT wait_deadline,state FROM workflow_steps WHERE owner_id=? AND workflow_id=? '
                'AND step_key=? AND generation=?', (claim.owner_id, claim.workflow_id,
                 resolved.step_key, candidate.consumer.generation)).fetchone()
            if step is None or not _time_valid(step['wait_deadline']) or step['wait_deadline'] <= now:
                raise ArtifactReceiveError('receive_expired')
            if inputs and (type(self.signing_key) is not bytes or type(self.public_key) is not bytes):
                raise ArtifactReceiveError('receive_grant_corrupt')
            expiry = min(now + 1800, step['wait_deadline'])
            for ref_key, artifact in inputs:
                alias, suffix = aliases[ref_key]
                grant = receive_grant_id(claim.owner_id, claim.workflow_id, resolved.step_key,
                                         candidate.consumer.generation, target.node_id, ref_key)
                command = PlatformCommand.create(command_id='receive-' + grant, grant_id=grant,
                    owner_id=claim.owner_id, target_node=target.node_id, action=RECEIVE_ACTION,
                    resource_id=claim.workspace_id, retry_class='idempotent_with_key', expires_at=expiry,
                    arguments={'workflow_id': claim.workflow_id, 'step_key': resolved.step_key,
                        'generation': candidate.consumer.generation, 'ref_key': ref_key, 'input_digest': resolved.digest,
                        'artifact_id': artifact.artifact_id, 'sha256': artifact.sha256, 'size': artifact.size,
                        'input_alias': alias, 'suffix': suffix}).signed(self.signing_key)
                self.commands.enqueue(command, idempotency_key=command.command_id,
                                      require_signature=True, connection=conn)
            _command_set(conn, owner=claim.owner_id, workflow=claim.workflow_id,
                generation=candidate.consumer.generation, resolved=resolved, target=target.node_id,
                public_key=self.public_key, aliases=aliases)
            return DagPreparationResult(candidate.consumer, run.revision, resolved.digest, step['state'], True)

    def _authorize(self, connection: sqlite3.Connection, command: dict[str, Any], *, worker: str | None, now: float,
                   code_materials: tuple[DagPreparedCodeMaterial, ...] = ()) -> ReceiveRequest:
        request = ReceiveRequest.parse(command, node_id=command["target_node"], public_key=self.public_key, now=now, max_bytes=256 * 1024 * 1024)
        if (command["status"] not in {"leased", "accepted", "running"} or command["lease_owner"] != worker
                or command["lease_until"] is None or command["lease_until"] <= now):
            raise ArtifactReceiveError("receive_lease_unavailable")
        arguments = command["arguments"]
        version = self.workflows._schema_version(connection, command['owner_id'], arguments['workflow_id'])
        if version == 2:
            return self._authorize_dag(connection, command, request=request, now=now,
                                       code_materials=code_materials)
        self.workflows._require_v1(connection, command['owner_id'], arguments['workflow_id'])
        row = connection.execute("SELECT s.resolved_snapshot,s.resolved_digest,s.target_key,s.state,s.wait_deadline,w.cancel_requested,m.admission_mode "
            "FROM workflow_steps s JOIN workflow_runs w USING(owner_id,workspace_id,workflow_id) "
            "JOIN workflow_schema_meta m ON m.singleton=1 "
            "JOIN workspaces ws ON ws.owner_id=s.owner_id AND ws.workspace_id=s.workspace_id AND ws.enabled=1 "
            "JOIN nodes n ON n.owner_id=s.owner_id AND n.node_id=s.target_key AND n.enabled=1 "
            "WHERE s.owner_id=? AND s.workspace_id=? AND s.workflow_id=? AND s.step_key=? AND s.generation=? AND s.is_current=1 LIMIT 1",
            (command["owner_id"], command["resource_id"], arguments["workflow_id"], arguments["step_key"], arguments["generation"])).fetchone()
        if (row is None or row["cancel_requested"] or row["admission_mode"] == "frozen" or row["state"] != "waiting_node"
                or row["target_key"] != command["target_node"] or row["resolved_digest"] != arguments["input_digest"]
                or row["wait_deadline"] is None or row["wait_deadline"] <= now):
            raise ArtifactReceiveError("receive_scope_unavailable")
        resolved = parse_resolved(bytes(row["resolved_snapshot"]))
        reference = dict(artifact_inputs(resolved)).get(arguments["ref_key"])
        if resolved.digest != arguments["input_digest"] or reference is None or (reference.artifact_id, reference.sha256, reference.size) != (request.artifact_id, request.sha256, request.size):
            raise ArtifactReceiveError("receive_scope_unavailable")
        expected = receive_grant_id(command["owner_id"], arguments["workflow_id"], arguments["step_key"], arguments["generation"], command["target_node"], arguments["ref_key"])
        if request.grant_id != expected:
            raise ArtifactReceiveError("receive_scope_unavailable")
        return request

    def _dag_command(self, connection, command, *, now=None, live=True,
                     code_materials: tuple[DagPreparedCodeMaterial, ...] = (), metadata_only: bool = False):
        from fleet_core.workflow.dag_resolver import _typed_equal

        arguments = command['arguments']
        facts = _dag_prepared(connection, self.workflows, owner=command['owner_id'],
            workflow=arguments['workflow_id'], step_key=arguments['step_key'],
            generation=arguments['generation'], now=now, live=live,
            code_materials=code_materials, metadata_only=metadata_only)
        row = facts.consumer.step
        resolved = parse_resolved(row.resolved_snapshot)
        if (row.target_key != command['target_node'] or row.resolved_digest != arguments['input_digest']
                or resolved.workspace_id != command['resource_id']):
            raise ArtifactReceiveError('receive_scope_unavailable')
        commands = _command_set(connection, owner=command['owner_id'], workflow=arguments['workflow_id'],
            generation=arguments['generation'], resolved=resolved, target=command['target_node'],
            public_key=self.public_key)
        stored = next((item for item in commands if item['command_id'] == command['command_id']), None)
        if stored is None or any(not _typed_equal(stored[key], command.get(key))
                                 for key in _COMMAND_COLUMNS.split(',')):
            raise ArtifactReceiveError('receive_grant_corrupt')
        return facts

    def _authorize_dag(self, connection, command, *, request, now,
                       code_materials: tuple[DagPreparedCodeMaterial, ...] = ()):
        facts = self._dag_command(connection, command, now=now, code_materials=code_materials)
        if (facts.consumer.step.state != 'waiting_node'
                or not _node_enabled(connection, command['owner_id'], command['resource_id'], command['target_node'])):
            raise ArtifactReceiveError('receive_scope_unavailable')
        return request

    def authorize_with_materials(self, grant_id: str, *, command_id: str, owner: str, node: str, worker: str,
                                 credential_fingerprint: str, now: float,
                                 code_materials: tuple[DagPreparedCodeMaterial, ...] | None = None) -> tuple[ReceiveRequest, str, tuple[DagPreparedCodeMaterial, ...]]:
        if command_id != "receive-" + grant_id:
            raise ArtifactReceiveError("receive_not_found")
        with self.workflows.transaction(write=False) as connection:
            row = connection.execute(f"SELECT {_COMMAND_COLUMNS} FROM platform_commands WHERE command_id=? AND owner_id=? AND target_node=? LIMIT 1", (command_id, owner, node)).fetchone()
            if row is None or row["grant_id"] != grant_id or row["action"] != RECEIVE_ACTION:
                raise ArtifactReceiveError("receive_not_found")
            if not node_credential_is_current(connection, owner=owner, node=node, fingerprint=credential_fingerprint):
                raise ArtifactReceiveError("receive_credential_revoked")
            command = self.commands._decode(row)
        # Fetch code envelopes after the short command/history read has closed,
        # then re-read every live authority on the original read seam.  Content
        # streaming repeats this check between chunks without writer I/O.
        supplied_materials = code_materials
        if supplied_materials is None and self.commands.artifact_receive_preflight is not None:
            supplied_materials = self.commands.artifact_receive_preflight(
                command=command, status=command['status'], result=command.get('result') or {},
                worker=worker, now=now, credential_fingerprint=credential_fingerprint)
        if supplied_materials is None:
            supplied_materials = ()
        with self.workflows.transaction(write=False) as connection:
            row = connection.execute(f"SELECT {_COMMAND_COLUMNS} FROM platform_commands WHERE command_id=? AND owner_id=? AND target_node=? LIMIT 1",
                                     (command_id, owner, node)).fetchone()
            if row is None or row['grant_id'] != grant_id or row['action'] != RECEIVE_ACTION:
                raise ArtifactReceiveError('receive_not_found')
            if not node_credential_is_current(connection, owner=owner, node=node, fingerprint=credential_fingerprint):
                raise ArtifactReceiveError('receive_credential_revoked')
            command = self.commands._decode(row)
            return (self._authorize(connection, command, worker=worker, now=now,
                                    code_materials=supplied_materials), command['resource_id'], supplied_materials)

    def authorize(self, grant_id: str, *, command_id: str, owner: str, node: str, worker: str,
                  credential_fingerprint: str, now: float,
                  code_materials: tuple[DagPreparedCodeMaterial, ...] | None = None) -> tuple[ReceiveRequest, str]:
        request, workspace, _materials = self.authorize_with_materials(
            grant_id, command_id=command_id, owner=owner, node=node, worker=worker,
            credential_fingerprint=credential_fingerprint, now=now, code_materials=code_materials)
        return request, workspace

    def receipt_guard(self, connection: sqlite3.Connection, command: dict[str, Any], status: str,
                      result: dict[str, Any], worker: str | None, now: float,
                      credential_fingerprint: str | None,
                      *, code_materials: tuple[DagPreparedCodeMaterial, ...] = ()) -> None:
        version = self.workflows._schema_version(connection, command['owner_id'], command['arguments']['workflow_id'])
        if version != 2:
            self.workflows._require_v1(connection, command['owner_id'], command['arguments']['workflow_id'])
        if not node_credential_is_current(connection, owner=command["owner_id"], node=command["target_node"],
                                          fingerprint=credential_fingerprint):
            raise ArtifactReceiveError("receive_credential_revoked")
        if command["status"] in {"succeeded", "failed", "unknown", "expired"}:
            from fleet_core.workflow.dag_resolver import _typed_equal

            if version == 2:
                self._dag_command(connection, command, live=False, code_materials=code_materials,
                                  metadata_only=True)
            matches = (_typed_equal(result, command['result']) if version == 2 else result == command['result'])
            if status != command['status'] or not matches:
                raise ArtifactReceiveError("invalid_receive_receipt")
            return
        request = self._authorize(connection, command, worker=worker, now=now,
                                  code_materials=code_materials)
        if status == "succeeded":
            validate_receipt(request, result)
