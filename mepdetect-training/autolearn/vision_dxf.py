"""DXF modelspace discovery. Read block geometry and transformations before plotting."""

from __future__ import annotations

import hashlib
import json
import math

import cv2
import numpy as np

from .vision_pages import serial


def cad_box(box, page, *, inverse=False):
    """Convert XYXY between the plotted image and CAD world coordinates (+Y up)."""
    if "cad_extent" not in page:
        return list(box)
    x0, y0, x1, y1 = page["cad_extent"]
    width, height = page["extent"][2:]
    sx, sy = (x1 - x0) / width, (y1 - y0) / height
    a, b, c, d = box
    if inverse:
        return [(a - x0) / sx, (y1 - d) / sy, (c - x0) / sx, (y1 - b) / sy]
    return [x0 + a * sx, y1 - d * sy, x0 + c * sx, y1 - b * sy]


def _inventory(doc):
    """Keep source DXF tags. Expand instance transforms, never mutate the drawing."""
    from ezdxf import bbox
    from ezdxf.lldxf.tagwriter import TagCollector
    from ezdxf.math import Matrix44

    definitions, inserts, lines = {}, [], []
    tag_count = 0
    for block in doc.blocks:
        entities = []
        for entity in block:
            if entity.dxftype() in {"IMAGE", "PDFUNDERLAY", "DGNUNDERLAY", "DWFUNDERLAY"}:
                raise ValueError("DXF external images or underlays are not allowed")
            if block.is_any_layout:
                continue
            tags = [
                [code, value.hex() if isinstance(value, bytes) else serial(value)]
                for code, value in TagCollector.dxftags(entity)
            ]
            tag_count += len(tags)
            if tag_count > 500_000:
                raise ValueError("DXF block definition budget exceeded")
            definition = dict(type=entity.dxftype(), layer=entity.dxf.layer, tags=tags)
            if entity.dxftype() == "INSERT":
                definition["block_name"] = entity.dxf.name
            entities.append(definition)
        if not block.is_any_layout:
            definitions[block.name] = dict(base=list(block.block.dxf.base_point), entities=entities)

    expanded = 0

    def visit(entities, matrix, ancestry):
        nonlocal expanded
        if len(ancestry) > 16:
            raise ValueError("DXF nesting limit exceeded")
        for entity in entities:
            expanded += 1
            if expanded > 120_000:
                raise ValueError("DXF expansion budget exceeded")
            kind = entity.dxftype()
            if kind == "INSERT":
                name = entity.dxf.name
                if name.casefold() in (n.casefold() for n in ancestry) or entity.block() is None:
                    raise ValueError("Recursive or missing DXF block definition")
                if entity.mcount > 5000:
                    raise ValueError("DXF multi-insert limit exceeded")
                for ref in entity.multi_insert() if entity.mcount > 1 else [entity]:
                    if len(inserts) >= 10_000:
                        raise ValueError("DXF instance limit exceeded")
                    transform = ref.matrix44() @ matrix
                    # Descend before calling bbox.extents, which also expands nested INSERTs.
                    visit(ref.block(), transform, ancestry + [name])
                    bounds = bbox.extents([ref], fast=True)
                    if not bounds.has_data:
                        continue
                    corners = [
                        matrix.transform((x, y, 0))
                        for x in (bounds.extmin.x, bounds.extmax.x)
                        for y in (bounds.extmin.y, bounds.extmax.y)
                    ]
                    world = [op(p[i] for p in corners) for op in (min, max) for i in (0, 1)]
                    inserts.append(
                        dict(
                            type=kind,
                            name=name,
                            parents=ancestry,
                            layer=ref.dxf.layer,
                            attributes={a.dxf.tag: a.dxf.text for a in ref.attribs},
                            matrix=list(transform),
                            rotation=float(ref.dxf.rotation),
                            scales=[
                                float(ref.dxf.xscale),
                                float(ref.dxf.yscale),
                                float(ref.dxf.zscale),
                            ],
                            world_bbox=world,
                            items=[["INSERT", name]],
                        )
                    )
            elif kind in ("TEXT", "MTEXT"):
                bounds = bbox.extents([entity], fast=True)
                if bounds.has_data:
                    points = [matrix.transform(v) for v in (bounds.extmin, bounds.extmax)]
                    world = [op(p[i] for p in points) for op in (min, max) for i in (0, 1)]
                    lines.append((entity.plain_text(), world))

    visit(doc.modelspace(), Matrix44(), [])
    return definitions, inserts, lines


def read_dxf(path, warnings):
    from ezdxf import recover
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.config import BackgroundPolicy, ColorPolicy, Configuration
    from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    doc, audit = recover.readfile(str(path))
    if audit.has_errors or not len(doc.modelspace()):
        raise ValueError("Empty or invalid DXF modelspace")
    definitions, inserts, lines = _inventory(doc)
    if audit.has_fixes:
        warnings.append("DXF recovered with structural fixes. Verify geometry.")
    figure = Figure(dpi=144)
    canvas = FigureCanvasAgg(figure)
    axes = figure.add_axes([0, 0, 1, 1])
    config = Configuration(background_policy=BackgroundPolicy.WHITE, color_policy=ColorPolicy.BLACK)
    Frontend(
        RenderContext(doc), MatplotlibBackend(axes, adjust_figure=False), config=config
    ).draw_layout(doc.modelspace())
    x0, x1 = map(float, axes.get_xlim())
    y0, y1 = map(float, axes.get_ylim())
    width, height = x1 - x0, y1 - y0
    if not math.isfinite(width * height) or min(width, height) <= 0:
        raise ValueError("Invalid DXF extent")
    factor = 2880 / max(width, height)
    figure.set_size_inches(
        max(1, round(width * factor)) / 144, max(1, round(height * factor)) / 144
    )
    axes.set_aspect("auto")
    canvas.draw()
    gray = cv2.cvtColor(np.asarray(canvas.buffer_rgba()), cv2.COLOR_RGBA2GRAY)
    figure.clear()
    page = dict(
        extent=[0, 0, gray.shape[1], gray.shape[0]],
        cad_extent=[x0, y0, x1, y1],
        coordinate_system="cad_world",
        method="dxf",
        rotation=0,
        render_scale=1,
        blocks=definitions,
    )
    lookup = {name.casefold(): block for name, block in definitions.items()}
    fingerprints = {}

    def fingerprint(name):
        # A parent BLOCK may keep its name and INSERTs while child geometry changes.
        key = name.casefold()
        if key not in fingerprints and key in lookup:
            block = lookup[key]
            children = [
                fingerprint(entity["block_name"])
                for entity in block["entities"]
                if entity["type"] == "INSERT"
            ]
            data = json.dumps([block, children], sort_keys=True).encode()
            fingerprints[key] = hashlib.sha256(data).hexdigest()
        return fingerprints.get(key)

    for ref in inserts:
        ref["bbox"] = cad_box(ref["world_bbox"], page, inverse=True)
        ref["definition_hash"] = fingerprint(ref["name"])
    lines = [(text, cad_box(box, page, inverse=True)) for text, box in lines]
    return gray, sorted(lines, key=lambda line: line[1][1]), inserts, page
