"""Inbox occurrence identity and public envelopes do not own source state."""
from dataclasses import FrozenInstanceError, replace
import json

import pytest

from hub.domain.workbench_inbox import (
    InboxCursor, InboxError, InboxItem, InboxObservationPage, InboxOccurrence,
    InboxResolution, InboxTokenCodec, StoredInboxItem, MAX_SOURCE_CANDIDATES,
    NOTICE_CLASSES, actor_scope, canonical_digest,
)

OWNER = 'inbox-owner@example.test'
OTHER = 'other@example.test'
STAMP = '2026-12-02T01:00:00Z'


def occurrence(**changes):
    return InboxOccurrence(**{
        'owner_id': OWNER, 'source_kind': 'platform', 'source_id': 'run-private',
        'occurrence_revision': 'attempt-1:transition-7', 'source_revision': 'transition-7',
        'notice_class': 'platform_failed', 'occurred_at': STAMP,
        'summary_code': 'platform_failed', 'evidence_digest': 'a' * 64, **changes,
    })


def stored(**changes):
    return StoredInboxItem(**{
        'item_id': 'wbi_' + 'b' * 32, 'inbox_cursor': 1,
        'occurrence': occurrence(), 'source_status': 'ok', 'read_at': None,
        'resolved_at': None, **changes,
    })


def test_occurrence_key_excludes_mutable_source_revision_and_summary_metadata():
    first = occurrence()
    later = replace(first, source_revision='transition-9')
    assert first.key == later.key
    assert first.key != replace(first, occurrence_revision='attempt-1:transition-9').key
    assert first.key != replace(first, owner_id=OTHER).key
    with pytest.raises(FrozenInstanceError):
        first.source_id = 'different'
    assert 'run-private' not in repr(first)


@pytest.mark.parametrize('changes', [
    {'owner_id': ''}, {'owner_id': '\ud800'}, {'owner_id': 'a\x7f'},
    {'source_kind': 'muse'}, {'notice_class': 'workflow_failed'},
    {'summary_code': 'raw private error body'}, {'source_id': '/private/transcript'},
    {'source_id': '..'}, {'occurrence_revision': ''},
    {'source_revision': '\ud800'}, {'evidence_digest': 'A' * 64},
    {'occurred_at': '2026-02-30T01:00:00Z'}, {'occurred_at': '2026-12-02'},
])
def test_occurrence_rejects_unknown_kind_class_body_paths_and_invalid_identity(changes):
    with pytest.raises(InboxError):
        occurrence(**changes)


@pytest.mark.parametrize('notice_class', NOTICE_CLASSES)
def test_notice_classes_have_only_fixed_matching_summaries(notice_class):
    kind = notice_class.split('_', 1)[0]
    value = occurrence(source_kind=kind, notice_class=notice_class, summary_code=notice_class)
    assert value.summary_code == notice_class
    with pytest.raises(InboxError):
        replace(value, summary_code='platform_unknown' if notice_class != 'platform_unknown' else 'platform_failed')


def test_resolution_requires_source_specific_evidence_not_read_or_queued_answer():
    for kind in ('read', 'missing', 'expired', 'answer_queued', 'appended', 'success'):
        with pytest.raises(InboxError):
            InboxResolution('native', 'session-private', 'question-7', 'native_pending_question', kind, '8', None)
    valid = InboxResolution('native', 'session-private', 'question-7', 'native_pending_question',
                            'interaction_response', '8', 'a' * 64)
    assert valid.key == ('native', 'session-private', 'question-7', 'native_pending_question')


def test_partial_or_unavailable_observation_cannot_resolve_and_pages_are_bounded():
    resolved = InboxResolution('platform', 'run-private', 'attempt-1:transition-7',
        'platform_failed', 'state_transition', 'transition-8', 'a' * 64)
    for status in ('partial', 'unavailable'):
        with pytest.raises(InboxError, match='invalid_inbox_observation'):
            InboxObservationPage((), (resolved,), None, 'sweep-1', status, 'source_unavailable')
    for count in (MAX_SOURCE_CANDIDATES + 1,):
        with pytest.raises(InboxError):
            InboxObservationPage((occurrence(),) * count, (), None, 'sweep-1', 'ok', None)
    with pytest.raises(InboxError):
        InboxObservationPage((), (), None, 'sweep-1', 'ok', 'arbitrary raw exception')
    with pytest.raises(InboxError):
        InboxObservationPage([occurrence()], (), None, 'sweep-1', 'ok', None)


def test_read_is_independent_of_resolution_and_public_serializer_is_allowlisted():
    codec = InboxTokenCodec(b'k' * 32)
    result = codec.public_item(OWNER, stored(read_at=STAMP))
    public = result.to_dict()
    assert public['state'] == 'read' and public['resolved'] is False
    assert public['resolved_at'] is None
    assert set(public) == {'item_id', 'source_kind', 'source_ref', 'occurrence_revision',
        'source_revision', 'notice_class', 'summary', 'deep_link', 'state', 'resolved',
        'occurred_at', 'read_at', 'resolved_at', 'source_status'}
    raw = json.dumps(public)
    for secret in (OWNER, 'run-private', 'attempt-1:transition-7', 'transition-7', 'a' * 64):
        assert secret not in raw
    assert public['deep_link'] == '/workbench?inbox=' + public['item_id']
    assert codec.decode_source_ref(OWNER, 'platform', public['source_ref']) == 'run-private'
    for actor, kind in ((OTHER, 'platform'), (OWNER, 'native')):
        with pytest.raises(InboxError):
            codec.decode_source_ref(actor, kind, public['source_ref'])
    with pytest.raises(InboxError, match='inbox_item_not_found'):
        codec.public_item(OTHER, stored())
    with pytest.raises(InboxError):
        replace(result, source_ref='run-private')
    with pytest.raises(InboxError):
        replace(result, deep_link='https://evil.example/')
    with pytest.raises(TypeError):
        InboxItem(**{**public, 'owner_id': OWNER})


def test_occurrence_version_stays_fixed_when_authority_version_changes():
    codec = InboxTokenCodec(b'k' * 32)
    first = codec.public_item(OWNER, stored()).to_dict()
    later = codec.public_item(OWNER, stored(occurrence=occurrence(source_revision='transition-9'))).to_dict()
    assert first['occurrence_revision'] == later['occurrence_revision']
    assert first['source_revision'] != later['source_revision']
    assert codec.public_item(OWNER, stored()).to_dict() == first


def test_inbox_cursor_is_actor_filter_schema_and_purpose_bound():
    codec = InboxTokenCodec(b'k' * 32)
    cursor = InboxCursor(actor_scope(OWNER), canonical_digest({}), 99, 80)
    token = codec.encode_cursor(cursor)
    assert codec.decode_cursor(token, actor=OWNER) == cursor
    for actor, digest in ((OTHER, canonical_digest({})), (OWNER, canonical_digest({'unread': True}))):
        with pytest.raises(InboxError, match='invalid_inbox_cursor'):
            codec.decode_cursor(token, actor=actor, filter_digest=digest)
    with pytest.raises(InboxError):
        codec.decode_cursor(token[:-5] + 'AAAAA', actor=OWNER)
    with pytest.raises(InboxError):
        codec.decode_source_ref(OWNER, 'platform', token)
    for changes in ({'snapshot_cursor': True}, {'before_cursor': 100},
                    {'snapshot_cursor': -1}, {'schema_version': 2}, {'before_cursor': None}):
        with pytest.raises(InboxError):
            replace(cursor, **changes)


@pytest.mark.parametrize('field', ['warning_code', 'source_status'])
def test_observation_rejects_unhashable_enum_input_with_domain_error(field):
    payload = dict(occurrences=(), resolutions=(), next_scan_cursor=None,
                   snapshot_watermark='sweep-1', source_status='ok', warning_code=None)
    payload[field] = []
    with pytest.raises(InboxError, match='invalid_inbox_observation'):
        InboxObservationPage(**payload)


@pytest.mark.parametrize('changes', [
    {'source_status': []}, {'partial_sources': ([],)}, {'warning_codes': ([],)},
])
def test_public_page_rejects_unhashable_enum_input_with_domain_error(changes):
    from hub.domain.workbench_inbox import InboxPage
    with pytest.raises(InboxError, match='invalid_inbox_page'):
        InboxPage(**{'items': (), 'next_cursor': None, 'source_status': 'ok',
                     'partial_sources': (), 'warning_codes': (), **changes})
