import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PageImage, ReviewBoard, type ReviewAction } from "./pages/Review";
import type { DocumentInfo, FieldsResponse, ReviewField } from "./types";

const DOC = "d1d1d1d1-0000-4000-8000-000000000001";
const QDOC = "d2d2d2d2-0000-4000-8000-000000000002";

function field(id: string, over: Partial<ReviewField> = {}): ReviewField {
  return {
    field_row_id: `f0000000-0000-4000-8000-00000000000${id}`, document_id: DOC, document_type: "commercial_invoice", field_id: `field_${id}`, label: `Label ${id}`, page: 1, present: true,
    value: `Value ${id}`, original: `Value ${id}`, translation: null, transliteration: null, value_type: "text", currency: null, unit: null, calendar: null, bbox: [1, 2, 3, 3], confidence: 0.95,
    reason_codes: [], review_status: "pending", low_confidence: false, absent: false, ...over,
  };
}
function doc(id: string, over: Partial<DocumentInfo> = {}): DocumentInfo {
  return { document_id: id, declared_type: "commercial_invoice", content_type: "application/pdf", size_bytes: 10, page_count: 1, malware_status: "clean", prompt_shield_status: "clean", layout_status: "ready", quarantined: false, malware_signature: null, shield_detail: null, layout_error: null, ...over };
}
function data(fields: ReviewField[], documents: DocumentInfo[] = [doc(DOC)]): FieldsResponse {
  return { presentation_ref: "PRS-1", documents, fields, summary: { total: fields.length, pending: fields.length, reviewed: 0, complete: false }, low_confidence_threshold: 0.8 };
}

const BOXES = { unit: "inch", width: 8.5, height: 11, image_width_px: 935, image_height_px: 1210, fields: [{ field_row_id: "f0000000-0000-4000-8000-000000000001", bbox: [1, 2, 4, 2.5], bbox_px: [110, 220, 440, 275] }] };

beforeEach(() => {
  let n = 0;
  URL.createObjectURL = vi.fn(() => `blob:page-${n++}`);
  URL.revokeObjectURL = vi.fn();
});

function board(fields: ReviewField[], documents?: DocumentInfo[]) {
  const review = vi.fn<(f: ReviewField, b: ReviewAction) => Promise<void>>(async () => undefined);
  const complete = vi.fn(async () => undefined);
  const loadImage = vi.fn(async () => new Blob(["png"], { type: "image/png" }));
  const loadBoxes = vi.fn(async () => BOXES);
  render(<ReviewBoard data={data(fields, documents)} review={review} loadImage={loadImage} loadBoxes={loadBoxes} complete={complete} />);
  return { review, complete, loadImage, loadBoxes };
}

describe("field review", () => {
  it("has no bulk confirm control: every field needs its own action", () => {
    board([field("1"), field("2")]);
    expect(screen.queryByRole("button", { name: /all|bulk/i })).toBeNull();
    expect(screen.queryByText(/confirm all|approve all|select all/i)).toBeNull();
    expect(screen.getByRole("button", { name: /complete the field review/i })).toBeDisabled();
    expect(screen.getByText(/there is no bulk confirm/i)).toBeInTheDocument();
  });

  it("keyboard flow: c confirms and moves to the next pending field, then e edits with Enter, r rejects", async () => {
    const { review, complete } = board([field("1"), field("2"), field("3")]);
    const pane = screen.getByRole("group", { name: /field under review/i });
    pane.focus();
    await userEvent.keyboard("c");
    await waitFor(() => expect(review).toHaveBeenCalledTimes(1));
    expect(review.mock.calls[0]?.[1]).toEqual({ action: "confirm" });
    expect(review.mock.calls[0]?.[0].field_id).toBe("field_1");
    expect(await screen.findByRole("heading", { name: /Label 2/ })).toBeInTheDocument();

    screen.getByRole("group", { name: /field under review/i }).focus();
    await userEvent.keyboard("e");
    const input = await screen.findByLabelText(/corrected value/i);
    expect(input).toHaveFocus();
    await userEvent.clear(input);
    await userEvent.type(input, "Corrected 2{Enter}");
    await waitFor(() => expect(review).toHaveBeenCalledTimes(2));
    expect(review.mock.calls[1]?.[1]).toEqual({ action: "edit", value: "Corrected 2" });
    expect(await screen.findByRole("heading", { name: /Label 3/ })).toBeInTheDocument();

    screen.getByRole("group", { name: /field under review/i }).focus();
    await userEvent.keyboard("r");
    await waitFor(() => expect(review).toHaveBeenCalledTimes(3));
    expect(review.mock.calls[2]?.[1]).toEqual({ action: "reject" });

    const finish = screen.getByRole("button", { name: /complete the field review/i });
    await waitFor(() => expect(finish).toBeEnabled());
    await userEvent.click(finish);
    await waitFor(() => expect(complete).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/Field review complete/)).toBeInTheDocument();
  });

  it("navigation keys move without changing any status; typing in the edit box does not trigger shortcuts", async () => {
    const { review } = board([field("1"), field("2")]);
    const pane = screen.getByRole("group", { name: /field under review/i });
    pane.focus();
    fireEvent.keyDown(pane, { key: "j" });
    expect(await screen.findByRole("heading", { name: /Label 2/ })).toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole("group", { name: /field under review/i }), { key: "k" });
    expect(await screen.findByRole("heading", { name: /Label 1/ })).toBeInTheDocument();
    await userEvent.keyboard("e");
    const input = await screen.findByLabelText(/corrected value/i);
    await userEvent.type(input, "crj");                       // the letters c, r, j are text here
    expect(review).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: "Escape" });
    await waitFor(() => expect(screen.queryByLabelText(/corrected value/i)).toBeNull());
  });

  it("highlights low-confidence fields and the extracted value stays inert text", () => {
    board([field("1", { low_confidence: true, confidence: 0.41, value: "<img src=x onerror=alert(1)>" })]);
    expect(screen.getByRole("note")).toHaveTextContent(/Low confidence \(41%/);
    expect(screen.getAllByText("low confidence").length).toBeGreaterThan(0);
    expect(screen.getAllByText("<img src=x onerror=alert(1)>").length).toBeGreaterThan(0);
    expect(document.querySelector("img[onerror]")).toBeNull();
  });

  it("an absent field is reviewed too: reject is not offered, and an edit gives it a value", async () => {
    const { review } = board([field("1", { present: false, absent: true, value: null, original: null })]);
    expect(screen.getByText(/Absent from the document/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /reject/i })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: /confirm/i }));
    await waitFor(() => expect(review).toHaveBeenCalledWith(expect.anything(), { action: "confirm" }));
  });

  it("shows a quarantined file as quarantined and shows no page image for it", () => {
    board([field("1")], [doc(DOC), doc(QDOC, { quarantined: true, malware_status: "infected", malware_signature: "Test.Sig" })]);
    const box = screen.getByRole("region", { name: /quarantined files/i });
    expect(within(box).getByText(/quarantined/)).toBeInTheDocument();
    expect(box).toHaveTextContent(/not shown and has no fields/);
  });

  it("keeps the field pending and shows the reason when the review is refused", async () => {
    const review = vi.fn(async () => { throw Object.assign(new Error("x"), {}); });
    render(<ReviewBoard data={data([field("1")])} review={review} loadImage={async () => new Blob(["x"])} complete={async () => undefined} />);
    await userEvent.click(screen.getByRole("button", { name: /confirm/i }));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.getByText(/0 of 1 fields reviewed/)).toBeInTheDocument();
  });

  it("an incomplete review is refused by the server and the message is shown", async () => {
    const { ApiError } = await import("./api");
    const complete = vi.fn(async () => { throw new ApiError(409, "REVIEW_INCOMPLETE"); });
    render(<ReviewBoard data={{ ...data([field("1", { review_status: "confirmed" })]) }} review={async () => undefined} loadImage={async () => new Blob(["x"])} complete={complete} />);
    await userEvent.click(screen.getByRole("button", { name: /complete the field review/i }));
    expect(await screen.findByText(/explicit confirm, edit or reject/)).toBeInTheDocument();
  });

  it("with no extracted fields there is nothing to complete", () => {
    board([]);
    expect(screen.getByText(/No extracted fields yet/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /complete the field review/i })).toBeDisabled();
  });
});

describe("page image with the field box", () => {
  it("loads the image and the boxes through the API and draws the field's box in the page's own units", async () => {
    const loadImage = vi.fn(async () => new Blob(["png"], { type: "image/png" }));
    const loadBoxes = vi.fn(async () => BOXES);
    const { container } = render(<PageImage documentId={DOC} page={1} fieldId="f0000000-0000-4000-8000-000000000001" bbox={[9, 9, 9, 9]} status="confirmed" loadImage={loadImage} loadBoxes={loadBoxes} />);
    await waitFor(() => expect(container.querySelector("svg")).not.toBeNull());
    expect(loadImage).toHaveBeenCalledWith(DOC, 1);
    expect(loadBoxes).toHaveBeenCalledWith(DOC, 1);
    const svg = container.querySelector("svg") as SVGElement;
    expect(svg.getAttribute("viewBox")).toBe("0 0 8.5 11");
    const rect = svg.querySelector("rect") as SVGRectElement;
    expect([rect.getAttribute("x"), rect.getAttribute("y"), rect.getAttribute("width"), rect.getAttribute("height")]).toEqual(["1", "2", "3", "0.5"]);      // the service's box wins over the list's copy
    expect(rect.getAttribute("class")).toContain("confirmed");
    expect(svg.querySelector("image")?.getAttribute("href")).toMatch(/^blob:/);
  });

  it("shows the plain image when the boxes are not available, and reports a failed image", async () => {
    const { container, rerender } = render(<PageImage documentId={DOC} page={1} fieldId="x" bbox={null} status="pending" loadImage={async () => new Blob(["x"])} loadBoxes={async () => { throw new Error("no boxes"); }} />);
    await waitFor(() => expect(container.querySelector("img")).not.toBeNull());
    const { ApiError } = await import("./api");
    rerender(<PageImage documentId={DOC} page={2} fieldId="x" bbox={null} status="pending" loadImage={async () => { throw new ApiError(409, "QUARANTINED"); }} />);
    expect(await screen.findByRole("alert")).toHaveTextContent(/quarantined/i);
  });
});