"""An unsupported DAG must never create or resolve linear notifications."""
import pytest

from hub.infrastructure.workflow_inbox import WorkflowInboxObserver
from hub.infrastructure.workflow_repository import WorkflowRepository
from tests.test_workflow_dag_repository import create
from tests.test_workflow_dag_routing import routed
from tests.test_workflow_repository import OWNER


@pytest.mark.parametrize('count', [9, 32])
@pytest.mark.parametrize('state', ['failed', 'unknown', 'succeeded'])
def test_dag_state_event_has_no_false_notice_or_resolution(tmp_path, count, state):
    repo, _, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo, count)
    with repo.transaction() as conn:
        # A v1 notice in the same store must remain byte-stable across graph events.
        conn.execute("UPDATE workflow_steps SET state='failed' WHERE workflow_id='workflow-a' AND is_current=1")
        conn.execute("UPDATE workflow_runs SET execution_state='failed' WHERE workflow_id='workflow-a'")
        repo._event(conn, OWNER, 'workflow-a', 'step.observed', {}, 102,
            state_changes=(('develop', 2, 'pending'),))
    observer = WorkflowInboxObserver(type('Operator', (), {'repository': repo})(), authorize_actor=lambda actor: True)
    before = observer.observe(OWNER, after_cursor=None, limit=32)
    assert len(before.occurrences) == 1 and before.occurrences[0].notice_class == 'workflow_failed'
    with repo.transaction() as conn:
        conn.execute('UPDATE workflow_steps SET state=? WHERE workflow_id=? AND step_key=\'n00\'', (state, run.workflow_id))
        conn.execute('UPDATE workflow_runs SET execution_state=? WHERE workflow_id=?', (state, run.workflow_id))
        repo._event(conn, OWNER, run.workflow_id, 'step.observed', {}, 103, state_changes=(('n00', 1, 'pending'),))
        assert conn.execute('SELECT count(*) FROM workflow_workbench_delivery_entries').fetchone()[0] == 0
    page = observer.observe(OWNER, after_cursor=None, limit=32)
    assert page.source_status == 'partial' and page.warning_code == 'evidence_unavailable'
    assert page.occurrences == before.occurrences and not page.resolutions


def test_inbox_failure_rolls_back_graph_state_and_event(tmp_path, monkeypatch):
    from hub.infrastructure import workflow_inbox
    repo, _, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo, 9)
    def fail(*args):
        raise RuntimeError('injected inbox metadata fault')
    monkeypatch.setattr(workflow_inbox, '_metadata', fail)
    with pytest.raises(RuntimeError, match='injected inbox'), repo.transaction() as conn:
        conn.execute("UPDATE workflow_steps SET state='failed' WHERE workflow_id=? AND step_key='n00'", (run.workflow_id,))
        repo._event(conn, OWNER, run.workflow_id, 'step.observed', {}, 103, state_changes=(('n00', 1, 'pending'),))
    with repo.transaction(write=False) as conn:
        assert conn.execute('SELECT state FROM workflow_steps WHERE workflow_id=? AND step_key=?', (run.workflow_id, 'n00')).fetchone()[0] == 'pending'
        assert conn.execute('SELECT event_sequence FROM workflow_runs WHERE workflow_id=?', (run.workflow_id,)).fetchone()[0] == 1
        assert conn.execute('SELECT count(*) FROM workflow_workbench_state_entries WHERE workflow_id=?', (run.workflow_id,)).fetchone()[0] == 0
