"""GET recovery confirms stored submission proofs and never replays work."""
from contextlib import contextmanager
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest
from flask import Flask

from fleet_core.control import canonical_json_bytes
from fleet_core.prompt_queue import QueueError, mutation_digest, parse_mutation, parse_submission
from hub.domain.workbench import WorkbenchError, WorkbenchTokenCodec
from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.session_repository import SessionRepository
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
from hub.infrastructure.prompt_queue_repository import PromptQueueRepository
from hub.application.session_service import SessionService
from hub.application.prompt_queue_service import PromptQueueService
from hub.application.workbench_receipt_service import WorkbenchReceiptService
from hub.infrastructure import workbench_receipts as storage
from hub.infrastructure.prompt_queue_observations import PromptQueueObservations
from tests.test_prompt_queue_authority import personal_queue  # noqa: F401 - pytest fixture

OWNER = 'owner@example.test'
KEY = b'r' * 32


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def dump(path):
    with sqlite3.connect(path) as connection:
        return '\n'.join(connection.iterdump())


@pytest.fixture
def receipt(tmp_path):
    platform = PlatformRepository(tmp_path / 'platform.db')
    platform.init()
    platform.create_conversation(OWNER, 'conv1', title='Private', workspace_id=None)
    platform.append_turn(OWNER, 'conv1', 'msg1', 'run1', text='私密正文', client_token='turn1', config_snapshot={}, now=1)
    session_repo = SessionRepository(tmp_path / 'sessions.db')
    session_repo.init()
    session_repo.upsert_session({'session_id': 'runner_one', 'machine_id': 'm1', 'attempt_id': 'a1',
        'process_group_id': 'g1', 'managed': True, 'capture_quality': 'structured', 'agent_family': 'claude'})
    commands = SupervisorCommandRepository(tmp_path / 'commands.db')
    commands.init()
    sessions = SessionService(session_repo, object())
    sessions.inbox_authorize = lambda actor: actor == OWNER
    sessions.supervisor = SimpleNamespace(_repository=commands, available_actions=lambda: {'terminate_session'})
    codec = WorkbenchTokenCodec(KEY)
    service = WorkbenchReceiptService(codec=codec, platform=platform, sessions=sessions,
        queue=None, actor_authorized=lambda actor: actor == OWNER, native_authorized=lambda actor: actor == OWNER)
    return service, platform, sessions, commands, codec


def get(receipt, protocol='platform_turn', token='turn1', *, actor=OWNER, sid=None):
    service, _, _, _, codec = receipt
    kind = 'platform' if protocol == 'platform_turn' else 'native'
    ref = codec.encode_ref(actor, kind, sid or ('conv1' if kind == 'platform' else 'runner_one')).id
    return service.get(actor, ref, kind=kind, protocol=protocol, token_digest=digest(token))


def queue_for(receipt):
    service, _, sessions, commands, _ = receipt
    repository = PromptQueueRepository(commands.db_path, key=bytes(range(32)), clock=lambda: 1000.)
    repository.init()
    sessions.session_repo.set_capabilities('runner_one', ['native_resume'])
    observations = PromptQueueObservations(commands.db_path, clock=lambda: 1000.)
    observations.init()
    observations.put('m1', [{'version': 1, 'machine_id': 'm1', 'session_id': 'runner_one',
        'attempt_id': 'a1', 'process_group_id': 'g1', 'node_boot_id': 'boot1',
        'provider_account_id': 'pa_'+'a'*32, 'workspace_registration_identity': 'a'*64,
        'native_binding_revision': 'b'*64, 'queued_followup_v1': True,
        'native_identity_state': 'verified', 'state': 'idle', 'end_observed': True,
        'observation_sequence': 1}])
    sessions.supervisor.available_actions = lambda: {'terminate_session', 'append_user_turn'}
    service.queue = PromptQueueService(repository, sessions, sessions.supervisor, observations,
        authorize=lambda actor: actor == OWNER, clock=lambda: 1000.)
    _, scope = service.queue.read_context('runner_one', OWNER)
    return repository, scope


def seed_native(receipt, *, token='message私密', text='原始🙂正文'):
    commands = receipt[3]
    stored_digest = hashlib.sha256(canonical_json_bytes({'text': text})).hexdigest()
    with sqlite3.connect(commands.db_path) as connection:
        connection.execute('INSERT INTO supervisor_commands(command_id,machine_id,session_id,attempt_id,'
            'action,nonce,idempotency_key,wire_json,issued_s,expires_s,status) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            ('c1', 'm1', 'runner_one', 'a1', 'append_user_turn', 'nonce1',
             'session-message:' + digest(token), '{"private":"never read this payload"}', 1, 2, 'queued'))
        connection.execute('INSERT INTO session_message_operations(token_digest,operator_id,session_id,'
            'operation,content_digest,command_id) VALUES(?,?,?,?,?,?)',
            (digest(token), OWNER, 'runner_one', 'append_user_turn', stored_digest, 'c1'))
    return token, stored_digest


@pytest.mark.parametrize('reject', [False, True])
def test_queue_mutation_returns_original_bound_proof_and_strict_outcome(receipt, reject):
    repository, scope = queue_for(receipt)
    submitted = repository.submit(scope, parse_submission({'text': 'original', 'client_token': 'queue1'}))
    mutation = parse_mutation({'request_id': 'mutation私密',
        'expected_revision': '999' if reject else submitted['revision'],
        'action': {'type': 'edit', 'item_id': submitted['item']['item_id'], 'text': '修改内容'}})
    if reject:
        with pytest.raises(QueueError, match='queue_changed'):
            repository.mutate(scope, mutation)
    else:
        repository.mutate(scope, mutation)
    before = dump(repository.db_path)
    result = get(receipt, 'native_queue_mutation', token=mutation.request_id)
    assert result['state'] == ('rejected' if reject else 'confirmed')
    assert result['accepted'] is not reject
    assert result['proof'] == {'algorithm': 'sha256-utf8-json-queue-mutation-v1',
        'digest': mutation_digest(OWNER, scope.session_id, mutation)}
    assert result['execution_state'] is None
    if reject:
        assert result['http_status'] == 409
        assert result['error_code'] == 'queue_changed'
    else:
        assert 'http_status' not in result and 'error_code' not in result
    assert all(value not in json.dumps(result) for value in (scope.session_id, OWNER, '修改内容', mutation.request_id))
    assert dump(repository.db_path) == before


def test_platform_receipt_is_stored_text_and_token_proof_only(receipt):
    service, platform, _, _, codec = receipt
    before = dump(platform.db_path)
    result = get(receipt)
    assert result['state'] == 'confirmed'
    assert result['accepted'] is True
    assert result['token_digest'] == digest('turn1')
    assert result['proof'] == {'algorithm': 'sha256-utf8-text-v1', 'digest': digest('私密正文')}
    assert result['ref'] == {'kind': 'platform', 'id': codec.encode_ref(OWNER, 'platform', 'conv1').id}
    assert result['execution_state'] == 'queued'
    assert result['proof_scope'] == 'text_and_token_v1'
    assert all(value not in json.dumps(result) for value in ('私密正文', 'turn1', 'msg1', 'run1', 'conv1'))
    assert dump(platform.db_path) == before


def test_platform_missing_run_is_unavailable_never_false_not_found(receipt):
    _, platform, _, _, _ = receipt
    with sqlite3.connect(platform.db_path) as connection:
        connection.execute("DELETE FROM runs WHERE run_id='run1'")
    with pytest.raises(WorkbenchError, match='receipt_unavailable') as caught:
        get(receipt)
    assert caught.value.status == 503


def test_platform_not_found_and_foreign_scope_do_not_expose_proof(receipt):
    with pytest.raises(WorkbenchError, match='receipt_not_found') as caught:
        get(receipt, token='never-sent')
    assert caught.value.status == 404
    service, platform, _, _, codec = receipt
    platform.create_conversation(OWNER, 'conv2', title='Other', workspace_id=None)
    with pytest.raises(WorkbenchError, match='receipt_not_found'):
        get(receipt, sid='conv2')
    service.actor_authorized = lambda actor: True
    ref = codec.encode_ref('other@example.test', 'platform', 'conv1').id
    with pytest.raises(WorkbenchError, match='receipt_not_found'):
        service.get('other@example.test', ref, kind='platform', protocol='platform_turn', token_digest=digest('turn1'))


@pytest.mark.parametrize('kind,protocol,token', [
    ('muse', 'platform_turn', 'a'*64), ('platform','native_message','a'*64),
    ('native','platform_turn','a'*64), ('native','unknown','a'*64),
    ('native','native_message','A'*64), ('native','native_message','a'*63),
    ('native','native_message','../private'),
])
def test_strict_input_validation_happens_before_source_io(receipt, kind, protocol, token, monkeypatch):
    service, platform, sessions, _, codec = receipt
    def forbidden(*args, **kwargs):
        pytest.fail('source I/O before input validation')
    monkeypatch.setattr(platform, '_connect', forbidden)
    monkeypatch.setattr(sessions, 'inbox_read_context', forbidden)
    with pytest.raises(WorkbenchError) as caught:
        service.get(OWNER, codec.encode_ref(OWNER, 'native', 'runner_one').id,
                    kind=kind, protocol=protocol, token_digest=token)
    assert caught.value.status == 400


def test_native_message_uses_ascii_json_original_digest_and_is_not_execution_success(receipt):
    token, original_digest = seed_native(receipt)
    before = dump(receipt[3].db_path)
    result = get(receipt, 'native_message', token)
    assert result['state'] == 'confirmed' and result['accepted'] is True
    assert result['proof'] == {'algorithm': 'sha256-ascii-json-text-v1', 'digest': original_digest}
    assert result['execution_state'] == 'queued'
    assert original_digest != digest('原始🙂正文')
    utf8_json = json.dumps({'text': '原始🙂正文'}, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    assert original_digest != digest(utf8_json)
    assert dump(receipt[3].db_path) == before


@pytest.mark.parametrize('update', [
    "DELETE FROM supervisor_commands WHERE command_id='c1'",
    "UPDATE supervisor_commands SET action='terminate_session' WHERE command_id='c1'",
    "UPDATE supervisor_commands SET session_id='other' WHERE command_id='c1'",
    "UPDATE supervisor_commands SET idempotency_key='other' WHERE command_id='c1'",
    "UPDATE supervisor_commands SET status='private raw error' WHERE command_id='c1'",
    "UPDATE session_message_operations SET content_digest='g' || substr(content_digest,2)",
])
def test_native_incomplete_or_corrupt_existing_proof_is_503(receipt, update):
    token, _ = seed_native(receipt)
    with sqlite3.connect(receipt[3].db_path) as connection:
        connection.execute(update)
    with pytest.raises(WorkbenchError, match='receipt_unavailable') as caught:
        get(receipt, 'native_message', token)
    assert caught.value.status == 503


@pytest.mark.parametrize('field,value', [('machine_id', 'other'), ('attempt_id', 'other')])
def test_native_proof_cannot_cross_current_machine_or_attempt(receipt, field, value):
    token, _ = seed_native(receipt)
    with sqlite3.connect(receipt[3].db_path) as connection:
        connection.execute(f'UPDATE supervisor_commands SET {field}=?', (value,))
    with pytest.raises(WorkbenchError, match='receipt_not_found') as caught:
        get(receipt, 'native_message', token)
    assert caught.value.status == 404


@pytest.mark.parametrize('protocol', ['native_message', 'native_queue_submission', 'native_queue_mutation'])
def test_native_receipts_are_actor_and_session_scoped(receipt, protocol):
    if protocol == 'native_message':
        token, _ = seed_native(receipt)
    else:
        repository, scope = queue_for(receipt)
        submitted = repository.submit(scope, parse_submission({'client_token': 'queue1', 'text': 'private'}))
        token = 'queue1' if protocol == 'native_queue_submission' else 'mutate1'
        if protocol == 'native_queue_mutation':
            repository.mutate(scope, parse_mutation({'request_id': token,
                'expected_revision': submitted['revision'],
                'action': {'type': 'pause', 'item_id': submitted['item']['item_id']}}))
    service, _, sessions, _, _ = receipt
    service.actor_authorized = service.native_authorized = lambda actor: True
    sessions.inbox_authorize = lambda actor: True
    with pytest.raises(WorkbenchError, match='receipt_not_found'):
        get(receipt, protocol, token, actor='other@example.test')
    sessions.session_repo.upsert_session({'session_id': 'runner_other', 'machine_id': 'm1',
        'attempt_id': 'a1', 'process_group_id': 'g2', 'managed': True, 'agent_family': 'claude'})
    with pytest.raises(WorkbenchError, match='receipt_not_found'):
        get(receipt, protocol, token, sid='runner_other')


def test_queue_submission_proof_survives_edit_and_expired_body_without_decryption(receipt, monkeypatch):
    repository, scope = queue_for(receipt)
    submitted = repository.submit(scope, parse_submission({'client_token': 'queue1', 'text': '原始🙂正文'}))
    repository.mutate(scope, parse_mutation({'request_id': 'edit1', 'expected_revision': submitted['revision'],
        'action': {'type': 'edit', 'item_id': submitted['item']['item_id'], 'text': 'changed'}}))
    with sqlite3.connect(repository.db_path) as connection:
        connection.execute("UPDATE prompt_queue_items SET state='expired',terminal_s=1000,body_cipher=NULL")
    def forbidden(*args, **kwargs):
        pytest.fail('receipt called a replay, maintenance, dispatch or decrypt path')
    monkeypatch.setattr(repository, '_decrypt', forbidden)
    monkeypatch.setattr(repository, '_snapshot', forbidden)
    monkeypatch.setattr(repository, 'find_operation', forbidden)
    monkeypatch.setattr(receipt[2], '_live_session', forbidden)
    receipt[0].queue.find_operation = forbidden
    receipt[2].supervisor.find_session_message = forbidden
    before = dump(repository.db_path)
    result = get(receipt, 'native_queue_submission', 'queue1')
    assert result['proof'] == {'algorithm': 'sha256-utf8-text-v1', 'digest': digest('原始🙂正文')}
    assert result['state'] == 'confirmed'
    assert result['execution_state'] == 'expired'
    assert dump(repository.db_path) == before


@pytest.mark.parametrize('case', ['missing_command', 'wrong_command', 'wrong_target'])
def test_queue_submission_dangling_command_is_503_and_current_target_is_rechecked(receipt, case):
    repository, scope = queue_for(receipt)
    repository.submit(scope, parse_submission({'client_token': 'queue1', 'text': 'private'}))
    with sqlite3.connect(repository.db_path) as connection:
        if case == 'wrong_target':
            connection.execute("UPDATE prompt_queue_items SET target_digest=?", ('b'*64,))
        else:
            connection.execute("UPDATE prompt_queue_items SET state='committed',command_id='c1'")
            if case == 'wrong_command':
                connection.execute('INSERT INTO supervisor_commands(command_id,machine_id,session_id,attempt_id,'
                    'action,nonce,idempotency_key,wire_json,issued_s,expires_s,status) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    ('c1', 'm1', 'runner_one', 'a1', 'append_user_turn', 'nonce', 'wrong', '{}', 1, 2, 'queued'))
    with pytest.raises(WorkbenchError) as caught:
        get(receipt, 'native_queue_submission', 'queue1')
    assert caught.value.status == (404 if case == 'wrong_target' else 503)


@pytest.mark.parametrize('code,status', [('private raw error', 409), ('queue_changed', 429)])
def test_queue_mutation_corrupt_error_pair_never_exposes_stored_text(receipt, code, status):
    repository, scope = queue_for(receipt)
    repository.submit(scope, parse_submission({'client_token': 'queue1', 'text': 'private'}))
    with sqlite3.connect(repository.db_path) as connection:
        connection.execute('INSERT INTO prompt_queue_mutations(token_digest,operator_id,session_id,request_digest,'
            'outcome,http_status,error_code,applied_revision,created_s) VALUES(?,?,?,?,?,?,?,?,?)',
            (digest('mutation1'), OWNER, scope.session_id, 'a'*64, 'rejected', status, code, 1, 1000.))
    with pytest.raises(WorkbenchError, match='receipt_unavailable') as caught:
        get(receipt, 'native_queue_mutation', 'mutation1')
    assert caught.value.status == 503 and 'private' not in str(caught.value)


@pytest.mark.parametrize('protocol', ['native_queue_submission', 'native_queue_mutation'])
def test_queue_receipt_uses_only_readonly_query_connections(receipt, monkeypatch, protocol):
    repository, scope = queue_for(receipt)
    submitted = repository.submit(scope, parse_submission({'client_token': 'queue1', 'text': 'private'}))
    repository.mutate(scope, parse_mutation({'request_id': 'mutation1',
        'expected_revision': submitted['revision'],
        'action': {'type': 'pause', 'item_id': submitted['item']['item_id']}}))
    def forbidden(*args, **kwargs):
        pytest.fail('GET receipt entered a read-write repository connection')
    monkeypatch.setattr(receipt[2].session_repo, '_connect', forbidden)
    monkeypatch.setattr(SupervisorCommandRepository, '_connect', forbidden)
    original_connect = sqlite3.connect
    reads, writes, opened = [], [], []
    def checked_connect(path, *args, **kwargs):
        assert kwargs.get('uri') is True and '?mode=ro' in str(path)
        opened.append(str(path))
        connection = original_connect(path, *args, **kwargs)
        def authorize(action, table, column, database, source):
            if action == sqlite3.SQLITE_READ:
                reads.append((table, column))
            if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE}:
                writes.append((table, column))
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_PRAGMA and table == 'journal_mode':
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        connection.set_authorizer(authorize)
        return connection
    monkeypatch.setattr(sqlite3, 'connect', checked_connect)
    result = get(receipt, protocol, 'queue1' if protocol == 'native_queue_submission' else 'mutation1')
    assert result['state'] == 'confirmed'
    assert opened and not writes
    assert not any(table == 'supervisor_commands' and column == 'wire_json' for table, column in reads)
    assert not any(table == 'prompt_queue_items' and column in {'body_cipher', 'current_content_digest'}
                   for table, column in reads)
    assert not any(table in {'interaction_requests', 'events'} for table, column in reads)


def test_platform_receipt_metadata_scan_is_finite_and_saturation_never_false_404(receipt):
    platform = receipt[1]
    # The legacy writer has no token-digest index. The 256-message bound is a
    # deliberate availability limit; older tokens cannot be declared absent.
    for number in range(storage.PLATFORM_TOKEN_BUDGET):
        platform.append_turn(OWNER, 'conv1', f'm{number+2}', f'r{number+2}',
            text='newer', client_token=f'turn{number+2}', config_snapshot={}, now=number+2)
    with pytest.raises(WorkbenchError, match='receipt_unavailable') as caught:
        get(receipt, token='turn1')
    assert caught.value.status == 503
    with pytest.raises(WorkbenchError, match='receipt_unavailable') as caught:
        get(receipt, token='never-submitted')
    assert caught.value.status == 503
    assert get(receipt, token=f'turn{storage.PLATFORM_TOKEN_BUDGET+1}')['state'] == 'confirmed'


def test_receipt_source_queries_use_exact_indexes_and_minimal_columns(receipt, monkeypatch):
    platform = receipt[1]
    token, _ = seed_native(receipt)
    repository, scope = queue_for(receipt)
    submitted = repository.submit(scope, parse_submission({'client_token': 'queue1', 'text': 'private'}))
    repository.mutate(scope, parse_mutation({'request_id': 'mutation1',
        'expected_revision': submitted['revision'],
        'action': {'type': 'pause', 'item_id': submitted['item']['item_id']}}))
    plans, read_columns, writes = [], [], []
    original_read = storage.read
    class QueryConnection:
        def __init__(self, connection):
            self.connection = connection
        def execute(self, sql, args=()):
            if sql.startswith('SELECT'):
                detail = self.connection.execute('EXPLAIN QUERY PLAN '+sql, args).fetchall()
                plans.extend(row['detail'] for row in detail)
            return self.connection.execute(sql, args)
    @contextmanager
    def checked(path):
        with original_read(path) as connection:
            def authorizer(action, table, column, database, source):
                if action == sqlite3.SQLITE_READ:
                    read_columns.append((table, column))
                if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_DELETE, sqlite3.SQLITE_UPDATE}:
                    writes.append((table, column))
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            connection.set_authorizer(authorizer)
            yield QueryConnection(connection)
    monkeypatch.setattr(storage, 'read', checked)
    assert get(receipt)['state'] == 'confirmed'
    assert get(receipt, 'native_message', token)['state'] == 'confirmed'
    assert get(receipt, 'native_queue_submission', 'queue1')['state'] == 'confirmed'
    assert get(receipt, 'native_queue_mutation', 'mutation1')['state'] == 'confirmed'
    assert not writes
    assert any('idx_message_turn_order' in plan and 'conversation_id=?' in plan for plan in plans)
    assert any('idx_runs_owner_trigger' in plan for plan in plans)
    assert not any('SCAN ' in plan for plan in plans), plans
    assert not any(table == 'supervisor_commands' and column in {'wire_json', 'receipt_reason'}
                   for table, column in read_columns)
    assert not any(table == 'prompt_queue_items' and column == 'body_cipher' for table, column in read_columns)


def http_for(receipt):
    from hub.http.errors import attach_request_id, register_error_handlers
    from hub.http.workbench_receipt_routes import bp
    app = Flask(__name__)
    app.config.update(TESTING=True, DEV_OPERATOR=OWNER)
    app.extensions['fleet'] = {'services': {'workbench_receipts': receipt[0]}}
    app.register_blueprint(bp)
    app.before_request(attach_request_id)
    register_error_handlers(app)
    return app


def receipt_url(receipt):
    ref = receipt[4].encode_ref(OWNER, 'platform', 'conv1').id
    return f'/api/workbench/sessions/{ref}/receipt'


def receipt_query(**extra):
    return {'kind': 'platform', 'protocol': 'platform_turn', 'token_digest': digest('turn1'), **extra}


def test_http_receipt_get_proof_and_failures_are_nostore(receipt):
    app = http_for(receipt)
    client = app.test_client()
    result = client.get(receipt_url(receipt), query_string=receipt_query())
    assert result.status_code == 200
    assert result.json['proof']['digest'] == digest('私密正文')
    assert result.headers['Cache-Control'] == 'no-store'
    app.config['DEV_OPERATOR'] = None
    result = client.get(receipt_url(receipt), query_string=receipt_query())
    assert result.status_code == 401
    assert result.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('change', ['missing', 'duplicate', 'raw_token', 'expected_digest', 'body', 'unknown'])
def test_http_receipt_strict_query_and_no_body_before_source_io(receipt, monkeypatch, change):
    app = http_for(receipt)
    def forbidden(*args, **kwargs):
        pytest.fail('HTTP accepted malformed receipt query')
    monkeypatch.setattr(receipt[0], 'get', forbidden)
    query = list(receipt_query().items())
    kwargs = {}
    if change == 'missing':
        query = query[:-1]
    elif change == 'duplicate':
        query.append(('protocol', 'platform_turn'))
    elif change == 'raw_token':
        query.append(('client_token', 'private original raw token'))
    elif change == 'expected_digest':
        query.append(('content_digest', digest('private original body')))
    elif change == 'unknown':
        query.append(('unexpected', 'private unknown field'))
    else:
        kwargs['data'] = 'private body'
    result = app.test_client().get(receipt_url(receipt), query_string=query, **kwargs)
    assert result.status_code == 400
    assert result.json['error'] == 'invalid_receipt_query'
    assert result.headers['Cache-Control'] == 'no-store'
    assert result.json['detail'] == ''
    assert 'private' not in result.get_data(as_text=True)


def test_http_receipt_never_replays_post_and_method_error_is_nostore(receipt):
    result = http_for(receipt).test_client().post(receipt_url(receipt), json={'text': 'private'})
    assert result.status_code == 405
    assert result.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('stage', ['initial', 'final'])
def test_actor_and_native_admin_are_rechecked_without_reusing_grants(receipt, stage):
    token, _ = seed_native(receipt)
    calls = [0]
    def authority(actor):
        calls[0] += 1
        return False if stage == 'initial' else calls[0] == 1
    receipt[0].native_authorized = authority
    with pytest.raises(WorkbenchError, match='forbidden') as caught:
        get(receipt, 'native_message', token)
    assert caught.value.status == 403


@pytest.mark.parametrize('stage', ['operator', 'boot', 'binding', 'native'])
def test_queue_receipt_rechecks_fresh_authorities_after_source_proof(receipt, monkeypatch, stage):
    repository, scope = queue_for(receipt)
    repository.submit(scope, parse_submission({'client_token': 'queue1', 'text': 'private'}))
    original = storage.queue_submission_receipt
    def proof_then_revoke(*args):
        result = original(*args)
        if stage == 'operator':
            receipt[0].queue.authorize = lambda actor: False
        elif stage == 'native':
            receipt[2].inbox_authorize = lambda actor: False
        else:
            with sqlite3.connect(repository.db_path) as connection:
                if stage == 'boot':
                    connection.execute('UPDATE native_followup_boots SET retired=1')
                else:
                    connection.execute("UPDATE prompt_queue_sessions SET target_digest=?", ('f'*64,))
        return result
    monkeypatch.setattr(storage, 'queue_submission_receipt', proof_then_revoke)
    with pytest.raises(WorkbenchError, match='receipt_not_found') as caught:
        get(receipt, 'native_queue_submission', 'queue1')
    assert caught.value.status == 404


def test_platform_receipt_rechecks_owner_after_proof(receipt, monkeypatch):
    original = storage.platform_receipt
    def proof_then_revoke(*args):
        result = original(*args)
        with sqlite3.connect(receipt[1].db_path) as connection:
            connection.execute("UPDATE conversations SET owner_id='other' WHERE conversation_id='conv1'")
        return result
    monkeypatch.setattr(storage, 'platform_receipt', proof_then_revoke)
    with pytest.raises(WorkbenchError, match='receipt_not_found'):
        get(receipt)


def test_storage_missing_and_corrupt_are_bounded_503(receipt, tmp_path):
    receipt[0].platform = SimpleNamespace(db_path=tmp_path / 'does-not-exist.db')
    with pytest.raises(WorkbenchError, match='receipt_unavailable') as caught:
        get(receipt)
    assert caught.value.status == 503
    assert not receipt[0].platform.db_path.exists()
    receipt[0].platform.db_path.write_text('private invalid database', encoding='utf-8')
    with pytest.raises(WorkbenchError, match='receipt_unavailable') as caught:
        get(receipt)
    assert caught.value.status == 503 and 'private' not in str(caught.value)


@pytest.mark.parametrize('extra', [{'memory_context': []}, {'tool_policy': {} }])
def test_platform_legacy_rich_payload_without_original_proof_is_explicit_unsupported(receipt, extra):
    with sqlite3.connect(receipt[1].db_path) as connection:
        connection.execute('UPDATE runs SET config_snapshot=?', (json.dumps(extra),))
    with pytest.raises(WorkbenchError, match='receipt_unsupported') as caught:
        get(receipt)
    assert caught.value.status == 409


def personal_receipt(personal_queue):
    _, services, sid, _, _, _ = personal_queue
    sessions = services['sessions']
    sessions.inbox_authorize = lambda actor: actor == OWNER
    codec = WorkbenchTokenCodec(KEY)
    service = WorkbenchReceiptService(codec=codec, sessions=sessions, queue=services['prompt_queue'],
        actor_authorized=lambda actor: actor == OWNER, native_authorized=lambda actor: actor == OWNER)
    ref = codec.encode_ref(OWNER, 'native', sid).id
    return service, ref


@pytest.mark.parametrize('revocation', ['account_disabled', 'task_owner', 'account_changed'])
def test_real_personal_account_receipt_requires_original_task_owner_and_current_account(personal_queue, revocation):
    _, services, sid, identifier, task, raw = personal_queue
    service, ref = personal_receipt(personal_queue)
    queue = services['prompt_queue']
    queue.submit(sid, {'client_token': 'personal-q1', 'text': 'private original'}, OWNER)
    assert service.get(OWNER, ref, kind='native', protocol='native_queue_submission',
                       token_digest=digest('personal-q1'))['state'] == 'confirmed'
    if revocation == 'task_owner':
        with sqlite3.connect(services['tasks'].task_repo.db_path) as connection:
            connection.execute('UPDATE tasks SET requested_by=? WHERE task_id=?', ('other@example.test', task['task_id']))
    elif revocation == 'account_disabled':
        with sqlite3.connect(queue.repository.db_path) as connection:
            connection.execute("UPDATE provider_accounts SET enabled=0,state='disabled' WHERE account_id=?", (identifier,))
    else:
        queue.ingest_observations('m1', [{**raw, 'provider_account_id': 'pa_'+'f'*32,
            'observation_sequence': raw['observation_sequence']+1}])
    with pytest.raises(WorkbenchError, match='receipt_not_found') as caught:
        service.get(OWNER, ref, kind='native', protocol='native_queue_submission',
                    token_digest=digest('personal-q1'))
    assert caught.value.status == 404


def test_real_personal_receipt_all_sqlite_connections_are_readonly_and_no_task_payload(personal_queue, monkeypatch):
    _, services, sid, _, _, _ = personal_queue
    service, ref = personal_receipt(personal_queue)
    queue = services['prompt_queue']
    queue.submit(sid, {'client_token': 'personal-q1', 'text': 'private original'}, OWNER)
    original_connect = sqlite3.connect
    reads, opened = [], []
    def checked_connect(path, *args, **kwargs):
        assert kwargs.get('uri') is True and '?mode=ro' in str(path), 'receipt opened a writable connection'
        opened.append(str(path))
        connection = original_connect(path, *args, **kwargs)
        def authorize(action, table, column, database, source):
            if action == sqlite3.SQLITE_READ:
                reads.append((table, column))
            if action in {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE}:
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_PRAGMA and table == 'journal_mode':
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        connection.set_authorizer(authorize)
        return connection
    monkeypatch.setattr(sqlite3, 'connect', checked_connect)
    result = service.get(OWNER, ref, kind='native', protocol='native_queue_submission',
                         token_digest=digest('personal-q1'))
    assert result['state'] == 'confirmed' and opened
    assert not any(table == 'tasks' and column == 'instruction' for table, column in reads)
    assert not any(table == 'results' and column in {'log_summary', 'test_summary'} for table, column in reads)
    assert not any(table == 'supervisor_commands' and column == 'wire_json' for table, column in reads)
