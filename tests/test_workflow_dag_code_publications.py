"""Code envelopes are bounded original-store material, never source bundles."""
import hashlib
from contextlib import contextmanager
from dataclasses import fields, replace

import pytest

from fleet_core.workflow.contract import reference_values
from fleet_core.workflow.contract_types import (
    ArtifactReference,
    AuthorizedInputs,
    CatalogRef,
    CodeRevisionReference,
    InputBinding,
    NamedReference,
    PriorOutputReference,
)
from fleet_core.workflow.dag_resolver import (
    DagCurrentOutput,
    DagCurrentStep,
    resolve_dag_contract,
)
from fleet_core.workflow.identity import canonical_json
from hub.domain.workflow_dag_execution_facts import (
    DagArtifactOutputFact,
    DagCodePublicationOutputFact,
    DagEvidenceFact,
)
from hub.domain.workflow_dag_preparation import (
    DagGenerationOutput,
    DagPreparedCodeMaterial,
    validate_persisted_preparation,
)
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_evidence import ValidationEvidence
from hub.domain.workflow_json import decode_snapshot
from hub.infrastructure.workflow_dag_code_publications import (
    DagCodePublicationMaterial,
    code_publication_snapshot,
    prepare_code_publications,
    prepare_prepared_code_publications,
    validated_code_publications,
)
from hub.infrastructure.workflow_dag_execution_adapter import resolve_execution_contract
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.platform.artifacts import ArtifactStore
from tests.test_workflow_dag import definition, parse, step
from tests.test_workflow_dag_execution_facts import _without_slot, facts
from tests.test_workflow_dag_preparation_contract import _freeze
from tests.test_workflow_dag_projection import success


def publish(store, scope, tmp_path, raw, name):
    path = tmp_path/name
    path.write_bytes(raw)
    manifest = store.put_file(scope.owner_id, scope.workspace_id, path, name=name, content_type='application/octet-stream')
    return ArtifactReference(manifest['artifact_id'], manifest['sha256'], manifest['size'])


def code_facts(tmp_path):
    data = definition([step('code'), step('join', ('code',))])
    data['steps'][0]['contract']['output_specs'] = [{'output_key': 'source', 'kind': 'code_revision',
                                                  'required': True, 'result_schema': {'type': 'object'}}]
    value = facts(parse(data))
    store = ArtifactStore(tmp_path/'artifacts')
    bundle_ref = publish(store, value.scope, tmp_path, b'source-archive', 'source.tar')
    revision = CodeRevisionReference('repository', 'a'*40, 'b'*40, 'c'*40, bundle_ref)
    raw = canonical_json({'schema_version': 1, 'executor_id': 'executor',
        'source_revision': reference_values((NamedReference('source', revision),))[0]})
    publication = publish(store, value.scope, tmp_path, raw, 'source.json')
    row = replace(value.steps[0], state='succeeded', subject_digest='a'*64, output_keys=('source',))
    output = DagCodePublicationOutputFact('code', 1, 'source', 'succeeded', publication)
    return replace(value, steps=(row, value.steps[1]), outputs=(output,)), store, revision


def prepared_code_facts(tmp_path):
    data = definition([step('code'), step('join', ('code',))])
    data['steps'][0]['contract']['output_specs'] = [{'output_key': 'source', 'kind': 'code_revision',
                                                  'required': True, 'result_schema': {'type': 'object'}}]
    data['steps'][1]['contract']['input_refs'] = [
        {'ref_key': 'source', 'kind': 'prior_step_output', 'step_key': 'code', 'output_key': 'source'}]
    graph = parse(data)
    current = facts(graph, {'code': success(graph, 'code')})
    store = ArtifactStore(tmp_path/'artifacts')
    bundle_ref = publish(store, current.scope, tmp_path, b'source-archive', 'source.tar')
    revision = CodeRevisionReference('repository', 'a'*40, 'b'*40, 'c'*40, bundle_ref)
    raw = canonical_json({'schema_version': 1, 'executor_id': 'executor',
        'source_revision': reference_values((NamedReference('source', revision),))[0]})
    publication = publish(store, current.scope, tmp_path, raw, 'source.json')
    code_row = replace(current.steps[0], state='succeeded', subject_digest='a'*64, output_keys=('source',))
    output = DagCodePublicationOutputFact('code', 1, 'source', 'succeeded', publication)
    current = replace(current, steps=(code_row, current.steps[1]), outputs=(output,))
    authorized = AuthorizedInputs('owner', 'workspace', 'join', CatalogRef('executor', 1),
        (InputBinding('source', 'owner', 'workspace', revision, PriorOutputReference('code', 'source')),))
    resolution = resolve_dag_contract(graph, authorized,
        current_steps=tuple(DagCurrentStep(row.step_key, row.generation, row.state) for row in current.steps),
        current_outputs=(DagCurrentOutput('code', 1, 'source', 'succeeded', revision),))
    join = replace(current.steps[1], state='waiting_node', target_key='target', wait_deadline=120.0,
        resolved_snapshot=resolution.resolved.snapshot, resolved_digest=resolution.resolved.digest)
    current = replace(current, steps=(current.steps[0], join))
    frozen = _freeze(replace(current, outputs=(DagArtifactOutputFact('code', 1, 'source', 'succeeded',
        publication),)), 'join', resolution)
    return frozen, current, store, publication, bundle_ref


def test_original_store_prepares_different_publication_and_bundle_identities(tmp_path):
    value, store, revision = code_facts(tmp_path)
    material = prepare_code_publications(value, store)
    assert material[0].publication_artifact == value.outputs[0].publication_artifact
    assert material[0].source_bundle == revision.source_bundle
    assert material[0].publication_artifact != material[0].source_bundle
    assert validated_code_publications(value, material)[('code', 'source')] == revision


def test_explicit_selection_reads_only_the_code_output_consumed_by_the_target(tmp_path, monkeypatch):
    value, store, revision = code_facts(tmp_path)
    data = decode_snapshot(value.definition.snapshot)
    data['steps'][0]['contract']['output_specs'].append({'output_key': 'unused', 'kind': 'code_revision',
        'required': True, 'result_schema': {'type': 'object'}})
    data['steps'][1]['contract']['input_refs'] = [
        {'ref_key': 'source', 'kind': 'prior_step_output', 'step_key': 'code', 'output_key': 'source'}]
    graph = parse(data)
    digest = hashlib.sha256(graph.snapshot).hexdigest()
    run = replace(value.workflow, definition_snapshot=graph.snapshot, definition_digest=digest)
    current_scope = replace(value.scope, definition_digest=digest)

    unused_bundle = ArtifactReference('unused-bundle', 'd' * 64, 13)
    unused_revision = CodeRevisionReference('repository', '1' * 40, '2' * 40, '3' * 40, unused_bundle)
    unused_raw = canonical_json({'schema_version': 1, 'executor_id': 'executor',
        'source_revision': reference_values((NamedReference('source', unused_revision),))[0]})
    unused_publication = publish(store, current_scope, tmp_path, unused_raw, 'unused.json')

    code = replace(value.steps[0], contract_snapshot=graph.steps[0].contract.snapshot,
                   output_keys=('source', 'unused'))
    join = replace(value.steps[1], contract_snapshot=graph.steps[1].contract.snapshot)
    source_output = value.outputs[0]
    unused_output = DagCodePublicationOutputFact('code', 1, 'unused', 'succeeded', unused_publication)
    current = replace(value, scope=current_scope, workflow=run, definition=graph,
                      steps=(code, join), outputs=(source_output, unused_output))
    authorized = AuthorizedInputs(value.scope.owner_id, value.scope.workspace_id, 'join', CatalogRef('executor', 1),
        (InputBinding('source', value.scope.owner_id, value.scope.workspace_id, revision,
                      PriorOutputReference('code', 'source')),))

    opened = []
    original = store.open_verified
    def track(owner, workspace, artifact_id):
        opened.append(artifact_id)
        return original(owner, workspace, artifact_id)
    monkeypatch.setattr(store, 'open_verified', track)

    materials = prepare_code_publications(current, store, requested_outputs=(('code', 'source'),))
    resolved = resolve_execution_contract(current, authorized, code_publications=materials)
    assert resolved.producer_pins[0].reference == revision
    assert opened == [source_output.publication_artifact.artifact_id]
    assert validated_code_publications(current, materials,
        requested_outputs=(('code', 'source'),)) == {('code', 'source'): revision}


def test_explicit_selection_rejects_materials_for_unrequested_outputs(tmp_path):
    value, store, _ = code_facts(tmp_path)
    materials = prepare_code_publications(value, store)
    with pytest.raises(WorkflowValidationError, match='dag_code_publication_invalid'):
        validated_code_publications(value, materials, requested_outputs=())


@pytest.mark.parametrize('field,new', [('generation', 2), ('output_key', 'other'), ('raw', b'{}'),
                                     ('source_bundle', ArtifactReference('other', 'e'*64, 4))])
def test_modified_material_fails_exact_closure(tmp_path, field, new):
    value, store, _ = code_facts(tmp_path)
    material = prepare_code_publications(value, store)[0]
    with pytest.raises(WorkflowValidationError, match='dag_code_publication_invalid'):
        validated_code_publications(value, (replace(material, **{field: new}),))


def test_missing_material_and_duplicate_are_explicit(tmp_path):
    value, store, _ = code_facts(tmp_path)
    with pytest.raises(WorkflowValidationError, match='dag_code_output_resolution_required'):
        validated_code_publications(value, ())
    material = prepare_code_publications(value, store)
    with pytest.raises(WorkflowValidationError, match='dag_code_publication_invalid'):
        validated_code_publications(value, material * 2)


def test_store_failures_are_unavailable_not_fake_code(tmp_path, monkeypatch):
    value, store, _ = code_facts(tmp_path)
    monkeypatch.setattr(store, 'get', lambda *args: None)
    with pytest.raises(WorkflowRepositoryError, match='dag_code_publication_unavailable'):
        prepare_code_publications(value, store)


@pytest.mark.parametrize('corrupt', ['unknown-field', 'schema-bool', 'schema-future', 'executor',
                                   'source-kind', 'git-hash', 'source-ref', 'invalid-json', 'duplicate-json'])
def test_existing_source_parser_failures_have_one_explicit_new_taxonomy(tmp_path, corrupt):
    value, store, _ = code_facts(tmp_path)
    material = prepare_code_publications(value, store)[0]
    payload = decode_snapshot(material.raw)
    if corrupt == 'unknown-field':
        payload['unexpected'] = True
    elif corrupt.startswith('schema'):
        payload['schema_version'] = True if corrupt == 'schema-bool' else 2
    elif corrupt == 'executor':
        payload['executor_id'] = []
    elif corrupt == 'source-kind':
        payload['source_revision'] = {'ref_key': 'source', 'kind': 'artifact',
            'artifact_id': material.source_bundle.artifact_id, 'sha256': material.source_bundle.sha256,
            'size': material.source_bundle.size}
    elif corrupt == 'git-hash':
        payload['source_revision']['head_commit'] = 'bad'
    elif corrupt == 'source-ref':
        payload['source_revision']['surprise'] = 1
    raw = (b'not-json' if corrupt == 'invalid-json' else b'{"schema_version":1,"schema_version":1}'
           if corrupt == 'duplicate-json' else canonical_json(payload))
    publication = publish(store, value.scope, tmp_path, raw, 'malformed.json')
    changed = replace(value, outputs=(replace(value.outputs[0], publication_artifact=publication),))
    with pytest.raises(WorkflowValidationError, match='dag_code_publication_invalid'):
        prepare_code_publications(changed, store)


def test_schema_mismatch_uses_original_result_schema_validation(tmp_path):
    value, store, _ = code_facts(tmp_path)
    data = decode_snapshot(value.definition.snapshot)
    data['steps'][0]['contract']['output_specs'][0]['result_schema'] = {'type': 'object', 'required': ['missing']}
    graph = parse(data)
    run = replace(value.workflow, definition_snapshot=graph.snapshot, definition_digest=hashlib.sha256(graph.snapshot).hexdigest())
    changed = replace(value, definition=graph, workflow=run, scope=replace(value.scope, definition_digest=run.definition_digest),
                      steps=(replace(value.steps[0], contract_snapshot=graph.steps[0].contract.snapshot), value.steps[1]))
    with pytest.raises(WorkflowValidationError, match='dag_code_publication_invalid'):
        prepare_code_publications(changed, store)


@pytest.mark.parametrize('field', ['owner_id', 'workspace_id', 'artifact_id', 'sha256', 'size'])
def test_original_manifest_scope_and_exact_scalar_identity_are_rechecked(tmp_path, monkeypatch, field):
    value, store, _ = code_facts(tmp_path)
    original = store.get
    def corrupted(*args):
        result = original(*args)
        result[field] = True if field == 'size' else 'wrong'
        return result
    monkeypatch.setattr(store, 'get', corrupted)
    with pytest.raises(WorkflowRepositoryError, match='dag_code_publication_unavailable'):
        prepare_code_publications(value, store)


def test_single_and_aggregate_envelope_limits_fail_before_store_io(tmp_path, monkeypatch):
    value, store, _ = code_facts(tmp_path)
    oversized = replace(value.outputs[0], publication_artifact=replace(value.outputs[0].publication_artifact, size=65537))
    with pytest.raises(WorkflowValidationError):
        prepare_code_publications(replace(value, outputs=(oversized,)), store)
    data = definition([step(f'n{i:02}') for i in range(17)])
    for item in data['steps']:
        item['contract']['output_specs'] = [{'output_key': 'source', 'kind': 'code_revision',
                                            'required': True, 'result_schema': {'type': 'object'}}]
    base = facts(parse(data))
    rows = tuple(replace(item, output_keys=('source',)) for item in base.steps)
    outputs = tuple(DagCodePublicationOutputFact(item.step_key, 1, 'source', item.state,
                    ArtifactReference('publication-' + item.step_key, 'a'*64, 65536)) for item in rows)
    def forbidden(*args):
        raise AssertionError('store IO happened before aggregate bound')
    monkeypatch.setattr(store, 'get', forbidden)
    with pytest.raises(WorkflowValidationError, match='dag_code_publication_limit'):
        prepare_code_publications(replace(base, steps=rows, outputs=outputs), store)


def test_preparation_only_opens_stored_envelope_and_never_reads_archive_bytes(tmp_path, monkeypatch):
    value, store, _ = code_facts(tmp_path)
    opened = []
    original = store.open_verified
    def read_envelope(owner, workspace, artifact):
        opened.append(artifact)
        return original(owner, workspace, artifact)
    monkeypatch.setattr(store, 'open_verified', read_envelope)
    prepare_code_publications(value, store)
    assert opened == [value.outputs[0].publication_artifact.artifact_id]


@pytest.mark.parametrize('field', [field.name for field in fields(DagCodePublicationMaterial)])
def test_missing_material_slots_have_bounded_error(tmp_path, field):
    value, store, _ = code_facts(tmp_path)
    material = prepare_code_publications(value, store)[0]
    with pytest.raises(WorkflowValidationError, match='dag_code_publication_invalid'):
        validated_code_publications(value, (_without_slot(material, (), field),))


@pytest.mark.parametrize('path,field', [(('scope',), 'owner_id'), (('publication_artifact',), 'size'),
                                       (('source_bundle',), 'sha256')])
def test_missing_nested_material_slots_have_bounded_error(tmp_path, path, field):
    value, store, _ = code_facts(tmp_path)
    material = prepare_code_publications(value, store)[0]
    with pytest.raises(WorkflowValidationError, match='dag_code_publication_invalid'):
        validated_code_publications(value, (_without_slot(material, path, field),))


def test_nonprogressing_local_schema_recursion_has_bounded_error(tmp_path):
    value, store, _ = code_facts(tmp_path)
    data = decode_snapshot(value.definition.snapshot)
    data['steps'][0]['contract']['output_specs'][0]['result_schema'] = {'$ref': '#'}
    graph = parse(data)
    run = replace(value.workflow, definition_snapshot=graph.snapshot,
                  definition_digest=hashlib.sha256(graph.snapshot).hexdigest())
    changed = replace(value, definition=graph, workflow=run,
                      scope=replace(value.scope, definition_digest=run.definition_digest),
                      steps=(replace(value.steps[0], contract_snapshot=graph.steps[0].contract.snapshot), value.steps[1]))
    with pytest.raises(WorkflowValidationError, match='dag_code_publication_invalid'):
        prepare_code_publications(changed, store)


def test_pure_material_cannot_alias_publication_and_bundle_identity(tmp_path):
    value, store, _ = code_facts(tmp_path)
    material = prepare_code_publications(value, store)[0]
    publication = replace(material.publication_artifact, artifact_id=material.source_bundle.artifact_id)
    changed = replace(value, outputs=(replace(value.outputs[0], publication_artifact=publication),))
    with pytest.raises(WorkflowValidationError, match='dag_code_publication_invalid'):
        validated_code_publications(changed, (replace(material, publication_artifact=publication),))


@pytest.mark.parametrize('alias', ['report', 'output'])
def test_pure_bundle_identity_cannot_conflict_with_any_fact_artifact(tmp_path, alias):
    value, store, _ = code_facts(tmp_path)
    materials = prepare_code_publications(value, store)
    conflicting = replace(materials[0].source_bundle, sha256='e' * 64)
    if alias == 'report':
        evidence = ValidationEvidence('proof-code', 'source-check@1', 'a' * 64, 'passed')
        header = DagEvidenceFact('code', 1, evidence, 'fixture', conflicting, 'f' * 64)
        row = replace(value.steps[0], evidence=(evidence,))
        value = replace(value, steps=(row, value.steps[1]), evidence_headers=(header,))
    else:
        output = DagArtifactOutputFact('join', 1, 'source', 'pending', conflicting)
        row = replace(value.steps[1], output_keys=('source',))
        value = replace(value, steps=(value.steps[0], row), outputs=value.outputs + (output,))
    with pytest.raises(WorkflowValidationError, match='dag_code_publication_invalid'):
        validated_code_publications(value, materials)


def test_prepared_reader_binds_exact_historical_generation_and_never_opens_bundle(tmp_path, monkeypatch):
    frozen, _, store, publication, bundle = prepared_code_facts(tmp_path)
    opened = []
    original = store.open_verified
    def only_publication(owner, workspace, artifact):
        opened.append(artifact)
        assert artifact == publication.artifact_id
        return original(owner, workspace, artifact)
    monkeypatch.setattr(store, 'open_verified', only_publication)
    material = prepare_prepared_code_publications(frozen, store)
    assert len(material) == 1 and type(material[0]) is DagPreparedCodeMaterial
    assert material[0].producer == frozen.producers[0].identity
    assert material[0].scope == frozen.scope
    assert material[0].source_bundle == bundle
    assert opened == [publication.artifact_id]
    assert validate_persisted_preparation(frozen, code_materials=material) is frozen


def test_prepared_reader_ignores_unconsumed_publication_even_when_it_is_unavailable(tmp_path, monkeypatch):
    frozen, current, store, publication, _ = prepared_code_facts(tmp_path)
    payload = decode_snapshot(current.definition.snapshot)
    payload['steps'][0]['contract']['output_specs'].append({'output_key': 'unused', 'kind': 'code_revision',
        'required': True, 'result_schema': {'type': 'object'}})
    graph = parse(payload)
    digest = hashlib.sha256(graph.snapshot).hexdigest()
    producer = replace(frozen.producers[0], step=replace(frozen.producers[0].step,
        contract_snapshot=graph.steps[0].contract.snapshot, output_keys=('source', 'unused')))
    unavailable = ArtifactReference('unavailable-unused-publication', 'f' * 64, 100)
    frozen = replace(frozen, scope=replace(frozen.scope, definition_digest=digest),
        workflow=replace(frozen.workflow, definition_snapshot=graph.snapshot, definition_digest=digest),
        producers=(producer,), edges=(replace(frozen.edges[0], definition_digest=digest),),
        producer_outputs=frozen.producer_outputs + (DagGenerationOutput(producer.identity, 'unused', unavailable),))
    looked_up = []
    original = store.get
    def only_consumed(owner, workspace, artifact):
        looked_up.append(artifact)
        assert artifact != unavailable.artifact_id
        return original(owner, workspace, artifact)
    monkeypatch.setattr(store, 'get', only_consumed)
    material = prepare_prepared_code_publications(frozen, store)
    assert len(material) == 1
    assert material[0].publication_artifact == publication
    assert unavailable.artifact_id not in looked_up


@pytest.mark.parametrize('prepared', [False, True])
def test_envelope_read_is_bounded_to_declared_size_plus_one(tmp_path, monkeypatch, prepared):
    if prepared:
        value, _, store, publication, _ = prepared_code_facts(tmp_path)
        call = lambda: prepare_prepared_code_publications(value, store)
    else:
        value, store, _ = code_facts(tmp_path)
        publication = value.outputs[0].publication_artifact
        call = lambda: prepare_code_publications(value, store)
    sizes = []
    original = store.open_verified
    @contextmanager
    def bounded(*args):
        with original(*args) as handle:
            class Reader:
                def read(self, size):
                    sizes.append(size)
                    assert size == publication.size + 1
                    return handle.read(size)
            yield Reader()
    monkeypatch.setattr(store, 'open_verified', bounded)
    assert call()
    assert sizes == [publication.size + 1]


@pytest.mark.parametrize('prepared', [False, True])
def test_snapshot_covers_manifests_open_and_parse_and_acquires_once(tmp_path, monkeypatch, prepared):
    import hub.domain.workflow_dag_code_publications as pure
    import hub.infrastructure.workflow_dag_code_publications as module

    if prepared:
        value, _, store, _, _ = prepared_code_facts(tmp_path)
        call = lambda: prepare_prepared_code_publications(value, store)
    else:
        value, store, _ = code_facts(tmp_path)
        call = lambda: prepare_code_publications(value, store)
    state = {'held': False, 'acquired': 0}
    @contextmanager
    def barrier(root):
        assert root == store.root and not state['held']
        state['held'] = True
        state['acquired'] += 1
        try:
            yield
        finally:
            state['held'] = False
    original_get, original_open, original_parse = store.get, store.open_verified, module.parse_code_publication
    def manifest(*args):
        assert state['held']
        return original_get(*args)
    def content(*args):
        assert state['held']
        return original_open(*args)
    def parse_publication(*args):
        assert state['held']
        return original_parse(*args)
    monkeypatch.setattr(module, 'artifact_snapshot_barrier', barrier)
    monkeypatch.setattr(store, 'get', manifest)
    monkeypatch.setattr(store, 'open_verified', content)
    monkeypatch.setattr(module, 'parse_code_publication', parse_publication)
    monkeypatch.setattr(pure, 'parse_code_publication', parse_publication)
    assert call()
    assert state == {'held': False, 'acquired': 1}


@pytest.mark.parametrize('prepared', [False, True])
def test_preparation_can_share_one_outer_snapshot_without_nested_acquisition(tmp_path, monkeypatch, prepared):
    import hub.infrastructure.workflow_dag_code_publications as module

    if prepared:
        value, _, store, _, _ = prepared_code_facts(tmp_path)
        call = lambda: prepare_prepared_code_publications(value, store, barrier_held=True)
    else:
        value, store, _ = code_facts(tmp_path)
        call = lambda: prepare_code_publications(value, store, barrier_held=True)
    entered = []
    @contextmanager
    def barrier(root):
        entered.append(root)
        yield
    monkeypatch.setattr(module, 'artifact_snapshot_barrier', barrier)
    with code_publication_snapshot(store) as token:
        assert token is None
        assert call()
        assert entered == [store.root]
    assert entered == [store.root]


@pytest.mark.parametrize('prepared', [False, True])
@pytest.mark.parametrize('invalid', [None, 0, 1, 'true', object()])
def test_barrier_held_accepts_only_exact_bool_before_io(tmp_path, monkeypatch, prepared, invalid):
    if prepared:
        value, _, store, _, _ = prepared_code_facts(tmp_path)
        call = lambda: prepare_prepared_code_publications(value, store, barrier_held=invalid)
    else:
        value, store, _ = code_facts(tmp_path)
        call = lambda: prepare_code_publications(value, store, barrier_held=invalid)
    def forbidden(*args):
        raise AssertionError('store IO with malformed barrier flag')
    monkeypatch.setattr(store, 'get', forbidden)
    monkeypatch.setattr(store, 'open_verified', forbidden)
    with pytest.raises(WorkflowRepositoryError, match='dag_code_publication_unavailable'):
        call()


@pytest.mark.parametrize('prepared', [False, True])
@pytest.mark.parametrize('failure', ['manifest', 'open', 'parse'])
def test_snapshot_is_released_when_publication_read_or_parse_fails(tmp_path, monkeypatch, prepared, failure):
    import hub.infrastructure.workflow_dag_code_publications as module

    if prepared:
        value, _, store, _, _ = prepared_code_facts(tmp_path)
        call = lambda: prepare_prepared_code_publications(value, store)
    else:
        value, store, _ = code_facts(tmp_path)
        call = lambda: prepare_code_publications(value, store)
    active = []
    @contextmanager
    def barrier(root):
        active.append(root)
        try:
            yield
        finally:
            active.pop()
    def fail(*args):
        assert active == [store.root]
        if failure == 'parse':
            raise WorkflowValidationError('dag_code_publication_invalid')
        raise OSError('read failed')
    monkeypatch.setattr(module, 'artifact_snapshot_barrier', barrier)
    if failure == 'manifest':
        monkeypatch.setattr(store, 'get', fail)
    elif failure == 'open':
        monkeypatch.setattr(store, 'open_verified', fail)
    else:
        monkeypatch.setattr(module, 'parse_code_publication', fail)
    expected = WorkflowValidationError if failure == 'parse' else WorkflowRepositoryError
    with pytest.raises(expected):
        call()
    assert active == []


def test_snapshot_rejects_store_subclasses_and_store_shaped_objects_without_acquiring(tmp_path, monkeypatch):
    import hub.infrastructure.workflow_dag_code_publications as module

    class DerivedStore(ArtifactStore):
        pass
    class ShapedStore:
        root = tmp_path
    def forbidden(*args):
        raise AssertionError('barrier acquisition for untrusted store')
    monkeypatch.setattr(module, 'artifact_snapshot_barrier', forbidden)
    for store in (DerivedStore(tmp_path), ShapedStore(), None):
        with (pytest.raises(WorkflowRepositoryError, match='dag_code_publication_unavailable'),
              code_publication_snapshot(store)):
            raise AssertionError('untrusted snapshot entered')
