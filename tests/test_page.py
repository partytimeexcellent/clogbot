from datetime import datetime

import pytest

from clogbot.page import Media, band_height_mm, media_from_keyword, render_pdf, render_svg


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
    assert b"(ClogBot  Eco \\(test\\)  2026-01-02 03:04)" in pdf
    # four filled bands, one per ink
    assert pdf.count(b" re f") == 4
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
        if line.endswith(b" re f"):
            y = float(line.split()[5])
            assert y >= bottom_margin_pt


def test_svg_escapes_names():
    svg = render_svg(media_from_keyword("iso_a4_210x297mm"), "strip", "<Eco & Co>", datetime(2026, 1, 1))
    assert "&lt;Eco &amp; Co&gt;" in svg
    assert svg.count("<rect") == 5  # background + 4 bands
