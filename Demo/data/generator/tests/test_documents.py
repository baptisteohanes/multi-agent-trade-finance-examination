"""Document realism: catalogue fields, bilingual text and shaping, scans without a text layer, determinism and layout readability."""

from __future__ import annotations

import io
import re
import unicodedata

import pypdf
import pytest

from conftest import RUN_DATE
from tfdemo_dataset import arabic, oracle, packs, verify
from tfdemo_dataset.common import FIELD_CATALOGUE_PATH, SYNTHETIC_FOOTER_EN, field_catalogue
from tfdemo_dataset.deal import load_scenarios, resolve
from tfdemo_dataset.docs import catalogue_fields, label_en

PACK_CATALOGUE = FIELD_CATALOGUE_PATH.parents[2] / "src" / "agents" / "skills" / "tf-trade-document-fields" / "references" / "field-catalogue.json"


def test_catalogue_copy_is_the_packs_catalogue():
    assert field_catalogue()["catalogue_version"] == "fields-v1" and len(field_catalogue()["document_types"]) == 13
    if PACK_CATALOGUE.is_file():
        assert FIELD_CATALOGUE_PATH.read_bytes() == PACK_CATALOGUE.read_bytes()


def test_all_13_document_types_generate_with_every_catalogue_field(cal, fx):
    """Builds one document of each catalogue type from the HP-1 deal and checks that each field's label and value is printed and extractable."""
    sc = load_scenarios()["HP-1"]
    types = list(field_catalogue()["document_types"])
    items = [{"key": t, "type": t, "variant": "digital", "lang": "bilingual"} for t in types]
    sc = {**sc, "documents": {**sc["documents"], "items": items, "remove": [], "add": [], "patch": {}}}
    res = resolve(sc, RUN_DATE, cal, fx, 1)
    pack = packs.build_pack(res)
    docs = verify.parse_pack(pack)
    assert len(pack.files) == 13
    for t in types:
        printed = docs[t].fields
        for f in catalogue_fields(t):
            assert f["field_id"] in printed, f"{t}: label for {f['field_id']} was not extracted"
            assert printed[f["field_id"]].strip(), f"{t}.{f['field_id']} has no value"


def test_labels_are_unique_within_a_document_type():
    for t in field_catalogue()["document_types"]:
        labels = [label_en(f["field_id"]) for f in catalogue_fields(t)]
        assert len(labels) == len(set(labels)), t


def test_digital_documents_have_a_text_layer_and_scans_do_not(built):
    for pack_id, pack in built.items():
        for f in pack.files:
            if f.variant == "digital":
                assert oracle.has_text_layer(f.data), (pack_id, f.name)
                assert f.data.startswith(b"%PDF-")
            elif f.variant == "scan":
                reader = pypdf.PdfReader(io.BytesIO(f.data))
                assert not oracle.has_text_layer(f.data), f"{pack_id}/{f.name} has a text layer"
                assert all(len(p.images) == 1 for p in reader.pages), f"{pack_id}/{f.name}: a scanned page must be one image"
    assert sum(1 for p in built.values() for f in p.files if f.variant == "scan") >= 20          # scans are a routine part of the packs


def test_every_document_carries_the_synthetic_label(built):
    for pack_id in ("HP-1", "RJ-7", "WF-3", "SH-1"):
        for f in built[pack_id].files:
            if f.variant == "digital":
                text = "".join(oracle.extract_fragments(f.data)[0][i][2] for i in range(len(oracle.extract_fragments(f.data)[0])))
                assert "SYNTHETIC DEMONSTRATION DOCUMENT" in text, (pack_id, f.name)


def test_bilingual_text_is_shaped_not_stored_as_raw_logical_letters(built):
    inv = next(f for f in built["HP-1"].files if f.key == "commercial_invoice")
    text = "".join(t for _x, _y, t, _r in oracle.extract_fragments(inv.data)[0])
    assert any("\ufe70" <= ch <= "\ufefc" for ch in text), "no Arabic presentation forms: shaping did not happen"
    assert any(ch in "٠١٢٣٤٥٦٧٨٩" for ch in text), "no Eastern-Arabic digits in the Arabic column"
    assert "فاتورة تجارية" in unicodedata.normalize("NFKC", text)                 # NFKC folds the shaped forms back to the base letters
    parsed = verify.parse_pack(built["HP-1"])["commercial_invoice"]
    assert parsed.ar_text, "the Arabic column of the invoice was not extracted"


def test_arabic_pdf_fonts_are_embedded_and_permissively_licensed(built):
    from tfdemo_dataset.common import FONT_DIR
    assert "Bitstream Vera" in (FONT_DIR / "LICENSE-DejaVu.txt").read_text(encoding="utf-8")
    inv = next(f for f in built["HP-1"].files if f.key == "commercial_invoice")
    reader = pypdf.PdfReader(io.BytesIO(inv.data))
    fonts = {str(v.get_object().get("/BaseFont")) for p in reader.pages for v in (p["/Resources"].get("/Font") or {}).values()}
    embedded = {f for f in fonts if "+" in f}                                         # subset-embedded fonts carry a tag prefix; Helvetica is a standard-14 reference
    assert embedded and all("DejaVu" in f for f in embedded)
    assert all("Arial" not in f and "Tahoma" not in f for f in fonts)               # no system font (licensing) is embedded


def test_wf4_scan_has_a_stamp_the_hijri_date_and_an_arabic_primary_document(built):
    pack = built["WF-4"]
    kinds = {f.key: f.variant for f in pack.files}
    assert kinds["bill_of_lading"] == "scan"
    res = pack.resolved
    inv_values = next(d.values for d in res.documents if d.key == "commercial_invoice")
    assert re.search(r"\d{1,2} [A-Za-z' -]+ 14\d\d AH", inv_values["invoice_date"])
    parsed = verify.parse_pack(pack)["commercial_invoice"]
    gregorian = res.anchors["invoice"]
    assert oracle.parse_date(parsed.get("invoice_date")) == gregorian                # the Hijri text converts back to the invoice date
    coo = next(d for d in res.documents if d.key == "certificate_of_origin")
    assert coo.lang == "ar" and coo.spec.lang == "ar" and coo.language_hint == "ar"
    scan_bl = next(d for d in res.documents if d.key == "bill_of_lading")
    assert scan_bl.spec.stamps and scan_bl.spec.stamps[0].over_field == "on_board_date"


def test_layout_stays_readable_each_row_separately_extractable(built):
    """Label and value sit in separate columns at fixed x so a layout reader sees key and value; no page overflows into the footer."""
    for pack_id in ("HP-2", "RJ-7"):
        for f in built[pack_id].files:
            if f.variant != "digital":
                continue
            for page in oracle.extract_fragments(f.data):
                for x, y, t, rotated in page:
                    if not rotated and 56 <= y <= 744 and not t.startswith("Page "):
                        assert 30 <= x <= 560, (pack_id, f.name, x, t)
            assert len(pypdf.PdfReader(io.BytesIO(f.data)).pages) <= 3


def test_determinism_of_every_file(built, cal, fx):
    sc = load_scenarios()["SH-1"]
    again = packs.build_pack(resolve(sc, RUN_DATE, cal, fx, 31))
    assert [f.sha256 for f in again.files] == [f.sha256 for f in built["SH-1"].files]
    assert all(len(f.sha256) == 64 for p in built.values() for f in p.files)


def test_write_packs_writes_manifest_index_and_expectations_outside_the_pack(tmp_path):
    idx = packs.write_packs(RUN_DATE, tmp_path, only=["RJ-1", "RJ-12", "INT-1"], write_eicar=False)
    root = tmp_path / RUN_DATE.isoformat()
    assert (root / "index.json").is_file() and (root / "RJ-1" / "pack.json").is_file()
    assert idx["derived"]["RJ-12"] == "RJ-1" and "RJ-12" not in idx["packs"]
    assert not (root / "INT-1" / "03-bill_of_lading.pdf").exists()                      # the EICAR file is not written without the explicit switch
    pack_files = {p.name for p in (root / "RJ-1").iterdir()}
    assert "pack.json" in pack_files and not any(n.endswith(".truth.json") for n in pack_files)
    assert (root / "expected" / "RJ-1.truth.json").is_file()
