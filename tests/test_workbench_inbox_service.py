"""Inbox orchestration checks live authority and never invokes source controls."""
import pytest

from hub.application.workbench_inbox_service import WorkbenchInboxService
from hub.domain.workbench_inbox import InboxError, InboxTokenCodec, InboxObservationPage, InboxResolution
from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.workbench_inbox_repository import WorkbenchInboxRepository
from test_workbench_inbox import OWNER, OTHER, occurrence


class Observer:
    def __init__(self, page=None):
        self.page = page or InboxObservationPage((), (), None, 'sweep-1', 'ok', None)
        self.allowed = True
        self.calls = []
        self.resolution = None
        self.raise_authority = False

    def observe(self, actor, *, after_cursor, limit):
        self.calls.append(('observe', actor, after_cursor, limit))
        return self.page

    def authorize_item(self, actor, item):
        self.calls.append(('authorize', actor, item.key))
        if self.raise_authority:
            raise RuntimeError('PRIVATE_SOURCE_PATH')
        return self.allowed

    def inspect_occurrence(self, actor, item):
        self.calls.append(('inspect', actor, item.key))
        if self.resolution:
            return InboxObservationPage((), (self.resolution,), None, 'exact-1', 'ok', None)
        return InboxObservationPage((item,), (), None, 'exact-1', 'ok', None)


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / 'platform.db'
    PlatformRepository(path).init()
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    repository = WorkbenchInboxRepository(path)
    repository.migrate(enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'backup')
    observer = Observer(InboxObservationPage((occurrence(),), (), 'scan-one', 'sweep-1', 'partial', 'scan_incomplete'))
    authority = {'active': True, 'kinds': ('platform',)}
    service = WorkbenchInboxService(repository=repository, codec=InboxTokenCodec(b'i' * 32),
        observers={'platform': observer}, actor_authorized=lambda actor: authority['active'],
        allowed_source_kinds=lambda actor: authority['kinds'],
        openers={'platform': lambda actor, item: '/conversation/conversation-private'})
    return service, repository, observer, authority


def test_strict_input_precedes_repository_and_observer_access(setup, monkeypatch):
    service, repository, observer, _ = setup
    monkeypatch.setattr(repository, 'page', lambda *a, **k: pytest.fail('read before validation'))
    for kwargs in ({'limit': True}, {'limit': 0}, {'limit': 101}, {'cursor': 'private/path'}):
        with pytest.raises(InboxError):
            service.page(OWNER, **kwargs)
    assert observer.calls == []


def test_page_is_bounded_generic_and_authenticates_snapshot_before_source_reads(setup):
    service, repository, observer, _ = setup
    page = service.page(OWNER)
    assert len(page.items) == 1
    assert page.source_status == 'partial' and page.partial_sources == ('platform',)
    assert page.warning_codes == ('scan_incomplete',)
    assert observer.calls[0] == ('observe', OWNER, None, 16)
    assert repository.projection_state(OWNER, 'platform')['scan_cursor'] == 'scan-one'
    public = str(page.to_dict())
    assert 'run-private' not in public and OWNER not in public and 'attempt-1' not in public
    assert page.items[0].summary == '平台执行失败'
    assert service.page(OTHER).items == ()


def test_read_is_idempotent_but_never_resolves_source_and_rechecks_authority(setup):
    service, repository, observer, authority = setup
    item = service.page(OWNER).items[0]
    first = service.mark_read(OWNER, item.item_id, 'read-1')
    assert service.mark_read(OWNER, item.item_id, 'read-1') == first
    assert first.state == 'read' and first.resolved is False
    observer.allowed = False
    with pytest.raises(InboxError, match='inbox_item_not_found'):
        service.mark_read(OWNER, item.item_id, 'read-2')
    with pytest.raises(InboxError, match='inbox_item_not_found'):
        service.open_item(OWNER, item.item_id)
    assert service.page(OWNER).items == ()
    authority['active'] = False
    with pytest.raises(InboxError, match='forbidden'):
        service.page(OWNER)
    assert repository.get(OWNER, item.item_id).resolved_at is None


def test_exact_resolution_is_source_evidence_and_preserves_scan_progress(setup):
    service, repository, observer, _ = setup
    item = service.page(OWNER).items[0]
    observer.page = InboxObservationPage((), (), 'scan-two', 'sweep-2', 'ok', None)
    observer.resolution = InboxResolution('platform', 'run-private', 'attempt-1:transition-7',
        'platform_failed', 'state_transition', 'transition-8', 'a' * 64)
    resolved = service.page(OWNER).items[0]
    assert resolved.resolved is True and resolved.read_at is None
    assert repository.projection_state(OWNER, 'platform')['scan_cursor'] == 'scan-two'
    assert service.page(OWNER).items[0] == resolved
    assert service.open_item(OWNER, item.item_id) == {'deep_link': '/conversation/conversation-private'}


def test_role_revocation_and_authority_failures_do_not_expose_cached_items(setup):
    service, _, observer, authority = setup
    item = service.page(OWNER).items[0]
    authority['kinds'] = ()
    assert service.page(OWNER).items == ()
    with pytest.raises(InboxError, match='inbox_item_not_found'):
        service.open_item(OWNER, item.item_id)
    authority['kinds'] = ('platform',)
    observer.raise_authority = True
    page = service.page(OWNER)
    assert page.items == () and page.source_status == 'unavailable'
    assert 'PRIVATE' not in str(page.to_dict())
    with pytest.raises(InboxError, match='inbox_source_unavailable'):
        service.mark_read(OWNER, item.item_id, 'read-1')


def test_observer_owner_confusion_and_malformed_page_fail_closed(setup):
    service, repository, observer, _ = setup
    observer.page = InboxObservationPage((occurrence(owner_id=OTHER),), (), None, 'sweep', 'ok', None)
    page = service.page(OWNER)
    assert page.items == () and page.source_status == 'unavailable'
    assert repository.page(OWNER)['items'] == ()
    observer.page = {'items': ['PRIVATE_TEXT']}
    assert service.page(OWNER).source_status == 'unavailable'


def test_no_source_resolves_from_partial_inspection(setup):
    service, repository, observer, _ = setup
    item = service.page(OWNER).items[0]
    observer.inspect_occurrence = lambda *a: InboxObservationPage((), (), None, 'partial', 'partial', 'source_changed')
    result = service.page(OWNER)
    assert result.items[0].resolved is False and result.source_status == 'partial'
    assert repository.get(OWNER, item.item_id).resolved_at is None


def test_snapshot_pages_bound_total_source_candidates_and_never_duplicate(setup):
    service, repository, observer, _ = setup
    observer.page = InboxObservationPage((), (), None, 'empty', 'ok', None)
    for start in range(0, 80, 32):
        state = repository.projection_state(OWNER, 'platform')
        rows = tuple(occurrence(source_id=f'run-{n}') for n in range(start, min(start + 32, 80)))
        repository.reconcile_page(OWNER, 'platform', InboxObservationPage(rows, (), None, 'seed', 'ok', None),
            expected_scan_revision=state['revision'])
    seen, cursor = set(), None
    for _ in range(8):
        observer.calls.clear()
        page = service.page(OWNER, limit=100, cursor=cursor)
        assert len(page.items) <= 16
        assert len([call for call in observer.calls if call[0] == 'inspect']) <= 16
        ids = {item.item_id for item in page.items}
        assert not seen.intersection(ids)
        seen.update(ids)
        cursor = page.next_cursor
        if not cursor:
            break
        with pytest.raises(InboxError, match='invalid_inbox_cursor'):
            service.page(OTHER, cursor=cursor)
    assert len(seen) == 80


def test_open_validates_source_deep_link_and_rechecks_after_source_inspection(setup):
    service, _, observer, authority = setup
    item = service.page(OWNER).items[0]
    for link in ('https://evil.test/', '//evil.test/', '/conversation/../settings', '/settings',
                 '/conversation/%2e%2e/settings', '/conversation/private\\other'):
        service.openers['platform'] = lambda *args, value=link: value
        with pytest.raises(InboxError, match='inbox_source_unavailable'):
            service.open_item(OWNER, item.item_id)
    service.openers['platform'] = lambda *args: '/conversation/safe'
    def revoke_during_inspect(actor, original):
        authority['active'] = False
        return InboxObservationPage((original,), (), None, 'ok', 'ok', None)
    observer.inspect_occurrence = revoke_during_inspect
    with pytest.raises(InboxError, match='forbidden'):
        service.open_item(OWNER, item.item_id)


def test_workflow_open_uses_real_assistant_inspector_and_preserves_not_found(setup):
    service, _, observer, authority = setup
    authority['kinds'] = ('workflow',)
    workflow = occurrence(source_kind='workflow', source_id='wf:one',
        notice_class='workflow_failed', summary_code='workflow_failed')
    observer.page = InboxObservationPage((workflow,), (), None, 'wf', 'ok', None)
    service.observers = {'workflow': observer}
    service.openers = {'workflow': lambda *args: '/assistant?workflow=wf%3Aone'}
    item = service.page(OWNER).items[0]
    assert service.open_item(OWNER, item.item_id) == {'deep_link': '/assistant?workflow=wf%3Aone'}
    for link in ('/workflow/wf:one', '/assistant', '/assistant?workflow=other',
                 '/assistant?workflow=wf%3Aone&extra=1', '/assistant?workflow=wf%3Aone#private'):
        service.openers['workflow'] = lambda *args, value=link: value
        with pytest.raises(InboxError, match='inbox_source_unavailable'):
            service.open_item(OWNER, item.item_id)

    def removed(*args):
        raise InboxError('inbox_item_not_found', 404)

    service.openers['workflow'] = removed
    with pytest.raises(InboxError, match='inbox_item_not_found') as error:
        service.open_item(OWNER, item.item_id)
    assert error.value.status == 404


def test_workflow_scan_plus_exact_inspections_stay_bounded_without_losing_pagination(setup):
    service, repository, observer, authority = setup
    authority['kinds'] = ('workflow',)
    service.observers = {'workflow': observer}
    observer.page = InboxObservationPage((), (), None, 'empty', 'ok', None)
    rows = tuple(occurrence(source_kind='workflow', source_id=f'wf-{n}',
        notice_class='workflow_failed', summary_code='workflow_failed') for n in range(24))
    repository.reconcile_page(OWNER, 'workflow', InboxObservationPage(rows, (), None, 'seed', 'ok', None))
    ids, cursor = set(), None
    for _ in range(8):
        observer.calls.clear()
        page = service.page(OWNER, limit=100, cursor=cursor)
        discovery = [call for call in observer.calls if call[0] == 'observe']
        assert discovery[0][-1] <= 8
        # With at most eight step notices, discovery inspects one workflow;
        # at most seven exact item inspections keep the total at eight.
        assert len([call for call in observer.calls if call[0] == 'inspect']) <= 7
        incoming = {item.item_id for item in page.items}
        assert not ids.intersection(incoming)
        ids.update(incoming)
        cursor = page.next_cursor
        if cursor is None:
            break
    assert len(ids) == 24
