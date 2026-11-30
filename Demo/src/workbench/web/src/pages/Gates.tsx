import { href } from "../router";
import type { CaseDetail, CaseSummary, NeutralCase, OpenGate, Rec } from "../types";
import { Badge, Inert, Loaded, PageTitle, Pre, ReopenSummary, SignPanel, Time, useApp, useLoad } from "../ui";

const OWNERS: Record<string, { title: string; gates: string[]; text: string }> = {
  sharia: { title: "Sharia board", gates: ["G2", "HSA"], text: "Memos waiting for your decision (G2) and parked cases waiting for the HSA ruling." },
  compliance: { title: "Compliance", gates: ["G3"], text: "Holds waiting for a release decision (G3). Release is the only decision this gate offers; no decision keeps the hold." },
  approver: { title: "Second approval", gates: ["G4"], text: "Payments above the limit waiting for a second approval (G4). You cannot sign if you signed an earlier gate of the same presentation." },
};

export function GateInbox({ owner }: { owner: "sharia" | "compliance" | "approver" }) {
  const { api, me } = useApp();
  const meta = OWNERS[owner] as (typeof OWNERS)[string];
  const state = useLoad(() => api.get<{ presentations: CaseSummary[] }>("/api/presentations?awaiting=me"), [owner]);
  return (
    <>
      <PageTitle title={meta.title}>
        <button type="button" onClick={state.reload}>Refresh</button>
        {owner === "compliance" && <a href="#/admin/lists">Screening lists</a>}
      </PageTitle>
      <p>{meta.text}</p>
      <Loaded state={state}>
        {(d) => {
          const rows = d.presentations.filter((p) => p.awaiting_my_signature.some((g) => meta.gates.includes(g)));
          return rows.length === 0 ? (
            <p>Nothing is waiting for you{me.upn ? `, ${me.upn}` : ""}.</p>
          ) : (
            <table>
              <caption>Waiting for your signature</caption>
              <thead><tr><th scope="col">Case</th><th scope="col">Amount</th><th scope="col">Gate</th><th scope="col">State</th></tr></thead>
              <tbody>
                {rows.map((p) => (
                  <tr key={p.presentation_ref}>
                    <th scope="row"><a href={href.case(p.presentation_ref)}>{p.presentation_ref}</a></th>
                    <td data-label="Amount">{p.amount} {p.currency}</td>
                    <td data-label="Gate">{p.awaiting_my_signature.filter((g) => meta.gates.includes(g)).map((g) => <a key={g} className="chip" href={href.gate(p.presentation_ref, g)}>Open {g}</a>)}</td>
                    <td data-label="State"><Badge>{p.state}</Badge></td>
                  </tr>
                ))}
              </tbody>
            </table>
          );
        }}
      </Loaded>
    </>
  );
}

export function GatePage({ presentationRef, gate }: { presentationRef: string; gate: string }) {
  const { api } = useApp();
  const state = useLoad(() => api.get<CaseDetail | NeutralCase>(`/api/presentations/${presentationRef}`), [presentationRef, gate]);
  return (
    <>
      <PageTitle title={`${gate === "HSA" ? "HSA ruling" : `Gate ${gate}`}: ${presentationRef}`}>
        <a href={href.case(presentationRef)}>Case</a> <button type="button" onClick={state.reload}>Refresh</button>
      </PageTitle>
      <Loaded state={state}>{(c) => ("credit_ref" in c ? <GateView c={c} gate={gate} reload={state.reload} /> : <p>Not available.</p>)}</Loaded>
    </>
  );
}

export function GateView({ c, gate, reload }: { c: CaseDetail; gate: string; reload: () => void }) {
  const open = c.open_gates.find((g) => g.gate === gate);
  return (
    <>
      <Summary c={c} />
      {gate === "G2" && <><MemoEvidence memo={c.memo ?? null} /><G2Note /></>}
      {gate === "HSA" && <><Parked c={c} /><MemoEvidence memo={c.memo ?? null} /></>}
      {gate === "G3" && <HoldEvidence c={c} />}
      {gate === "G4" && <ApprovalEvidence c={c} gate={open ?? null} />}
      {open ? (
        <SignPanel
          presentationRef={c.presentation_ref}
          gate={open}
          needsReference={gate === "HSA"}
          options={
            gate === "G2" ? [{ value: "approve", label: "Approve the structure" }, { value: "refer_to_HSA", label: "Refer to the Higher Sharia Authority (the case is parked and resumable)" }]
            : gate === "HSA" ? [{ value: "endorsed", label: "Endorsed: the case resumes toward release" }, { value: "rejected", label: "Rejected: the Murabaha leg is closed, no payment" }]
            : gate === "G3" ? [{ value: "release", label: "Release the hold (the only decision of this gate)" }]
            : [{ value: "approve", label: "Approve the payment" }]
          }
          onSigned={reload}
        />
      ) : <p role="status">Gate {gate} is not open for this presentation.</p>}
    </>
  );
}

function Summary({ c }: { c: CaseDetail }) {
  return (
    <section aria-label="Case">
      <dl className="facts">
        <dt>Credit</dt><dd><Inert text={c.credit_ref} /></dd>
        <dt>State</dt><dd><Badge>{c.state}</Badge></dd>
        <dt>Amount</dt><dd>{c.amount} {c.currency}{c.usd_equivalent.amount && <> = USD {c.usd_equivalent.amount} <small>({c.usd_equivalent.label})</small></>}</dd>
        <dt>Issue by</dt><dd><Time iso={c.issue_by} /></dd>
      </dl>
    </section>
  );
}

function G2Note() {
  return <p className="hint">Approve continues toward the release gates. Referral parks the case in “awaiting HSA ruling”: settlement is blocked, clocks and holds keep running, and the case resumes with the ruling and its reference.</p>;
}

function Parked({ c }: { c: CaseDetail }) {
  return c.state === "AWAITING_HSA_RULING"
    ? <p className="warn-box" role="note">Parked: the board referred this case to the Higher Sharia Authority. Record the ruling with its reference below. Endorsed resumes the case; rejected closes the Murabaha leg with no payment.</p>
    : <p className="hint">This case is not parked for an HSA ruling.</p>;
}

function sectionsOf(memo: Rec | null): { heading: string; body: string }[] {
  const inner = memo?.["memo"];
  const sections = inner && typeof inner === "object" ? (inner as Rec)["sections"] : null;
  return Array.isArray(sections) ? sections.map((s) => ({ heading: String((s as Rec)["heading"] ?? ""), body: String((s as Rec)["body_markdown"] ?? "") })) : [];
}

function list(value: unknown): Rec[] {
  return Array.isArray(value) ? (value as Rec[]) : [];
}

export function MemoEvidence({ memo }: { memo: Rec | null }) {
  if (!memo) return <section aria-label="Board memo"><h2>Board memo</h2><p>The Sharia agent has not produced a memo yet.</p></section>;
  const seq = (memo["sequence_check"] ?? {}) as Rec;
  return (
    <section aria-label="Board memo">
      <h2>Board memo</h2>
      <p>Murabaha sequence check: <Badge kind={seq["result"] === "passed" ? "ok" : "bad"}>{String(seq["result"] ?? "unknown")}</Badge> {list(seq["failed_or_incomplete_rules"]).length > 0 && <>rules: <Inert text={seq["failed_or_incomplete_rules"]} /></>}</p>
      {sectionsOf(memo).map((s, i) => <div key={i}><h3><Inert text={s.heading} /></h3><p className="memo"><Inert text={s.body} /></p></div>)}
      {list(memo["deviations"]).length > 0 && <><h3>Deviations</h3><ul>{list(memo["deviations"]).map((d, i) => <li key={i}><Inert text={d["description"]} /> {d["referral"] ? <Badge kind="warn">referral</Badge> : null}</li>)}</ul></>}
      {list(memo["structure_observations"]).length > 0 && <><h3>Structure observations</h3><ul>{list(memo["structure_observations"]).map((o, i) => <li key={i}><strong><Inert text={o["topic"]} /></strong> (<Inert text={o["concern_level"]} />): <Inert text={o["observation"]} /></li>)}</ul></>}
      {Array.isArray(memo["questions_for_board"]) && (memo["questions_for_board"] as unknown[]).length > 0 && <><h3>Questions for the board</h3><ul>{(memo["questions_for_board"] as unknown[]).map((q, i) => <li key={i}><Inert text={q} /></li>)}</ul></>}
    </section>
  );
}

function HoldEvidence({ c }: { c: CaseDetail }) {
  const { api } = useApp();
  const holds = useLoad(() => api.get<Rec>(`/api/console/cbs/holds?presentation_ref=${c.presentation_ref}`), [c.presentation_ref]);
  const alerts = useLoad(() => api.get<Rec>(`/api/console/aml/alerts?presentation_ref=${c.presentation_ref}`), [c.presentation_ref]);
  return (
    <>
      <section aria-label="Hold and clocks">
        <h2>Hold and clocks</h2>
        <p>The freeze clock (24 hours) and the EOCN clock (5 working days) start at the potential match and are never paused. The times below are real dates.</p>
        <Loaded state={holds}>{(d) => <Pre value={d} />}</Loaded>
        {c.clocks && <ul>{c.clocks.map((k) => <li key={k.clock_type}>{k.clock_type}: due <Time iso={k.due_at} /> {k.fired_at ? <>fired <Time iso={k.fired_at} /></> : <Badge kind="warn">not fired</Badge>}</li>)}</ul>}
      </section>
      <section aria-label="AML alerts"><h2>AML alerts</h2><Loaded state={alerts}>{(d) => <Pre value={d} />}</Loaded></section>
      <section aria-label="Screening result"><h2>Screening result and explanation</h2>{c.compliance ? <Pre value={c.compliance} /> : <p>No screening proposal yet.</p>}</section>
    </>
  );
}

function ApprovalEvidence({ c, gate }: { c: CaseDetail; gate: OpenGate | null }) {
  const usd = c.usd_equivalent;
  return (
    <>
      {gate && <ReopenSummary gate={gate} />}
      <section aria-label="Amount">
        <h2>Amount and limit</h2>
        <p><strong>{c.amount} {c.currency}</strong>{usd.amount && <> = <strong>USD {usd.amount}</strong></>} <small>({usd.label})</small></p>
        <p>The second approval applies above USD {usd.limit_usd}: {usd.requires_g4 ? <Badge kind="warn">required for this amount</Badge> : usd.requires_g4 === false ? <Badge>not required for this amount</Badge> : "currency not in the FX table"}.</p>
      </section>
      <section aria-label="Earlier signers">
        <h2>Earlier signers of this presentation</h2>
        {!c.signers || c.signers.length === 0 ? <p>None.</p> : (
          <table>
            <thead><tr><th scope="col">Gate</th><th scope="col">Decision</th><th scope="col">Signer</th><th scope="col">When</th></tr></thead>
            <tbody>{c.signers.map((s, i) => <tr key={i}><th scope="row">{s.gate}</th><td data-label="Decision">{s.decision}</td><td data-label="Signer"><Inert text={s.approver_upn} /></td><td data-label="When"><Time iso={s.signed_at} /></td></tr>)}</tbody>
          </table>
        )}
        <p className="hint">You cannot sign this gate if you appear above.</p>
      </section>
      <section aria-label="Payment instruction"><h2>Payment instruction proposed by the release agent</h2>{c.payment ? <Pre value={c.payment} /> : <p>No instruction yet.</p>}</section>
    </>
  );
}
