"""Typed directory contracts: authorization precedes bounded source reads."""
from dataclasses import FrozenInstanceError
import json

import pytest

from hub.domain.workbench import WorkbenchError, WorkbenchSessionRef, WorkbenchTokenCodec
from hub.application.workbench_service import WorkbenchService

ACTOR = 'owner@example.test'
OTHER = 'other@example.test'
KEY = b'k' * 32


class Platform:
    def __init__(self):
        self.calls = []
    def list_workbench_conversations(self, owner_id, **kwargs):
        self.calls.append((owner_id, kwargs))
        return {'items': [{'conversation_id': 'conv_fixture', 'title': 'Project review',
                          'latest_run_state': None, 'latest_run_at': None}],
                'snapshot_cursor': 12, 'next_before_cursor': 3, 'has_more': True}
    def get_workbench_conversation(self, owner_id, conversation_id):
        self.calls.append((owner_id, conversation_id))
        return {'conversation_id': conversation_id} if owner_id == ACTOR else None


class Sessions:
    def __init__(self): self.calls = []
    def list_session_page(self, **kwargs):
        self.calls.append(kwargs)
        return {'sessions': [{'session_id': 'sess_fixture', 'machine_id': 'node_fixture',
                    'native_title': 'Native review', 'current_state': 'unknown',
                    'agent_family': 'codex', 'allowed_actions': [],
                    'message_delivery': {'available': False}}],
                'next_cursor': None}
    def get_session(self, session_id):
        self.calls.append(session_id)
        return {'session': {'session_id': session_id}}


def service(**kwargs):
    return WorkbenchService(codec=WorkbenchTokenCodec(KEY), **kwargs)


def test_domain_ref_is_immutable():
    ref = WorkbenchSessionRef('platform', 'wb_ref_fixture')
    with pytest.raises(FrozenInstanceError): ref.kind = 'native'


def test_platform_strict_dto_and_owner_scope_unknown_activity():
    repo = Platform(); svc = service(platform=repo)
    page = svc.list_sessions(ACTOR, 'platform', 100, None)
    dto = page.to_dict()
    assert repo.calls[0][0] == ACTOR
    assert repo.calls[0][1]['limit'] == 50
    assert set(dto) == {'items', 'next_cursor', 'source_status', 'partial_sources'}
    row = dto['items'][0]
    assert set(row) == {'ref', 'display_name', 'project_ref', 'agent_family', 'node_ref',
        'node_display_name', 'activity_at', 'activity_state', 'capabilities',
        'waiting_reason', 'deep_link', 'source_status'}
    assert row['activity_state'] == 'unknown' and row['activity_at'] is None
    assert row['ref']['kind'] == 'platform' and row['ref']['id'] != 'conv_fixture'
    assert 'conv_fixture' not in row['ref']['id']
    assert dto['source_status'] == 'ok' and dto['partial_sources'] == []
    assert not any(key in json.dumps(dto) for key in ('transcript', 'token', 'command', '/private/'))


def test_ordinary_user_native_denied_before_source_read():
    sessions = Sessions(); svc = service(sessions=sessions)
    with pytest.raises(WorkbenchError) as rejected:
        svc.list_sessions(ACTOR, 'native', 50, None)
    assert rejected.value.code == 'forbidden' and rejected.value.status == 403
    assert not sessions.calls
    assert svc.allowed_source_kinds(ACTOR) == ()


def test_operator_native_uses_existing_authority_projection():
    sessions = Sessions(); svc = service(sessions=sessions, native_authorized=lambda actor: actor == ACTOR)
    result = svc.list_sessions(ACTOR, 'native', 50, None).to_dict()
    assert sessions.calls == [{'machine': None, 'limit': 49, 'active': False, 'cursor': None, 'capability': None}]
    assert result['items'][0]['activity_state'] == 'unknown'
    assert result['items'][0]['capabilities'] == {'read': True, 'message': False, 'control': False}
    assert 'node_fixture' not in result['items'][0]['node_ref']


def test_cursor_binds_actor_kind_filters_snapshot_and_authentication():
    repo = Platform(); svc = service(platform=repo, sessions=Sessions(), native_authorized=lambda _: True)
    page = svc.list_sessions(ACTOR, 'platform', 50, None)
    token = page.next_cursor
    svc.list_sessions(ACTOR, 'platform', 100, token)
    assert repo.calls[-1][1] == {'limit': 100, 'snapshot_cursor': 12, 'before_cursor': 3}
    for actor, kind, value in [(OTHER, 'platform', token), (ACTOR, 'native', token),
                                (ACTOR, 'platform', token[:-2] + 'AA'),
                                (ACTOR, 'platform', '/private/source.jsonl')]:
        with pytest.raises(WorkbenchError) as rejected: svc.list_sessions(actor, kind, 50, value)
        assert rejected.value.code == 'invalid_cursor'
    codec = WorkbenchTokenCodec(KEY)
    cursor = codec.decode_cursor(token, actor=ACTOR, kind='platform')
    assert cursor.snapshot == '12' and cursor.before == 3 and cursor.schema_version == 1
    for changed in ({'filter_digest': '0'*64}, {'schema_version': 2}):
        bad = codec.encode_cursor(__import__('dataclasses').replace(cursor, **changed))
        with pytest.raises(WorkbenchError): svc.list_sessions(ACTOR, 'platform', 50, bad)


def test_opaque_ref_rechecks_owner_and_rejects_raw_identifiers_before_repo():
    repo = Platform(); svc = service(platform=repo)
    ref = svc.list_sessions(ACTOR, 'platform', 50, None).items[0].ref
    assert svc.open_session(ACTOR, ref.kind, ref.id) == {'deep_link': '/conversation/conv_fixture'}
    calls = len(repo.calls)
    for raw in ('/private/native/session.jsonl', 'muse-session-token-unsafe', 'conv_fixture'):
        with pytest.raises(WorkbenchError) as rejected: svc.open_session(ACTOR, 'platform', raw)
        assert rejected.value.code == 'invalid_ref'
    assert len(repo.calls) == calls
    with pytest.raises(WorkbenchError): svc.open_session(OTHER, ref.kind, ref.id)
    assert len(repo.calls) == calls


def test_missing_or_failed_source_is_explicit_unavailable():
    svc = service()
    page = svc.list_sessions(ACTOR, 'platform', 50, None).to_dict()
    assert page == {'items': [], 'next_cursor': None, 'source_status': 'unavailable', 'partial_sources': ['platform']}
    class Broken(Platform):
        def list_workbench_conversations(self, *args, **kwargs): raise RuntimeError('/private/secret')
    assert service(platform=Broken()).list_sessions(ACTOR, 'platform', 50, None).source_status == 'unavailable'


@pytest.mark.parametrize('limit', [0, -1, True, 101, '50', None])
def test_invalid_limit_rejected(limit):
    with pytest.raises(WorkbenchError) as rejected: service().list_sessions(ACTOR, 'platform', limit, None)
    assert rejected.value.code == 'invalid_limit'


def test_partial_source_remains_explicit_and_invalid_rows_do_not_expand_reads():
    class Partial(Platform):
        def list_workbench_conversations(self, *args, **kwargs):
            result = super().list_workbench_conversations(*args, **kwargs)
            result['source_status'] = 'partial'
            result['items'].append({'conversation_id': '/private/unsafe'})
            return result
    page = service(platform=Partial()).list_sessions(ACTOR, 'platform').to_dict()
    assert page['source_status'] == 'partial' and page['partial_sources'] == ['platform']
    assert len(page['items']) == 1


def test_native_is_partial_because_source_projection_is_not_an_atomic_snapshot():
    page = service(sessions=Sessions(), native_authorized=lambda _: True).list_sessions(ACTOR, 'native')
    assert page.source_status == 'partial' and page.partial_sources == ('native',)
    assert service(sessions=Sessions(), native_authorized=lambda _: True).allowed_source_kinds(ACTOR) == ('native',)


def test_refs_and_cursor_are_stable_across_reads_and_service_restart():
    first = service(platform=Platform()).list_sessions(ACTOR, 'platform')
    second = service(platform=Platform()).list_sessions(ACTOR, 'platform')
    assert first.items[0].ref == second.items[0].ref
    assert first.items[0].deep_link == second.items[0].deep_link
    assert first.next_cursor == second.next_cursor


def test_native_ref_does_not_survive_role_revocation():
    authorized = [True]; sessions = Sessions()
    svc = service(sessions=sessions, native_authorized=lambda _: authorized[0])
    ref = svc.list_sessions(ACTOR, 'native').items[0].ref
    calls = len(sessions.calls); authorized[0] = False
    with pytest.raises(WorkbenchError) as rejected: svc.open_session(ACTOR, 'native', ref.id)
    assert rejected.value.code == 'forbidden' and len(sessions.calls) == calls


def test_valid_cursor_with_stale_source_watermark_is_unavailable():
    from hub.infrastructure.platform_db import PlatformRepositoryError
    class Stale(Platform):
        def list_workbench_conversations(self, *args, **kwargs):
            if kwargs.get('snapshot_cursor') is not None: raise PlatformRepositoryError('invalid_cursor')
            return super().list_workbench_conversations(*args, **kwargs)
    svc = service(platform=Stale())
    token = svc.list_sessions(ACTOR, 'platform').next_cursor
    assert svc.list_sessions(ACTOR, 'platform', cursor=token).source_status == 'unavailable'
