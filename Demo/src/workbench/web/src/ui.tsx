import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { StepUpError, type AuthClient } from "./auth";
import { Api, ApiError, describe } from "./api";
import type { GateReopen, Me, OpenGate } from "./types";

export interface AppState {
  api: Api;
  auth: AuthClient;
  me: Me;
}

export const AppContext = createContext<AppState | null>(null);

export function useApp(): AppState {
  const value = useContext(AppContext);
  if (!value) throw new Error("AppContext is missing");
  return value;
}

export function hasRole(me: Me, ...roles: string[]): boolean {
  return roles.some((r) => me.roles.includes(r));
}

/**
 * Text from a document, an agent or a person is always rendered through this component: React puts it in the page as a text node, so markup in it is shown, never interpreted
 *. `dir="auto"` keeps Arabic readable. The app has no raw-HTML rendering anywhere.
 */
export function Inert({ text }: { text: unknown }) {
  const value = text === null || text === undefined ? "" : typeof text === "string" ? text : typeof text === "number" || typeof text === "boolean" ? String(text) : JSON.stringify(text);
  return (
    <span className="inert" dir="auto">
      {value}
    </span>
  );
}

export function Pre({ value }: { value: unknown }) {
  return <pre className="inert json">{JSON.stringify(value, null, 2)}</pre>;
}

export function useLoad<T>(load: () => Promise<T>, deps: readonly unknown[]): { data: T | null; error: string | null; loading: boolean; reload: () => void } {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  const latest = useRef(load);
  latest.current = load;
  useEffect(() => {
    let live = true;
    setLoading(true);
    setError(null);
    latest.current().then(
      (value) => {
        if (live) {
          setData(value);
          setLoading(false);
        }
      },
      (e: unknown) => {
        if (live) {
          setError(describe(e));
          setLoading(false);
        }
      },
    );
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  const reload = useCallback(() => setTick((n) => n + 1), []);
  return { data, error, loading, reload };
}

export function Loaded<T>({ state, children }: { state: { data: T | null; error: string | null; loading: boolean }; children: (data: T) => ReactNode }) {
  if (state.error) return <p role="alert" className="error">{state.error}</p>;
  if (state.loading && !state.data) return <p role="status">Loading…</p>;
  return state.data ? <>{children(state.data)}</> : null;
}

export function fmt(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function Time({ iso }: { iso: string | null | undefined }) {
  return iso ? <time dateTime={iso} title={iso}>{fmt(iso)}</time> : <span>—</span>;
}

export function Badge({ kind, children }: { kind?: "ok" | "warn" | "bad" | "info"; children: ReactNode }) {
  return <span className={`badge ${kind ?? "info"}`}>{children}</span>;
}

export const REOPEN_REASONS: Record<string, string> = {
  fee_quote_expired: "the fee quote ran out before the second approval was signed",
  manual_resume: "a person asked for it from the manual queue",
};

/** The re-opened gate: which re-open this is, why, the new deadline and what became of the gate it replaced (a signature on that one is never accepted). Codes only; no free text. */
export function ReopenSummary({ gate }: { gate: { gate_id: string; deadline: string | null; reopen?: GateReopen | null } }) {
  const r = gate.reopen;
  if (!r) return null;
  return (
    <section className="warn-box" role="note" aria-label="Re-opened gate">
      <h3>This gate was re-opened{r.reopen_no ? ` (re-open ${r.reopen_no})` : ""}</h3>
      <p>Reason: {REOPEN_REASONS[r.reason ?? ""] ?? r.reason ?? "not recorded"}. The gate has a new fee quote and a new deadline: <Time iso={gate.deadline} />.</p>
      <dl className="facts">
        <dt>New gate</dt><dd><code>{gate.gate_id}</code></dd>
        <dt>Re-opened</dt><dd><Time iso={r.reopened_at} /></dd>
        <dt>Previous gate</dt><dd>{r.previous_gate_id ? <><code>{r.previous_gate_id}</code> <Badge kind="bad">{r.previous_status ?? "replaced"}</Badge> {r.previous_closed_at && <>closed <Time iso={r.previous_closed_at} /></>}</> : "not recorded"}</dd>
      </dl>
      <p className="hint">A decision signed on the previous gate is no longer accepted. Read the evidence again and sign this gate.</p>
    </section>
  );
}

export function PageTitle({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <header className="page-title">
      <h1 tabIndex={-1}>{title}</h1>
      {children}
    </header>
  );
}

export interface DecisionOption {
  value: string;
  label: string;
}

/**
 * Signing control of every gate view (interfaces section 4.4): the person reads the evidence, picks the decision, confirms, and is then sent through an interactive Entra sign-in
 * (`prompt=login`, positive `max_age`; never `max_age=0`, which loops). The fresh token of that sign-in is sent for this one action; the decision goes to the API, which hands it to the approval service with the same token.
 * The control is disabled with the reason when the server-side checks already show that this person cannot sign (they still run again on the server).
 */
export function SignPanel(props: {
  presentationRef: string;
  gate: OpenGate;
  options: DecisionOption[];
  needsReference?: boolean;
  suggested?: string;
  onSigned: () => void;
}) {
  const { api, auth } = useApp();
  const [decision, setDecision] = useState(props.suggested ?? props.options[0]?.value ?? "");
  const [reference, setReference] = useState("");
  const [read, setRead] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ kind: "ok" | "bad"; text: string } | null>(null);
  const [pendingToken, setPendingToken] = useState<string | null>(null);
  const { gate } = props;

  const sign = async () => {
    setBusy(true);
    setMessage(null);
    try {
      const stepUpToken = await auth.stepUp();
      const body: Record<string, unknown> = { gate_id: gate.gate_id, decision };
      if (props.needsReference) body["hsa_reference"] = reference.trim();
      if (pendingToken) body["token_id"] = pendingToken;
      const path = `/api/presentations/${props.presentationRef}/gates/${gate.gate}/sign`;
      const result = await api.post<{ token_id: string }>(path, body, stepUpToken);
      setPendingToken(null);
      setMessage({ kind: "ok", text: `Signed and sent to the workflow (decision record ${result.token_id}).` });
      props.onSigned();
    } catch (e) {
      if (e instanceof ApiError && e.code === "EVENT_NOT_RAISED" && typeof e.extra["token_id"] === "string") setPendingToken(e.extra["token_id"]);
      setMessage({ kind: "bad", text: e instanceof StepUpError ? stepUpMessage(e.code) : describe(e) });
    } finally {
      setBusy(false);
    }
  };

  const blocked = !gate.can_sign;
  const disabled = busy || blocked || !read || !decision || (props.needsReference === true && reference.trim() === "");
  return (
    <section className="sign-panel" aria-labelledby={`sign-${gate.gate}`}>
      <h3 id={`sign-${gate.gate}`}>Sign {gate.gate === "HSA" ? "the HSA ruling" : `gate ${gate.gate}`}</h3>
      {blocked && <p role="alert" className="error">{gate.blocked_reason ? describe(new ApiError(403, gate.blocked_reason)) : "Your role does not sign this gate."}</p>}
      <fieldset disabled={blocked}>
        <legend>Decision</legend>
        {props.options.map((o) => (
          <label key={o.value} className="choice">
            <input type="radio" name={`decision-${gate.gate}`} value={o.value} checked={decision === o.value} onChange={() => setDecision(o.value)} /> {o.label}
          </label>
        ))}
        {props.needsReference && (
          <label>
            HSA reference (mandatory)
            <input value={reference} onChange={(e) => setReference(e.target.value)} maxLength={64} required />
          </label>
        )}
        <label className="choice">
          <input type="checkbox" checked={read} onChange={(e) => setRead(e.target.checked)} /> I have read the evidence above.
        </label>
      </fieldset>
      <p className="hint">Signing opens a Microsoft sign-in window and asks you to sign in again. Allow pop-ups for this site. Evidence hash <code>{gate.evidence_hash.slice(0, 16)}…</code></p>
      <button type="button" onClick={() => void sign()} disabled={disabled}>
        {pendingToken ? "Send the signed decision again" : busy ? "Signing…" : "Re-authenticate and sign"}
      </button>
      <div aria-live="polite">{message && <p className={message.kind === "ok" ? "ok" : "error"}>{message.text}</p>}</div>
    </section>
  );
}

export function stepUpMessage(code: StepUpError["code"]): string {
  switch (code) {
    case "POPUP_BLOCKED":
      return "The sign-in window was blocked. Allow pop-ups for this site and try again.";
    case "CANCELLED":
      return "The sign-in was cancelled. Nothing was signed.";
    case "STALE":
      return "The new sign-in did not carry a fresh authentication time. Nothing was signed.";
    default:
      return "The sign-in did not complete. Nothing was signed.";
  }
}
