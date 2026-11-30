import { useState, type FormEvent } from "react";
import { describe } from "../api";
import { href } from "../router";
import type { CaseDetail } from "../types";
import { Badge, Inert, Loaded, PageTitle, useApp, useLoad } from "../ui";

export const MAX_UPLOAD_BYTES = 20 * 1024 * 1024; // the document service enforces the same cap again, before the malware scan
export const ALLOWED_TYPES: Record<string, string> = { pdf: "application/pdf", png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", tif: "image/tiff", tiff: "image/tiff" };
export const DOCUMENT_TYPES = [
  "commercial_invoice", "bill_of_lading", "sea_waybill", "multimodal_transport_document", "air_waybill", "packing_list", "weight_list", "certificate_of_origin", "insurance_document",
  "inspection_certificate", "beneficiary_certificate", "draft",
] as const;

/** Client-side check of a file before upload (PDF, PNG, JPEG, TIFF and the size cap). Returns the content type to send, or a reason code. */
export function checkFile(file: { name: string; type: string; size: number }): { contentType: string } | { error: "UNSUPPORTED_TYPE" | "TOO_LARGE" | "EMPTY_FILE" } {
  const ext = file.name.toLowerCase().split(".").pop() ?? "";
  const byExt = ALLOWED_TYPES[ext];
  const declared = file.type === "image/jpg" ? "image/jpeg" : file.type;
  const contentType = declared && Object.values(ALLOWED_TYPES).includes(declared) ? declared : byExt;
  if (!contentType || (declared && !Object.values(ALLOWED_TYPES).includes(declared))) return { error: "UNSUPPORTED_TYPE" };
  if (file.size === 0) return { error: "EMPTY_FILE" };
  if (file.size > MAX_UPLOAD_BYTES) return { error: "TOO_LARGE" };
  return { contentType };
}

export const SCENARIO_ID_PATTERN = /^[A-Z]{2,3}-\d{1,2}[a-z]?$/; // the catalogue id of the seed (HP-1, RL-1b, SH-2); the same pattern the API enforces on `scenario_id`

/** Optional prepared-scenario id: empty is allowed (a hand-keyed presentation), anything else must be a catalogue id. Returns the trimmed id, `null` for none, or a reason code. */
export function checkScenarioId(raw: string): { scenarioId: string | null } | { error: "BAD_SCENARIO_ID" } {
  const id = raw.trim();
  if (id === "") return { scenarioId: null };
  return SCENARIO_ID_PATTERN.test(id) && id.length <= 32 ? { scenarioId: id } : { error: "BAD_SCENARIO_ID" };
}

export function IntakePage({ presentationRef }: { presentationRef?: string }) {
  return (
    <>
      <PageTitle title="Register a presentation and upload documents" />
      {!presentationRef && <RegisterForm />}
      {presentationRef ? <UploadForm presentationRef={presentationRef} /> : <p className="hint">After registering, you can upload the documents of the presentation.</p>}
    </>
  );
}

function RegisterForm() {
  const { api } = useApp();
  const [creditRef, setCreditRef] = useState("");
  const [date, setDate] = useState("");
  const [amount, setAmount] = useState("");
  const [currency, setCurrency] = useState("USD");
  const [place, setPlace] = useState("");
  const [scenarioId, setScenarioId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    const scenario = checkScenarioId(scenarioId);
    if ("error" in scenario) {
      setError("The prepared scenario must be a catalogue id such as HP-1 or RL-1b (capital letters, a dash, a number, an optional lower-case letter), or left empty.");
      return;
    }
    setBusy(true);
    try {
      const body: Record<string, string> = { credit_ref: creditRef.trim(), presentation_date: date, amount: amount.trim(), currency };
      if (place.trim()) body["place"] = place.trim();
      if (scenario.scenarioId) body["scenario_id"] = scenario.scenarioId;
      const result = await api.post<{ presentation_ref: string }>("/api/presentations", body);
      window.location.hash = href.intake(result.presentation_ref);
    } catch (err) {
      setError(describe(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={(e) => void submit(e)} aria-label="Register a presentation">
      <h2>Register</h2>
      <label>Credit reference<input value={creditRef} onChange={(e) => setCreditRef(e.target.value)} maxLength={64} required /></label>
      <label>
        Presentation date
        <input type="date" value={date} onChange={(e) => setDate(e.target.value)} required />
        <small>A past date is accepted: the clocks are computed from it and catch up when the case starts.</small>
      </label>
      <label>Amount<input inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} pattern="[0-9]+(\.[0-9]{1,4})?" required /></label>
      <label>
        Currency
        <select value={currency} onChange={(e) => setCurrency(e.target.value)}>
          <option>USD</option><option>AED</option><option>EUR</option>
        </select>
        <small>FX rates are synthetic fixed values, not market rates.</small>
      </label>
      <label>Place of presentation (optional; the default place is used if empty)<input value={place} onChange={(e) => setPlace(e.target.value)} maxLength={64} /></label>
      <label>
        Prepared scenario pack (optional)
        <input value={scenarioId} onChange={(e) => setScenarioId(e.target.value)} maxLength={32} placeholder="HP-1" autoComplete="off" spellCheck={false} />
        <small>The id of a scenario the seed prepared (for example HP-1 or RL-1b). It is recorded with the presentation so the scenario runner can match it; leave it empty for a hand-keyed presentation. The documents of a pack are loaded by the scenario runner, not listed here.</small>
      </label>
      <button type="submit" disabled={busy}>Register</button>
      {error && <p role="alert" className="error">{error}</p>}
    </form>
  );
}

function UploadForm({ presentationRef }: { presentationRef: string }) {
  const { api } = useApp();
  const detail = useLoad(() => api.get<CaseDetail>(`/api/presentations/${presentationRef}`), [presentationRef]);
  const [file, setFile] = useState<File | null>(null);
  const [type, setType] = useState<string>(DOCUMENT_TYPES[0]);
  const [language, setLanguage] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const upload = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setMessage(null);
    if (!file) return;
    const checked = checkFile(file);
    if ("error" in checked) {
      setError(describeCode(checked.error));
      return;
    }
    setBusy(true);
    try {
      const query = new URLSearchParams({ declared_type: type });
      if (language.trim()) query.set("language_hint", language.trim());
      await api.upload(`/api/presentations/${presentationRef}/documents?${query.toString()}`, file, checked.contentType);
      setMessage(`${file.name} was received. It is scanned for malware and checked before any extraction; a quarantined file is shown as such.`);
      setFile(null);
      detail.reload();
    } catch (err) {
      setError(describe(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <p>Presentation <strong>{presentationRef}</strong> — <a href={href.case(presentationRef)}>open the case</a></p>
      <form onSubmit={(e) => void upload(e)} aria-label="Upload a document">
        <h2>Upload a document</h2>
        <label>
          File (PDF, PNG, JPEG or TIFF, up to 20 MB)
          <input type="file" accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,application/pdf,image/png,image/jpeg,image/tiff" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </label>
        <label>
          Document type
          <select value={type} onChange={(e) => setType(e.target.value)}>{DOCUMENT_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}</select>
        </label>
        <label>Language hint (optional, for example ar or en)<input value={language} onChange={(e) => setLanguage(e.target.value)} maxLength={16} pattern="[A-Za-z-]{2,16}" /></label>
        <button type="submit" disabled={busy || !file}>Upload</button>
        <div aria-live="polite">{message && <p className="ok">{message}</p>}{error && <p role="alert" className="error">{error}</p>}</div>
      </form>
      <Loaded state={detail}>
        {(c) => (
          <>
            <section aria-label="Documents received">
              <h2>Documents received</h2>
              {c.documents && c.documents.length > 0 ? (
                <ul>
                  {c.documents.map((d) => (
                    <li key={d.document_id}>
                      <Inert text={d.declared_type} /> ({d.content_type}, {d.size_bytes} bytes){" "}
                      {d.quarantined ? <Badge kind="bad">quarantined</Badge> : <Badge kind={d.malware_status === "clean" ? "ok" : "warn"}>scan: {d.malware_status}</Badge>}
                    </li>
                  ))}
                </ul>
              ) : <p>None yet.</p>}
            </section>
            <SubmitPanel presentationRef={presentationRef} state={c.state} documents={c.documents?.length ?? 0} onSubmitted={detail.reload} />
          </>
        )}
      </Loaded>
    </>
  );
}

/** "Submit for examination": tells the workflow the uploads are done. The case waits in RECEIVED (the clocks keep running) until this is pressed; nothing is analysed before. */
export function SubmitPanel({ presentationRef, state, documents, onSubmitted }: { presentationRef: string; state: string; documents: number; onSubmitted?: () => void }) {
  const { api } = useApp();
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const waiting = state === "RECEIVED";
  const submit = async () => {
    setError(null);
    setMessage(null);
    setBusy(true);
    try {
      await api.post(`/api/presentations/${presentationRef}/submit`, {});
      setMessage("Submitted. The documents are now analysed and extracted; the examiner reviews the fields next.");
      onSubmitted?.();
    } catch (err) {
      setError(describe(err));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section aria-label="Submit for examination">
      <h2>Submit for examination</h2>
      {waiting ? (
        <p>Upload every document first, then submit. The case waits here until you submit; the five-banking-day clock is already running and is not paused.</p>
      ) : (
        <p>This presentation has already been submitted (state {state}).</p>
      )}
      <button type="button" onClick={() => void submit()} disabled={busy || !waiting || documents === 0}>Submit for examination</button>
      {waiting && documents === 0 && <small> Upload at least one document to submit.</small>}
      <div aria-live="polite">{message && <p className="ok">{message}</p>}{error && <p role="alert" className="error">{error}</p>}</div>
    </section>
  );
}

function describeCode(code: string): string {
  return { UNSUPPORTED_TYPE: "Only PDF, PNG, JPEG and TIFF files are accepted.", TOO_LARGE: "The file is larger than 20 MB.", EMPTY_FILE: "The file is empty." }[code] ?? code;
}
