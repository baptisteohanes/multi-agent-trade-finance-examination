import { useState, type FormEvent } from "react";
import { describe } from "../api";
import { StepUpError } from "../auth";
import { href } from "../router";
import type { QueueItem } from "../types";
import { Badge, Inert, Loaded, PageTitle, Time, stepUpMessage, useApp, useLoad } from "../ui";

const RESUME_OUTCOMES: Record<string, string> = {
  resumed: "the failed step was run again",
  resume_refused: "the workflow refused the retry",
};

const RESUME_REFUSALS: Record<string, string> = {
  NOTHING_TO_RESUME: "nothing in the case could be run again",
  STATE_CHANGED: "the case had moved on since the failure",
  NOT_RESUMABLE: "this failure is for a person to resolve, not to retry (a refused signature, a refused payment or a refused refusal package)",
};

/** A case in the manual queue: why it is there, what became of earlier resume requests, and the one control that asks the workflow to run the failed step again. The workbench sends one case per
 *  request, with a fresh sign-in; the workflow checks role, step-up, the kill switch and the bound per presentation again. */
export function ManualQueueCell({ item, onDone }: { item: QueueItem; onDone: () => void }) {
  const { api, auth } = useApp();
  const detail = item.manual_queue;
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const [onlyArea, setOnlyArea] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ kind: "ok" | "bad"; text: string } | null>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      const token = await auth.stepUp();
      const body: Record<string, string> = {};
      if (onlyArea && detail?.area) body["area"] = detail.area;
      if (note.trim()) body["note"] = note.trim();
      const result = await api.post<{ resume_no?: number; remaining?: number }>(`/api/presentations/${item.presentation_ref}/manual-resume`, body, token);
      setMessage({ kind: "ok", text: `Accepted${result.resume_no ? ` (request ${result.resume_no}${typeof result.remaining === "number" ? `, ${result.remaining} left` : ""})` : ""}: the workflow runs the failed step again in a new conversation. Refresh to see the result.` });
      setOpen(false);
      setNote("");
      onDone();
    } catch (err) {
      setMessage({ kind: "bad", text: err instanceof StepUpError ? stepUpMessage(err.code) : describe(err) });
    } finally {
      setBusy(false);
    }
  };
  const last = detail?.last_resume;
  return (
    <div className="manual-queue">
      {detail?.reason ? <p><Badge kind="warn">manual queue</Badge> <Inert text={detail.reason} />{detail.area && <> (<Inert text={detail.area} />)</>}{detail.entered_at && <> since <Time iso={detail.entered_at} /></>}</p> : <p><Badge kind="warn">manual queue</Badge></p>}
      <p><small>{detail?.resume_requests ?? 0} resume request(s).{last && <> Last: {RESUME_OUTCOMES[last.stage] ?? last.stage}{last.reason && <> ({RESUME_REFUSALS[last.reason] ?? last.reason})</>}.</>}</small></p>
      {!open ? <button type="button" onClick={() => setOpen(true)}>Run the failed step again</button> : (
        <form onSubmit={(e) => void submit(e)} aria-label={`Resume ${item.presentation_ref}`}>
          {detail?.area && <label className="choice"><input type="checkbox" checked={onlyArea} onChange={(e) => setOnlyArea(e.target.checked)} /> Only the failure in <Inert text={detail.area} /></label>}
          <label>Note (optional)<input value={note} onChange={(e) => setNote(e.target.value)} maxLength={200} /></label>
          <p className="hint">The failed step starts again from the case&apos;s own state, in a new conversation. Nothing that already completed runs again, a stopped agent is not started and every gate keeps its state. You are asked to sign in again.</p>
          <button type="submit" disabled={busy}>{busy ? "Asking…" : "Re-authenticate and run again"}</button>{" "}
          <button type="button" onClick={() => setOpen(false)} disabled={busy}>Cancel</button>
        </form>
      )}
      <div aria-live="polite">{message && <p className={message.kind === "ok" ? "ok" : "error"} role={message.kind === "bad" ? "alert" : "status"}>{message.text}</p>}</div>
    </div>
  );
}

/** Deadline queue ordered by the next real deadline, with the banking-day count of the place of presentation (no demo clock; the calendar comes from the data). */
export function QueuePage() {
  const { api } = useApp();
  const state = useLoad(() => api.get<{ as_of: string; count: number; items: QueueItem[] }>("/api/queue"), []);
  return (
    <>
      <PageTitle title="Deadline queue"><button type="button" onClick={state.reload}>Refresh</button></PageTitle>
      <Loaded state={state}>
        {(d) => (
          <>
            <p>{d.count} open presentation(s), as of <Time iso={d.as_of} />. Ordered by the next deadline.</p>
            <table>
              <caption>Open presentations by deadline</caption>
              <thead><tr><th scope="col">Case</th><th scope="col">State</th><th scope="col">Next deadline</th><th scope="col">Banking day</th><th scope="col">To issue-by</th><th scope="col">Waiting for</th></tr></thead>
              <tbody>
                {d.items.map((r) => (
                  <tr key={r.presentation_ref} className={r.overdue ? "overdue" : ""}>
                    <th scope="row"><a href={href.case(r.presentation_ref)}>{r.presentation_ref}</a> {r.supervisor_risk === "high" && <Badge kind="bad">risk high</Badge>}</th>
                    <td data-label="State">{r.state} {r.overlays.hold && <Badge kind="warn">hold</Badge>} {r.overlays.stopped && <Badge kind="warn">stopped</Badge>} {r.overlays.manual_queue && <Badge kind="warn">manual</Badge>}</td>
                    <td data-label="Next deadline"><Time iso={r.deadline} /> {r.deadline_kind && <small>({r.deadline_kind})</small>} {r.overdue && <Badge kind="bad">overdue</Badge>}</td>
                    <td data-label="Banking day">{r.banking_day ?? "?"}</td>
                    <td data-label="To issue-by">{r.banking_days_to_issue_by === null ? "?" : r.banking_days_to_issue_by >= 0 ? `${r.banking_days_to_issue_by} banking day(s)` : `${-r.banking_days_to_issue_by} past`}</td>
                    <td data-label="Waiting for">{r.open_gates.join(", ") || "—"}{r.overlays.manual_queue && <ManualQueueCell item={r} onDone={state.reload} />}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </Loaded>
    </>
  );
}

interface Escalations {
  as_of: string;
  events: { event_id: number; presentation_ref: string; event_type: string; at: string | null; caught_up: boolean | null; state: string }[];
  overdue_unfired: { presentation_ref: string; clock_type: string; due_at: string }[];
}

export function EscalationsPage() {
  const { api } = useApp();
  const state = useLoad(() => api.get<Escalations>("/api/escalations"), []);
  return (
    <>
      <PageTitle title="Escalation inbox"><button type="button" onClick={state.reload}>Refresh</button></PageTitle>
      <Loaded state={state}>
        {(d) => (
          <>
            <section aria-label="Fired escalations">
              <h2>Escalations and breaches that fired</h2>
              {d.events.length === 0 ? <p>None.</p> : (
                <table>
                  <thead><tr><th scope="col">Case</th><th scope="col">Event</th><th scope="col">When</th><th scope="col">State</th></tr></thead>
                  <tbody>{d.events.map((e) => <tr key={e.event_id}><th scope="row"><a href={href.case(e.presentation_ref)}>{e.presentation_ref}</a></th><td data-label="Event">{e.event_type === "breach_fired" ? <Badge kind="bad">breach</Badge> : <Badge kind="warn">escalation</Badge>} {e.caught_up && <Badge>caught up on start</Badge>}</td><td data-label="When"><Time iso={e.at} /></td><td data-label="State">{e.state}</td></tr>)}</tbody>
                </table>
              )}
            </section>
            <section aria-label="Overdue clocks">
              <h2>Clocks past due that have not fired yet</h2>
              {d.overdue_unfired.length === 0 ? <p>None.</p> : <ul>{d.overdue_unfired.map((o, i) => <li key={i}><a href={href.case(o.presentation_ref)}>{o.presentation_ref}</a>: {o.clock_type}, due <Time iso={o.due_at} /></li>)}</ul>}
            </section>
          </>
        )}
      </Loaded>
    </>
  );
}

interface Kpi {
  as_of: string;
  total: number;
  open: number;
  by_state: Record<string, number>;
  open_gates: Record<string, number>;
  past_issue_by: number;
  high_risk: number;
  on_hold_or_stopped: number;
  average_age_days: number | null;
}

export function KpiPage() {
  const { api } = useApp();
  const state = useLoad(() => api.get<Kpi>("/api/kpi"), []);
  return (
    <>
      <PageTitle title="KPI"><button type="button" onClick={state.reload}>Refresh</button></PageTitle>
      <Loaded state={state}>
        {(k) => (
          <>
            <dl className="facts">
              <dt>Presentations</dt><dd>{k.total} ({k.open} open)</dd>
              <dt>Past issue-by</dt><dd>{k.past_issue_by}</dd>
              <dt>Supervisor risk high</dt><dd>{k.high_risk}</dd>
              <dt>On hold, stopped or in the manual queue</dt><dd>{k.on_hold_or_stopped}</dd>
              <dt>Average age of open cases</dt><dd>{k.average_age_days === null ? "—" : `${k.average_age_days} days`}</dd>
              <dt>Open gates</dt><dd>{Object.entries(k.open_gates).map(([g, n]) => `${g}: ${n}`).join(", ") || "none"}</dd>
            </dl>
            <table>
              <caption>By state</caption>
              <thead><tr><th scope="col">State</th><th scope="col">Count</th></tr></thead>
              <tbody>{Object.entries(k.by_state).map(([s, n]) => <tr key={s}><th scope="row">{s}</th><td data-label="Count">{n}</td></tr>)}</tbody>
            </table>
          </>
        )}
      </Loaded>
    </>
  );
}
