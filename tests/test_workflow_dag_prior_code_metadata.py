"""Historical metadata is a pre-read proposal, never envelope proof."""
from dataclasses import replace

import pytest

from fleet_core.workflow.errors import WorkflowValidationError
from tests.test_workflow_dag_preparation_contract import _code_material_fixture


def test_code_metadata_can_be_checked_before_envelope_bytes_are_read():
    from hub.domain.workflow_dag_preparation import validate_preparation_metadata

    history, _, _, _, _ = _code_material_fixture()
    assert validate_preparation_metadata(history) is history


@pytest.mark.parametrize('corrupt', ['edge', 'input', 'resolved', 'deadline', 'footprint'])
def test_metadata_pre_read_rejects_corruption_without_calling_material_parser(monkeypatch, corrupt):
    from hub.domain.workflow_dag_preparation import validate_preparation_metadata

    history, _, _, _, _ = _code_material_fixture()
    if corrupt == 'edge':
        history = replace(history, edges=())
    elif corrupt == 'input':
        history = replace(history, input_artifacts=())
    elif corrupt == 'resolved':
        history = replace(history, consumer=replace(history.consumer,
            step=replace(history.consumer.step, resolved_digest='f' * 64)))
    elif corrupt == 'deadline':
        history = replace(history, consumer=replace(history.consumer,
            step=replace(history.consumer.step, wait_deadline=None)))
    else:
        history = replace(history, footprint=replace(history.footprint, dispatches=1))
    monkeypatch.setattr('hub.domain.workflow_dag_preparation._prepared_code_outputs',
        lambda *_args, **_kwargs: pytest.fail('metadata read parsed envelope materials'))
    with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
        validate_preparation_metadata(history)


def test_metadata_validation_does_not_enable_material_free_preparation():
    from hub.domain.workflow_dag_preparation import (
        validate_persisted_preparation,
        validate_preparation_metadata,
    )

    history, _, _, _, _ = _code_material_fixture()
    assert validate_preparation_metadata(history) is history
    with pytest.raises(WorkflowValidationError, match='dag_code_output_preparation_unsupported'):
        validate_persisted_preparation(history)
