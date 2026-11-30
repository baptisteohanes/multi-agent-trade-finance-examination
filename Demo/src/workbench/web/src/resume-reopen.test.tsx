import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { webcrypto } from "node:crypto";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { Api } from "./api";
import { StepUpError } from "./auth";
import fixture from "./__fixtures__/journal-chain.json";
import type { JournalRow } from "./canonical";
import { ReviewBoard, type ReviewAction } from "./pages/Review";
import { FakeAuth, fakeFetch, jsonResponse } from "./test-utils";
import type { FieldsResponse, ReviewField } from "./types";

const GUID = "11111111-1111-4111-8111-111111111111";
const OLD = "aaaaaaaa-0000-4000-8000-000000000001";
const NEW = "bbbbbbbb-0000-4000-8000-000000000002";
const BASE = { presentation_ref: "PRS-9", credit_ref: "LC-001", presentation_date: "2026-11-18", place: "Dubai", amount: "250000.00", currency: "AED", terminal: false, supervisor_risk: "normal", state_since: "2026-11-19T09:00:00.000Z", issue_by: "2026-11-25T13:00:00.000Z", handoff_target_by: null, usd_equivalent: { amount: "68076.65", currency: "USD", label: "synthetic, not a market rate", limit_usd: "100000", requires_g4: true } };
const REOPEN = { gate: "G4", reopen_no: 2, reason: "fee_quote_expired", reopened_at: "2026-11-19T10:00:02.000Z", previous_gate_id: OLD, previous_status: "expired", previous_deadline: "2026-11-19T10:00:00.000Z", previous_closed_at: "2026-11-19T10:00:00.000Z" };

beforeEach(() => {
  window.location.hash = "";
  URL.createObjectURL = () => "blob:x";
  URL.revokeObjectURL = () => undefined;
});

const meOf = (roles: string[], capabilities: string[]) => ({ oid: GUID, upn: "tf.user@demo.test", roles, capabilities, auth_time: 1, step_up_seconds: 300 });

function appWith(me: unknown, routes: Record<string, unknown>) {
  const auth = new FakeAuth();
  const { fetchImpl, calls } = fakeFetch({ "GET /api/me": me, "GET /api/system/status": { malware_signatures_as_of: "2026-11-20" }, ...routes });
  render(<App auth={auth} api={new Api(auth, fetchImpl)} />);
  return { auth, calls };
}

// ---------------------------------------------------------------------- the locked field review
const DOC = "d1d1d1d1-0000-4000-8000-000000000001";
function field(id: string, over: Partial<ReviewField> = {}): ReviewField {
  return {
    field_row_id: `f0000000-0000-4000-8000-00000000000${id}`, document_id: DOC, document_type: "commercial_invoice", field_id: `field_${id}`, label: `Label ${id}`, page: 1, present: true,
    value: `Value ${id}`, original: `Value ${id}`, translation: null, transliteration: null, value_type: "text", currency: null, unit: null, calendar: null, bbox: [1, 2, 3, 3], confidence: 0.95,
    reason_codes: [], review_status: "pending", low_confidence: false, absent: false, ...over,
  };
}
function data(fields: ReviewField[], locked = false): FieldsResponse {
  const doc = { document_id: DOC, declared_type: "commercial_invoice", content_type: "application/pdf", size_bytes: 10, page_count: 1, malware_status: "clean", prompt_shield_status: "clean", layout_status: "ready", quarantined: false, malware_signature: null, shield_detail: null, layout_error: null };
  return { presentation_ref: "PRS-1", documents: [doc], fields, summary: { total: fields.length, pending: fields.length, reviewed: 0, complete: false, locked }, low_confidence_threshold: 0.8 };
}
const image = async () => new Blob(["png"], { type: "image/png" });

describe("a locked field review (409 FIELDS_LOCKED)", () => {
  it("turns into a clear locked state when the first change is refused, with every action disabled and nothing else lost", async () => {
    const { ApiError } = await import("./api");
    const review = vi.fn<(f: ReviewField, b: ReviewAction) => Promise<void>>(async () => { throw new ApiError(409, "FIELDS_LOCKED"); });
    render(<ReviewBoard data={data([field("1"), field("2")])} review={review} loadImage={image} complete={async () => undefined} />);
    expect(screen.queryByRole("region", { name: /field review locked/i })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /confirm \(c\)/i }));
    const banner = await screen.findByRole("region", { name: /field review locked/i });
    expect(banner).toHaveTextContent(/locked/i);
    expect(banner).toHaveTextContent(/examination input is frozen/);
    expect(screen.queryByRole("alert")).toBeNull();                                           // not shown as a failed action
    for (const name of [/confirm \(c\)/i, /edit \(e\)/i, /reject \(r\)/i, /complete the field review/i]) expect(screen.getByRole("button", { name })).toBeDisabled();
    expect(screen.getByRole("heading", { name: /Label 1/ })).toBeInTheDocument();             // the field is still readable
    await userEvent.keyboard("c");
    expect(review).toHaveBeenCalledTimes(1);                                                   // the keyboard flow is locked too
  });

  it("starts locked when the document service already reports it, and never calls the review route", async () => {
    const review = vi.fn(async () => undefined);
    render(<ReviewBoard data={data([field("1")], true)} review={review} loadImage={image} complete={async () => undefined} />);
    expect(screen.getByRole("region", { name: /field review locked/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /confirm \(c\)/i })).toBeDisabled();
    screen.getByRole("group", { name: /field under review/i }).focus();
    await userEvent.keyboard("c");
    await userEvent.keyboard("e");
    expect(review).not.toHaveBeenCalled();
    expect(screen.queryByLabelText(/corrected value/i)).toBeNull();
  });

  it("another error is still an error, not a locked state", async () => {
    const { ApiError } = await import("./api");
    const review = vi.fn(async () => { throw new ApiError(409, "VALIDATION"); });
    render(<ReviewBoard data={data([field("1")])} review={review} loadImage={image} complete={async () => undefined} />);
    await userEvent.click(screen.getByRole("button", { name: /confirm \(c\)/i }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: /field review locked/i })).toBeNull();
    expect(screen.getByRole("button", { name: /confirm \(c\)/i })).toBeEnabled();
  });

  it("the review page reads the locked flag from the API summary", async () => {
    window.location.hash = "#/review/PRS-1";
    appWith(meOf(["Examiner"], ["cases", "review"]), { "GET /api/presentations/PRS-1/fields": data([field("1")], true), "GET /api/presentations/PRS-1/documents/d1d1d1d1-0000-4000-8000-000000000001/pages/1/boxes": { unit: null, width: null, height: null, image_width_px: null, image_height_px: null, fields: [] } });
    expect(await screen.findByRole("region", { name: /field review locked/i })).toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------- the re-opened G4 gate
describe("a re-opened G4 gate", () => {
  const GATE = (reopen: unknown) => ({ gate: "G4", gate_id: NEW, required_role: "SecondApprover", opened_at: "2026-11-19T10:00:02.000Z", deadline: "2026-11-19T11:00:02.000Z", evidence_hash: "c".repeat(64), can_sign: true, blocked_reason: null, reopen });

  it("shows the second approver the number, the reason, the new gate and the expired previous gate", async () => {
    window.location.hash = "#/gate/PRS-9/G4";
    appWith(meOf(["SecondApprover"], ["cases", "approver"]), { "GET /api/presentations/PRS-9": { ...BASE, state: "CLEARED", open_gates: [GATE(REOPEN)], signers: [], payment: null } });
    const note = await screen.findByRole("note", { name: /re-opened gate/i });
    expect(within(note).getByRole("heading", { name: /re-opened \(re-open 2\)/ })).toBeInTheDocument();
    expect(note).toHaveTextContent(/the fee quote ran out before the second approval was signed/);
    expect(within(note).getByText(NEW)).toBeInTheDocument();
    expect(within(note).getByText(OLD)).toBeInTheDocument();
    expect(note).toHaveTextContent(/expired/);
    expect(note).toHaveTextContent(/no longer accepted/);
    expect(screen.getByRole("button", { name: /re-authenticate and sign/i })).toBeDisabled();       // still needs the evidence read, as always
  });

  it("names a manual resume as the reason and tolerates a previous gate that is not recorded", async () => {
    window.location.hash = "#/gate/PRS-9/G4";
    appWith(meOf(["SecondApprover"], ["cases", "approver"]), { "GET /api/presentations/PRS-9": { ...BASE, state: "CLEARED", open_gates: [GATE({ ...REOPEN, reason: "manual_resume", reopen_no: 4, previous_status: null, previous_closed_at: null })], signers: [], payment: null } });
    const note = await screen.findByRole("note", { name: /re-opened gate/i });
    expect(note).toHaveTextContent(/a person asked for it from the manual queue/);
    expect(note).toHaveTextContent(/re-open 4/);
  });

  it("shows nothing about a re-open for a gate that was opened once", async () => {
    window.location.hash = "#/gate/PRS-9/G4";
    appWith(meOf(["SecondApprover"], ["cases", "approver"]), { "GET /api/presentations/PRS-9": { ...BASE, state: "CLEARED", open_gates: [GATE(null)], signers: [], payment: null } });
    await screen.findByRole("heading", { name: /amount and limit/i });
    expect(screen.queryByRole("note", { name: /re-opened gate/i })).toBeNull();
  });

  it("the replay lists both gates, marks the re-open in the timeline and says which gate replaced which", async () => {
    Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
    window.location.hash = "#/replay/PRS-9";
    const gate = (id: string, status: string, over: Record<string, unknown>) => ({ gate_id: id, gate: "G4", status, opened_at: "2026-11-19T09:00:00.000Z", deadline: "2026-11-19T10:00:00.000Z", closed_at: null, reopen: null, replaced_by: null, ...over });
    appWith(meOf(["Auditor.ReadOnly"], ["cases", "replay"]), { "GET /api/replay/PRS-9": {
      presentation_ref: "PRS-9", case: { state: "CLEARED" }, clocks: [], decision_records: [], journal: fixture.rows as JournalRow[], journal_verification: { ok: true, count: 4, broken_seq: null, reason: null },
      timeline: [{ at: "2026-11-19T10:00:02.000Z", kind: "event", title: "gate_opened (G4 re-opened, no. 2)", actor: "wf", detail: {}, reopen: REOPEN }],
      gates: [gate(OLD, "expired", { replaced_by: NEW }), gate(NEW, "open", { reopen: REOPEN })] } });
    const gates = await screen.findByRole("region", { name: "Gates" });
    const rows = within(gates).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(rows[1]).toHaveTextContent(/expired/);
    expect(rows[1]).toHaveTextContent(/Replaced by bbbbbbbb; a signature on this gate is no longer accepted/);
    expect(rows[2]).toHaveTextContent(/Re-opened \(no. 2\) after aaaaaaaa: the fee quote ran out/);
    expect(await screen.findByText("gate re-opened", { selector: "span" })).toBeInTheDocument();
    expect(screen.getByText("gate_opened (G4 re-opened, no. 2)", { selector: "strong span" })).toBeInTheDocument();
  });

  it("the notice feed marks the gate_reopened notice with its new deadline", async () => {
    window.location.hash = "#/notices";
    appWith(meOf(["SecondApprover"], ["cases", "notices"]), { "GET /api/notices": { notices: [
      { notice_id: "1", presentation_ref: "PRS-9", kind: "gate_opened", gate: "G4", subject: "Action needed: case PRS-9", body: "b1", deadline_at: "2026-11-19T10:00:00.000Z", deep_link: "/#/gate/PRS-9/G4", created_at: "2026-11-19T09:00:00.000Z", read: false },
      { notice_id: "2", presentation_ref: "PRS-9", kind: "gate_reopened", gate: "G4", subject: "Action needed again: case PRS-9", body: "b2", deadline_at: "2026-11-19T11:00:02.000Z", deep_link: "/#/gate/PRS-9/G4", created_at: "2026-11-19T10:00:03.000Z", read: false }] } });
    await screen.findByText("Action needed again: case PRS-9");
    const items = screen.getAllByRole("listitem");
    const reopened = items.find((li) => li.textContent?.includes("Action needed again"));
    const first = items.find((li) => li.textContent?.includes("Action needed: case"));
    expect(reopened).toHaveTextContent(/gate re-opened: new deadline/);
    expect(first).not.toHaveTextContent(/gate re-opened/);
  });
});

// ---------------------------------------------------------------------- the manual queue
describe("the manual queue resume", () => {
  const ITEM = (over: Record<string, unknown> = {}) => ({ presentation_ref: "PRS-7", credit_ref: "LC-7", state: "AWAITING_DECISIONS", supervisor_risk: "normal", deadline: "2027-01-17T05:00:00.000Z", deadline_kind: "issue_by", issue_by: null, overdue: false,
    banking_day: 2, banking_days_to_issue_by: 3, open_gates: [], overlays: { hold: false, stopped: false, manual_queue: true },
    manual_queue: { reason: "AGENT_STEP_FAILED", area: "tf-examination", entered_at: "2027-01-15T08:00:00.000Z", resume_requests: 1, last_resume: { stage: "resume_refused", reason: "STATE_CHANGED", area: "tf-examination", at: "2027-01-15T09:00:00.000Z" } }, ...over });
  const queue = (items: unknown[]) => ({ "GET /api/queue": { as_of: "2027-01-15T08:00:00.000Z", count: items.length, items } });

  it("shows why the case is there and what became of the earlier requests, and offers the control only for a case in the manual queue", async () => {
    window.location.hash = "#/queue";
    appWith(meOf(["HeadTradeOps"], ["cases", "queue"]), queue([ITEM(), ITEM({ presentation_ref: "PRS-6", overlays: { hold: false, stopped: false, manual_queue: false }, manual_queue: undefined })]));
    const cell = await screen.findByText(/AGENT_STEP_FAILED/);
    const row = cell.closest("tr") as HTMLElement;
    expect(row).toHaveTextContent(/tf-examination/);
    expect(row).toHaveTextContent(/1 resume request\(s\)/);
    expect(row).toHaveTextContent(/the workflow refused the retry \(the case had moved on since the failure\)/);
    expect(screen.getAllByRole("button", { name: /run the failed step again/i })).toHaveLength(1);
  });

  it("re-authenticates first, sends one case with the area and the note and tells the person what happened", async () => {
    window.location.hash = "#/queue";
    const { auth, calls } = appWith(meOf(["ExamTeamLead"], ["cases", "queue"]), { ...queue([ITEM()]), "POST /api/presentations/PRS-7/manual-resume": { status: "accepted", event: "manual_resume", resume_no: 2, remaining: 1 } });
    await userEvent.click(await screen.findByRole("button", { name: /run the failed step again/i }));
    await userEvent.click(screen.getByLabelText(/only the failure in/i));
    await userEvent.type(screen.getByLabelText(/note \(optional\)/i), "deployment is back");
    await userEvent.click(screen.getByRole("button", { name: /re-authenticate and run again/i }));
    expect(await screen.findByText(/Accepted \(request 2, 1 left\)/)).toBeInTheDocument();
    expect(auth.order).toEqual(["stepUp"]);
    const post = calls.find((c) => c.method === "POST");
    expect(post).toMatchObject({ url: "/api/presentations/PRS-7/manual-resume", authorization: "Bearer STEP-UP-TOKEN", body: { area: "tf-examination", note: "deployment is back" } });
    expect(calls.filter((c) => c.method === "GET" && c.url === "/api/queue").length).toBeGreaterThan(1);                 // the queue is read again
  });

  it("sends an empty body when nothing is chosen and never anything but this case", async () => {
    window.location.hash = "#/queue";
    const { calls } = appWith(meOf(["HeadTradeOps"], ["cases", "queue"]), { ...queue([ITEM(), ITEM({ presentation_ref: "PRS-8" })]), "POST /api/presentations/PRS-7/manual-resume": { status: "accepted" } });
    await userEvent.click((await screen.findAllByRole("button", { name: /run the failed step again/i }))[0] as HTMLElement);
    await userEvent.click(screen.getByRole("button", { name: /re-authenticate and run again/i }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(1);
    expect(calls.find((c) => c.method === "POST")).toMatchObject({ url: "/api/presentations/PRS-7/manual-resume", body: {} });
  });

  it.each([
    ["MANUAL_RESUME_LIMIT", 409, /limit of resume requests/],
    ["AGENT_STOPPED", 409, /agent is stopped/],
    ["NOT_IN_MANUAL_QUEUE", 409, /not in the manual queue/],
    ["STALE_AUTH", 403, /older than five minutes/],
  ])("explains the refusal %s", async (code, status, text) => {
    window.location.hash = "#/queue";
    appWith(meOf(["HeadTradeOps"], ["cases", "queue"]), { ...queue([ITEM()]), "POST /api/presentations/PRS-7/manual-resume": () => jsonResponse({ error: code }, status) });
    await userEvent.click(await screen.findByRole("button", { name: /run the failed step again/i }));
    await userEvent.click(screen.getByRole("button", { name: /re-authenticate and run again/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(text);
  });

  it("a cancelled sign-in sends nothing", async () => {
    window.location.hash = "#/queue";
    const auth = new FakeAuth();
    auth.stepUpFails = new StepUpError("CANCELLED");
    const { fetchImpl, calls } = fakeFetch({ "GET /api/me": meOf(["HeadTradeOps"], ["cases", "queue"]), "GET /api/system/status": {}, ...queue([ITEM()]) });
    render(<App auth={auth} api={new Api(auth, fetchImpl)} />);
    await userEvent.click(await screen.findByRole("button", { name: /run the failed step again/i }));
    await userEvent.click(screen.getByRole("button", { name: /re-authenticate and run again/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/sign-in was cancelled/);
    expect(calls.some((c) => c.method === "POST")).toBe(false);
  });

  it("can be cancelled without a call, and shows a case with no recorded reason", async () => {
    window.location.hash = "#/queue";
    const { calls } = appWith(meOf(["HeadTradeOps"], ["cases", "queue"]), queue([ITEM({ manual_queue: { reason: null, area: null, entered_at: null, resume_requests: 0, last_resume: null } })]));
    await userEvent.click(await screen.findByRole("button", { name: /run the failed step again/i }));
    expect(screen.queryByLabelText(/only the failure in/i)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /^cancel$/i }));
    expect(screen.getByRole("button", { name: /run the failed step again/i })).toBeInTheDocument();
    expect(calls.some((c) => c.method === "POST")).toBe(false);
  });
});
