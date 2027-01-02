import type { TranscriptEvent } from "./types";

// Cursors are identities, not sort keys. Preserve each server page's order.
// Cursorless provider events have no reliable identity and must not be collapsed.
export function mergeSessionEvents(first: TranscriptEvent[], second: TranscriptEvent[]): TranscriptEvent[] {
  if (second.length === 0) return first;
  if (first.length === 0) return second;
  const result: TranscriptEvent[] = [];
  const positions = new Map<string, number>();
  for (const event of [...first, ...second]) {
    const key = event.cursor;
    const index = key ? positions.get(key) : undefined;
    if (index !== undefined) result[index] = event;
    else {
      if (key) positions.set(key, result.length);
      result.push(event);
    }
  }
  return result;
}
