"""The test page: the ClogBot logo, then solid C, M, Y and K bands or a design (see
designs.py), as a tiny hand-made PDF.

How much ink a page uses is set by its level (light, standard, heavy or full). Bars and
designs at the same level use the same amount of each ink, logo included.

The PDF is generated here (never from user input), so it is safe to hand to CUPS, which
converts it to whatever raster format the printer accepts. Sizes come from the paper the
printer reports as loaded, so the page always matches.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from . import designs, logo

MM_PER_PT = 25.4 / 72

# sRGB values. The printer separates them into its own inks; pure cyan/magenta/yellow
# map almost entirely onto the matching ink, and black onto black.
BANDS = (
    ("C", (0.0, 1.0, 1.0)),
    ("M", (1.0, 0.0, 1.0)),
    ("Y", (1.0, 1.0, 0.0)),
    ("K", (0.0, 0.0, 0.0)),
)

# Ink per print, in mm2 of each ink (logo included). A 10 mm band across 200 mm is 2000 mm2;
# 10 mm covers several print-head passes on desktop inkjets (the ET-2800's colour nozzle
# rows are about 4 mm tall), and even light's 5 mm bands cover more than one.
LEVELS = ("light", "standard", "heavy", "full")
INK_MM2 = {"light": 1000.0, "standard": 2000.0, "heavy": 4000.0, "full": 8000.0}
BAND_MM = {level: mm2 / designs.WIDTH_MM for level, mm2 in INK_MM2.items()}
ALIASES = {"strip": "standard"}  # the name before ink levels


def level_of(style: str) -> str:
    level = ALIASES.get(style, style)
    if level not in INK_MM2:
        raise ValueError(f"unknown ink level {style!r}")
    return level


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


HEADER_MM = logo.HEIGHT_MM + 4.0  # logo and label, plus the gap below them
GAP_MM = 1.5


def band_height_mm(media: Media, style: str) -> float:
    """Band height for this paper: the level's height, shrunk so all four bands fit."""
    top, _r, bottom, _l = media.margins_mm
    usable = media.height_mm - top - bottom - 4 - HEADER_MM  # 2 mm safety inset each side
    fit = usable / len(BANDS) - GAP_MM
    return max(1.0, min(BAND_MM[level_of(style)], fit))


def _fmt(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".")


def _pdf_text(text: str) -> str:
    safe = text.encode("latin-1", "replace").decode("latin-1")
    return "(" + safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"


def _layout(media: Media, style: str, design: str) -> designs.Layout | None:
    level = level_of(style)
    if level == "full" or design not in designs.PATTERN_IDS:
        return None
    return designs.layout(design, INK_MM2[level], logo.ink_mm2())


def resolve_design(media: Media, style: str, design: str) -> str:
    """The design that will actually print: patterns need room and a level they work at.

    The full page always prints big solid bands. A design that can't be drawn at this ink
    level, or paper narrower or shorter than it needs, falls back to plain bars rather than
    shrinking it (which would use less ink and thin the shapes).
    """
    lay = _layout(media, style, design)
    if lay is None:
        return designs.BARS
    top, right, bottom, left = media.margins_mm
    usable_w = media.width_mm - left - right - 4
    usable_h = media.height_mm - top - bottom - 4 - HEADER_MM
    if usable_w < designs.WIDTH_MM or usable_h < lay.height:
        return designs.BARS
    return design


def _page_shapes(media: Media, style: str, design: str):
    """Logo position, label position and the inked shapes, in page mm from the top-left."""
    top, right, _bottom, left = media.margins_mm
    x0, x1 = left + 2, media.width_mm - right - 2  # a little inside the printer's margins
    y = top + 2
    logo_at = (x0, y)
    label_at = (x0 + logo.WIDTH_MM + 4, y + logo.HEIGHT_MM / 2)
    y += HEADER_MM
    if design == designs.BARS:
        band = band_height_mm(media, style)
        width = min(designs.WIDTH_MM, x1 - x0)
        bx = x0 + ((x1 - x0) - width) / 2
        shapes = []
        for ink in range(4):
            # The logo's ink comes off the end of the matching band.
            w = max(0.0, width - logo.ink_mm2()[ink] / band)
            shapes.append((ink, [[(bx, y), (bx + w, y), (bx + w, y + band), (bx, y + band)]]))
            y += band + GAP_MM
        return logo_at, label_at, shapes
    lay = _layout(media, style, design)
    dx = x0 + ((x1 - x0) - designs.WIDTH_MM) / 2
    shapes = [(ink, [[(px + dx, py + y) for px, py in ring] for ring in rings]) for ink, rings in lay.shapes]
    return logo_at, label_at, shapes


def _label(printer_name: str, when: datetime, style: str, design: str) -> tuple[str, str]:
    level = level_of(style)
    second = f"{when:%Y-%m-%d %H:%M}  ·  {level.capitalize()} ink"
    if design != designs.BARS:
        second += f"  ·  {designs.BY_ID[design].label}"
    return printer_name, second


def render_pdf(media: Media, style: str, printer_name: str, when: datetime, design: str = designs.BARS) -> bytes:
    """Return a one-page PDF of the test page."""
    level_of(style)
    design = resolve_design(media, style, design)
    width_pt, height_pt = media.size_pt
    logo_at, (label_x, label_y), shapes = _page_shapes(media, style, design)

    def pt(x_mm: float, y_mm: float) -> str:  # PDF y grows upwards from the bottom edge
        return f"{_fmt(x_mm / MM_PER_PT)} {_fmt(height_pt - y_mm / MM_PER_PT)}"

    def fill(rgb, rings) -> str:
        path = [f"{pt(*ring[0])} m " + " ".join(f"{pt(x, y)} l" for x, y in ring[1:]) + " h" for ring in rings]
        return f"{_fmt(rgb[0])} {_fmt(rgb[1])} {_fmt(rgb[2])} rg " + " ".join(path) + " f*"

    ops: list[str] = []
    for ink, rings in logo.shapes(*logo_at):
        ops.append(fill((1.0, 1.0, 1.0) if ink is None else designs.INK_RGB[ink], rings))
    first, second = _label(printer_name, when, style, design)
    ops.append(
        f"BT /F1 8 Tf 0 0 0 rg {pt(label_x, label_y - 0.8)} Td {_pdf_text(first)} Tj "
        f"/F1 6.5 Tf 0 -9 Td {_pdf_text(second)} Tj ET"
    )
    for ink, rings in shapes:
        ops.append(fill(designs.INK_RGB[ink], rings))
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


def render_svg(media: Media, style: str, printer_name: str, when: datetime, design: str = designs.BARS) -> str:
    """The same page as SVG, for previews in the web admin."""
    level_of(style)
    design = resolve_design(media, style, design)
    w, h = media.width_mm, media.height_mm
    logo_at, (label_x, label_y), shapes = _page_shapes(media, style, design)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_fmt(w)} {_fmt(h)}" '
        f'width="{_fmt(w)}mm" height="{_fmt(h)}mm">',
        f'<rect width="{_fmt(w)}" height="{_fmt(h)}" fill="#fff"/>',
    ]
    for ink, rings in logo.shapes(*logo_at):
        colour = "#fff" if ink is None else designs.INK_HEX[ink]
        parts.append(f'<path d="{designs.svg_path(rings)}" fill="{colour}" fill-rule="evenodd"/>')

    def esc(t: str) -> str:
        return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    first, second = _label(printer_name, when, style, design)
    parts.append(f'<text x="{_fmt(label_x)}" y="{_fmt(label_y - 0.8)}" font-family="Helvetica" font-size="2.8" font-weight="bold">{esc(first)}</text>')
    parts.append(f'<text x="{_fmt(label_x)}" y="{_fmt(label_y + 2.4)}" font-family="Helvetica" font-size="2.3">{esc(second)}</text>')
    for ink, rings in shapes:
        parts.append(f'<path d="{designs.svg_path(rings)}" fill="{designs.INK_HEX[ink]}" fill-rule="evenodd"/>')
    parts.append("</svg>")
    return "".join(parts)
