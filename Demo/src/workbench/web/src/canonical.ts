/** Hash-chain recomputation in the browser (interfaces section 16, `tfdemo_common.journal`).

entry_hash = SHA-256(canonical JSON of {presentation_ref, seq, event_type, actor, payload_hash, prev_hash, at, foundry_run_id}) with sorted keys, no whitespace and non-ASCII kept as is;
prev_hash of the first entry is 64 zeros. The API returns every field of the hash input plus the stored entry_hash, so the auditor's browser checks the chain itself.
*/

export interface JournalRow {
  presentation_ref: string;
  seq: number;
  event_type: string;
  actor: string;
  payload_hash: string;
  prev_hash: string;
  entry_hash: string;
  at: string;
  foundry_run_id: string | null;
}

export interface ChainResult {
  ok: boolean;
  count: number;
  brokenSeq: number | null;
  reason: string | null;
}

export const GENESIS = "0".repeat(64);

export function canonicalJson(value: unknown): string {
  if (value === null) return "null";
  if (typeof value === "string") return JSON.stringify(value);
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new Error("NaN and Infinity are not canonical JSON");
    return JSON.stringify(value);
  }
  if (typeof value === "boolean") return value ? "true" : "false";
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${canonicalJson(v)}`).join(",")}}`;
  }
  throw new Error("value is not JSON");
}

export async function sha256Hex(text: string, subtle: SubtleCrypto = crypto.subtle): Promise<string> {
  const digest = await subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

export async function entryHash(row: JournalRow, subtle?: SubtleCrypto): Promise<string> {
  return sha256Hex(
    canonicalJson({
      presentation_ref: row.presentation_ref,
      seq: row.seq,
      event_type: row.event_type,
      actor: row.actor,
      payload_hash: row.payload_hash,
      prev_hash: row.prev_hash,
      at: row.at,
      foundry_run_id: row.foundry_run_id,
    }),
    subtle,
  );
}

/** Checks sequence continuity, hash linkage and every entry_hash. An empty chain is valid. */
export async function verifyChain(rows: readonly JournalRow[], subtle?: SubtleCrypto): Promise<ChainResult> {
  let prev = GENESIS;
  const ref = rows[0]?.presentation_ref;
  for (let i = 0; i < rows.length; i++) {
    const row = rows[i] as JournalRow;
    if (row.presentation_ref !== ref) return { ok: false, count: i, brokenSeq: row.seq, reason: "mixed presentations" };
    if (row.seq !== i + 1) return { ok: false, count: i, brokenSeq: row.seq, reason: "sequence gap or reorder" };
    if (row.prev_hash !== prev) return { ok: false, count: i, brokenSeq: row.seq, reason: "prev_hash does not match the previous entry" };
    if ((await entryHash(row, subtle)) !== row.entry_hash) return { ok: false, count: i, brokenSeq: row.seq, reason: "entry_hash does not match the content" };
    prev = row.entry_hash;
  }
  return { ok: true, count: rows.length, brokenSeq: null, reason: null };
}
