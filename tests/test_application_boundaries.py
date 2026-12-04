"""Session query budgets and bounded errors through the real application service."""
import sqlite3

import pytest

from hub.application.session_service import SessionService, SessionServiceError
from hub.infrastructure.session_repository import SessionRepository
from hub.infrastructure.transcript_repository import TranscriptRepository


def _service(tmp_path):
    sessions = SessionRepository(tmp_path / 's.db')
    sessions.init()
    transcripts = TranscriptRepository(tmp_path / 't.db')
    transcripts.init()
    for i in range(20):
        sessions.upsert_session({'session_id': f's{i}', 'machine_id': 'm'})
    return SessionService(sessions, transcripts)


@pytest.mark.parametrize('paged', [False, True])
def test_list_projects_one_bounded_capability_query(tmp_path, monkeypatch, paged):
    service = _service(tmp_path)
    calls = []
    query = service.session_repo.get_capabilities_many
    def many(ids):
        calls.append(list(ids))
        return query(ids)
    monkeypatch.setattr(service.session_repo, 'get_capabilities_many', many)
    monkeypatch.setattr(service.session_repo, 'get_capabilities',
                        lambda _: pytest.fail('N+1 capability query'))
    read = service.list_session_page if paged else service.list_sessions
    assert len(read(limit=5)['sessions']) == 5
    assert len(calls) == 1 and len(calls[0]) == 5


def test_detail_capability_store_failure_is_bounded(tmp_path, monkeypatch):
    service = _service(tmp_path)
    def unavailable(_):
        raise sqlite3.OperationalError('private database path /private/secret')
    monkeypatch.setattr(service.session_repo, 'get_capabilities', unavailable)
    with pytest.raises(SessionServiceError) as raised:
        service.get_session('s1')
    assert raised.value.code == 'session_unavailable'
    assert raised.value.status == 503
    assert 'private' not in str(raised.value)


def test_policy_signal_response_declares_latest_window(tmp_path):
    service = _service(tmp_path)
    with sqlite3.connect(service.transcript_repo.db_path) as conn:
        conn.executemany('INSERT INTO policy_signals(session_id,emitted_at,severity,reason) '
                         "VALUES('s1','2026-01-01','warning',?)",
                         ((str(i),) for i in range(1010)))
    response = service.policy_signals('s1')
    assert response['scope'] == 'latest'
    assert response['limit'] == 1000
    assert len(response['signals']) == 1000
    assert response['signals'][0]['reason'] == '10'
    assert response['signals'][-1]['reason'] == '1009'
