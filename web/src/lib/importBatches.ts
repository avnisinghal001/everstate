/**
 * Split an export file into import requests without ever splitting a memory slot.
 *
 * The server validates every item first and then keeps the last *valid* value per (scope, key)
 * within one request (`MemoryService.import_memories`). Sending every item that could share a slot
 * in the same request makes a batched import behave exactly like a single request, so the
 * dashboard never re-implements validation and an invalid later entry can never discard an
 * earlier valid one.
 *
 * The grouping is deliberately coarser than the server's slot: it ignores the scope and every
 * whitespace character in the key. Two items the server treats as one slot are therefore always
 * in one group; items that merely share a group are simply sent together.
 */

// JavaScript's \s plus the characters Python's str.strip() also removes (\x1c-\x1f, \x85).
const WHITESPACE = /[\s\x1c-\x1f\x85]/gu;

export function slotGroup(item: unknown, index: number): string {
  const key = item && typeof item === "object" && !Array.isArray(item) ? (item as { key?: unknown }).key : undefined;
  // A non-string key is rejected by the server, so the item can never win a slot: its own group.
  return typeof key === "string" ? `k:${key.replace(WHITESPACE, "")}` : `#${index}`;
}

export interface ImportBatch {
  items: unknown[];
  indexes: number[]; // position of each item in the file, ascending
}

/** Batches of at most `size` items (a group larger than `size` is sent alone), in file order. */
export function importBatches(items: unknown[], size: number): ImportBatch[] {
  const groups = new Map<string, number[]>();
  items.forEach((item, index) => {
    const group = slotGroup(item, index);
    const members = groups.get(group);
    if (members) members.push(index);
    else groups.set(group, [index]);
  });
  const batches: number[][] = [];
  let current: number[] = [];
  for (const members of groups.values()) {
    if (current.length && current.length + members.length > size) {
      batches.push(current);
      current = [];
    }
    current.push(...members);
  }
  if (current.length) batches.push(current);
  return batches.map((indexes) => {
    indexes.sort((a, b) => a - b);
    return { indexes, items: indexes.map((i) => items[i]) };
  });
}
