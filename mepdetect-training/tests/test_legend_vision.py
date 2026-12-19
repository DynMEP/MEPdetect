"""Synthetic drawing tests. No model downloads or shared project directories."""

import json
import shutil

import cv2
import ezdxf
import numpy as np
import pytest
from PIL import Image

from autolearn.vision import analyze
from autolearn.vision_encoder import SymbolEncoder
from autolearn.vision_matching import calibrate, iou, status, templates
from autolearn.vision_pages import HEADING, fitz, grouped_words, normalize


@pytest.mark.parametrize(
    "heading",
    (
        "ELECTRICAL LEGEND",
        "ELECTRICAL SYMBOLS",
        "LIGHTING LEGEND",
        "POWER LEGEND",
        "FIRE ALARM LEGEND",
        "MECHANICAL LEGEND",
        "HVAC SYMBOLS",
        "PLUMBING LEGEND",
        "COMMUNICATION SYMBOLS",
        "SYMBOL SCHEDULE",
        "SIMBOLOG\u00cdA",
        "LEYENDA",
    ),
)
def test_headers(heading):
    assert HEADING.search(normalize(heading))


def _mark(page, x, y):
    page.draw_circle((x, y), 10, width=1.2)
    for shift in (-2, 2):
        page.draw_line((x + shift, y - 7), (x + shift, y + 7), width=1)


def test_vector_multipage_rotated_multicolumn(tmp_path):
    path = tmp_path / "project.pdf"
    with fitz.open() as doc:
        plan = doc.new_page(width=400, height=220)
        plan.set_rotation(90)
        _mark(plan, 140, 90)
        _mark(plan, 345, 165)
        plan.draw_rect((285, 110, 395, 210))
        plan.insert_text((293, 130), "DETAIL")
        plan.insert_text((28, 32), "REV B")
        key = doc.new_page(width=400, height=160)
        key.set_rotation(270)
        key.insert_text((25, 30), "ELECTRICAL SYMBOLS")
        key.insert_text((220, 30), "HVAC SYMBOLS")
        _mark(key, 46, 76)
        key.insert_text((80, 80), "Outlet")
        key.draw_rect((233, 66, 253, 86))
        key.insert_text((275, 80), "Diffuser")
        doc.save(str(path))
    original = path.read_bytes()
    result = analyze(path, tmp_path / "out", ["Diffuser", "Outlet"], ocr=False)
    json.dumps(result, allow_nan=False)
    assert path.read_bytes() == original
    assert result["pages"][0]["revision"] == "B"
    assert [p["rotation"] for p in result["pages"]] == [90, 270]
    assert result["pages"][0]["extent"] == [0, 0, 400, 220]
    assert [(r["discipline"], r["class_id"]) for r in result["symbols"]] == [
        ("electrical", 1),
        ("mechanical", 0),
    ]
    assert len(result["symbols"][0]["vector"]) == 3
    assert len(result["candidates"]) == 1
    hit = result["candidates"][0]
    assert hit["page"] == 1 and hit["class_id"] == 1 and "pdf_vector" in hit["method"]
    assert iou(hit["bbox"], [130, 80, 150, 100]) > 0.55
    assert (tmp_path / "out" / hit["raster_path"]).is_file()


def test_disconnected_strokes_and_fragmented_outline(tmp_path):
    path = tmp_path / "split.pdf"
    with fitz.open() as doc:
        key = doc.new_page(width=200, height=170)
        key.insert_text((10, 25), "LEYENDA")
        key.draw_rect((25, 50, 45, 70))
        key.draw_line((35, 53), (35, 67))
        key.insert_text((70, 64), "Disconnect")
        for x in (28, 35, 42):
            key.draw_line((x, 98), (x, 115), width=1)
        key.insert_text((70, 110), "Bus")
        plan = doc.new_page(width=200, height=170)
        plan.draw_polyline([(90, 45), (110, 45), (110, 65)], closePath=False)
        plan.draw_polyline([(110, 65), (90, 65), (90, 45)], closePath=False)
        plan.draw_line((93, 55), (107, 55))
        doc.save(str(path))
    result = analyze(
        path, tmp_path, ["Bus", "Disconnect"], ocr=False, matching={"methods": ("pdf_vector",)}
    )
    assert len(result["symbols"]) == 2
    assert len(result["symbols"][1]["vector"]) == 3
    assert len(result["candidates"]) == 1
    assert result["candidates"][0]["orientation"] in (90, 270)


def _raster():
    img = np.full((400, 660), 255, np.uint8)
    cv2.putText(
        img, "ELECTRICAL LEGEND", (15, 45), cv2.FONT_HERSHEY_SIMPLEX, 1.0, 0, 2, cv2.LINE_AA
    )
    cv2.circle(img, (55, 120), 18, 0, 3)
    cv2.putText(
        img, "Duplex receptacle", (120, 132), cv2.FONT_HERSHEY_SIMPLEX, 0.9, 0, 2, cv2.LINE_AA
    )
    return img


@pytest.mark.skipif(not shutil.which("tesseract"), reason="Tesseract binary needed for live OCR")
@pytest.mark.parametrize("suffix", [".pdf", ".png"])
def test_live_ocr(tmp_path, suffix):
    path = tmp_path / ("scan" + suffix)
    if suffix == ".pdf":
        with fitz.open() as doc:
            page = doc.new_page(width=264, height=160)
            page.insert_image(page.rect, stream=cv2.imencode(".png", _raster())[1].tobytes())
            doc.save(str(path))
    else:
        Image.fromarray(_raster()).save(path)
    result = analyze(path, tmp_path, ["Duplex receptacle"])
    assert not result["warnings"]
    assert len(result["symbols"]) == 1
    assert result["symbols"][0]["class_id"] == 0
    assert result["symbols"][0]["method"] == "ocr"


def test_split_ocr_columns():
    assert [
        t
        for t, _ in grouped_words(
            [
                (0, "O", [0, 0, 20, 20]),
                (0, "Wall", [45, 2, 90, 18]),
                (0, "box", [98, 2, 124, 18]),
                (0, "HVAC", [210, 2, 254, 18]),
            ]
        )
    ] == ["O", "Wall box", "HVAC"]


def _chip():
    image = np.full((38, 32), 255, np.uint8)
    cv2.rectangle(image, (6, 8), (22, 26), 0, 2)
    cv2.line(image, (10, 8), (10, 26), 0, 2)
    return image


def test_rotated_rescaled_cross_tile():
    ref = _chip()
    rotated = cv2.resize(np.rot90(ref), (57, 48), interpolation=cv2.INTER_AREA)
    gray = np.full((100, 980), 255, np.uint8)
    gray[24:72, 755:812] = rotated
    hits = [p for p in templates(gray, ref, [0, 90, 180, 270], [1, 1.5]) if p[1] > 0.99]
    assert len(hits) == 1
    assert hits[0][2:] == (90, 1.5)
    assert hits[0][0] == [755, 24, 812, 72]


@pytest.mark.parametrize("suffix", [".tiff", ".jpg", ".png"])
def test_manual_unknown_identical_symbols_and_exclusion(tmp_path, suffix):
    path = tmp_path / ("identical" + suffix)
    gray = np.full((128, 200), 255, np.uint8)
    regions = []
    for i, x in enumerate((5, 50, 95, 140)):
        gray[20:58, x : x + 32] = _chip()
        if i < 2:
            regions.append(dict(page=1, bbox=[x, 20, x + 32, 58], description=["A", "B"][i]))
    regions.append(dict(page=1, bbox=[140, 20, 172, 58], kind="exclude"))
    Image.fromarray(gray).save(path)
    result = analyze(path, tmp_path, ["A", "B"], regions, ocr=False)
    assert result["candidates"]
    for row in result["candidates"]:
        assert row["class_id"] is None and row["status"] == "UNKNOWN"
        assert row["bbox"][2] < 140
    with pytest.raises(ValueError, match="outside page"):
        analyze(path, tmp_path, regions=[dict(page=1, bbox=[-10, 0, 20, 60])], ocr=False)


def test_dense_legend_page_keeps_manual_regions(tmp_path, monkeypatch):
    import autolearn.vision as vision
    from autolearn.vision_pages import LegendBudgetExceeded

    def dense(*_):
        raise LegendBudgetExceeded("Symbol extraction budget exceeded")

    monkeypatch.setattr(vision, "legend_rows", dense)
    path = tmp_path / "dense.png"
    gray = np.full((128, 200), 255, np.uint8)
    for x in (5, 50, 95):
        gray[20:58, x : x + 32] = _chip()
    Image.fromarray(gray).save(path)
    region = dict(page=1, bbox=[5, 20, 37, 58], description="A")
    result = analyze(path, tmp_path, ["A"], [region], ocr=False)
    assert [s["description"] for s in result["symbols"]] == ["A"]
    assert any("too many automatic legend rows" in w for w in result["warnings"])
    # The legend sheet itself is not counted.
    assert result["candidates"] == []


def _receptacle(page, x, y, quarter=0, k=1.0):
    """Circle exported as short segments with two strokes running to one side."""

    def turn(px, py):
        for _ in range(quarter):
            px, py = -py, px
        return x + px * k, y + py * k

    ring = [turn(4.5 * np.cos(a), 4.5 * np.sin(a)) for a in np.linspace(0, 2 * np.pi, 13)]
    for a, b in zip(ring, ring[1:]):
        page.draw_line(a, b, width=0.5)
    for dy in (-1.5, 1.5):
        page.draw_line(turn(-4.5, dy), turn(8.7, dy), width=0.5)


def test_vector_match_turned_and_rescaled_segmented_symbol(tmp_path):
    path = tmp_path / "turned.pdf"
    with fitz.open() as doc:
        legend = doc.new_page(width=300, height=200)
        _receptacle(legend, 60, 60)
        plan = doc.new_page(width=300, height=200)
        _receptacle(plan, 50, 50)
        _receptacle(plan, 150, 60, quarter=1)
        _receptacle(plan, 230, 140, quarter=3, k=0.87)
        doc.save(str(path))
    result = analyze(
        path,
        tmp_path,
        ["Duplex"],
        [dict(page=1, bbox=[54, 57, 70, 66], description="Duplex")],
        ocr=False,
        matching={"methods": ("pdf_vector",)},
    )
    hits = sorted(c["bbox"] for c in result["candidates"] if c["page"] == 2)
    assert len(hits) == 3
    for hit, center in zip(hits, ((52, 50), (150, 62), (230, 138))):
        assert abs((hit[0] + hit[2]) / 2 - center[0]) < 4
        assert abs((hit[1] + hit[3]) / 2 - center[1]) < 4


@pytest.mark.parametrize(
    "text, title",
    (
        ("LIGHTING FIXTURE SCHEDULE", True),
        ("ELECTRICAL DETAILS", True),
        ("PANEL SCHEDULES", True),
        ("SEE SITE POWER PLANS FOR DETAILS OF POWER", False),
        ('1" SCHEDULE 40 PVC OR', False),
        ("REFER TO SCHEDULE BELOW", False),
        ("SYMBOL SCHEDULE", False),
    ),
)
def test_only_titles_exclude_schedules(text, title):
    from autolearn.vision_pages import _non_countable_title

    assert _non_countable_title(text) is title


def test_note_mentioning_details_keeps_plan_countable(tmp_path):
    path = tmp_path / "note.pdf"
    with fitz.open() as doc:
        legend = doc.new_page(width=300, height=200)
        _mark(legend, 40, 40)
        plan = doc.new_page(width=300, height=200)
        _mark(plan, 120, 90)
        plan.insert_text((20, 180), "SEE SITE POWER PLANS FOR DETAILS OF POWER")
        doc.save(str(path))
    result = analyze(
        path,
        tmp_path,
        ["Switch"],
        [dict(page=1, bbox=[25, 25, 55, 55], description="Switch")],
        ocr=False,
        matching={"methods": ("pdf_vector",)},
    )
    assert [c["page"] for c in result["candidates"]] == [2]


def test_title_block_repeats_are_dropped_across_sheets():
    from autolearn.vision import _sheet_furniture

    pages = [dict(page=n, extent=[0, 0, 1000, 800], exclusions=[]) for n in (1, 2, 3, 4)]
    corner = [[950, 760, 962, 772], "s"]
    plan = [[400, 300, 412, 312], "s"]
    rows = [dict(page=n, bbox=b, symbol_id=k) for n in (1, 2, 3) for b, k in (corner, plan)]
    rows.append(dict(page=4, bbox=[100, 100, 112, 112], symbol_id="s"))
    kept, dropped = _sheet_furniture(rows, pages)
    assert dropped == 3
    assert all(r["bbox"] != corner[0] for r in kept) and len(kept) == 4


def test_dxf_nested_insert_attribute_and_world_coordinates(tmp_path):
    path = tmp_path / "sheet.dxf"
    doc = ezdxf.new("R2018")
    inner = doc.blocks.new("Light")
    inner.add_circle((0, 0), 5)
    inner.add_line((-2, 0), (2, 0))
    outer = doc.blocks.new("Assembly")
    outer.add_blockref("Light", (0, 0))
    doc.layers.add("POWER")
    model = doc.modelspace()
    model.add_text("POWER LEGEND", height=4).set_placement((0, 80))
    model.add_text("Light fixture", height=3).set_placement((30, 59))
    model.add_blockref("Assembly", (15, 60))
    second = model.add_blockref(
        "Assembly",
        (80, 10),
        dxfattribs={"layer": "POWER", "rotation": 90, "xscale": 1.5, "yscale": 1.5},
    )
    second.add_attrib("MARK", "A1", insert=(80, 10), dxfattribs={"height": 1.0})
    doc.saveas(path)
    result = analyze(path, tmp_path, ["Light fixture"], matching={"methods": ("cad_block",)})
    page = result["pages"][0]
    assert set(page["blocks"]) >= {"Light", "Assembly"}
    assert page["coordinate_system"] == "cad_world"
    assert len(page["inserts"]) == 4
    ref = next(i for i in page["inserts"] if i["attributes"])
    assert ref["attributes"] == {"MARK": "A1"}
    assert ref["rotation"] == 90 and ref["layer"] == "POWER"
    assert ref["matrix"][12:14] == pytest.approx([80, 10])
    assert ref["scales"] == [1.5, 1.5, 1.0]
    nested = [i for i in page["inserts"] if i["parents"] == ["Assembly"]]
    assert len(nested) == 2 and nested[1]["matrix"] == pytest.approx(ref["matrix"])
    assert len(result["symbols"]) == 1
    assert len(result["candidates"]) == 1
    assert result["candidates"][0]["bbox"] == pytest.approx([72.5, 2.5, 87.5, 17.5])
    assert result["candidates"][0]["method"] == "cad_block"


def test_training_and_calibration():
    refs = [({"class_id": i}, img) for i, img in enumerate([_chip(), _raster()[96:144, 31:79]])]
    encoder = SymbolEncoder(refs)
    assert encoder.version.startswith("triplet32-") and len(encoder.loss) == 12
    assert np.linalg.norm(encoder(_chip())) == pytest.approx(1)
    assert SymbolEncoder(refs[:1]).version == "ink16-v1"
    rows = [
        dict(
            split="validation",
            verified=True,
            class_id=2,
            source_group=str(i % 2),
            score=0.8 if i else 0.7,
            correct=bool(i),
        )
        for i in range(11)
    ]
    cutoffs = calibrate(rows)
    assert cutoffs == {2: 0.8}
    assert status(2, 0.8, 0.1, True, cutoffs) == "AUTO_ACCEPTED"
    assert status(2, 0.8, 0.1, False, cutoffs) == "REVIEW_REQUIRED"
    assert status(2, 0.9, 0.01, True, cutoffs) == "UNKNOWN"
    assert status(2, 0.5, 0.1, True, cutoffs) == "REJECTED"
    with pytest.raises(ValueError, match="verified"):
        calibrate([dict(rows[0], split="test")])


def test_dwg_rejected_and_analysis_cancellable(tmp_path):
    with pytest.raises(ValueError, match="Convert DWG"):
        analyze(tmp_path / "input.dwg", tmp_path)

    def stop():
        raise InterruptedError()

    Image.fromarray(_chip()).save(tmp_path / "chip.png")
    with pytest.raises(InterruptedError):
        analyze(tmp_path / "chip.png", tmp_path, check=stop, ocr=False)
    assert list(tmp_path.iterdir()) == [tmp_path / "chip.png"]


def test_implicit_closepath_without_changing_raw_geometry():
    from autolearn.vision_matching import _compare, _key, geometry_signature

    points = [[5, 10], [20, 10], [20, 25], [5, 25]]
    path = dict(type="s", closePath=True, items=[["l", a, b] for a, b in zip(points, points[1:])])
    bounds = [5, 10, 20, 25]
    rect = dict(type="s", items=[["re", bounds, 1]])
    assert _key([path]) == _key([rect]) == (0, 4)
    assert _compare(
        geometry_signature([path], bounds), geometry_signature([rect], bounds), (0,)
    ) == (0.0, 0)
    assert len(path["items"]) == 3
    path["closePath"] = False
    assert _key([path]) == (0, 3)


def test_approved_tie_and_teacher_corroboration():
    from autolearn.vision_matching import descriptor, match_page

    gray = np.full((80, 100), 255, np.uint8)
    gray[20:58, 20:52] = _chip()
    page = dict(extent=[0, 0, 100, 80], coordinate_system="pixels", render_scale=1)
    new = dict(
        id="new",
        class_id=0,
        normalized_description="switch",
        descriptor=descriptor(_chip()),
        status="REVIEW_REQUIRED",
    )
    approved = dict(new, id="verified", status="APPROVED")
    symbols = [(new, _chip()), (approved, _chip())]

    def result(cls):
        observations = [dict(bbox=[20, 20, 52, 58], score=0.88, class_id=cls)]
        return match_page(
            gray,
            page,
            symbols,
            [],
            [],
            [],
            teacher=lambda gray: observations,
            thresholds={0: 0.95},
            rotations=(0,),
            scales=(1.0,),
        )

    hit = result(0)[0]
    assert hit["symbol_id"] == "verified" and hit["status"] == "AUTO_ACCEPTED"
    assert result(1)[0]["status"] == "UNKNOWN"


def test_yoloe_optional_without_weight_download(tmp_path):
    from autolearn.vision_prompt import local_yoloe

    with pytest.raises(FileNotFoundError):
        local_yoloe(tmp_path / "absent.pt")


def test_title_block_fields_exclude_repeats(tmp_path):
    path = tmp_path / "title.pdf"
    with fitz.open() as doc:
        p = doc.new_page(width=400, height=250)
        _mark(p, 40, 40)
        _mark(p, 165, 135)
        _mark(p, 365, 205)
        p.draw_rect((260, 170, 395, 245))
        p.insert_text((270, 195), "DRAWN BY")
        p.insert_text((270, 225), "SHEET NO")
        doc.save(str(path))
    result = analyze(
        path,
        tmp_path,
        ["Switch"],
        [dict(page=1, bbox=[25, 25, 55, 55], description="Switch")],
        ocr=False,
        matching={"methods": ("pdf_vector",)},
    )
    assert len(result["candidates"]) == 1
    assert result["candidates"][0]["bbox"] == pytest.approx([150, 120, 180, 150])


def test_tiff_frame_association(tmp_path):
    gray = np.full((100, 125), 255, np.uint8)
    gray[32:70, 60:92] = _chip()
    path = tmp_path / "plans.tif"
    first = Image.fromarray(gray)
    first.save(path, save_all=True, append_images=[first.copy()])
    result = analyze(
        path,
        tmp_path,
        ["Light"],
        [dict(page=2, bbox=[60, 32, 92, 70], description="Light")],
        ocr=False,
    )
    assert len(result["pages"]) == 2
    assert result["candidates"][0]["page"] == 1


def test_ambiguous_taxonomy_rejected(tmp_path):
    with pytest.raises(ValueError, match="Ambiguous"):
        analyze(tmp_path / "sheet.png", tmp_path, ["Outlet 2", "outlet 2"], ocr=False)


def test_canonical_alias_collision(tmp_path):
    source = tmp_path / "raster.png"
    Image.fromarray(_chip()).save(source)
    for description, expected in [("A B", 0), ("A-B", 1), ("A_B", None)]:
        regions = [dict(page=1, bbox=[0, 0, 32, 38], description=description)]
        result = analyze(source, tmp_path, ["A B", "A-B"], regions, ocr=False)
        assert result["symbols"][0]["class_id"] == expected


def test_unmapped_repeated_blocks_are_not_counted(tmp_path):
    path = tmp_path / "discovery.dxf"
    doc = ezdxf.new()
    block = doc.blocks.new("Unknown")
    block.add_circle((0, 0), 3)
    for x in (5, 120, 300):
        doc.modelspace().add_blockref("Unknown", (x, 20))
    doc.saveas(path)
    result = analyze(path, tmp_path, ["Switch"])
    assert result["symbols"] == []
    assert len(result["candidates"]) == 1
    group = result["candidates"][0]
    assert group["status"] == "UNKNOWN" and group["class_id"] is None
    assert group["evidence"]["instances"] == 3
