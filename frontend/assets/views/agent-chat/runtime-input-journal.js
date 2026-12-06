import {createNativeSessionJournal} from '../workbench/journal.js';

const protocols = {steer: 'native_runtime_steer', interrupt: 'native_runtime_interrupt', queue_fallback: 'native_runtime_queue_fallback'};
const protocol = operation => protocols[operation];
const id = operation => protocol(operation.operation) + ':' + operation.body.client_token;
const fromStored = value => ({operation: Object.keys(protocols).find(key => protocols[key] === value.protocol),
  body: Object.freeze({...value.payload}), createdAt: value.createdAt,
  ...(value.receipt ? {receipt: Object.freeze({...value.receipt})} : {}), ...(value.result ? {result: value.result} : {})});

// A thin view over the existing Workbench pending-operation store. Source
// session refs stay internal; opaque directory refs and source IDs are never
// fabricated or interchanged. Account revocation uses the shell's existing
// clearWorkbenchJournalAccount tombstone, including records of evicted views.
export function createRuntimeInputJournal({apiOrigin, accountId, sessionId, ...options}) {
  const journal = createNativeSessionJournal({apiOrigin, accountId, sessionId, ...options});
  return {
    status: journal.status,
    subscribe: journal.subscribe,
    async read() {
      const result = await journal.readOperations();
      return {...result, operations: result.operations.filter(value => value.protocol !== protocols.queue_fallback).map(fromStored),
        fallbackOperations: result.operations.filter(value => value.protocol === protocols.queue_fallback).map(fromStored)};
    },
    saveOperation(operation) {
      if (!Object.hasOwn(protocols, operation?.operation)) throw new Error('invalid_runtime_input_operation');
      return journal.saveOperation({protocol: protocol(operation.operation), ref: journal.scope.ref,
        payload: operation.body, createdAt: operation.createdAt});
    },
    noteReceipt(operation, receipt) {return journal.noteReceipt(id(operation), receipt);},
    noteFallbackReceipt(operation, result) {return journal.noteFallbackReceipt(id(operation), result);},
    clearAccount: journal.clearAccount,
    dispose: journal.dispose,
  };
}
