import { useState } from "react";
import { describe } from "../api";
import { href } from "../router";
import type { Rec } from "../types";
import { Badge, Inert, Loaded, PageTitle, Pre, useApp, useLoad } from "../ui";

function rows(value: Rec | null, key: string): Rec[] {
  const v = value?.[key];
  return Array.isArray(v) ? (v as Rec[]) : [];
}

/** Payments operations: the exception list, the approved case and manual release (subject to the same hub checks as any payment). */
export function PaymentsPage() {
  const { api } = useApp();
  const [status, setStatus] = useState("open");
  const exceptions = useLoad(() => api.get<Rec>(`/api/payments/exceptions?status=${status}`), [status]);
  const approved = useLoad(() => api.get<Rec>("/api/payments/approved-cases"), []);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const release = async (id: string) => {
    setMessage(null);
    setError(null);
    try {
      const result = await api.post<Rec>(`/api/payments/${encodeURIComponent(id)}/manual-release`, {});
      const event = result?.["workflow_event"] as Rec | undefined;
      if (event && event["status"] === "not_raised") {
        setError(`Instruction ${id} was released at the payment hub, but the case was not told (${String(event["code"] ?? "no answer")}). Open the "released" list and choose "Notify case" to try again.`);
      } else if (event && event["status"] === "raised") {
        setMessage(`Instruction ${id} was released manually (the payment hub applied its checks) and the case was told: the workflow re-reads the hub and completes the case.`);
      } else {
        setMessage(`Instruction ${id} was released manually (the payment hub applied its checks).`);
      }
      exceptions.reload();
    } catch (e) {
      setError(describe(e));
    }
  };
  return (
    <>
      <PageTitle title="Payments operations">
        <label className="inline">Exceptions <select value={status} onChange={(e) => setStatus(e.target.value)}><option>open</option><option>released</option><option>closed</option></select></label>
        <button type="button" onClick={() => { exceptions.reload(); approved.reload(); }}>Refresh</button>
      </PageTitle>
      <div aria-live="polite">{message && <p className="ok">{message}</p>}{error && <p role="alert" className="error">{error}</p>}</div>
      <section aria-label="Exceptions">
        <h2>Exception list</h2>
        <Loaded state={exceptions}>
          {(d) => rows(d, "exceptions").length === 0 ? <p>No {status} exceptions.</p> : (
            <table>
              <thead><tr><th scope="col">Instruction</th><th scope="col">Presentation</th><th scope="col">Reason</th><th scope="col">Status</th><th scope="col">Action</th></tr></thead>
              <tbody>
                {rows(d, "exceptions").map((x, i) => {
                  const id = String(x["instruction_id"] ?? x["id"] ?? "");
                  return (
                    <tr key={i}>
                      <th scope="row"><Inert text={id} /></th>
                      <td data-label="Presentation">{typeof x["presentation_ref"] === "string" ? <a href={href.case(x["presentation_ref"])}>{x["presentation_ref"]}</a> : "—"}</td>
                      <td data-label="Reason"><Inert text={x["reason_code"] ?? x["reason"]} /></td>
                      <td data-label="Status"><Badge>{String(x["status"] ?? "")}</Badge></td>
                      <td data-label="Action">
                        {x["status"] === "open" && id && <button type="button" onClick={() => void release(id)}>Manual release</button>}
                        {x["status"] === "released" && id && <button type="button" onClick={() => void release(id)}>Notify case</button>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </Loaded>
      </section>
      <section aria-label="Approved cases">
        <h2>Approved cases</h2>
        <Loaded state={approved}>{(d) => rows(d, "approved_cases").length === 0 ? <p>No approved case.</p> : <Pre value={rows(d, "approved_cases")} />}</Loaded>
      </section>
    </>
  );
}
