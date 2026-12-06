// One strict parser owns Workbench source identity; resolved source IDs never become keys.
import {parseWorkbenchRef as parseApiWorkbenchRef} from '../../api/workbench-contracts.js';

export function parseWorkbenchRef(value, kind) {
  if (!value || typeof value !== 'object' || Array.isArray(value) ||
      Object.keys(value).some(key => !['kind', 'id'].includes(key))) {
    const error = new Error('invalid_workbench_ref'); error.code = 'invalid_workbench_ref'; throw error;
  }
  return parseApiWorkbenchRef(value, kind);
}

export const workbenchRefKey = value => {
  const ref = parseWorkbenchRef(value);
  return JSON.stringify([ref.kind, ref.id]);
};
export const sameWorkbenchRef = (left, right) => workbenchRefKey(left) === workbenchRefKey(right);
