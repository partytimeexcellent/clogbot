"""The ClogBot logo (printer-bot icon and pixel wordmark) for printed test pages.

The shapes come from docs/images/clogbot-logo.svg. They are painted in order, with white
shapes covering parts of the black ones, and printed in the four pure inks, so the logo's
ink is known exactly and can be taken off the rest of the page (see page.py).
"""

from __future__ import annotations

import math
import re
from functools import lru_cache

from .designs import C, K, M, Y

HEIGHT_MM = 10.0  # printed height of the logo
WHITE = None  # paper: covers ink painted earlier, uses none itself

_BOX = (111.0, 89.0, 2327.0, 658.0)  # logo bounds in SVG units: x0, y0, x1, y1

_PATHS: tuple[tuple[int | None, str], ...] = (
    (K, "M 246 226 L 257 132 C 260 106 280 89 308 89 L 536 89 C 565 89 586 106 590 132 L 599 229 Z"),
    (WHITE, "M 275 227 L 286 136 C 288 123 296 115 311 115 L 536 115 C 550 115 559 123 561 136 L 570 227 Z"),
    (K, "M 151 490 L 237 490 L 237 535 C 237 561 220 579 194 579 C 169 579 151 563 151 539 Z "
        "M 606 490 L 691 490 L 691 539 C 691 562 674 579 651 579 C 623 579 606 561 606 535 Z"),
    (K, "M 250 193 L 592 193 C 632 194 660 212 686 242 L 709 269 C 723 287 729 307 729 340 L 729 462 "
        "C 729 510 691 545 644 545 L 196 545 C 149 545 111 508 111 462 L 111 343 C 111 309 117 289 131 270 "
        "L 155 242 C 183 211 212 194 250 193 Z"),
    (WHITE, "M 226 249 L 614 249 C 663 249 703 288 703 337 L 703 459 C 703 492 677 518 644 518 L 196 518 "
            "C 163 518 137 492 137 459 L 137 337 C 137 288 177 249 226 249 Z"),
    (K, "rect 209 278 423 122 61"),
    (C, "circle 326 341 31.5"),
    (M, "circle 517 341 31.5"),
    (K, "rect 217 424 408 58 29"),
    (K, "M 271 431 L 572 431 Q 581 431 585 442 L 640 641 Q 645 658 626 658 L 217 658 Q 198 658 204 641 "
        "L 259 442 Q 262 431 271 431 Z"),
    (WHITE, "M 277 449 L 568 449 L 615 633 L 229 633 Z"),
    (C, "rect 299 471 245 35 17.5"),
    (M, "rect 288 519 267 37 18.5"),
    (Y, "rect 277 570 290 39 19.5"),
    # Wordmark, "ClogBot" in pixel letters.
    (K, "M 779 297 L 803 297 L 803 272 L 827 272 L 827 247 L 995 247 L 995 322 L 851 322 L 851 422 L 995 422 "
        "L 995 497 L 827 497 L 827 472 L 803 472 L 803 447 L 779 447 Z"),
    (K, "M 1021 247 L 1093 247 L 1093 447 L 1141 447 L 1141 497 L 1069 497 L 1069 472 L 1045 472 L 1045 447 "
        "L 1021 447 Z"),
    (K, "M 1167 347 L 1191 347 L 1191 322 L 1215 322 L 1215 297 L 1335 297 L 1335 322 L 1359 322 L 1359 347 "
        "L 1383 347 L 1383 447 L 1359 447 L 1359 472 L 1335 472 L 1335 497 L 1215 497 L 1215 472 L 1191 472 "
        "L 1191 447 L 1167 447 Z M 1239 347 L 1239 447 L 1311 447 L 1311 347 Z"),
    (K, "M 1409 347 L 1433 347 L 1433 322 L 1457 322 L 1457 297 L 1625 297 L 1625 522 L 1601 522 L 1601 547 "
        "L 1577 547 L 1577 572 L 1433 572 L 1433 522 L 1553 522 L 1553 472 L 1457 472 L 1457 447 L 1433 447 "
        "L 1433 422 L 1409 422 Z M 1481 347 L 1481 422 L 1553 422 L 1553 347 Z"),
    (K, "M 1651 247 L 1819 247 L 1819 272 L 1843 272 L 1843 297 L 1867 297 L 1867 347 L 1843 347 L 1843 372 "
        "L 1867 372 L 1867 397 L 1891 397 L 1891 447 L 1867 447 L 1867 472 L 1843 472 L 1843 497 L 1651 497 Z "
        "M 1723 297 L 1723 347 L 1795 347 L 1795 297 Z M 1723 397 L 1723 447 L 1819 447 L 1819 397 Z"),
    (K, "M 1917 347 L 1941 347 L 1941 322 L 1965 322 L 1965 297 L 2085 297 L 2085 322 L 2109 322 L 2109 347 "
        "L 2133 347 L 2133 447 L 2109 447 L 2109 472 L 2085 472 L 2085 497 L 1965 497 L 1965 472 L 1941 472 "
        "L 1941 447 L 1917 447 Z M 1989 347 L 1989 447 L 2061 447 L 2061 347 Z"),
    (K, "M 2159 322 L 2183 322 L 2183 272 L 2255 272 L 2255 322 L 2327 322 L 2327 372 L 2255 372 L 2255 447 "
        "L 2327 447 L 2327 497 L 2207 497 L 2207 472 L 2183 472 L 2183 372 L 2159 372 Z"),
)

Ring = list[tuple[float, float]]
_SEG = 12  # straight segments per curve


def _parse(d: str) -> list[Ring]:
    tok = re.findall(r"[A-Za-z]+|-?\d+(?:\.\d+)?", d)
    if tok[0] == "rect":
        x, y, w, h, r = map(float, tok[1:])
        ring: Ring = []
        for cx, cy, a0 in ((x + w - r, y + r, -90), (x + w - r, y + h - r, 0), (x + r, y + h - r, 90), (x + r, y + r, 180)):
            ring += [(cx + r * math.cos(math.radians(a0 + 90 * i / _SEG)), cy + r * math.sin(math.radians(a0 + 90 * i / _SEG)))
                     for i in range(_SEG + 1)]
        return [ring]
    if tok[0] == "circle":
        cx, cy, r = map(float, tok[1:])
        return [[(cx + r * math.cos(2 * math.pi * i / 48), cy + r * math.sin(2 * math.pi * i / 48)) for i in range(48)]]
    rings: list[Ring] = []
    i, cur = 0, (0.0, 0.0)
    while i < len(tok):
        op = tok[i]
        nums = []
        i += 1
        while i < len(tok) and not tok[i].isalpha():
            nums.append(float(tok[i]))
            i += 1
        if op == "M":
            cur = (nums[0], nums[1])
            rings.append([cur])
        elif op == "L":
            cur = (nums[0], nums[1])
            rings[-1].append(cur)
        elif op in ("C", "Q"):
            pts = [cur] + [(nums[j], nums[j + 1]) for j in range(0, len(nums), 2)]
            for s in range(1, _SEG + 1):
                t = s / _SEG
                layer = pts
                while len(layer) > 1:  # de Casteljau
                    layer = [((1 - t) * a[0] + t * b[0], (1 - t) * a[1] + t * b[1]) for a, b in zip(layer, layer[1:])]
                rings[-1].append(layer[0])
            cur = pts[-1]
    return rings


_LAYERS = tuple((ink, _parse(d)) for ink, d in _PATHS)
WIDTH_MM = HEIGHT_MM * (_BOX[2] - _BOX[0]) / (_BOX[3] - _BOX[1])


def shapes(x_mm: float, y_mm: float) -> list[tuple[int | None, list[Ring]]]:
    """The logo's layers in paint order, with its top-left corner at (x_mm, y_mm)."""
    k = HEIGHT_MM / (_BOX[3] - _BOX[1])
    return [
        (ink, [[(x_mm + (x - _BOX[0]) * k, y_mm + (y - _BOX[1]) * k) for x, y in ring] for ring in rings])
        for ink, rings in _LAYERS
    ]


def measure(step_mm: float) -> tuple[float, float, float, float]:
    """Each ink's visible area in mm2, found by painting the layers on a grid of this size."""
    layers = shapes(0, 0)
    totals = [0.0, 0.0, 0.0, 0.0]
    cols = int(WIDTH_MM / step_mm) + 2
    for row in range(int(HEIGHT_MM / step_mm) + 1):
        y = (row + 0.5) * step_mm
        paint: list[int | None] = [None] * cols
        for ink, rings in layers:
            xs = []
            for ring in rings:
                for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
                    if (y1 <= y) != (y2 <= y):
                        xs.append(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
            xs.sort()
            for a, b in zip(xs[::2], xs[1::2]):  # even-odd fill
                c0, c1 = max(0, round(a / step_mm)), min(cols, round(b / step_mm))
                paint[c0:c1] = [ink] * (c1 - c0)
        for ink in paint:
            if ink is not None:
                totals[ink] += step_mm * step_mm
    return tuple(totals)  # type: ignore[return-value]


@lru_cache(maxsize=1)
def ink_mm2() -> tuple[float, float, float, float]:
    """The logo's ink per colour (C, M, Y, K) in mm2, measured once on a 0.01 mm grid."""
    return measure(0.01)
