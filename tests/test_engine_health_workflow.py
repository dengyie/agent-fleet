"""Health routing narrows the original Workflow admission and input writer."""
from contextlib import contextmanager

import pytest

from fleet_core.engine_health import EngineAccountBinding
from hub.application.engine_health_routing import EngineHealthRoutingAdapter
from hub.infrastructure.engine_health_repository import EngineHealthRepository
from hub.infrastructure.engine_health_workflow import EngineHealthWorkflowAdmission
from tests.test_capability_coordinator import setup_route
from tests.test_engine_health_repository import health
from tests.test_engine_health_routing import FixtureAccounts
from tests.test_capability_router import BOOT, OWNER


def attach_health(setup, tmp_path, *, available=True, registered=True):
    services = setup.app.extensions['fleet']['services']
    repo = EngineHealthRepository(setup.capabilities, boot_id=BOOT)
    (tmp_path / 'artifacts').mkdir(exist_ok=True)
    repo.migrate(enabled=True, backup_root=tmp_path / 'health-backup',
        artifact_root=tmp_path / 'artifacts')
    # Only node-b is healthy. Plain capability priority would choose node-a.
    fp = setup.platform.authenticate_node_credential('node-b', 'b' * 32)['credential_fingerprint']
    repo.record(OWNER, 'node-b', health(capacity=1), credential_fingerprint=fp, now=100)
    accounts = FixtureAccounts(EngineAccountBinding(OWNER, 'node-b', 'codex', 'account_a', '1', 'b' * 64))
    accounts.ready = available
    router = EngineHealthRoutingAdapter(repo, accounts=accounts)
    route = setup.route
    families = ((route.owner_id, route.workspace_id, route.definition_digest, route.step_key, 'codex'),) if registered else ()
    original = services['capability_admission']
    wrapper = EngineHealthWorkflowAdmission(original, router, families=families)
    services['capability_admission'] = wrapper
    services['workflow_coordinator'].capability_admission = wrapper
    return router, accounts, original


def test_original_coordinator_health_narrows_target_and_pins_original_dispatch(tmp_path):
    setup = setup_route(tmp_path)
    _, accounts, _ = attach_health(setup, tmp_path)
    setup.tick()
    setup.tick()
    step = setup.workflows.current_steps(OWNER, 'workflow-a')[0]
    assert (step.state, step.target_key) == ('dispatching', 'node-b')
    assert accounts.checks >= 2
    for table in ('workflow_dispatches', 'workflow_budget_reservations',
                  'capability_reservations', 'capability_step_bindings', 'engine_health_step_bindings'):
        assert setup.count(table) == 1
    accounts.ready = False
    setup.tick()
    setup.tick()
    assert setup.count('runs') == 1
    assert setup.workflows.current_steps(OWNER, 'workflow-a')[0].target_key == 'node-b'


@pytest.mark.parametrize('registered,available', [(False, True), (True, False)])
def test_no_family_or_ready_account_has_no_plain_capability_fallback(tmp_path, registered, available):
    setup = setup_route(tmp_path)
    attach_health(setup, tmp_path, registered=registered, available=available)
    setup.tick()
    setup.tick()
    assert setup.count('workflow_dispatches') == setup.count('runs') == 0
    assert setup.workflows.current_steps(OWNER, 'workflow-a')[0].target_key is None


def test_input_receive_uses_healthy_registered_target_and_original_account_fence(tmp_path):
    setup = setup_route(tmp_path, inputs=True)
    router, accounts, original = attach_health(setup, tmp_path)
    observed = []
    admission = accounts.admission

    @contextmanager
    def fence(binding):
        with admission(binding) as current:
            observed.append('held')
            yield current
            observed.pop()

    accounts.admission = fence
    prepare = original._prepare

    def checked(*args, **kwargs):
        assert observed == ['held']
        return prepare(*args, **kwargs)

    original._prepare = checked
    setup.tick()
    step = setup.workflows.current_steps(OWNER, 'workflow-a')[0]
    assert (step.state, step.target_key, step.reason_code) == ('waiting_node', 'node-b', 'inputs_receiving')
    assert setup.count('platform_commands') == 1
    assert setup.count('workflow_dispatches') == setup.count('engine_health_step_bindings') == 0
    # The input target is now fixed; an account or health change cannot redirect it.
    accounts.ready = False
    setup.tick()
    assert setup.workflows.current_steps(OWNER, 'workflow-a')[0].target_key == 'node-b'
    assert setup.count('platform_commands') == 1


def test_health_cannot_select_a_node_without_original_registered_executor(tmp_path):
    setup = setup_route(tmp_path)
    _, _, original = attach_health(setup, tmp_path)
    original.targets = {key: tuple(node for node in nodes if node == 'node-a')
        for key, nodes in original.targets.items()}
    setup.tick()
    setup.tick()
    assert setup.count('workflow_dispatches') == 0


def test_input_revocation_before_writer_commit_rolls_back_original_command_and_freeze(tmp_path):
    setup = setup_route(tmp_path, inputs=True)
    _, accounts, original = attach_health(setup, tmp_path)
    prepare = original._prepare

    def revoked(*args, **kwargs):
        result = prepare(*args, **kwargs)
        accounts.ready = False
        return result

    original._prepare = revoked
    setup.tick()
    step = setup.workflows.current_steps(OWNER, 'workflow-a')[0]
    assert step.target_key is None and step.resolved_snapshot is None
    assert setup.count('platform_commands') == setup.count('workflow_dispatches') == 0


def test_wrapper_rejects_another_original_capability_authority(tmp_path):
    setup = setup_route(tmp_path / 'one')
    router, _, _ = attach_health(setup, tmp_path / 'one')
    other = setup_route(tmp_path / 'two')
    with pytest.raises(ValueError, match='authority'):
        EngineHealthWorkflowAdmission(other.app.extensions['fleet']['services']['capability_admission'],
            router, families=())


def test_routing_composition_installs_the_original_coordinator_narrowing(tmp_path):
    from types import SimpleNamespace

    from hub.composition.engine_health import wire_engine_health

    setup = setup_route(tmp_path)
    router, _, original = attach_health(setup, tmp_path)
    services = setup.app.extensions['fleet']['services']
    # Restore the original authority so this exercises the actual composition.
    services['capability_admission'] = original
    services['workflow_coordinator'].capability_admission = original
    config = SimpleNamespace(platform_enabled=True, platform_workflows_enabled=True,
        platform_capability_routing_enabled=True, platform_engine_health_routing_enabled=True)
    route = setup.route
    wire_engine_health(setup.app, config, {'engine_health': router.repository,
        'workflow_clock': lambda: setup.clock[0],
        'engine_health_route_families': ((route.owner_id, route.workspace_id,
            route.definition_digest, route.step_key, 'codex'),)})
    installed = services['capability_admission']
    assert type(installed) is EngineHealthWorkflowAdmission
    assert installed.original is original
    assert services['workflow_coordinator'].capability_admission is installed
    # Composition has no original codex account authority: health alone cannot
    # prove readiness or fall back to the former capability-only route.
    setup.tick()
    setup.tick()
    assert setup.count('workflow_dispatches') == setup.count('runs') == 0


@pytest.mark.parametrize('change', ['pause', 'cancel', 'drain', 'dispatch_off'])
def test_original_control_fences_block_health_input_and_execution(tmp_path, change):
    setup = setup_route(tmp_path, inputs=True)
    attach_health(setup, tmp_path)
    if change == 'dispatch_off':
        setup.app.extensions['fleet']['services']['workflow_coordinator'].dispatch_enabled = False
    else:
        with setup.workflows.transaction() as connection:
            if change == 'drain':
                connection.execute("UPDATE workflow_schema_meta SET admission_mode='drain'")
            else:
                field = 'pause_requested' if change == 'pause' else 'cancel_requested'
                connection.execute(f'UPDATE workflow_runs SET {field}=1')
    setup.tick()
    assert setup.count('platform_commands') == setup.count('workflow_dispatches') == setup.count('runs') == 0


def test_health_pin_failure_rolls_back_original_admission_budget_and_slot(tmp_path):
    import asyncio

    setup = setup_route(tmp_path)
    router, _, _ = attach_health(setup, tmp_path)
    setup.tick()
    pin = router.repository._pin

    def fail_after_pin(*args, **kwargs):
        pin(*args, **kwargs)
        raise RuntimeError('health pin failed')

    router.repository._pin = fail_after_pin
    result = asyncio.run(setup.app.extensions['fleet']['services']['workflow_coordinator'].tick(setup.clock[0]))
    assert len(result.failures) == 1
    for table in ('workflow_dispatches', 'workflow_budget_reservations',
                  'capability_reservations', 'capability_step_bindings', 'engine_health_step_bindings'):
        assert setup.count(table) == 0
    step = setup.workflows.current_steps(OWNER, 'workflow-a')[0]
    assert step.state == 'ready' and step.target_key is None
