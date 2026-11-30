import { useState } from "react";
import { describe } from "../api";
import { StepUpError } from "../auth";
import type { AgentState } from "../types";
import { Badge, Inert, Loaded, PageTitle, Time, hasRole, stepUpMessage, useApp, useLoad } from "../ui";

/**
 * Agent switches. The workbench only forwards the request: stop is offered to ModelOwner and HeadTradeOps, re-arm to HeadTradeOps only, both after a step-up sign-in; the workflow is the single
 * writer of the switch (layer 1, the gateway named value) and of the journal entry.
 */
export function AgentsPage() {
  const { api, auth, me } = useApp();
  const canRearm = hasRole(me, "HeadTradeOps");
  const state = useLoad(() => api.get<{ agents: AgentState[] }>("/api/agents"), []);
  const [busy, setBusy] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [message, setMessage] = useState<{ kind: "ok" | "bad"; text: string } | null>(null);

  const act = async (agent: string, action: "stop" | "rearm") => {
    setBusy(agent);
    setMessage(null);
    try {
      const token = await auth.stepUp();
      const result = await api.post<{ state: string; confirmed: boolean }>(`/api/agents/${agent}/${action}`, reason.trim() ? { reason: reason.trim() } : {}, token);
      setMessage({ kind: "ok", text: `${agent} is ${result.state}${result.confirmed ? " (confirmed at the gateway)" : ""}. The change is journaled.` });
      state.reload();
    } catch (e) {
      setMessage({ kind: "bad", text: e instanceof StepUpError ? stepUpMessage(e.code) : describe(e) });
      state.reload();
    } finally {
      setBusy(null);
    }
  };

  return (
    <>
      <PageTitle title="Agent switches"><button type="button" onClick={state.reload}>Refresh</button></PageTitle>
      <p>A stop takes effect from the next step of every open presentation. Clocks and holds continue. Layers 1 and 2 only: identity disable is not implemented.</p>
      <label>Reason (optional, recorded)<input value={reason} onChange={(e) => setReason(e.target.value)} maxLength={200} /></label>
      <div aria-live="polite">{message && <p role={message.kind === "bad" ? "alert" : "status"} className={message.kind === "ok" ? "ok" : "error"}>{message.text}</p>}</div>
      <Loaded state={state}>
        {(d) => (
          <table>
            <caption>The six agents</caption>
            <thead><tr><th scope="col">Agent</th><th scope="col">State</th><th scope="col">Changed</th><th scope="col">By</th><th scope="col">Actions</th></tr></thead>
            <tbody>
              {d.agents.map((a) => (
                <tr key={a.agent}>
                  <th scope="row">{a.agent}</th>
                  <td data-label="State"><Badge kind={a.state === "running" ? "ok" : "bad"}>{a.state}</Badge>{a.split && <> <Badge kind="warn">workflow only: gateway not confirmed</Badge></>}</td>
                  <td data-label="Changed"><Time iso={a.changed_at ?? null} /></td>
                  <td data-label="By"><Inert text={a.changed_by ?? ""} /></td>
                  <td data-label="Actions">
                    {a.state === "running" && <button type="button" disabled={busy !== null} onClick={() => void act(a.agent, "stop")}>Stop…</button>}
                    {a.state !== "running" && canRearm && <button type="button" disabled={busy !== null} onClick={() => void act(a.agent, "rearm")}>Re-arm…</button>}
                    {a.state !== "running" && !canRearm && <small>Only the head of trade operations re-arms.</small>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Loaded>
    </>
  );
}
