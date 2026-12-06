import {parseRuntimeInputReceipt} from './contracts.js';

const states = ['pending', 'paused', 'blocked', 'committed', 'received', 'running', 'unknown',
  'succeeded', 'failed', 'cancelled', 'expired', 'rejected'];
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const exact = (value, fields) => object(value) && Object.keys(value).length === fields.length &&
  Object.keys(value).every(key => fields.includes(key));
function invalid() {const error = new Error('转队回执与原操作不一致'); error.kind = 'contract'; error.code = 'invalid_runtime_input_fallback'; throw error;}

// The ri identity is the rejected steer, while request_id on the envelope is
// only a transport trace. A queue association never changes that first outcome.
export function parseRuntimeInputQueueFallback(value, expected = {}) {
  if (!exact(value, ['receipt', 'queue', 'replayed', 'request_id']) || typeof value.replayed !== 'boolean') invalid();
  const receipt = parseRuntimeInputReceipt({receipt: value.receipt, request_id: value.request_id}, {
    ...expected.receipt, operation: 'steer', state: 'rejected', writer_blocked: false,
  });
  if (receipt.replayed !== value.replayed) invalid();
  const queue = value.queue;
  if (!exact(queue, ['item_id', 'state', 'command_id', 'revision']) ||
      queue.item_id !== 'pqi_ri_' + receipt.request_id.slice(3) || !states.includes(queue.state) ||
      queue.command_id !== null && (typeof queue.command_id !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(queue.command_id)) ||
      typeof queue.revision !== 'string' || !/^[1-9]\d{0,18}$/.test(queue.revision) || BigInt(queue.revision) > 9223372036854775807n ||
      expected.queue && (queue.item_id !== expected.queue.item_id || BigInt(queue.revision) < BigInt(expected.queue.revision) ||
        expected.queue.command_id !== null && queue.command_id !== expected.queue.command_id ||
        queue.revision === expected.queue.revision && (queue.state !== expected.queue.state || queue.command_id !== expected.queue.command_id))) invalid();
  return Object.freeze({receipt, queue: Object.freeze({...queue}), replayed: value.replayed, request_id: value.request_id});
}
