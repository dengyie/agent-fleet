"""W5 keeps public DTOs opaque and rechecks source account authority."""
import json

import pytest

from hub.application.muse_service import MuseService
from hub.domain.workbench import WorkbenchError
from hub.domain.workbench_muse import MuseWorkbenchTokenCodec
from hub.infrastructure.muse_repository import MuseRepository
from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.platform_db_workbench_muse import WorkbenchMuseRepository, migrate_platform_muse


class Remote:
    def __init__(self):
        self.calls = []
        self.pending = [{'approval_id': 'PRIVATE_APPROVAL', 'message_revision': 0, 'status': 'pending',
                         'scope': {'session_id': 'PRIVATE_SESSION'}}]
        self.events = [{'seq': 1, 'role': 'user', 'display_text': '  hi\n', 'session_id': 'PRIVATE_SESSION'},
                       {'seq': 2, 'role': 'assistant', 'event_name': 'delta.presentation',
                        'payload': {'kind': 'browser_task', 'data': {'title': 'Browser', 'step_count': 2,
                          'current_site': {'url': 'https://example.com/private'},
                          'latest_screenshot': {'url': 'sandbox://PRIVATE'}}}},
                       {'seq': 3, 'role': 'assistant', 'payload': {'credential': 'PRIVATE'}}]

    def request(self, method, path, params=None, **kwargs):
        self.calls.append((method, path, params, kwargs))
        if path == '/api/session/list':
            return {'sessions': [{'session_id': 'PRIVATE_SESSION', 'title': 'Public title'}]}
        if path == '/chat/history':
            return {'chat_events': self.events, 'has_more': True}
        if path == '/approvals':
            return {'pending_approvals': self.pending}
        return {'PRIVATE_RESULT': 'never public'}


@pytest.fixture
def service(tmp_path):
    from hub.application.workbench_muse_service import WorkbenchMuseService
    platform = PlatformRepository(tmp_path / 'platform.db')
    platform.init()
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    migrate_platform_muse(platform, enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'platform-backup')
    private = MuseRepository(tmp_path / 'private')
    private.import_login('owner', [{'name': 'hatch_sess', 'value': 'PRIVATE'}], 'a', 'Account A')
    private.import_login('owner', [{'name': 'hatch_sess', 'value': 'PRIVATE'}], 'b', 'Account B')
    private.migrate_workbench_receipts(enabled=True, backup_root=tmp_path / 'private-backup')
    remote = Remote()
    muse = MuseService(private, lambda _: remote)
    active = {'owner': True}
    result = WorkbenchMuseService(codec=MuseWorkbenchTokenCodec(b'x' * 32),
        repository=WorkbenchMuseRepository(platform.db_path), muse=muse,
        actor_authorized=lambda owner: active.get(owner) is True)
    yield result, remote, private, active
    muse.close()


def opened(service, account=0):
    core = service[0]
    ref = core.accounts('owner')['accounts'][account]['account_ref']
    page = core.refresh('owner', {'schema_version': 1, 'account_ref': ref, 'request_id': 'refresh-1-' + str(account)})
    return ref, page['catalog']['items'][0]['ref']['id']


def test_accounts_catalog_open_are_local_and_refresh_is_explicit_bounded(service):
    core, remote, _, _ = service
    account = core.accounts('owner')['accounts'][0]['account_ref']
    assert core.catalog('owner', account)['items'] == []
    assert remote.calls == []
    account, ref = opened(service)
    assert len(remote.calls) == 1
    page = core.catalog('owner', account, limit=16)
    assert page['source_status'] == 'partial'
    assert page['items'][0]['ref'] == {'kind': 'muse', 'id': ref}
    assert core.open('owner', ref) == {'schema_version': 1, 'ref': {'kind': 'muse', 'id': ref},
                                     'capabilities': {'read': True, 'message': True, 'control': True}}
    assert len(remote.calls) == 1
    assert 'PRIVATE' not in json.dumps(page)
    replay = core.refresh('owner', {'schema_version': 1, 'account_ref': account, 'request_id': 'refresh-1-0'})
    assert replay['generation'] == 1 and len(remote.calls) == 1


def test_account_revision_and_actor_cannot_rebind_same_upstream(service):
    core, _, private, active = service
    account, first = opened(service)
    _, second = opened(service, 1)
    assert first != second
    private.import_login('owner', [{'name': 'hatch_sess', 'value': 'NEW'}], 'a', 'Account A')
    with pytest.raises(Exception) as error:
        core.open('owner', first)
    assert error.value.status == 409
    with pytest.raises(Exception) as error:
        core.catalog('owner', account)
    assert error.value.status == 409
    active['owner'] = False
    with pytest.raises(WorkbenchError) as error:
        core.open('owner', second)
    assert error.value.status == 403


def test_history_and_approvals_public_projection_has_no_nested_source_identity(service):
    core, remote, _, _ = service
    _, ref = opened(service)
    history = core.history('owner', ref)
    assert history['ref'] == {'kind': 'muse', 'id': ref}
    assert len(history['events']) == 2
    assert history['events'][0]['text'] == '  hi\n'
    card = history['events'][1]['cards'][0]
    assert card['site_host'] == 'example.com' and card['step_count'] == 2
    assert history['source_status'] == 'partial'
    approvals = core.approvals('owner', ref)
    assert len(approvals['items']) == 1
    assert approvals['items'][0]['message_revision'] == '0'
    assert 'PRIVATE' not in json.dumps([history, approvals])
    assert [call[1] for call in remote.calls] == ['/api/session/list', '/chat/history', '/approvals']


def test_receipt_never_calls_source_network_and_rechecks_revision(service, monkeypatch):
    core, remote, private, _ = service
    _, ref = opened(service)
    remote.calls.clear()
    monkeypatch.setattr(remote, 'request', lambda *a, **k: pytest.fail('receipt network'))
    from hub.infrastructure.muse_workbench_receipts import MuseReceiptBinding
    from hub.domain.workbench_muse import operation_digest
    import hashlib
    digest = operation_digest(ref, 'muse_send_v1', 'token', {'text': 'hello'})
    token = hashlib.sha256(b'token').hexdigest()
    bound = core.codec.decode_ref('owner', 'muse', ref)
    proof = MuseReceiptBinding(bound, 'muse_send_v1', token, digest)
    private.claim('owner', 'source', 'send', {'message': 'hello'}, 'a', '1', workbench_receipt_binding=proof)
    private.finish('owner', 'source', 'confirmed', {'PRIVATE': 'result'}, 'a', 1)
    receipt = core.receipt('owner', ref, protocol='muse_send_v1', token_digest=token, payload_digest=digest)
    assert receipt['state'] == receipt['recovery_state'] == 'confirmed'
    assert receipt['proof']['digest'] == digest and receipt['ref'] == ref
    assert 'PRIVATE' not in json.dumps(receipt)


@pytest.mark.parametrize('visibility', ['hidden', 'internal', False, {'private': True}])
def test_hidden_event_and_hidden_payload_never_project_public_text_or_cards(service, visibility):
    core, remote, _, _ = service
    _, ref = opened(service)
    remote.events = [{'seq': 1, 'role': 'assistant', 'display_text': 'PRIVATE', 'visibility': visibility},
        {'seq': 2, 'role': 'assistant', 'display_text': 'PRIVATE', 'payload': {'visibility': visibility}},
        {'seq': 3, 'role': 'assistant', 'event_name': 'delta.presentation',
         'payload': {'visibility': visibility, 'kind': 'browser_task', 'data': {'title': 'PRIVATE'}}}]
    response = core.history('owner', ref)
    assert response['events'] == []
    assert 'PRIVATE' not in json.dumps(response)


def test_live_operations_with_missing_key_never_enter_lazy_initializer(service, monkeypatch):
    core, remote, private, _ = service
    account, ref = opened(service)
    key = private.directory / 'credentials.key'
    key.rename(private.directory / 'key.saved')
    monkeypatch.setattr(private, '_connect', lambda: pytest.fail('live path initialized missing credentials'))
    for operation in (lambda: core.history('owner', ref), lambda: core.approvals('owner', ref),
                      lambda: core.refresh('owner', {'schema_version': 1, 'account_ref': account, 'request_id': 'refresh-missing'}),
                      lambda: core.mutate('owner', ref, 'muse_send_v1',
                                         {'schema_version': 1, 'request_id': 'token', 'text': 'hello'})):
        with pytest.raises(Exception) as error:
            operation()
        assert error.value.status == 503
    assert core.open('owner', ref)['ref']['id'] == ref
    assert core.catalog('owner', account)['items']
    assert not key.exists() and len(remote.calls) == 1
