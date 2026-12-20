"""Local document decoding, OCR and legend row association in source coordinates."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

import cv2

try:
    import pymupdf as fitz
except ImportError:  # PyMuPDF 1.23
    import fitz
import numpy as np
from PIL import Image, ImageOps

MAX_PIXELS = 12_000_000
MAX_PAGES = 100
MAX_PATHS = 120_000
HEADING = re.compile(r"\b(legend|legends|symbols|leyendas?|simbologia|simbolos|symbol schedule)\b")
NON_COUNTABLE = re.compile(r"\b(schedule|details?|title block|drawing title|revision schedule)\b")
# A title names the table: short and ending in the keyword. Notes such as "SEE SITE
# PLANS FOR DETAILS OF POWER" or "1 IN SCHEDULE 40 PVC" mention it and must not
# exclude the plan they sit on.
NON_COUNTABLE_TITLE = re.compile(r"\b(schedules?|details?|title block|drawing title)$")
NOT_A_TITLE = re.compile(r"^(see|refer|per|for|provide|install)\b")


def _non_countable_title(text):
    words = normalize(text)
    return (
        len(words.split()) <= 8
        and bool(NON_COUNTABLE_TITLE.search(words))
        and not NOT_A_TITLE.search(words)
        and not HEADING.search(words)
    )


def normalize(text):
    ascii_text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9]+", ascii_text.lower()))


def discipline(text):
    for name, tokens in (
        ("mechanical", ("hvac", "mechanical")),
        ("plumbing", ("plumbing", "sanitaria")),
        ("communications", ("communication", "communications")),
        ("electrical", ("fire alarm", "power", "lighting", "electrical", "electrica")),
    ):
        if any(word in normalize(text) for word in tokens):
            return name
    return "unknown"


def union(boxes):
    return [
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    ]


def inside(b, region):
    return region[0] <= b[0] and region[1] <= b[1] and region[2] >= b[2] and region[3] >= b[3]


def intersect(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def pixel_box(box, scale, shape):
    h, w = shape[:2]
    return [
        max(0, math.floor(box[0] * scale)),
        max(0, math.floor(box[1] * scale)),
        min(w, math.ceil(box[2] * scale)),
        min(h, math.ceil(box[3] * scale)),
    ]


def crop(gray, box, scale):
    x, y, right, bottom = pixel_box(box, scale, gray.shape)
    return gray[y:bottom, x:right]


def grouped_words(words):
    """Split OCR lines at column gutters even when both columns share a line ID."""
    groups = defaultdict(list)
    for key, word, box in words:
        groups[key].append((word, box))
    lines = []
    for items in groups.values():
        run = []
        for word, box in sorted(items, key=lambda item: item[1][0]):
            # OCR often reads a circular glyph as an isolated 'O'.
            gap = 0.85 if len(run) == 1 and len(run[0][0]) <= 2 else 2.5
            if run and box[0] - run[-1][1][2] > gap * max(1, box[3] - box[1]):
                lines.append((" ".join(w for w, b in run), union([b for w, b in run])))
                run = []
            run.append((word, box))
        if run:
            lines.append((" ".join(w for w, b in run), union([b for w, b in run])))
    return sorted(lines, key=lambda item: (item[1][1], item[1][0]))


def ocr_lines(gray, scale, warnings):
    try:
        import pytesseract

        languages = pytesseract.get_languages()
        lang = "+".join(code for code in ("eng", "spa") if code in languages)
        if not lang:
            warnings.append("OCR requires English or Spanish trained data")
            return []
        data = pytesseract.image_to_data(
            gray, lang=lang, config="--psm 11", timeout=30, output_type=pytesseract.Output.DICT
        )
    except (ImportError, OSError, RuntimeError) as exc:
        warnings.append("OCR unavailable or timed out: " + type(exc).__name__)
        return []
    words = []
    for i, word in enumerate(data["text"]):
        if not word.strip() or float(data["conf"][i]) < 35:
            continue
        x, y, w, h = [data[k][i] / scale for k in ("left", "top", "width", "height")]
        key = tuple(data[k][i] for k in ("block_num", "par_num", "line_num"))
        words.append((key, word, [x, y, x + w, y + h]))
    return grouped_words(words)


def serial(value):
    if isinstance(value, (int, float, str, bool)) or value is None:
        return value
    return [serial(element) for element in value]


def pdf_words(path: Path, number):
    """Native words of one PDF page, in the unrotated coordinates of the preview."""
    with fitz.open(str(path)) as doc:
        if not doc.is_pdf or doc.needs_pass or not 1 <= number <= len(doc):
            raise ValueError("Unknown PDF page")
        page = doc[number - 1]
        page.set_rotation(0)  # In-memory page; the input file is never saved.
        return [(list(w[:4]), w[4], tuple(w[5:8])) for w in page.get_text("words")]


def _text_lines(words):
    """Group words by the PDF's own block and line numbers, in reading order."""
    lines = {}
    for box, text, (block, line, _) in sorted(words, key=lambda w: w[2]):
        if (block, line) in lines:
            row = lines[(block, line)]
            row[0] = union([row[0], box])
            row[1] += " " + text
        else:
            lines[(block, line)] = [list(box), text]
    return list(lines.values())


def text_inside(words, box, with_box=False):
    """Words whose centre lies in the box, read line by line. with_box also returns
    the box around those words (None when there are none)."""
    chosen = [
        w
        for w in words
        if box[0] <= (w[0][0] + w[0][2]) / 2 <= box[2] and box[1] <= (w[0][1] + w[0][3]) / 2 <= box[3]
    ]
    rows = sorted(_text_lines(chosen), key=lambda r: (r[0][1], r[0][0]))
    text = " ".join(t for _, t in rows)[:512]
    return (text, union([b for b, _ in rows]) if rows else None) if with_box else text


def text_beside(words, box, with_box=False):
    """The legend paragraph to the right of a symbol box.

    Start from the line nearest the symbol's centre in the next column, then
    follow lines with the same left edge while the line spacing stays tight.
    A wider gap starts the next legend row.
    """
    lines = _text_lines(words)
    size = max(box[3] - box[1], 4.0)
    centre = (box[1] + box[3]) / 2
    reach = max(150.0, 12 * size)
    near = [
        r
        for r in lines
        if box[2] - 1 <= r[0][0] <= box[2] + reach
        and r[0][1] - size <= centre <= r[0][3] + size
        and len(r[1].strip()) > 2  # a tag beside the symbol (P, a, 2) is not its description
    ]
    if not near:
        return ("", None) if with_box else ""
    first = min(near, key=lambda r: abs((r[0][1] + r[0][3]) / 2 - centre) + 0.2 * (r[0][0] - box[2]))
    column = sorted((r for r in lines if abs(r[0][0] - first[0][0]) <= 3), key=lambda r: r[0][1])
    k = column.index(first)
    height = first[0][3] - first[0][1]
    start = end = k

    def joined(upper, lower):
        # Tight rows: a sentence ending above a line that opens like an entry
        # (125 VOLT..., "TC" DENOTES...) separates two legend entries.
        a, b = column[upper], column[lower]
        return b[0][1] - a[0][3] < 0.5 * height and not (
            a[1].rstrip().endswith(".") and b[1].lstrip()[:1] in '0123456789"'
        )

    while start > 0 and column[start - 1][0][1] >= box[1] - 4 * height and joined(start - 1, start):
        start -= 1
    while end + 1 < len(column) and joined(end, end + 1):
        end += 1
    rows = column[max(start, k - 5) : min(end, k + 5) + 1]
    text = " ".join(" ".join(t.split()) for _, t in rows)[:512]
    return (text, union([b for b, _ in rows])) if with_box else text


def read_pages(path: Path, warnings, ocr=True):
    """Use unrotated coordinates throughout; the preview matches those coordinates."""
    if path.suffix.lower() == ".dxf":
        from .vision_dxf import read_dxf

        yield read_dxf(path, warnings)
    elif path.suffix.lower() == ".pdf":
        with fitz.open(str(path)) as doc:
            if not doc.is_pdf or doc.needs_pass or not 0 < len(doc) <= MAX_PAGES:
                raise ValueError("Encrypted, empty or over-budget PDF")
            for page in doc:
                rotation = page.rotation
                page.set_rotation(0)  # In-memory page; the input file is never saved.
                width, height = page.rect.width, page.rect.height
                if (
                    min(width, height) <= 0
                    or max(width, height) > 20000
                    or not math.isfinite(width * height)
                ):
                    raise ValueError("Invalid PDF page dimensions")
                scale = min(
                    2.5, math.sqrt(MAX_PIXELS / (width * height)), 8192 / max(width, height)
                )
                pix = page.get_pixmap(
                    matrix=fitz.Matrix(scale, scale),
                    colorspace=fitz.csGRAY,
                    alpha=False,
                    annots=False,
                )
                gray = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
                lines = grouped_words(
                    ((w[5], w[6]), w[4], list(w[:4])) for w in page.get_text("words")
                )
                paths = page.get_drawings()
                if len(paths) > MAX_PATHS or sum(len(p["items"]) for p in paths) > 1_000_000:
                    raise ValueError("PDF vector budget exceeded")
                vectors = [
                    {
                        "bbox": list(p["rect"]),
                        "items": serial(p["items"]),
                        "type": p["type"],
                        "fill": serial(p.get("fill")),
                        "color": serial(p.get("color")),
                        "width": p.get("width"),
                        "closePath": p.get("closePath"),
                        "dashes": p.get("dashes"),
                        "even_odd": p.get("even_odd"),
                    }
                    for p in paths
                ]
                method = "native_pdf"
                native = len(lines)
                if ocr and (
                    not lines
                    or (
                        not any(HEADING.search(normalize(t)) for t, _ in lines)
                        and page.get_images()
                    )
                ):
                    lines = lines + ocr_lines(gray, scale, warnings)
                    method = "ocr" if not vectors else "pdf_and_ocr"
                yield (
                    gray,
                    lines,
                    vectors,
                    dict(
                        extent=[0, 0, width, height],
                        rotation=rotation,
                        coordinate_system="pdf_points",
                        method=method,
                        render_scale=scale,
                        # OCR lines follow the native ones. OCR reads symbols as
                        # words, so look-alike checks use native text only.
                        native_lines=native,
                    ),
                )
    elif path.suffix.lower() in {".png", ".jpg", ".jpeg", ".tif", ".tiff"}:
        with Image.open(path, formats=("PNG", "JPEG", "TIFF")) as source:
            if getattr(source, "n_frames", 1) > MAX_PAGES:
                raise ValueError("Raster page budget exceeded")
            for i in range(getattr(source, "n_frames", 1)):
                source.seek(i)
                if source.width * source.height > MAX_PIXELS or max(source.size) > 32767:
                    raise ValueError("Raster pixel budget exceeded")
                upright = ImageOps.exif_transpose(source)
                if "A" in upright.getbands() or "transparency" in upright.info:
                    white = Image.new("RGBA", upright.size, "white")
                    upright = Image.alpha_composite(white, upright.convert("RGBA"))
                gray = np.array(upright.convert("L"))
                h, w = gray.shape
                yield (
                    gray,
                    ocr_lines(gray, 1, warnings) if ocr else [],
                    [],
                    dict(
                        extent=[0, 0, w, h],
                        rotation=0,
                        coordinate_system="pixels",
                        method="ocr" if ocr else "raster",
                        render_scale=1,
                    ),
                )
    else:
        raise ValueError(
            "Supported inputs are PDF, DXF, PNG, JPEG and TIFF. Convert DWG to DXF first."
        )


def ink_box(gray, scope, scale, row_height):
    """Group disconnected ink inside the symbol cell and remove long table rules."""
    x, y, right, bottom = pixel_box(scope, scale, gray.shape)
    if right <= x or bottom <= y:
        return None
    cell = gray[y:bottom, x:right]
    if min(cell.shape, default=0) < 3:
        return None
    mask = cv2.threshold(cell, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    for axis in (0, 1):
        dense = (mask > 0).mean(axis=axis) > 0.93
        if axis == 0:
            mask[:, dense] = 0
        else:
            mask[dense, :] = 0
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    parts = []
    for left, top, width, height, area in stats[1:]:
        if area > 2 and height <= 3.1 * row_height * scale:
            parts.append(
                [
                    (left + x) / scale,
                    (top + y) / scale,
                    (left + x + width) / scale,
                    (top + y + height) / scale,
                ]
            )
    if not parts:
        return None
    # Group nearby fragments around the rightmost glyph, before the description.
    parts.sort(key=lambda b: -b[2])
    box = parts[0]
    for part in parts[1:]:
        if box[0] - part[2] <= row_height * 0.75:
            box = union([box, part])
    return box


TITLE_LABEL = re.compile(
    r"\b(drawn by|approved by|checked by|sheet (number|no)|project (number|no)|drawing (number|no))\b"
)


def _title_blocks(lines, vectors, bounds):
    # Unlabeled title blocks often have several common form fields near an edge.
    labels = [
        b
        for text, b in lines
        if (b[0] > bounds[2] * 0.6 or b[1] > bounds[3] * 0.75)
        and TITLE_LABEL.search(normalize(text))
    ]
    if len(labels) >= 2:
        form = union(labels)
        frames = [
            p["bbox"]
            for p in vectors
            if inside(form, p["bbox"])
            and any(item[0] == "re" for item in p["items"])
            and intersect(bounds, p["bbox"]) < bounds[2] * bounds[3] * 0.4
        ]
        if frames:
            yield min(frames, key=lambda box: intersect(bounds, box))
        else:
            yield [form[0], form[1], bounds[2], bounds[3]]
    for v in vectors:
        if v["type"] == "INSERT" and re.search(
            r"\b(title ?block|schedule|detail)\b", normalize(v["name"])
        ):
            yield v["bbox"]


_ELECTRICAL_LABEL = re.compile(
    r"\b(fuse|breaker|switch|motor|contactor|transformer|lamp|meter|rectifier|"
    r"generator|panelboard|receptacle|disconnect|fusible|interruptor|transformador|"
    r"generador|lampara|medidor|tomacorriente)\b"
)


def _ranges(active):
    changes = np.diff(np.pad(np.asarray(active, dtype=np.int8), (1, 1)))
    return [(int(a), int(b)) for a, b in zip(np.where(changes == 1)[0], np.where(changes == -1)[0])]


def caption_grid(gray, lines, scale):
    """Find repeated glyph bands above aligned captions on a standalone scan."""
    if len(lines) < 6 or sum(bool(_ELECTRICAL_LABEL.search(normalize(t))) for t, _ in lines) < 3:
        return []
    text = [(t, [v * scale for v in box]) for t, box in lines if len(normalize(t)) >= 3]
    if not text:
        return []
    font = float(np.median([b[3] - b[1] for _, b in text]))
    if font < 5:
        return []
    ink = gray < 155
    # Require white vertical gutters across the whole page, as well as a
    # uniform column pitch. This deliberately excludes annotated floor plans.
    gaps = [(a, b) for a, b in _ranges(~ink.any(axis=0)) if b - a >= 0.9 * font]
    if not 3 <= len(gaps) <= 13 or gaps[0][0] != 0 or gaps[-1][1] != gray.shape[1]:
        return []
    edges = [(a + b) // 2 for a, b in gaps]
    centers = [(gaps[i][1] + gaps[i + 1][0]) / 2 for i in range(len(gaps) - 1)]
    pitch = np.diff(centers)
    if pitch.min() < 4 * font or pitch.max() > 1.45 * pitch.min():
        return []
    bands = [(a, b) for a, b in _ranges(ink.any(axis=1)) if b - a > 2.25 * font]
    if not 2 <= len(bands) <= 32 or len(centers) * len(bands) > 256:
        return []
    rows = []
    for index, (top, bottom) in enumerate(bands):
        stop = bands[index + 1][0] if index + 1 < len(bands) else gray.shape[0]
        if stop - bottom < font or bottom - top > 12 * font:
            return []
        for left, right in zip(edges, edges[1:]):
            captions = [
                (t, b)
                for t, b in text
                if left < (b[0] + b[2]) / 2 < right and bottom <= (b[1] + b[3]) / 2 < stop
            ]
            if not captions or captions[0][1][1] - bottom > 3 * font:
                continue
            description = " ".join(t for t, _ in captions)
            if len(description) > 160 or len(captions) > 5:
                continue
            x, y, w, h = cv2.boundingRect(ink[top:bottom, left:right].astype(np.uint8))
            if min(w, h) < 3 or h < font or w > 0.85 * (right - left):
                continue
            center = left + x + w / 2
            if abs(center - (captions[0][1][0] + captions[0][1][2]) / 2) > 0.2 * (right - left):
                continue
            pad = max(2, round(font * 0.20))
            box = [
                max(0, left + x - pad),
                max(0, top + y - pad),
                min(gray.shape[1], left + x + w + pad),
                min(gray.shape[0], top + y + h + pad),
            ]
            label = union([b for _, b in captions])
            rows.append((description, [v / scale for v in box], "electrical", "ocr_grid",
                         [v / scale for v in label]))
    if len(rows) < max(6, 0.85 * len(centers) * len(bands)):
        return []
    return rows


# How far right of the legend heading a description may start, in text heights.
DESCRIPTION_REACH = 15


def _aligned(found):
    """Legend descriptions share a left edge. With three rows or more, drop a row whose
    description lines up with no other: OCR read it from inside a symbol drawing."""
    if len(found) < 3:
        return [(d, g, b) for d, g, b, _ in found]
    return [
        (d, g, b)
        for i, (d, g, b, h) in enumerate(found)
        if any(abs(b[0] - o[2][0]) <= 0.6 * max(h, o[3]) for j, o in enumerate(found) if j != i)
    ]


class LegendBudgetExceeded(ValueError):
    """Too many automatic legend rows on one page. Manual regions still apply."""


def legend_rows(gray, lines, vectors, page):
    if len(lines) > 50_000:
        raise ValueError("Page text budget exceeded")
    headings = [(t, b) for t, b in lines if HEADING.search(normalize(t))]
    if len(headings) > 64:
        raise ValueError("Legend heading budget exceeded")
    bounds = page["extent"]
    if not headings and page.get("method") in ("ocr", "pdf_and_ocr"):
        grid = caption_grid(gray, lines, page["render_scale"])
        if grid:
            return grid, [bounds]
    exclusions, rows = list(_title_blocks(lines, vectors, bounds)), []
    seen = 0  # every row read, kept or not: the budget below judges the sheet
    for title, head in headings:
        hh = max(2, head[3] - head[1])
        column_left = max(0, head[0] - 5 * hh)
        column_right = min(
            [b[0] - hh for _, b in headings if b[0] > head[2] and abs(head[1] - b[1]) < hh * 2]
            + [bounds[2]]
        )
        last_y = head[3]
        members = [head]
        found = []
        for description, box in lines:
            if box[1] < head[3] - 0.2 * hh or not column_left <= box[0] < column_right:
                continue
            if box[1] - last_y > 6 * hh:
                break
            if HEADING.search(normalize(description)) or NON_COUNTABLE.search(
                normalize(description)
            ):
                if abs(box[0] - head[0]) < 2 * hh:
                    break
                continue
            h = max(2, box[3] - box[1])
            cy = (box[1] + box[3]) / 2
            scope = [
                max(column_left, box[0] - 7 * h),
                max(0, cy - 1.55 * h),
                box[0] - h * 0.16,
                min(bounds[3], cy + 1.55 * h),
            ]
            # Native labels can include table headers like "Description".
            if len(description) > 512 or len(normalize(description)) < 2:
                continue
            if normalize(description) in {"description", "symbol", "descripcion"}:
                last_y = box[3]
                continue
            # For CAD prefer exact INSERT geometry over clipping a tall glyph
            # to the OCR text height. Ignore text inside the block itself.
            inserts = (
                [
                    v["bbox"]
                    for v in vectors
                    if v["type"] == "INSERT"
                    and scope[0] <= v["bbox"][0] < v["bbox"][2] <= scope[2]
                    and v["bbox"][1] <= cy <= v["bbox"][3]
                ]
                if page["method"] == "dxf"
                else []
            )
            glyph = (
                max(inserts, key=lambda b: b[2] - b[0])
                if inserts
                else ink_box(gray, scope, page["render_scale"], h)
            )
            if not glyph or glyph[2] - glyph[0] < 2 or glyph[3] - glyph[1] < 2:
                continue
            pad = max(0.8, h * 0.1)
            glyph = [
                max(0, glyph[0] - pad),
                max(0, glyph[1] - pad),
                min(bounds[2], glyph[2] + pad),
                min(bounds[3], glyph[3] + pad),
            ]
            if seen >= 256:
                raise LegendBudgetExceeded("Symbol extraction budget exceeded")
            seen += 1
            found.append((description, glyph, box, h))
            last_y = box[3]
        # A description sits beside its symbol, just right of the heading. Text far to
        # the right of it (a parameter table on the same sheet) is not a legend row. The
        # budget above still counts those rows, so a dense sheet stays manual.
        near = [f for f in found if f[2][0] - head[0] <= DESCRIPTION_REACH * f[3]]
        for description, glyph, box in _aligned(near):
            rows.append((description, glyph, discipline(title), page["method"], box))
            members.extend([glyph, box])
        exclusions.append(union(members))
    width, height = bounds[2] - bounds[0], bounds[3] - bounds[1]
    for title, box in lines:
        if len(exclusions) > 512:
            raise ValueError("Exclusion region budget exceeded")
        if not _non_countable_title(title):
            continue
        # A sheet named as a schedule or details sheet is not counted at all.
        if box[0] > bounds[0] + 0.6 * width and box[1] > bounds[1] + 0.8 * height:
            exclusions.append(bounds)
            break
        # Elsewhere exclude only the table or detail frame around the title. A title
        # with no frame cannot be bounded, so it leaves the plan countable.
        frames = [
            p["bbox"]
            for p in vectors
            if inside(box, p["bbox"])
            and (p["bbox"][2] - p["bbox"][0]) * (p["bbox"][3] - p["bbox"][1]) < 0.4 * width * height
        ]
        if frames:
            exclusions.append(min(frames, key=lambda b: (b[2] - b[0]) * (b[3] - b[1])))
    return rows, exclusions
