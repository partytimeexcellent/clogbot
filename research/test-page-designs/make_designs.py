"""Ten decorative test-page designs that put down the same ink as today's strip page.

Rules each design follows:
  * Only pure cyan, magenta, yellow and black, at full strength.
  * Each colour covers the same area: 2000 mm2 in total, the same as one of today's
    10 mm x 200 mm bands. That is split into a 47 x 6 mm block in the solid check strip
    plus the rest in the design.
  * Shapes don't overlap, and the narrowest part of any shape is at least 5 mm
    (corners aside), so every nozzle in the head fires.

Run:  python3 research/test-page-designs/make_designs.py
Writes gallery.html next to this file. Standard library only.
"""

from __future__ import annotations

import math
import random
from pathlib import Path

WIDTH = 200.0  # mm, printable width the designs are laid out in
TARGET = 2000.0  # mm2 of each ink per page (today's strip page band: 200 x 10 mm)
CHECK_W, CHECK_H, CHECK_GAP = 47.0, 6.0, 4.0
DESIGN_TARGET = TARGET - CHECK_W * CHECK_H  # 1718 mm2 per colour in the design itself
MIN_WIDTH = 5.0
LABEL_H, GAP_BELOW = 6.0, 6.0

INKS = ("#00ffff", "#ff00ff", "#ffff00", "#000000")
NAMES = ("C", "M", "Y", "K")
C, M, Y, K = range(4)


# --------------------------------------------------------------------- geometry

def ring_area(ring):
    s = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        s += x1 * y2 - x2 * y1
    return abs(s) / 2


def shape_area(rings):
    """First ring is the outline, any others are holes."""
    return ring_area(rings[0]) - sum(ring_area(r) for r in rings[1:])


def rect(x, y, w, h):
    return [[(x, y), (x + w, y), (x + w, y + h), (x, y + h)]]


def arc(cx, cy, r, a0, a1, n):
    return [(cx + r * math.cos(a0 + (a1 - a0) * i / n), cy + r * math.sin(a0 + (a1 - a0) * i / n)) for i in range(n + 1)]


def circle_r(r, n=180):
    """Radius whose n-gon has the area of a true circle of radius r (keeps areas exact)."""
    return r * math.sqrt(math.pi / (n / 2 * math.sin(2 * math.pi / n)))


def disc(cx, cy, r, n=180):
    r = circle_r(r, n)
    return [arc(cx, cy, r, 0, 2 * math.pi, n)[:-1]]


def annulus(cx, cy, ri, ro, n=180):
    return [disc(cx, cy, ro, n)[0], disc(cx, cy, ri, n)[0]]


def sector(cx, cy, ri, ro, a0, a1, n=40):
    return [arc(cx, cy, ro, a0, a1, n) + arc(cx, cy, ri, a1, a0, n)]


# --------------------------------------------------------------------- designs
# Each returns (shapes, min_width_mm, note). shapes: list of (ink, rings).

def chevrons():
    t, amp, half, gap = 8.59, 8.0, 20.0, 4.0
    shapes = []
    for band, ink in enumerate((C, M, Y, K)):
        y0 = band * (t + gap)
        top = [(i * half, y0 + (amp if i % 2 else 0)) for i in range(int(WIDTH / half) + 1)]
        bottom = [(x, y + t) for x, y in reversed(top)]
        shapes.append((ink, [top + bottom]))
    return shapes, t * math.cos(math.atan(amp / half)), "Four zigzag bands, one per ink."


def ribbons():
    w, amp, period, height, n = 8.59, 5.0, 50.0, 100.0, 8
    shapes = []
    for i in range(n):
        cx = (i + 0.5) * WIDTH / n
        ys = [height * k / 100 for k in range(101)]
        wave = [amp * math.sin(2 * math.pi * y / period) for y in ys]
        left = [(cx - w / 2 + d, y) for y, d in zip(ys, wave)]
        right = [(cx + w / 2 + d, y) for y, d in reversed(list(zip(ys, wave)))]
        shapes.append(((C, M, Y, K)[i % 4], [left + right]))
    slope = amp * 2 * math.pi / period
    return shapes, w * math.cos(math.atan(slope)), "Eight wavy ribbons running down the page, two per ink."


def target():
    gap, a = 1.5, DESIGN_TARGET
    cx = cy = 0.0
    shapes, widths = [], []
    r_in = 0.0
    for ink in (Y, M, C, K):  # centre outwards
        r_out = math.sqrt(r_in**2 + a / math.pi)
        shapes.append((ink, disc(cx, cy, r_out) if r_in == 0 else annulus(cx, cy, r_in, r_out)))
        widths.append(r_out - r_in if r_in else 2 * r_out)
        r_in = r_out + gap
    return shapes, min(widths), "Equal-area rings, so the outer rings are thinner but hold the same ink."


def sunburst():
    ri, n, gap_deg = 18.0, 16, 1.5
    span = math.radians(360 / n - gap_deg)
    ro = math.sqrt(ri**2 + DESIGN_TARGET / (n / 4 * span / 2))
    shapes = []
    for i in range(n):
        a0 = math.radians(i * 360 / n - 90) + math.radians(gap_deg) / 2
        shapes.append(((C, M, Y, K)[i % 4], sector(0, 0, ri, ro, a0, a0 + span)))
    chord = 2 * ri * math.sin(span / 2)
    return shapes, min(chord, ro - ri), "Sixteen ray segments around an open centre."


def pinwheels():
    a, b, inset, step = 32.0, 17.9, 0.75, 62.0
    slots = [(0, 0, a, b), (a, 0, b, a), (b, a, a, b), (0, b, b, a)]  # top, right, bottom, left
    shapes = []
    for p in range(3):
        ox = p * step
        for k, (x, y, w, h) in enumerate(slots):
            ink = (k + p) % 4
            shapes.append((ink, rect(ox + x + inset, y + inset, w - 2 * inset, h - 2 * inset)))
    return shapes, b - 2 * inset, "Three pinwheels; the inks rotate one place in each."


def honeycomb():
    r_cell, r = 11.0, 10.3
    cols, rows = 8, 3
    shapes = []
    for col in range(cols):
        for row in range(rows):
            cx = col * 1.5 * r_cell
            cy = row * math.sqrt(3) * r_cell + (math.sqrt(3) / 2 * r_cell if col % 2 else 0)
            hexagon = [(cx + r * math.cos(math.pi / 3 * k), cy + r * math.sin(math.pi / 3 * k)) for k in range(6)]
            shapes.append(((col + 2 * row) % 4, [hexagon]))
    return shapes, math.sqrt(3) * r, "Twenty-four hexagons, six per ink, in diagonal runs."


def truchet():
    cell, r, inset, cols, rows = 18.0, 16.5, 0.75, 8, 4
    rng = random.Random(7)
    inks = [C, M, Y, K] * (cols * rows // 4)
    rng.shuffle(inks)
    shapes = []
    for i in range(cols * rows):
        col, row = i % cols, i // cols
        corner = rng.randrange(4)
        x0, y0 = col * cell, row * cell
        cx = x0 + (inset if corner in (0, 3) else cell - inset)
        cy = y0 + (inset if corner in (0, 1) else cell - inset)
        start = (0, 0.5, 1, 1.5)[corner] * math.pi  # quarter that points into the cell
        rr = r * math.sqrt(math.pi / (60 * math.sin(math.pi / 60)))  # area-exact for 30 segments over 90 degrees
        quarter = [(cx, cy)] + arc(cx, cy, rr, start, start + math.pi / 2, 30)
        shapes.append((inks[i], [quarter]))
    return shapes, r, "Quarter circles in a random tile pattern (same seed every print)."


def blocks():
    h, gap = 9.04, 2.5
    widths = (70.0, 25.0, 55.0, 40.0)
    orders = ((0, 1, 2, 3), (2, 0, 3, 1), (1, 3, 0, 2), (3, 2, 1, 0))
    shapes = []
    for row, order in enumerate(orders):
        x = 0.0
        for ink in order:
            w = widths[(ink + row) % 4]  # each ink gets each width once
            shapes.append((ink, rect(x, row * (h + gap), w - gap, h)))
            x += w
    return shapes, h, "Colour blocks; every ink gets each block size exactly once."


def dots():
    r, step, cols, rows = 8.27, 22.0, 8, 4
    shapes = []
    for row in range(rows):
        for col in range(cols):
            cx = col * step + (step / 2 if row % 2 else 0)
            shapes.append(((col + row) % 4, disc(cx, row * step * 0.87, r)))
    return shapes, 2 * r, "Thirty-two staggered dots, eight per ink."


def arches():
    r_in, gap = 25.0, 2.0
    shapes, widths = [], []
    for ink in (K, Y, M, C):  # inside outwards
        r_out = math.sqrt(r_in**2 + 2 * DESIGN_TARGET / math.pi)
        ro, ri = circle_r(r_out, 180), circle_r(r_in, 180)
        outline = arc(0, 0, ro, math.pi, 2 * math.pi, 90) + arc(0, 0, ri, 2 * math.pi, math.pi, 90)
        shapes.append((ink, [outline]))
        widths.append(r_out - r_in)
        r_in = r_out + gap
    return shapes, min(widths), "Nested arches of equal area."


DESIGNS = [
    ("Chevrons", chevrons),
    ("Ribbons", ribbons),
    ("Target", target),
    ("Sunburst", sunburst),
    ("Pinwheels", pinwheels),
    ("Honeycomb", honeycomb),
    ("Truchet tiles", truchet),
    ("Blocks", blocks),
    ("Dots", dots),
    ("Arches", arches),
]


# --------------------------------------------------------------------- layout and checks

def transform(shapes, k, dx, dy):
    return [(ink, [[(x * k + dx, y * k + dy) for x, y in ring] for ring in rings]) for ink, rings in shapes]


def bbox(shapes):
    xs = [x for _, rings in shapes for ring in rings for x, _ in ring]
    ys = [y for _, rings in shapes for ring in rings for _, y in ring]
    return min(xs), min(ys), max(xs), max(ys)


def ink_areas(shapes):
    out = [0.0] * 4
    for ink, rings in shapes:
        out[ink] += shape_area(rings)
    return out


def raster_check(shapes, height, px_per_mm=2):
    """Paint each shape on a grid; count pixels painted twice (overlaps) and per-ink pixels."""
    w_px, h_px = int(WIDTH * px_per_mm) + 2, int(height * px_per_mm) + 2
    covered = bytearray(w_px * h_px)
    overlap = 0
    per_ink = [0] * 4
    for ink, rings in shapes:
        edges = [(a, b) for ring in rings for a, b in zip(ring, ring[1:] + ring[:1]) if a[1] != b[1]]
        ys = [p[1] for a, b in edges for p in (a, b)]
        for row in range(max(0, int(min(ys) * px_per_mm)), min(h_px, int(max(ys) * px_per_mm) + 1)):
            yc = (row + 0.5) / px_per_mm
            xs = sorted(
                a[0] + (yc - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
                for a, b in edges
                if (a[1] <= yc < b[1]) or (b[1] <= yc < a[1])
            )
            for x0, x1 in zip(xs[::2], xs[1::2]):
                c0 = max(0, int(x0 * px_per_mm + 0.5))
                c1 = min(w_px, int(x1 * px_per_mm + 0.5))
                if c1 <= c0:
                    continue
                base = row * w_px
                overlap += sum(covered[base + c0 : base + c1])
                covered[base + c0 : base + c1] = b"\x01" * (c1 - c0)
                per_ink[ink] += c1 - c0
    px_area = 1 / px_per_mm**2
    return overlap * px_area, [p * px_area for p in per_ink]


def build(name, fn):
    shapes, min_w, note = fn()
    areas = ink_areas(shapes)
    k = math.sqrt(DESIGN_TARGET / (sum(areas) / 4))  # fine-tune size so each ink hits its share
    shapes = transform(shapes, k, 0, 0)
    x0, y0, x1, y1 = bbox(shapes)
    if x1 - x0 > WIDTH + 1e-6:
        raise SystemExit(f"{name}: {x1 - x0:.1f} mm wide, more than {WIDTH}")
    shapes = transform(shapes, 1, (WIDTH - (x1 - x0)) / 2 - x0, LABEL_H - y0)
    design_h = y1 - y0
    check_y = LABEL_H + design_h + GAP_BELOW
    for i in range(4):
        shapes.append((i, rect(i * (CHECK_W + CHECK_GAP), check_y, CHECK_W, CHECK_H)))
    page_h = check_y + CHECK_H
    areas = ink_areas(shapes)
    overlap, raster = raster_check(shapes, page_h)
    return {
        "name": name,
        "note": note,
        "shapes": shapes,
        "height": page_h,
        "design_h": design_h,
        "areas": areas,
        "raster": raster,
        "overlap": overlap,
        "min_width": min_w * k,
        "check_y": check_y,
    }


# --------------------------------------------------------------------- output

def svg(d):
    pad = 4
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{-pad} {-pad} {WIDTH + 2 * pad} {d["height"] + 2 * pad:.2f}" '
        f'role="img" aria-label="{d["name"]} test page">',
        f'<rect x="{-pad}" y="{-pad}" width="{WIDTH + 2 * pad}" height="{d["height"] + 2 * pad:.2f}" fill="#fff"/>',
        f'<text x="0" y="3.2" font-family="Helvetica,Arial,sans-serif" font-size="3" fill="#000">'
        f'ClogBot  ·  {d["name"]}  ·  ET-2800  ·  2026-11-25 09:00</text>',
    ]
    for ink, rings in d["shapes"]:
        path = " ".join("M" + " L".join(f"{x:.2f},{y:.2f}" for x, y in ring) + " Z" for ring in rings)
        parts.append(f'<path d="{path}" fill="{INKS[ink]}" fill-rule="evenodd"/>')
    parts.append("</svg>")
    return "".join(parts)


def gallery(results):
    cards = []
    for i, d in enumerate(results, 1):
        stats = " ".join(
            f'<span><i style="background:{INKS[k]}"></i>{NAMES[k]} {d["areas"][k]:.0f}</span>' for k in range(4)
        )
        cards.append(
            f"""<article>
<div class="paper">{svg(d)}</div>
<h2>{i}. {d['name']}</h2>
<p>{d['note']}</p>
<p class="stats">{stats} <b>mm²</b></p>
<p class="meta">Narrowest part {d['min_width']:.1f} mm · design {d['design_h']:.0f} mm tall · overlaps {d['overlap']:.0f} mm²</p>
</article>"""
        )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ClogBot Page Designs</title>
<style>
:root {{ --bg:#f3f1ec; --fg:#1d1d1b; --muted:#66635c; --card:#fffdf8; --line:#dedad1; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#17181a; --fg:#ecebe7; --muted:#a3a19b; --card:#222326; --line:#34363a; }} }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--fg); font:15px/1.45 system-ui,-apple-system,sans-serif; }}
header, main {{ max-width:1180px; margin:0 auto; padding:0 16px; }}
header {{ padding-top:28px; }}
h1 {{ font-size:24px; margin:0 0 6px; }}
header p {{ color:var(--muted); margin:0 0 6px; max-width:780px; }}
main {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(330px,1fr)); gap:18px; padding-top:18px; padding-bottom:40px; }}
article {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px; }}
.paper {{ background:#fff; border-radius:6px; box-shadow:0 1px 3px rgba(0,0,0,.18); overflow:hidden; }}
.paper svg {{ display:block; width:100%; height:auto; }}
h2 {{ font-size:16px; margin:12px 0 2px; }}
article p {{ margin:2px 0; color:var(--muted); font-size:13.5px; }}
.stats span {{ display:inline-flex; align-items:center; gap:4px; margin-right:8px; color:var(--fg); font-variant-numeric:tabular-nums; }}
.stats i {{ width:11px; height:11px; border-radius:2px; display:inline-block; outline:1px solid var(--line); }}
.meta {{ font-variant-numeric:tabular-nums; }}
</style></head><body>
<header>
<h1>Test page designs</h1>
<p>Each page puts down {TARGET:.0f} mm² of every ink, the same as one of today's 10 × 200 mm bands. That is {DESIGN_TARGET:.0f} mm² in the design plus a {CHECK_W:.0f} × {CHECK_H:.0f} mm block in the solid check strip at the bottom, which is where to look for gaps and streaks.</p>
<p>Only full-strength C, M, Y and K are used. No shapes overlap, and nothing is narrower than {MIN_WIDTH:.0f} mm apart from corners. The numbers under each page are measured from the drawn shapes.</p>
</header>
<main>
{chr(10).join(cards)}
</main></body></html>
"""


def main():
    results = [build(name, fn) for name, fn in DESIGNS]
    for d in results:
        spread = max(d["areas"]) - min(d["areas"])
        raster_err = max(abs(a - r) / a for a, r in zip(d["areas"], d["raster"]))
        print(
            f"{d['name']:<14} inks " + " ".join(f"{a:7.1f}" for a in d["areas"])
            + f"  spread {spread:5.2f}  raster diff {raster_err * 100:4.1f}%"
            + f"  overlap {d['overlap']:4.1f}  narrowest {d['min_width']:5.2f}  height {d['height']:5.1f}"
        )
        assert spread < 1.0, d["name"]
        assert abs(sum(d["areas"]) / 4 - TARGET) < 1.0, d["name"]
        assert d["overlap"] < 2.0, d["name"]
        assert d["min_width"] >= MIN_WIDTH, d["name"]
    out = Path(__file__).with_name("gallery.html")
    out.write_text(gallery(results))
    print("wrote", out)


if __name__ == "__main__":
    main()
