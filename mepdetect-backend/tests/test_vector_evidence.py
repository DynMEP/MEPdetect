"""A vector sheet's own text and strokes veto detections that are text."""

from pathlib import Path

import fitz
import pytest

from vector_evidence import MIN_DRAWINGS, text_only

DPI = 144  # 2 px per point


def sheet(path: Path, rotate: int = 0, drawings: int = MIN_DRAWINGS) -> Path:
    """A page with a drawn symbol at (100, 100), the text '50' at (300, 100)
    and enough background line work to read as a vector sheet."""
    doc = fitz.open()
    page = doc.new_page(width=600, height=400)
    for i in range(drawings):
        x = 10 + (i % 50) * 11
        y = 300 + (i // 50) * 20
        page.draw_line((x, y), (x + 5, y))
    page.draw_circle((100, 100), 8)
    page.draw_line((92, 100), (108, 100))
    page.insert_text((290, 106), "50", fontsize=16)
    page.set_rotation(rotate)
    doc.save(str(path))
    return path


def box(page_box, rect, rotate):
    """Pixel box of an unrotated PDF rectangle, as the rendered image has it."""
    with fitz.open() as doc:
        page = doc.new_page(width=600, height=400)
        page.set_rotation(rotate)
        r = fitz.Rect(rect) * page.rotation_matrix
    s = DPI / 72.0
    return {"bbox": dict(x1=r.x0 * s, y1=r.y0 * s, x2=r.x1 * s, y2=r.y1 * s)}


@pytest.mark.parametrize("rotate", [0, 90, 270])
def test_text_is_dropped_and_the_drawn_symbol_kept(tmp_path, rotate):
    pdf = sheet(tmp_path / "s.pdf", rotate)
    symbol = box(None, (90, 90, 110, 110), rotate)
    text = box(None, (289, 92, 310, 108), rotate)
    assert text_only([symbol, text], pdf, 1, DPI) == [False, True]


def test_no_strokes_and_no_text_is_left_alone(tmp_path):
    pdf = sheet(tmp_path / "s.pdf")
    empty = box(None, (450, 50, 470, 70), 0)
    assert text_only([empty], pdf, 1, DPI) == [False]


def test_a_sparse_page_proves_nothing(tmp_path):
    pdf = sheet(tmp_path / "s.pdf", drawings=10)
    text = box(None, (289, 92, 310, 108), 0)
    assert text_only([text], pdf, 1, DPI) == [False]


def test_no_detections(tmp_path):
    assert text_only([], sheet(tmp_path / "s.pdf"), 1, DPI) == []


class _SeesSymbolAndText:
    """Reads the drawn symbol and the '50' as symbols, as v3.2 did on real sheets."""

    def __init__(self, rows):
        self.rows = rows

    def predict(self, source, **kwargs):
        from test_tile_merge import _Result
        return [_Result(self.rows)]


@pytest.mark.parametrize("with_source", [True, False])
def test_detect_drops_text_only_on_pdf_pages(tmp_path, with_source):
    import asyncio
    from test_tile_merge import make_engine

    pdf = sheet(tmp_path / "s.pdf")
    image = tmp_path / "s.png"
    with fitz.open(str(pdf)) as doc:
        doc[0].get_pixmap(matrix=fitz.Matrix(DPI / 72, DPI / 72)).save(str(image))
    s = DPI / 72
    rows = [[90 * s, 90 * s, 110 * s, 110 * s, 0.9, 0], [289 * s, 92 * s, 310 * s, 108 * s, 0.8, 0]]
    engine = make_engine(model=_SeesSymbolAndText(rows), tile_above=10_000)
    source = (pdf, 1) if with_source else None
    result = asyncio.run(engine.detect(image, save_annotated=False, source=source, dpi=DPI))
    assert result["total_detections"] == (1 if with_source else 2)
    assert result["rejected_as_text"] == (1 if with_source else 0)
