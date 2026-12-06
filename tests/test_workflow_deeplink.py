"""Workflow deep links reuse fresh permissions and the original GET boundary."""
import os
from pathlib import Path

import pytest
from test_workflow_browser import _browser_acceptance
from test_workflow_coordinator import make_setup
from test_workflow_repository import OWNER, WORKSPACE

from hub.application.workflow_templates import (
    RegisteredWorkflowTemplate,
    WorkflowTemplateCatalog,
)
from hub.bootstrap import create_app
from hub.config import FleetConfig

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('scenario', ['linked', 'off', 'forbidden', 'missing', 'invalid', 'basic', 'cached'])
def test_workflow_deep_link_in_real_browser(tmp_path, scenario):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for installed Chrome acceptance')
    setup = make_setup(tmp_path, count=2)
    config = FleetConfig.from_root(tmp_path, frontend_dir=ROOT / 'frontend', dev_operator=OWNER,
        platform_enabled=True, platform_workflows_enabled=scenario != 'off', platform_db=setup.repository.db_path)
    catalog = WorkflowTemplateCatalog((RegisteredWorkflowTemplate(OWNER, WORKSPACE, setup.definition),))
    app = create_app(config, repositories={'workflow_templates': catalog, 'workflow_clock': setup.clock})
    setup.platform.upsert_model(OWNER, {'profile_id': 'fixture', 'provider': 'deterministic', 'model': 'Workflow fixture'})
    setup.platform.update_defaults(OWNER, {'model_profile_id': 'fixture', 'workspace_id': WORKSPACE}, 0)
    _browser_acceptance(app, 'workflow_deeplink_browser.cjs', scenario)


def test_workflow_link_identifier_parser_matches_safe_inbox_subset():
    import subprocess

    script = r"""
import assert from 'node:assert/strict';
import {workflowIdFromSearch} from './frontend/assets/views/assistant/workflow.js';
for (const id of ['workflow-a', 'a:b~c._-1', 'A'.repeat(128)]) {
  assert.equal(workflowIdFromSearch('?workflow=' + encodeURIComponent(id)), id);
}
for (const query of ['', '?workflow=', '?workflow=bad%2Fpath', '?workflow=bad%5Cpath',
 '?workflow=%00', '?workflow=%0A', '?workflow=%E4%B8%AD%E6%96%87', '?workflow=%GG',
 '?workflow=a&workflow=b', '?workflow=a&unexpected=b', '?workflow=' + 'A'.repeat(129),
 '?workflow=%77orkflow-a', '?workflow=a%3ab', '?workflow=a:b']) {
  assert.equal(workflowIdFromSearch(query), null, query);
}
"""
    result = subprocess.run(['node', '--input-type=module'], cwd=ROOT, input=script,
        capture_output=True, text=True, timeout=15, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_existing_workflow_get_retains_real_account_role_and_owner_boundaries(tmp_path):
    from test_account_http import ORIGIN, PASSWORD, post, signup

    mail = []
    app = create_app(FleetConfig.from_root(tmp_path, platform_enabled=True, platform_workflows_enabled=True,
        accounts={'enabled': True, 'origin': ORIGIN, 'registration': 'open', 'sender': lambda *args: mail.append(args)}))
    app.extensions['accounts'].bootstrap_admin('admin@example.test', PASSWORD)
    client = app.test_client()
    assert signup(client, mail, 'basic@example.test').status_code == 200
    assert client.get('/api/operator/session', base_url=ORIGIN).json['user']['role'] == 'user'
    assert client.get('/api/platform/v1/defaults', base_url=ORIGIN).status_code == 200
    for path in ('/api/platform/v1/workflows/workflow-private', '/api/platform/v1/workflows/workflow-private/events'):
        assert client.get(path, base_url=ORIGIN).status_code == 403
    assert post(client, 'logout', {}).status_code == 200
    assert client.get('/api/platform/v1/workflows/workflow-private', base_url=ORIGIN).status_code == 401
