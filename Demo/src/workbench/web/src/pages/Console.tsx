import { useState } from "react";
import type { Rec } from "../types";
import { Inert, Loaded, PageTitle, Pre, useApp, useLoad } from "../ui";

/** Endpoints of the read-only bank-systems consoles (the API refuses a role that is not scoped to the system, and no console has a write method). */
export const CONSOLES: Record<string, { title: string; endpoints: { path: string; label: string; filter?: boolean }[] }> = {
  tf: { title: "Trade finance", endpoints: [{ path: "credits", label: "Credits" }, { path: "approved-cases", label: "Approved cases" }, { path: "refusals", label: "Refusal packages" }, { path: "fee-quotes", label: "Fee quotes" }, { path: "settings", label: "Simulator settings" }] },
  cbs: { title: "Core banking: holds", endpoints: [{ path: "holds", label: "Holds", filter: true }] },
  aml: { title: "Core banking: AML", endpoints: [{ path: "alerts", label: "Alerts", filter: true }, { path: "cases", label: "Cases" }] },
  pay: { title: "Payment hub", endpoints: [{ path: "instructions", label: "Instructions" }, { path: "exceptions", label: "Exceptions" }, { path: "rules", label: "Rules" }] },
  scr: { title: "Screening", endpoints: [{ path: "lists", label: "Lists and versions" }, { path: "runs", label: "Runs", filter: true }, { path: "config", label: "Configuration" }, { path: "reference/country_risk", label: "Country risk" }, { path: "goods", label: "Goods classification (needs a reference)", filter: true }] },
};

function tableRows(data: Rec): Rec[] | null {
  for (const v of Object.values(data)) if (Array.isArray(v) && v.every((x) => x && typeof x === "object")) return v as Rec[];
  return null;
}

export function ConsolePage({ service }: { service: string }) {
  const { api } = useApp();
  const meta = CONSOLES[service];
  const [path, setPath] = useState(meta?.endpoints[0]?.path ?? "");
  const [filter, setFilter] = useState("");
  const endpoint = meta?.endpoints.find((e) => e.path === path);
  const query = endpoint?.filter && filter.trim() ? `?presentation_ref=${encodeURIComponent(filter.trim())}` : "";
  const state = useLoad(() => api.get<Rec>(`/api/console/${service}/${path}${query}`), [service, path, query]);
  if (!meta) return <p>Unknown system.</p>;
  return (
    <>
      <PageTitle title={`Bank systems: ${meta.title}`} />
      <p className="hint">Read-only view of a simulated system of record over synthetic data. Nothing can be changed here.</p>
      <form onSubmit={(e) => e.preventDefault()} aria-label="Console query">
        <label>View<select value={path} onChange={(e) => setPath(e.target.value)}>{meta.endpoints.map((e) => <option key={e.path} value={e.path}>{e.label}</option>)}</select></label>
        {endpoint?.filter && <label>Presentation reference (optional filter)<input value={filter} onChange={(e) => setFilter(e.target.value)} maxLength={32} pattern="[A-Za-z0-9._-]{1,32}" /></label>}
        <button type="button" onClick={state.reload}>Refresh</button>
      </form>
      <Loaded state={state}>
        {(d) => {
          const rows = tableRows(d);
          const cols = rows && rows.length ? Object.keys(rows[0] as Rec).filter((k) => typeof (rows[0] as Rec)[k] !== "object").slice(0, 8) : [];
          return rows && rows.length > 0 && cols.length > 0 ? (
            <table>
              <caption>{endpoint?.label}</caption>
              <thead><tr>{cols.map((c) => <th key={c} scope="col">{c}</th>)}</tr></thead>
              <tbody>{rows.map((r, i) => <tr key={i}>{cols.map((c) => <td key={c} data-label={c}><Inert text={r[c]} /></td>)}</tr>)}</tbody>
            </table>
          ) : <Pre value={d} />;
        }}
      </Loaded>
    </>
  );
}
