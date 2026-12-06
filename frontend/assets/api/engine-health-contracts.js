/* Strict, read-only engine selection explanation DTOs. */
const REASONS = new Set([
  'owner_forbidden', 'node_disabled', 'workspace_forbidden', 'template_forbidden', 'offer_missing',
  'platform_mismatch', 'software_mismatch', 'capability_unavailable', 'revision_mismatch',
  'input_unreachable', 'residency_forbidden', 'offer_stale', 'node_unhealthy', 'policy_forbidden',
  'capacity_exhausted', 'resource_evidence_missing', 'memory_insufficient', 'disk_insufficient',
  'engine_family_mismatch', 'engine_manual_target_mismatch', 'engine_account_not_ready',
  'engine_health_missing', 'engine_account_mismatch', 'engine_health_boot_mismatch',
  'engine_health_stale', 'engine_auth_expired', 'engine_auth_unavailable', 'engine_unhealthy',
  'engine_quota_blocked', 'engine_quota_unknown', 'engine_capacity_exhausted',
]);
const FAMILIES = new Set(['codex', 'claude_code', 'hermes', 'pi', 'zcode', 'agy']);
const HEX = /^[a-f0-9]{64}$/;
function invalid(label) {
  const error = new Error('invalid_engine_health:' + label);
  error.code = 'invalid_engine_health';
  throw error;
}
function object(value, label) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) invalid(label);
  return value;
}
function exact(value, fields, label) {
  object(value, label);
  if (Object.keys(value).length !== fields.length || fields.some(key => !Object.hasOwn(value, key))) invalid(label);
  return value;
}
function text(value, label, max = 128) {
  if (typeof value !== 'string' || !value || value.length > max ||
      /[\x00-\x1f\x7f\ud800-\udfff]/u.test(value) || new TextEncoder().encode(value).length > max) invalid(label);
  return value;
}
function account(value, label) {
  if (typeof value !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/.test(value)) invalid(label);
  return value;
}
function digest(value, label) {
  if (typeof value !== 'string' || !HEX.test(value)) invalid(label);
  return value;
}
function integer(value, label, min = 0, max = Number.MAX_SAFE_INTEGER) {
  if (!Number.isSafeInteger(value) || value < min || value > max) invalid(label);
  return value;
}
function nodeIdentity(value, label) {
  // Match the original Python identity boundary: Unicode code points, bytes,
  // and Cc/Cs categories have different bounds from Workflow references.
  if (typeof value !== 'string' || !value || [...value].length > 256 ||
      /[\p{Cc}\p{Cs}]/u.test(value) || new TextEncoder().encode(value).length > 1024) invalid(label);
  return value;
}

export function engineHealthQuery(value) {
  exact(value, ['workspace_id', 'definition_digest', 'step_key'], 'query');
  return Object.freeze({
    workspace_id: text(value.workspace_id, 'query.workspace_id'),
    definition_digest: digest(value.definition_digest, 'query.definition_digest'),
    step_key: text(value.step_key, 'query.step_key'),
  });
}

function proposal(value) {
  const fields = ['node_id', 'account_ref', 'family', 'observation_revision', 'observation_digest',
    'policy_priority', 'held_slots', 'capacity', 'received_s', 'quota_state', 'unknown_quota_acknowledged'];
  exact(value, fields, 'proposal');
  const result = {
    node_id: nodeIdentity(value.node_id, 'proposal.node_id'),
    account_ref: account(value.account_ref, 'proposal.account_ref'),
    family: value.family,
    observation_revision: value.observation_revision,
    observation_digest: digest(value.observation_digest, 'proposal.observation_digest'),
    policy_priority: integer(value.policy_priority, 'proposal.policy_priority', -1000000, 1000000),
    held_slots: integer(value.held_slots, 'proposal.held_slots'),
    capacity: integer(value.capacity, 'proposal.capacity', 1, 1024),
    received_s: value.received_s,
    quota_state: value.quota_state,
    unknown_quota_acknowledged: value.unknown_quota_acknowledged,
  };
  if (!FAMILIES.has(result.family) || typeof result.observation_revision !== 'string' ||
      !/^[1-9][0-9]{0,15}$/.test(result.observation_revision) ||
      BigInt(result.observation_revision) > BigInt(Number.MAX_SAFE_INTEGER) ||
      typeof result.received_s !== 'number' || !Number.isFinite(result.received_s) || result.received_s < 0 || result.received_s > 253402300799 ||
      !['ok', 'warning', 'unknown'].includes(result.quota_state) ||
      typeof result.unknown_quota_acknowledged !== 'boolean' ||
      result.unknown_quota_acknowledged !== (result.quota_state === 'unknown') ||
      result.held_slots >= result.capacity) invalid('proposal');
  return Object.freeze(result);
}

function exclusion(value) {
  exact(value, ['node_id', 'account_ref', 'reason_code'], 'exclusion');
  const nodeId = value.node_id === null ? null : nodeIdentity(value.node_id, 'exclusion.node_id');
  const accountRef = value.account_ref === null ? null : account(value.account_ref, 'exclusion.account_ref');
  if (typeof value.reason_code !== 'string' || !REASONS.has(value.reason_code) ||
      (nodeId === null && (accountRef !== null || value.reason_code !== 'owner_forbidden')) ||
      (nodeId !== null && accountRef === null && ![
        'owner_forbidden', 'node_unhealthy', 'node_disabled', 'workspace_forbidden', 'template_forbidden', 'offer_missing', 'platform_mismatch',
        'software_mismatch', 'capability_unavailable', 'revision_mismatch', 'input_unreachable',
        'residency_forbidden', 'offer_stale', 'policy_forbidden', 'capacity_exhausted',
        'resource_evidence_missing', 'memory_insufficient', 'disk_insufficient', 'engine_health_missing',
      ].includes(value.reason_code))) invalid('exclusion');
  return Object.freeze({node_id: nodeId, account_ref: accountRef, reason_code: value.reason_code});
}

function same(left, right) {
  return JSON.stringify(left) === JSON.stringify(right);
}

export function parseEngineHealthExplanation(value) {
  exact(value, ['ok', 'explanation'], 'response');
  if (value.ok !== true) invalid('response.ok');
  const data = exact(value.explanation, ['selected', 'proposals', 'exclusions'], 'explanation');
  if (!Array.isArray(data.proposals) || !Array.isArray(data.exclusions) ||
      data.proposals.length + data.exclusions.length > 256) invalid('explanation.limit');
  const proposals = data.proposals.map(proposal);
  const exclusions = data.exclusions.map(exclusion);
  const ids = new Set();
  for (const item of proposals) {
    const key = item.node_id + '\0' + item.account_ref;
    if (ids.has(key)) invalid('explanation.duplicates');
    ids.add(key);
  }
  if (data.selected === null ? proposals.length !== 0 : proposals.length === 0 || !same(proposal(data.selected), proposals[0])) {
    invalid('explanation.selected');
  }
  return Object.freeze({selected: proposals[0] || null, proposals: Object.freeze(proposals),
    exclusions: Object.freeze(exclusions)});
}
