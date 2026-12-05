"""Recovery sees current pending questions rather than replayed old requests."""
from hub.infrastructure.session_repository import SessionRepository


def test_pending_directory_is_bounded_and_excludes_answered(tmp_path):
    repo = SessionRepository(tmp_path / 'sessions.db')
    repo.init()
    for index in range(40):
        repo.project_interaction('session-1', index + 1, 'interaction_request', {
            'request_id': f'question-{index}', 'question_type': 'single', 'prompt': '请选择',
            'options': [{'id': 'option_0', 'label': '允许一次'}], 'allow_custom': False,
            'delivery': 'native_permission'})
    repo.project_interaction('session-1', 42, 'interaction_response', {'request_id': 'question-0'})
    rows = repo.pending_interactions('session-1')
    assert len(rows) == 32
    assert rows[0]['request_id'] == 'question-1'
    assert rows[-1]['request_id'] == 'question-32'
    assert repo.pending_interactions('session-2') == []
