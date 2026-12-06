"""Default-off review assembly uses explicit migration and original stores."""
from dataclasses import replace
import json
import sqlite3

import pytest

from hub.bootstrap import create_app
from hub.domain.review_comments import ReviewCommentError
from hub.infrastructure.review_comment_repository import ReviewCommentRepository
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
from tests.test_native_control_http import configuration, original_store, seed_source, SID, OWNER
from tests.test_result_review import result
from tests.test_prompt_queue_service import observation


CID = 'cmd_review_http'
BASE = f'/api/sessions/{SID}/results/{CID}'
GATES = ('result_review_enabled', 'result_review_migrations_enabled')
PATCH = 'diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-old\n+new\n'


def enabled(root, **changes):
    original_store(root)
    return create_app(configuration(root, result_review_enabled=True,
        result_review_migrations_enabled=True, **changes))


def seed_result(app):
    seed_source(app)
    config = app.extensions['fleet']['config']
    with sqlite3.connect(config.supervisor_command_db) as conn:
        conn.execute('INSERT INTO supervisor_commands(command_id,machine_id,session_id,attempt_id,'
            'action,nonce,wire_json,issued_s,expires_s,status,dispatched_s) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (CID, 'm1', SID, 'a1', 'append_user_turn', 'review-http-nonce', '{}',
             1, 2000, 'succeeded', 1))
    app.extensions['fleet']['services']['continuation_results'].repository.put(
        'm1', result(session_id=SID, command_id=CID, diff_patch=PATCH))


def test_both_review_gates_default_off_and_no_ledger_is_added(tmp_path):
    config = configuration(tmp_path)
    assert all(getattr(config, gate) is False for gate in GATES)
    app = create_app(config)
    assert app.config['RESULT_REVIEW_ENABLED'] is False
    assert 'review_comments' not in app.extensions['fleet']['services']
    with sqlite3.connect(config.supervisor_command_db) as conn:
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'review_comment%'").fetchall()
    for method, suffix in [('get', '/files'), ('get', '/comments'),
            ('post', '/comments'), ('post', '/comments/operations/lookup')]:
        response = getattr(app.test_client(), method)(BASE+suffix)
        assert response.status_code == 404
        assert response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('gate', GATES)
@pytest.mark.parametrize('bad', [1, 'true', None])
def test_review_gates_are_strict_before_io(tmp_path, gate, bad):
    with pytest.raises(ValueError, match='review gate'):
        configuration(tmp_path, **{gate: bad})
    with pytest.raises(ValueError, match='review gate'):
        create_app(replace(configuration(tmp_path), **{gate: bad}))
    assert not (tmp_path/'var').exists()


def test_api_only_requires_preexisting_migrated_command_store(tmp_path):
    config = configuration(tmp_path, result_review_enabled=True)
    with pytest.raises(ReviewCommentError):
        create_app(config)
    assert not (tmp_path/'var').exists()
    path = original_store(tmp_path)
    with pytest.raises(ReviewCommentError):
        create_app(config)
    with sqlite3.connect(path) as conn:
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'review_comment%'").fetchall()
    assert not config.session_db.exists()


def test_migration_only_does_not_enable_review_routes(tmp_path):
    path = original_store(tmp_path)
    config = configuration(tmp_path, result_review_migrations_enabled=True,
        supervisor_enabled=False, session_repositories_enabled=False)
    app = create_app(config)
    assert 'review_comments' not in app.extensions['fleet']['services']
    assert app.config['RESULT_REVIEW_ENABLED'] is False
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT value FROM supervisor_meta WHERE key='review_comment_schema'").fetchone() == ('1',)
    manifests = list((config.state_dir/'result-review-migrations').glob('*/manifest.json'))
    assert len(manifests) == 1
    manifest = json.loads(manifests[0].read_text())
    assert manifest['schema'] == 'review_comment_v1'
    with sqlite3.connect(manifests[0].parent/'commands.db') as conn:
        assert conn.execute("SELECT value FROM supervisor_meta WHERE key='review_comment_schema'").fetchone() is None
    assert app.test_client().get(BASE+'/files').status_code == 404


def test_explicit_original_store_path_is_honored(tmp_path):
    path = tmp_path/'authority'/'original.db'
    SupervisorCommandRepository(path).init()
    app = create_app(configuration(tmp_path, supervisor_enabled=False,
        session_repositories_enabled=False, result_review_migrations_enabled=True,
        supervisor_command_db=path))
    assert app.config['RESULT_REVIEW_ENABLED'] is False
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT value FROM supervisor_meta WHERE key='review_comment_schema'").fetchone() == ('1',)
    assert not (tmp_path/'var'/'supervisor'/'commands.db').exists()


@pytest.mark.parametrize('missing', ['supervisor', 'sessions', 'key'])
def test_enabled_dependency_failure_precedes_migration(tmp_path, missing):
    changes = {'supervisor': {'supervisor_enabled': False},
        'sessions': {'session_repositories_enabled': False},
        'key': {'session_encryption_raw': None}}[missing]
    path = original_store(tmp_path)
    with pytest.raises((ValueError, ReviewCommentError)):
        create_app(configuration(tmp_path, result_review_enabled=True,
            result_review_migrations_enabled=True, **changes))
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT value FROM supervisor_meta WHERE key='review_comment_schema'").fetchone() is None
    assert not (tmp_path/'var'/'sessions').exists()


def test_real_app_files_create_edit_list_and_metadata_recovery(tmp_path, monkeypatch):
    app = enabled(tmp_path)
    seed_result(app)
    client = app.test_client()
    files = client.get(BASE+'/files')
    assert files.status_code == 200, files.json
    assert files.headers['Cache-Control'] == 'no-store'
    view = files.json
    file = view['files'][0]
    raw = {'client_token': 'comment-create', 'result_digest': view['result_digest'],
        'file_key': file['file_key'], 'hunk_digest': file['hunks'][0]['hunk_digest'],
        'side': 'new', 'start_line': 1, 'end_line': 1, 'body': 'Fix this branch'}
    saved = client.post(BASE+'/comments', json=raw)
    assert saved.status_code == 201, saved.json
    comment = saved.json['comment']
    assert comment['body'] == 'Fix this branch' and comment['quoted_text'] == 'new'
    assert comment['reason_code'] == 'review_target_unverified'
    assert client.post(BASE+'/comments', json=raw).json['replayed'] is True
    changed = client.post(BASE+'/comments/'+comment['comment_id'], json={
        'client_token': 'comment-edit', 'expected_revision': '1', 'body': 'Use a guard'})
    assert changed.status_code == 200, changed.json
    assert changed.json['comment']['revision'] == '2'
    listed = client.get(BASE+'/comments')
    assert listed.status_code == 200 and listed.json['comments'][0]['body'] == 'Use a guard'
    # Operation recovery keeps source authorization and original metadata but
    # never needs the result store, queue service, body key or writable reader.
    service = app.extensions['fleet']['services']['review_comments']
    service.repository = ReviewCommentRepository(service.repository.db_path, key=None)
    monkeypatch.setattr(service.results, 'snapshot', lambda *_: pytest.fail('lookup hydrated result'))
    monkeypatch.setattr(SupervisorCommandRepository, '_connect', lambda *_: pytest.fail('lookup wrote store'))
    recovered = client.post(BASE+'/comments/operations/lookup', json={'client_token': 'comment-create'})
    assert recovered.status_code == 200, recovered.json
    assert recovered.json['operation']['comment_id'] == comment['comment_id']
    assert recovered.json['operation']['revision'] == '1'
    assert 'Fix this branch' not in json.dumps(recovered.json)


def test_source_authorization_is_shared_with_review_reads(tmp_path):
    app = enabled(tmp_path)
    seed_result(app)
    app.extensions['fleet']['services']['review_comments'].authorize = lambda actor: actor != OWNER
    response = app.test_client().get(BASE+'/files')
    assert response.status_code == 404
    assert response.headers['Cache-Control'] == 'no-store'


def test_real_app_explicit_delivery_creates_only_one_original_queue_item(tmp_path):
    app = enabled(tmp_path, prompt_queue_enabled=True)
    seed_result(app)
    services = app.extensions['fleet']['services']
    services['sessions'].session_repo.set_capabilities(SID, ['native_resume'])
    services['prompt_queue'].ingest_observations('m1', [
        {**observation('busy'), 'session_id': SID, 'process_group_id': 'group1'}])
    client = app.test_client()
    view = client.get(BASE+'/files').json
    file = view['files'][0]
    first = client.post(BASE+'/comments', json={'client_token': 'review-create',
        'result_digest': view['result_digest'], 'file_key': file['file_key'],
        'hunk_digest': file['hunks'][0]['hunk_digest'], 'side': 'new',
        'start_line': 1, 'end_line': 1, 'body': 'Fix this branch'})
    assert first.status_code == 201, first.json
    comment = first.json['comment']
    assert comment['reason_code'] == ''
    raw = {'client_token': 'review-deliver', 'comments': [
        {'comment_id': comment['comment_id'], 'revision': '1'}]}
    sent = client.post(BASE+'/comments/deliver', json=raw)
    assert sent.status_code == 202, sent.json
    assert sent.json['queue']['state'] == 'pending'
    assert sent.json['delivery']['item_id'] == sent.json['queue']['item_id']
    assert 'body' not in sent.json and 'Fix this branch' not in json.dumps(sent.json)
    assert client.post(BASE+'/comments/deliver', json=raw).json['replayed'] is True
    found = client.post(BASE+'/comments/operations/lookup',
        json={'client_token': 'review-deliver'})
    assert found.status_code == 200, found.json
    assert found.json['operation']['item_id'] == sent.json['queue']['item_id']
    with sqlite3.connect(services['review_comments'].repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM prompt_queue_items').fetchone() == (1,)
        assert conn.execute('SELECT count(*) FROM review_comment_delivery_members').fetchone() == (1,)
        # Saving feedback never creates an append command; original result
        # command is the only command until the separate queue dispatcher acts.
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone() == (1,)


def test_personal_account_cannot_enter_native_review_surface(tmp_path):
    app = enabled(tmp_path, accounts={'enabled': True, 'origin': 'http://localhost',
                                    'registration': 'open'})
    seed_result(app)
    accounts, messages = app.extensions['accounts'], []
    accounts.issue_code('user@example.test', 'register', 'open', lambda *args: messages.append(args))
    accounts.complete_code('user@example.test', 'register', messages[-1][2],
                           'test-password-123!', registration='open')
    token, _ = accounts.login('user@example.test', 'test-password-123!')
    client = app.test_client()
    client.set_cookie('fleet_session', token)
    for method, suffix in [('get', '/files'), ('get', '/comments'),
            ('post', '/comments'), ('post', '/comments/operations/lookup')]:
        response = getattr(client, method)(BASE+suffix, json={'client_token': 'private'},
            headers={'Origin': 'http://localhost'})
        assert response.status_code == 403, response.json
        assert response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('kind', ['future', 'partial'])
def test_unknown_review_schema_is_rejected_before_source_startup(tmp_path, kind):
    path = original_store(tmp_path)
    repo = ReviewCommentRepository(path, key=b'r'*32)
    repo.migrate(enabled=True, backup_root=tmp_path/'backup')
    with sqlite3.connect(path) as conn:
        if kind == 'future':
            conn.execute("UPDATE supervisor_meta SET value='2' WHERE key='review_comment_schema'")
        else:
            conn.execute('DROP INDEX idx_review_comment_result')
    before = path.read_bytes()
    config = configuration(tmp_path, result_review_enabled=True)
    with pytest.raises(ReviewCommentError, match='review_unavailable'):
        create_app(config)
    assert not config.session_db.exists()
    assert path.read_bytes() == before
