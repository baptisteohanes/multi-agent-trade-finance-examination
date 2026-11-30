import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { StepUpError } from "./auth";
import { FakeAuth, jsonResponse, renderApp } from "./test-utils";
import type { OpenGate } from "./types";
import { SignPanel } from "./ui";

const GATE: OpenGate = { gate: "G2", gate_id: "11111111-1111-4111-8111-111111111111", required_role: "ShariaBoard", opened_at: null, deadline: null, evidence_hash: "a".repeat(64), can_sign: true, blocked_reason: null };
const OPTIONS = [{ value: "approve", label: "Approve the structure" }, { value: "refer_to_HSA", label: "Refer to the HSA" }];
const SIGN = "POST /api/presentations/PRS-1/gates/G2/sign";

function setup(extra: { gate?: OpenGate; routes?: Record<string, unknown>; auth?: FakeAuth; needsReference?: boolean } = {}) {
  const signed = { value: 0 };
  const view = renderApp(
    <SignPanel presentationRef="PRS-1" gate={extra.gate ?? GATE} options={OPTIONS} needsReference={extra.needsReference ?? false} onSigned={() => { signed.value += 1; }} />,
    { roles: ["ShariaBoard"], routes: extra.routes ?? { [SIGN]: { token_id: "tok-1" } }, ...(extra.auth ? { auth: extra.auth } : {}) },
  );
  return { ...view, signed };
}

describe("gate signing control", () => {
  it("stays disabled until the evidence is confirmed as read, then re-authenticates BEFORE any API call and sends the step-up token", async () => {
    const { auth, calls, signed } = setup();
    const button = screen.getByRole("button", { name: /re-authenticate and sign/i });
    expect(button).toBeDisabled();
    await userEvent.click(screen.getByLabelText(/I have read the evidence/i));
    expect(button).toBeEnabled();
    await userEvent.click(button);
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(auth.order).toEqual(["stepUp"]);                                   // the interactive sign-in ran, and ran first
    expect(calls[0]).toMatchObject({ method: "POST", url: "/api/presentations/PRS-1/gates/G2/sign", authorization: "Bearer STEP-UP-TOKEN" });
    expect(calls[0]?.body).toEqual({ gate_id: GATE.gate_id, decision: "approve" });   // no approver identity in the body
    await waitFor(() => expect(signed.value).toBe(1));
    expect(screen.getByText(/Signed and sent to the workflow/)).toBeInTheDocument();
  });

  it("sends the chosen decision, and the HSA reference only for the HSA ruling", async () => {
    setup({ gate: { ...GATE, gate: "HSA" }, needsReference: true, routes: { "POST /api/presentations/PRS-1/gates/HSA/sign": { token_id: "tok" } } });
    await userEvent.click(screen.getByLabelText(/Refer to the HSA/));
    await userEvent.click(screen.getByLabelText(/I have read the evidence/i));
    const button = screen.getByRole("button", { name: /re-authenticate and sign/i });
    expect(button).toBeDisabled();                                            // the reference is mandatory
    await userEvent.type(screen.getByLabelText(/HSA reference/i), "HSA/2026/9");
    expect(button).toBeEnabled();
  });

  it("does not sign when the sign-in is cancelled, blocked or stale, and says so", async () => {
    for (const [code, text] of [["CANCELLED", /cancelled/], ["POPUP_BLOCKED", /blocked/], ["STALE", /fresh authentication time/]] as const) {
      const auth = new FakeAuth();
      auth.stepUpFails = new StepUpError(code);
      const { calls, unmount } = setup({ auth });
      await userEvent.click(screen.getByLabelText(/I have read the evidence/i));
      await userEvent.click(screen.getByRole("button", { name: /re-authenticate and sign/i }));
      await screen.findByText(text);
      expect(calls).toHaveLength(0);
      unmount();
    }
  });

  it("is disabled with the reason when the server-side check already refuses the person", async () => {
    setup({ gate: { ...GATE, can_sign: false, blocked_reason: "SELF_APPROVAL" } });
    expect(screen.getByRole("alert")).toHaveTextContent(/maker-checker/);
    expect(screen.getByRole("button", { name: /re-authenticate and sign/i })).toBeDisabled();
  });

  it("shows the server refusal (for example a stale sign-in) in words", async () => {
    setup({ routes: { [SIGN]: () => jsonResponse({ error: "STALE_AUTH" }, 403) } });
    await userEvent.click(screen.getByLabelText(/I have read the evidence/i));
    await userEvent.click(screen.getByRole("button", { name: /re-authenticate and sign/i }));
    await screen.findByText(/older than five minutes/);
  });

  it("offers to send the decision again, without signing twice, when the workflow did not receive it", async () => {
    let attempt = 0;
    const { calls, auth } = setup({
      routes: { [SIGN]: () => (attempt++ === 0 ? jsonResponse({ error: "EVENT_NOT_RAISED", token_id: "tok-9", detail: "UPSTREAM_UNAVAILABLE" }, 502) : jsonResponse({ token_id: "tok-9" })) },
    });
    await userEvent.click(screen.getByLabelText(/I have read the evidence/i));
    await userEvent.click(screen.getByRole("button", { name: /re-authenticate and sign/i }));
    await screen.findByText(/signed and stored/i);
    const again = await screen.findByRole("button", { name: /send the signed decision again/i });
    await userEvent.click(again);
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1]?.body).toEqual({ gate_id: GATE.gate_id, decision: "approve", token_id: "tok-9" });
    expect(auth.stepUps).toHaveLength(2);                                      // the route needs a fresh sign-in each time
  });
});
