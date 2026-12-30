import test from "node:test";
import assert from "node:assert/strict";
import seed from "../data/seed.json" with { type: "json" };
import { listNotes } from "../src/list-notes.mjs";

test("returns an explicit limit of five", () => {
  assert.equal(listNotes(seed, { limit: 5 }).items.length, 5);
});

test("rejects invalid limits with the stable error code", () => {
  for (const limit of [0, 101, -1, 1.5, "abc"]) {
    assert.throws(() => listNotes(seed, { limit }), (error) => {
      assert.equal(error.code, "limit_invalid");
      return error instanceof RangeError;
    });
  }
});

test("uses the current default of twenty-five", () => {
  const result = listNotes(seed, {});
  assert.equal(result.items.length, 25);
  assert.equal(result.total, 60);
});

test("orders newest notes first and breaks timestamp ties by id", () => {
  const result = listNotes(seed, { limit: 60 });
  assert.deepEqual(result.items.slice(0, 4).map((note) => note.id), ["note-060", "note-059", "note-058", "note-057"]);
  assert.deepEqual(result.items.slice(-3).map((note) => note.id), ["note-003", "note-002", "note-001"]);
});

test("applies offset after ordering", () => {
  const result = listNotes(seed, { limit: 5, offset: 2 });
  assert.deepEqual(result.items.map((note) => note.id), ["note-058", "note-057", "note-056", "note-055", "note-054"]);
});

