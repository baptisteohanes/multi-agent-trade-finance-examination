"""Drawing backends: digital PDF (reportlab, real text) and scanned PDF (Pillow raster, degraded, image-only).

Both are deterministic: reportlab runs in ``invariant`` mode (no timestamps or random IDs) and every random choice of the scan simulation comes
from ``random.Random(seed)``, so the same inputs give byte-identical files (and SHA-256 values) for a given run date.
"""

from __future__ import annotations

import io
import math
import random
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from . import arabic
from .common import FONT_DIR
from .layout import FONT_FILES, PAGE_H, PAGE_W, RL_FONT_NAMES, Laid, Op, register_fonts, text_width

SCAN_DPI = 150
SCALE = SCAN_DPI / 72.0
CREATOR = "CS22 synthetic dataset generator (fictional documents)"


# ------------------------------------------------------------------------------------------------------------ digital (vector) PDF
def _signature_points(x: float, y: float, seed: int) -> list[tuple[float, float]]:
    rnd = random.Random(int(x * 10) * 7919 + int(y * 10) * 104729 + seed)
    pts, px = [], x - 34.0
    for i in range(14):
        px += 5.0 + rnd.random() * 2.5
        pts.append((px, y + 4.0 * math.sin(i * 0.9 + rnd.random()) + rnd.random() * 5.0))
    return pts


def render_pdf(laid: Laid, title: str) -> bytes:
    register_fonts()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(PAGE_W, PAGE_H), invariant=1, pageCompression=1)
    c.setTitle(title)
    c.setAuthor(CREATOR)
    c.setCreator(CREATOR)
    c.setSubject("Synthetic demonstration document")
    for ops in laid.pages:
        for op in ops:
            _pdf_op(c, op)
        c.showPage()
    c.save()
    return buf.getvalue()


def _pdf_op(c: canvas.Canvas, op: Op) -> None:
    if op.kind == "text":
        c.setFillColorRGB(*op.color)
        c.setFont(RL_FONT_NAMES[op.font], op.size)
        s = arabic.display(op.text)
        {"l": c.drawString, "r": c.drawRightString, "c": c.drawCentredString}[op.align](op.x, op.y, s)
    elif op.kind == "line":
        c.setStrokeColorRGB(*op.color)
        c.setLineWidth(op.width)
        c.line(op.x, op.y, op.x2, op.y2)
    elif op.kind == "signature":
        c.saveState()
        c.setStrokeColorRGB(*op.color)
        c.setLineWidth(op.width)
        pts = _signature_points(op.x, op.y, int(op.angle))
        p = c.beginPath()
        p.moveTo(*pts[0])
        for pt in pts[1:]:
            p.lineTo(*pt)
        c.drawPath(p, stroke=1, fill=0)
        c.restoreState()
    elif op.kind == "stamp":
        c.saveState()
        c.translate(op.x, op.y)
        c.rotate(op.angle)
        c.setStrokeColorRGB(*op.color)
        c.setFillColorRGB(*op.color)
        c.setStrokeAlpha(0.65)
        c.setFillAlpha(0.65)
        w = max(text_width(t, "bold", 8) for t in op.lines) + 18
        h = len(op.lines) * 10.5 + 10
        c.setLineWidth(1.4)
        if op.shape == "oval":
            c.ellipse(-w / 2, -h / 2, w / 2, h / 2, stroke=1, fill=0)
        else:
            c.rect(-w / 2, -h / 2, w, h, stroke=1, fill=0)
        c.setFont(RL_FONT_NAMES["bold"], 8)
        for i, t in enumerate(op.lines):
            c.drawCentredString(0, h / 2 - 12 - i * 10.5, arabic.display(t))
        c.restoreState()


# ------------------------------------------------------------------------------------------------------------ scanned PDF
@lru_cache(maxsize=64)
def _font(name: str, px: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_DIR / FONT_FILES[name]), px, layout_engine=ImageFont.Layout.BASIC)


def _to_px(x: float, y: float) -> tuple[float, float]:
    return x * SCALE, (PAGE_H - y) * SCALE


def _gray(color: tuple[float, float, float]) -> tuple[int, int, int]:
    return tuple(int(round(v * 255)) for v in color)  # type: ignore[return-value]


def _draw_page(ops: list[Op]) -> Image.Image:
    w, h = int(PAGE_W * SCALE), int(PAGE_H * SCALE)
    img = Image.new("RGB", (w, h), (247, 246, 242))
    d = ImageDraw.Draw(img)
    for op in ops:
        if op.kind == "text":
            font = _font(op.font, max(8, int(round(op.size * SCALE))))
            x, y = _to_px(op.x, op.y)
            anchor = {"l": "ls", "r": "rs", "c": "ms"}[op.align]
            d.text((x, y), arabic.display(op.text), font=font, fill=_gray(op.color) if op.color != (0.0, 0.0, 0.0) else (22, 22, 22), anchor=anchor)
        elif op.kind == "line":
            x1, y1 = _to_px(op.x, op.y)
            x2, y2 = _to_px(op.x2, op.y2)
            d.line((x1, y1, x2, y2), fill=(40, 40, 40), width=max(1, int(op.width * SCALE)))
        elif op.kind == "signature":
            pts = [_to_px(px, py) for px, py in _signature_points(op.x, op.y, int(op.angle))]
            d.line(pts, fill=(25, 35, 120), width=max(2, int(1.2 * SCALE)), joint="curve")
        elif op.kind == "stamp":
            _stamp(img, op)
    return img


def _stamp(img: Image.Image, op: Op) -> None:
    font = _font("bold", int(round(8 * SCALE)))
    lines = [arabic.display(t) for t in op.lines]
    tw = max(int(font.getlength(t)) for t in lines) + int(18 * SCALE)
    th = int((len(lines) * 10.5 + 10) * SCALE)
    layer = Image.new("RGBA", (tw + 8, th + 8), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    col = _gray(op.color) + (170,)
    box = (4, 4, tw + 4, th + 4)
    if op.shape == "oval":
        ld.ellipse(box, outline=col, width=max(2, int(1.6 * SCALE)))
    else:
        ld.rectangle(box, outline=col, width=max(2, int(1.6 * SCALE)))
    for i, t in enumerate(lines):
        ld.text((4 + tw / 2, 4 + int((12 + i * 10.5) * SCALE)), t, font=font, fill=col, anchor="ms")
    layer = layer.rotate(op.angle, expand=True, resample=Image.BICUBIC)
    cx, cy = _to_px(op.x, op.y)
    img.paste(layer, (int(cx - layer.width / 2), int(cy - layer.height / 2)), layer)


def _degrade(img: Image.Image, rnd: random.Random) -> Image.Image:
    angle = (rnd.random() - 0.5) * 1.4                      # +-0.7 degrees of skew
    img = img.rotate(angle, resample=Image.BICUBIC, fillcolor=(236, 236, 232))
    img = img.filter(ImageFilter.GaussianBlur(radius=0.6))
    noise = Image.frombytes("L", img.size, rnd.randbytes(img.size[0] * img.size[1])).convert("RGB")
    img = Image.blend(img, noise, 0.07)
    d = ImageDraw.Draw(img)
    for _ in range(2):                                      # faint scanner streaks
        sx = rnd.randint(40, img.size[0] - 40)
        d.line((sx, 0, sx + rnd.randint(-3, 3), img.size[1]), fill=(224, 224, 222), width=1)
    return ImageChops.multiply(img, Image.new("RGB", img.size, (252, 252, 250)))


def render_scan_pdf(laid: Laid, title: str, seed: int) -> bytes:
    """Rasterise every page, degrade it, and embed the JPEGs in an image-only PDF (no text layer, so OCR is genuinely needed)."""
    rnd = random.Random(seed)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(PAGE_W, PAGE_H), invariant=1, pageCompression=1)
    c.setTitle(title)
    c.setAuthor(CREATOR)
    c.setCreator(CREATOR)
    c.setSubject("Synthetic demonstration document (scanned variant)")
    for ops in laid.pages:
        img = _degrade(_draw_page(ops), rnd)
        jpg = io.BytesIO()
        img.save(jpg, format="JPEG", quality=72)
        c.drawImage(ImageReader(io.BytesIO(jpg.getvalue())), 0, 0, PAGE_W, PAGE_H)
        c.showPage()
    c.save()
    return buf.getvalue()
