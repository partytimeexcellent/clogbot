from datetime import datetime

import pytest

from clogbot import logo
from clogbot.page import Media, band_height_mm, media_from_keyword, render_pdf, render_svg

LOGO_LAYERS = len(logo.shapes(0, 0))


@pytest.mark.parametrize(
    "keyword,w,h",
    [
        ("na_letter_8.5x11in", 215.9, 279.4),
        ("iso_a4_210x297mm", 210, 297),
        ("na_legal_8.5x14in", 215.9, 355.6),
        ("na_index-4x6_4x6in", 101.6, 152.4),
    ],
)
def test_media_keywords(keyword, w, h):
    m = media_from_keyword(keyword)
    assert m.width_mm == pytest.approx(w)
    assert m.height_mm == pytest.approx(h)


def test_unknown_media_keyword():
    with pytest.raises(ValueError):
        media_from_keyword("letter")


def test_pdf_is_well_formed_and_page_sized():
    pdf = render_pdf(media_from_keyword("na_letter_8.5x11in"), "strip", "Eco (test)", datetime(2026, 1, 2, 3, 4))
    assert pdf.startswith(b"%PDF-1.4") and pdf.rstrip().endswith(b"%%EOF")
    assert b"/MediaBox [0 0 612 792]" in pdf
    assert b"(Eco \\(test\\)) Tj" in pdf and b"(2026-01-02 03:04  \xb7  Standard ink) Tj" in pdf
    # the logo's layers, then four filled bands, one per ink
    assert pdf.count(b" f*") == LOGO_LAYERS + 4
    # xref offsets point at the objects
    xref = int(pdf.rsplit(b"startxref\n", 1)[1].split(b"\n")[0])
    assert pdf[xref : xref + 4] == b"xref"
    for line in pdf[xref:].split(b"\n")[3:8]:
        offset = int(line.split()[0])
        assert pdf[offset:].split(b" ", 1)[0].isdigit()


def test_full_page_bands_shrink_to_fit_small_paper():
    media = Media("na_index-4x6_4x6in", 101.6, 152.4)
    assert band_height_mm(media, "full") < 40
    assert band_height_mm(media_from_keyword("na_letter_8.5x11in"), "full") == 40
    pdf = render_pdf(media, "full", "x", datetime(2026, 1, 1))
    bottom_margin_pt = 3 / (25.4 / 72)
    for line in pdf.split(b"\n"):
        if line.endswith(b" f*"):
            nums = [float(t) for t in line.split() if t.replace(b".", b"").replace(b"-", b"").isdigit()][3:]
            assert min(nums[1::2]) >= bottom_margin_pt


def test_svg_escapes_names():
    svg = render_svg(media_from_keyword("iso_a4_210x297mm"), "strip", "<Eco & Co>", datetime(2026, 1, 1))
    assert "&lt;Eco &amp; Co&gt;" in svg
    assert svg.count("<rect") == 1 and svg.count("<path") == LOGO_LAYERS + 4  # background, logo, 4 bands


# ------------------------------------------------------------------ designs

import pytest  # noqa: E402

from clogbot import designs  # noqa: E402
from clogbot.page import resolve_design  # noqa: E402


from clogbot.page import INK_MM2, _page_shapes  # noqa: E402

LETTER, A4 = media_from_keyword("na_letter_8.5x11in"), media_from_keyword("iso_a4_210x297mm")
# Where a design can't follow the rules at a level (too thin or too wide), it prints bars.
UNAVAILABLE = {("target", "light")}


@pytest.mark.parametrize("level", ["light", "standard", "heavy"])
@pytest.mark.parametrize("design_id", designs.PATTERN_IDS)
def test_designs_follow_the_rules_at_every_level(design_id, level):
    lay = designs.layout(design_id, INK_MM2[level])
    if (design_id, level) in UNAVAILABLE:
        assert lay is None
        return
    for area in lay.ink_areas():
        assert area == pytest.approx(INK_MM2[level], abs=0.5)
    assert lay.narrowest >= designs.MIN_WIDTH_MM
    xs = [x for _, rings in lay.shapes for ring in rings for x, _ in ring]
    assert min(xs) >= -1e-6 and max(xs) <= designs.WIDTH_MM + 1e-6
    for media in (LETTER, A4):
        assert resolve_design(media, level, design_id) == design_id


@pytest.mark.parametrize("level", ["light", "standard", "heavy", "full"])
@pytest.mark.parametrize("design_id", designs.DESIGN_IDS)
def test_whole_page_uses_the_levels_ink_logo_included(design_id, level):
    for media in (LETTER, A4):
        design = resolve_design(media, level, design_id)
        _logo, _label, shapes = _page_shapes(media, level, design)
        totals = list(logo.ink_mm2())
        for ink, rings in shapes:
            totals[ink] += designs.shape_area(rings)
        for total in totals:
            assert total == pytest.approx(INK_MM2[level], abs=0.5)


def test_more_ink_means_more_pattern_not_bigger_shapes():
    light, heavy = designs.layout("dots", INK_MM2["light"]), designs.layout("dots", INK_MM2["heavy"])
    assert len(heavy.shapes) > 3 * len(light.shapes) // 2
    assert heavy.narrowest == pytest.approx(light.narrowest, rel=0.15)


def test_logo_ink_matches_a_fresh_measurement():
    coarse = logo.measure(0.05)
    for a, b in zip(coarse, logo.ink_mm2()):
        assert a == pytest.approx(b, abs=0.4, rel=0.02)
    c, m, y, k = logo.ink_mm2()
    assert k > 50 and 0 < c < 10 and 0 < m < 10 and 0 < y < 10


def test_old_strip_name_still_works():
    assert resolve_design(A4, "strip", "dots") == "dots"
    assert band_height_mm(A4, "strip") == band_height_mm(A4, "standard") == 10


def test_design_falls_back_to_bars_on_small_paper_or_full_page():
    small = Media("na_index-4x6_4x6in", 101.6, 152.4)
    assert resolve_design(small, "standard", "dots") == designs.BARS
    assert resolve_design(A4, "full", "dots") == designs.BARS
    assert resolve_design(A4, "standard", "nonsense") == designs.BARS
    assert resolve_design(A4, "light", "target") == designs.BARS


def test_design_pdf_and_svg_name_the_design():
    media = media_from_keyword("na_letter_8.5x11in")
    pdf = render_pdf(media, "standard", "Eco", datetime(2026, 1, 2, 3, 4), "honeycomb")
    assert b"Honeycomb" in pdf and pdf.count(b" f*") == LOGO_LAYERS + 24 + 4
    svg = render_svg(media, "heavy", "Eco", datetime(2026, 1, 2, 3, 4), "target")
    assert "Target" in svg and "Heavy ink" in svg and svg.count("<path") == LOGO_LAYERS + 8


def test_rotation_follows_the_enabled_list():
    enabled = ["dots", "bars", "chevrons"]  # order given doesn't matter; catalogue order does
    assert [designs.next_design(enabled, t) for t in range(4)] == ["bars", "chevrons", "dots", "bars"]
    assert designs.next_design([], 3) == designs.BARS
