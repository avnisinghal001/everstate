// Run with `npm test` (Node 22.18+ strips the types itself; no test framework needed).
import assert from "node:assert/strict";
import { test } from "node:test";
import { importBatches, slotGroup } from "../src/lib/importBatches.ts";

const item = (key: unknown, extra: Record<string, unknown> = {}) => ({ key, content: `content of ${String(key)}`, ...extra });

test("items the server could treat as one slot always share a request", () => {
  const filler = Array.from({ length: 60 }, (_, i) => item(`k${i}`));
  const file = [item("editor"), ...filler.slice(0, 30), item(" editor\t", { content: { not: "a string" } }),
    ...filler.slice(30), item("editor", { scope: "team", scope_id: "Eng" }), item("editor　")];
  const batches = importBatches(file, 25);
  const editors = file.flatMap((it, i) => (String(it.key).trim() === "editor" ? [i] : []));
  assert.equal(editors.length, 4);
  const holding = batches.filter((b) => b.indexes.some((i) => editors.includes(i)));
  assert.equal(holding.length, 1);
  assert.deepEqual(holding[0].indexes.filter((i) => editors.includes(i)), editors);
});

test("every item is sent exactly once, in file order within a request, within the size limit", () => {
  const file = [...Array.from({ length: 53 }, (_, i) => item(`k${i % 20}`)), "not an object", [1], null, item(7)];
  const batches = importBatches(file, 25);
  assert.deepEqual(batches.flatMap((b) => b.indexes).sort((a, b) => a - b), file.map((_, i) => i));
  for (const b of batches) {
    assert.deepEqual(b.indexes, [...b.indexes].sort((x, y) => x - y));
    assert.deepEqual(b.items, b.indexes.map((i) => file[i]));
    assert.ok(b.items.length <= 25);
  }
});

test("a slot larger than a request is sent alone, not split", () => {
  const file = [item("a"), ...Array.from({ length: 30 }, () => item("big")), item("b")];
  const big = importBatches(file, 25).filter((b) => b.items.some((it) => (it as { key: string }).key === "big"));
  assert.equal(big.length, 1);
  assert.equal(big[0].items.length, 30);
});

test("items without a string key are their own group", () => {
  assert.notEqual(slotGroup({ key: 7 }, 1), slotGroup({ key: 7 }, 2));
  assert.notEqual(slotGroup("x", 1), slotGroup({ key: "x" }, 2));
  assert.equal(slotGroup({ key: " a b " }, 1), slotGroup({ key: "ab", scope: "org" }, 2));
});
