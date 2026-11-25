"""The test page: solid C, M, Y and K bands, written as a tiny hand-made PDF.

The PDF is generated here (never from user input), so it is safe to hand to CUPS, which
converts it to whatever raster format the printer accepts. Sizes come from the paper the
printer reports as loaded, so the page always matches.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

MM_PER_PT = 25.4 / 72

# sRGB values. The printer separates them into its own inks; pure cyan/magenta/yellow
# map almost entirely onto the matching ink, and black onto black.
BANDS = (
    ("C", (0.0, 1.0, 1.0)),
    ("M", (1.0, 0.0, 1.0)),
    ("Y", (1.0, 1.0, 0.0)),
    ("K", (0.0, 0.0, 0.0)),
)

# Band height per page style, in mm. 10 mm covers several print-head passes on desktop
# inkjets (the ET-2800's colour nozzle rows are about 4 mm tall).
BAND_MM = {"strip": 10.0, "full": 40.0}


@dataclass(frozen=True)
class Media:
    keyword: str
    width_mm: float
    height_mm: float
    margins_mm: tuple[float, float, float, float] = (3.0, 3.0, 3.0, 3.0)  # top, right, bottom, left

    @property
    def size_pt(self) -> tuple[float, float]:
        return self.width_mm / MM_PER_PT, self.height_mm / MM_PER_PT


_PWG_RE = re.compile(r"_(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)(mm|in)$")


def media_from_keyword(keyword: str) -> Media:
    """Parse a PWG 5101.1 self-describing name such as ``na_letter_8.5x11in``."""
    m = _PWG_RE.search(keyword)
    if not m:
        raise ValueError(f"cannot read a paper size from {keyword!r}")
    w, h, unit = float(m.group(1)), float(m.group(2)), m.group(3)
    scale = 25.4 if unit == "in" else 1.0
    return Media(keyword=keyword, width_mm=w * scale, height_mm=h * scale)


LABEL_MM = 2.5 + 3.0  # label line plus the gap below it
GAP_MM = 1.5


def band_height_mm(media: Media, style: str) -> float:
    """Band height for this paper: the style's height, shrunk so all four bands fit."""
    top, _r, bottom, _l = media.margins_mm
    usable = media.height_mm - top - bottom - 4 - LABEL_MM  # 2 mm safety inset each side
    fit = usable / len(BANDS) - GAP_MM
    return max(1.0, min(BAND_MM[style], fit))


def _fmt(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".")


def _pdf_text(text: str) -> str:
    safe = text.encode("latin-1", "replace").decode("latin-1")
    return "(" + safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"


def render_pdf(media: Media, style: str, printer_name: str, when: datetime) -> bytes:
    """Return a one-page PDF of the test page."""
    if style not in BAND_MM:
        raise ValueError(f"unknown page style {style!r}")
    width_pt, height_pt = media.size_pt
    top, right, _bottom, left = (m / MM_PER_PT for m in media.margins_mm)
    # Keep a little extra inside the printer's margins so nothing is clipped.
    inset = 2 / MM_PER_PT
    x0 = left + inset
    x1 = width_pt - right - inset
    band_h = band_height_mm(media, style) / MM_PER_PT
    gap = GAP_MM / MM_PER_PT
    y = height_pt - top - inset  # PDF y grows upwards; start at the top margin.

    ops: list[str] = []
    label_size = 7
    ops.append(
        f"BT /F1 {label_size} Tf 0 0 0 rg {_fmt(x0)} {_fmt(y - label_size)} Td "
        f"{_pdf_text(f'ClogBot  {printer_name}  {when:%Y-%m-%d %H:%M}')} Tj ET"
    )
    y = height_pt - top - inset - LABEL_MM / MM_PER_PT
    for _name, (r, g, b) in BANDS:
        y -= band_h
        ops.append(f"{_fmt(r)} {_fmt(g)} {_fmt(b)} rg {_fmt(x0)} {_fmt(y)} {_fmt(x1 - x0)} {_fmt(band_h)} re f")
        y -= gap
    content = "\n".join(ops).encode("latin-1")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_fmt(width_pt)} {_fmt(height_pt)}] "
            f"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
        ).encode(),
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def render_svg(media: Media, style: str, printer_name: str, when: datetime) -> str:
    """The same page as SVG, for previews in the web admin."""
    w, h = media.width_mm, media.height_mm
    top, right, _bottom, left = media.margins_mm
    x0, x1 = left + 2, w - right - 2
    y = top + 2
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_fmt(w)} {_fmt(h)}" '
        f'width="{_fmt(w)}mm" height="{_fmt(h)}mm">',
        f'<rect width="{_fmt(w)}" height="{_fmt(h)}" fill="#fff"/>',
    ]
    label = f"ClogBot  {printer_name}  {when:%Y-%m-%d %H:%M}"
    label = label.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    parts.append(f'<text x="{_fmt(x0)}" y="{_fmt(y + 2.2)}" font-family="Helvetica" font-size="2.5">{label}</text>')
    y += LABEL_MM
    band = band_height_mm(media, style)
    for _name, (r, g, b) in BANDS:
        colour = "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255))
        parts.append(f'<rect x="{_fmt(x0)}" y="{_fmt(y)}" width="{_fmt(x1 - x0)}" height="{_fmt(band)}" fill="{colour}"/>')
        y += band + GAP_MM
    parts.append("</svg>")
    return "".join(parts)
