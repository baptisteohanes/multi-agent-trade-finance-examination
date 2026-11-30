import { useState, type FormEvent } from "react";
import { describe } from "../api";
import { href } from "../router";
import type { CaseDetail, CaseSummary, Finding, NeutralCase, Rec } from "../types";
import { Badge, Inert, Loaded, PageTitle, Pre, Time, hasRole, useApp, useLoad } from "../ui";

const REVIEW_STATES = ["RECEIVED", "EXTRACTED"];
const EXAM_STATES = ["UNDER_EXAMINATION", "AWAITING_DECISIONS"];

export function stateKind(state: string): "ok" | "warn" | "bad" | "info" {
  if (["RELEASED", "SEALED"].includes(state)) return "ok";
  if (["REFUSED", "CLOSED_NO_RELEASE"].includes(state)) return "bad";
  if (state === "AWAITING_HSA_RULING") return "warn";
  return "info";
}

export function isNeutral(c: CaseDetail | NeutralCase): c is NeutralCase {
  return !("credit_ref" in c);
}

export function CasesPage() {
  const { api, me } = useApp();
  const rm = me.roles.includes("RelationshipManager");
  const [mine, setMine] = useState(false);
  const state = useLoad(() => api.get<{ presentations: (CaseSummary | NeutralCase)[] }>(`/api/presentations${mine ? "?awaiting=me" : ""}`), [mine]);
  const examiner = hasRole(me, "Examiner");
  return (
    <>
      <PageTitle title="Cases">
        {!rm && (
          <label className="inline">
            <input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} /> Only cases waiting for my signature
          </label>
        )}
        <button type="button" onClick={state.reload}>Refresh</button>
      </PageTitle>
      <Loaded state={state}>
        {(d) =>
          d.presentations.length === 0 ? (
            <p>No presentations.</p>
          ) : rm ? (
            <table>
              <caption>Status of presentations</caption>
              <thead><tr><th scope="col">Reference</th><th scope="col">Status</th></tr></thead>
              <tbody>
                {(d.presentations as NeutralCase[]).map((c) => (
                  <tr key={c.presentation_ref}><th scope="row"><a href={href.case(c.presentation_ref)}>{c.presentation_ref}</a></th><td data-label="Status"><Inert text={c.status} /></td></tr>
                ))}
              </tbody>
            </table>
          ) : (
            <table>
              <caption>Presentations (newest first)</caption>
              <thead>
                <tr><th scope="col">Reference</th><th scope="col">Credit</th><th scope="col">Presented</th><th scope="col">Amount</th><th scope="col">State</th><th scope="col">Waiting for me</th><th scope="col">Actions</th></tr>
              </thead>
              <tbody>
                {(d.presentations as CaseSummary[]).map((c) => (
                  <tr key={c.presentation_ref}>
                    <th scope="row"><a href={href.case(c.presentation_ref)}>{c.presentation_ref}</a></th>
                    <td data-label="Credit"><Inert text={c.credit_ref} /></td>
                    <td data-label="Presented">{c.presentation_date}</td>
                    <td data-label="Amount">{c.amount} {c.currency}</td>
                    <td data-label="State">
                      <Badge kind={stateKind(c.state)}>{c.state}</Badge>
                      {c.overlays?.hold && <Badge kind="warn">hold</Badge>} {c.overlays?.stopped && <Badge kind="warn">stopped</Badge>} {c.overlays?.manual_queue && <Badge kind="warn">manual queue</Badge>}
                    </td>
                    <td data-label="Waiting for me">{c.awaiting_my_signature.map((g) => <a key={g} className="chip" href={href.gate(c.presentation_ref, g)}>{g}</a>)}</td>
                    <td data-label="Actions">
                      {examiner && REVIEW_STATES.includes(c.state) && <a href={href.review(c.presentation_ref)}>Review fields</a>}{" "}
                      {examiner && EXAM_STATES.includes(c.state) && <a href={href.examination(c.presentation_ref)}>Examination</a>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        }
      </Loaded>
    </>
  );
}

export function CasePage({ presentationRef }: { presentationRef: string }) {
  const { api, me } = useApp();
  const state = useLoad(() => api.get<CaseDetail | NeutralCase>(`/api/presentations/${presentationRef}`), [presentationRef]);
  return (
    <>
      <PageTitle title={`Case ${presentationRef}`}>
        <button type="button" onClick={state.reload}>Refresh</button>
      </PageTitle>
      <Loaded state={state}>
        {(c) =>
          isNeutral(c) ? (
            <section aria-label="Status">
              <p>Status: <strong><Inert text={c.status} /></strong></p>
            </section>
          ) : (
            <CaseView c={c} reload={state.reload} canRecord={hasRole(me, "TradeOps.Officer")} />
          )
        }
      </Loaded>
    </>
  );
}

function CaseView({ c, reload, canRecord }: { c: CaseDetail; reload: () => void; canRecord: boolean }) {
  const { me } = useApp();
  const examiner = hasRole(me, "Examiner");
  return (
    <>
      <section aria-label="Summary">
        <dl className="facts">
          <dt>Credit</dt><dd><Inert text={c.credit_ref} /></dd>
          <dt>Presented</dt><dd>{c.presentation_date} ({c.place})</dd>
          <dt>Amount</dt>
          <dd>
            {c.amount} {c.currency}
            {c.usd_equivalent.amount && (
              <> = USD {c.usd_equivalent.amount} <small>({c.usd_equivalent.label}; second approval above USD {c.usd_equivalent.limit_usd}: {c.usd_equivalent.requires_g4 ? "required" : c.usd_equivalent.requires_g4 === false ? "not required" : "unknown"})</small></>
            )}
          </dd>
          <dt>State</dt>
          <dd>
            <Badge kind={stateKind(c.state)}>{c.state}</Badge> since <Time iso={c.state_since} />
            {c.state === "AWAITING_HSA_RULING" && <p className="note">Parked: settlement is blocked, clocks and holds keep running, and the case resumes with the HSA ruling and its reference.</p>}
            {c.overlays?.hold && <Badge kind="warn">hold</Badge>} {c.overlays?.stopped && <Badge kind="warn">agents stopped</Badge>} {c.overlays?.manual_queue && <Badge kind="warn">manual queue</Badge>}
            {c.supervisor_risk === "high" && <Badge kind="bad">supervisor risk high</Badge>}
          </dd>
          {c.banking_day !== undefined && <><dt>Banking day</dt><dd>{c.banking_day ?? "calendar does not cover today"}{c.banking_days_to_issue_by != null && <> ; {c.banking_days_to_issue_by >= 0 ? `${c.banking_days_to_issue_by} banking day(s) to issue-by` : `${-c.banking_days_to_issue_by} banking day(s) past issue-by`}</>}</dd></>}
          <dt>Issue by</dt><dd><Time iso={c.issue_by} /></dd>
        </dl>
      </section>

      {c.open_gates.length > 0 && (
        <section aria-label="Open gates">
          <h2>Open gates</h2>
          <ul>
            {c.open_gates.map((g) => (
              <li key={g.gate_id}>
                {g.can_sign ? <a href={href.gate(c.presentation_ref, g.gate)}>Gate {g.gate}: open it to sign</a> : <span>Gate {g.gate} (needs {g.required_role})</span>}
                {g.blocked_reason && <> <Badge kind="bad">{g.blocked_reason}</Badge></>} due <Time iso={g.deadline} />
              </li>
            ))}
          </ul>
        </section>
      )}

      {c.clocks && c.clocks.length > 0 && (
        <section aria-label="Clocks">
          <h2>Clocks</h2>
          <table>
            <thead><tr><th scope="col">Clock</th><th scope="col">Due</th><th scope="col">Fired</th></tr></thead>
            <tbody>{c.clocks.map((k) => <tr key={k.clock_type}><th scope="row">{k.clock_type}</th><td data-label="Due"><Time iso={k.due_at} /></td><td data-label="Fired"><Time iso={k.fired_at} /> {k.caught_up && <Badge>caught up on start</Badge>}</td></tr>)}</tbody>
          </table>
        </section>
      )}

      {c.documents && (
        <section aria-label="Documents">
          <h2>Documents</h2>
          {c.documents.length === 0 ? <p>No documents uploaded yet.</p> : (
            <table>
              <thead><tr><th scope="col">Type</th><th scope="col">File</th><th scope="col">Malware scan</th><th scope="col">Prompt Shields</th><th scope="col">Layout</th></tr></thead>
              <tbody>
                {c.documents.map((d) => (
                  <tr key={d.document_id}>
                    <th scope="row"><Inert text={d.declared_type} /></th>
                    <td data-label="File">{d.content_type}, {d.size_bytes} bytes, {d.page_count ?? "?"} page(s)</td>
                    <td data-label="Malware scan">{d.quarantined ? <Badge kind="bad">quarantined{d.malware_signature ? `: ${d.malware_signature}` : ""}</Badge> : <Badge kind={d.malware_status === "clean" ? "ok" : "warn"}>{d.malware_status}</Badge>}</td>
                    <td data-label="Prompt Shields"><Badge kind={d.prompt_shield_status === "clean" ? "ok" : "warn"}>{d.prompt_shield_status}</Badge> {d.shield_detail && <Inert text={d.shield_detail} />}</td>
                    <td data-label="Layout">{d.layout_status} {d.layout_error && <Inert text={d.layout_error} />}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {c.review && <p>Field review: {c.review.reviewed} of {c.review.total} fields reviewed. {examiner && <a href={href.review(c.presentation_ref)}>Open the field review</a>}</p>}
          {canRecord && <p><a href={href.intake(c.presentation_ref)}>Upload documents</a></p>}
        </section>
      )}

      {c.findings && (
        <section aria-label="Findings">
          <h2>Examination findings</h2>
          {c.findings.length === 0 ? <p>No findings yet.</p> : <ul>{c.findings.map((f) => <FindingSummary key={f.finding_id} f={f} />)}</ul>}
          {examiner && <p><a href={href.examination(c.presentation_ref)}>Open the examination</a></p>}
        </section>
      )}

      {c.memo !== undefined && <Section title="Sharia memo" value={c.memo} />}
      {c.compliance !== undefined && <Section title="Screening and compliance summary" value={c.compliance} />}
      {c.payment !== undefined && <Section title="Payment instruction" value={c.payment} />}

      {c.signers && (
        <section aria-label="Signed decisions">
          <h2>Signed decisions</h2>
          {c.signers.length === 0 ? <p>None yet.</p> : (
            <table>
              <thead><tr><th scope="col">Gate</th><th scope="col">Decision</th><th scope="col">Signer</th><th scope="col">Role</th><th scope="col">When</th></tr></thead>
              <tbody>{c.signers.map((s, i) => <tr key={i}><th scope="row">{s.gate}</th><td data-label="Decision">{s.decision}</td><td data-label="Signer"><Inert text={s.approver_upn} /></td><td data-label="Role">{s.role}</td><td data-label="When"><Time iso={s.signed_at} /></td></tr>)}</tbody>
            </table>
          )}
        </section>
      )}

      {canRecord && c.state === "REFUSED" && <RefusalForm presentationRef={c.presentation_ref} onDone={reload} />}
    </>
  );
}

function FindingSummary({ f }: { f: Finding }) {
  return (
    <li>
      <strong><Inert text={f.finding_id} /></strong> <Badge kind={(f.severity === "material" || f.severity === "major") ? "bad" : "warn"}>{f.severity ?? "?"}</Badge> <Inert text={f.requirement} />: <Inert text={f.observed} />
      {f.decision ? <> <Badge kind={f.decision.action === "reject" ? "info" : "ok"}>{f.decision.action}</Badge></> : <> <Badge>undecided</Badge></>}
      {f.needs_second_examiner && <> <Badge kind="warn">second Examiner must approve</Badge></>}
    </li>
  );
}

function Section({ title, value }: { title: string; value: Rec | null | undefined }) {
  if (value === undefined) return null;
  return (
    <section aria-label={title}>
      <h2>{title}</h2>
      {value === null ? <p>Not available yet.</p> : <details open><summary>Details</summary><Pre value={value} /></details>}
    </section>
  );
}

function RefusalForm({ presentationRef, onDone }: { presentationRef: string; onDone: () => void }) {
  const { api } = useApp();
  const [cannot, setCannot] = useState(false);
  const [issuedAt, setIssuedAt] = useState("");
  const [bankRef, setBankRef] = useState("");
  const [note, setNote] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const body = cannot ? { cannot_issue: true } : { issued_at: new Date(issuedAt).toISOString(), bank_ref: bankRef };
      await api.post(`/api/presentations/${presentationRef}/refusal-issuance`, body);
      setMessage("Refusal issuance recorded.");
      onDone();
    } catch (err) {
      setError(describe(err));
    }
  };
  const handoff = async () => {
    setError(null);
    try {
      await api.post(`/api/presentations/${presentationRef}/manual-handoff`, note ? { note } : {});
      setMessage("Manual handoff attested (evidence, not an approval).");
    } catch (err) {
      setError(describe(err));
    }
  };
  return (
    <section aria-label="Refusal issuance">
      <h2>Record refusal issuance</h2>
      <form onSubmit={(e) => void submit(e)}>
        <label className="choice"><input type="checkbox" checked={cannot} onChange={(e) => setCannot(e.target.checked)} /> The refusal could not be issued</label>
        {!cannot && (
          <>
            <label>Issued at<input type="datetime-local" value={issuedAt} onChange={(e) => setIssuedAt(e.target.value)} required /></label>
            <label>Bank reference<input value={bankRef} onChange={(e) => setBankRef(e.target.value)} maxLength={64} required /></label>
          </>
        )}
        <button type="submit">Record</button>
      </form>
      <label>Handoff note (optional)<input value={note} onChange={(e) => setNote(e.target.value)} maxLength={400} /></label>
      <button type="button" onClick={() => void handoff()}>Attest manual handoff</button>
      <div aria-live="polite">{message && <p className="ok">{message}</p>}{error && <p className="error" role="alert">{error}</p>}</div>
    </section>
  );
}
