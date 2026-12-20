"""Picture matches on scanned sheets, where no vector strokes can confirm them."""

import math

import cv2
import numpy as np
import pytest

from autolearn.vision_matching import (_groups, descriptor, ink_coverage, match_page, poses,
                                      templates)


def arrester(size=40):
    """Dot, lead, ground bar and chevron: a surge arrester style glyph."""
    image = np.full((size, size), 255, np.uint8)
    s = size / 40
    cv2.circle(image, (int(6 * s), int(20 * s)), max(1, int(3 * s)), 0, -1)
    cv2.line(image, (int(6 * s), int(20 * s)), (int(24 * s), int(20 * s)), 0, 2)
    cv2.line(image, (int(24 * s), int(10 * s)), (int(24 * s), int(30 * s)), 0, 2)
    cv2.line(image, (int(30 * s), int(12 * s)), (int(34 * s), int(20 * s)), 0, 2)
    cv2.line(image, (int(34 * s), int(20 * s)), (int(30 * s), int(28 * s)), 0, 2)
    return image


def inverter(size=40):
    image = np.full((size, size), 255, np.uint8)
    cv2.rectangle(image, (4, 4), (size - 5, size - 5), 0, 2)
    cv2.line(image, (4, size - 5), (size - 5, 4), 0, 2)
    cv2.line(image, (8, 10), (16, 10), 0, 1)
    cv2.line(image, (size - 16, size - 10), (size - 8, size - 10), 0, 1)
    return image


def test_coverage_counts_the_reference_strokes_only():
    ref = arrester()
    assert ink_coverage(ref, ref, 0) == 1.0
    wired = ref.copy()
    cv2.line(wired, (0, 2), (39, 2), 0, 2)  # a wire passing by does not hurt
    cv2.putText(wired, "1", (30, 38), cv2.FONT_HERSHEY_SIMPLEX, 0.3, 0, 1)
    assert ink_coverage(ref, wired, 0) == 1.0
    tag = np.full((40, 40), 255, np.uint8)  # a numbered circle tag
    cv2.circle(tag, (20, 20), 14, 0, 2)
    cv2.putText(tag, "4", (15, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.5, 0, 1)
    assert ink_coverage(ref, tag, 0) < 0.9
    turned = np.ascontiguousarray(np.rot90(ref))
    assert ink_coverage(ref, turned, 90) == 1.0


def switch(size=40):
    """Disconnect switch: two stubs on one line, the blade raised at its free end."""
    image = np.full((size // 2, size), 255, np.uint8)
    y = size // 2 - 4
    cv2.line(image, (2, y), (12, y), 0, 2)
    cv2.line(image, (14, 3), (28, y), 0, 2)
    cv2.line(image, (28, y), (size - 3, y), 0, 2)
    return image


def _symbol(name, ref):
    return dict(id=name, class_id=0, normalized_description=name,
                status="REVIEW_REQUIRED", descriptor=descriptor(ref))


def _page(method, gray):
    return dict(extent=[0, 0, gray.shape[1], gray.shape[0]], coordinate_system="pixels",
                render_scale=1, method=method)


@pytest.mark.parametrize("size", [22, 80])
def test_scanned_sheet_finds_units_drawn_at_another_size(size):
    """Unit symbols at half the legend size, main equipment at twice its size."""
    ref = inverter()
    gray = np.full((200, 260), 255, np.uint8)
    gray[50:50 + size, 120:120 + size] = cv2.resize(ref, (size, size),
                                                    interpolation=cv2.INTER_AREA)
    symbol = _symbol("inverter", ref)

    def hits(method):
        return match_page(gray, _page(method, gray), [(symbol, ref)], [], [], [],
                          rotations=(0,), scales=(1.0,))

    found = hits("ocr")
    assert len(found) == 1 and abs(found[0]["bbox"][0] - 120) <= 2
    assert hits("native_pdf") == []  # vector sheets rescale through their strokes


def test_poses_skip_orientations_a_symmetric_glyph_repeats():
    box = np.full((40, 40), 255, np.uint8)
    cv2.rectangle(box, (5, 5), (34, 34), 0, 2)
    assert [(m, a) for m, _, a in poses(box, (0, 90, 180, 270))] == [(False, [0])]
    blade = switch()
    assert [(m, a) for m, _, a in poses(blade, (0, 90, 180, 270))] == [
        (False, [0, 90, 180, 270]), (True, [0, 90, 180, 270])]


def test_mirrored_switch_is_found():
    """A blade hinged on the other side is the legend glyph mirrored, not turned."""
    ref = switch()
    gray = np.full((160, 160), 255, np.uint8)
    flipped = np.ascontiguousarray(np.rot90(ref[:, ::-1]))  # vertical, mirrored
    gray[60:60 + flipped.shape[0], 70:70 + flipped.shape[1]] = flipped
    found = match_page(gray, _page("ocr", gray), [(_symbol("switch", ref), ref)], [], [], [],
                       scales=(1.0,))
    assert len(found) == 1
    assert found[0]["mirrored"] is True and found[0]["orientation"] == 90
    assert abs(found[0]["bbox"][0] - 70) <= 2 and abs(found[0]["bbox"][1] - 60) <= 2


def breaker(size=40, label=True):
    """Thin-lined box with a device number inside."""
    image = np.full((size, size), 255, np.uint8)
    cv2.rectangle(image, (3, 3), (size - 4, size - 4), 0, 2)
    if label:
        cv2.putText(image, "52", (size // 2 - 11, size // 2 + 6), cv2.FONT_HERSHEY_SIMPLEX,
                    0.6, 0, 1)
    return image


def test_box_drawn_between_template_scales_is_refined():
    """A thin box 15 % larger than its legend misses the 1.0 and 1.25 templates; the
    near miss at 1.25 is searched again at nearby scales."""
    ref = breaker()
    gray = np.full((200, 200), 255, np.uint8)
    gray[60:106, 80:126] = breaker(46)  # the box grows, the device number keeps its size
    found = match_page(gray, _page("ocr", gray), [(_symbol("breaker", ref), ref)], [], [], [],
                       rotations=(0,))
    assert len(found) == 1
    assert all(abs(a - b) <= 2 for a, b in zip(found[0]["bbox"], [80, 60, 126, 106]))
    assert found[0]["score"] >= 0.75


def test_near_miss_below_half_a_match_is_refined():
    """A box at 0.75 of its legend peaks at 0.48 at the 0.65 template (scanned unit
    breakers peaked at 0.487-0.498) and scores 0.76 at the right scale."""
    gray = np.full((120, 160), 255, np.uint8)
    gray[40:70, 60:90] = breaker(30)
    found = list(templates(gray, breaker(), (0,), (0.65,), refine=True))
    assert len(found) == 1
    box, score, _, _ = found[0]
    assert all(abs(a - b) <= 2 for a, b in zip(box, [60, 40, 90, 70]))
    assert score >= 0.75


def winding(gaps, width=64, lead=10, size=1.0):
    """Transformer windings: rows of half circles, leads at the top and bottom. Size
    enlarges the drawing; its strokes stay two pixels wide."""
    at = lambda v: round(v * size)
    height, width = at(2 * lead + sum(gaps) + 20), at(width)
    image = np.full((height, width), 255, np.uint8)
    rows = [at(lead + 8 + sum(gaps[:i])) for i in range(len(gaps) + 1)]
    for i, y in enumerate(rows):
        for k in range(4):
            cv2.ellipse(image, (at(11 + 14 * k), y), (at(7), at(7)), 0, 0 if i < len(rows) - 1 else 180,
                        180 if i < len(rows) - 1 else 360, 0, 2)
    cv2.line(image, (width // 2, 0), (width // 2, rows[0]), 0, 2)
    cv2.line(image, (width // 2, rows[-1]), (width // 2, height - 1), 0, 2)
    return image


def test_symbol_drawn_far_larger_than_its_glyph_keeps_the_line_weight():
    """A main transformer drawn 2.5 times its legend glyph, with the same 2 px lines:
    the enlarged template has its strokes thinned back to match."""
    glyph = winding([16])
    drawn = winding([16], size=2.5)
    gray = np.full((drawn.shape[0] + 80, drawn.shape[1] + 80), 255, np.uint8)
    gray[40:40 + drawn.shape[0], 40:40 + drawn.shape[1]] = drawn
    references = [(dict(_symbol("two", glyph), class_id=0, page=1), glyph)]
    found = match_page(gray, _page("ocr", gray), references, [], [], [], rotations=(0, 180))
    assert [f["symbol_id"] for f in found] == ["two"]
    x0, y0, x1, y1 = found[0]["bbox"]
    assert abs(x0 - 40) <= 6 and abs(x1 - (40 + drawn.shape[1])) <= 8
    # A reference cut where the symbol is drawn has the drawing's size already.
    cut = [(dict(_symbol("two", glyph), class_id=0, page=1, in_drawing=True), glyph)]
    assert match_page(gray, _page("ocr", gray), cut, [], [], [], rotations=(0, 180)) == []


def test_fuller_glyph_wins_where_all_its_strokes_are_drawn():
    """A three-winding transformer drawn with tighter spacing than its legend glyph:
    the two-winding glyph correlates better, but every stroke of the three-winding one
    is there. A real two-winding transformer stays two-winding."""
    three, two = winding([20, 16]), winding([16])
    gray = np.full((200, 260), 255, np.uint8)
    drawn = winding([16, 16])
    gray[30:30 + drawn.shape[0], 40:104] = drawn
    gray[60:60 + two.shape[0], 170:234] = two
    references = [(dict(_symbol("three", three), class_id=0, page=1), three),
                  (dict(_symbol("two", two), class_id=1, page=1), two)]
    found = match_page(gray, _page("ocr", gray), references, [], [], [], rotations=(0, 180))
    named = sorted((f["symbol_id"], round(f["bbox"][0])) for f in found)
    assert named == [("three", 40), ("two", 170)]
    assert "template_specific" in next(f for f in found if f["symbol_id"] == "three")["method"]


def test_fullest_glyph_with_all_its_strokes_wins():
    """A one-winding glyph matches a winding of a three-winding transformer best. Of
    the fuller glyphs whose strokes are all there, the fullest names it: the
    two-winding glyph correlates better, the three-winding one has every stroke."""
    one, two, three = winding([]), winding([16]), winding([20, 16])
    gray = np.full((200, 160), 255, np.uint8)
    drawn = winding([16, 16])
    gray[30:30 + drawn.shape[0], 40:104] = drawn
    references = [(dict(_symbol(name, ref), class_id=n, page=1), ref)
                  for n, (name, ref) in enumerate([("one", one), ("two", two), ("three", three)])]
    found = match_page(gray, _page("ocr", gray), references, [], [], [], rotations=(0, 180))
    assert [f["symbol_id"] for f in found] == ["three"]
    # A smaller glyph found inside it (a pair of facing coils, cut on another sheet,
    # with no fuller glyph of its own) is part of the transformer, not a symbol.
    pair = np.ascontiguousarray(two[10:50, 16:36])
    references.append((dict(_symbol("pair", pair), class_id=3, page=2), pair))
    found = match_page(gray, _page("ocr", gray), references, [], [], [], rotations=(0, 180))
    assert [f["symbol_id"] for f in found] == ["three"]


def test_one_symbol_at_two_scales_is_one_proposal():
    """Boxes of one inverter found at two template scales: IoU 0.42, one inside the other."""
    inverter_, fuse = _symbol("inverter", inverter()), _symbol("fuse", inverter())
    fuse["class_id"] = 1
    large, small = [0, 0, 19, 18], [2, 3, 15, 14]
    pair = lambda a, b: [(0.9, large, a, "template_ncc", 0, 1.0, False),
                         (0.8, small, b, "template_ncc", 0, 0.7, False)]
    assert len(_groups(pair(inverter_, inverter_))) == 1
    assert len(_groups(pair(inverter_, fuse))) == 2  # a different symbol inside stays apart


def _fuse_points(cx, cy, length, width, degrees):
    """Corners of a fuse body and of its two end caps, turned clockwise by degrees."""
    a = math.radians(degrees)
    along, across = (math.cos(a), math.sin(a)), (-math.sin(a), math.cos(a))
    at = lambda u, v: (round(cx + u * along[0] + v * across[0]), round(cy + u * along[1] + v * across[1]))
    body = [at(-length / 2, -width / 2), at(length / 2, -width / 2), at(length / 2, width / 2), at(-length / 2, width / 2)]
    caps = [(at(s * length / 2 - s * 6, -width / 2), at(s * length / 2 - s * 6, width / 2)) for s in (1, -1)]
    leads = [(at(s * length / 2, 0), at(s * (length / 2 + 14), 0)) for s in (1, -1)]
    return body, caps, leads


def test_fuse_drawn_along_an_oblique_wire_is_found():
    """A fuse cutout hangs 30 degrees off vertical: the legend fuse is found turned
    to the angle of its strokes. A bare oblique line is not a fuse."""
    legend = np.full((30, 60), 255, np.uint8)
    body, caps, leads = _fuse_points(30, 15, 44, 18, 0)
    cv2.polylines(legend, [np.array(body)], True, 0, 2)
    for p, q in caps:
        cv2.line(legend, p, q, 0, 2)
    gray = np.full((220, 260), 255, np.uint8)
    body, caps, leads = _fuse_points(80, 110, 44, 18, 120)  # long axis 30 degrees off vertical
    cv2.polylines(gray, [np.array(body)], True, 0, 2)
    for p, q in caps + leads:
        cv2.line(gray, p, q, 0, 2)
    cv2.line(gray, (170, 40), (230, 140), 0, 2)  # a bare oblique line
    references = [(dict(_symbol("fuse", legend), page=1), legend)]
    found = match_page(gray, _page("ocr", gray), references, [], [], [], rotations=(0, 90, 180, 270))
    assert [f["symbol_id"] for f in found] == ["fuse"]
    x0, y0, x1, y1 = found[0]["bbox"]
    assert x0 < 80 < x1 and y0 < 110 < y1 and x1 < 160
    assert "template_oblique" in found[0]["method"]
