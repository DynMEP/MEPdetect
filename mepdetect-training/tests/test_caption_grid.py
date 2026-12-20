"""Regular scanned symbol keys with captions below each graphic."""

import cv2
import numpy as np

from autolearn.vision_pages import caption_grid, legend_rows


def sheet():
    image = np.full((400, 560), 255, np.uint8)
    lines = []
    for i in range(3):
        y = 45 + i * 126
        for j, label in enumerate(("Motor", "Fuse", "Lamp")):
            x = 106 + j * 170
            cv2.circle(image, (x, y), 20, 0, 2)
            cv2.line(image, (x, y + 20), (x, y + 37), 0, 2)
            bounds, _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1)
            l = x - bounds[0] // 2
            cv2.putText(image, label, (l, y + 64), cv2.FONT_HERSHEY_SIMPLEX, 0.55, 0, 1)
            lines.append((label, [v / 2 for v in [l, y + 64 - bounds[1], l + bounds[0], y + 64]]))
    return image, lines


def test_grid_captions_match_unrotated_pdf_points_and_exclude_full_key():
    image, lines = sheet()
    meta = dict(method="pdf_and_ocr", render_scale=2, extent=[0, 0, 280, 200])
    rows, excluded = legend_rows(image, lines, [], meta)
    assert len(rows) == 9 and excluded == [meta["extent"]]
    for i, (text, box, discipline, method, _) in enumerate(rows):
        assert text == lines[i][0]
        assert discipline == "electrical" and method == "ocr_grid"
        assert box[0] < (106 + 170 * (i % 3)) / 2 < box[2]
        assert box[3] < lines[i][1][1]


def test_only_standalone_caption_grid_is_eligible():
    image, lines = sheet()
    assert not caption_grid(image, [("note", box) for _, box in lines], 2)
    assert not caption_grid(image, lines[:4], 2)
    cv2.line(image, (0, 20), (559, 20), 0)
    assert not caption_grid(image, lines, 2)
