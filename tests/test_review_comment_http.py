"""Review transport rejects ambiguous inputs before any source or writer call."""
from types import SimpleNamespace

from flask import Flask
import pytest

from hub.http.errors import attach_request_id, register_error_handlers
from hub.http.review_comment_routes import bp


SID = 'runner_review'
CID = 'command_review'
BASE = f'/api/sessions/{SID}/results/{CID}'
COMMENT = 'rc_'+'a'*32
CREATE = {'client_token': 'create-1', 'result_digest': 'a'*64,
    'file_key': 'rf_'+'b'*32, 'hunk_digest': 'c'*64, 'side': 'new',
    'start_line': 1, 'end_line': 1, 'body': '<script>plain text</script>'}
EDIT = {'client_token': 'edit-1', 'expected_revision': '1', 'body': 'new text'}
DELIVER = {'client_token': 'deliver-1', 'comments': [{'comment_id': COMMENT, 'revision': '1'}]}


@pytest.fixture
def transport():
    app = Flask(__name__)
    app.config.update(DEV_OPERATOR='owner', SUPERVISOR_CREDENTIALS={'m1': 'secret'})
    calls = []

    def record(kind):
        def invoke(*args):
            calls.append((kind, args))
            return {'kind': kind}
        return invoke

    service = SimpleNamespace(**{name: record(name) for name in
        ('files', 'list', 'create', 'edit', 'deliver', 'lookup')})
    app.extensions['fleet'] = {'services': {'review_comments': service}}
    app.before_request(attach_request_id)
    app.register_blueprint(bp)
    register_error_handlers(app)
    return app, calls


@pytest.mark.parametrize('method,suffix,body,kind,status', [
    ('get', '/files', None, 'files', 200),
    ('get', '/comments', None, 'list', 200),
    ('post', '/comments', CREATE, 'create', 201),
    ('post', '/comments/'+COMMENT, EDIT, 'edit', 200),
    ('post', '/comments/deliver', DELIVER, 'deliver', 202),
    ('post', '/comments/operations/lookup', {'client_token': 'lookup-1'}, 'lookup', 200),
])
def test_exact_route_forwards_operator_and_original_scope(transport, method, suffix, body, kind, status):
    app, calls = transport
    response = getattr(app.test_client(), method)(BASE+suffix, json=body)
    assert response.status_code == status, response.json
    assert response.headers['Cache-Control'] == 'no-store'
    assert response.json['kind'] == kind
    assert response.json['request_id']
    assert calls[0][0] == kind
    assert calls[0][1][:3] == ('owner', SID, CID)
    if kind == 'edit':
        assert calls[0][1][3:] == (COMMENT, body)
    elif body is not None:
        assert calls[0][1][3:] == (body,)


@pytest.mark.parametrize('suffix,body', [
    ('/comments', {**CREATE, 'path': '/tmp/forged'}),
    ('/comments', {**CREATE, 'start_line': True}),
    ('/comments', {**CREATE, 'body': ' '}),
    ('/comments', {**CREATE, 'end_line': 51}),
    ('/comments/'+COMMENT, {**EDIT, 'expected_revision': 1}),
    ('/comments/'+COMMENT, {**EDIT, 'expected_revision': '01'}),
    ('/comments/'+COMMENT, {**EDIT, 'native_turn_id': 'forged'}),
    ('/comments/deliver', {**DELIVER, 'comments': DELIVER['comments']*2}),
    ('/comments/deliver', {**DELIVER, 'comments': []}),
    ('/comments/operations/lookup', {'client_token': 'lookup', 'body': 'leak'}),
    ('/comments/operations/lookup', {'client_token': ''}),
])
def test_invalid_wire_never_enters_service(transport, suffix, body):
    app, calls = transport
    response = app.test_client().post(BASE+suffix, json=body)
    assert response.status_code == 400, response.json
    assert response.headers['Cache-Control'] == 'no-store'
    assert calls == []


@pytest.mark.parametrize('raw', [
    '{"client_token":"first","client_token":"second"}',
    '{"client_token":"ok","unexpected":{"x":1,"x":2}}',
    '{"client_token":NaN}', '[]', '{', '\ufeff{"client_token":"token"}',
])
def test_ambiguous_json_is_rejected_before_service(transport, raw):
    app, calls = transport
    response = app.test_client().post(BASE+'/comments/operations/lookup',
        data=raw.encode('utf-8'), content_type='application/json')
    assert response.status_code == 400, response.json
    assert response.headers['Cache-Control'] == 'no-store'
    assert calls == []


@pytest.mark.parametrize('suffix', ['/files', '/comments', '/comments/deliver',
    '/comments/operations/lookup', '/comments/'+COMMENT])
def test_all_paths_reject_queries(transport, suffix):
    app, calls = transport
    response = app.test_client().open(BASE+suffix+'?client_token=private',
        method='GET' if suffix in ('/files', '/comments') else 'POST', json=CREATE)
    assert response.status_code == 400
    assert response.headers['Cache-Control'] == 'no-store'
    assert calls == []


@pytest.mark.parametrize('headers', [{'X-Supervisor-Credential': 'm1:secret'},
    {'X-Runner-Credential': 'm1:secret'}, {'Origin': 'https://foreign.example'}])
def test_foreign_auth_and_origin_never_enter_service(transport, headers):
    app, calls = transport
    response = app.test_client().post(BASE+'/comments', json=CREATE, headers=headers)
    assert response.status_code in (401, 403)
    assert response.headers['Cache-Control'] == 'no-store'
    assert calls == []


def test_missing_operator_and_internal_errors_are_private(transport):
    app, calls = transport
    app.config['DEV_OPERATOR'] = None
    response = app.test_client().get(BASE+'/files')
    assert response.status_code == 401
    assert response.headers['Cache-Control'] == 'no-store'
    assert calls == []


def test_domain_error_has_bounded_contract(transport):
    from hub.domain.review_comments import ReviewCommentError
    app, _ = transport

    def fail(*_args):
        raise ReviewCommentError('review_revision_conflict', 409)

    app.extensions['fleet']['services']['review_comments'].edit = fail
    response = app.test_client().post(BASE+'/comments/'+COMMENT, json=EDIT)
    assert response.status_code == 409
    assert response.json['error'] == 'review_revision_conflict'
    assert response.headers['Cache-Control'] == 'no-store'
