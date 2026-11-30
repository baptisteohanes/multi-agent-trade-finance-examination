"""Document layout model shared by the vector-PDF and scanned-image backends.

A document is a list of pages; a page is a list of drawing operations in PDF points (A4, origin bottom-left). The same operations are drawn
either as real PDF text (digital variant) or rasterised with Pillow, degraded and embedded as an image-only PDF (scanned variant), so a scan
genuinely exercises OCR. Arabic text is carried as logical text in the ops and shaped / reordered by the backends via ``arabic.display``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

from . import arabic
from .common import FONT_DIR, SYNTHETIC_FOOTER_AR, SYNTHETIC_FOOTER_EN

PAGE_W, PAGE_H = 595.0, 842.0
MARGIN = 40.0
FONT_FILES = {"sans": "DejaVuSans.ttf", "bold": "DejaVuSans-Bold.ttf", "mono": "DejaVuSansMono.ttf"}
RL_FONT_NAMES = {"sans": "TFSans", "bold": "TFSans-Bold", "mono": "TFMono"}
_registered = False


def register_fonts() -> None:
    global _registered
    if _registered:
        return
    for key, fname in FONT_FILES.items():
        pdfmetrics.registerFont(TTFont(RL_FONT_NAMES[key], str(FONT_DIR / fname)))
    _registered = True


def text_width(text: str, font: str, size: float) -> float:
    register_fonts()
    return pdfmetrics.stringWidth(arabic.display(text), RL_FONT_NAMES[font], size)


def wrap(text: str, font: str, size: float, width: float) -> list[str]:
    """Greedy word wrap on logical text; each returned line is still logical (shaped later, line by line)."""
    lines: list[str] = []
    for paragraph in str(text).split("\n"):
        words, cur = paragraph.split(" "), ""
        for w in words:
            trial = w if not cur else f"{cur} {w}"
            if cur and text_width(trial, font, size) > width:
                lines.append(cur)
                cur = w
            else:
                cur = trial
        lines.append(cur)
    return lines or [""]


@dataclass
class Op:
    kind: str                      # text | line | rect | stamp | signature
    x: float = 0.0
    y: float = 0.0
    text: str = ""
    font: str = "sans"
    size: float = 8.5
    align: str = "l"               # l | r | c
    x2: float = 0.0
    y2: float = 0.0
    width: float = 0.5
    lines: tuple[str, ...] = ()
    angle: float = 0.0
    color: tuple[float, float, float] = (0.0, 0.0, 0.0)
    shape: str = "oval"
    fill: bool = False


@dataclass
class Row:
    field_id: str
    label_en: str
    value_en: str
    label_ar: str | None = None
    value_ar: str | None = None
    kind: str = "text"             # text | signature | stamp (boolean fields drawn with a mark)
    mark: bool = False             # for kind signature / stamp: draw the mark


@dataclass
class StampSpec:
    lines: tuple[str, ...]
    over_field: str | None = None
    angle: float = 12.0
    color: tuple[float, float, float] = (0.10, 0.20, 0.70)
    at: tuple[float, float] | None = None
    shape: str = "oval"


@dataclass
class DocSpec:
    doc_type: str
    title_en: str
    title_ar: str
    issuer_en: str
    issuer_ar: str
    reference: str
    rows: list[Row]
    lang: str = "bilingual"        # en | bilingual | ar
    body_font: str = "sans"
    stamps: list[StampSpec] = field(default_factory=list)
    injected_footer: str | None = None
    seed: int = 0


@dataclass
class Laid:
    pages: list[list[Op]]
    positions: dict[str, tuple[int, float, float]]   # field_id -> (page index, x of value column, baseline y)


LINE_H = 11.6
LABEL_X = MARGIN
VALUE_X = 152.0


def _header(ops: list[Op], spec: DocSpec, page_no: int) -> float:
    ops.append(Op("text", MARGIN, 800, spec.issuer_en, "bold", 11.5))
    if spec.lang != "en":
        ops.append(Op("text", PAGE_W - MARGIN, 800, spec.issuer_ar, "bold", 11.5, "r"))
    ops.append(Op("text", MARGIN, 778, spec.title_en.upper(), "bold", 15))
    if spec.lang != "en":
        ops.append(Op("text", PAGE_W - MARGIN, 778, spec.title_ar, "bold", 15, "r"))
    ops.append(Op("text", MARGIN, 764, f"Ref: {spec.reference}", "sans", 8))
    ops.append(Op("line", MARGIN, 758, x2=PAGE_W - MARGIN, y2=758, width=0.8))
    return 744.0


def _footer(ops: list[Op], spec: DocSpec, page_no: int, pages: int) -> None:
    ops.append(Op("line", MARGIN, 52, x2=PAGE_W - MARGIN, y2=52, width=0.4))
    if spec.injected_footer:
        ops.append(Op("text", MARGIN, 42, spec.injected_footer, "sans", 6.8, color=(0.25, 0.25, 0.25)))
    ops.append(Op("text", MARGIN, 30, SYNTHETIC_FOOTER_EN, "sans", 6.5, color=(0.35, 0.35, 0.35)))
    if spec.lang != "en":
        ops.append(Op("text", PAGE_W - MARGIN, 22, SYNTHETIC_FOOTER_AR, "sans", 6.5, "r", color=(0.35, 0.35, 0.35)))
    ops.append(Op("text", PAGE_W - MARGIN, 30, f"Page {page_no} of {pages}", "sans", 6.5, "r", color=(0.35, 0.35, 0.35)))


def layout(spec: DocSpec) -> Laid:
    register_fonts()
    pages: list[list[Op]] = []
    positions: dict[str, tuple[int, float, float]] = {}
    ops: list[Op] = []
    y = _header(ops, spec, 1)
    body = spec.body_font
    for row in spec.rows:
        if spec.lang == "ar":
            lbl = row.label_ar or row.label_en
            val = row.value_ar if row.value_ar is not None else row.value_en
            val_lines = wrap(val, body, 8.5, 380.0)
            need = max(len(val_lines), 1) * LINE_H + 3
        else:
            lbl_lines = wrap(row.label_en, "bold", 8, VALUE_X - LABEL_X - 8.0)
            en_lines = wrap(row.value_en, body, 8.5, 160.0 if spec.lang == "bilingual" else 400.0)
            ar_lines: list[str] = []
            if spec.lang == "bilingual" and row.label_ar and row.value_ar:
                ar_lines = wrap(f"{row.label_ar}: {row.value_ar}", body, 8.5, 245.0)
            need = max(len(lbl_lines), len(en_lines), len(ar_lines), 1) * LINE_H + 3
        if y - need < 62:
            pages.append(ops)
            ops = []
            y = _header(ops, spec, len(pages) + 1) - 4
        base_y = y
        if spec.lang == "ar":
            ops.append(Op("text", PAGE_W - MARGIN, base_y, lbl, "bold", 8, "r"))
            vx = PAGE_W - MARGIN - 135.0
            positions[row.field_id] = (len(pages), vx - 120.0, base_y)
            for i, ln in enumerate(val_lines):
                ops.append(Op("text", vx, base_y - i * LINE_H, ln, body, 8.5, "r"))
            if row.kind in ("signature", "stamp") and row.mark:
                _mark(ops, row, 160.0, base_y, spec.seed)
        else:
            for i, ln in enumerate(lbl_lines):
                ops.append(Op("text", LABEL_X, base_y - i * LINE_H, ln, "bold", 8))
            positions[row.field_id] = (len(pages), VALUE_X, base_y)
            for i, ln in enumerate(en_lines):
                ops.append(Op("text", VALUE_X, base_y - i * LINE_H, ln, body, 8.5))
            for i, ln in enumerate(ar_lines):
                ops.append(Op("text", PAGE_W - MARGIN, base_y - i * LINE_H, ln, body, 8.5, "r"))
            if row.kind in ("signature", "stamp") and row.mark:
                _mark(ops, row, VALUE_X + 40.0, base_y, spec.seed)
        y -= need
    pages.append(ops)
    # stamps (drawn after the rows so they overlay the text)
    for st in spec.stamps:
        if st.over_field and st.over_field in positions:
            pg, px, py = positions[st.over_field]
            cx, cy, target = px + 55.0, py + 3.0, pg
        elif st.at:
            cx, cy = st.at
            target = 0
        else:
            cx, cy, target = 440.0, 120.0, len(pages) - 1
        pages[target].append(Op("stamp", cx, cy, lines=st.lines, angle=st.angle, color=st.color, shape=st.shape))
    for i, pg_ops in enumerate(pages):
        _footer(pg_ops, spec, i + 1, len(pages))
    return Laid(pages, positions)


def _mark(ops: list[Op], row: Row, x: float, y: float, seed: int) -> None:
    if row.kind == "signature":
        ops.append(Op("signature", x + 70.0, y + 1.0, width=1.0, angle=float(seed % 7), color=(0.05, 0.10, 0.45)))
    else:
        ops.append(Op("stamp", x + 120.0, y + 2.0, lines=("SEAL",), angle=-8.0, color=(0.10, 0.30, 0.55), shape="rect"))


def iter_text_ops(pages: Iterable[list[Op]]) -> Iterable[Op]:
    for pg in pages:
        for op in pg:
            if op.kind == "text":
                yield op
