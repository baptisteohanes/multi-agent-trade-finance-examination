import { useState, type FormEvent } from "react";
import { describe } from "../api";
import { StepUpError } from "../auth";
import { localHash } from "../router";
import type { Notice } from "../types";
import { Badge, Inert, Loaded, PageTitle, Time, stepUpMessage, useApp, useLoad } from "../ui";

/** The in-app notice feed. Notices carry the case reference, the gate, the deadline and a deep link only. The feed is loaded when the page opens and by the Refresh button: there is no timer, so
 *  the workbench never keeps the serverless database awake. */
export function NoticesPage() {
  const { api } = useApp();
  const state = useLoad(() => api.get<{ notices: Notice[] }>("/api/notices"), []);
  return (
    <>
      <PageTitle title="Notices"><button type="button" onClick={state.reload}>Refresh</button></PageTitle>
      <Loaded state={state}>
        {(d) => d.notices.length === 0 ? <p>No notices.</p> : (
          <ul className="notices">
            {d.notices.map((n) => {
              const target = localHash(n.deep_link);
              return (
                <li key={n.notice_id}>
                  <strong><Inert text={n.subject} /></strong> {n.gate && <Badge>{n.gate}</Badge>} {n.kind === "gate_reopened" && <Badge kind="warn">gate re-opened: new deadline</Badge>} <Time iso={n.created_at} />
                  <p><Inert text={n.body} /></p>
                  {n.deadline_at && <p>Due <Time iso={n.deadline_at} /></p>}
                  {target ? <a href={target}>Open the case</a> : <a href={`#/cases/${n.presentation_ref}`}>Open the case</a>}
                </li>
              );
            })}
          </ul>
        )}
      </Loaded>
    </>
  );
}

/** Screening list administration (SC-8; synthetic lists only), signed in again like a gate. */
export function ListsPage() {
  const { api, auth } = useApp();
  const [list, setList] = useState("SYN-LIST");
  const [name, setName] = useState("");
  const [kind, setKind] = useState<"individual" | "entity" | "vessel">("entity");
  const [aliases, setAliases] = useState("");
  const [country, setCountry] = useState("");
  const [message, setMessage] = useState<{ kind: "ok" | "bad"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      const token = await auth.stepUp();
      const entry = { entry_type: kind, name: name.trim(), aliases: aliases.split(",").map((a) => a.trim()).filter(Boolean), script: /[\u0600-\u06FF]/.test(name) ? "arabic" : "latin", country: country.trim().toUpperCase() };
      await api.post(`/api/admin/screening-lists/${encodeURIComponent(list)}/entries`, { entry }, token);
      setMessage({ kind: "ok", text: "The entry was added. Open presentations are re-screened by the screening system." });
      setName("");
    } catch (err) {
      setMessage({ kind: "bad", text: err instanceof StepUpError ? stepUpMessage(err.code) : describe(err) });
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <PageTitle title="Screening lists (synthetic)" />
      <p className="hint">Adding an entry asks you to sign in again. The lists are synthetic; this is not a real sanctions list.</p>
      <form onSubmit={(e) => void submit(e)} aria-label="Add a list entry">
        <label>List (publisher)<input value={list} onChange={(e) => setList(e.target.value)} pattern="[A-Za-z0-9._:-]{1,64}" required /></label>
        <label>Name<input value={name} onChange={(e) => setName(e.target.value)} maxLength={256} required dir="auto" /></label>
        <label>Type<select value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}><option value="individual">individual</option><option value="entity">entity</option><option value="vessel">vessel</option></select></label>
        <label>Aliases (comma separated)<input value={aliases} onChange={(e) => setAliases(e.target.value)} dir="auto" /></label>
        <label>Country (ISO 2 letters)<input value={country} onChange={(e) => setCountry(e.target.value)} maxLength={2} pattern="[A-Za-z]{0,2}" /></label>
        <button type="submit" disabled={busy || !name.trim()}>Re-authenticate and add</button>
        <div aria-live="polite">{message && <p className={message.kind === "ok" ? "ok" : "error"} role={message.kind === "bad" ? "alert" : "status"}>{message.text}</p>}</div>
      </form>
    </>
  );
}
