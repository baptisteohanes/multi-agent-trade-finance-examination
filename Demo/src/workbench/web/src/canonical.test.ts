import { webcrypto } from "node:crypto";
import { describe, expect, it } from "vitest";
import { GENESIS, canonicalJson, entryHash, sha256Hex, verifyChain, type JournalRow } from "./canonical";
import fixture from "./__fixtures__/journal-chain.json";

const subtle = webcrypto.subtle as SubtleCrypto;
const rows = fixture.rows as JournalRow[];

describe("canonical JSON (same bytes as tfdemo_common.hashing.canonical_json)", () => {
  it("sorts keys, drops whitespace and keeps non-ASCII text", () => {
    expect(canonicalJson({ b: 1, a: [true, null, "é"], c: { z: 1, y: "مستخدم" } })).toBe('{"a":[true,null,"é"],"b":1,"c":{"y":"مستخدم","z":1}}');
  });
  it("refuses NaN and Infinity", () => {
    expect(() => canonicalJson(Number.NaN)).toThrow();
    expect(() => canonicalJson({ x: Infinity })).toThrow();
  });
  it("hashes like SHA-256", async () => {
    expect(await sha256Hex("abc", subtle)).toBe("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
  });
});

describe("journal chain recomputed in the browser", () => {
  it("accepts the chain that the Python journal writer produced (null and non-null run id, non-ASCII actor)", async () => {
    expect(rows).toHaveLength(4);
    for (const r of rows) expect(await entryHash(r, subtle)).toBe(r.entry_hash);
    expect(await verifyChain(rows, subtle)).toEqual({ ok: true, count: 4, brokenSeq: null, reason: null });
    expect(rows[0]?.prev_hash).toBe(GENESIS);
  });
  it("accepts an empty chain", async () => {
    expect((await verifyChain([], subtle)).ok).toBe(true);
  });
  it("detects a changed field, a reordered entry, a gap and a broken link", async () => {
    const changed = rows.map((r, i) => (i === 1 ? { ...r, actor: "attacker" } : r));
    expect(await verifyChain(changed, subtle)).toMatchObject({ ok: false, brokenSeq: 2, reason: "entry_hash does not match the content" });
    expect(await verifyChain([rows[1] as JournalRow, rows[0] as JournalRow, ...rows.slice(2)], subtle)).toMatchObject({ ok: false });
    expect(await verifyChain([rows[0] as JournalRow, rows[2] as JournalRow], subtle)).toMatchObject({ ok: false, brokenSeq: 3, reason: "sequence gap or reorder" });
    const relinked = rows.map((r, i) => (i === 2 ? { ...r, prev_hash: "f".repeat(64) } : r));
    expect(await verifyChain(relinked, subtle)).toMatchObject({ ok: false, brokenSeq: 3, reason: "prev_hash does not match the previous entry" });
  });
  it("detects a different presentation inside one chain", async () => {
    const mixed = rows.map((r, i) => (i === 1 ? { ...r, presentation_ref: "PRS-OTHER" } : r));
    expect(await verifyChain(mixed, subtle)).toMatchObject({ ok: false, reason: "mixed presentations" });
  });
});
