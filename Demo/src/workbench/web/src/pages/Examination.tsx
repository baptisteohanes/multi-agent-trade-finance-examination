import { useState } from "react";
import { describe } from "../api";
import { href } from "../router";
import type { CaseDetail, Finding, NeutralCase, Rec } from "../types";
import { Badge, Inert, Loaded, PageTitle, SignPanel, useApp, useLoad } from "../ui";

export const EDIT_REASONS = ["WORDING", "CLAUSE_CORRECTED", "AMOUNT_CORRECTED", "EVIDENCE_ADDED", "OTHER"] as const;
export const REJECT_REASONS = ["NOT_A_DISCREPANCY", "WRONG_CLAUSE", "INSUFFICIENT_EVIDENCE", "DUPLICATE", "OTHER"] as const;

/** A discrepancy the examiners approved (accepted or edited) leads to refusal; none leads to a compliant sign-off (interfaces section 7.1). */
export function suggestedG1Decision(findings: readonly Finding[]): "approve" | "refuse" {
  return findings.some((f) => f.decision && (f.decision.action === "accept" || f.decision.action === "edit")) ? "refuse" : "approve";
}

function citation(c: Rec | null): string | null {
  if (!c) return null;
  const parts = [c["source"], c["clause"]].filter((v): v is string => typeof v === "string" && v !== "");
  return parts.length ? parts.join(" ") : null;
}

export function ExaminationPage({ presentationRef }: { presentationRef: string }) {
  const { api } = useApp();
  const state = useLoad(() => api.get<CaseDetail | NeutralCase>(`/api/presentations/${presentationRef}`), [presentationRef]);
  return (
    <>
      <PageTitle title={`Examination: ${presentationRef}`}>
        <a href={href.case(presentationRef)}>Case</a> <a href={href.review(presentationRef)}>Field review</a> <button type="button" onClick={state.reload}>Refresh</button>
      </PageTitle>
      <Loaded state={state}>{(c) => ("credit_ref" in c ? <ExaminationView c={c} reload={state.reload} /> : <p>Not available.</p>)}</Loaded>
    </>
  );
}

export function ExaminationView({ c, reload }: { c: CaseDetail; reload: () => void }) {
  const findings = c.findings ?? [];
  const undecided = findings.filter((f) => !f.decision).length;
  const g1 = c.open_gates.find((g) => g.gate === "G1");
  return (
    <>
      <section aria-label="Findings">
        <h2>Findings proposed by the examination agent</h2>
        <p className="hint">The agent proposes; you decide. An edited finding must be approved by another Examiner (the examination team lead holds the Examiner role).</p>
        {findings.length === 0 ? <p>No findings yet. The examination agent has not produced a proposal for this presentation.</p> : findings.map((f) => <FindingCard key={f.finding_id} f={f} presentationRef={c.presentation_ref} onChange={reload} />)}
      </section>
      <section aria-label="Disposition">
        <h2>Disposition</h2>
        <ul>
          <li>Accepted: {findings.filter((f) => f.decision?.action === "accept").length}</li>
          <li>Edited: {findings.filter((f) => f.decision?.action === "edit").length}</li>
          <li>Rejected as not discrepant: {findings.filter((f) => f.decision?.action === "reject").length}</li>
          <li>Undecided: {undecided}</li>
        </ul>
        {g1 ? (
          <>
            {undecided > 0 && <p className="warn-box" role="note">Decide every finding before signing.</p>}
            <SignPanel
              presentationRef={c.presentation_ref}
              gate={undecided > 0 ? { ...g1, can_sign: false, blocked_reason: g1.blocked_reason } : g1}
              suggested={suggestedG1Decision(findings)}
              options={[{ value: "approve", label: "Compliant sign-off: no discrepancy approved" }, { value: "refuse", label: "Refusal: the approved discrepancies are notified" }]}
              onSigned={reload}
            />
          </>
        ) : <p>Gate G1 is not open for this presentation.</p>}
      </section>
    </>
  );
}

function FindingCard({ f, presentationRef, onChange }: { f: Finding; presentationRef: string; onChange: () => void }) {
  const { api } = useApp();
  const [mode, setMode] = useState<"none" | "edit" | "reject">("none");
  const [reason, setReason] = useState("");
  const [text, setText] = useState(f.decision?.edited_text ?? f.notice_text ?? "");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const send = async (body: Record<string, string>) => {
    setBusy(true);
    setError(null);
    try {
      await api.put(`/api/presentations/${presentationRef}/findings/${f.finding_id}`, body);
      setMode("none");
      onChange();
    } catch (e) {
      setError(describe(e));
    } finally {
      setBusy(false);
    }
  };
  const cites = [citation(f.ucp_citation), citation(f.isbp_citation), ...f.other_citations.map(citation)].filter((c): c is string => !!c);
  return (
    <article className="finding" aria-label={`Finding ${f.finding_id}`}>
      <h3><Inert text={f.finding_id} /> <Badge kind={(f.severity === "material" || f.severity === "major") ? "bad" : "warn"}>{f.severity ?? "?"}</Badge> <small><Inert text={f.category} /></small></h3>
      <dl className="facts">
        <dt>Requirement</dt><dd><Inert text={f.requirement} /></dd>
        <dt>Observed</dt><dd><Inert text={f.observed} /></dd>
        <dt>Reasoning</dt><dd><Inert text={f.reasoning} /></dd>
        {cites.length > 0 && <><dt>Citations</dt><dd>{cites.join("; ")}</dd></>}
        <dt>Agent confidence</dt><dd>{f.confidence === null ? "not reported" : `${Math.round(f.confidence * 100)}%`}</dd>
        {f.examiner_hint && <><dt>Hint</dt><dd><Inert text={f.examiner_hint} /></dd></>}
        {f.notice_text && <><dt>Draft notice wording</dt><dd><Inert text={f.notice_text} /></dd></>}
      </dl>
      <p>
        Decision: {f.decision ? <><Badge kind="ok">{f.decision.action}</Badge>{f.decision.reason_code && <> ({f.decision.reason_code})</>} by <Inert text={f.decision.editor_upn} />{f.decision.edited_text && <> — <Inert text={f.decision.edited_text} /></>}</> : <Badge>undecided</Badge>}
        {f.needs_second_examiner && <> <Badge kind="warn">another Examiner must approve this edit (RJ-12){f.edited_by_me ? "; that is not you" : ""}</Badge></>}
      </p>
      {mode === "none" ? (
        <div role="group" aria-label={`Decide finding ${f.finding_id}`}>
          <button type="button" disabled={busy || f.edited_by_me} title={f.edited_by_me ? "You edited this finding, so you cannot accept it (SELF_APPROVAL, FR-APR-07): another Examiner accepts it, or you can edit it again or reject it." : undefined}
            onClick={() => void send({ action: "accept" })}>Accept</button>{" "}
          <button type="button" disabled={busy} onClick={() => { setReason(EDIT_REASONS[0]); setMode("edit"); }}>Edit</button>{" "}
          <button type="button" disabled={busy} onClick={() => { setReason(REJECT_REASONS[0]); setMode("reject"); }}>Reject (not a discrepancy)</button>
        </div>
      ) : (
        <form onSubmit={(e) => { e.preventDefault(); void send(mode === "edit" ? { action: "edit", reason_code: reason, edited_text: text } : { action: "reject", reason_code: reason }); }}>
          <label>
            Reason code
            <select value={reason} onChange={(e) => setReason(e.target.value)}>{(mode === "edit" ? EDIT_REASONS : REJECT_REASONS).map((r) => <option key={r}>{r}</option>)}</select>
          </label>
          {mode === "edit" && <label>Edited finding text<textarea value={text} onChange={(e) => setText(e.target.value)} maxLength={4000} rows={4} dir="auto" required /></label>}
          <button type="submit" disabled={busy || (mode === "edit" && text.trim() === "")}>{mode === "edit" ? "Save the edit" : "Reject the finding"}</button>{" "}
          <button type="button" onClick={() => setMode("none")}>Cancel</button>
        </form>
      )}
      <div aria-live="polite">{error && <p role="alert" className="error">{error}</p>}</div>
    </article>
  );
}
