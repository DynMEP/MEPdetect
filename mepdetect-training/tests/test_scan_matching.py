"""Picture matches on scanned sheets, where no vector strokes can confirm them."""

import cv2
import numpy as np

from autolearn.vision_matching import descriptor, ink_coverage, match_page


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


def test_scanned_sheet_finds_units_drawn_half_the_legend_size():
    ref = inverter()
    gray = np.full((120, 200), 255, np.uint8)
    small = cv2.resize(ref, (22, 22), interpolation=cv2.INTER_AREA)
    gray[50:72, 120:142] = small
    symbol = dict(id="i", class_id=0, normalized_description="inverter",
                  status="REVIEW_REQUIRED", descriptor=descriptor(ref))

    def hits(method):
        page = dict(extent=[0, 0, 200, 120], coordinate_system="pixels", render_scale=1,
                    method=method)
        return match_page(gray, page, [(symbol, ref)], [], [], [], rotations=(0,),
                          scales=(1.0,))

    found = hits("ocr")
    assert len(found) == 1 and abs(found[0]["bbox"][0] - 120) <= 2
    assert hits("native_pdf") == []  # vector sheets rescale through their strokes
