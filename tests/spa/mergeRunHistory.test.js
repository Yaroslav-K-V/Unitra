import { describe, it, expect } from "vitest";
import { mergeRunHistory } from "./_load.mjs";

describe("mergeRunHistory", () => {
  it("returns sorted (asc by ts) union of two lists", () => {
    const local = [{ id: "a", ts: 100 }, { id: "b", ts: 300 }];
    const remote = [{ id: "c", ts: 200 }];
    const merged = mergeRunHistory(local, remote);
    expect(merged.map(r => r.id)).toEqual(["a", "c", "b"]);
  });

  it("deduplicates by id, preferring the newer-ts entry", () => {
    const local = [{ id: "a", ts: 200, status: "new" }];
    const remote = [{ id: "a", ts: 100, status: "old" }];
    const merged = mergeRunHistory(local, remote);
    expect(merged).toHaveLength(1);
    expect(merged[0].status).toBe("new");
  });

  it("keeps remote entry when local has same id but older ts", () => {
    const local = [{ id: "a", ts: 100, status: "stale" }];
    const remote = [{ id: "a", ts: 500, status: "fresh" }];
    const merged = mergeRunHistory(local, remote);
    expect(merged).toHaveLength(1);
    expect(merged[0].status).toBe("fresh");
  });

  it("caps result length to the requested cap", () => {
    const many = Array.from({ length: 250 }, (_, i) => ({ id: "r" + i, ts: i }));
    const merged = mergeRunHistory(many, [], 50);
    expect(merged).toHaveLength(50);
    // Keeps the most recent (largest ts) entries.
    expect(merged[0].ts).toBe(200);
    expect(merged[49].ts).toBe(249);
  });

  it("ignores entries without an id", () => {
    const local = [{ ts: 100 }, { id: "a", ts: 200 }];
    const remote = [{ ts: 50 }, { id: "b", ts: 300 }];
    const merged = mergeRunHistory(local, remote);
    expect(merged.map(r => r.id)).toEqual(["a", "b"]);
  });

  it("survives empty / null inputs", () => {
    expect(mergeRunHistory([], [])).toEqual([]);
    expect(mergeRunHistory(null, null)).toEqual([]);
    expect(mergeRunHistory(undefined, [{ id: "a", ts: 1 }])).toHaveLength(1);
  });

  it("defaults the cap to 200", () => {
    const many = Array.from({ length: 250 }, (_, i) => ({ id: "r" + i, ts: i }));
    expect(mergeRunHistory(many, [])).toHaveLength(200);
  });
});
