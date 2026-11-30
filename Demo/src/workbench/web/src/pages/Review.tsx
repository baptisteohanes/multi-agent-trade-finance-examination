import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { ApiError, MESSAGES, describe } from "../api";
import { href } from "../router";
import type { DocumentInfo, FieldsResponse, PageBoxes, ReviewField } from "../types";
import { Badge, Inert, Loaded, PageTitle, useApp, useLoad } from "../ui";

export type ReviewAction = { action: "confirm" } | { action: "reject"; note?: string } | { action: "edit"; value: string; note?: string };

const NEXT_STATUS = { confirm: "confirmed", edit: "edited", reject: "rejected" } as const;

/** Per-document field review beside the page image (FR-002): one explicit action per field, a keyboard flow, no bulk action, low-confidence fields highlighted, quarantined files shown as such. */
export function ReviewPage({ presentationRef }: { presentationRef: string }) {
  const { api } = useApp();
  const state = useLoad(() => api.get<FieldsResponse>(`/api/presentations/${presentationRef}/fields`), [presentationRef]);
  return (
    <>
      <PageTitle title={`Field review: ${presentationRef}`}>
        <a href={href.case(presentationRef)}>Case</a> <a href={href.examination(presentationRef)}>Examination</a>
      </PageTitle>
      <Loaded state={state}>
        {(d) => (
          <ReviewBoard
            data={d}
            review={async (field, body) => {
              await api.put(`/api/presentations/${presentationRef}/fields/${field.field_row_id}/review`, body);
            }}
            loadImage={(doc, page) => api.blob(`/api/presentations/${presentationRef}/documents/${doc}/pages/${page}/image`)}
            loadBoxes={(doc, page) => api.get<PageBoxes>(`/api/presentations/${presentationRef}/documents/${doc}/pages/${page}/boxes`)}
            complete={async () => {
              await api.post(`/api/presentations/${presentationRef}/fields-review-complete`, {});
            }}
          />
        )}
      </Loaded>
    </>
  );
}

export function ReviewBoard(props: {
  data: FieldsResponse;
  review: (field: ReviewField, body: ReviewAction) => Promise<void>;
  loadImage: (documentId: string, page: number) => Promise<Blob>;
  loadBoxes?: (documentId: string, page: number) => Promise<PageBoxes>;
  complete: () => Promise<void>;
}) {
  const [fields, setFields] = useState<ReviewField[]>(props.data.fields);
  const [index, setIndex] = useState(() => Math.max(0, props.data.fields.findIndex((f) => f.review_status === "pending")));
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [locked, setLocked] = useState(Boolean(props.data.summary.locked));        // the workflow accepted the review as complete: the examination input is frozen (409 FIELDS_LOCKED)
  const group = useRef<HTMLDivElement>(null);

  const pending = fields.filter((f) => f.review_status === "pending").length;
  const field = fields[index];
  const quarantined = props.data.documents.filter((d) => d.quarantined);

  const goto = useCallback((i: number) => {
    setEditing(false);
    setError(null);
    setIndex(Math.min(Math.max(i, 0), Math.max(fields.length - 1, 0)));
  }, [fields.length]);

  const nextPending = useCallback((from: number, list: ReviewField[]) => {
    const n = list.length;
    for (let step = 1; step <= n; step++) {
      const i = (from + step) % n;
      if (list[i]?.review_status === "pending") return i;
    }
    return from;
  }, []);

  const act = useCallback(async (body: ReviewAction) => {
    if (!field || busy || locked) return;
    if (body.action === "reject" && !field.present) {
      setError(MESSAGES["NOTHING_TO_REJECT"] ?? "An absent field is confirmed as absent or given a value.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await props.review(field, body);
      const updated = fields.map((f, i) => (i === index ? { ...f, review_status: NEXT_STATUS[body.action], ...(body.action === "edit" ? { value: body.value, present: true, absent: false } : {}) } : f));
      setFields(updated);
      setEditing(false);
      setNote("");
      setIndex(nextPending(index, updated));
      group.current?.focus();
    } catch (e) {
      if (e instanceof ApiError && e.code === "FIELDS_LOCKED") {
        setLocked(true);                                                           // a clear locked state, not a failed button: nothing can be changed from here on
        setEditing(false);
        setError(null);
      } else setError(describe(e));
    } finally {
      setBusy(false);
    }
  }, [busy, field, fields, index, locked, nextPending, props]);

  const startEdit = useCallback(() => {
    if (!field || locked) return;
    setDraft(field.value ?? "");
    setEditing(true);
  }, [field, locked]);

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement;
    const typing = target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT";
    if (typing) {
      if (e.key === "Escape") {
        setEditing(false);
        group.current?.focus();
      }
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    switch (e.key) {
      case "c": e.preventDefault(); void act({ action: "confirm" }); break;
      case "e": e.preventDefault(); startEdit(); break;
      case "r": e.preventDefault(); void act({ action: "reject" }); break;
      case "j": case "ArrowDown": e.preventDefault(); goto(index + 1); break;
      case "k": case "ArrowUp": e.preventDefault(); goto(index - 1); break;
      case "n": e.preventDefault(); goto(nextPending(index, fields)); break;
      default: break;
    }
  };

  const finish = async () => {
    setError(null);
    try {
      await props.complete();
      setDone(true);
    } catch (e) {
      setError(describe(e));
    }
  };

  const doc = field ? props.data.documents.find((d) => d.document_id === field.document_id) : undefined;

  return (
    <div className="review">
      {locked && (
        <section aria-label="Field review locked" className="warn-box">
          <p role="status"><Badge kind="bad">locked</Badge> {MESSAGES["FIELDS_LOCKED"]}</p>
          <p className="hint">You can still read every field and its page. A correction after this point is not possible from the review screen.</p>
        </section>
      )}
      {quarantined.length > 0 && (
        <section aria-label="Quarantined files" className="warn-box">
          {quarantined.map((d: DocumentInfo) => (
            <p key={d.document_id}><Badge kind="bad">quarantined</Badge> <Inert text={d.declared_type} />: the malware scan did not clear this file{d.malware_signature ? ` (${d.malware_signature})` : ""}. It is not shown and has no fields; the examiner handles it outside the field review.</p>
          ))}
        </section>
      )}
      <p role="status" aria-live="polite">{fields.length - pending} of {fields.length} fields reviewed; {pending} pending.</p>
      {fields.length === 0 ? <p>No extracted fields yet. The extraction has not produced any field for this presentation.</p> : (
        <div className="review-grid">
          <nav aria-label="Fields" className="field-list">
            <ol>
              {fields.map((f, i) => (
                <li key={f.field_row_id}>
                  <button type="button" aria-current={i === index ? "true" : undefined} className={i === index ? "selected" : ""} onClick={() => goto(i)}>
                    <Inert text={f.label} /> <Badge kind={f.review_status === "pending" ? "warn" : f.review_status === "rejected" ? "bad" : "ok"}>{f.review_status}</Badge>
                    {f.low_confidence && <Badge kind="bad">low confidence</Badge>}
                  </button>
                </li>
              ))}
            </ol>
          </nav>
          {field && (
            <div ref={group} tabIndex={0} role="group" aria-label="Field under review. Keys: c confirm, e edit, r reject, j or down next, k or up previous, n next pending" className="field-pane" onKeyDown={onKeyDown}>
              <h2><Inert text={field.label} /> <small>({field.document_type ?? "document"}, page {field.page ?? "?"})</small></h2>
              {field.low_confidence && <p className="warn-box" role="note">Low confidence ({field.confidence === null ? "not reported" : `${Math.round(field.confidence * 100)}%`}; {props.data.low_confidence_threshold !== null && `threshold ${Math.round(props.data.low_confidence_threshold * 100)}%`}). Check the value against the page.</p>}
              <dl className="facts">
                <dt>Extracted value</dt><dd>{field.present ? <Inert text={field.value} /> : <em>Absent from the document</em>}</dd>
                {field.original && field.original !== field.value && <><dt>As read</dt><dd><Inert text={field.original} /></dd></>}
                {field.translation && <><dt>Translation</dt><dd><Inert text={field.translation} /></dd></>}
                {field.transliteration && <><dt>Transliteration</dt><dd><Inert text={field.transliteration} /></dd></>}
                <dt>Type</dt><dd>{field.value_type ?? "text"}{field.currency ? `, ${field.currency}` : ""}{field.unit ? `, ${field.unit}` : ""}{field.calendar && field.calendar !== "none" ? `, ${field.calendar}` : ""}</dd>
                <dt>Confidence</dt><dd>{field.confidence === null ? "not reported" : `${Math.round(field.confidence * 100)}%`}{field.reason_codes.length > 0 && <> ({field.reason_codes.join(", ")})</>}</dd>
                <dt>Status</dt><dd><Badge kind={field.review_status === "pending" ? "warn" : "ok"}>{field.review_status}</Badge></dd>
              </dl>
              {editing ? (
                <form onSubmit={(e) => { e.preventDefault(); void act({ action: "edit", value: draft, ...(note ? { note } : {}) }); }}>
                  <label>Corrected value<input autoFocus value={draft} onChange={(e) => setDraft(e.target.value)} maxLength={4000} dir="auto" /></label>
                  <label>Note (optional)<input value={note} onChange={(e) => setNote(e.target.value)} maxLength={400} /></label>
                  <button type="submit" disabled={busy || draft.trim() === ""}>Save correction</button>{" "}
                  <button type="button" onClick={() => { setEditing(false); group.current?.focus(); }}>Cancel</button>
                </form>
              ) : (
                <div className="actions" role="group" aria-label="Review actions">
                  <button type="button" onClick={() => void act({ action: "confirm" })} disabled={busy || locked}>Confirm (c)</button>{" "}
                  <button type="button" onClick={startEdit} disabled={busy || locked}>Edit (e)</button>{" "}
                  <button type="button" onClick={() => void act({ action: "reject" })} disabled={busy || locked || !field.present}>Reject (r)</button>{" "}
                  <button type="button" onClick={() => goto(index - 1)} disabled={index === 0}>Previous (k)</button>{" "}
                  <button type="button" onClick={() => goto(index + 1)} disabled={index >= fields.length - 1}>Next (j)</button>
                </div>
              )}
              <div aria-live="polite">{error && <p role="alert" className="error">{error}</p>}</div>
            </div>
          )}
          {field && doc && !doc.quarantined && field.page ? <PageImage documentId={field.document_id} page={field.page} fieldId={field.field_row_id} bbox={field.bbox} loadImage={props.loadImage} loadBoxes={props.loadBoxes} status={field.review_status} /> : <div className="page-pane"><p>No page image for this field.</p></div>}
        </div>
      )}
      <p>
        <button type="button" onClick={() => void finish()} disabled={pending > 0 || fields.length === 0 || done || locked}>Complete the field review</button>{" "}
        {pending > 0 && !locked && <small>Every field needs its own confirm, edit or reject first; there is no bulk confirm.</small>}
      </p>
      {done && <p className="ok" role="status">Field review complete. The examination can start.</p>}
    </div>
  );
}

/**
 * The page image with the field's box drawn over it. The page size and the boxes come from the document service's `boxes` answer, in the layout unit of the page, and the image has the same
 * proportions, so the box is drawn in the page's own units with no pixel arithmetic.
 */
export function PageImage(props: { documentId: string; page: number; fieldId: string; bbox: number[] | null; status: string; loadImage: (d: string, p: number) => Promise<Blob>; loadBoxes?: ((d: string, p: number) => Promise<PageBoxes>) | undefined }) {
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const cache = useRef(new Map<string, string>());
  const [boxes, setBoxes] = useState<PageBoxes | null>(null);
  const { loadImage, loadBoxes, documentId, page } = props;
  useEffect(() => {
    let live = true;
    setBoxes(null);
    if (loadBoxes) loadBoxes(documentId, page).then((b) => live && setBoxes(b), () => undefined);     // without the boxes the image is still shown, only the outline is missing
    return () => {
      live = false;
    };
  }, [documentId, page, loadBoxes]);
  useEffect(() => {
    const key = `${documentId}:${page}`;
    const hit = cache.current.get(key);
    if (hit) {
      setUrl(hit);
      setError(null);
      return;
    }
    let live = true;
    setUrl(null);
    setError(null);
    loadImage(documentId, page).then(
      (blob) => {
        if (!live) return;
        const created = URL.createObjectURL(blob);
        cache.current.set(key, created);
        setUrl(created);
      },
      (e: unknown) => live && setError(describe(e)),
    );
    return () => {
      live = false;
    };
  }, [documentId, page, loadImage]);
  useEffect(() => {
    const store = cache.current;
    return () => {
      store.forEach((u) => URL.revokeObjectURL(u));
      store.clear();
    };
  }, []);
  const w = boxes?.width ?? null;
  const h = boxes?.height ?? null;
  const own = boxes?.fields.find((f) => f.field_row_id === props.fieldId)?.bbox ?? props.bbox;
  const box = useMemo(() => (own && own.length === 4 ? own : null), [own]);
  return (
    <div className="page-pane">
      {error && <p role="alert" className="error">{error}</p>}
      {!url && !error && <p role="status">Loading the page image…</p>}
      {url && w && h ? (
        <svg viewBox={`0 0 ${w} ${h}`} role="img" aria-label={`Page ${props.page} of the document${box ? ", the field is outlined" : ""}`} className="page-svg">
          <image href={url} x={0} y={0} width={w} height={h} />
          {box && <rect x={box[0]} y={box[1]} width={Math.max(0, (box[2] ?? 0) - (box[0] ?? 0))} height={Math.max(0, (box[3] ?? 0) - (box[1] ?? 0))} className={`box ${props.status}`} />}
        </svg>
      ) : url ? <img src={url} alt={`Page ${props.page} of the document`} className="page-img" /> : null}
    </div>
  );
}
