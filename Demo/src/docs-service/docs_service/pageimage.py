"""Page images with bounding boxes for the review screen (the implementation / the implementation: the field is shown beside the page image).

Rendering happens ONLY for a document the malware scan found clean and whose layout is ready (the caller, ``PageImageService``, checks both before a byte is
read): an infected, unscanned or unanalysed file is never decoded here. The renderer is PDFium (``pypdfium2``) for PDF and Pillow for PNG, JPEG and
TIFF. Both are given an explicit pixel budget, so a hostile page size or a decompression bomb ends in a refusal, not in memory exhaustion.

Bounding boxes are kept in the unit of the layout (Document Intelligence reports inches for a PDF and pixels for an image): ``boxes`` carries the page size in
that unit and the pixel size of the image next to each other, so the browser can place a field's box on the image with one multiplication. A caller may also ask for
the boxes to be drawn into the image (``highlight``); the drawing never changes the stored box.
"""

from __future__ import annotations

import io
import threading
from dataclasses import dataclass
from typing import Any, Sequence

from PIL import Image, ImageDraw

DEFAULT_DPI = 110
MIN_DPI, MAX_DPI = 36, 200
MAX_SIDE_PX = 3000                       # longest side of the image that is returned
MAX_SOURCE_PIXELS = 40_000_000           # source raster (PNG, JPEG, TIFF frame) larger than this is refused
MAX_RENDER_PIXELS = 25_000_000           # PDF page at the requested resolution larger than this is refused before it is rendered
PDF = "application/pdf"
RASTER = {"image/png", "image/jpeg", "image/tiff"}
_PDFIUM_LOCK = threading.Lock()          # PDFium is not thread-safe: one render at a time in the process

STATUS_COLOURS = {"pending": (230, 120, 0), "confirmed": (0, 140, 60), "edited": (0, 90, 200), "rejected": (190, 30, 30)}
HIGHLIGHT = (200, 0, 160)

Image.MAX_IMAGE_PIXELS = MAX_SOURCE_PIXELS


class PageImageError(Exception):
    def __init__(self, status: int, code: str, detail: str = "") -> None:
        super().__init__(code if not detail else f"{code}: {detail}")
        self.status, self.code, self.detail = status, code, detail


@dataclass(frozen=True)
class RenderedPage:
    png: bytes
    width_px: int
    height_px: int


def clamp_dpi(value: int | None) -> int:
    if value is None:
        return DEFAULT_DPI
    if not MIN_DPI <= value <= MAX_DPI:
        raise PageImageError(422, "BAD_DPI", f"{MIN_DPI} to {MAX_DPI}")
    return value


def target_size(unit: str, width: float, height: float, dpi: int) -> tuple[int, int]:
    """Pixel size of the image of a page whose layout size is ``width`` x ``height`` in ``unit``. The same function sizes the image and the ``boxes`` answer."""
    if width <= 0 or height <= 0:
        raise PageImageError(409, "LAYOUT_PAGE_SIZE_UNKNOWN")
    if unit == "inch":
        w, h = width * dpi, height * dpi
    elif unit == "pixel":
        w, h = width, height
    else:                                # points (1/72 inch) and anything unrecognised are treated as points
        w, h = width / 72.0 * dpi, height / 72.0 * dpi
    longest = max(w, h)
    if longest > MAX_SIDE_PX:
        w, h = w * MAX_SIDE_PX / longest, h * MAX_SIDE_PX / longest
    return max(1, round(w)), max(1, round(h))


def to_pixels(bbox: Sequence[float], layout_width: float, layout_height: float, width_px: int, height_px: int) -> list[float]:
    """A layout-unit box ``[x1, y1, x2, y2]`` in image pixels (rounded to 0.1 px); the box is clipped to the page."""
    sx, sy = width_px / layout_width, height_px / layout_height
    x1, y1, x2, y2 = (float(v) for v in bbox)
    return [round(min(max(x1 * sx, 0.0), width_px), 1), round(min(max(y1 * sy, 0.0), height_px), 1),
            round(min(max(x2 * sx, 0.0), width_px), 1), round(min(max(y2 * sy, 0.0), height_px), 1)]


def _open_raster(data: bytes, page: int) -> Image.Image:
    try:
        image = Image.open(io.BytesIO(data))
        frames = getattr(image, "n_frames", 1)
        if page < 1 or page > frames:
            raise PageImageError(404, "PAGE_NOT_FOUND")
        if image.width * image.height > MAX_SOURCE_PIXELS:
            raise PageImageError(422, "IMAGE_TOO_LARGE")
        image.seek(page - 1)
        return image.convert("RGB")
    except PageImageError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise PageImageError(422, "UNREADABLE_IMAGE") from None


def _render_pdf(data: bytes, page: int, size: tuple[int, int]) -> Image.Image:
    import pypdfium2 as pdfium

    with _PDFIUM_LOCK:
        try:
            pdf = pdfium.PdfDocument(data)
        except Exception:
            raise PageImageError(422, "UNREADABLE_PDF") from None
        try:
            if page < 1 or page > len(pdf):
                raise PageImageError(404, "PAGE_NOT_FOUND")
            pdf_page = pdf[page - 1]
            try:
                width_pt, height_pt = pdf_page.get_size()
                if width_pt <= 0 or height_pt <= 0:
                    raise PageImageError(422, "UNREADABLE_PDF")
                scale = size[0] / width_pt
                if size[0] * size[1] > MAX_RENDER_PIXELS:
                    raise PageImageError(422, "IMAGE_TOO_LARGE")
                return pdf_page.render(scale=scale).to_pil().convert("RGB")
            finally:
                pdf_page.close()
        except PageImageError:
            raise
        except Exception:
            raise PageImageError(422, "UNREADABLE_PDF") from None
        finally:
            pdf.close()


def render_page(data: bytes, content_type: str, page: int, *, layout_unit: str, layout_width: float, layout_height: float, dpi: int,
                boxes: Sequence[tuple[Sequence[float], str]] = ()) -> RenderedPage:
    """PNG of one page at the size ``target_size`` gives, with ``boxes`` (layout-unit box, status or ``highlight``) drawn when asked for."""
    size = target_size(layout_unit, layout_width, layout_height, dpi)
    if content_type == PDF:
        image = _render_pdf(data, page, size)
    elif content_type in RASTER:
        image = _open_raster(data, page)
    else:
        raise PageImageError(415, "UNSUPPORTED_TYPE")
    if image.size != size:
        image = image.resize(size, Image.Resampling.LANCZOS)
    if boxes:
        draw = ImageDraw.Draw(image)
        for bbox, kind in boxes:
            if len(bbox) != 4:
                continue
            x1, y1, x2, y2 = to_pixels(bbox, layout_width, layout_height, size[0], size[1])
            colour = HIGHLIGHT if kind == "highlight" else STATUS_COLOURS.get(kind, STATUS_COLOURS["pending"])
            draw.rectangle([x1, y1, x2, y2], outline=colour, width=3)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return RenderedPage(out.getvalue(), size[0], size[1])


def page_size_from_layout(page: dict[str, Any]) -> tuple[str, float, float]:
    return str(page.get("unit") or ""), float(page.get("width") or 0), float(page.get("height") or 0)
