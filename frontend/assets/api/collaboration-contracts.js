/* Strict, public DTO contracts for the collaboration workbench. */
function invalid(label) { const error = new Error('invalid_collaboration_dto:' + label); error.code = 'invalid_collaboration_dto'; throw error; }
function object(value, label) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) invalid(label);
  return value;
}
function fields(value, required, optional, label) {
  object(value, label); const allowed = new Set(required.concat(optional || []));
  if (Object.keys(value).some(key => !allowed.has(key)) || required.some(key => !Object.prototype.hasOwnProperty.call(value, key))) invalid(label);
  return value;
}
function text(value, label, max = 256) {
  if (typeof value !== 'string' || !value || value.length > max || /[\x00-\x1f\x7f\ud800-\udfff]/u.test(value)) invalid(label);
  return value;
}
function nullableText(value, label, max = 256) { return value === null ? null : text(value, label, max); }
function integer(value, label, min = 0, max = Number.MAX_SAFE_INTEGER) {
  if (!Number.isSafeInteger(value) || value < min || value > max) invalid(label); return value;
}
function amount(value, label) { if (typeof value === 'string' && /^(0|[1-9][0-9]{0,19})$/.test(value) && BigInt(value) > BigInt(Number.MAX_SAFE_INTEGER)) return value; return integer(value,label); }
function gitObject(value,label) { if (typeof value !== 'string' || !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(value)) invalid(label); return value; }
function bool(value, label) { if (typeof value !== 'boolean') invalid(label); return value; }
function digest(value, label = 'digest') { if (typeof value !== 'string' || !/^[a-f0-9]{64}$/.test(value)) invalid(label); return value; }
function time(value, label = 'time') {
  if (typeof value !== 'string' || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/.test(value) || !Number.isFinite(Date.parse(value)) || new Date(value).toISOString() !== value) invalid(label);
  return value;
}
function enumValue(value, allowed, label) { if (!allowed.includes(value)) invalid(label); return value; }
function array(value, label, max, parser, min = 0) {
  if (!Array.isArray(value) || value.length < min || value.length > max) invalid(label);
  return value.map(parser);
}
function unique(values, key, label) { if (new Set(values.map(key)).size !== values.length) invalid(label); return values; }
const EXECUTION = ['queued', 'running', 'waiting_node', 'waiting_external', 'waiting_approval', 'paused', 'cancelling', 'succeeded', 'failed', 'unknown', 'cancelled'];
const VALIDATION = ['not_requested', 'pending', 'passed', 'failed', 'inconclusive'];
const ACCEPTANCE = ['not_requested', 'pending', 'accepted', 'rejected'];
const DELIVERY = ['needs_reconciliation', 'execution_failed', 'cancelled', 'in_progress', 'validation_failed', 'awaiting_validation', 'rejected', 'awaiting_acceptance', 'delivered'];
const KINDS = ['native_run', 'coding_task', 'fixed_tool', 'validation', 'external_agent'];
const READINESS = ['registration_required', 'registration_stale', 'dispatch_disabled', 'input_resolution_required', 'executor_missing', 'executor_unavailable', 'executor_unsupported'];

function reference(value, label = 'reference') {
  object(value, label);
  const kind = text(value.kind, label + '.kind', 32);
  if (kind === 'artifact') {
    fields(value, ['ref_key', 'kind', 'artifact_id', 'sha256', 'size'], [], label);
    return {ref_key: text(value.ref_key, label + '.ref_key'), kind, artifact_id: text(value.artifact_id, label + '.artifact_id'), sha256: digest(value.sha256), size: integer(value.size, label + '.size')};
  }
  if (kind === 'code_revision') {
    fields(value, ['ref_key', 'kind', 'repository_id', 'base_commit', 'head_commit', 'tree_id', 'source_bundle'], [], label);
    return {ref_key: text(value.ref_key, label + '.ref_key'), kind, repository_id: text(value.repository_id, label + '.repository_id'),
      base_commit: gitObject(value.base_commit, label + '.base_commit'), head_commit: gitObject(value.head_commit, label + '.head_commit'),
      tree_id: gitObject(value.tree_id, label + '.tree_id'), source_bundle: artifact(value.source_bundle, label + '.source_bundle')};
  }
  if (kind === 'prior_step_output') {
    fields(value, ['ref_key', 'kind', 'step_key', 'output_key'], [], label);
    return {ref_key: text(value.ref_key, label + '.ref_key'), kind, step_key: text(value.step_key, label + '.step_key'), output_key: text(value.output_key, label + '.output_key')};
  }
  invalid(label + '.kind');
}
function summary(value, label = 'summary') {
  fields(value, ['workflow_id', 'workspace_id', 'template_id', 'template_revision', 'execution_state', 'validation_state', 'acceptance_state', 'revision', 'reason_code', 'created_at', 'updated_at'], [], label);
  return {workflow_id: text(value.workflow_id, label + '.workflow_id'), workspace_id: text(value.workspace_id, label + '.workspace_id'), template_id: text(value.template_id, label + '.template_id'), template_revision: integer(value.template_revision, label + '.template_revision', 1),
    execution_state: enumValue(value.execution_state, EXECUTION, label + '.execution_state'), validation_state: enumValue(value.validation_state, VALIDATION, label + '.validation_state'), acceptance_state: enumValue(value.acceptance_state, ACCEPTANCE, label + '.acceptance_state'), revision: integer(value.revision, label + '.revision', 1), reason_code: nullableText(value.reason_code, label + '.reason_code'), created_at: time(value.created_at, label + '.created_at'), updated_at: time(value.updated_at, label + '.updated_at')};
}
function stepTemplate(value) {
  fields(value, ['step_key', 'kind'], ['node_label', 'target_ref'], 'template_step');
  const result = {step_key: text(value.step_key, 'template_step.step_key'), kind: enumValue(value.kind, KINDS, 'template_step.kind')};
  if (Object.prototype.hasOwnProperty.call(value, 'node_label')) result.node_label = nullableText(value.node_label, 'template_step.node_label');
  if (Object.prototype.hasOwnProperty.call(value, 'target_ref')) result.target_ref = text(value.target_ref, 'template_step.target_ref', 512);
  return result;
}
function parseTemplate(item) {
  fields(item, ['template_id', 'revision', 'workspace_id', 'definition_digest', 'policy_revision', 'input_refs', 'steps', 'execution_ready', 'readiness_code'], [], 'template');
  const steps = unique(array(item.steps, 'template.steps', 8, stepTemplate, 1), step => step.step_key, 'template.step_duplicates');
  return {template_id: text(item.template_id, 'template.template_id'), revision: integer(item.revision, 'template.revision', 1), workspace_id: nullableText(item.workspace_id, 'template.workspace_id'), definition_digest: digest(item.definition_digest, 'template.definition_digest'), policy_revision: integer(item.policy_revision, 'template.policy_revision', 1), input_refs: unique(array(item.input_refs, 'template.input_refs', 16, ref => reference(ref, 'template.input_ref')), ref => ref.ref_key, 'template.input_duplicates'), steps, execution_ready: bool(item.execution_ready, 'template.execution_ready'), readiness_code: item.readiness_code === null ? null : enumValue(item.readiness_code, READINESS, 'template.readiness_code')};
}
function envelope(value, key, label) { fields(value, ['ok', key], [], label); if (value.ok !== true) invalid(label + '.ok'); return value[key]; }
export function parseCollaborationTemplates(value) { return {ok: true, templates: array(envelope(value, 'templates', 'templates_response'), 'templates', 100, parseTemplate)}; }
export function parseCollaborationCapabilities(value) {
  const data = envelope(value, 'capabilities', 'capabilities_response'); fields(data, ['enabled', 'can_create', 'can_control', 'can_accept'], [], 'capabilities');
  return {ok: true, capabilities: {enabled: bool(data.enabled, 'capabilities.enabled'), can_create: bool(data.can_create, 'capabilities.can_create'), can_control: bool(data.can_control, 'capabilities.can_control'), can_accept: bool(data.can_accept, 'capabilities.can_accept')}};
}
export function parseCollaborationPage(value) {
  fields(value, ['ok', 'workflows', 'next_cursor'], [], 'page_response'); if (value.ok !== true) invalid('page_response.ok');
  const rows = unique(array(value.workflows, 'workflows', 50, item => summary(item, 'workflow')), item => item.workflow_id, 'workflow_duplicates');
  return {ok: true, workflows: rows, next_cursor: value.next_cursor === null ? null : text(value.next_cursor, 'next_cursor', 512)};
}
function artifact(value, label) { fields(value, ['artifact_id', 'sha256', 'size'], ['content_digest'], label); const result = {artifact_id: text(value.artifact_id, label + '.artifact_id'), sha256: digest(value.sha256, label + '.sha256'), size: integer(value.size, label + '.size')}; if ('content_digest' in value) result.content_digest = digest(value.content_digest, label + '.content_digest'); return result; }
function detailedStep(value) {
  fields(value, ['step_key', 'generation', 'kind', 'execution_state', 'validation_state', 'subject_digest', 'reason_code', 'outputs', 'evidence', 'target_ref', 'node_label', 'executor_ref', 'source_session_ref', 'input_refs', 'input_sources', 'inputs_resolved'], [], 'detail_step');
  const executor = value.executor_ref === null ? null : (() => { fields(value.executor_ref, ['id', 'revision'], [], 'executor_ref'); return {id: text(value.executor_ref.id, 'executor_ref.id'), revision: integer(value.executor_ref.revision, 'executor_ref.revision', 1)}; })();
  const evidence = array(value.evidence, 'detail_step.evidence', 32, item => { fields(item, ['evidence_key', 'validator_ref', 'subject_digest', 'source', 'result', 'report'], [], 'evidence'); return {evidence_key: text(item.evidence_key, 'evidence.evidence_key'), validator_ref: text(item.validator_ref, 'evidence.validator_ref'), subject_digest: digest(item.subject_digest, 'evidence.subject_digest'), source: text(item.source, 'evidence.source'), result: enumValue(item.result, ['passed','failed','inconclusive'], 'evidence.result'), report: artifact(item.report, 'evidence.report')}; });
  return {step_key: text(value.step_key, 'detail_step.step_key'), generation: integer(value.generation, 'detail_step.generation', 1), kind: enumValue(value.kind, KINDS, 'detail_step.kind'), execution_state: enumValue(value.execution_state, EXECUTION.concat(['pending','ready','dispatching']), 'detail_step.execution_state'), validation_state: enumValue(value.validation_state, VALIDATION, 'detail_step.validation_state'), subject_digest: value.subject_digest === null ? null : digest(value.subject_digest, 'detail_step.subject_digest'), reason_code: nullableText(value.reason_code, 'detail_step.reason_code'), outputs: array(value.outputs, 'detail_step.outputs', 16, item => { fields(item, ['output_key', 'artifact_id', 'sha256', 'size'], [], 'output'); return {output_key: text(item.output_key, 'output.output_key'), artifact_id: text(item.artifact_id, 'output.artifact_id'), sha256: digest(item.sha256, 'output.sha256'), size: integer(item.size, 'output.size')}; }), evidence, target_ref: nullableText(value.target_ref, 'detail_step.target_ref', 512), node_label: nullableText(value.node_label, 'detail_step.node_label'), executor_ref: executor, source_session_ref: nullableText(value.source_session_ref, 'detail_step.source_session_ref', 512), input_refs: array(value.input_refs, 'detail_step.input_refs', 16, ref => reference(ref, 'step.input_ref')), input_sources: array(value.input_sources, 'detail_step.input_sources', 16, ref => reference(ref, 'step.input_source')), inputs_resolved: bool(value.inputs_resolved, 'detail_step.inputs_resolved')};
}
export function parseCollaborationDetail(value) {
  const data = envelope(value, 'workflow', 'detail_response'); fields(data, ['workflow_id', 'workspace_id', 'template_id', 'template_revision', 'execution_state', 'validation_state', 'acceptance_state', 'revision', 'reason_code', 'created_at', 'updated_at', 'delivery_state', 'delivery_digest', 'budget', 'cancel_requested', 'pause_requested', 'admission_mode', 'definition_digest', 'source_session_ref', 'input_refs', 'steps', 'execution_ready', 'readiness_code'], [], 'detail');
  const base = summary(Object.fromEntries(['workflow_id', 'workspace_id', 'template_id', 'template_revision', 'execution_state', 'validation_state', 'acceptance_state', 'revision', 'reason_code', 'created_at', 'updated_at'].map(key => [key, data[key]])), 'detail_summary');
  return {ok: true, workflow: {...base, delivery_state: enumValue(data.delivery_state, DELIVERY, 'detail.delivery_state'), delivery_digest: digest(data.delivery_digest, 'detail.delivery_digest'), budget: array(data.budget, 'detail.budget', 8, row => { fields(row, ['step_key', 'reserved_tokens', 'reserved_requests', 'charged_tokens', 'charged_requests', 'settlement', 'cost', 'cost_state'], [], 'budget'); return {step_key: text(row.step_key, 'budget.step_key'), reserved_tokens: amount(row.reserved_tokens,'budget.reserved_tokens'), reserved_requests: amount(row.reserved_requests,'budget.reserved_requests'), charged_tokens: row.charged_tokens === null ? null : amount(row.charged_tokens,'budget.charged_tokens'), charged_requests: row.charged_requests === null ? null : amount(row.charged_requests,'budget.charged_requests'), settlement: enumValue(row.settlement,['reserved','unknown','settled'],'budget.settlement'), cost: row.cost === null ? null : text(row.cost, 'budget.cost',64), cost_state: enumValue(row.cost_state,['unknown','known'],'budget.cost_state')}; }), cancel_requested: bool(data.cancel_requested, 'detail.cancel_requested'), pause_requested: bool(data.pause_requested, 'detail.pause_requested'), admission_mode: enumValue(data.admission_mode, ['open', 'drain', 'frozen'], 'detail.admission_mode'), definition_digest: digest(data.definition_digest, 'detail.definition_digest'), source_session_ref: nullableText(data.source_session_ref, 'detail.source_session_ref', 512), input_refs: array(data.input_refs, 'detail.input_refs', 16, ref => reference(ref, 'detail.input_ref')), steps: unique(array(data.steps, 'detail.steps', 8, detailedStep, 1), step => step.step_key, 'detail.step_duplicates'), execution_ready: bool(data.execution_ready, 'detail.execution_ready'), readiness_code: data.readiness_code === null ? null : enumValue(data.readiness_code, READINESS, 'detail.readiness_code')}};
}
export function parseCollaborationCreate(value) { const workflow = envelope(value, 'workflow', 'create_response'); return {ok: true, workflow: summary(workflow, 'create.workflow')}; }
export function parseCollaborationLookup(value, clientToken) {
  const operation = envelope(value, 'operation', 'lookup_response');
  if (operation === null) return {ok:true,operation:null};
  fields(operation, ['operation_type','workflow_id','client_token','request_digest'], [], 'lookup_operation');
  const result = {operation_type:enumValue(operation.operation_type,['create','control','step','acceptance'],'lookup_operation.operation_type'),workflow_id:text(operation.workflow_id,'lookup_operation.workflow_id',128),client_token:text(operation.client_token,'lookup_operation.client_token',128),request_digest:digest(operation.request_digest,'lookup_operation.request_digest')};
  if (clientToken !== undefined && result.client_token !== clientToken) invalid('lookup_operation.client_token');
  return {ok:true,operation:result};
}
export function collaborationCreateBody(value) {
  fields(value, ['template_id','revision','workspace_id','input_refs','client_token','expected_policy_revision'], [], 'create_request');
  if (!/^[A-Za-z0-9_-]{1,128}$/.test(value.client_token)) invalid('create_request.client_token');
  return {template_id:text(value.template_id,'create_request.template_id'), revision:integer(value.revision,'create_request.revision',1), workspace_id:text(value.workspace_id,'create_request.workspace_id'), input_refs:array(value.input_refs,'create_request.input_refs',16,ref=>reference(ref,'create_request.input_ref')), client_token:value.client_token, expected_policy_revision:integer(value.expected_policy_revision,'create_request.expected_policy_revision',1)};
}
export { EXECUTION as COLLABORATION_EXECUTION_STATES, VALIDATION as COLLABORATION_VALIDATION_STATES, ACCEPTANCE as COLLABORATION_ACCEPTANCE_STATES };
