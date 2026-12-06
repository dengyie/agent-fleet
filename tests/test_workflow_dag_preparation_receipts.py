"""Schema-2 receives retain original signed commands and real Node receipts."""
import inspect
import json
from contextlib import contextmanager
from dataclasses import dataclass, fields, replace
from functools import partial

import pytest

from fleet_core.control import generate_ed25519_keypair
from fleet_core.workflow.contract_types import (
    ArtifactReference,
    AuthorizedInputs,
    CatalogRef,
    InputBinding,
)
from hub.application.artifact_input_service import ArtifactInputService
from hub.domain.artifact_receive import (
    ArtifactReceiveError,
    ReceiveRequest,
    RegisteredNodeInputs,
)
from hub.domain.workflow_dag_preparation import (
    DagGenerationRef,
    DagPreparationCandidate,
    DagPreparationResult,
    DagPreparationScope,
    DagPreparedCodeMaterial,
    build_preparation_candidate,
)
from hub.domain.workflow_errors import WorkflowPersistenceError, WorkflowValidationError
from hub.domain.workflow_records import CoordinatorClaim
from hub.infrastructure.artifact_input_repository import (
    ArtifactInputRepository,
    node_input_receipts_ready,
)
from hub.infrastructure.artifact_transfer_repository import ArtifactTransferRepository
from hub.infrastructure.command_repository import (
    CommandRepository,
    CommandRepositoryError,
)
from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.workflow_dag_execution_adapter import resolve_execution_contract
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_inputs import WorkflowArtifactInputAuthorizer
from hub.infrastructure.workflow_repository import WorkflowRepository
from hub.platform.artifacts import ArtifactStore
from tests.test_workflow_coordinator import Clock
from tests.test_workflow_dag import definition, parse, step
from tests.test_workflow_dag_routing import routed
from tests.test_workflow_repository import OWNER, WORKSPACE
from tools.platform.artifact_transfer import ArtifactReceiver, InputDirectory


def test_repository_exposes_exact_dag_prepare_seam():
    signature = inspect.signature(ArtifactInputRepository.prepare_dag)
    assert tuple(signature.parameters) == (
        'self', 'claim', 'expected_revision', 'candidate', 'target', 'now', 'connection', 'code_materials')


def test_service_exposes_exact_dag_prepare_seam():
    signature = inspect.signature(ArtifactInputService.prepare_dag)
    assert tuple(signature.parameters) == ('self', 'claim', 'expected_revision', 'candidate')


def test_preparation_result_is_frozen_and_has_no_admission_names():
    assert tuple(field.name for field in fields(DagPreparationResult)) == (
        'consumer', 'workflow_revision', 'resolved_digest', 'state', 'changed')
    assert not any(name in DagPreparationResult.__annotations__ for name in ('permit', 'authorized', 'admitted', 'executable'))


def test_schema2_receipt_readiness_requires_explicit_live_now():
    assert 'now' in inspect.signature(node_input_receipts_ready).parameters


def test_record_receipt_exposes_external_artifact_preflight_before_writer(dag_inputs):
    calls = []
    materials = (DagPreparedCodeMaterial(
        DagPreparationScope(OWNER, WORKSPACE, 'workflow-a', 'a' * 64, 1),
        DagGenerationRef(OWNER, WORKSPACE, 'workflow-a', 'producer', 1),
        'source',
        ArtifactReference('publication', 'b' * 64, 0),
        b'',
        ArtifactReference('bundle', 'c' * 64, 0),
    ),)

    def preflight(**kwargs):
        assert 'connection' not in kwargs
        calls.append(kwargs['command']['command_id'])
        return materials

    def guard(connection, command, status, result, worker, now, credential_fingerprint, *, code_materials=()):
        assert code_materials is materials

    dag_inputs.commands.artifact_receive_preflight = preflight
    dag_inputs.commands.artifact_receive_guard = guard
    dag_inputs.prepare()
    command = dag_inputs.lease()
    result = ReceiveRequest.parse(command, node_id='node-a', public_key=dag_inputs.public_key,
                                  now=dag_inputs.clock(), max_bytes=256 * 1024 * 1024).receipt()
    dag_inputs.commands.record_receipt(command['command_id'], 'succeeded', result=result,
        owner_id=OWNER, node_id='node-a', worker_id='input-worker',
        credential_fingerprint=dag_inputs.fingerprint)
    assert calls == [command['command_id']]


def test_record_receipt_rejects_non_material_preflight_values(dag_inputs):
    dag_inputs.commands.artifact_receive_preflight = lambda **_kwargs: (object(),)
    dag_inputs.prepare()
    command = dag_inputs.lease()
    request = ReceiveRequest.parse(command, node_id='node-a', public_key=dag_inputs.public_key,
                                   now=dag_inputs.clock(), max_bytes=256 * 1024 * 1024)
    with pytest.raises(CommandRepositoryError, match='artifact_receive_preflight_invalid'):
        dag_inputs.commands.record_receipt(command['command_id'], 'succeeded', result=request.receipt(),
            owner_id=OWNER, node_id='node-a', worker_id='input-worker',
            credential_fingerprint=dag_inputs.fingerprint)


def test_preflight_errors_keep_original_command_error_boundary(dag_inputs):
    def unavailable(**_kwargs):
        raise ArtifactReceiveError('dag_code_publication_unavailable')

    dag_inputs.prepare()
    command = dag_inputs.lease()
    before = dag_inputs.inventory()
    dag_inputs.commands.artifact_receive_preflight = unavailable
    with pytest.raises(CommandRepositoryError, match='dag_code_publication_unavailable'):
        dag_inputs.receipt(command)
    assert dag_inputs.inventory() == before


def test_terminal_settlement_during_preflight_uses_original_replay(dag_inputs):
    dag_inputs.prepare()
    command = dag_inputs.lease()
    request = ReceiveRequest.parse(command, node_id='node-a', public_key=dag_inputs.public_key,
                                   now=dag_inputs.clock(), max_bytes=256 * 1024 * 1024)
    receipt = request.receipt()

    def settle_then_unavailable(**_kwargs):
        with dag_inputs.workflows.transaction() as connection:
            connection.execute("UPDATE platform_commands SET status='succeeded',result=?,lease_owner=NULL,lease_until=NULL "
                'WHERE command_id=?', (json.dumps(receipt), command['command_id']))
        raise ArtifactReceiveError('dag_code_publication_unavailable')

    dag_inputs.commands.artifact_receive_preflight = settle_then_unavailable
    replay = dag_inputs.receipt(command, result=receipt)
    assert replay['status'] == 'succeeded' and replay['result'] == receipt


def test_legacy_guard_without_preflight_retains_positional_signature(dag_inputs):
    dag_inputs.prepare()
    command = dag_inputs.lease()
    original = dag_inputs.repository.receipt_guard
    calls = []

    def legacy(connection, command, status, result, worker, now, credential_fingerprint):
        calls.append(command['command_id'])
        return original(connection, command, status, result, worker, now, credential_fingerprint)

    dag_inputs.commands.artifact_receive_preflight = None
    dag_inputs.commands.artifact_receive_guard = legacy
    assert dag_inputs.receipt(command)['status'] == 'succeeded'
    assert calls == [command['command_id']]


def test_terminal_artifact_receipt_replay_skips_external_preflight(dag_inputs):
    calls = []

    def preflight(**kwargs):
        calls.append(kwargs)
        return ()

    dag_inputs.commands.artifact_receive_preflight = preflight
    dag_inputs.prepare()
    command = dag_inputs.lease()
    dag_inputs.receipt(command)
    assert len(calls) == 1
    dag_inputs.commands.artifact_receive_preflight = lambda **_kwargs: pytest.fail('terminal preflight reopened')
    replay = dag_inputs.commands.record_receipt(command['command_id'], 'succeeded',
        result=ReceiveRequest.parse(command, node_id='node-a', public_key=dag_inputs.public_key,
                                    now=dag_inputs.clock(), max_bytes=256 * 1024 * 1024).receipt(),
        owner_id=OWNER, node_id='node-a', worker_id='input-worker',
        credential_fingerprint=dag_inputs.fingerprint)
    assert replay['status'] == 'succeeded'


def test_content_stream_reuses_one_code_preflight_for_chunk_authorization(dag_inputs):
    calls = []
    callback = partial(dag_inputs.repository.artifact_receive_preflight, dag_inputs.artifacts)

    def counted(**kwargs):
        calls.append(kwargs['command']['command_id'])
        return callback(**kwargs)

    dag_inputs.commands.artifact_receive_preflight = counted
    dag_inputs.prepare()
    command = dag_inputs.lease()
    with dag_inputs.content(command) as (_request, chunks):
        assert b''.join(chunks)
    assert calls == [command['command_id']]


@dataclass
class DagInputs:
    workflows: WorkflowRepository
    artifacts: ArtifactStore
    commands: CommandRepository
    repository: ArtifactInputRepository
    service: ArtifactInputService
    candidate: DagPreparationCandidate
    claim: CoordinatorClaim
    clock: Clock
    fingerprint: str
    public_key: bytes

    def lease(self):
        return self.commands.claim_for_node('node-a', 'input-worker', owner_id=OWNER, lease_s=60)[0]

    def headers(self, command):
        return {'command_id': command['command_id'], 'owner': OWNER, 'node': 'node-a', 'worker': 'input-worker',
                'credential_fingerprint': self.fingerprint}

    def content(self, command):
        return self.service.content(command['grant_id'], **self.headers(command))

    def receipt(self, command, *, status='succeeded', result=None):
        if result is None:
            request = ReceiveRequest.parse(command, node_id='node-a', public_key=self.public_key,
                                           now=self.clock(), max_bytes=256 * 1024 * 1024)
            result = request.receipt()
        return self.commands.record_receipt(command['command_id'], status, result=result,
            owner_id=OWNER, node_id='node-a', worker_id='input-worker', credential_fingerprint=self.fingerprint)

    def ready(self, *, now='clock', tuple_rows=False):
        resolved = self.candidate.resolution.resolved
        with self.workflows.transaction(write=False) as connection:
            if tuple_rows:
                connection.row_factory = None
            arguments = {} if now == 'omit' else {'now': self.clock() if now == 'clock' else now}
            return node_input_receipts_ready(connection, owner=OWNER, workflow=self.claim.workflow_id,
                generation=1, resolved=resolved, target='node-a', public_key=self.public_key, **arguments)

    def inventory(self):
        from tests.test_workflow_dag_migration import inventory
        return inventory(self.workflows.db_path)

    def prepare(self):
        return self.service.prepare_dag(self.claim, expected_revision=self.candidate.workflow_revision,
                                        candidate=self.candidate)

    def prepare_current_claim(self):
        run = self.workflows.get(OWNER, self.claim.workflow_id)
        self.candidate = replace(self.candidate, workflow_revision=run.revision)
        return self.prepare()

    def command_row(self):
        with self.workflows.transaction(write=False) as connection:
            return dict(connection.execute("SELECT * FROM platform_commands WHERE action='artifact.receive'").fetchone())

    def count(self, table):
        assert table in {'platform_commands', 'platform_command_outbox'}
        with self.workflows.transaction(write=False) as connection:
            return connection.execute(f'SELECT count(*) FROM {table}').fetchone()[0]


def make_dag_inputs(tmp_path, *, inputs=True, second=False, ancestors=False, max_wait=60):
    original, artifact_root, manifest = routed(tmp_path)
    artifacts = ArtifactStore(artifact_root)
    # The real platform composition initializes the original command plane
    # before schema-20 migration installs its command-association index.
    CommandRepository(original.db_path).init()
    original.migrate_workflow_isolation(enabled=True, artifact_root=artifact_root,
                                         backup_root=tmp_path / 'before-isolation')
    original.migrate_workflow_preparation(enabled=True, artifact_root=artifact_root,
                                           backup_root=tmp_path / 'before-preparation')
    workflows = WorkflowRepository(original.db_path, dag_creation_enabled=True,
        dag_preparation_enabled=True,
        dag_input_authorizer=WorkflowArtifactInputAuthorizer(original, artifacts))
    data = step('root', ('producer-a', 'producer-b') if ancestors else ())
    data['contract']['budget']['max_wait_seconds'] = max_wait
    if inputs:
        data['contract']['input_refs'] = [{'ref_key': 'source', 'kind': 'artifact',
            **{key: manifest[key] for key in ('artifact_id', 'sha256', 'size')}}]
        if second:
            data['contract']['input_refs'].append(data['contract']['input_refs'][0] | {'ref_key': 'second'})
    graph = parse(definition([step('producer-a'), step('producer-b'), data] if ancestors else [data]))
    run = workflows.create_dag(OWNER, WORKSPACE, 'dag-receive', client_token='dag-receive', definition=graph, now=102)
    clock = Clock(103)
    with workflows.transaction() as connection:
        connection.execute('UPDATE workflow_runs SET lease_owner=?,coordinator_epoch=1,lease_expires_at=10000 '
                           'WHERE owner_id=? AND workflow_id=?', ('dag-input-coordinator', OWNER, run.workflow_id))
        if ancestors:
            for producer in graph.steps:
                if producer.step_key == 'root':
                    continue
                connection.execute("UPDATE workflow_steps SET state='succeeded',subject_digest=? WHERE workflow_id=? AND step_key=?",
                                   ('a' * 64, run.workflow_id, producer.step_key))
                for spec in producer.contract.output_specs:
                    connection.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
                        (OWNER, WORKSPACE, run.workflow_id, producer.step_key, 1, 'output:' + spec.output_key,
                         manifest['artifact_id'], manifest['sha256'], manifest['size']))
                for index, validator in enumerate(producer.contract.validator_refs):
                    connection.execute('INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (OWNER, WORKSPACE, run.workflow_id, producer.step_key, 1, f'proof-{producer.step_key}-{index}',
                         f'{validator.id}@{validator.revision}', 'a' * 64, 'fixture', 'passed',
                         manifest['artifact_id'], manifest['sha256'], manifest['size'], 'd' * 64, 1, 102))
    claim = CoordinatorClaim(OWNER, WORKSPACE, run.workflow_id, 'dag-input-coordinator', 1, 10000)
    platform = PlatformRepository(workflows.db_path)
    platform.upsert_node(OWNER, {'node_id': 'node-a', 'label': 'DAG input target'})
    secret = 'j' * 40
    platform.provision_node_credential(OWNER, 'node-a', secret=secret)
    fingerprint = platform.authenticate_node_credential('node-a', secret)['credential_fingerprint']
    private, public = generate_ed25519_keypair()
    commands = CommandRepository(workflows.db_path, clock=clock)
    commands.init()
    ArtifactTransferRepository(workflows.db_path, command_public_key=public, clock=clock).init()
    repository = ArtifactInputRepository(workflows, commands, signing_key=private, public_key=public)
    commands.artifact_receive_guard = repository.receipt_guard
    aliases = (('source', 'source', '.tar'), ('second', 'second', '.tar')) if second else (('source', 'source', '.tar'),)
    target = RegisteredNodeInputs(OWNER, WORKSPACE, 'node-a', aliases)
    service = ArtifactInputService(repository, artifacts, targets=(target,), clock=clock)
    current = WorkflowDagExecutionReader(workflows).read(OWNER, run.workflow_id)
    contract = next(item.contract for item in graph.steps if item.step_key == 'root')
    bindings = tuple(InputBinding(named.ref_key, OWNER, WORKSPACE, named.reference) for named in contract.input_refs)
    resolution = resolve_execution_contract(current, AuthorizedInputs(OWNER, WORKSPACE, 'root', CatalogRef('executor', 1), bindings))
    candidate = build_preparation_candidate(current, step_key='root', resolution=resolution, input_target='node-a')
    return DagInputs(workflows, artifacts, commands, repository, service, candidate, claim, clock, fingerprint, public)


@pytest.fixture
def dag_inputs(tmp_path):
    return make_dag_inputs(tmp_path)


def test_preparation_replay_preserves_original_grant_envelope(dag_inputs, monkeypatch):
    first = dag_inputs.prepare()
    saved = dag_inputs.command_row()
    monkeypatch.setattr('fleet_core.platform_command.sign_command', lambda *_a, **_k: pytest.fail('replay re-signed'))
    monkeypatch.setattr(dag_inputs.commands, 'enqueue', lambda *_a, **_k: pytest.fail('replay re-enqueued'))
    dag_inputs.clock.now += 5
    second = dag_inputs.prepare_current_claim()
    again = dag_inputs.command_row()
    assert first.resolved_digest == second.resolved_digest
    for key in ('command_id', 'grant_id', 'arguments', 'args_hash', 'expires_at', 'signature'):
        assert again[key] == saved[key]
    assert dag_inputs.count('platform_command_outbox') == 1
    assert first.state == second.state == 'waiting_node'
    assert first.changed is True and second.changed is False


def test_real_receive_receipt_requires_explicit_ready_transition(dag_inputs):
    dag_inputs.prepare()
    command = dag_inputs.lease()
    with dag_inputs.content(command) as (request, stream):
        content = b''.join(stream)
    assert len(content) == request.size
    assert dag_inputs.ready() is False
    dag_inputs.receipt(command)
    assert dag_inputs.ready() is True
    assert dag_inputs.ready(tuple_rows=True) is True
    assert dag_inputs.prepare_current_claim().state == 'waiting_node'
    revision = dag_inputs.workflows.get(OWNER, dag_inputs.claim.workflow_id).revision
    result = dag_inputs.workflows.mark_dag_inputs_ready(dag_inputs.claim, step_key='root', generation=1,
        expected_revision=revision, now=dag_inputs.clock())
    assert result.changed is True and result.state == 'ready'
    with pytest.raises(ArtifactReceiveError), dag_inputs.content(command):
        pytest.fail('ready generation must not reopen bytes')


@pytest.mark.parametrize('now', ['omit', None, True, -1, float('inf'), float('nan'), 10**400])
def test_schema2_readiness_never_invents_live_time(dag_inputs, now):
    dag_inputs.prepare()
    command = dag_inputs.lease()
    dag_inputs.receipt(command)
    assert dag_inputs.ready(now=now) is False


@pytest.mark.parametrize('state', ['queued', 'leased', 'accepted', 'running', 'succeeded', 'failed', 'expired', 'unknown', 'missing'])
def test_exact_command_state_matrix(dag_inputs, state):
    dag_inputs.prepare()
    command = dag_inputs.lease()
    if state == 'succeeded':
        dag_inputs.receipt(command)
    elif state == 'missing':
        with dag_inputs.workflows.transaction() as connection:
            connection.execute('DELETE FROM platform_commands WHERE command_id=?', (command['command_id'],))
    else:
        with dag_inputs.workflows.transaction() as connection:
            connection.execute('UPDATE platform_commands SET status=? WHERE command_id=?', (state, command['command_id']))
    assert dag_inputs.ready() is (state == 'succeeded')
    before = dag_inputs.inventory()
    if state == 'missing':
        with pytest.raises(ArtifactReceiveError, match='receive_grant_corrupt'):
            dag_inputs.prepare_current_claim()
    else:
        assert dag_inputs.prepare_current_claim().changed is False
    assert dag_inputs.inventory() == before


@pytest.mark.parametrize('corruption', ['missing_outbox', 'extra_outbox', 'outbox_payload', 'extra_command',
                                         'idempotency_key'])
def test_prepared_replay_refuses_to_repair_command_set(dag_inputs, corruption):
    dag_inputs.prepare()
    command = dag_inputs.lease()
    dag_inputs.receipt(command)
    with dag_inputs.workflows.transaction() as connection:
        if corruption == 'missing_outbox':
            connection.execute('DELETE FROM platform_command_outbox WHERE command_id=?', (command['command_id'],))
        elif corruption == 'extra_outbox':
            connection.execute("INSERT INTO platform_command_outbox(command_id,event_type,payload,state,created_at,updated_at) "
                               "VALUES(?,'extra','{}','pending',103,103)", (command['command_id'],))
        elif corruption == 'outbox_payload':
            connection.execute("UPDATE platform_command_outbox SET payload='{}' WHERE command_id=?", (command['command_id'],))
        elif corruption == 'extra_command':
            row = dict(connection.execute('SELECT * FROM platform_commands WHERE command_id=?', (command['command_id'],)).fetchone())
            row['command_id'] = 'extra-associated-command'
            row['idempotency_key'] = 'extra-associated-idempotency'
            columns = ','.join(row)
            placeholders = ','.join('?' for _ in row)
            connection.execute(f'INSERT INTO platform_commands({columns}) VALUES({placeholders})', tuple(row.values()))
        else:
            connection.execute('UPDATE platform_commands SET idempotency_key=? WHERE command_id=?',
                               ('different-idempotency-key', command['command_id']))
    before = dag_inputs.inventory()
    assert dag_inputs.ready() is False
    with pytest.raises(ArtifactReceiveError, match='receive_grant_corrupt'):
        dag_inputs.prepare_current_claim()
    assert dag_inputs.inventory() == before


@pytest.mark.parametrize('field,value', [
    ('owner_id', 'other@example.test'), ('resource_id', 'wrong'), ('target_node', 'wrong'),
    ('action', 'other.action'), ('retry_class', 'at_most_once'), ('run_id', 'wrong'),
    ('grant_id', 'a' * 64), ('args_hash', 'b' * 64), ('signature', 'wrong'),
    ('arguments.generation', 2), ('arguments.input_digest', 'd' * 64), ('arguments.ref_key', 'wrong'),
    ('arguments.artifact_id', 'other-artifact'), ('arguments.sha256', 'e' * 64), ('arguments.size', 999),
    ('arguments.input_alias', 'other'), ('arguments.suffix', '.bin'), ('expires_at', 9999),
])
def test_corrupt_original_envelope_never_opens_or_promotes(dag_inputs, monkeypatch, field, value):
    dag_inputs.prepare()
    command = dag_inputs.lease()
    dag_inputs.receipt(command)
    with dag_inputs.workflows.transaction() as connection:
        column = field
        if field.startswith('arguments.'):
            arguments = command['arguments'] | {field.partition('.')[2]: value}
            value, column = json.dumps(arguments, sort_keys=True, separators=(',', ':')), 'arguments'
        connection.execute(f'UPDATE platform_commands SET {column}=? WHERE command_id=?', (value, command['command_id']))
    monkeypatch.setattr(dag_inputs.artifacts, 'open_verified', lambda *_a, **_k: pytest.fail('corrupt envelope opened bytes'))
    assert dag_inputs.ready() is False
    with pytest.raises(ArtifactReceiveError), dag_inputs.content(command):
        pytest.fail('corrupt envelope admitted')
    before = dag_inputs.inventory()
    with pytest.raises(ArtifactReceiveError):
        dag_inputs.prepare_current_claim()
    assert dag_inputs.inventory() == before


@pytest.mark.parametrize('revocation', ['credential', 'node', 'workspace', 'cancel', 'pause', 'deadline', 'lease'])
def test_live_revocation_denies_bytes_before_open(dag_inputs, monkeypatch, revocation):
    dag_inputs.prepare()
    command = dag_inputs.lease()
    with dag_inputs.workflows.transaction() as connection:
        if revocation == 'credential':
            connection.execute("UPDATE node_credentials SET enabled=0 WHERE node_id='node-a'")
        elif revocation == 'node':
            connection.execute("UPDATE nodes SET enabled=0 WHERE node_id='node-a'")
        elif revocation == 'workspace':
            connection.execute('UPDATE workspaces SET enabled=0 WHERE workspace_id=?', (WORKSPACE,))
        elif revocation in {'cancel', 'pause'}:
            connection.execute(f'UPDATE workflow_runs SET {revocation}_requested=1 WHERE workflow_id=?', (dag_inputs.claim.workflow_id,))
        elif revocation == 'deadline':
            connection.execute('UPDATE workflow_steps SET wait_deadline=103 WHERE workflow_id=?', (dag_inputs.claim.workflow_id,))
        else:
            connection.execute('UPDATE platform_commands SET lease_until=103 WHERE command_id=?', (command['command_id'],))
    monkeypatch.setattr(dag_inputs.artifacts, 'open_verified', lambda *_a, **_k: pytest.fail('revoked scope opened bytes'))
    with pytest.raises(ArtifactReceiveError), dag_inputs.content(command):
        pytest.fail('revoked scope admitted')
    with pytest.raises(CommandRepositoryError):
        dag_inputs.receipt(command)


@pytest.mark.parametrize('state', ['succeeded', 'failed', 'unknown', 'expired'])
def test_terminal_replay_survives_expiry_without_reopening(dag_inputs, state):
    dag_inputs.prepare()
    command = dag_inputs.lease()
    result = ReceiveRequest.parse(command, node_id='node-a', public_key=dag_inputs.public_key,
        now=103, max_bytes=256 * 1024 * 1024).receipt() if state == 'succeeded' else {'reason': state}
    if state == 'expired':
        with dag_inputs.workflows.transaction() as connection:
            connection.execute("UPDATE platform_commands SET status='expired',result=? WHERE command_id=?",
                               (json.dumps(result, sort_keys=True, separators=(',', ':')), command['command_id']))
    else:
        dag_inputs.receipt(command, status=state, result=result)
    dag_inputs.clock.now = 9999
    before = dag_inputs.inventory()
    def replay_terminal(value):
        if state != 'expired':
            return dag_inputs.receipt(command, status=state, result=value)
        stored = dag_inputs.commands.get(command['command_id'])
        with dag_inputs.workflows.transaction() as connection:
            dag_inputs.repository.receipt_guard(connection, stored, state, value, 'input-worker',
                                                dag_inputs.clock(), dag_inputs.fingerprint)
        return stored
    replay = replay_terminal(result)
    assert (replay['status'], replay['result']) == (state, result)
    assert dag_inputs.inventory() == before
    assert dag_inputs.ready() is False
    with pytest.raises(ArtifactReceiveError), dag_inputs.content(command):
        pytest.fail('terminal replay reopened bytes')
    error = ArtifactReceiveError if state == 'expired' else CommandRepositoryError
    with pytest.raises(error, match='invalid_receive_receipt'):
        replay_terminal(result | {'extra': 1})
    with dag_inputs.workflows.transaction() as connection:
        connection.execute("UPDATE node_credentials SET enabled=0 WHERE node_id='node-a'")
    with pytest.raises(error, match='receive_credential_revoked'):
        replay_terminal(result)


def test_no_artifact_node_target_freezes_empty_command_set(tmp_path):
    fixture = make_dag_inputs(tmp_path, inputs=False)
    first = fixture.prepare()
    assert (first.state, first.changed) == ('ready', True)
    assert fixture.count('platform_commands') == fixture.count('platform_command_outbox') == 0
    assert fixture.ready() is True
    assert fixture.prepare_current_claim().changed is False
    with fixture.workflows.transaction(write=False) as connection:
        row = connection.execute('SELECT target_key,resolved_snapshot FROM workflow_steps WHERE owner_id=? AND workflow_id=? AND is_current=1',
                                 (OWNER, fixture.claim.workflow_id)).fetchone()
    assert row['target_key'] == 'node-a' and row['resolved_snapshot'] is not None


@pytest.mark.parametrize('failure', ['first_command', 'second_command', 'outbox'])
def test_first_freeze_and_all_commands_roll_back_together(tmp_path, monkeypatch, failure):
    fixture = make_dag_inputs(tmp_path, second=True)
    before = fixture.inventory()
    original_enqueue = fixture.commands.enqueue
    calls = []

    def fail_enqueue(command, **kwargs):
        calls.append(command.command_id)
        if failure == 'first_command' or failure == 'second_command' and len(calls) == 2:
            raise RuntimeError('injected command failure')
        result = original_enqueue(command, **kwargs)
        if failure == 'outbox':
            raise RuntimeError('injected outbox failure')
        return result

    monkeypatch.setattr(fixture.commands, 'enqueue', fail_enqueue)
    with pytest.raises(RuntimeError, match='injected'):
        fixture.prepare()
    assert fixture.inventory() == before


@pytest.mark.parametrize('problem', ['target', 'alias'])
def test_alias_preflight_fails_before_freeze(dag_inputs, problem):
    targets = () if problem == 'target' else (RegisteredNodeInputs(OWNER, WORKSPACE, 'node-a', (('other', 'other', '.tar'),)),)
    dag_inputs.service = ArtifactInputService(dag_inputs.repository, dag_inputs.artifacts, targets=targets,
                                             clock=dag_inputs.clock)
    before = dag_inputs.inventory()
    with pytest.raises(WorkflowPersistenceError, match='input_alias_unregistered'):
        dag_inputs.prepare()
    assert dag_inputs.inventory() == before


def test_original_receiver_restarts_and_retries_lost_hub_ack(dag_inputs, tmp_path):
    fixture = dag_inputs
    fixture.prepare()
    command = fixture.lease()
    root = tmp_path / 'node-inputs'
    root.mkdir(mode=0o700)
    downloads = []

    class Transport:
        @contextmanager
        def get_stream(self, _url, _headers, **_kwargs):
            downloads.append(command['command_id'])
            with fixture.content(command) as (request, chunks):
                class Response:
                    status = 200
                    def __init__(self):
                        self.headers = {'Content-Length': str(request.size)}
                        self.iterator = iter(chunks)
                    def read(self, size):
                        assert 0 < size <= 65536
                        return next(self.iterator, b'')
                yield Response()

    def receiver():
        return ArtifactReceiver(node_id='node-a', credential='node-a:' + 'j' * 40, worker_id='input-worker',
            hub_url='https://hub.test', public_key=fixture.public_key,
            inputs={'source': InputDirectory(root, frozenset({'.tar'}))}, journal_path=tmp_path / 'node-receive.db',
            transport=Transport(), clock=fixture.clock)

    node = receiver()
    receipt = node.receive(command)
    assert receiver().receive(command) == receipt
    assert len(downloads) == 1
    assert receiver().recover() == ()
    assert receiver().pending_receipts() == ((command['command_id'], receipt),)
    fixture.receipt(command, result=receipt)
    fixture.clock.now = 9999
    before = fixture.inventory()
    assert fixture.receipt(command, result=receipt)['result'] == receipt
    assert fixture.inventory() == before
    receiver().acknowledge(command['command_id'], receipt)
    assert receiver().pending_receipts() == ()
    assert fixture.count('platform_commands') == fixture.count('platform_command_outbox') == 1


def _regenerate_step(fixture, key):
    from tests.test_workflow_dag_preparation_reader import _insert

    with fixture.workflows.transaction() as connection:
        row = dict(connection.execute('SELECT * FROM workflow_steps WHERE workflow_id=? AND step_key=? AND is_current=1',
                                      (fixture.claim.workflow_id, key)).fetchone())
        connection.execute('UPDATE workflow_steps SET is_current=0 WHERE workflow_id=? AND step_key=?',
                           (fixture.claim.workflow_id, key))
        row.update(generation=2, is_current=1)
        if key == 'root':
            row.update(state='pending', resolved_snapshot=None, resolved_digest=None, target_key=None, wait_deadline=None)
        _insert(connection, 'workflow_steps', row)
        if key != 'root':
            for old in connection.execute('SELECT * FROM workflow_artifact_refs WHERE workflow_id=? AND step_key=? AND generation=1',
                                          (fixture.claim.workflow_id, key)).fetchall():
                _insert(connection, 'workflow_artifact_refs', {**dict(old), 'generation': 2})
            for old in connection.execute('SELECT * FROM workflow_evidence WHERE workflow_id=? AND step_key=? AND generation=1',
                                          (fixture.claim.workflow_id, key)).fetchall():
                _insert(connection, 'workflow_evidence', {**dict(old), 'generation': 2, 'evidence_key': old['evidence_key'] + '-new'})
            connection.execute('UPDATE workflow_evidence SET is_current=0 WHERE workflow_id=? AND step_key=? AND generation=1',
                               (fixture.claim.workflow_id, key))


def test_unused_ancestor_regeneration_revokes_live_receipt_and_bytes(tmp_path, monkeypatch):
    fixture = make_dag_inputs(tmp_path, ancestors=True)
    fixture.prepare()
    command = fixture.lease()
    _regenerate_step(fixture, 'producer-b')
    monkeypatch.setattr(fixture.artifacts, 'open_verified', lambda *_a, **_k: pytest.fail('stale ancestor opened bytes'))
    assert fixture.ready() is False
    with pytest.raises(ArtifactReceiveError), fixture.content(command):
        pytest.fail('stale ancestor admitted')
    with pytest.raises(CommandRepositoryError):
        fixture.receipt(command)
    before = fixture.inventory()
    with pytest.raises(WorkflowValidationError, match='dag_generation_conflict'):
        fixture.prepare_current_claim()
    assert fixture.inventory() == before


def test_terminal_historical_replay_keeps_old_consumer_and_producer_pins(tmp_path):
    fixture = make_dag_inputs(tmp_path, ancestors=True)
    fixture.prepare()
    command = fixture.lease()
    saved = fixture.receipt(command)
    _regenerate_step(fixture, 'producer-b')
    _regenerate_step(fixture, 'root')
    fixture.clock.now = 9999
    before = fixture.inventory()
    again = fixture.receipt(command, result=saved['result'])
    assert again['result'] == saved['result']
    assert fixture.inventory() == before
    assert fixture.ready() is False


def test_revoked_current_node_credential_prevents_receipt_readiness(dag_inputs):
    dag_inputs.prepare()
    command = dag_inputs.lease()
    dag_inputs.receipt(command)
    assert dag_inputs.ready() is True
    with dag_inputs.workflows.transaction() as connection:
        connection.execute("UPDATE node_credentials SET enabled=0 WHERE node_id='node-a'")
    before = dag_inputs.inventory()
    assert dag_inputs.ready() is False
    revision = dag_inputs.workflows.get(OWNER, dag_inputs.claim.workflow_id).revision
    with pytest.raises(WorkflowPersistenceError, match='input_receipt_required'):
        dag_inputs.workflows.mark_dag_inputs_ready(dag_inputs.claim, step_key='root', generation=1,
            expected_revision=revision, now=dag_inputs.clock())
    assert dag_inputs.inventory() == before


def test_other_owner_same_named_generation_does_not_poison_receipt_set(dag_inputs):
    dag_inputs.prepare()
    command = dag_inputs.lease()
    dag_inputs.receipt(command)
    with dag_inputs.workflows.transaction() as connection:
        row = dict(connection.execute('SELECT * FROM platform_commands WHERE command_id=?', (command['command_id'],)).fetchone())
        row.update(command_id='other-owner-command', owner_id='other@example.test', idempotency_key='other-owner-key')
        connection.execute('INSERT INTO platform_commands(' + ','.join(row) + ') VALUES(' + ','.join('?' for _ in row) + ')',
                           tuple(row.values()))
    before = dag_inputs.inventory()
    assert dag_inputs.ready() is True
    assert dag_inputs.prepare_current_claim().changed is False
    assert dag_inputs.inventory() == before


@pytest.mark.parametrize('max_wait,expiry', [(60, 163), (4000, 1903)])
def test_first_grant_expiry_is_once_bounded_by_frozen_wait(tmp_path, max_wait, expiry):
    fixture = make_dag_inputs(tmp_path, max_wait=max_wait)
    fixture.prepare()
    assert fixture.command_row()['expires_at'] == expiry
    fixture.clock.now += 1
    assert fixture.prepare_current_claim().changed is False
    assert fixture.command_row()['expires_at'] == expiry


def test_schema2_readiness_and_live_authorization_are_read_only(dag_inputs):
    dag_inputs.prepare()
    command = dag_inputs.lease()
    before = dag_inputs.inventory()
    with dag_inputs.workflows.transaction(write=False) as connection:
        changes = connection.total_changes
        row_factory = connection.row_factory
        trace = []
        connection.set_trace_callback(trace.append)
        request = dag_inputs.repository._authorize(connection, command, worker='input-worker', now=dag_inputs.clock())
        assert request.grant_id == command['grant_id']
        assert node_input_receipts_ready(connection, owner=OWNER, workflow=dag_inputs.claim.workflow_id,
            generation=1, resolved=dag_inputs.candidate.resolution.resolved, target='node-a',
            public_key=dag_inputs.public_key, now=dag_inputs.clock()) is False
        assert connection.in_transaction and connection.row_factory is row_factory
        assert connection.total_changes == changes
        assert all(sql.lstrip().upper().startswith(('SELECT ', 'PRAGMA ')) for sql in trace)
    assert dag_inputs.inventory() == before


def test_supplied_prepare_transaction_reuses_connection_and_reads_no_artifact_bytes(dag_inputs, monkeypatch):
    import sqlite3

    before = dag_inputs.count('platform_commands')
    target = next(iter(dag_inputs.service.targets.values()))
    with dag_inputs.workflows.transaction() as connection:
        monkeypatch.setattr(sqlite3, 'connect', lambda *_a, **_k: pytest.fail('prepared writer opened second connection'))
        monkeypatch.setattr(dag_inputs.artifacts, 'get', lambda *_a, **_k: pytest.fail('writer queried artifact store'))
        monkeypatch.setattr(dag_inputs.artifacts, 'open_verified', lambda *_a, **_k: pytest.fail('writer opened artifact bytes'))
        result = dag_inputs.repository.prepare_dag(dag_inputs.claim,
            expected_revision=dag_inputs.candidate.workflow_revision, candidate=dag_inputs.candidate,
            target=target, now=dag_inputs.clock(), connection=connection)
        assert result.changed is True
        assert connection.in_transaction
        assert connection.execute('SELECT count(*) FROM platform_commands').fetchone()[0] == before + 1
