import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { CasesPage } from "./pages/Cases";
import { GateInbox } from "./pages/Gates";
import { QueuePage } from "./pages/Operations";
import { renderApp } from "./test-utils";

/** Every cell of a table carries a data-label equal to its column header, ready for the narrow card list (the row header is the card title and needs none). */
function expectLabelled(table: HTMLElement): void {
  const headers = within(table).getAllByRole("columnheader").map((h) => h.textContent ?? "");
  expect(headers.length).toBeGreaterThan(1);
  const rows = within(table).getAllByRole("row").slice(1);
  expect(rows.length).toBeGreaterThan(0);
  for (const row of rows) {
    const cells = Array.from(row.children);
    expect(cells.length, row.textContent ?? "").toBe(headers.length);
    cells.forEach((cell, i) => {
      if (cell.tagName === "TH") expect(cell.getAttribute("scope")).toBe("row");
      else expect(cell.getAttribute("data-label"), `${cell.textContent} (column ${i})`).toBe(headers[i]);
    });
  }
}

const SUMMARY = { presentation_ref: "PRS-1", credit_ref: "LC-001", presentation_date: "2026-11-18", amount: "250000.00", currency: "AED", state: "UNDER_EXAMINATION", awaiting_my_signature: ["G4"], overlays: { hold: true, stopped: false, manual_queue: false } };

describe("data-label on table cells", () => {
  it("labels every cell of the Cases table with its column header", async () => {
    renderApp(<CasesPage />, { roles: ["Examiner"], routes: { "GET /api/presentations": { presentations: [SUMMARY, { ...SUMMARY, presentation_ref: "PRS-2", awaiting_my_signature: [], overlays: {} }] } } });
    expectLabelled(await screen.findByRole("table", { name: /presentations \(newest first\)/i }));
  });

  it("labels every cell of the Gate G4 inbox", async () => {
    renderApp(<GateInbox owner="approver" />, { roles: ["Approver"], capabilities: ["cases", "approver"], routes: { "GET /api/presentations?awaiting=me": { presentations: [SUMMARY] } } });
    expectLabelled(await screen.findByRole("table", { name: /waiting for your signature/i }));
  });

  it("labels every cell of the Deadline queue", async () => {
    renderApp(<QueuePage />, {
      roles: ["HeadTradeOps"],
      capabilities: ["cases", "queue"],
      routes: { "GET /api/queue": { as_of: "2027-01-15T08:00:00.000Z", count: 1, items: [{ presentation_ref: "PRS-B", credit_ref: "LC-2", state: "UNDER_EXAMINATION", supervisor_risk: "high", deadline: "2027-01-14T05:00:00.000Z", deadline_kind: "escalation_2", issue_by: null, overdue: true, banking_day: 3, banking_days_to_issue_by: -1, open_gates: [], overlays: { hold: false, stopped: false, manual_queue: false } }] } },
    });
    expectLabelled(await screen.findByRole("table", { name: /open presentations by deadline/i }));
  });
});
