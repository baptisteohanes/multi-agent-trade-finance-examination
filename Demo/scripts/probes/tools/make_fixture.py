"""Generates the synthetic bilingual (English / Arabic) trade-document PDF used by probe PR-03 (Document Intelligence prebuilt-layout).

Synthetic data only: no real party, vessel or reference. Needs reportlab, arabic-reshaper and python-bidi (installed into the gitignored probe venv by
the scripts) and a system TrueType font with Arabic glyphs (Arial, Tahoma or DejaVu Sans; pass --font to override).
Usage: python make_fixture.py --out <file.pdf> [--font <ttf>]
"""
import argparse
import hashlib
import json
import os
import sys

FONT_CANDIDATES = [
    "C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/tahoma.ttf", "C:/Windows/Fonts/segoeui.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial Unicode.ttf",
]

PAGE1 = [
    ("BILL OF LADING (SYNTHETIC FIXTURE)", "بوليصة شحن (نموذج اصطناعي)"),
    ("B/L number: SYN-BL-000123", "رقم البوليصة: SYN-BL-000123"),
    ("Shipper: Example Exports FZE, Dubai", "الشاحن: شركة الأمثلة للتصدير، دبي"),
    ("Consignee: Sample Importers LLC, Muscat", "المرسل إليه: شركة العينات للاستيراد، مسقط"),
    ("Vessel: MV SYNTHETIC STAR", "السفينة: إم في النجمة الاصطناعية"),
    ("Port of loading: Jebel Ali", "ميناء التحميل: جبل علي"),
    ("Port of discharge: Sohar", "ميناء التفريغ: صحار"),
    ("Description of goods: 500 cartons of ceramic tiles", "وصف البضائع: ٥٠٠ كرتونة من بلاط السيراميك"),
    ("Gross weight: 12,500 kg", "الوزن الإجمالي: ١٢٬٥٠٠ كجم"),
    ("Date of shipment: 2026-03-14", "تاريخ الشحن: ٢٠٢٦-٠٣-١٤"),
]
PAGE2 = [
    ("COMMERCIAL INVOICE (SYNTHETIC FIXTURE)", "فاتورة تجارية (نموذج اصطناعي)"),
    ("Invoice number: SYN-INV-4567", "رقم الفاتورة: SYN-INV-4567"),
    ("Total amount: USD 48,250.00", "المبلغ الإجمالي: ٤٨٬٢٥٠٫٠٠ دولار أمريكي"),
    ("Terms: CIF Sohar, payment by documentary credit", "الشروط: سيف صحار، الدفع بالاعتماد المستندي"),
    ("Goods are of United Arab Emirates origin.", "البضائع من منشأ دولة الإمارات العربية المتحدة."),
]


def find_font(explicit):
    for p in ([explicit] if explicit else []) + FONT_CANDIDATES:
        if p and os.path.exists(p):
            return p
    sys.exit("No Arabic-capable TrueType font found. Pass --font <path to arial.ttf / tahoma.ttf / DejaVuSans.ttf>.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--font")
    a = ap.parse_args()
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfgen import canvas
    except ImportError as exc:
        sys.exit(f"Missing dependency ({exc}). Run the probes through Run-Probes.ps1, which installs it into out/.venv.")

    font_path = find_font(a.font)
    pdfmetrics.registerFont(TTFont("Probe", font_path))
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    c = canvas.Canvas(a.out, pagesize=A4)
    c.setTitle("CS22 probe fixture (synthetic)")
    width, height = A4
    for page in (PAGE1, PAGE2):
        y = height - 80
        for i, (en, ar) in enumerate(page):
            c.setFont("Probe", 16 if i == 0 else 12)
            c.drawString(50, y, en)
            c.drawRightString(width - 50, y, get_display(arabic_reshaper.reshape(ar)))
            y -= 34
        c.setFont("Probe", 8)
        c.drawString(50, 40, "Synthetic fixture generated for a connectivity probe. Not a real document.")
        c.showPage()
    c.save()
    digest = hashlib.sha256(open(a.out, "rb").read()).hexdigest()
    print(json.dumps({"pdf": a.out, "sha256": digest, "pages": 2, "font": os.path.basename(font_path)}))


if __name__ == "__main__":
    main()
