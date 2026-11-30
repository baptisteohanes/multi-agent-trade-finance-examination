"""Pack generation: resolved scenario -> PDF files (digital and scanned), the intake manifest and the hidden expectation file.

The intake manifest (``pack.json``) carries only what a presenting bank's covering schedule would carry: credit reference, presentation date and
the declared document type and language of each file. It never carries an expected outcome. Expectations are written to ``expected/<pack>.json``
next to the packs and are never uploaded to ``scenario-packs``.
"""

from __future__ import annotations

import io
import json
import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import pypdf

from . import backends, __version__
from .bankcal import BankingCalendar
from .common import DEFAULT_OUT_DIR, canonical_json, sha256_hex
from .deal import PACK_ID_SEP, Resolved, load_scenarios, resolve
from .fx import FxTable
from .layout import layout

EICAR_SHA256 = "275a021bbfb6489e54d471899f7db9d1663fc695ec2fe2a2c4538aabf651fd0f"


def eicar_standard() -> bytes:
    """The 68-byte standard public EICAR antivirus test string, assembled from parts so this source file never contains it as one literal."""
    return b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE" + b"!$H+H*"


def eicar_bytes() -> bytes:
    """File content for INT-1: a small, valid, structured PDF that carries the EICAR string as an UNCOMPRESSED embedded file stream.

    ClamAV detects the EICAR test string only when it is the whole file (plus trailing whitespace) or a contained file; a string after a PDF
    prefix is not detected. The PDF parser of ClamAV extracts the embedded file, which is exactly the 68 EICAR bytes, and scans it on its own.
    The file starts with ``%PDF-`` so the intake type check passes and the file reaches the scanner. Deterministic: no ids, dates or random data.

    Two ClamAV 1.5.x PDF-parser quirks shape object 5 (see the dataset README): the parser takes the FIRST ``stream`` substring of an object as the
    stream keyword (so the word must not occur in the dictionary, e.g. in ``/Subtype /application#2Foctet-stream``, which is therefore omitted), and it
    reads ``/Length 68 /Name`` as the start of an indirect reference and ignores the length (so ``/Length 68`` is the last entry, directly followed by ``>>``).
    """
    eicar = eicar_standard()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R /Names << /EmbeddedFiles << /Names [(eicar.com) 4 0 R] >> >> >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << >> >>",
        b"<< /Type /Filespec /F (eicar.com) /UF (eicar.com) /EF << /F 5 0 R >> >>",
        b"<< /Type /EmbeddedFile /Params << /Size %d >> /Length %d>>\nstream\n" % (len(eicar), len(eicar)) + eicar + b"\nendstream",
    ]
    out, offsets = b"%PDF-1.7\n", []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, start)


@dataclass
class PackFile:
    name: str
    data: bytes
    declared_type: str
    language_hint: str
    content_type: str
    variant: str
    key: str
    pages: int | None
    sha256: str
    write_to_disk: bool = True


@dataclass
class Pack:
    pack_id: str
    scenario_id: str
    resolved: Resolved
    files: list[PackFile]
    intake: dict[str, Any]
    expected: dict[str, Any] = field(default_factory=dict)


def _page_count(data: bytes) -> int | None:
    try:
        return len(pypdf.PdfReader(io.BytesIO(data)).pages)
    except Exception:
        return None


def build_pack(res: Resolved) -> Pack:
    files: list[PackFile] = []
    for d in res.documents:
        if d.variant == "raw":
            data, pages = d.raw_bytes or b"", None
        else:
            laid = layout(d.spec)  # type: ignore[arg-type]
            title = f"{d.spec.title_en} {d.spec.reference} (synthetic)"  # type: ignore[union-attr]
            data = backends.render_scan_pdf(laid, title, d.seed) if d.variant == "scan" else backends.render_pdf(laid, title)
            pages = len(laid.pages)
        files.append(PackFile(d.filename, data, d.declared_type, d.language_hint, "application/pdf", d.variant, d.key, pages, sha256_hex(data),
                              write_to_disk=not (d.variant == "raw")))
    intake = {
        "schema": "tfdemo-pack-v1", "scenario_id": res.scenario_id, "pack_id": res.pack_id, "run_date": res.run_date.isoformat(),
        "generator": f"tfdemo_dataset {__version__}",
        "presentation": {"credit_ref": res.credit["credit_ref"], "presentation_date": res.presentation_date.isoformat() if res.presentation_date else None,
                         "place": res.scenario["presentation"].get("place", "Dubai"), "document_count": len(files)},
        "documents": [{"order": i + 1, "blob_name": f"{res.pack_id}/{f.name}", "file": f.name, "sha256": f.sha256, "size_bytes": len(f.data),
                       "declared_type": f.declared_type, "language_hint": f.language_hint, "content_type": f.content_type, "pages": f.pages}
                      for i, f in enumerate(files)],
    }
    return Pack(res.pack_id, res.scenario_id, res, files, intake)


def scenario_packs(run_date: date, only: list[str] | None = None, cal: BankingCalendar | None = None, fx: FxTable | None = None) -> list[Resolved]:
    """Resolve every own-pack scenario and every variant for ``run_date`` (scenarios with ``pack.from`` reuse the pack of another scenario)."""
    cal, fx = cal or BankingCalendar(), fx or FxTable()
    scs = load_scenarios()
    wanted: set[str] | None = None
    if only:
        wanted = {(scs[o]["pack"]["from"] if isinstance(scs[o].get("pack"), dict) else o) for o in only}
    out: list[Resolved] = []
    for sid, sc in scs.items():
        if sc.get("pack", "own") != "own":
            continue
        if wanted is not None and sid not in wanted:
            continue
        out.append(resolve(sc, run_date, cal, fx, int(sc["seq"])))
        for v in (sc.get("variants") or {}):
            out.append(resolve(sc, run_date, cal, fx, int(sc["seq"]), variant=v))
    return out


def write_packs(run_date: date, out_dir: Path | None = None, only: list[str] | None = None, write_eicar: bool | None = None) -> dict[str, Any]:
    """Generate packs into ``<out_dir>/<run_date>/<pack_id>/`` plus ``index.json`` and ``expected/``. Returns the index."""
    out_dir = Path(out_dir or DEFAULT_OUT_DIR)
    if write_eicar is None:
        write_eicar = os.environ.get("TFDEMO_WRITE_EICAR") == "1"
    root = out_dir / run_date.isoformat()
    index: dict[str, Any] = {"run_date": run_date.isoformat(), "generator": f"tfdemo_dataset {__version__}", "packs": {}, "derived": {}}
    for res in scenario_packs(run_date, only):
        pack = build_pack(res)
        pdir = root / pack.pack_id
        pdir.mkdir(parents=True, exist_ok=True)
        for f in pack.files:
            if f.write_to_disk or write_eicar:
                (pdir / f.name).write_bytes(f.data)
        (pdir / "pack.json").write_text(json.dumps(pack.intake, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (root / "expected").mkdir(exist_ok=True)
        truth = {"scenario_id": pack.scenario_id, "pack_id": pack.pack_id, "documents": [
            {"file": f.name, "key": f.key, "variant": f.variant, "values": d.values, "lang": d.lang} for f, d in zip(pack.files, res.documents)]}
        (root / "expected" / f"{pack.pack_id}.truth.json").write_text(json.dumps(truth, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        index["packs"][pack.pack_id] = {"scenario_id": pack.scenario_id, "credit_ref": res.credit["credit_ref"], "documents": len(pack.files),
                                        "files": [{"file": f.name, "sha256": f.sha256, "variant": f.variant, "written": f.write_to_disk or write_eicar} for f in pack.files]}
    for sid, sc in load_scenarios().items():
        if isinstance(sc.get("pack"), dict):
            index["derived"][sid] = sc["pack"]["from"]
    (root).mkdir(parents=True, exist_ok=True)
    (root / "index.json").write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return index
