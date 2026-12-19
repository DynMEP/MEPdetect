"""
Reject detections that a vector PDF shows to be text.

On a plotted CAD sheet every symbol is drawn with strokes. The detector,
working on pixels, sometimes reads a dimension ("50\""), a room tag or a
letter ("C", "EP") as a symbol. The PDF settles those cases: when a box has
no drawn path inside it and is largely covered by text, it is text.

Measured on 24 real electrical plan sheets from 16 projects with the private
v3.2 weights: 58 of 1159 detections (5 %) had no stroke inside and some text
on them; on visual review they were dimensions, tags and letters. Boxes with
no strokes and no text were left alone: some are symbols whose outline is one
path larger than the box, and the PDF says nothing either way about them.

Scans and raster images carry no such evidence and are never filtered.
"""

from pathlib import Path
from typing import Dict, List

import fitz  # PyMuPDF
import numpy as np

from pdf_geometry import _display_transform

# A page with fewer drawn paths is a scan, a title sheet or a cover: its lack
# of strokes under a box proves nothing.
MIN_DRAWINGS = 200


def _pixel_boxes(rects, transform) -> np.ndarray:
    """Axis-aligned pixel boxes of unrotated PDF rectangles."""

    if not rects:
        return np.zeros((0, 4))
    corners = np.array([[(x0, y0), (x1, y0), (x0, y1), (x1, y1)] for x0, y0, x1, y1 in rects],
                       np.float64)
    points = transform(corners.reshape(-1, 2)).reshape(-1, 4, 2)
    return np.concatenate([points.min(axis=1), points.max(axis=1)], axis=1)


def text_only(
    detections: List[Dict],
    pdf_path: Path,
    page_number: int,
    dpi: int,
    *,
    text_cover: float = 0.25,
    pad: float = 0.15,
) -> List[bool]:
    """
    For each detection, whether the page shows it is text and not a symbol.

    Args:
        detections: Detections in pixels of the page rendered at dpi.
        pdf_path: Source PDF.
        page_number: 1-based page.
        dpi: Resolution the page was rendered at for detection.
        text_cover: Share of the box that text must cover.
        pad: Margin added around the box, as a share of its size, when
            looking for strokes inside it.

    Returns:
        One flag per detection; True means drop it.
    """

    if not detections:
        return []
    with fitz.open(str(pdf_path)) as document:
        page = document[page_number - 1]
        drawings = page.get_drawings()
        if len(drawings) < MIN_DRAWINGS:
            return [False] * len(detections)
        transform = _display_transform(page, dpi / 72.0)
        paths = _pixel_boxes([tuple(d["rect"]) for d in drawings], transform)
        words = _pixel_boxes([tuple(w[:4]) for w in page.get_text("words")], transform)

    flags = []
    for det in detections:
        b = det["bbox"]
        x1, y1, x2, y2 = b["x1"], b["y1"], b["x2"], b["y2"]
        w, h = x2 - x1, y2 - y1
        if w <= 0 or h <= 0:
            flags.append(False)
            continue
        q = (x1 - pad * w, y1 - pad * h, x2 + pad * w, y2 + pad * h)
        stroke = bool(len(paths)) and bool(np.any(
            (paths[:, 0] >= q[0]) & (paths[:, 1] >= q[1]) & (paths[:, 2] <= q[2]) & (paths[:, 3] <= q[3])
        ))
        if stroke or not len(words):
            flags.append(False)
            continue
        ix = np.clip(np.minimum(words[:, 2], x2) - np.maximum(words[:, 0], x1), 0, None)
        iy = np.clip(np.minimum(words[:, 3], y2) - np.maximum(words[:, 1], y1), 0, None)
        flags.append(float(min(1.0, (ix * iy).sum() / (w * h))) >= text_cover)
    return flags
