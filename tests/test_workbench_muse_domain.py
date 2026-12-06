"""Muse identity envelopes and public summaries never carry raw source IDs."""
from dataclasses import FrozenInstanceError
import hashlib
import json

import pytest

from hub.domain.workbench import WorkbenchError, WorkbenchTokenCodec
from hub.domain.workbench_muse import (
    MuseWorkbenchBinding, MuseWorkbenchError, MuseWorkbenchTokenCodec,
    catalog_summary, operation_digest, serialize_catalog_page,
    validate_muse_request, validate_revision,
)

OWNER = 'owner@example.test'
BINDING = 'wmb_' + 'a' * 32
KEY = bytes(range(32))


def binding(account='private-account', revision='1'):
    return MuseWorkbenchBinding(BINDING, OWNER, account, revision, 'private-native-session',
                                1, '2026-12-02T00:00:00Z')


def test_bindings_are_immutable_and_same_upstream_ref_is_account_revision_bound():
    codec = MuseWorkbenchTokenCodec(KEY)
    first, second, third = binding(), binding('other-account'), binding(revision='2')
    with pytest.raises(FrozenInstanceError):
        first.owner_id = 'other'
    assert first != second != third
    # Random catalog binding identity, not a concatenation of upstream identifiers.
    ref = codec.encode_ref(OWNER, 'muse', BINDING)
    assert codec.decode_ref(OWNER, 'muse', ref.id) == BINDING
    assert WorkbenchTokenCodec(KEY).decode_ref(OWNER, 'muse', ref.id) == BINDING
    assert all(secret not in ref.id for secret in (OWNER, first.account_id, first.upstream_session_id, BINDING))
    for actor, kind in [('other@example.test', 'muse'), (OWNER, 'native')]:
        with pytest.raises(WorkbenchError):
            codec.decode_ref(actor, kind, ref.id)


@pytest.mark.parametrize('revision', [0, 1, True, '0', '01', '-1', '1.0', '9007199254740992', '', '\ud800'])
def test_revision_is_strict_canonical_positive_safe_decimal(revision):
    with pytest.raises(MuseWorkbenchError):
        validate_revision(revision)


def test_account_and_catalog_tokens_bind_owner_account_revision_limit_and_snapshot():
    codec = MuseWorkbenchTokenCodec(KEY)
    account = codec.encode_muse_account(OWNER, 'private-account', '9')
    assert codec.decode_muse_account(account, actor=OWNER) == {
        'account_id': 'private-account', 'connection_revision': '9'}
    cursor = codec.encode_muse_catalog_cursor(OWNER, account, snapshot=77, before=60, limit=16)
    assert codec.decode_muse_catalog_cursor(cursor, actor=OWNER, account_ref=account, limit=16) == {
        'snapshot': 77, 'before': 60, 'limit': 16}
    for actor, scope, limit in [('other@example.test', account, 16),
        (OWNER, codec.encode_muse_account(OWNER, 'private-account', '10'), 16), (OWNER, account, 50)]:
        with pytest.raises(MuseWorkbenchError):
            codec.decode_muse_catalog_cursor(cursor, actor=actor, account_ref=scope, limit=limit)
    with pytest.raises(MuseWorkbenchError):
        codec.decode_muse_account(cursor, actor=OWNER)
    with pytest.raises(MuseWorkbenchError):
        codec.decode_muse_catalog_cursor(cursor + '=', actor=OWNER, account_ref=account, limit=16)


def test_history_and_approval_tokens_are_purpose_and_exact_binding_scoped():
    codec = MuseWorkbenchTokenCodec(KEY)
    history = codec.encode_muse_history_cursor(OWNER, BINDING, before_seq='0')
    assert codec.decode_muse_history_cursor(history, actor=OWNER, binding_id=BINDING) == '0'
    approval = codec.encode_muse_approval(OWNER, BINDING, 'approval-private', message_revision='17')
    assert codec.decode_muse_approval(approval, actor=OWNER, binding_id=BINDING) == {
        'approval_id': 'approval-private', 'message_revision': '17'}
    for token, reader in [(history, codec.decode_muse_approval), (approval, codec.decode_muse_history_cursor)]:
        with pytest.raises(MuseWorkbenchError):
            reader(token, actor=OWNER, binding_id=BINDING)
    with pytest.raises(MuseWorkbenchError):
        codec.decode_muse_approval(approval, actor=OWNER, binding_id='wmb_' + 'b' * 32)


def test_proof_matches_canonical_utf8_json_and_preserves_original_whitespace():
    ref = MuseWorkbenchTokenCodec(KEY).encode_ref(OWNER, 'muse', BINDING).id
    text = '  继续🌲\n'
    expected = hashlib.sha256(json.dumps({'schema_version': 1, 'ref': ref,
        'protocol': 'muse_send_v1', 'request_id': 'request-1', 'payload': {'text': text}},
        ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    assert operation_digest(ref, 'muse_send_v1', 'request-1', {'text': text}) == expected
    assert expected != operation_digest(ref, 'muse_send_v1', 'request-1', {'text': text.strip()})
    assert expected != operation_digest(ref, 'muse_send_v1', 'request-2', {'text': text})
    parsed = validate_muse_request('muse_send_v1', {'schema_version': 1, 'request_id': 'request-1', 'text': text})
    assert parsed == {'request_id': 'request-1', 'payload': {'text': text}}


@pytest.mark.parametrize('extra', [
    {'schema_version': True}, {'schema_version': 2}, {'request_id': '../bad'}, {'raw_session_id': 'private'},
    {'text': ''}, {'text': '🌲' * 8193}, {'text': '\udfff'}, {'text': 'x\x00y'},
])
def test_strict_mutation_envelope_and_text_bounds(extra):
    with pytest.raises(MuseWorkbenchError):
        validate_muse_request('muse_send_v1', {'schema_version': 1, 'request_id': 'r1', 'text': 'hello', **extra})


def test_catalog_serialization_is_exact_public_summary_with_no_source_identity():
    source = binding()
    ref = MuseWorkbenchTokenCodec(KEY).encode_ref(OWNER, 'muse', source.binding_id)
    summary = catalog_summary(source, ref, {'display_name': 'A public title', 'activity_at': None,
        'activity_state': 'unknown', 'source_status': 'partial'},
        capabilities={'read': True, 'message': False, 'control': False})
    page = serialize_catalog_page({'items': [summary], 'next_cursor': None, 'source_status': 'partial',
        'warning_codes': ['upstream_pagination_unverified'], 'refreshed_at': '2026-12-02T00:00:00Z'})
    assert set(page) == {'schema_version', 'items', 'next_cursor', 'source_status', 'warning_codes', 'refreshed_at'}
    assert page['schema_version'] == 1
    row = page['items'][0]
    assert set(row) == {'ref', 'display_name', 'project_ref', 'agent_family', 'node_ref', 'node_display_name',
                       'activity_at', 'activity_state', 'capabilities', 'waiting_reason', 'deep_link', 'source_status'}
    assert row['ref'] == {'kind': 'muse', 'id': ref.id}
    assert row['deep_link'] == '/workbench?kind=muse&ref=' + ref.id
    assert row['agent_family'] == 'muse' and row['project_ref'] is None and row['node_ref'] is None
    assert all(secret not in json.dumps(page) for secret in
               (source.account_id, source.upstream_session_id, source.binding_id, OWNER))


@pytest.mark.parametrize('protocol,payload', [
    ('muse_send_v1', {'text': 'hello', 'schema_version': 1}),
    ('muse_send_v1', {'text': 'hello', 'request_id': 'another'}),
    ('muse_cancel_v1', {'schema_version': 1}),
])
def test_digest_rejects_envelope_fields_smuggled_inside_payload(protocol, payload):
    with pytest.raises(MuseWorkbenchError):
        operation_digest('wb1_' + 'a' * 80, protocol, 'req-1', payload)


@pytest.mark.parametrize('protocol,envelope', [
    ('muse_cancel_v1', {'schema_version': 1, 'request_id': 'req-1', 'text': 'secret'}),
    ('muse_decision_v1', {'schema_version': 1, 'request_id': 'req-1', 'approval_ref': 'wb1_' + 'a' * 80, 'decision': 'always_allow'}),
    ([], {'schema_version': 1, 'request_id': 'req-1'}),
])
def test_unknown_protocol_and_operation_fields_fail_with_typed_error(protocol, envelope):
    with pytest.raises(MuseWorkbenchError):
        validate_muse_request(protocol, envelope)


def test_cancel_decision_payloads_are_strict_and_approval_token_is_opaque():
    codec = MuseWorkbenchTokenCodec(KEY)
    approval = codec.encode_muse_approval(OWNER, BINDING, 'native-approval', message_revision='0')
    assert validate_muse_request('muse_cancel_v1', {'schema_version': 1, 'request_id': 'req-1'}) == {
        'request_id': 'req-1', 'payload': {}}
    assert validate_muse_request('muse_decision_v1', {'schema_version': 1, 'request_id': 'req-2',
        'approval_ref': approval, 'decision': 'deny'}) == {
        'request_id': 'req-2', 'payload': {'approval_ref': approval, 'decision': 'deny'}}


def test_public_page_rejects_duplicate_or_untyped_warning_codes():
    for codes in [['catalog_stale', 'catalog_stale'], [[]], ['x' * 513]]:
        with pytest.raises(MuseWorkbenchError):
            serialize_catalog_page({'items': [], 'next_cursor': None, 'source_status': 'partial',
                                    'warning_codes': codes, 'refreshed_at': None})
