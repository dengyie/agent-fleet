import {parseWorkbenchRef, sameWorkbenchRef} from '../views/workbench/refs.js';

const kinds = Object.freeze({platform_turn: 'platform', native_message: 'native',
  native_queue_submission: 'native', native_queue_mutation: 'native'});
const algorithms = Object.freeze({platform_turn: 'sha256-utf8-text-v1', native_message: 'sha256-ascii-json-text-v1',
  native_queue_submission: 'sha256-utf8-text-v1', native_queue_mutation: 'sha256-utf8-json-queue-mutation-v1'});
const executionStates = Object.freeze({
  platform_turn: ['queued', 'running', 'waiting_node', 'waiting_task', 'waiting_approval', 'paused', 'cancelling', 'succeeded', 'failed', 'unknown', 'cancelled'],
  native_message: ['queued', 'pending', 'delivered', 'accepted', 'executing', 'succeeded', 'already_finished', 'failed', 'rejected', 'expired'],
  native_queue_submission: ['pending', 'paused', 'blocked', 'committed', 'running', 'unknown', 'succeeded', 'failed', 'rejected', 'cancelled', 'expired'],
});
const rejections = Object.freeze({queue_changed: 409, queue_rate_limited: 429, invalid_queue_action: 409,
  queue_item_not_found: 404, queue_already_committed: 409, queue_target_changed: 409});
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const exact = (value, keys) => object(value) && Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));
const digest = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
const freeze = value => {if (object(value) || Array.isArray(value)) {Object.values(value).forEach(freeze); Object.freeze(value);} return value;};
function invalid() {const error = new Error('invalid_workbench_receipt'); error.code = 'invalid_workbench_receipt'; throw error;}
function aborted() {throw new DOMException('Aborted', 'AbortError');}

function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (!object(value)) return value;
  return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]));
}
async function sha256(text, {ascii = false} = {}) {
  // Python ensure_ascii=True escapes every non-ASCII code unit, including DEL
  // and both halves of astral characters. JSON.stringify alone is different.
  if (ascii) text = text.replace(/[\u007f-\uffff]/g, character => '\\u' + character.charCodeAt(0).toString(16).padStart(4, '0'));
  // TextEncoder silently substitutes lone surrogates; a Python UTF-8 writer
  // rejects them. Never confirm a different string through that substitution.
  else if (/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u.test(text)) invalid();
  const bytes = new TextEncoder().encode(text);
  const hash = await globalThis.crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('');
}

function verifiedReceipt(value, {protocol, ref, tokenDigest, payloadDigest}) {
  const mutation = protocol === 'native_queue_mutation', platform = protocol === 'platform_turn';
  const keys = ['state', 'accepted', 'kind', 'protocol', 'ref', 'token_digest', 'proof', 'execution_state'];
  if (platform) keys.push('proof_scope');
  if (mutation && value?.state === 'rejected') keys.push('http_status', 'error_code');
  if (!exact(value, keys) || !['confirmed', 'rejected'].includes(value.state) ||
      value.accepted !== (value.state === 'confirmed') || value.kind !== kinds[protocol] || value.protocol !== protocol ||
      !sameWorkbenchRef(value.ref, ref) || value.token_digest !== tokenDigest ||
      !exact(value.proof, ['algorithm', 'digest']) || value.proof.algorithm !== algorithms[protocol] ||
      !digest(value.proof.digest) || value.proof.digest !== payloadDigest) invalid();
  if (platform && value.proof_scope !== 'text_and_token_v1') invalid();
  if (mutation) {
    if (value.execution_state !== null || value.state === 'rejected' &&
        (!Object.hasOwn(rejections, value.error_code) || value.http_status !== rejections[value.error_code])) invalid();
  } else if (value.state !== 'confirmed' || !executionStates[protocol].includes(value.execution_state)) invalid();
  return value.state;
}

// Only this adapter constructs the recovery DTO, after comparing independently
// derived source/protocol/token/body identities with a source-owned GET proof.
// Neither a source status nor an echoed token/body is evidence of submission.
export function createWorkbenchReceiptAdapters({api, getHandle, accountId = null, identitySignal} = {}) {
  const owner = typeof accountId === 'string' && accountId.length > 0 ? accountId : null;
  return Object.freeze(Object.fromEntries(Object.keys(kinds).map(protocol => [protocol, Object.freeze({
    method: 'GET',
    supports({payload} = {}) {
      if (typeof api?.getWorkbenchReceipt !== 'function' || typeof getHandle !== 'function' ||
          typeof globalThis.crypto?.subtle?.digest !== 'function') return false;
      if (protocol === 'native_queue_mutation') return owner !== null;
      // The platform writer did not retain overrides/memory_context. Its
      // text-only proof must not confirm a richer immutable operation.
      return protocol !== 'platform_turn' || exact(payload, ['text', 'client_token']);
    },
    async read({ref: suppliedRef, token, payload, operationId, signal}) {
      const current = handle => {
        if (signal?.aborted || identitySignal?.aborted) aborted();
        if (getHandle() !== handle) invalid();
      };
      const ref = parseWorkbenchRef(suppliedRef), handle = getHandle();
      current(handle);
      if (ref.kind !== kinds[protocol] || !handle || handle.kind !== ref.kind || !sameWorkbenchRef(handle.ref, ref) ||
          !this.supports({payload}) || typeof token !== 'string' || !token ||
          token !== (payload?.client_token || payload?.request_id) || operationId !== protocol + ':' + token) invalid();
      // Clone before awaiting hashing: a caller cannot mutate the body between
      // the independent digest computation and the recovered operation DTO.
      const body = JSON.parse(JSON.stringify(payload));
      let proofInput;
      if (protocol === 'native_queue_mutation') {
        if (typeof handle.sourceId !== 'string' || !handle.sourceId) invalid();
        proofInput = JSON.stringify(canonical({actor: owner, session_id: handle.sourceId,
          request_id: body.request_id, expected_revision: body.expected_revision, action: body.action}));
      } else {
        if (typeof body.text !== 'string') invalid();
        proofInput = protocol === 'native_message' ? JSON.stringify({text: body.text}) : body.text;
      }
      const [tokenDigest, payloadDigest] = await Promise.all([
        sha256(token), sha256(proofInput, {ascii: protocol === 'native_message'}),
      ]);
      current(handle);
      const response = await api.getWorkbenchReceipt(handle, {protocol, tokenDigest, signal});
      current(handle);
      const state = verifiedReceipt(response, {protocol, ref, tokenDigest, payloadDigest});
      return freeze({state, operationId, ref: {...ref}, payload: body});
    },
  })])));
}
