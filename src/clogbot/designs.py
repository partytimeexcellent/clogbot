"""Decorative test-page designs that use exactly as much ink as the plain bars.

Every design follows the same rules, so swapping designs never weakens the anti-clog print:
  * Only full-strength cyan, magenta, yellow and black (the printer doesn't mix or dither).
  * Each ink covers TARGET_MM2 (2000 mm2), the same as one 10 x 200 mm strip-page band.
    That's a CHECK_W x CHECK_H block in a solid check strip at the bottom (where gaps and
    streaks show up) plus the rest in the design.
  * Shapes don't overlap, and none is narrower than MIN_WIDTH_MM apart from corners, so
    every nozzle in the head fires.

Shapes are built in millimetres, origin top-left, y downwards, within WIDTH_MM.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable

WIDTH_MM = 200.0
TARGET_MM2 = 2000.0
CHECK_W, CHECK_H, CHECK_GAP, CHECK_ABOVE = 47.0, 6.0, 4.0, 6.0
DESIGN_MM2 = TARGET_MM2 - CHECK_W * CHECK_H
MIN_WIDTH_MM = 5.0

C, M, Y, K = range(4)
INK_RGB = ((0.0, 1.0, 1.0), (1.0, 0.0, 1.0), (1.0, 1.0, 0.0), (0.0, 0.0, 0.0))
INK_HEX = ("#00ffff", "#ff00ff", "#ffff00", "#000000")

Ring = list[tuple[float, float]]
Shape = tuple[int, list[Ring]]  # (ink, rings); the first ring is the outline, others are holes


# ------------------------------------------------------------------ geometry

def ring_area(ring: Ring) -> float:
    s = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        s += x1 * y2 - x2 * y1
    return abs(s) / 2


def shape_area(rings: list[Ring]) -> float:
    return ring_area(rings[0]) - sum(ring_area(r) for r in rings[1:])


def _rect(x: float, y: float, w: float, h: float) -> list[Ring]:
    return [[(x, y), (x + w, y), (x + w, y + h), (x, y + h)]]


def _arc(cx: float, cy: float, r: float, a0: float, a1: float, n: int) -> Ring:
    return [(cx + r * math.cos(a0 + (a1 - a0) * i / n), cy + r * math.sin(a0 + (a1 - a0) * i / n)) for i in range(n + 1)]


def _poly_r(r: float, n: int = 180) -> float:
    """Radius whose regular n-gon has the area of a true circle of radius r."""
    return r * math.sqrt(math.pi / (n / 2 * math.sin(2 * math.pi / n)))


def _disc(cx: float, cy: float, r: float, n: int = 180) -> list[Ring]:
    return [_arc(cx, cy, _poly_r(r, n), 0, 2 * math.pi, n)[:-1]]


def _annulus(cx: float, cy: float, ri: float, ro: float) -> list[Ring]:
    return [_disc(cx, cy, ro)[0], _disc(cx, cy, ri)[0]]


def _sector(cx: float, cy: float, ri: float, ro: float, a0: float, a1: float, n: int = 40) -> list[Ring]:
    return [_arc(cx, cy, ro, a0, a1, n) + _arc(cx, cy, ri, a1, a0, n)]


# ------------------------------------------------------------------ designs
# Each builder gets the area each ink should cover in the design (mm2) and returns
# (shapes, narrowest_mm). It picks its own number of rows, rings or copies so the shapes
# stay a sensible size: more ink means more of the pattern, not fatter shapes.
# layout() then corrects any small error with a uniform scale and checks the rules.

STANDARD_MM2 = TARGET_MM2 - CHECK_W * CHECK_H  # design area per ink on a standard page


def _chevrons(area):
    amp, half, gap = 8.0, 20.0, 4.0
    n = max(1, math.ceil(area / (WIDTH_MM * 11.0)))  # bands per ink, at most 11 mm thick
    a = area / n
    t = max(7.0, a / WIDTH_MM)
    length = a / t  # the band is a sheared strip, so its area is t * length

    def zig(x):
        u = x / half
        f = u - math.floor(u)
        return amp * (f if math.floor(u) % 2 == 0 else 1 - f)

    xs = [i * half for i in range(int(length // half) + 1)]
    if xs[-1] < length:
        xs.append(length)
    shapes = []
    for band in range(4 * n):
        y0 = band * (t + gap)
        top = [(x, y0 + zig(x)) for x in xs]
        shapes.append(((C, M, Y, K)[band % 4], [top + [(x, y + t) for x, y in reversed(top)]]))
    return shapes, t * math.cos(math.atan(amp / half))


def _ribbons(area):
    w, amp, period = 8.59, 5.0, 50.0
    m = max(1, math.ceil(area / (w * 150.0)))  # ribbons per ink, at most 150 mm long
    height = area / (m * w)
    n = 4 * m
    step = min(25.0, (WIDTH_MM - w - 2 * amp) / max(1, n - 1))
    steps = max(20, int(height))
    shapes = []
    for i in range(n):
        cx = (i + 0.5) * step
        pts = [(height * k / steps, amp * math.sin(2 * math.pi * height * k / steps / period)) for k in range(steps + 1)]
        left = [(cx - w / 2 + d, y) for y, d in pts]
        right = [(cx + w / 2 + d, y) for y, d in reversed(pts)]
        shapes.append(((C, M, Y, K)[i % 4], [left + right]))
    return shapes, w * math.cos(math.atan(amp * 2 * math.pi / period))


def _target(area):
    gap = 1.5
    shapes, widths, r_in = [], [], 0.0
    for ink in (Y, M, C, K):  # centre outwards; equal areas, so outer rings are thinner
        r_out = math.sqrt(r_in**2 + area / math.pi)
        shapes.append((ink, _disc(0, 0, r_out) if r_in == 0 else _annulus(0, 0, r_in, r_out)))
        widths.append(r_out - r_in if r_in else 2 * r_out)
        r_in = r_out + gap
    return shapes, min(widths)


def _sunburst(area):
    ri, n, gap_deg = 18.0, 16, 1.5
    span = math.radians(360 / n - gap_deg)
    ro = math.sqrt(ri**2 + area / (n / 4 * span / 2))
    shapes = []
    for i in range(n):
        a0 = math.radians(i * 360 / n - 90 + gap_deg / 2)
        shapes.append(((C, M, Y, K)[i % 4], _sector(0, 0, ri, ro, a0, a0 + span)))
    return shapes, min(2 * ri * math.sin(span / 2), ro - ri)


def _pinwheels(area):
    a, b, inset, step = 32.0, 17.9, 0.75, 62.0
    slots = ((0, 0, a, b), (a, 0, b, a), (b, a, a, b), (0, b, b, a))  # top, right, bottom, left
    each = (a - 2 * inset) * (b - 2 * inset)  # one blade of each ink per pinwheel
    count = max(1, round(area / each))
    if count > 3:
        count = 3 * round(count / 3)  # full rows of three
    shapes = []
    for p in range(count):
        ox, oy = (p % 3) * step, (p // 3) * step
        for k, (x, y, w, h) in enumerate(slots):
            shapes.append(((k + p) % 4, _rect(ox + x + inset, oy + y + inset, w - 2 * inset, h - 2 * inset)))
    return shapes, b - 2 * inset


def _honeycomb(area):
    r_cell, r = 11.0, 10.3
    per_row = 2 * 3 * math.sqrt(3) / 2 * r**2  # eight hexagons a row, two of each ink
    rows = max(1, round(area / per_row))
    shapes = []
    for col in range(8):
        for row in range(rows):
            cx = col * 1.5 * r_cell
            cy = row * math.sqrt(3) * r_cell + (math.sqrt(3) / 2 * r_cell if col % 2 else 0)
            hexagon = [(cx + r * math.cos(math.pi / 3 * k), cy + r * math.sin(math.pi / 3 * k)) for k in range(6)]
            shapes.append(((col + 2 * row) % 4, [hexagon]))
    return shapes, math.sqrt(3) * r


def _truchet(area):
    cell, r, inset, cols = 18.0, 16.5, 0.75, 8
    rows = max(1, round(area / (2 * math.pi * r**2 / 4)))  # two quarter discs of each ink a row
    rng = random.Random(7)  # fixed seed: the same pattern every time
    inks = [C, M, Y, K] * (cols * rows // 4)
    rng.shuffle(inks)
    rr = r * math.sqrt(math.pi / (60 * math.sin(math.pi / 60)))  # area-exact for 30 segments
    shapes = []
    for i in range(cols * rows):
        col, row = i % cols, i // cols
        corner = rng.randrange(4)
        cx = col * cell + (inset if corner in (0, 3) else cell - inset)
        cy = row * cell + (inset if corner in (0, 1) else cell - inset)
        start = corner * math.pi / 2
        shapes.append((inks[i], [[(cx, cy)] + _arc(cx, cy, rr, start, start + math.pi / 2, 30)]))
    return shapes, r


def _blocks(area):
    gap, min_h = 2.5, 6.5
    widths = (70.0, 25.0, 55.0, 40.0)
    orders = ((0, 1, 2, 3), (2, 0, 3, 1), (1, 3, 0, 2), (3, 2, 1, 0))
    cycles = max(1, math.ceil(area / ((sum(widths) - 4 * gap) * 12.0)))  # rows at most 12 mm tall
    # Each ink gets each block size once per cycle of four rows, so the inks always balance.
    h = area / ((sum(widths) - 4 * gap) * cycles)
    scale = 1.0
    if h < min_h:  # too little ink for full-width rows: keep the height, shorten the blocks
        h = min_h
        scale = (area / (min_h * cycles) + 4 * gap) / sum(widths)
    shapes = []
    for row in range(4 * cycles):
        order = orders[row % 4]
        x = 0.0
        for ink in order:
            w = widths[(ink + row) % 4] * scale
            shapes.append((ink, _rect(x, row * (h + gap), w - gap, h)))
            x += w
    return shapes, min(h, min(widths) * scale - gap)


def _dots(area):
    r, step = 8.27, 22.0
    rows = max(1, round(area / (2 * math.pi * r**2)))  # eight dots a row, two of each ink
    shapes = []
    for row in range(rows):
        for col in range(8):
            cx = col * step + (step / 2 if row % 2 else 0)
            shapes.append(((col + row) % 4, _disc(cx, row * step * 0.87, r)))
    return shapes, 2 * r


def _arches(area):
    gap = 2.0
    copies = max(1, math.ceil(area / 2200.0))  # bigger amounts stack a second set of arches
    a = area / copies
    best = None
    for start in (25.0, 18.0, 12.0, 6.0):  # a smaller opening makes thicker rings
        shapes, widths, r_in = [], [], start
        for ink in (K, Y, M, C):  # inside outwards
            r_out = math.sqrt(r_in**2 + 2 * a / math.pi)
            ro, ri = _poly_r(r_out), _poly_r(r_in)
            shapes.append((ink, [_arc(0, 0, ro, math.pi, 2 * math.pi, 90) + _arc(0, 0, ri, 2 * math.pi, math.pi, 90)]))
            widths.append(r_out - r_in)
            r_in = r_out + gap
        best = (shapes, min(widths), r_in - gap)
        if min(widths) >= MIN_WIDTH_MM:
            break
    shapes, narrowest, radius = best
    out = []
    for c in range(copies):
        dy = c * (radius + 6.0)
        out += [(ink, [[(x, y + dy) for x, y in ring] for ring in rings]) for ink, rings in shapes]
    return out, narrowest


BARS = "bars"


@dataclass(frozen=True)
class Design:
    id: str
    label: str
    note: str
    build: Callable[[float], tuple[list[Shape], float]] | None


CATALOGUE: tuple[Design, ...] = (
    Design(BARS, "Plain bars", "Four solid bands, the classic test page.", None),
    Design("chevrons", "Chevrons", "Four zigzag bands, one per ink.", _chevrons),
    Design("ribbons", "Ribbons", "Eight wavy ribbons running down the page.", _ribbons),
    Design("target", "Target", "Equal-area rings around a yellow centre.", _target),
    Design("sunburst", "Sunburst", "Sixteen ray segments around an open centre.", _sunburst),
    Design("pinwheels", "Pinwheels", "Three pinwheels; the inks move round one place in each.", _pinwheels),
    Design("honeycomb", "Honeycomb", "Twenty-four hexagons in diagonal runs.", _honeycomb),
    Design("truchet", "Truchet tiles", "Quarter circles in a tile pattern.", _truchet),
    Design("blocks", "Blocks", "Colour blocks; each ink gets each size once.", _blocks),
    Design("dots", "Dots", "Thirty-two staggered dots.", _dots),
    Design("arches", "Arches", "Nested arches of equal area.", _arches),
)
BY_ID = {d.id: d for d in CATALOGUE}
DESIGN_IDS = tuple(d.id for d in CATALOGUE)
PATTERN_IDS = tuple(i for i in DESIGN_IDS if i != BARS)
DEFAULT_DESIGNS = PATTERN_IDS


# ------------------------------------------------------------------ layout

@dataclass(frozen=True)
class Layout:
    shapes: tuple[Shape, ...]
    height: float  # mm, design plus check strip
    narrowest: float  # mm

    def ink_areas(self) -> list[float]:
        out = [0.0] * 4
        for ink, rings in self.shapes:
            out[ink] += shape_area(rings)
        return out


def _transform(shapes, k, dx, dy):
    return [(ink, [[(x * k + dx, y * k + dy) for x, y in ring] for ring in rings]) for ink, rings in shapes]


@lru_cache(maxsize=None)
def layout(design_id: str, ink_mm2: float = TARGET_MM2, logo: tuple[float, ...] = (0.0, 0.0, 0.0, 0.0)) -> Layout | None:
    """The design for this much of each ink, centred in WIDTH_MM, with the check strip below.

    ``logo`` is the ink the page's logo already uses; it comes off the check strip blocks so
    each ink's total stays at ``ink_mm2``. Returns None when the design can't be drawn at
    this amount without breaking the rules (too thin or too wide); the page prints bars.
    """
    design = BY_ID[design_id]
    if design.build is None:
        raise ValueError(f"{design_id!r} is drawn by the page module, not as a layout")
    area = ink_mm2 - CHECK_W * CHECK_H
    shapes, narrowest = design.build(area)
    areas = [0.0] * 4
    for ink, rings in shapes:
        areas[ink] += shape_area(rings)
    k = math.sqrt(area / (sum(areas) / 4))
    shapes = _transform(shapes, k, 0, 0)
    xs = [x for _, rings in shapes for ring in rings for x, _ in ring]
    ys = [y for _, rings in shapes for ring in rings for _, y in ring]
    if narrowest * k < MIN_WIDTH_MM - 1e-6 or max(xs) - min(xs) > WIDTH_MM + 1e-6:
        return None
    shapes = _transform(shapes, 1, (WIDTH_MM - (max(xs) - min(xs))) / 2 - min(xs), -min(ys))
    check_y = max(ys) - min(ys) + CHECK_ABOVE
    for ink in range(4):
        w = CHECK_W - logo[ink] / CHECK_H
        shapes.append((ink, _rect(ink * (CHECK_W + CHECK_GAP), check_y, w, CHECK_H)))
    return Layout(tuple(shapes), check_y + CHECK_H, narrowest * k)


def next_design(enabled: tuple[str, ...] | list[str], turn: int) -> str:
    """Which design to print on this turn of the rotation."""
    choices = [d for d in DESIGN_IDS if d in enabled] or [BARS]
    return choices[turn % len(choices)]


def svg_path(rings: list[Ring], dx: float = 0, dy: float = 0) -> str:
    return " ".join("M" + " L".join(f"{x + dx:.2f},{y + dy:.2f}" for x, y in ring) + " Z" for ring in rings)


def thumbnail_svg(design_id: str) -> str:
    """A small picture of the design on white, for the design checklist."""
    pad = 4.0
    if design_id == BARS:
        shapes = [(ink, _rect(0, ink * 11.5, WIDTH_MM, 10)) for ink in range(4)]
        height = 44.5
    else:
        lay = layout(design_id)
        assert lay is not None
        shapes, height = list(lay.shapes), lay.height
    w, h = WIDTH_MM + 2 * pad, height + 2 * pad
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.2f} {h:.2f}">',
        f'<rect width="{w:.2f}" height="{h:.2f}" fill="#fff"/>',
    ]
    for ink, rings in shapes:
        parts.append(f'<path d="{svg_path(rings, pad, pad)}" fill="{INK_HEX[ink]}" fill-rule="evenodd"/>')
    parts.append("</svg>")
    return "".join(parts)
