import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { SubmitPanel } from "./pages/Intake";
import { jsonResponse, renderApp } from "./test-utils";

const TRADEOPS = ["TradeOps.Officer"];

describe("Submit for examination", () => {
  it("is disabled until a document is registered, with a hint", () => {
    renderApp(<SubmitPanel presentationRef="PRS-1" state="RECEIVED" documents={0} />, { roles: TRADEOPS, capabilities: ["intake"] });
    expect(screen.getByRole("button", { name: /submit for examination/i })).toBeDisabled();
    expect(screen.getByText(/upload at least one document/i)).toBeInTheDocument();
  });

  it("posts the submission once and tells the page to reload the case", async () => {
    const onSubmitted = vi.fn();
    const { calls } = renderApp(<SubmitPanel presentationRef="PRS-1" state="RECEIVED" documents={2} onSubmitted={onSubmitted} />, {
      roles: TRADEOPS, capabilities: ["intake"], routes: { "POST /api/presentations/PRS-1/submit": { status: "accepted", event: "intake_complete" } },
    });
    await userEvent.click(screen.getByRole("button", { name: /submit for examination/i }));
    await waitFor(() => expect(onSubmitted).toHaveBeenCalledTimes(1));
    expect(calls.filter((c) => c.method === "POST").map((c) => [c.url, c.body])).toEqual([["/api/presentations/PRS-1/submit", {}]]);
    expect(await screen.findByText(/Submitted\. The documents are now analysed/)).toBeInTheDocument();
  });

  it("explains that the clock is running while the case waits, and is off once the case has moved past RECEIVED", () => {
    const first = renderApp(<SubmitPanel presentationRef="PRS-1" state="RECEIVED" documents={1} />, { roles: TRADEOPS, capabilities: ["intake"] });
    expect(screen.getByText(/five-banking-day clock is already running and is not paused/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /submit for examination/i })).toBeEnabled();
    first.unmount();
    renderApp(<SubmitPanel presentationRef="PRS-1" state="EXTRACTED" documents={1} />, { roles: TRADEOPS, capabilities: ["intake"] });
    expect(screen.getByText(/already been submitted \(state EXTRACTED\)/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /submit for examination/i })).toBeDisabled();
  });

  it("shows a refusal of the server as an alert and does not claim success", async () => {
    const onSubmitted = vi.fn();
    renderApp(<SubmitPanel presentationRef="PRS-1" state="RECEIVED" documents={1} onSubmitted={onSubmitted} />, {
      roles: TRADEOPS, capabilities: ["intake"], routes: { "POST /api/presentations/PRS-1/submit": () => jsonResponse({ error: "NOT_AWAITING_INTAKE" }, 409) },
    });
    await userEvent.click(screen.getByRole("button", { name: /submit for examination/i }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(onSubmitted).not.toHaveBeenCalled();
    expect(screen.queryByText(/Submitted\./)).toBeNull();
  });
});
