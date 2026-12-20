"""Learn local legend references and search a whole drawing set in two passes."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np
from PIL import Image

from .store import uid
from .vision_dxf import cad_box
from .vision_encoder import SymbolEncoder
from .vision_matching import contours, descriptor, iou, match_page
from .vision_pages import (
    LegendBudgetExceeded,
    crop,
    discipline,
    inside,
    legend_rows,
    normalize,
    read_pages,
)


def _save_image(directory, key, gray):
    name = key + ".png"
    with (directory / name).open("xb") as handle:
        Image.fromarray(gray).save(handle, format="PNG")
    return name


def _load_image(path):
    with Image.open(path) as image:
        return np.array(image.convert("L"))


def _revision(lines):
    for text, _ in lines:
        match = re.search(r"\bREV(?:ISION)?[\s.:#-]+([A-Z0-9]{1,3})\b", text.upper())
        if match:
            return match.group(1)
    return None


def _region(region, page):
    box = region["bbox"]
    if len(box) != 4 or not all(math.isfinite(n) for n in box):
        raise ValueError("Invalid region coordinates")
    if (
        not inside(box, page.get("cad_extent", page["extent"]))
        or box[0] >= box[2]
        or box[1] >= box[3]
    ):
        raise ValueError("Region outside page or empty")
    return cad_box(box, page, inverse=True)


def _symbol(directory, gray, lines, vectors, page, names, row):
    description, box, trade, method, *rest = row
    text_box = rest[0] if rest else None
    in_drawing = bool(rest[1]) if len(rest) > 1 else False
    ref = crop(gray, box, page["render_scale"])
    if min(ref.shape) < 3 or max(ref.shape) > 1024 or ref.std() < 3:
        if method == "manual":
            raise ValueError("Select a nonblank symbol between 3 and 1024 rendered pixels")
        return None
    paths = [p for p in vectors if inside(p["bbox"], box)]
    if len(paths) > 2000:
        raise ValueError("Symbol geometry exceeds budget")
    normalized = normalize(description)
    exact, aliases = names
    original = cad_box(box, page)
    key = uid()
    # Fraction of nonblank rows/columns is a crop quality signal, never a probability.
    ink = ref < ref.mean()
    occupancy = float(np.sqrt(ink.any(0).mean() * ink.any(1).mean()))
    # A tag is native text only. OCR reads the glyph's own strokes as words (two small
    # circles as "o" and "fo)"), and matching looks for tags in native text only, so an
    # OCR tag would reject every occurrence of the symbol.
    native = lines[: page.get("native_lines", len(lines))]
    return dict(
        id=key,
        page=page["page"],
        description=description,
        normalized_description=normalized,
        discipline=trade,
        method=method,
        status="REVIEW_REQUIRED",
        class_id=exact.get(description.casefold(), aliases.get(normalized)),
        bbox=original,
        original_bbox=original,
        vector=paths,
        descriptor=descriptor(ref),
        contours=contours(ref),
        embedded_text=[t for t, b in native if inside(b, box)],
        embedded_text_boxes=[b for _, b in native if inside(b, box)],
        # Where the description is written, in the same units as bbox.
        text_bbox=cad_box(text_box, page) if text_box else None,
        # Cut from the drawing where the symbol is drawn, not from a legend.
        in_drawing=in_drawing,
        orientation=0,
        scale=1.0,
        render_scale=page["render_scale"],
        coordinate_system=page["coordinate_system"],
        confidence=occupancy,
        raster_path=_save_image(directory, key, ref),
    )


def _sheet_furniture(candidates, pages, band=0.12, bucket=4.0):
    """Drop marks a title block repeats at one border position across a sheet set.

    A device rarely sits at the same coordinates on most sheets, and never as part
    of the border band where title blocks live. Typical floors repeat inside the
    drawing area, which this leaves alone.
    """
    searched = [p for p in pages if p["extent"] not in p.get("exclusions", [])]
    if len(searched) < 3:
        return candidates, 0
    extents = {p["page"]: p["extent"] for p in pages}

    def key(row):
        return row.get("symbol_id"), tuple(round(v / bucket) for v in row["bbox"])

    def on_border(row):
        x0, y0, x1, y1 = extents[row["page"]]
        mx, my = band * (x1 - x0), band * (y1 - y0)
        b = row["bbox"]
        return b[0] < x0 + mx or b[2] > x1 - mx or b[1] < y0 + my or b[3] > y1 - my

    sheets = {}
    for row in candidates:
        sheets.setdefault(key(row), set()).add(row["page"])
    limit = max(3, len(searched) / 2)
    kept = [r for r in candidates if not (len(sheets[key(r)]) >= limit and on_border(r))]
    return kept, len(candidates) - len(kept)


def _teacher(detector, gray, classes, check):
    """Tile a page for a local, already loaded YOLO detector."""
    names = detector.names
    values = [names[i] for i in range(len(names))]
    if not values or values != list(classes[: len(values)]):
        raise ValueError("Teacher taxonomy does not match the canonical class IDs")
    height, width = gray.shape
    predictions = []

    # Adjacent tiles overlap by 256px. match_page reconciles detections in page space.
    def offsets(side):
        return sorted(set(range(0, max(1, side - 1024), 768)) | {max(side - 1024, 0)})

    for y in offsets(height):
        for x in offsets(width):
            if check:
                check()
            tile = cv2.cvtColor(gray[y : y + 1024, x : x + 1024], cv2.COLOR_GRAY2BGR)
            results = detector.predict(source=tile, verbose=False, save=False, imgsz=1024)
            for result in results:
                if result.boxes is None:
                    continue
                for box, score, cls in zip(
                    result.boxes.xyxy.tolist(),
                    result.boxes.conf.tolist(),
                    result.boxes.cls.tolist(),
                ):
                    predictions.append(
                        dict(
                            class_id=int(cls),
                            score=float(score),
                            bbox=[v + (x if i % 2 == 0 else y) for i, v in enumerate(box)],
                        )
                    )
                    if len(predictions) > 10000:
                        raise ValueError("Teacher proposal budget exceeded")
    return predictions


def analyze(
    path,
    output_dir,
    classes=(),
    regions=(),
    library=(),
    detector=None,
    *,
    thresholds=None,
    check=None,
    ocr=True,
    matching=None,
    visual_prompt=None,
):
    """Write to a private staging directory. Caller publishes after successful completion.

    Only approved, same-project library entries with absolute resolved raster paths
    should be supplied. Regions use one-based pages and source coordinate units.
    """
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    exact = {name.casefold(): i for i, name in enumerate(classes)}
    if "" in exact or len(exact) != len(classes):
        raise ValueError("Ambiguous canonical class names")
    aliases = {}
    for i, name in enumerate(classes):
        alias = normalize(name)
        # Different punctuation can encode distinct classes. Resolve these by exact text only.
        if alias:
            aliases[alias] = None if alias in aliases else i
    names = exact, aliases
    if len(regions) > 128:
        raise ValueError("Too many manual regions")
    pages, symbols, candidates, warnings = [], [], [], []
    with TemporaryDirectory(dir=directory) as work:
        # Store page vectors on disk. A legend can follow the plans it explains.
        for number, (gray, lines, vectors, page) in enumerate(
            read_pages(Path(path), warnings, ocr), 1
        ):
            if check:
                check()
            key = uid()
            page.update(
                id=key,
                page=number,
                revision=_revision(lines),
                raster_path=_save_image(directory, key, gray),
            )
            try:
                rows, excluded = legend_rows(gray, lines, vectors, page)
            except LegendBudgetExceeded:
                # A dense legend sheet (abbreviation tables, notes) yields too many
                # automatic rows to trust. Keep its manual regions, skip its rows and
                # keep its symbols out of the counts.
                rows, excluded = [], [page["extent"]]
                warnings.append(
                    f"Page {number}: too many automatic legend rows. "
                    "Mark its symbols with manual regions."
                )
            manual = []
            for region in regions:
                if region["page"] != number:
                    continue
                box = _region(region, page)
                if region.get("kind") == "drop":
                    # Remove a wrong automatic reference; the area stays searchable.
                    rows = [row for row in rows if iou(row[1], box) < 0.45]
                    continue
                if not region.get("counted"):
                    # A legend reference is not a symbol to count. One marked on the
                    # symbol itself in the drawing is: its area stays searchable.
                    excluded.append(box)
                if region.get("kind") == "exclude":
                    rows = [row for row in rows if not inside(row[1], box)]
                    continue
                description = region.get("description", "").strip()
                if not normalize(description) or len(description) > 512:
                    raise ValueError("Manual references require a description")
                rows = [row for row in rows if iou(row[1], box) < 0.45]
                if region.get("replaces"):
                    old = _region(dict(bbox=region["replaces"]), page)
                    rows = [row for row in rows if iou(row[1], old) < 0.45]
                text = region.get("text_bbox")
                manual.append(
                    (
                        description,
                        box,
                        region.get("discipline") or discipline(description),
                        "manual",
                        _region(dict(bbox=text), page) if text else None,
                        bool(region.get("counted")),
                    )
                )
            for row in manual + rows:
                symbol = _symbol(directory, gray, lines, vectors, page, names, row)
                if symbol:
                    symbols.append(symbol)
            if len(symbols) + len(library) > 256:
                raise ValueError("Too many references for a single document search")
            page["exclusions"] = excluded
            pages.append(page)
            if "cad_extent" in page:
                page["inserts"] = vectors
            with (Path(work) / key).open("x", encoding="utf-8") as cache:
                json.dump([lines, vectors], cache, allow_nan=False)

        if any(not 1 <= r["page"] <= len(pages) for r in regions):
            raise ValueError("Region refers to a missing page")
        references = [(s, _load_image(directory / s["raster_path"])) for s in symbols]
        for symbol in library:
            if symbol["status"] != "APPROVED" or symbol["class_id"] not in range(len(classes)):
                raise ValueError(
                    "Only approved library entries with known class IDs may be matched"
                )
            references.append((symbol.copy(), _load_image(symbol["raster_path"])))
        if not references:
            warnings.append(
                "No legend references. Supply manual regions or an approved project library."
            )
        encoder = SymbolEncoder(references, check)
        for symbol, ref in references:
            symbol.update(embedding=encoder(ref), embedding_version=encoder.version)

        def teacher(gray):
            detections = _teacher(detector, gray, classes, check) if detector is not None else []
            if visual_prompt is not None:
                for pred in visual_prompt(gray, references):
                    detections.append(dict(pred, method="yoloe"))
            return detections

        skipped = {}
        for page in pages:
            if check:
                check()
            with (Path(work) / page["id"]).open(encoding="utf-8") as cache:
                lines, vectors = json.load(cache)
            gray = _load_image(directory / page["raster_path"])
            excluded = page["exclusions"]
            notes = []
            results = (
                []
                if page["extent"] in excluded
                else match_page(
                    gray,
                    page,
                    references,
                    excluded,
                    vectors,
                    lines,
                    teacher=teacher,
                    encoder=encoder,
                    thresholds=thresholds,
                    check=check,
                    notes=notes,
                    **(matching or {}),
                )
            )
            for note in notes:
                skipped.setdefault(note, []).append(str(page["page"]))
            for n, row in enumerate(results):
                if check and n % 50 == 0:
                    check()
                if len(candidates) >= 10000:
                    raise ValueError("Document proposal budget exceeded")
                key = uid()
                patch = crop(gray, row["bbox"], page["render_scale"])
                row.update(
                    id=key,
                    page=page["page"],
                    bbox=cad_box(row["bbox"], page),
                    raster_path=_save_image(directory, key, patch),
                )
                candidates.append(row)
            if "cad_extent" in page:
                page["exclusions"] = [cad_box(b, page) for b in excluded]
                page["extent"] = page.pop("cad_extent")
        warnings.extend(f"{note} Pages {', '.join(found)}." for note, found in skipped.items())
    candidates, furniture = _sheet_furniture(candidates, pages)
    if furniture:
        warnings.append(
            f"Ignored {furniture} proposals that repeat at one border position on most "
            "sheets (title block)."
        )
    return dict(
        pages=pages,
        symbols=symbols,
        candidates=candidates,
        warnings=warnings,
        encoder=dict(version=encoder.version, triplet_loss=encoder.loss),
    )
