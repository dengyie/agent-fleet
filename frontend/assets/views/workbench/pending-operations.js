import {parseWorkbenchRef, sameWorkbenchRef} from './refs.js';
import {MUSE_PROTOCOLS, museOperationBody} from '../../api/workbench-muse-contracts.js';

const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const ownKeys = (value, keys) => object(value) && Object.keys(value).every(key => keys.includes(key));
const token = value => typeof value === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(value);
const utf8 = value => new TextEncoder().encode(value).length;
const protocols = Object.freeze({platform_turn: 'platform', native_message: 'native', native_queue_submission: 'native', native_queue_mutation: 'native',
  muse_send_v1: 'muse', muse_cancel_v1: 'muse', muse_decision_v1: 'muse'});
export const WORKBENCH_RECOVERY_STATES = Object.freeze(['unknown', 'unknown_unsupported', 'not_found', 'unavailable', 'confirmed', 'rejected']);
function invalid() {const error = new Error('invalid_workbench_operation'); error.code = 'invalid_workbench_operation'; throw error;}
function freeze(value) {if (value && typeof value === 'object') {Object.values(value).forEach(freeze); Object.freeze(value);} return value;}
const text = (value, maximum) => typeof value === 'string' && !!value.trim() && !value.includes('\0') && utf8(value) <= maximum;
const decimal = value => typeof value === 'string' && /^(0|[1-9]\d{0,18})$/.test(value) && BigInt(value) <= 9223372036854775807n;
const actionFields = Object.freeze({edit: ['type', 'item_id', 'text'], move: ['type', 'item_id', 'before_id'],
  pause: ['type', 'item_id'], resume: ['type', 'item_id'], cancel: ['type', 'item_id'], acknowledge_failure: ['type', 'command_id']});

function payloadFor(protocol, payload) {
  if (protocol === 'native_runtime_queue_fallback') {
    const fields = ['client_token', 'parent_request_id'];
    if (!ownKeys(payload, fields) || Object.keys(payload).length !== fields.length || !token(payload.client_token) ||
        typeof payload.parent_request_id !== 'string' || !/^ri_[a-f0-9]{32}$/.test(payload.parent_request_id)) invalid();
    return Object.fromEntries(fields.map(field => [field, payload[field]]));
  }
  if (['native_runtime_steer', 'native_runtime_interrupt'].includes(protocol)) {
    const fields = protocol === 'native_runtime_steer' ? ['client_token', 'expected_runtime_generation', 'text']
      : ['client_token', 'expected_runtime_generation'];
    if (!ownKeys(payload, fields) || Object.keys(payload).length !== fields.length || !token(payload.client_token) ||
        typeof payload.expected_runtime_generation !== 'string' || !/^rig_[a-f0-9]{64}$/.test(payload.expected_runtime_generation) ||
        protocol === 'native_runtime_steer' && (!text(payload.text, 8000) || [...payload.text].length > 2000 ||
          /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(payload.text))) invalid();
    return Object.fromEntries(fields.map(field => [field, payload[field]]));
  }
  if (MUSE_PROTOCOLS.includes(protocol)) {
    const body = museOperationBody(protocol, payload);
    // The journal stores the immutable source operation payload. The HTTP
    // envelope adds schema_version at dispatch time, so keep it out of the
    // canonical operation identity and restore path.
    return Object.fromEntries(Object.entries(body).filter(([key]) => key !== 'schema_version'));
  }
  if (protocol === 'native_queue_mutation') {
    if (!ownKeys(payload, ['request_id', 'expected_revision', 'action']) || !token(payload.request_id) || !decimal(payload.expected_revision) || payload.expected_revision === '0') invalid();
    const action = payload.action;
    if (!object(action) || !Object.hasOwn(actionFields, action.type) || !ownKeys(action, actionFields[action.type]) ||
        Object.keys(action).length !== actionFields[action.type].length) invalid();
    for (const key of ['item_id', 'before_id', 'command_id']) {
      if (Object.hasOwn(action, key) && !(key === 'before_id' && action[key] === null) && !token(action[key])) invalid();
    }
    if (action.type === 'edit' && (!text(action.text, 8000) || [...action.text].length > 2000)) invalid();
    if (action.text !== undefined && action.type !== 'edit') invalid();
  } else {
    const platform = protocol === 'platform_turn';
    if (!ownKeys(payload, platform ? ['text', 'client_token', 'overrides', 'memory_context'] : ['text', 'client_token']) ||
        !token(payload.client_token) || !text(payload.text, platform ? 65536 : 8000) || !platform && [...payload.text].length > 2000) invalid();
    if (payload.overrides !== undefined && (!ownKeys(payload.overrides, ['model_profile_id']) || !token(payload.overrides.model_profile_id))) invalid();
    if (payload.memory_context !== undefined) {
      const context = payload.memory_context;
      if (!ownKeys(context, ['enabled', 'memory_ids', 'revisions', 'max_items', 'max_bytes']) || context.enabled !== true ||
          !Array.isArray(context.memory_ids) || context.memory_ids.length > 100 || context.memory_ids.some(value => !token(value)) ||
          !ownKeys(context.revisions, context.memory_ids) || Object.values(context.revisions).some(value => !Number.isSafeInteger(value) || value < 1) ||
          !Number.isSafeInteger(context.max_items) || context.max_items < 1 || context.max_items > 100 ||
          !Number.isSafeInteger(context.max_bytes) || context.max_bytes < 1 || context.max_bytes > 65536) invalid();
    }
  }
  if (utf8(JSON.stringify(payload)) > 98304) invalid();
  return JSON.parse(JSON.stringify(payload));
}

export function parsePendingOperation(value) {
  if (!ownKeys(value, ['protocol', 'ref', 'payload', 'createdAt']) || !Object.hasOwn(protocols, value.protocol) ||
      !Number.isSafeInteger(value.createdAt) || value.createdAt < 0) invalid();
  const ref = parseWorkbenchRef(value.ref);
  if (ref.kind !== protocols[value.protocol]) invalid();
  const payload = payloadFor(value.protocol, value.payload), key = payload.client_token || payload.request_id;
  return freeze({protocol: value.protocol, ref, payload, createdAt: value.createdAt,
    id: value.protocol + ':' + key, recoveryState: 'unknown'});
}

export function parseNativeSessionPendingOperation(value, sessionId) {
  if (!ownKeys(value, ['protocol', 'ref', 'payload', 'createdAt']) ||
      !['native_runtime_steer', 'native_runtime_interrupt', 'native_runtime_queue_fallback'].includes(value.protocol) ||
      !ownKeys(value.ref, ['kind', 'id']) || value.ref.kind !== 'native_session' || value.ref.id !== sessionId ||
      !Number.isSafeInteger(value.createdAt) || value.createdAt < 0) invalid();
  const payload = payloadFor(value.protocol, value.payload), ref = {kind: 'native_session', id: sessionId};
  return freeze({protocol: value.protocol, ref, payload, createdAt: value.createdAt,
    id: value.protocol + ':' + payload.client_token, recoveryState: 'unknown'});
}

export function workbenchOperationIdentity(operation) {
  // Explicit schema construction gives a stable byte representation; user
  // supplied object-property insertion order must not change retry identity.
  function stable(value) {
    if (Array.isArray(value)) return value.map(stable);
    if (!object(value)) return value;
    return Object.fromEntries(Object.keys(value).sort().map(key => [key, stable(value[key])]));
  }
  return JSON.stringify(stable({protocol: operation.protocol, ref: operation.ref, payload: operation.payload, createdAt: operation.createdAt}));
}

// Callers supply source-owned GET adapters with independent proof validation.
// Per-operation unsupported protocols remain explicit. The queue's existing
// POST lookup is ineligible for restoration and background recovery.
export function createWorkbenchRecovery({journal, receipts = {}, identitySignal, onChange = () => {}}) {
  let disposed = false, suspended = false, generation = 0;
  const running = new Map(), controllers = new Set();
  function stop() {generation++; for (const controller of controllers) controller.abort(); controllers.clear(); running.clear();}
  const unsubscribe = journal.subscribe?.(() => stop());
  const onIdentity = () => {suspended = true; stop();};
  identitySignal?.addEventListener('abort', onIdentity, {once: true});
  if (identitySignal?.aborted) onIdentity();
  const current = version => !disposed && !suspended && version === generation && !identitySignal?.aborted && !journal.status().revoked;
  async function recoverOne(operation, version) {
    if (!current(version) || operation.recoveryState === 'confirmed' || running.has(operation.id)) return;
    const adapter = Object.hasOwn(receipts, operation.protocol) ? receipts[operation.protocol] : null;
    const input = {ref: Object.freeze({...operation.ref}),
      token: operation.payload.client_token || operation.payload.request_id,
      payload: freeze(JSON.parse(JSON.stringify(operation.payload))), operationId: operation.id};
    if (adapter?.method !== 'GET' || typeof adapter.read !== 'function' ||
        typeof adapter.supports === 'function' && adapter.supports(input) !== true) {
      await journal.setOperationRecovery(operation.id, 'unknown_unsupported');
      if (current(version)) onChange({state: 'unknown_unsupported', operationId: operation.id});
      return;
    }
    const controller = new AbortController(); controllers.add(controller);
    const task = (async () => {
      let state = 'unknown';
      try {
        const result = await adapter.read({...input, signal: controller.signal});
        if (!current(version) || controller.signal.aborted) return;
        if (!object(result) || !['confirmed', 'not_found', 'unknown', 'rejected', 'unavailable'].includes(result.state)) throw new Error('invalid_workbench_receipt');
        if (['confirmed', 'rejected'].includes(result.state) && (result.operationId !== operation.id || !sameWorkbenchRef(result.ref, operation.ref) ||
            !object(result.payload) || workbenchOperationIdentity({...operation, payload: result.payload}) !== workbenchOperationIdentity(operation))) throw new Error('mismatched_workbench_receipt');
        state = result.state;
      } catch (error) {
        if (!current(version) || controller.signal.aborted) return;
        state = error?.status === 404 ? 'not_found' : 'unavailable';
      }
      if (!current(version)) return;
      // Journal confirmation is monotonic in the same IDB transaction. A
      // previously started 404 cannot resurrect or downgrade a confirmed op.
      if (state === 'confirmed') await journal.confirmOperation(operation.id);
      else await journal.setOperationRecovery(operation.id, state);
      if (current(version)) onChange({state, operationId: operation.id});
    })();
    running.set(operation.id, task);
    try {await task;} finally {if (running.get(operation.id) === task) running.delete(operation.id); controllers.delete(controller);}
  }
  return {
    async recover(id) {
      const version = generation;
      if (!current(version)) return;
      const {operations} = await journal.readOperations();
      for (const operation of operations) {
        if (!current(version)) return;
        if (!id || operation.id === id) await recoverOne(operation, version);
      }
    },
    suspend() {if (disposed || suspended) return; suspended = true; stop();},
    resume() {if (disposed || identitySignal?.aborted) return; suspended = false; return this.recover();},
    dispose() {if (disposed) return; disposed = true; stop(); unsubscribe?.(); identitySignal?.removeEventListener('abort', onIdentity);},
  };
}
