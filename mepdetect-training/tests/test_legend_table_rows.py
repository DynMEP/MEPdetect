"""A legend beside a parameter table on a scanned single-line diagram."""

import cv2
import numpy as np

from autolearn.vision_pages import legend_rows

FONT = cv2.FONT_HERSHEY_SIMPLEX


def text(image, lines, label, x, y):
    (w, h), _ = cv2.getTextSize(label, FONT, 0.5, 1)
    cv2.putText(image, label, (x, y), FONT, 0.5, 0, 1)
    lines.append((label, [x, y - h, x + w, y]))


def sheet():
    image = np.full((420, 1100), 255, np.uint8)
    lines = []
    text(image, lines, "LEGEND:", 100, 40)
    names = ("FUSE", "CIRCUIT BREAKER", "DISCONNECT SWITCH", "INVERTER")
    for i, name in enumerate(names):
        y = 80 + 40 * i
        cv2.rectangle(image, (104, y - 14), (130, y + 2), 0, 2)
        cv2.line(image, (104, y + 2), (130, y - 14), 0, 1)
        text(image, lines, name, 150, y)
    # OCR read part of a symbol drawing as a word, in the symbol column itself
    lines.append(("ore", [108, 106, 128, 118]))
    # a parameter table further right, level with the legend
    for i, (label, value) in enumerate(
        (("TOTAL INVERTERS", "19"), ("DC SYSTEM VOLTAGE", "1,500 V"), ("TOTAL NET CAPACITY", "70 MW"))
    ):
        y = 80 + 40 * i
        text(image, lines, label, 560, y)
        text(image, lines, value, 820, y)
        cv2.line(image, (550, y + 8), (900, y + 8), 0, 1)
    return image, sorted(lines, key=lambda item: (item[1][1], item[1][0])), names


def test_parameter_table_and_symbol_noise_are_not_legend_rows():
    image, lines, names = sheet()
    page = dict(method="ocr", render_scale=1, extent=[0, 0, 1100, 420])
    rows, _ = legend_rows(image, lines, [], page)
    assert [r[0] for r in rows] == list(names)
    for (_, box, _, _), i in zip(rows, range(len(names))):
        assert box[0] < 117 < box[2] and box[1] < 80 + 40 * i < box[3] + 4
