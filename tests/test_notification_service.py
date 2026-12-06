"""Original inbox observer authority and bounded notification delivery."""
from contextlib import closing
from dataclasses import replace
import base64
import sqlite3

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from hub.application.notification_service import NotificationService
from hub.application.notification_worker import NotificationWorker
from hub.application.workbench_inbox_service import WorkbenchInboxService
from hub.domain.notifications import NotificationError, NotificationPreferences, source_scope_id
from hub.domain.workbench_inbox import InboxObservationPage, InboxTokenCodec
from hub.infrastructure.notification_repository import NotificationRepository
from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.platform_run_inbox import PlatformRunInboxObserver
from hub.infrastructure.workbench_inbox_migration import migrate_platform_inbox
from hub.infrastructure.workbench_inbox_repository import WorkbenchInboxRepository

OWNER = 'notify-owner@example.test'
OTHER = 'other@example.test'
NOW = 1796173200.0
DEVICE = 'nd_' + '1' * 32
OTHER_DEVICE = 'nd_' + '2' * 32


def subscription(suffix):
    key = ec.derive_private_key(1, ec.SECP256R1()).public_key().public_bytes(
        Encoding.X962, PublicFormat.UncompressedPoint)
    return {'endpoint': 'https://push.example.test/send/' + suffix, 'keys': {
        'p256dh': base64.urlsafe_b64encode(key).decode('ascii').rstrip('='),
        'auth': base64.urlsafe_b64encode(b'a' * 16).decode('ascii').rstrip('=')}}


@pytest.fixture
def setup(tmp_path):
    platform = PlatformRepository(tmp_path / 'platform.db')
    platform.init()
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    migrate_platform_inbox(platform, enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'inbox-backup')
    clock = [NOW]
    inbox_repo = WorkbenchInboxRepository(platform.db_path, clock=lambda: clock[0])
    observer = PlatformRunInboxObserver(platform)
    authority = {'active': True, 'kinds': ('platform',)}
    inbox = WorkbenchInboxService(repository=inbox_repo, codec=InboxTokenCodec(b'i' * 32),
        observers={'platform': observer}, actor_authorized=lambda _: authority['active'],
        allowed_source_kinds=lambda _: authority['kinds'], openers={})
    repository = NotificationRepository(platform.db_path, key=b'n' * 32,
        clock=lambda: clock[0], allowed_push_origins=('https://push.example.test',))
    repository.migrate(enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'notify-backup')
    service = NotificationService(repository, inbox)
    return service, repository, inbox, platform, observer, authority, clock


def enable(service):
    return service.save(OWNER, client_token='preferences-enable', expected_revision='0',
        preferences=NotificationPreferences(OWNER, enabled=True))


def bind(service, *, device=DEVICE, token='bind', revision=None, suffix='one'):
    return service.bind(OWNER, device, client_token=token, expected_revision=revision,
        subscription=subscription(suffix))


def occurrence(setup, name='one', *, owner=OWNER):
    _, _, inbox, platform, _, _, clock = setup
    platform.create_conversation(owner, 'conversation-' + name, title='PRIVATE TITLE', workspace_id=None)
    platform.append_turn(owner, 'conversation-' + name, 'message-' + name, 'run-' + name,
        text='PRIVATE PROMPT', client_token='run-token-' + name, config_snapshot={}, now=clock[0] - 2)
    platform.set_run_state(owner, 'run-' + name, 'failed', now=clock[0] - 1, result_text='PRIVATE RESULT')
    # A source request deliberately scans only 16 candidates. Discover the
    # fixture through successive real requests rather than bypass that budget.
    for _ in range(4):
        inbox.page(owner)
        item = next((item for item in inbox.repository.page(owner, limit=100)['items']
            if item.occurrence.source_id == 'run-' + name), None)
        if item is not None:
            return item
    raise AssertionError('fixture occurrence was not discovered')


def seed(setup, *, name='one'):
    service, repo, *_ = setup
    bind(service)
    enable(service)
    item = occurrence(setup, name)
    assert service.project(OWNER) == 1
    return item, repo.claim(limit=1)[0]


class Transport:
    def __init__(self, outcome='accepted', callback=None):
        self.outcome, self.callback, self.calls = outcome, callback, []

    def send(self, material):
        self.calls.append(material)
        if self.callback:
            self.callback(material)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def worker(setup, transport=None, *, actors=lambda: (OWNER,), trusted_actor=None):
    return NotificationWorker(setup[0], transport or Transport(), actors=actors,
        trusted_actor=trusted_actor)


def row(repo, notification=None):
    with sqlite3.connect(repo.db_path) as connection:
        connection.row_factory = sqlite3.Row
        sql = 'SELECT * FROM notification_outbox'
        result = connection.execute(sql + (' WHERE notification_id=?' if notification else ''),
            (notification,) if notification else ()).fetchone()
        return dict(result)


def test_preferences_devices_and_recovery_use_original_actor_and_are_metadata_only(setup):
    service, _, _, _, _, authority, _ = setup
    assert service.read_preferences(OWNER)['revision'] == '0'
    assert service.read_devices(OWNER) == {'devices': []}
    assert bind(service)['device']['revision'] == '1'
    assert enable(service)['preferences']['enabled'] is True
    assert service.lookup(OWNER, 'bind')['device']['revision'] == '1'
    assert service.lookup(OWNER, 'preferences-enable')['preferences']['revision'] == '1'
    assert 'endpoint' not in repr(service.read_devices(OWNER))
    assert service.read_devices(OTHER) == {'devices': []}
    with pytest.raises(NotificationError, match='notification_not_found'):
        service.lookup(OTHER, 'bind')
    assert service.revoke(OWNER, DEVICE, client_token='revoke', expected_revision='1')['device']['enabled'] is False
    authority['active'] = False
    for call in (lambda: service.read_preferences(OWNER), lambda: service.read_devices(OWNER),
        lambda: service.lookup(OWNER, 'bind'), lambda: bind(service, token='revoked'),
        lambda: service.revoke(OWNER, DEVICE, client_token='revoked', expected_revision='2'),
        lambda: enable(service), lambda: service.project(OWNER)):
        with pytest.raises(NotificationError, match='notification_forbidden'):
            call()


def test_foreign_preferences_owner_cannot_be_saved(setup):
    with pytest.raises(NotificationError):
        setup[0].save(OWNER, client_token='foreign', expected_revision='0',
            preferences=NotificationPreferences(OTHER, enabled=True))


def test_real_original_observer_inspection_produces_one_generic_send_and_no_source_mutation(setup):
    service, repo, _, platform, observer, _, _ = setup
    bind(service)
    enable(service)
    item = occurrence(setup)
    source_before = platform.get_run(OWNER, 'run-one')
    observed = []
    original = observer.inspect_occurrence

    def inspect(*args):
        observed.append(args[1].key)
        return original(*args)

    observer.inspect_occurrence = inspect
    transport = Transport()
    summary = worker(setup, transport).tick()
    assert summary.claimed == summary.sent == 1 and observed
    assert len(transport.calls) == 1
    payload = transport.calls[0].payload
    assert payload['item_id'] == item.item_id and payload['url'] == '/workbench?inbox=' + item.item_id
    assert all(secret not in repr(payload) for secret in ('PRIVATE', 'run-one', OWNER, 'endpoint'))
    assert row(repo)['state'] == 'accepted'
    assert platform.get_run(OWNER, 'run-one') == source_before


@pytest.mark.parametrize('change,reason', [('actor', 'notification_forbidden'),
    ('kind', 'notification_forbidden'), ('read', 'notification_read'),
    ('resolve', 'notification_resolved'), ('device', 'notification_device_revoked'),
    ('preferences', 'notification_disabled'), ('class', 'notification_class_disabled'),
    ('mute', 'notification_muted'), ('quiet', 'notification_quiet_hours')])
def test_current_authority_and_last_mile_local_fences_prevent_send(setup, change, reason):
    service, repo, inbox, platform, _, authority, clock = setup
    item, claim = seed(setup)
    if change == 'actor':
        authority['active'] = False
    elif change == 'kind':
        authority['kinds'] = ()
    elif change == 'read':
        inbox.repository.mark_read(OWNER, item.item_id, 'read')
    elif change == 'resolve':
        platform.set_run_state(OWNER, 'run-one', 'running', now=clock[0])
    elif change == 'device':
        service.revoke(OWNER, DEVICE, client_token='revoke', expected_revision='1')
    else:
        preferences = NotificationPreferences(OWNER, enabled=True)
        if change == 'preferences':
            preferences = replace(preferences, enabled=False)
        elif change == 'class':
            preferences = replace(preferences, notice_classes=())
        elif change == 'mute':
            preferences = replace(preferences, muted_sources=(source_scope_id(OWNER, 'platform', 'run-one'),))
        else:
            preferences = replace(preferences, quiet_enabled=True, quiet_start_minute=0, quiet_end_minute=1439)
        service.save(OWNER, client_token='changed', expected_revision='1', preferences=preferences)
    transport = Transport()
    runner = worker(setup, transport)
    runner.deliver(claim)
    assert not transport.calls
    assert row(repo)['reason_code'] == reason


@pytest.mark.parametrize('state', ['partial', 'unavailable', 'empty', 'failure'])
def test_uncertain_or_empty_source_never_sends_and_is_not_permanently_suppressed(setup, state):
    _, repo, _, _, observer, _, _ = setup
    _, claim = seed(setup)

    def inspect(*_):
        if state == 'failure':
            raise OSError('PRIVATE SOURCE PATH')
        return InboxObservationPage((), (), None, 'current',
            state if state in {'partial', 'unavailable'} else 'ok',
            'source_unavailable' if state == 'unavailable' else None)

    observer.inspect_occurrence = inspect
    transport = Transport()
    worker(setup, transport).deliver(claim)
    assert not transport.calls
    saved = row(repo)
    assert saved['state'] == 'pending' and saved['reason_code'] == 'notification_source_unavailable'


def test_claim_metadata_cannot_grant_authority_to_a_different_owner_or_source(setup):
    _, repo, _, _, observer, _, _ = setup
    _, claim = seed(setup)
    seen = []
    original = observer.inspect_occurrence

    def inspect(actor, item):
        seen.append((actor, item.source_id))
        return original(actor, item)

    observer.inspect_occurrence = inspect
    transport = Transport()
    worker(setup, transport).deliver({**claim, 'owner_id': OTHER, 'item_id': 'wbi_' + 'f' * 32,
        'source_event_id': 'f' * 64, 'notice_class': 'platform_unknown'})
    assert seen and all(actor == OWNER and source == 'run-one' for actor, source in seen)
    assert len(transport.calls) == 1 and row(repo)['state'] == 'accepted'


def test_trusted_actor_uses_repository_owner_not_forged_claim_and_rechecks_before_send(setup):
    _, repo, _, _, _, _, _ = setup
    _, claim = seed(setup)
    checks = []
    transport = Transport()
    runner = worker(setup, transport, trusted_actor=lambda actor: checks.append(actor) or actor == OWNER)
    runner.deliver({**claim, 'owner_id': OTHER, 'item_id': 'wbi_' + 'f' * 32})
    assert checks == [OWNER, OWNER]
    assert len(transport.calls) == 1 and row(repo)['state'] == 'accepted'


def test_identity_lost_during_final_source_check_is_permanently_suppressed(setup, monkeypatch):
    service, repo, _, _, _, _, _ = setup
    _, claim = seed(setup)
    active = {'value': True}
    original = service.authorized_for_send

    def revoke_during_final_source_check(candidate):
        allowed = original(candidate)
        active['value'] = False
        return allowed

    monkeypatch.setattr(service, 'authorized_for_send', revoke_during_final_source_check)
    transport = Transport()
    runner = worker(setup, transport, trusted_actor=lambda actor: active['value'] and actor == OWNER)
    runner.deliver(claim)
    saved = row(repo)
    assert not transport.calls and saved['state'] == 'suppressed'
    assert saved['reason_code'] == 'notification_forbidden'
    assert runner.tick(limit=1).claimed == 0


def test_trusted_actor_callback_errors_fail_closed_with_bounded_retry(setup, caplog):
    _, repo, _, _, _, _, _ = setup
    _, claim = seed(setup)
    transport = Transport()
    runner = worker(setup, transport,
        trusted_actor=lambda _actor: (_ for _ in ()).throw(RuntimeError('PRIVATE ENDPOINT')))
    with caplog.at_level('WARNING', logger='hub.application.notification_worker'):
        runner.deliver(claim)
    saved = row(repo)
    assert not transport.calls and saved['state'] == 'pending' and saved['attempt'] == 1
    assert saved['reason_code'] == 'notification_transport_failed'
    assert 'PRIVATE ENDPOINT' not in caplog.text


def test_trusted_callback_that_outlives_original_lease_cannot_grant_send(setup):
    _, repo, _, _, _, _, clock = setup
    _, claim = seed(setup)
    checks = []
    def trusted(actor):
        checks.append(actor)
        if len(checks) == 2:
            clock[0] += 31
        return True
    transport = Transport()
    runner = worker(setup, transport, trusted_actor=trusted)
    runner.deliver(claim)
    assert not transport.calls and row(repo)['state'] != 'accepted'


def test_identity_revoked_during_inspection_never_sends(setup):
    _, repo, _, _, observer, authority, _ = setup
    _, claim = seed(setup)
    original = observer.inspect_occurrence

    def inspect(*args):
        result = original(*args)
        authority['active'] = False
        return result

    observer.inspect_occurrence = inspect
    transport = Transport()
    worker(setup, transport).deliver(claim)
    assert not transport.calls and row(repo)['state'] == 'suppressed'


def test_identity_revoked_after_prepare_never_reaches_transport(setup, monkeypatch):
    _, repo, _, _, _, authority, _ = setup
    _, claim = seed(setup)
    original = repo.prepare_send

    def revoke(*args, **kwargs):
        result = original(*args, **kwargs)
        authority['active'] = False
        return result

    monkeypatch.setattr(repo, 'prepare_send', revoke)
    transport = Transport()
    worker(setup, transport).deliver(claim)
    assert not transport.calls and row(repo)['state'] != 'accepted'


def test_read_during_source_inspection_is_seen_by_original_prepare_writer(setup):
    _, repo, inbox, _, observer, _, _ = setup
    item, claim = seed(setup)
    original = observer.inspect_occurrence

    def inspect(*args):
        result = original(*args)
        inbox.repository.mark_read(OWNER, item.item_id, 'race-read')
        return result

    observer.inspect_occurrence = inspect
    transport = Transport()
    worker(setup, transport).deliver(claim)
    assert not transport.calls and row(repo)['reason_code'] == 'notification_read'


def test_old_lease_and_old_gone_response_cannot_finalize_new_claim_or_rebound_device(setup):
    service, repo, _, _, _, _, clock = setup
    _, old = seed(setup)
    clock[0] += 31
    new = repo.claim(limit=1)[0]
    transport = Transport('gone', callback=lambda _: bind(service, token='rebind', revision='1', suffix='new'))
    runner = worker(setup, transport)
    runner.deliver(old)
    assert not transport.calls
    runner.deliver(new)
    assert len(transport.calls) == 1
    assert service.read_devices(OWNER)['devices'][0]['revision'] == '2'
    assert service.read_devices(OWNER)['devices'][0]['enabled'] is True


def test_bad_cipher_is_retried_bounded_and_does_not_starve_good_later_rows(setup):
    service, repo, _, _, _, _, clock = setup
    bind(service)
    bind(service, device=OTHER_DEVICE, token='bind-other', suffix='other')
    enable(service)
    occurrence(setup)
    service.project(OWNER)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute('UPDATE notification_devices SET subscription_cipher=? WHERE device_id=?',
            (b'!' * 32, DEVICE))
    transport = Transport()
    runner = worker(setup, transport)
    result = runner.tick()
    assert result.claimed == 2 and len(transport.calls) == 1
    with sqlite3.connect(repo.db_path) as connection:
        bad_id = connection.execute('SELECT notification_id FROM notification_outbox WHERE device_id=?', (DEVICE,)).fetchone()[0]
    for _ in range(7):
        bad = row(repo, bad_id)
        clock[0] = bad['next_attempt_s']
        runner.tick()
    assert row(repo, bad_id)['attempt'] == 8 and row(repo, bad_id)['state'] == 'exhausted'


def test_transport_runs_without_sqlite_writer_and_failure_does_not_stop_later_source(setup):
    service, repo, _, _, observer, _, _ = setup
    bind(service)
    enable(service)
    occurrence(setup, 'one')
    occurrence(setup, 'two')
    original = observer.inspect_occurrence

    def inspect(actor, item):
        if item.source_id == 'run-one':
            raise OSError('PRIVATE SOURCE')
        return original(actor, item)

    observer.inspect_occurrence = inspect

    def outside_writer(_):
        with closing(sqlite3.connect(repo.db_path, timeout=0, isolation_level=None)) as connection:
            connection.execute('BEGIN IMMEDIATE')
            connection.execute('ROLLBACK')

    transport = Transport(callback=outside_writer)
    summary = worker(setup, transport).tick()
    assert summary.claimed == 2 and summary.sent == 1 and len(transport.calls) == 1


def test_tick_strict_bound_invalid_limit_and_no_more_than_32_claims(setup, monkeypatch):
    service, repo, *_ = setup
    bind(service)
    enable(service)
    for index in range(35):
        occurrence(setup, f'{index:02}')
    limits = []
    original = repo.claim

    def claims(*, limit):
        limits.append(limit)
        return original(limit=limit)

    monkeypatch.setattr(repo, 'claim', claims)
    runner = worker(setup)
    for value in (0, 33, True, '32'):
        with pytest.raises(NotificationError, match='invalid_notification_limit'):
            runner.tick(limit=value)
    first = runner.tick()
    assert first.claimed == 32 and limits == [32]
    assert runner.tick().claimed == 3


def test_mutable_source_revision_is_reconciled_from_original_exact_observer(setup):
    _, repo, _, _, observer, _, _ = setup
    _, claim = seed(setup)
    original = observer.inspect_occurrence

    def inspect(*args):
        page = original(*args)
        return replace(page, occurrences=(replace(page.occurrences[0], source_revision='fabricated-current'),))

    # The original observer is the authority for mutable source_revision. A
    # changing revision must reconcile through that original exact page; the
    # worker must not authorize the stale claim's cached source data.
    observer.inspect_occurrence = inspect
    transport = Transport()
    worker(setup, transport).deliver(claim)
    current = setup[2].repository.get(OWNER, claim['item_id'])
    assert current.occurrence.source_revision == 'fabricated-current'
    assert len(transport.calls) == 1 and row(repo)['state'] == 'accepted'


@pytest.mark.parametrize('change', ['read', 'resolve', 'device', 'mute', 'quiet', 'class', 'lease'])
def test_after_prepare_source_and_local_policy_changes_are_checked_again(setup, monkeypatch, change):
    service, repo, inbox, platform, _, _, clock = setup
    item, claim = seed(setup)
    original = repo.prepare_send

    def prepare(*args, **kwargs):
        result = original(*args, **kwargs)
        if change == 'read':
            inbox.repository.mark_read(OWNER, item.item_id, 'late-read')
        elif change == 'resolve':
            platform.set_run_state(OWNER, 'run-one', 'running', now=clock[0])
        elif change == 'device':
            service.revoke(OWNER, DEVICE, client_token='late-revoke', expected_revision='1')
        elif change == 'lease':
            clock[0] += 31
            assert repo.claim(limit=1)
        else:
            preferences = NotificationPreferences(OWNER, enabled=True)
            if change == 'mute':
                preferences = replace(preferences,
                    muted_sources=(source_scope_id(OWNER, 'platform', 'run-one'),))
            elif change == 'quiet':
                preferences = replace(preferences, quiet_enabled=True,
                    quiet_start_minute=0, quiet_end_minute=1439)
            else:
                preferences = replace(preferences, notice_classes=())
            service.save(OWNER, client_token='late-preferences', expected_revision='1',
                preferences=preferences)
        return result

    monkeypatch.setattr(repo, 'prepare_send', prepare)
    transport = Transport()
    worker(setup, transport).deliver(claim)
    assert not transport.calls and row(repo)['state'] != 'accepted'


def test_actor_is_checked_after_second_source_and_local_snapshot(setup, monkeypatch):
    _, repo, _, _, _, authority, _ = setup
    _, claim = seed(setup)
    original = repo.devices

    def read(*args):
        result = original(*args)
        authority['active'] = False
        return result

    monkeypatch.setattr(repo, 'devices', read)
    transport = Transport()
    worker(setup, transport).deliver(claim)
    assert not transport.calls and row(repo)['state'] != 'accepted'


def test_read_mark_after_second_inspection_is_checked_in_final_local_snapshot(setup, monkeypatch):
    _, repo, inbox, _, _, _, _ = setup
    item, claim = seed(setup)
    original = repo.devices

    def read(*args):
        result = original(*args)
        inbox.repository.mark_read(OWNER, item.item_id, 'final-local-read')
        return result

    monkeypatch.setattr(repo, 'devices', read)
    transport = Transport()
    worker(setup, transport).deliver(claim)
    assert not transport.calls and row(repo)['state'] != 'accepted'


@pytest.mark.parametrize('change', ['read', 'resolve', 'device', 'mute', 'actor', 'lease'])
def test_changes_during_second_original_inspection_prevent_transport(setup, monkeypatch, change):
    service, repo, inbox, platform, observer, authority, clock = setup
    item, claim = seed(setup)
    original = observer.inspect_occurrence
    inspections = []

    def inspect(*args):
        inspections.append(args[1].key)
        if len(inspections) == 2:
            if change == 'read':
                inbox.repository.mark_read(OWNER, item.item_id, 'second-inspect-read')
            elif change == 'resolve':
                platform.set_run_state(OWNER, 'run-one', 'running', now=clock[0])
            elif change == 'device':
                service.revoke(OWNER, DEVICE, client_token='second-revoke', expected_revision='1')
            elif change == 'mute':
                service.save(OWNER, client_token='second-mute', expected_revision='1',
                    preferences=NotificationPreferences(OWNER, enabled=True,
                        muted_sources=(source_scope_id(OWNER, 'platform', 'run-one'),)))
            elif change == 'actor':
                authority['active'] = False
            else:
                clock[0] += 31
                assert repo.claim(limit=1)
        return original(*args)

    monkeypatch.setattr(observer, 'inspect_occurrence', inspect)
    transport = Transport()
    worker(setup, transport).deliver(claim)
    assert len(inspections) == 2 and not transport.calls and row(repo)['state'] != 'accepted'


def test_expired_event_and_expired_claim_are_never_dispatched(setup):
    _, repo, _, _, _, _, clock = setup
    _, claim = seed(setup)
    clock[0] += 86400
    transport = Transport()
    runner = worker(setup, transport)
    runner.deliver(claim)
    assert runner.tick().claimed == 0
    assert not transport.calls and row(repo)['state'] == 'exhausted'


@pytest.mark.parametrize('damage', ['identity', 'class', 'empty', 'revision'])
def test_fresh_source_page_must_match_exact_current_occurrence(setup, monkeypatch, damage):
    _, repo, inbox, _, observer, _, _ = setup
    _, claim = seed(setup)
    original = observer.inspect_occurrence
    original_get = inbox.repository.get

    def inspect(*args):
        page = original(*args)
        if damage == 'empty':
            return replace(page, occurrences=())
        if damage == 'identity':
            return replace(page, occurrences=(replace(page.occurrences[0], source_id='other-run'),))
        if damage == 'class':
            return replace(page, occurrences=(replace(page.occurrences[0],
                notice_class='platform_unknown', summary_code='platform_unknown'),))
        return page

    def read(*args):
        item = original_get(*args)
        if damage == 'revision':
            return replace(item, occurrence=replace(item.occurrence, source_revision='stale-cache'))
        return item

    monkeypatch.setattr(observer, 'inspect_occurrence', inspect)
    monkeypatch.setattr(inbox.repository, 'get', read)
    transport = Transport()
    worker(setup, transport).deliver(claim)
    assert not transport.calls
    assert row(repo)['state'] == 'pending'


def test_transport_failure_is_fixed_metadata_and_later_candidate_still_sends(setup, caplog):
    service, repo, *_ = setup
    bind(service)
    enable(service)
    occurrence(setup, 'one')
    occurrence(setup, 'two')

    class FailsOnce(Transport):
        def send(self, material):
            self.calls.append(material)
            if len(self.calls) == 1:
                raise OSError('PRIVATE PROVIDER RESPONSE https://private.endpoint')
            return 'accepted'

    transport = FailsOnce()
    summary = worker(setup, transport).tick()
    assert summary.claimed == 2 and summary.sent == 1 and len(transport.calls) == 2
    with sqlite3.connect(repo.db_path) as connection:
        reasons = connection.execute('SELECT state,reason_code,attempt FROM notification_outbox').fetchall()
    assert sorted(reasons) == [('accepted', '', 1), ('pending', 'notification_transport_failed', 1)]
    assert 'PRIVATE' not in caplog.text and 'private.endpoint' not in caplog.text


def test_programming_failures_are_not_silently_treated_as_network_failures(setup, caplog):
    seed(setup)
    # Reclaim the already leased fixture so tick actually owns a fresh lease.
    setup[-1][0] += 31
    with pytest.raises(RuntimeError, match='programmer failure'):
        worker(setup, Transport(RuntimeError('programmer failure PRIVATE'))).tick()
    assert 'PRIVATE' not in caplog.text
    assert 'notification_transport_error' in caplog.text
    assert row(setup[1])['state'] == 'pending'


def test_bounded_actor_registry_eventually_projects_operators_after_first_32(setup, monkeypatch):
    service = setup[0]
    actors = tuple(f'operator-{index:02}@example.test' for index in range(35))
    calls = []
    original = service.project

    def project(actor, *, limit):
        calls.append((actor, limit))
        return original(actor, limit=limit)

    monkeypatch.setattr(service, 'project', project)
    runner = worker(setup, actors=lambda: iter(actors))
    assert runner.tick().claimed == 0
    first = tuple(calls)
    assert len(first) <= 32 and sum(limit for _, limit in first) <= 32
    assert runner.tick().claimed == 0
    second = tuple(calls[len(first):])
    assert len(second) <= 32 and sum(limit for _, limit in second) <= 32
    assert {actor for actor, _ in calls} == set(actors)
