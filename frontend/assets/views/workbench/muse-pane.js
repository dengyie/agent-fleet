// Pure source adapter: the existing Workbench owns layout, journal and timers.
import {MUSE_PROTOCOLS, parseMuseRef, sameMuseRef, parseMuseOpen, parseMuseHistory,
  parseMuseApprovals, parseMuseMutation, parseMuseReceipt, museOperationBody,
  museOperationDigest, museTokenDigest, invalidMuse, freezeMuse} from '../../api/workbench-muse-contracts.js';

const writers = Object.freeze({muse_send_v1: 'sendWorkbenchMuseMessage', muse_cancel_v1: 'cancelWorkbenchMuseSession',
  muse_decision_v1: 'decideWorkbenchMuseApproval'});
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
function abort() {throw new DOMException('Aborted', 'AbortError');}

export function createWorkbenchMuseSource({api, ref: suppliedRef, identitySignal} = {}) {
  const ref = parseMuseRef(suppliedRef), controllers = new Set();
  let disposed = false, generation = 0, authorityEpoch = 0, currentCapabilities = null;
  function stop() {
    generation++; authorityEpoch++; currentCapabilities = null;
    for (const controller of controllers) controller.abort();
    controllers.clear();
  }
  const onIdentity = () => stop();
  identitySignal?.addEventListener('abort', onIdentity, {once: true});
  if (identitySignal?.aborted) stop();

  function scope(signal) {
    if (disposed || signal?.aborted || identitySignal?.aborted) abort();
    const version = generation, controller = new AbortController();
    const onAbort = () => controller.abort();
    signal?.addEventListener('abort', onAbort, {once: true}); controllers.add(controller);
    return {
      signal: controller.signal,
      check() {if (disposed || version !== generation || controller.signal.aborted || signal?.aborted || identitySignal?.aborted) abort();},
      close() {controllers.delete(controller); signal?.removeEventListener('abort', onAbort);},
    };
  }
  function wrapper(name) {
    if (typeof api?.[name] !== 'function') invalidMuse();
    return api[name].bind(api);
  }
  function ownResponse(value) {
    if (!sameMuseRef(value.ref, ref)) invalidMuse();
    return value;
  }
  function immutableOperation(input, protocol, recovery = false) {
    if (!object(input) || input.protocol !== protocol || !sameMuseRef(input.ref, ref)) invalidMuse();
    const body = museOperationBody(protocol, input.payload);
    if (recovery && (input.token !== body.request_id || input.operationId !== protocol + ':' + body.request_id)) invalidMuse();
    // This clone happens before the first await, including asynchronous hashing.
    const payload = freezeMuse(Object.fromEntries(Object.entries(body).filter(([key]) => key !== 'schema_version')));
    const proofPayload = freezeMuse(Object.fromEntries(Object.entries(payload).filter(([key]) => key !== 'request_id')));
    return {body, payload, proofPayload, requestId: body.request_id, operationId: protocol + ':' + body.request_id};
  }
  async function proofs(operation, protocol) {
    const [tokenDigest, payloadDigest] = await Promise.all([
      museTokenDigest(operation.requestId), museOperationDigest(ref, protocol, operation.requestId, operation.proofPayload),
    ]);
    return {tokenDigest, payloadDigest};
  }
  function verify(value, protocol, proof) {
    if (value.ref !== ref.id || value.protocol !== protocol || value.token_digest !== proof.tokenDigest ||
        value.proof.digest !== proof.payloadDigest) invalidMuse();
    return value;
  }
  async function mutate(input, protocol, {signal} = {}) {
    const call = scope(signal), epoch = authorityEpoch;
    try {
      const operation = immutableOperation(input, protocol);
      const allowed = protocol === 'muse_send_v1' ? currentCapabilities?.message : currentCapabilities?.control;
      if (allowed !== true) invalidMuse();
      const send = wrapper(writers[protocol]), proof = await proofs(operation, protocol);
      call.check();
      if (epoch !== authorityEpoch) abort();
      const response = await send(ref, operation.body, {signal: call.signal});
      call.check();
      if (epoch !== authorityEpoch) abort();
      const result = verify(parseMuseMutation(response), protocol, proof);
      // confirmed means upstream acknowledgement, not completed execution.
      return freezeMuse({...result, accepted: result.state === 'confirmed'});
    } finally {call.close();}
  }
  async function lookup(input) {
    const call = scope(input?.signal);
    try {
      const protocol = input?.protocol;
      if (!MUSE_PROTOCOLS.includes(protocol)) invalidMuse();
      const operation = immutableOperation(input, protocol, true), read = wrapper('getWorkbenchMuseReceipt');
      const proof = await proofs(operation, protocol);
      call.check();
      const response = await read(ref, {protocol, tokenDigest: proof.tokenDigest, payloadDigest: proof.payloadDigest, signal: call.signal});
      call.check();
      const result = verify(parseMuseReceipt(response), protocol, proof);
      return freezeMuse({state: result.recovery_state, operationId: operation.operationId, ref: {...ref}, payload: operation.payload});
    } finally {call.close();}
  }
  const source = {
    getCapabilities: () => currentCapabilities,
    // Recovery can work after a cold mount without opening or invoking writes.
    receipts: Object.freeze(Object.fromEntries(MUSE_PROTOCOLS.map(protocol => [protocol, Object.freeze({
      method: 'GET',
      supports(input) {
        if (disposed || identitySignal?.aborted || typeof api?.getWorkbenchMuseReceipt !== 'function' ||
            typeof globalThis.crypto?.subtle?.digest !== 'function') return false;
        try {immutableOperation({...input, protocol}, protocol, true); return true;} catch (_) {return false;}
      },
      read: input => lookup({...input, protocol}),
    })]))),
    supports(protocol) {
      return !disposed && !identitySignal?.aborted && MUSE_PROTOCOLS.includes(protocol) &&
        typeof api?.[writers[protocol]] === 'function' && typeof api?.getWorkbenchMuseReceipt === 'function' &&
        typeof globalThis.crypto?.subtle?.digest === 'function';
    },
    async open({signal} = {}) {
      const call = scope(signal), epoch = ++authorityEpoch;
      currentCapabilities = null;
      try {
        const response = await wrapper('openWorkbenchMuseSession')(ref, {signal: call.signal});
        call.check();
        if (epoch !== authorityEpoch) abort();
        const result = ownResponse(parseMuseOpen(response)); currentCapabilities = result.capabilities;
        return result;
      } finally {call.close();}
    },
    async read({cursor = null, signal} = {}) {
      const call = scope(signal);
      try {
        if (cursor !== null && (typeof cursor !== 'string' || !/^wb1_[A-Za-z0-9_-]{36,2044}$/.test(cursor))) invalidMuse();
        const response = await wrapper('readWorkbenchMuseHistory')(ref, {cursor, signal: call.signal});
        call.check(); return ownResponse(parseMuseHistory(response));
      } finally {call.close();}
    },
    send: (operation, options) => mutate(operation, 'muse_send_v1', options),
    cancel: (operation, options) => mutate(operation, 'muse_cancel_v1', options),
    async approvals({signal} = {}) {
      const call = scope(signal);
      try {
        const response = await wrapper('getWorkbenchMuseApprovals')(ref, {signal: call.signal});
        call.check(); return ownResponse(parseMuseApprovals(response));
      } finally {call.close();}
    },
    decide: (operation, options) => mutate(operation, 'muse_decision_v1', options),
    lookup,
    dispose() {
      if (disposed) return;
      disposed = true; stop(); identitySignal?.removeEventListener('abort', onIdentity);
    },
  };
  return Object.freeze(source);
}
