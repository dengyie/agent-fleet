"""Real-store evidence for versioned review comments and atomic backsend."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import sqlite3
from types import SimpleNamespace

import pytest

from fleet_core.prompt_queue import QueueError
from hub.application.review_comment_service import ReviewCommentService
from hub.domain.review_comments import BODY_RETENTION_S, ReviewCommentError
from hub.domain.result_review import parse_result_review
from hub.domain.prompt_queue import QueueScope, target_digest_from_session
from hub.infrastructure.continuation_result_repository import ContinuationResultRepository
from hub.infrastructure.prompt_queue_repository import PromptQueueRepository
from hub.infrastructure.review_comment_repository import ReviewCommentRepository
from hub.infrastructure.review_result_reader import ReviewResultReader
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
from tests.test_result_review import result


SID, CID, KEY = 'runner_review_one', 'cmd_review_one', bytes(range(32))
PATCH = ('diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n'
         '@@ -1 +1 @@\n-old\n+new\n')


@pytest.fixture
def review(tmp_path):
    clock = [1000.]
    path = tmp_path / 'commands.db'
    SupervisorCommandRepository(path).init()
    with sqlite3.connect(path) as conn:
        conn.execute('INSERT INTO supervisor_commands(command_id,machine_id,session_id,attempt_id,'
            'action,nonce,wire_json,issued_s,expires_s,status,dispatched_s) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
            (CID, 'm1', SID, 'a1', 'append_user_turn', 'n1', '{}', 1, 2000, 'succeeded', 1))
    comments = ReviewCommentRepository(path, key=KEY, clock=lambda: clock[0])
    comments.migrate(enabled=True, backup_root=tmp_path / 'backup')
    original = ContinuationResultRepository(tmp_path / 'results.db')
    original.init()
    original.put('m1', result(session_id=SID, command_id=CID, diff_patch=PATCH))
    reader = ReviewResultReader(original.db_path)
    queue = PromptQueueRepository(path, key=KEY, clock=lambda: clock[0])
    queue.init()
    row = {'session_id': SID, 'machine_id': 'm1', 'attempt_id': 'a1',
           'process_group_id': 'g1', 'managed': 1, 'native_identity_state': 'verified',
           'provider_account_id': 'pa_' + 'a' * 32,
           'workspace_registration_identity': 'b' * 64, 'native_binding_revision': 'c' * 64}
    state = {'row': row, 'active': True, 'queue': True,
             'queue_scope': QueueScope('owner', SID, 'm1', 'a1',
                 target_digest_from_session(row), True, True, '', True)}

    def source(session_id, actor):
        if not state['active'] or actor != 'owner' or session_id != SID:
            raise ReviewCommentError('review_not_found', 404)
        return dict(state['row'])

    def queue_context(session_id, actor, *, connection=None):
        return dict(state['row']), state['queue_scope']

    service = ReviewCommentService(comments, SimpleNamespace(inbox_read_context=source), reader,
        authorize=lambda actor: state['active'] and actor == 'owner',
        prompt_queue=SimpleNamespace(repository=queue, read_context=queue_context))
    view = parse_result_review(reader.get(SID, CID))
    return service, state, clock, view


def create(service, view, token='create-1', body='Fix this branch'):
    file = view.files[0]
    return service.create('owner', SID, CID, {'client_token': token,
        'result_digest': view.result_digest, 'file_key': file.file_key,
        'hunk_digest': file.hunks[0].hunk_digest, 'side': 'new',
        'start_line': 1, 'end_line': 1, 'body': body})


def edit(service, comment, token='edit-1', body='Use a guard'):
    return service.edit('owner', SID, CID, comment['comment_id'], {
        'client_token': token, 'expected_revision': comment['revision'], 'body': body})


def deliver(service, *comments, token='deliver-1'):
    return service.deliver('owner', SID, CID, {'client_token': token,
        'comments': [{key: comment[key] for key in ('comment_id', 'revision')}
                     for comment in comments]})


def test_same_create_token_concurrency_has_one_comment_and_body_is_encrypted(review):
    service, _, _, view = review
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: create(service, view), range(6)))
    assert len({item['comment']['comment_id'] for item in results}) == 1
    assert sum(not item['replayed'] for item in results) == 1
    comment = results[0]['comment']
    assert comment['revision'] == '1' and comment['state'] == 'draft'
    assert comment['body'] == 'Fix this branch' and comment['quoted_text'] == 'new'
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM review_comments').fetchone() == (1,)
        assert b'Fix this branch' not in conn.execute('SELECT payload_cipher FROM review_comment_revisions').fetchone()[0]
    with pytest.raises(ReviewCommentError, match='idempotency_conflict'):
        create(service, view, body='different')


def test_edit_cas_and_sent_revision_remain_immutable(review):
    service, _, _, view = review
    first = create(service, view)['comment']
    sent = deliver(service, first)
    second = edit(service, first)['comment']
    assert second['revision'] == '2' and second['state'] == 'draft'
    with pytest.raises(ReviewCommentError, match='review_changed'):
        edit(service, first, token='stale-edit')
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT revision FROM review_comment_delivery_members').fetchall() == [(1,)]
    assert deliver(service, first)['delivery']['delivery_id'] == sent['delivery']['delivery_id']


def test_distinct_delivery_tokens_cannot_send_same_revision_twice(review):
    service, _, _, view = review
    first = create(service, view)['comment']

    def send(token):
        try:
            return deliver(service, first, token=token)
        except ReviewCommentError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        out = list(pool.map(send, ['delivery-a', 'delivery-b']))
    assert sum(isinstance(item, dict) for item in out) == 1
    assert 'review_already_delivered' in out
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM prompt_queue_items').fetchone() == (1,)


def test_delivery_failure_rolls_back_original_queue_and_associations(review, monkeypatch):
    service, _, _, view = review
    first = create(service, view)['comment']
    monkeypatch.setattr(service.repository, '_associate',
                        lambda *_: (_ for _ in ()).throw(RuntimeError('association failed')))
    with pytest.raises(RuntimeError, match='association failed'):
        deliver(service, first)
    with sqlite3.connect(service.repository.db_path) as conn:
        for name in ('prompt_queue_items', 'prompt_queue_rate_windows', 'prompt_queue_events',
                     'review_comment_deliveries', 'review_comment_delivery_members'):
            assert conn.execute('SELECT count(*) FROM ' + name).fetchone() == (0,)


def test_lookup_only_metadata_survives_key_and_body_loss(review, monkeypatch):
    service, _, _, view = review
    first = create(service, view)['comment']
    sent = deliver(service, first)
    with sqlite3.connect(service.repository.db_path) as conn:
        conn.execute('UPDATE review_comment_revisions SET payload_cipher=NULL')
    service.repository = ReviewCommentRepository(service.repository.db_path, key=None)
    service.prompt_queue = None
    monkeypatch.setattr(service.results, 'get', lambda *_: pytest.fail('lookup hydrated result'))
    monkeypatch.setattr(SupervisorCommandRepository, '_connect',
                        lambda *_: pytest.fail('lookup opened writable store'))
    found = service.lookup('owner', SID, CID, {'client_token': 'deliver-1'})
    assert found['operation']['kind'] == 'deliver'
    assert found['operation']['item_id'] == sent['delivery']['item_id']
    assert 'body' not in json.dumps(found) and 'Fix this branch' not in json.dumps(found)


@pytest.mark.parametrize('body', ['', ' ', 'x' * 2001, '\x00bad', '\ud800', '😀' * 2001])
def test_comment_body_is_bounded_before_source_reads(review, monkeypatch, body):
    service, _, _, view = review
    monkeypatch.setattr(service.sessions, 'inbox_read_context', lambda *_: pytest.fail('invalid body read source'))
    with pytest.raises(ReviewCommentError, match='invalid_review_body'):
        create(service, view, body=body)


@pytest.mark.parametrize('extra', ['path', 'quote', 'quoted_text_digest', 'item_id', 'machine_id'])
def test_create_rejects_extra_client_authority(review, extra):
    service, _, _, view = review
    file = view.files[0]
    raw = {'client_token': 'create-1', 'result_digest': view.result_digest, 'file_key': file.file_key,
        'hunk_digest': file.hunks[0].hunk_digest, 'side': 'new', 'start_line': 1, 'end_line': 1,
        'body': 'fix', extra: 'forged'}
    with pytest.raises(ReviewCommentError, match='invalid_payload'):
        service.create('owner', SID, CID, raw)


def test_no_queue_saves_but_never_later_rebinds_comment_target(review):
    service, _, _, view = review
    queue = service.prompt_queue
    service.prompt_queue = None
    comment = create(service, view)['comment']
    assert comment['reason_code'] == 'review_target_unverified'
    service.prompt_queue = queue
    with pytest.raises(ReviewCommentError, match='review_target_unverified'):
        deliver(service, comment)


def test_queue_capability_off_still_saves_verified_target(review):
    service, state, _, view = review
    state['queue_scope'] = replace(state['queue_scope'], can_enqueue=False, reason_code='queue_unsupported')
    comment = create(service, view)['comment']
    assert comment['state'] == 'draft' and comment['reason_code'] == ''
    with pytest.raises(QueueError, match='queue_unsupported'):
        deliver(service, comment)


@pytest.mark.parametrize('field', ['machine_id', 'attempt_id', 'process_group_id',
                                  'provider_account_id', 'workspace_registration_identity'])
def test_changed_current_source_cannot_edit_deliver_or_recover_other_target(review, field):
    service, state, _, view = review
    comment = create(service, view)['comment']
    state['row'][field] = 'changed'
    for action in (lambda: edit(service, comment), lambda: deliver(service, comment),
                   lambda: service.lookup('owner', SID, CID, {'client_token': 'create-1'})):
        with pytest.raises(ReviewCommentError):
            action()


def test_changed_current_queue_target_is_not_original_comment_authority(review):
    service, state, _, view = review
    comment = create(service, view)['comment']
    state['queue_scope'] = replace(state['queue_scope'], target_digest='f' * 64)
    with pytest.raises(ReviewCommentError, match='review_target_changed'):
        deliver(service, comment)


def test_original_command_and_result_scope_are_verified(review):
    service, _, _, view = review
    with sqlite3.connect(service.repository.db_path) as conn:
        conn.execute("UPDATE supervisor_commands SET attempt_id='other'")
    with pytest.raises(ReviewCommentError, match='review_not_found'):
        create(service, view)


def test_saved_result_digest_and_selection_cannot_be_forged(review):
    service, _, _, view = review
    forged = replace(view, result_digest='f' * 64)
    with pytest.raises(ReviewCommentError, match='review_result_changed'):
        create(service, forged)
    with pytest.raises(ReviewCommentError, match='invalid_review_selection'):
        create(service, replace(view, files=(replace(view.files[0], file_key='rf_' + '0' * 32),)))


@pytest.mark.parametrize('change', ['cipher', 'aad', 'missing', 'expired'])
def test_payload_corruption_and_retention_never_queue_a_repair(review, change):
    service, _, clock, view = review
    comment = create(service, view)['comment']
    with sqlite3.connect(service.repository.db_path) as conn:
        if change == 'cipher':
            conn.execute('UPDATE review_comment_revisions SET payload_cipher=?', (b'x' * 28,))
        elif change == 'aad':
            conn.execute("UPDATE review_comment_revisions SET body_digest=?", ('f' * 64,))
        elif change == 'missing':
            conn.execute('UPDATE review_comment_revisions SET payload_cipher=NULL')
        else:
            clock[0] += 7 * 86400
    assert service.list('owner', SID, CID)['comments'][0]['state'] == 'body_unavailable'
    with pytest.raises(ReviewCommentError, match='review_body_unavailable'):
        deliver(service, comment)
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM prompt_queue_items').fetchone() == (0,)


def test_delivery_combined_bound_is_not_silent_truncation(review):
    service, _, _, view = review
    comments = [create(service, view, token=f'create-{i}', body='x' * 1100)['comment'] for i in range(2)]
    with pytest.raises(ReviewCommentError, match='review_delivery_too_large'):
        deliver(service, *comments)
    assert all(comment['state'] == 'draft' for comment in service.list('owner', SID, CID)['comments'])


def test_50_unsent_latest_revisions_is_capacity_and_sent_edit_is_new_draft(review):
    service, _, _, view = review
    comments = [create(service, view, token=f'create-{i}', body=f'fix-{i}')['comment'] for i in range(50)]
    with pytest.raises(ReviewCommentError, match='review_capacity'):
        create(service, view, token='overflow')
    deliver(service, comments[0])
    create(service, view, token='now-one-slot')
    with pytest.raises(ReviewCommentError, match='review_capacity'):
        edit(service, comments[0])
    # Editing an existing unsent latest revision does not consume a slot.
    assert edit(service, comments[1])['comment']['revision'] == '2'


@pytest.mark.parametrize('failure', ['insert', 'audit'])
def test_queue_insert_or_audit_failure_rolls_back_everything(review, monkeypatch, failure):
    service, _, _, view = review
    comment = create(service, view)['comment']
    queue = service.prompt_queue.repository
    if failure == 'insert':
        monkeypatch.setattr(queue, '_submit_in_transaction',
            lambda *_args, **_kwargs: (_ for _ in ()).throw(QueueError('queue_unavailable', 503)))
        expected = QueueError
    else:
        original = queue._event

        def fail_event(conn, scope, item, kind, *args, **kwargs):
            if kind == 'review_comment_delivery':
                raise RuntimeError('audit failed')
            return original(conn, scope, item, kind, *args, **kwargs)

        monkeypatch.setattr(queue, '_event', fail_event)
        expected = RuntimeError
    with pytest.raises(expected):
        deliver(service, comment)
    with sqlite3.connect(service.repository.db_path) as conn:
        for name in ('prompt_queue_items', 'prompt_queue_sessions', 'prompt_queue_events',
                     'prompt_queue_rate_windows', 'review_comment_deliveries', 'review_comment_delivery_members'):
            assert conn.execute('SELECT count(*) FROM ' + name).fetchone() == (0,)


def test_lookup_metadata_sql_never_reads_bodies_or_result_store(review, monkeypatch):
    service, _, _, view = review
    comment = create(service, view)['comment']
    deliver(service, comment)
    original = service.repository._connect

    def guarded(*, read_only):
        assert read_only
        conn = original(read_only=read_only)

        def deny(action, table, column, _database, _trigger):
            if action == sqlite3.SQLITE_READ and (table in {'review_comment_revisions', 'prompt_queue_events', 'supervisor_audit'}
                    or column in {'body_cipher', 'payload_cipher', 'wire_json'}):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn.set_authorizer(deny)
        return conn

    monkeypatch.setattr(service.repository, '_connect', guarded)
    monkeypatch.setattr(service.results, 'snapshot', lambda *_: pytest.fail('lookup read result body'))
    for token in ('create-1', 'deliver-1'):
        assert service.lookup('owner', SID, CID, {'client_token': token})['replayed'] is True
    with pytest.raises(ReviewCommentError, match='review_not_found'):
        service.lookup('owner', SID, CID, {'client_token': 'missing'})
    with pytest.raises(ReviewCommentError, match='review_not_found'):
        service.lookup('other', SID, CID, {'client_token': 'create-1'})


def test_explicit_migration_requires_original_store_key_backup_and_does_not_repair(tmp_path):
    path = tmp_path / 'commands.db'
    repo = ReviewCommentRepository(path, key=KEY)
    assert repo.migrate() is False and not path.exists()
    with pytest.raises(ReviewCommentError, match='review_unavailable'):
        repo.migrate(enabled=True, backup_root=tmp_path / 'backup')
    SupervisorCommandRepository(path).init()
    with pytest.raises(ReviewCommentError, match='review_backup_required'):
        repo.migrate(enabled=True)
    with pytest.raises(ReviewCommentError, match='review_key_unavailable'):
        ReviewCommentRepository(path, key=None).migrate(enabled=True, backup_root=tmp_path / 'backup')
    assert repo.migrate(enabled=True, backup_root=tmp_path / 'backup') is True
    assert repo.migrate(enabled=True) is False
    manifest = json.loads((tmp_path / 'backup' / 'manifest.json').read_text())
    assert manifest['source'] == str(path.resolve()) and manifest['integrity_check'] == 'ok'
    with sqlite3.connect(tmp_path / 'backup' / 'commands.db') as conn:
        assert conn.execute("SELECT value FROM supervisor_meta WHERE key='review_comment_schema'").fetchone() is None


@pytest.mark.parametrize('change', ['future', 'index', 'table', 'trigger', 'weak'])
def test_future_partial_and_weakened_review_schema_fail_closed_without_repair(review, change):
    service, _, _, _ = review
    path = service.repository.db_path
    with sqlite3.connect(path) as conn:
        if change == 'future':
            conn.execute("UPDATE supervisor_meta SET value='2' WHERE key='review_comment_schema'")
        elif change == 'index':
            conn.execute('DROP INDEX idx_review_comment_result')
        elif change == 'table':
            conn.execute('CREATE TABLE review_comment_shadow(value TEXT)')
        elif change == 'trigger':
            conn.execute('CREATE TRIGGER shadow_review AFTER INSERT ON review_comments BEGIN SELECT 1; END')
        else:
            ddl = conn.execute("SELECT sql FROM sqlite_master WHERE name='review_comment_operations'").fetchone()[0]
            conn.execute('PRAGMA writable_schema=ON')
            conn.execute("UPDATE sqlite_master SET sql=? WHERE name='review_comment_operations'",
                         (ddl.replace("kind IN ('create','edit','deliver')", "kind IN ('create','edit','deliver','forged')"),))
            conn.execute('PRAGMA writable_schema=OFF')
        before = conn.execute("SELECT type,name,sql FROM sqlite_master WHERE name LIKE '%review%' ORDER BY name").fetchall()
    with pytest.raises(ReviewCommentError, match='review_unavailable'):
        service.repository.validate_read()
    with pytest.raises(ReviewCommentError, match='review_unavailable'):
        service.repository.migrate(enabled=True)
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT type,name,sql FROM sqlite_master WHERE name LIKE '%review%' ORDER BY name").fetchall() == before


def test_reader_is_original_mode_ro_and_never_calls_result_repository_connect(review, monkeypatch):
    service, _, _, view = review
    monkeypatch.setattr(ContinuationResultRepository, '_connect', lambda *_: pytest.fail('repairing source reader'))
    with sqlite3.connect(service.results.db_path) as conn:
        conn.execute("UPDATE continuation_results SET digest=?", ('f' * 64,))
    with pytest.raises(ReviewCommentError, match='review_result_unavailable'):
        create(service, view)


def test_explicit_body_purge_keeps_versions_operations_delivery_and_replay_without_key(review):
    service, _, clock, view = review
    first = create(service, view)['comment']
    sent = deliver(service, first)
    second = edit(service, first)['comment']
    path = service.repository.db_path
    tables = ('review_comments', 'review_comment_operations', 'review_comment_deliveries',
              'review_comment_delivery_members', 'prompt_queue_items', 'prompt_queue_events')
    with sqlite3.connect(path) as conn:
        before = {name: conn.execute('SELECT * FROM ' + name).fetchall() for name in tables}
        revisions = conn.execute('SELECT comment_id,revision,body_digest,created_s '
                                 'FROM review_comment_revisions ORDER BY revision').fetchall()
    clock[0] += BODY_RETENTION_S
    service.repository = ReviewCommentRepository(path, key=None, clock=lambda: clock[0])
    assert service.repository.purge_expired_bodies() == 2
    assert service.repository.purge_expired_bodies() == 0
    with sqlite3.connect(path) as conn:
        assert {name: conn.execute('SELECT * FROM ' + name).fetchall() for name in tables} == before
        assert conn.execute('SELECT comment_id,revision,body_digest,created_s '
                            'FROM review_comment_revisions ORDER BY revision').fetchall() == revisions
        assert conn.execute('SELECT payload_cipher FROM review_comment_revisions').fetchall() == [(None,), (None,)]
    replay_create = create(service, view)
    replay_edit = edit(service, first)
    replay_delivery = deliver(service, first)
    assert replay_create['replayed'] is replay_edit['replayed'] is replay_delivery['replayed'] is True
    assert replay_create['comment']['comment_id'] == first['comment_id']
    assert replay_create['comment']['revision'] == '1'
    assert replay_edit['comment']['revision'] == second['revision']
    assert replay_create['comment']['state'] == replay_edit['comment']['state'] == 'body_unavailable'
    assert replay_delivery['delivery'] == sent['delivery']
    assert service.lookup('owner', SID, CID, {'client_token': 'deliver-1'})['operation']['item_id'] == sent['delivery']['item_id']


def test_body_purge_has_deterministic_limit_and_expiry_boundary(review):
    service, _, clock, view = review
    for index in range(3):
        create(service, view, token=f'purge-{index}')
    clock[0] += BODY_RETENTION_S - 1
    assert service.repository.purge_expired_bodies(limit=2) == 0
    with sqlite3.connect(service.repository.db_path) as conn:
        expected = conn.execute('SELECT comment_id,revision FROM review_comment_revisions '
                                'ORDER BY created_s,comment_id,revision').fetchall()
    clock[0] += 1
    assert service.repository.purge_expired_bodies(limit=2) == 2
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT comment_id,revision FROM review_comment_revisions '
                            'WHERE payload_cipher IS NULL ORDER BY created_s,comment_id,revision').fetchall() == expected[:2]
    assert service.repository.purge_expired_bodies(limit=256) == 1
    assert service.repository.purge_expired_bodies(limit=1) == 0


@pytest.mark.parametrize('limit', [True, False, 0, -1, 257, 1.0, '1', None])
def test_body_purge_rejects_invalid_limits_before_opening_store(tmp_path, limit):
    path = tmp_path / 'never-created.db'
    with pytest.raises(ReviewCommentError, match='invalid_review_maintenance_limit'):
        ReviewCommentRepository(path, key=None).purge_expired_bodies(limit=limit)
    assert not path.exists()


def test_expired_list_and_lookup_never_purge_or_open_writer(review, monkeypatch):
    service, _, clock, view = review
    create(service, view)
    clock[0] += BODY_RETENTION_S
    original = service.repository._connect

    def only_read(*, read_only):
        assert read_only
        return original(read_only=True)

    monkeypatch.setattr(service.repository, '_connect', only_read)
    assert service.list('owner', SID, CID)['comments'][0]['state'] == 'body_unavailable'
    assert service.lookup('owner', SID, CID, {'client_token': 'create-1'})['replayed'] is True
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT payload_cipher IS NOT NULL FROM review_comment_revisions').fetchone() == (1,)


def test_body_purge_rejects_uninstalled_schema_without_installing_it(tmp_path):
    path = tmp_path / 'commands.db'
    SupervisorCommandRepository(path).init()
    with pytest.raises(ReviewCommentError, match='review_unavailable'):
        ReviewCommentRepository(path, key=None).purge_expired_bodies()
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'review_comment%'").fetchall() == []
