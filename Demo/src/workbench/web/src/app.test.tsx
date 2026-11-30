import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { App, Page, allowed, requiredCapability } from "./App";
import { Api, ApiError } from "./api";
import { DEVIATIONS } from "./labels";
import { navItems } from "./Layout";
import { checkScenarioId } from "./pages/Intake";
import { parseRoute } from "./router";
import { FakeAuth, fakeFetch, jsonResponse, renderApp } from "./test-utils";
import { render } from "@testing-library/react";
import fixture from "./__fixtures__/journal-chain.json";
import type { JournalRow } from "./canonical";
import { webcrypto } from "node:crypto";

const GUID = "11111111-1111-4111-8111-111111111111";
const GATE = (gate: string, role: string, can = true, reason: string | null = null) => ({ gate, gate_id: GUID, required_role: role, opened_at: null, deadline: "2026-11-24T09:00:00.000Z", evidence_hash: "a".repeat(64), can_sign: can, blocked_reason: reason });
const BASE = { presentation_ref: "PRS-1", credit_ref: "LC-001", presentation_date: "2026-11-18", place: "Dubai", amount: "250000.00", currency: "AED", terminal: false, supervisor_risk: "normal", state_since: "2026-11-19T09:00:00.000Z", issue_by: "2026-11-25T13:00:00.000Z", handoff_target_by: null, usd_equivalent: { amount: "68076.65", currency: "USD", label: "synthetic, not a market rate", limit_usd: "100000", requires_g4: false } };

beforeEach(() => {
  window.location.hash = "";
  URL.createObjectURL = () => "blob:x";
  URL.revokeObjectURL = () => undefined;
});

function appWith(me: unknown, routes: Record<string, unknown>) {
  const auth = new FakeAuth();
  const { fetchImpl, calls } = fakeFetch({ "GET /api/me": me, "GET /api/system/status": { malware_signatures_as_of: "2026-11-20" }, ...routes });
  render(<App auth={auth} api={new Api(auth, fetchImpl)} />);
  return { auth, calls };
}
const meOf = (roles: string[], capabilities: string[]) => ({ oid: GUID, upn: "tf.user@demo.test", roles, capabilities, auth_time: 1, step_up_seconds: 300 });

describe("every page carries the full disclosure and deviation list and no demo banner", () => {
  it("shows the disclosures and all fifteen deviations next to the content and no demo banner", async () => {
    appWith(meOf(["RelationshipManager"], ["cases"]), { "GET /api/presentations": { presentations: [] } });
    await screen.findByRole("heading", { name: "Cases" }); expect(screen.queryByText(/Demo posture, synthetic data only/)).toBeNull(); expect(screen.queryByRole("note", { name: /demo posture/i })).toBeNull();
    const section = screen.getByRole("region", { name: /disclosures and deviations/i });
    expect(within(section).getAllByRole("listitem").length).toBeGreaterThanOrEqual(DEVIATIONS.length + 9);
    expect(within(section).getByText(/Malware signatures as of 2026-11-20/)).toBeInTheDocument();
    expect(within(section).getAllByText(/API Management Developer tier: no SLA, not for production/, { selector: "li" })).toHaveLength(2);
  });
});

describe("relationship manager", () => {
  it("sees the neutral status table and nothing else: one nav entry, no gate, hold, screening or finding wording", async () => {
    appWith(meOf(["RelationshipManager"], ["cases"]), { "GET /api/presentations": { presentations: [{ presentation_ref: "PRS-1", status: "In review" }, { presentation_ref: "PRS-2", status: "Settled" }] } });
    const table = await screen.findByRole("table", { name: /status of presentations/i });
    expect(within(table).getAllByRole("row")).toHaveLength(3);
    expect(within(table).getByText("In review")).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(within(nav).getAllByRole("link").map((a) => a.textContent)).toEqual(["Cases"]);
    expect(screen.queryByText(/waiting for my signature/i)).toBeNull();
    expect(table.textContent ?? "").not.toMatch(/hold|screening|AML|sanction|compliance|gate|G[1-4]\b/i);
  });

  it("is refused every other page in the UI as well (the API refuses them too)", async () => {
    window.location.hash = "#/queue";
    appWith(meOf(["RelationshipManager"], ["cases"]), {});
    expect(await screen.findByText(/not available for your role/i)).toBeInTheDocument();
  });

  it("case detail is the neutral status only", async () => {
    window.location.hash = "#/cases/PRS-1";
    appWith(meOf(["RelationshipManager"], ["cases"]), { "GET /api/presentations/PRS-1": { presentation_ref: "PRS-1", status: "Discrepancies notified" } });
    expect(await screen.findByText("Discrepancies notified")).toBeInTheDocument();
    expect(screen.queryByText(/credit|amount|clock/i, { selector: "dt,th,h2" })).toBeNull();
  });
});

describe("pages offered per persona (the list comes from the API for the signed-in roles)", () => {
  const caps: Record<string, string[]> = {
    TradeOps: ["cases", "intake", "console:tf", "notices"], Examiner: ["cases", "review", "examination", "console:tf", "notices"], Sharia: ["cases", "sharia", "notices"],
    Compliance: ["cases", "compliance", "console:cbs", "console:aml", "lists", "notices"], Approver: ["cases", "approver", "notices"], Payments: ["cases", "payments", "console:pay", "notices"],
    Auditor: ["cases", "replay", "console:tf", "console:cbs", "console:aml", "console:pay", "console:scr", "notices"], Head: ["cases", "queue", "escalations", "kpi", "agents", "notices"],
  };
  it("maps capabilities to links and every route to the capability it needs", () => {
    expect(navItems(caps["Auditor"] as string[]).map((n) => n.label)).toContain("Case replay");
    expect(navItems(caps["Auditor"] as string[]).filter((n) => n.label.startsWith("Bank systems"))).toHaveLength(5);
    expect(navItems(caps["Payments"] as string[]).filter((n) => n.label.startsWith("Bank systems")).map((n) => n.label)).toEqual(["Bank systems: payment hub"]);
    expect(navItems(caps["Compliance"] as string[]).map((n) => n.href)).toContain("#/admin/lists");
    expect(requiredCapability(parseRoute("#/gate/PRS-1/G2"))).toBe("sharia");
    expect(requiredCapability(parseRoute("#/gate/PRS-1/HSA"))).toBe("sharia");
    expect(requiredCapability(parseRoute("#/gate/PRS-1/G3"))).toBe("compliance");
    expect(requiredCapability(parseRoute("#/gate/PRS-1/G4"))).toBe("approver");
    expect(requiredCapability(parseRoute("#/console/scr"))).toBe("console:scr");
    expect(allowed(parseRoute("#/console/scr"), caps["Payments"] as string[])).toBe(false);
    expect(allowed(parseRoute("#/console/pay"), caps["Payments"] as string[])).toBe(true);
    expect(allowed(parseRoute("#/replay"), caps["Examiner"] as string[])).toBe(false);
    expect(allowed(parseRoute("#/intake"), caps["TradeOps"] as string[])).toBe(true);
    expect(allowed(parseRoute("#/agents"), caps["Head"] as string[])).toBe(true);
  });

  it("a person who lacks the gate role is told so, never offered the signing control", async () => {
    window.location.hash = "#/gate/PRS-1/G3";
    appWith(meOf(["ShariaBoard"], caps["Sharia"] as string[]), {});
    expect(await screen.findByText(/not available for your role/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /re-authenticate and sign/i })).toBeNull();
  });
});

describe("gate views", () => {
  const SHARIA = { ...BASE, state: "AWAITING_DECISIONS", open_gates: [GATE("G2", "ShariaBoard")], memo: { status: "completed", sequence_check: { result: "failed", rule_set_version: "1", failed_or_incomplete_rules: ["MUR-3"] }, memo: { title: "Memo", sections: [{ heading: "Structure", body_markdown: "<b>bold?</b> **markdown**" }] }, deviations: [{ description: "Purchase before possession", referral: true }], questions_for_board: ["Is the agency valid?"] } };

  it("G2 offers approve and refer_to_HSA with the memo as inert text", async () => {
    window.location.hash = "#/gate/PRS-1/G2";
    appWith(meOf(["ShariaBoard"], ["cases", "sharia"]), { "GET /api/presentations/PRS-1": SHARIA });
    expect(await screen.findByText("<b>bold?</b> **markdown**")).toBeInTheDocument();         // shown as text, never interpreted
    expect(document.querySelector("main b")).toBeNull();
    expect(screen.getByText("failed")).toBeInTheDocument();
    expect(screen.getByLabelText(/Approve the structure/)).toBeInTheDocument();
    expect(screen.getByLabelText(/Refer to the Higher Sharia Authority/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/Release the hold/)).toBeNull();
  });

  it("a referred case shows its parked state and the HSA ruling form with a mandatory reference", async () => {
    window.location.hash = "#/gate/PRS-1/HSA";
    appWith(meOf(["ShariaBoard"], ["cases", "sharia"]), { "GET /api/presentations/PRS-1": { ...SHARIA, state: "AWAITING_HSA_RULING", open_gates: [GATE("HSA", "ShariaBoard")] } });
    expect(await screen.findByText(/Parked: the board referred this case/)).toBeInTheDocument();
    expect(screen.getByLabelText(/Endorsed: the case resumes/)).toBeInTheDocument();
    expect(screen.getByLabelText(/Rejected: the Murabaha leg is closed/)).toBeInTheDocument();
    expect(screen.getByLabelText(/HSA reference \(mandatory\)/)).toBeRequired();
  });

  it("G3 offers release only, shows the hold, the clocks and the screening result", async () => {
    window.location.hash = "#/gate/PRS-1/G3";
    appWith(meOf(["Compliance.Officer"], ["cases", "compliance"]), {
      "GET /api/presentations/PRS-1": { ...BASE, state: "AWAITING_DECISIONS", open_gates: [GATE("G3", "Compliance.Officer")], clocks: [{ clock_type: "freeze", due_at: "2026-11-20T09:00:00.000Z", fired_at: null, caught_up: false }], compliance: { screening_status: "potential_match" } },
      "GET /api/console/cbs/holds": { holds: [{ hold_id: "H-1" }] }, "GET /api/console/aml/alerts": { alerts: [] },
    });
    expect(await screen.findByLabelText(/Release the hold \(the only decision of this gate\)/)).toBeInTheDocument();
    expect(screen.getAllByRole("radio")).toHaveLength(1);
    expect(await screen.findByText(/H-1/)).toBeInTheDocument();
    expect(screen.getByText(/potential_match/)).toBeInTheDocument();
    expect(screen.getByText(/freeze: due/)).toBeInTheDocument();
  });

  it("G4 shows earlier signers, the USD equivalent with the FX label and the limit, and blocks a prior signer", async () => {
    window.location.hash = "#/gate/PRS-1/G4";
    appWith(meOf(["SecondApprover"], ["cases", "approver"]), {
      "GET /api/presentations/PRS-1": { ...BASE, amount: "500000.00", state: "AWAITING_DECISIONS", usd_equivalent: { amount: "136150.00", currency: "USD", label: "synthetic, not a market rate", limit_usd: "100000", requires_g4: true }, open_gates: [GATE("G4", "SecondApprover", false, "PRIOR_SIGNER")], signers: [{ gate: "G1", decision: "approve", approver_upn: "tf.examiner@demo.test", role: "Examiner", signed_at: "2026-11-19T10:00:00.000Z" }], payment: { instruction: { creditor_agent_bic: "TESTAEXX" } } },
    });
    expect(await screen.findByText("tf.examiner@demo.test")).toBeInTheDocument();
    expect(screen.getAllByText(/USD 136150\.00/).length).toBeGreaterThan(0);
    expect(screen.getAllByText("(synthetic, not a market rate)").length).toBeGreaterThan(0);
    expect(screen.getByText(/required for this amount/)).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(/already signed an earlier gate/);
    expect(screen.getByRole("button", { name: /re-authenticate and sign/i })).toBeDisabled();
  });

  it("the signer inbox lists only the cases waiting for the person at their gate", async () => {
    window.location.hash = "#/compliance";
    appWith(meOf(["Compliance.Officer"], ["cases", "compliance"]), { "GET /api/presentations?awaiting=me": { presentations: [{ presentation_ref: "PRS-7", amount: "1.00", currency: "USD", state: "AWAITING_DECISIONS", awaiting_my_signature: ["G3"] }, { presentation_ref: "PRS-8", amount: "1.00", currency: "USD", state: "X", awaiting_my_signature: ["G1"] }] } });
    expect(await screen.findByRole("link", { name: "PRS-7" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "PRS-8" })).toBeNull();
    expect(screen.getByRole("link", { name: "Open G3" })).toHaveAttribute("href", "#/gate/PRS-7/G3");
  });
});

describe("examination and G1", () => {
  const FINDING = (over: Record<string, unknown> = {}) => ({ finding_id: "F1", category: "amount", severity: "major", requirement: "UCP 600 18(b)", observed: "<script>alert(1)</script>", reasoning: "x", ucp_citation: { source: "UCP 600", clause: "18(b)" }, isbp_citation: null, other_citations: [], confidence: 0.9, notice_text: "Amount exceeds", examiner_hint: null, document_ids: [], decision: null, edited_by_me: false, needs_second_examiner: false, ...over });
  const CASE = (findings: unknown[], gate = GATE("G1", "Examiner")) => ({ ...BASE, state: "AWAITING_DECISIONS", open_gates: [gate], findings });

  it("signing is blocked until every finding is decided, and a decided edit shows the second-examiner requirement", async () => {
    window.location.hash = "#/examination/PRS-1";
    appWith(meOf(["Examiner"], ["cases", "examination"]), { "GET /api/presentations/PRS-1": CASE([FINDING({ decision: { action: "edit", reason_code: "WORDING", edited_text: "t", decided_at: null, editor_upn: "tf.examiner@demo.test" }, needs_second_examiner: true, edited_by_me: true }), FINDING({ finding_id: "F2" })]) });
    expect(await screen.findByText(/another Examiner must approve this edit \(RJ-12\); that is not you/)).toBeInTheDocument();
    expect(screen.getByText(/Decide every finding before signing/)).toBeInTheDocument();
    const accepts = screen.getAllByRole("button", { name: "Accept" });
    expect(accepts[0]).toBeDisabled();                                                          // the editor of F1 cannot accept it (SELF_APPROVAL); the title says why
    expect(accepts[0]).toHaveAttribute("title", expect.stringMatching(/you cannot accept it/));
    expect(accepts[1]).toBeEnabled();
    expect(screen.getByRole("button", { name: /re-authenticate and sign/i })).toBeDisabled();
    expect(screen.getAllByText("<script>alert(1)</script>").length).toBeGreaterThan(0);          // agent text is inert
    expect(document.querySelector("main script")).toBeNull();
  });

  it("suggests the refusal when a discrepancy is approved and the compliant sign-off when none is", async () => {
    window.location.hash = "#/examination/PRS-1";
    appWith(meOf(["Examiner"], ["cases", "examination"]), { "GET /api/presentations/PRS-1": CASE([FINDING({ decision: { action: "accept", reason_code: null, edited_text: null, decided_at: null, editor_upn: "x" } })]) });
    expect(await screen.findByLabelText(/Refusal: the approved discrepancies are notified/)).toBeChecked();
  });

  it("a decision sends only the action and the reason: no editor identity", async () => {
    window.location.hash = "#/examination/PRS-1";
    const { calls } = appWith(meOf(["Examiner"], ["cases", "examination"]), { "GET /api/presentations/PRS-1": CASE([FINDING()]), "PUT /api/presentations/PRS-1/findings/F1": { recorded: true } });
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    await userEvent.clear(screen.getByLabelText(/Edited finding text/));
    await userEvent.type(screen.getByLabelText(/Edited finding text/), "Amount differs");
    await userEvent.click(screen.getByRole("button", { name: /save the edit/i }));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ action: "edit", reason_code: "WORDING", edited_text: "Amount differs" });
  });

  it("shows a finding in the schema's own shape (severity `material`) with the three decision buttons, while G1 waits for the decisions", async () => {
    window.location.hash = "#/examination/PRS-1";
    appWith(meOf(["Examiner"], ["cases", "examination"]), { "GET /api/presentations/PRS-1": CASE([FINDING({ finding_id: "F-01", severity: "material", category: "issuer_or_signature", ucp_citation: { source: "UCP600", clause: "14(a)", passage_id: "P1" } })]) });
    const card = await screen.findByRole("article", { name: "Finding F-01" });
    expect(within(card).getByText("material")).toBeInTheDocument();
    for (const name of ["Accept", "Edit", "Reject (not a discrepancy)"]) expect(within(card).getByRole("button", { name })).toBeEnabled();
    expect(screen.getByText(/Decide every finding before signing/)).toBeInTheDocument();
  });

  it("without an open G1 gate nothing can be signed", async () => {
    window.location.hash = "#/examination/PRS-1";
    appWith(meOf(["Examiner"], ["cases", "examination"]), { "GET /api/presentations/PRS-1": { ...CASE([FINDING()]), open_gates: [] } });
    expect(await screen.findByText(/Gate G1 is not open/)).toBeInTheDocument();
  });
});

describe("operations, agents, replay", () => {
  it("lists the deadline queue by deadline with banking days and flags an overdue case", async () => {
    window.location.hash = "#/queue";
    appWith(meOf(["HeadTradeOps"], ["cases", "queue"]), { "GET /api/queue": { as_of: "2027-01-15T08:00:00.000Z", count: 2, items: [
      { presentation_ref: "PRS-B", credit_ref: "LC-2", state: "UNDER_EXAMINATION", supervisor_risk: "high", deadline: "2027-01-14T05:00:00.000Z", deadline_kind: "escalation_2", issue_by: null, overdue: true, banking_day: 3, banking_days_to_issue_by: -1, open_gates: [], overlays: { hold: false, stopped: false, manual_queue: false } },
      { presentation_ref: "PRS-A", credit_ref: "LC-1", state: "AWAITING_DECISIONS", supervisor_risk: "normal", deadline: "2027-01-17T05:00:00.000Z", deadline_kind: "escalation_3", issue_by: null, overdue: false, banking_day: 5, banking_days_to_issue_by: 2, open_gates: ["G2"], overlays: { hold: true, stopped: false, manual_queue: false } }] } });
    const rows = await screen.findAllByRole("row");
    expect(rows[1]).toHaveTextContent("PRS-B");
    expect(rows[1]).toHaveTextContent(/overdue/);
    expect(rows[1]).toHaveTextContent(/1 past/);
    expect(rows[2]).toHaveTextContent("2 banking day(s)");
  });

  it("stop is offered to the model owner but re-arm is not; stop re-authenticates first and forwards nothing but the reason", async () => {
    window.location.hash = "#/agents";
    const { auth, calls } = appWith(meOf(["ModelOwner"], ["cases", "agents"]), {
      "GET /api/agents": { agents: [{ agent: "release", state: "running" }, { agent: "sharia", state: "stopped", changed_by: "someone" }] },
      "POST /api/agents/release/stop": { agent: "release", state: "stopped", confirmed: true },
    });
    expect(await screen.findByText(/Only the head of trade operations re-arms/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /re-arm/i })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /stop/i }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(auth.order).toEqual(["stepUp"]);
    const post = calls.find((c) => c.method === "POST");
    expect(post).toMatchObject({ url: "/api/agents/release/stop", authorization: "Bearer STEP-UP-TOKEN", body: {} });
    expect(await screen.findByText(/release is stopped \(confirmed at the gateway\)/)).toBeInTheDocument();
  });

  it("the head of trade operations can re-arm, and an unconfirmed gateway write is explained", async () => {
    window.location.hash = "#/agents";
    appWith(meOf(["HeadTradeOps"], ["cases", "agents"]), {
      "GET /api/agents": { agents: [{ agent: "sharia", state: "stopped" }] },
      "POST /api/agents/sharia/rearm": () => jsonResponse({ error: "KS_UNCONFIRMED" }, 504),
    });
    await userEvent.click(await screen.findByRole("button", { name: /re-arm/i }));
    expect(await screen.findByText(/gateway did not confirm/)).toBeInTheDocument();
  });

  it("the replay recomputes the chain in the browser and shows both verdicts; a tampered chain is flagged", async () => {
    Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
    window.location.hash = "#/replay/PRS-FIXTURE";
    const rows = fixture.rows as JournalRow[];
    const replay = (journal: JournalRow[]) => ({ presentation_ref: "PRS-FIXTURE", case: { state: "SEALED" }, timeline: [{ at: "2026-11-20T09:00:00.000Z", kind: "event", title: "state_changed", actor: "workflow", detail: {} }], clocks: [], gates: [], journal, journal_verification: { ok: true, count: journal.length, broken_seq: null, reason: null }, decision_records: [] });
    appWith(meOf(["Auditor.ReadOnly"], ["cases", "replay"]), { "GET /api/replay/PRS-FIXTURE": replay(rows) });
    expect(await screen.findByText(/chain intact \(4 entries\)/, { selector: "span" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByText(/chain intact/)).toHaveLength(2));
    expect(await screen.findByText("state_changed", { selector: "strong span" })).toBeInTheDocument();
  });

  it("flags a chain that does not verify in the browser even if the server said it did", async () => {
    Object.defineProperty(globalThis, "crypto", { value: webcrypto, configurable: true });
    window.location.hash = "#/replay/PRS-FIXTURE";
    const rows = (fixture.rows as JournalRow[]).map((r, i) => (i === 2 ? { ...r, actor: "tampered" } : r));
    appWith(meOf(["Auditor.ReadOnly"], ["cases", "replay"]), { "GET /api/replay/PRS-FIXTURE": { presentation_ref: "PRS-FIXTURE", case: null, timeline: [], clocks: [], gates: [], journal: rows, journal_verification: { ok: true, count: 4, broken_seq: null, reason: null }, decision_records: [] } });
    expect(await screen.findByText(/chain broken at entry 3: entry_hash does not match the content/)).toBeInTheDocument();
  });
});

describe("console, payments and notices", () => {
  it("the console is read only and shows a table", async () => {
    window.location.hash = "#/console/pay";
    appWith(meOf(["PaymentsOps"], ["cases", "console:pay"]), { "GET /api/console/pay/instructions": { instructions: [{ instruction_id: "PAY-1", status: "held", reason_code: "OPEN_HOLD" }] } });
    expect(await screen.findByText("PAY-1")).toBeInTheDocument();
    expect(screen.getByText(/Read-only view of a simulated system/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /release|delete|save|edit/i })).toBeNull();
  });

  it("payments operations release an open exception through the hub", async () => {
    window.location.hash = "#/payments";
    const { calls } = appWith(meOf(["PaymentsOps"], ["cases", "payments"]), {
      "GET /api/payments/exceptions": { exceptions: [{ instruction_id: "PAY-9", presentation_ref: "PRS-1", status: "open", reason_code: "FINAL_RESCREEN" }] }, "GET /api/payments/approved-cases": { approved_cases: [] },
      "POST /api/payments/PAY-9/manual-release": { status: "released" },
    });
    await userEvent.click(await screen.findByRole("button", { name: /manual release/i }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(await screen.findByText(/PAY-9 was released manually/)).toBeInTheDocument();
  });

  it("a manual release tells the case, and says so when the case was not told", async () => {
    window.location.hash = "#/payments";
    appWith(meOf(["PaymentsOps"], ["cases", "payments"]), {
      "GET /api/payments/exceptions": { exceptions: [{ instruction_id: "PAY-9", presentation_ref: "PRS-1", status: "open", reason_code: "FINAL_RESCREEN" }] }, "GET /api/payments/approved-cases": { approved_cases: [] },
      "POST /api/payments/PAY-9/manual-release": { status: "accepted", workflow_event: { status: "not_raised", code: "UPSTREAM_ERROR" } },
    });
    await userEvent.click(await screen.findByRole("button", { name: /manual release/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/released at the payment hub, but the case was not told \(UPSTREAM_ERROR\)/);
  });

  it("a released exception offers to notify the case again, and the answer says the case was told", async () => {
    window.location.hash = "#/payments";
    appWith(meOf(["PaymentsOps"], ["cases", "payments"]), {
      "GET /api/payments/exceptions": { exceptions: [{ instruction_id: "PAY-9", presentation_ref: "PRS-1", status: "released", reason_code: "FINAL_RESCREEN" }] }, "GET /api/payments/approved-cases": { approved_cases: [] },
      "POST /api/payments/PAY-9/manual-release": { status: "already_released", workflow_event: { status: "raised" } },
    });
    await userEvent.click(await screen.findByRole("button", { name: /notify case/i }));
    expect(await screen.findByText(/the case was told/)).toBeInTheDocument();
  });

  it("the notice feed shows text inertly and links only inside the app", async () => {
    window.location.hash = "#/notices";
    appWith(meOf(["Compliance.Officer"], ["cases", "notices"]), { "GET /api/notices": { notices: [
      { notice_id: "1", presentation_ref: "PRS-1", kind: "gate_opened", gate: "G3", subject: "Action needed: case PRS-1", body: "<a href=\"https://evil.example\">click</a>", deadline_at: "2026-11-24T09:00:00.000Z", deep_link: "/#/gate/PRS-1/G3", created_at: "2026-11-19T09:00:00.000Z", read: false },
      { notice_id: "2", presentation_ref: "PRS-2", kind: "gate_opened", gate: "G3", subject: "Other", body: "b", deadline_at: null, deep_link: null, created_at: null, read: false }] } });
    expect(await screen.findByText("<a href=\"https://evil.example\">click</a>")).toBeInTheDocument();
    const links = screen.getAllByRole("link", { name: "Open the case" });
    expect(links.map((a) => a.getAttribute("href"))).toEqual(["#/gate/PRS-1/G3", "#/cases/PRS-2"]);
    expect(document.querySelector("a[href^='https://evil']")).toBeNull();
  });
});

describe("intake", () => {
  it("registers a presentation with a past date and moves on to the upload", async () => {
    window.location.hash = "#/intake";
    const { calls } = appWith(meOf(["TradeOps.Officer"], ["cases", "intake"]), { "POST /api/presentations": { presentation_ref: "PRS-20261122-ABC123", created: true, state: "RECEIVED" } });
    await userEvent.type(await screen.findByLabelText(/Credit reference/), "LC-2026/0042");
    await userEvent.type(screen.getByLabelText(/Presentation date/), "2026-10-01");
    await userEvent.type(screen.getByLabelText(/^Amount/), "125000.50");
    await userEvent.click(screen.getByRole("button", { name: "Register" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ credit_ref: "LC-2026/0042", presentation_date: "2026-10-01", amount: "125000.50", currency: "USD" });
    await waitFor(() => expect(window.location.hash).toBe("#/intake/PRS-20261122-ABC123"));
  });

  it("sends an optional prepared scenario id with the registration and refuses a malformed one before any call", async () => {
    window.location.hash = "#/intake";
    const { calls } = appWith(meOf(["TradeOps.Officer"], ["cases", "intake"]), { "POST /api/presentations": { presentation_ref: "PRS-20261122-DEF456", created: true, state: "RECEIVED" } });
    await userEvent.type(await screen.findByLabelText(/Credit reference/), "LC-2026/0043");
    await userEvent.type(screen.getByLabelText(/Presentation date/), "2026-10-02");
    await userEvent.type(screen.getByLabelText(/^Amount/), "1000");
    await userEvent.type(screen.getByLabelText(/Prepared scenario pack/), "hp-1");
    await userEvent.click(screen.getByRole("button", { name: "Register" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/catalogue id such as HP-1/);
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
    await userEvent.clear(screen.getByLabelText(/Prepared scenario pack/));
    await userEvent.type(screen.getByLabelText(/Prepared scenario pack/), " RL-1b ");
    await userEvent.click(screen.getByRole("button", { name: "Register" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ credit_ref: "LC-2026/0043", presentation_date: "2026-10-02", amount: "1000", currency: "USD", scenario_id: "RL-1b" });
    await waitFor(() => expect(window.location.hash).toBe("#/intake/PRS-20261122-DEF456"));
  });

  it("checkScenarioId accepts catalogue ids and an empty value, and nothing else", () => {
    expect(checkScenarioId("")).toEqual({ scenarioId: null });
    expect(checkScenarioId("  ")).toEqual({ scenarioId: null });
    for (const ok of ["HP-1", "RL-1b", "SH-2", "INT-1", "AB-12"]) expect(checkScenarioId(ok)).toEqual({ scenarioId: ok });
    for (const bad of ["hp-1", "H-1", "HPXX-1", "HP1", "HP-123", "HP-1B", "HP-1 ; DROP", "HP-1/../x", "<b>HP-1</b>"]) expect(checkScenarioId(bad)).toEqual({ error: "BAD_SCENARIO_ID" });
  });

  it("refuses a file of the wrong type before any upload and uploads an allowed one as the raw body", async () => {
    window.location.hash = "#/intake/PRS-1";
    const { calls } = appWith(meOf(["TradeOps.Officer"], ["cases", "intake"]), {
      "GET /api/presentations/PRS-1": { ...BASE, state: "RECEIVED", open_gates: [], documents: [] }, "POST /api/presentations/PRS-1/documents": { created: true },
    });
    const input = await screen.findByLabelText(/File \(PDF, PNG/);
    const free = userEvent.setup({ applyAccept: false }); await free.upload(input, new File(["MZ"], "tool.exe", { type: "application/x-msdownload" }));
    await userEvent.click(screen.getByRole("button", { name: "Upload" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Only PDF, PNG, JPEG and TIFF/);
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
    await userEvent.upload(input, new File(["%PDF-1.7 test"], "invoice.pdf", { type: "application/pdf" }));
    await userEvent.click(screen.getByRole("button", { name: "Upload" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(calls.find((c) => c.method === "POST")?.url).toBe("/api/presentations/PRS-1/documents?declared_type=commercial_invoice");
  });
});

describe("case view", () => {
  it("shows quarantine, the parked HSA state, real dates and the banking day", async () => {
    window.location.hash = "#/cases/PRS-1";
    appWith(meOf(["TradeOps.Officer"], ["cases", "intake"]), { "GET /api/presentations/PRS-1": { ...BASE, state: "AWAITING_HSA_RULING", open_gates: [], overlays: { hold: true, stopped: false, manual_queue: false }, banking_day: 3, banking_days_to_issue_by: 2,
      documents: [{ document_id: GUID, declared_type: "bill_of_lading", content_type: "application/pdf", size_bytes: 5, page_count: 1, malware_status: "infected", prompt_shield_status: "pending", layout_status: "pending", quarantined: true, malware_signature: "Test.Sig", shield_detail: null, layout_error: null }], review: { total: 0, reviewed: 0, pending: 0 } } });
    expect(await screen.findByText(/quarantined: Test\.Sig/)).toBeInTheDocument();
    expect(screen.getByText(/Parked: settlement is blocked/)).toBeInTheDocument();
    expect(screen.getByText(/3 ; 2 banking day\(s\) to issue-by/)).toBeInTheDocument();
    expect(screen.getByText(/= USD 68076\.65/)).toBeInTheDocument();
  });

  it("shows the refusal issuance form for a refused case to the trade operations officer", async () => {
    window.location.hash = "#/cases/PRS-1";
    appWith(meOf(["TradeOps.Officer"], ["cases", "intake"]), { "GET /api/presentations/PRS-1": { ...BASE, state: "REFUSED", open_gates: [], documents: [], review: { total: 0, reviewed: 0, pending: 0 } } });
    expect(await screen.findByRole("heading", { name: /Record refusal issuance/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /attest manual handoff/i })).toBeInTheDocument();
  });
});

describe("page switch", () => {
  it("renders an unknown route as a missing page", () => {
    renderApp(<Page route={{ name: "notfound", params: {} }} />);
    expect(screen.getByText(/does not exist/)).toBeInTheDocument();
  });
  it("an ApiError carries status and code for the UI", () => {
    expect(new ApiError(403, "SELF_APPROVAL").code).toBe("SELF_APPROVAL");
    void act;
  });
});
