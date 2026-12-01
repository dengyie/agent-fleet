"""Personal AGY queue admission and revocation boundaries."""
import hashlib
from pathlib import Path
import sqlite3

import pytest

from fleet_core.prompt_queue import QueueError
from hub.application.errors import ApplicationError
from hub.application.prompt_queue_dispatcher import PromptQueueDispatcher
from hub.infrastructure.provider_account_repository import ProviderAccountStoreError
from hub.bootstrap import create_app
from hub.config import FleetConfig
from tests.test_prompt_queue_service import OWNER, SID, app as queue_app, observation


@pytest.fixture
def app(queue_app):
    def account_admission(session, actor):
        if actor != OWNER:
            raise ApplicationError('provider_account_forbidden', '', 403)
        return {
            'machine_id': session['machine_id'], 'session_id': session['session_id'],
            'attempt_id': session['attempt_id'], 'owner_id': actor,
            'provider_account_id': session.get('provider_account_id'),
        }
    queue_app.extensions['fleet']['services']['sessions'].account_admission = account_admission
    return queue_app


def _headers(actor):
    return {'Cf-Access-Authenticated-User-Email': actor}


@pytest.fixture
def personal_queue(tmp_path):
    app = create_app(FleetConfig.from_root(tmp_path, dev_operator=OWNER,
        frontend_dir=Path(__file__).resolve().parents[1] / 'frontend',
        session_repositories_enabled=True, supervisor_enabled=True,
        supervisor_signing_raw=bytes(range(32)), session_encryption_raw=bytes(range(32)),
        supervisor_credentials={'m1': 'test-secret'}, prompt_queue_enabled=True))
    services = app.extensions['fleet']['services']
    services['observe'].ingest({'machine': 'm1', 'reachable': True,
        'agents': {'agy': {'installed': True, 'provider_accounts': {'schema_version': 1}}}})
    accounts = services['provider_accounts']
    created = accounts.create('m1', {'name': 'Personal', 'client_token': 'create-personal'}, OWNER)
    identifier = created['account']['account_id']
    services['supervisor'].poll('m1')
    assert accounts.report('m1', {**{key: created['operation'][key] for key in
        ('account_id', 'command_id', 'revision')}, 'state': 'signed_out'})['accepted']
    login = accounts.operate(identifier, {'operation': 'login', 'client_token': 'login-personal'}, OWNER)
    services['supervisor'].poll('m1')
    assert accounts.report('m1', {**{key: login['operation'][key] for key in
        ('account_id', 'command_id', 'revision')}, 'state': 'ready'})['accepted']
    task, _ = services['tasks'].task_repo.create_task(machine='m1', agent_type='agy',
        project='fixture', instruction='private original instruction', requested_by=OWNER,
        provider_account_id=identifier)
    sid = 'runner_' + hashlib.sha256(b'm1').hexdigest()[:16] + '_' + task['attempt_id']
    repo = services['sessions'].session_repo
    repo.upsert_session({'session_id': sid, 'machine_id': 'm1', 'attempt_id': task['attempt_id'],
        'process_group_id': 'g1', 'managed': True, 'agent_family': 'agy', 'capture_quality': 'structured'})
    repo.update_session_metadata(sid, 1, {'runtime_protocol': 'acp', 'native_identity_state': 'verified'})
    repo.set_capabilities(sid, ['native_resume'])
    raw = {**observation(), 'session_id': sid, 'attempt_id': task['attempt_id'],
           'provider_account_id': identifier}
    services['prompt_queue'].ingest_observations('m1', [raw])
    return app, services, sid, identifier, task, raw


def _counts(hub):
    with sqlite3.connect(hub[1]['prompt_queue'].repository.db_path) as conn:
        return (conn.execute('SELECT count(*) FROM prompt_queue_items').fetchone()[0],
                conn.execute("SELECT count(*) FROM supervisor_commands WHERE action='append_user_turn'").fetchone()[0])


def test_real_personal_account_promotes_without_nested_writer(personal_queue, monkeypatch):
    _, services, sid, _, _, _ = personal_queue
    queue = services['prompt_queue']
    queue.submit(sid, {'client_token': 'real-promote', 'text': 'private next turn'}, OWNER)
    original_connect = services['provider_accounts'].repository._connect

    def fast_connect():
        conn = original_connect()
        conn.execute('PRAGMA busy_timeout=20')
        return conn

    monkeypatch.setattr(services['provider_accounts'].repository, '_connect', fast_connect)
    tick = PromptQueueDispatcher(queue, dispatch_enabled=True).tick()
    assert tick.errors == 0
    assert tick.promoted == 1
    assert _counts(personal_queue) == (1, 1)


def test_foreign_personal_actor_cannot_read_or_mutate_queue(app):
    client = app.test_client()
    prefix = f'/api/sessions/{SID}/prompt-queue'
    own = client.post(prefix + '/items', json={'client_token': 'owner-q', 'text': 'private'},
                      headers=_headers(OWNER))
    assert own.status_code == 202, own.json
    foreign = app.test_client()
    snapshot = foreign.get(prefix, headers=_headers('other@example.test'))
    assert snapshot.status_code == 404
    assert 'private' not in snapshot.get_data(as_text=True)
    lookup = foreign.post(prefix + '/operations/lookup', json={'client_token': 'owner-q'},
                          headers=_headers('other@example.test'))
    assert lookup.status_code == 404
    cancel = foreign.post(prefix + '/mutations', json={
        'request_id': 'foreign-cancel', 'expected_revision': own.json['revision'],
        'action': {'type': 'cancel', 'item_id': own.json['item']['item_id']}},
        headers=_headers('other@example.test'))
    assert cancel.status_code == 403
    assert 'private' not in cancel.get_data(as_text=True)


@pytest.mark.parametrize('method,path', [
    ('get', '/prompt-queue'),
    ('get', '/prompt-queue/history'),
    ('get', '/prompt-queue/events'),
])
def test_foreign_personal_actor_cannot_read_any_queue_projection(app, method, path):
    client = app.test_client()
    prefix = f'/api/sessions/{SID}'
    own = client.post(prefix + '/prompt-queue/items',
                      json={'client_token': 'projection-q', 'text': 'private'},
                      headers=_headers(OWNER))
    assert own.status_code == 202
    response = getattr(client, method)(prefix + path, headers=_headers('other@example.test'))
    assert response.status_code == 404
    assert 'private' not in response.get_data(as_text=True)


def test_foreign_personal_actor_cannot_submit_or_mutate(app):
    client = app.test_client()
    prefix = f'/api/sessions/{SID}/prompt-queue'
    assert client.post(prefix + '/items', json={'client_token': 'foreign-new', 'text': 'private'},
                       headers=_headers('other@example.test')).status_code == 403
    response = client.post(prefix + '/mutations', json={
        'request_id': 'foreign-edit', 'expected_revision': '1',
        'action': {'type': 'edit', 'item_id': 'pqi_missing', 'text': 'private'}},
        headers=_headers('other@example.test'))
    assert response.status_code == 403


def test_personal_account_task_store_failure_is_not_readable(personal_queue, monkeypatch):
    _, services, sid, _, _, _ = personal_queue
    def broken(*_args, **_kwargs):
        raise sqlite3.OperationalError('private task store path')
    monkeypatch.setattr(services['tasks'].task_repo, 'get_task_for_attempt', broken)
    with pytest.raises(QueueError) as caught:
        services['prompt_queue'].snapshot(sid, OWNER)
    assert caught.value.code == 'queue_not_found'


def test_personal_account_binding_mismatch_fails_closed(personal_queue, monkeypatch):
    _, services, sid, account, _, _ = personal_queue
    wrong = 'pa_' + 'f' * 32
    monkeypatch.setattr(services['sessions'], 'account_admission',
        lambda session, actor: {'machine_id': session['machine_id'],
            'session_id': session['session_id'], 'attempt_id': session['attempt_id'],
            'owner_id': actor, 'provider_account_id': wrong})
    with pytest.raises(Exception, match='queue_target_changed'):
        services['prompt_queue'].submit(sid, {'client_token': 'mismatch-q', 'text': 'private'}, OWNER)
    assert account != wrong


def test_provider_account_connection_must_be_same_active_transaction(personal_queue):
    _, services, _, account, _, _ = personal_queue
    repository = services['provider_accounts'].repository
    with sqlite3.connect(repository.db_path) as connection:
        with pytest.raises(ProviderAccountStoreError):
            repository.get(account, OWNER, connection=connection)
    foreign = sqlite3.connect(':memory:')
    try:
        foreign.execute('BEGIN')
        with pytest.raises(ProviderAccountStoreError):
            repository.get(account, OWNER, connection=foreign)
    finally:
        foreign.close()


def test_revoked_owner_can_recover_and_cancel_but_cannot_create(app, monkeypatch):
    client = app.test_client()
    prefix = f'/api/sessions/{SID}/prompt-queue'
    first = client.post(prefix + '/items', json={'client_token': 'recover-q', 'text': 'private'},
                        headers=_headers(OWNER))
    assert first.status_code == 202, first.json

    def revoked(_session, _actor):
        raise ApplicationError('provider_account_not_ready', '', 409)

    monkeypatch.setattr(app.extensions['fleet']['services']['sessions'],
                        '_check_personal_account', revoked)
    replay = client.post(prefix + '/items', json={'client_token': 'recover-q', 'text': 'private'},
                         headers=_headers(OWNER))
    # The queue item endpoint keeps its 202 transport status for idempotent
    # recovery; the response itself is the read-only replay receipt.
    assert replay.status_code == 202
    assert replay.json['replayed'] is True
    denied = client.post(prefix + '/items', json={'client_token': 'new-after-revoke', 'text': 'new'},
                         headers=_headers(OWNER))
    assert denied.status_code == 409
    assert denied.json['error'] == 'provider_account_not_ready'

    item = first.json['item']['item_id']
    cancelled = client.post(prefix + '/mutations', json={
        'request_id': 'cancel-after-revoke', 'expected_revision': first.json['revision'],
        'action': {'type': 'cancel', 'item_id': item}}, headers=_headers(OWNER))
    assert cancelled.status_code == 200, cancelled.json
    assert cancelled.json['snapshot']['items'] == []


def test_promotion_rechecks_personal_account_before_command(app, monkeypatch):
    service = app.extensions['fleet']['services']['prompt_queue']
    service.submit(SID, {'client_token': 'race-q', 'text': 'race'}, OWNER)
    calls = {'count': 0}
    original = app.extensions['fleet']['services']['sessions']._check_personal_account

    def race(row, actor):
        calls['count'] += 1
        if calls['count'] >= 2:
            raise ApplicationError('provider_account_not_ready', '', 409)
        return original(row, actor)

    monkeypatch.setattr(app.extensions['fleet']['services']['sessions'],
                        '_check_personal_account', race)
    summary = PromptQueueDispatcher(service, dispatch_enabled=True).tick()
    assert summary.promoted == 0
    assert summary.errors == 1
    assert not app.extensions['fleet']['services']['supervisor'].poll('m1')
    monkeypatch.setattr(app.extensions['fleet']['services']['sessions'],
                        '_check_personal_account', original)
    assert service.snapshot(SID, OWNER)['items'][0]['state'] == 'pending'

