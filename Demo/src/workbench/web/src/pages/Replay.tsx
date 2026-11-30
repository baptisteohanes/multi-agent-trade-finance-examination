import { useEffect, useState } from "react";
import { describe } from "../api";
import { verifyChain, type ChainResult } from "../canonical";
import { href } from "../router";
import type { ReplayResponse, TimelineItem } from "../types";
import { Badge, Inert, Loaded, PageTitle, Pre, REOPEN_REASONS, Time, useApp, useLoad } from "../ui";

/** Read-only case replay for the auditor: proposals, citations, decisions and clock events in order, the journal with its chain recomputed in this browser, and the evidence export. */
export function ReplayPage({ presentationRef }: { presentationRef?: string }) {
  const [input, setInput] = useState(presentationRef ?? "");
  return (
    <>
      <PageTitle title="Case replay (read only)" />
      <form onSubmit={(e) => { e.preventDefault(); if (input.trim()) window.location.hash = `#/replay/${input.trim()}`; }} aria-label="Open a case">
        <label>Presentation reference<input value={input} onChange={(e) => setInput(e.target.value)} maxLength={32} pattern="[A-Za-z0-9._-]{1,32}" /></label>
        <button type="submit">Replay</button>{" "}
        <a href="#/replay/SYS-KILLSWITCH">Kill-switch journal (SYS-KILLSWITCH)</a>
      </form>
      {presentationRef && <Replay presentationRef={presentationRef} />}
    </>
  );
}

function Replay({ presentationRef }: { presentationRef: string }) {
  const { api } = useApp();
  const state = useLoad(() => api.get<ReplayResponse>(`/api/replay/${presentationRef}`), [presentationRef]);
  const [chain, setChain] = useState<ChainResult | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const journal = state.data?.journal;
  useEffect(() => {
    setChain(null);
    if (journal) void verifyChain(journal).then(setChain);
  }, [journal]);

  const download = async () => {
    setExportError(null);
    try {
      const blob = await api.blob(`/api/exports/${presentationRef}`);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `evidence-${presentationRef}.json`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setExportError(describe(e));
    }
  };

  return (
    <Loaded state={state}>
      {(d) => (
        <>
          <p>
            {d.case ? <>State <Badge>{String(d.case["state"] ?? "")}</Badge> </> : <>Control journal without a presentation. </>}
            <button type="button" onClick={() => void download()}>Download the evidence export (JSON)</button>{" "}
            <a href={href.case(presentationRef)}>Case view</a>
          </p>
          {exportError && <p role="alert" className="error">{exportError}</p>}
          <section aria-label="Journal verification">
            <h2>Journal verification</h2>
            <p>
              Server: {d.journal_verification.ok ? <Badge kind="ok">chain intact ({d.journal_verification.count} entries)</Badge> : <Badge kind="bad">chain broken at entry {d.journal_verification.broken_seq}: {d.journal_verification.reason}</Badge>}
            </p>
            <p>
              This browser (SHA-256 recomputed from every stored field): {chain === null ? <Badge>checking…</Badge> : chain.ok ? <Badge kind="ok">chain intact ({chain.count} entries)</Badge> : <Badge kind="bad">chain broken at entry {chain.brokenSeq}: {chain.reason}</Badge>}
            </p>
          </section>
          <section aria-label="Timeline">
            <h2>Timeline</h2>
            {d.timeline.length === 0 ? <p>No events recorded.</p> : <ol className="timeline">{d.timeline.map((t, i) => <TimelineRow key={i} t={t} />)}</ol>}
          </section>
          <section aria-label="Gates">
            <h2>Gates</h2>
            {d.gates.length === 0 ? <p>No gate was opened.</p> : (
              <table>
                <thead><tr><th scope="col">Gate</th><th scope="col">Status</th><th scope="col">Opened</th><th scope="col">Deadline</th><th scope="col">Re-open</th></tr></thead>
                <tbody>
                  {d.gates.map((g) => (
                    <tr key={g.gate_id}>
                      <th scope="row">{g.gate} <code>{g.gate_id.slice(0, 8)}</code></th>
                      <td data-label="Status"><Badge kind={g.status === "open" ? "warn" : g.status === "expired" || g.status === "cancelled" ? "bad" : "ok"}>{g.status}</Badge></td>
                      <td data-label="Opened"><Time iso={g.opened_at} /></td>
                      <td data-label="Deadline"><Time iso={g.deadline} /></td>
                      <td data-label="Re-open">
                        {g.reopen && <>Re-opened (no. {g.reopen.reopen_no ?? "?"}) after <code>{(g.reopen.previous_gate_id ?? "").slice(0, 8)}</code>: {REOPEN_REASONS[g.reopen.reason ?? ""] ?? g.reopen.reason ?? "reason not recorded"}. </>}
                        {g.replaced_by && <>Replaced by <code>{g.replaced_by.slice(0, 8)}</code>; a signature on this gate is no longer accepted.</>}
                        {!g.reopen && !g.replaced_by && "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>
          <section aria-label="Journal">
            <h2>Journal</h2>
            <table>
              <thead><tr><th scope="col">#</th><th scope="col">Event</th><th scope="col">Actor</th><th scope="col">At (UTC)</th><th scope="col">Entry hash</th></tr></thead>
              <tbody>{d.journal.map((j) => <tr key={j.seq}><th scope="row">{j.seq}</th><td data-label="Event">{j.event_type}</td><td data-label="Actor"><code>{j.actor}</code></td><td data-label="At (UTC)">{j.at}</td><td data-label="Entry hash"><code>{j.entry_hash.slice(0, 16)}…</code></td></tr>)}</tbody>
            </table>
          </section>
          {d.decision_records.length > 0 && <section aria-label="Decision records"><h2>Sealed decision records</h2><Pre value={d.decision_records} /></section>}
        </>
      )}
    </Loaded>
  );
}

function TimelineRow({ t }: { t: TimelineItem }) {
  const extra: Record<string, unknown> = { ...t };
  for (const k of ["at", "kind", "title"]) delete extra[k];
  return (
    <li>
      <Time iso={t.at} /> <Badge>{t.kind}</Badge> <strong><Inert text={t.title} /></strong>
      {typeof t["caught_up"] === "boolean" && t["caught_up"] && <> <Badge>caught up on start</Badge></>}
      {t["reopen"] ? <> <Badge kind="warn">gate re-opened</Badge></> : null}
      <details><summary>Details</summary><Pre value={extra} /></details>
    </li>
  );
}
