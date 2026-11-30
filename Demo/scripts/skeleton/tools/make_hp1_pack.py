"""SKELETON-ONLY minimal synthetic HP-1 document pack (five one-page PDFs). Standard library only.

Purpose: the walking skeleton (Gate GS check 4) needs ONE presentation that runs through the real ClamAV scan, the real Document Intelligence layout and the real
extraction agent to `EXTRACTED`. The scenario packs of do not exist yet, so this generator writes the smallest set that exercises the same path: one document of each of the
five types of the extraction input example (commercial invoice, bill of lading, certificate of origin, insurance document, draft), all ASCII, one page each, born-digital text
(no scan), with fields named after `fields-v1` so the agent has something real to extract.

Everything is synthetic: invented parties, vessel and reference numbers; every page says so. It is NOT the HP-1 scenario pack of the demo (owns that) and must never be
described as one. The output is deterministic (same bytes, same SHA-256) so a second run of the same pack hits the layout cache (test T12).

Usage:  python make_hp1_pack.py --out <dir>      writes the five PDFs and manifest.json, prints the manifest as one JSON line
        python make_hp1_pack.py --json            prints the pack as JSON with base64 content (used by Run-Skeleton.ps1)
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path

LC_REF = "LC-SKEL-0001"
FOOTER = "SYNTHETIC SKELETON TEST DOCUMENT - NOT A REAL TRADE DOCUMENT - CS22 DEMO WALKING SKELETON"

DOCUMENTS = [
    {
        "document_id": "DOC-01", "declared_type": "commercial_invoice", "filename": "01-commercial-invoice.pdf", "title": "COMMERCIAL INVOICE",
        "lines": [
            "Invoice number: SKEL-INV-0001", "Invoice date: 2026-03-10",
            "Seller (issuer): Example Exports FZE", "Seller address: Plot 12, Free Zone, Dubai, United Arab Emirates",
            "Buyer (addressee): Sample Importers LLC", "Buyer address: Industrial Area 3, Muscat, Oman",
            f"Documentary credit number: {LC_REF}",
            "Description of goods: 500 cartons of ceramic floor tiles, 60 x 60 cm",
            "HS code: 690721", "Quantity: 500 cartons", "Unit price: USD 96.50 per carton", "Total amount: USD 48,250.00",
            "Trade term: CIF Sohar", "Country of origin: United Arab Emirates", "Shipping marks: SKEL / SOHAR / 1-500",
            "Signed and stamped by the seller.",
        ],
    },
    {
        "document_id": "DOC-02", "declared_type": "bill_of_lading", "filename": "02-bill-of-lading.pdf", "title": "BILL OF LADING",
        "lines": [
            "B/L number: SKEL-BL-0001", "Carrier: Synthetic Star Lines", "Signed by: Captain A. Example, as master",
            "Shipper: Example Exports FZE, Dubai", "Consignee: To order of Example Issuing Bank", "Notify party: Sample Importers LLC, Muscat",
            "Vessel: MV SYNTHETIC STAR", "Voyage number: 026E", "Port of loading: Jebel Ali", "Port of discharge: Sohar",
            "Goods: 500 cartons of ceramic floor tiles", "Gross weight: 12,500 kg", "Freight: prepaid", "Number of originals: 3",
            "Shipped on board: 2026-03-14", "Date and place of issue: 2026-03-14, Jebel Ali",
        ],
    },
    {
        "document_id": "DOC-03", "declared_type": "certificate_of_origin", "filename": "03-certificate-of-origin.pdf", "title": "CERTIFICATE OF ORIGIN",
        "lines": [
            "Certificate number: SKEL-CO-0001", "Issued by: Example Chamber of Commerce, Dubai", "Date of issue: 2026-03-11",
            "Exporter: Example Exports FZE, Dubai", "Consignee: Sample Importers LLC, Muscat",
            "Country of origin: United Arab Emirates", "Goods: 500 cartons of ceramic floor tiles", "Transport: by sea, Jebel Ali to Sohar",
            "Certified and stamped by the chamber.",
        ],
    },
    {
        "document_id": "DOC-04", "declared_type": "insurance_document", "filename": "04-insurance-certificate.pdf", "title": "INSURANCE CERTIFICATE",
        "lines": [
            "Document type: Insurance certificate", "Certificate number: SKEL-INS-0001", "Insurer: Example Marine Insurance PJSC",
            "Date of issue: 2026-03-12", "Effective date: 2026-03-12", "Insured amount: USD 53,075.00 (110 percent of invoice value)",
            "Risks covered: Institute Cargo Clauses (A)", "From: Jebel Ali", "To: Sohar", "Assured: Sample Importers LLC", "Signed by the insurer.",
        ],
    },
    {
        "document_id": "DOC-05", "declared_type": "draft", "filename": "05-draft.pdf", "title": "BILL OF EXCHANGE",
        "lines": [
            "Draft number: SKEL-DR-0001", "Date: 2026-03-16", "Drawer: Example Exports FZE", "Drawee: Example Issuing Bank",
            "Tenor: at sight", "Amount: USD 48,250.00", "Amount in words: forty eight thousand two hundred and fifty US dollars",
            "Payee: Example Exports FZE", f"Drawn under documentary credit {LC_REF}", "Signed by the drawer.",
        ],
    },
]


def _esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(title: str, lines: list[str]) -> bytes:
    """One A4 page, Helvetica, born-digital text. Pure function: the same input gives the same bytes."""
    for s in [title, *lines, FOOTER]:
        s.encode("ascii")  # ASCII only: a non-ASCII character would need an encoding table and is not part of the skeleton
    ops = ["BT", "/F1 16 Tf", "50 790 Td", f"({_esc(title)}) Tj", "/F1 10 Tf", "0 -34 Td"]
    for line in lines:
        ops += [f"({_esc(line)}) Tj", "0 -18 Td"]
    ops += ["ET", "BT", "/F1 7 Tf", "50 40 Td", f"({_esc(FOOTER)}) Tj", "ET"]
    stream = "\n".join(ops).encode("ascii")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += str(i).encode() + b" 0 obj\n" + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 " + str(len(objs) + 1).encode() + b"\n0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += b"trailer\n<< /Size " + str(len(objs) + 1).encode() + b" /Root 1 0 R >>\nstartxref\n" + str(xref).encode() + b"\n%%EOF\n"
    return bytes(out)


def build_pack() -> list[dict]:
    """The five documents: document_id, declared_type, filename, data (bytes), sha256, pages."""
    pack = []
    for d in DOCUMENTS:
        data = make_pdf(d["title"], d["lines"])
        pack.append({"document_id": d["document_id"], "declared_type": d["declared_type"], "filename": d["filename"], "data": data,
                     "sha256": hashlib.sha256(data).hexdigest(), "pages": 1, "bytes": len(data)})
    return pack


def manifest(pack: list[dict]) -> dict:
    return {"label": "SKELETON-ONLY synthetic pack (not the HP-1 scenario pack of the implementation)", "lc_reference": LC_REF, "documents": [
        {k: v for k, v in d.items() if k != "data"} for d in pack], "pages": sum(d["pages"] for d in pack)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out")
    ap.add_argument("--json", action="store_true")
    ns = ap.parse_args(argv)
    pack = build_pack()
    if ns.json:
        print(json.dumps({**manifest(pack), "files": [{"document_id": d["document_id"], "declared_type": d["declared_type"], "filename": d["filename"], "sha256": d["sha256"],
                                                       "b64": base64.b64encode(d["data"]).decode("ascii")} for d in pack]}))
        return 0
    if not ns.out:
        ap.error("--out or --json is required")
    out = Path(ns.out)
    out.mkdir(parents=True, exist_ok=True)
    for d in pack:
        (out / d["filename"]).write_bytes(d["data"])
    (out / "manifest.json").write_text(json.dumps(manifest(pack), indent=2), encoding="utf-8")
    print(json.dumps(manifest(pack)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
