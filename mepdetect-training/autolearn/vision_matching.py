"""Bounded local recognition and review rules. All scores are similarities."""

from __future__ import annotations

import math
from collections import defaultdict

import cv2
import numpy as np

from .vision_pages import crop, inside, intersect, normalize, union


def descriptor(gray):
    mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    hu = cv2.HuMoments(cv2.moments(mask, binaryImage=True)).ravel()
    return (np.sign(hu) * -np.log10(np.abs(hu) + 1e-20)).round(5).tolist()


def contours(gray):
    """Outer compactness, relative fill and number of interior contours."""
    mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    paths, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if not paths:
        return [0.0, 0.0, 0.0]
    outer = max(paths, key=cv2.contourArea)
    area = cv2.contourArea(outer)
    perimeter = cv2.arcLength(outer, True)
    holes = sum(int(h[-1] >= 0 and cv2.contourArea(p) > 2) for p, h in zip(paths, hierarchy[0]))
    return [4 * math.pi * area / max(1.0, perimeter**2), area / gray.size, float(holes)]


def uid_for_class(symbol):
    return (
        ("id", symbol["class_id"])
        if symbol["class_id"] is not None
        else ("unmapped", symbol["normalized_description"])
    )


def iou(a, b):
    overlap = intersect(a, b)
    area = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1])
    return overlap / max(1e-6, area - overlap)


# Share of a reference's strokes that must have ink nearby for a picture match
# without vector strokes to check (scans, raster references). Real matches on a
# scanned single-line diagram cover 0.98-1.0; circle tags and table cells 0.65-0.77.
MIN_INK_COVERAGE = 0.9
# A correlation below WEAK_MATCH must cover all of the strokes (WEAK_MATCH_COVERAGE
# allows for rounding). On a scanned single-line diagram every true match below 0.75
# (unit fuses, switches, transformers at 0.67-0.72) covered 1.0; circle tags with a
# leader line covered 0.90-0.92, a ground symbol 0.93, and a thick bus crossed by a
# wire, read as a surge arrester, 0.957-0.986.
WEAK_MATCH, WEAK_MATCH_COVERAGE = 0.75, 0.99
# Extra template scales on scanned pages, where no vector index can rescale the
# legend: unit symbols are often drawn about half the size of their legend glyph,
# and a small legend can show its symbols at half the size used on the diagram.
# A main transformer can be drawn at 2.5 times its legend glyph.
SCAN_SCALES = (0.55, 1.5, 2.0, 2.5)
# On those pages a near miss (a peak from NEAR_MISS up to the match threshold) is
# searched again around itself at these fractions of its scale: a thin-lined box
# drawn 20 % larger than its legend scores 0.65 at a 25 % larger template and 0.94
# at the right one. Unit breakers drawn at half their legend size peak at 0.49-0.52
# at the 0.55 scale and score 0.78-0.87 at the right one.
NEAR_MISS, REFINE = 0.45, (0.88, 0.91, 0.94, 0.97, 1.03, 1.06, 1.09, 1.12)


class ProposalBudget(ValueError):
    """One reference matches too much of a page to be a symbol (a bare line or box)."""


def ink(gray):
    """Mean of the darkest 2 % of pixels: the stroke tone, whatever the symbol's size."""
    values = np.sort(gray.ravel())
    return float(values[: max(3, values.size // 50)].mean()) if values.size else 255.0


def letters(text):
    """Tag signature: its letters, or '#' for a numeric tag. T3 and T12 share 'T'."""
    signature = "".join(ch for ch in text.upper() if ch.isalpha())
    return signature or ("#" if any(ch.isdigit() for ch in text) else "")


class TextIndex:
    def __init__(self, lines):
        self.lines = lines
        self.cells = defaultdict(list)
        for n, (_, b) in enumerate(lines):
            for x in range(int(b[0] // 64), int(b[2] // 64) + 1):
                for y in range(int(b[1] // 64), int(b[3] // 64) + 1):
                    self.cells[(x, y)].append(n)

    def near(self, box):
        found = {
            n
            for x in range(int(box[0] // 64), int(box[2] // 64) + 1)
            for y in range(int(box[1] // 64), int(box[3] // 64) + 1)
            for n in self.cells.get((x, y), ())
        }
        return [self.lines[n] for n in sorted(found) if intersect(self.lines[n][1], box) > 0]


def plausible(symbol, reference_ink, box, gray, scale, text, words=True):
    """Reject look-alikes that a correlation score cannot tell apart.

    A grey background wall correlates with a black symbol of the same shape, a
    word or table cell with a tag box. The symbol's own stroke tone and its tag
    text separate them.
    """
    patch = crop(gray, box, scale)
    if not patch.size or ink(patch) > reference_ink + 100:
        return False
    nearby = text.near(box)
    tags = {letters(t) for t in symbol.get("embedded_text") or []} - {""}
    if tags:
        return any(
            letters(t) in tags and intersect(b, box) >= 0.5 * (b[2] - b[0]) * (b[3] - b[1])
            for t, b in nearby
        )
    if not words:
        return True
    area = max(1e-6, (box[2] - box[0]) * (box[3] - box[1]))
    return sum(intersect(b, box) for _, b in nearby) / area < 0.3


def _same(a, b):
    return (
        a.shape == b.shape
        and min(a.shape) >= 3
        and a.std() >= 3
        and cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0] >= 0.95
    )


def poses(reference, rotations, mirror=True):
    """Distinct orientations to search: each rotation of the reference, then (with
    mirror) each rotation of its mirror image, skipping any that repeats an earlier one.

    Drawings place a symbol and its mirror image (a switch blade hinged above or
    below), which no rotation of the legend glyph reaches. A symmetric glyph (a box,
    a fuse) repeats itself under a half turn or a flip and is searched once.
    """
    if reference is None or not reference.size:
        return []
    kept, result = [], []
    for flip in (False, True) if mirror else (False,):
        image = np.ascontiguousarray(reference[:, ::-1]) if flip else reference
        angles = []
        for angle in rotations:
            turned = np.ascontiguousarray(np.rot90(image, k=int(angle) // 90))
            if not any(_same(turned, other) for other in kept):
                kept.append(turned)
                angles.append(angle)
        if angles:
            result.append((flip, image, angles))
    return result


def ink_coverage(reference, patch, angle):
    """Share of the reference's strokes with ink near them in the patch.

    The raster counterpart of `_covers`: a correlation peak on a circle tag or a
    table rule can score like the symbol, but the symbol's own strokes are not there.
    Extra strokes in the patch (wires, labels) do not count against it.
    """
    if reference is None or not reference.size or not patch.size:
        return 0.0
    ref = np.ascontiguousarray(np.rot90(reference, k=int(angle) // 90))
    ref = cv2.resize(ref, (patch.shape[1], patch.shape[0]), interpolation=cv2.INTER_AREA)
    level = (255 + ink(ref)) / 2
    strokes = ref < level
    if not strokes.any():
        return 0.0
    # distance from every pixel to the nearest ink pixel of the patch
    distance = cv2.distanceTransform((patch >= level).astype(np.uint8), cv2.DIST_L2, 3)
    reach = max(1.5, 0.08 * min(patch.shape))
    return float((distance[strokes] <= reach).mean())


def stroke_width(image):
    """Mean stroke width of a glyph in pixels: twice its ink area over its outline."""
    ink = (image < 128).astype(np.uint8)
    outline = int((ink - cv2.erode(ink, np.ones((3, 3), np.uint8))).sum())
    return 2.0 * int(ink.sum()) / outline if outline else 1.0


def sample(image, w, h, factor):
    """The template resized to w x h. A drawing keeps one line weight whatever the
    size of its symbols, so an enlarged template has its strokes thinned back toward
    the legend's width: a transformer drawn 2.5 times its glyph scored 0.71 with the
    strokes enlarged and 0.84 with them thinned."""
    resized = cv2.resize(image, (w, h), interpolation=cv2.INTER_AREA)
    thin = int((factor - 1) * stroke_width(image) / 2)
    if thin < 1:
        return resized
    # Ink is dark: a grey dilation thins it. Keep strokes at least two pixels wide.
    thin = min(thin, max(0, int((factor * stroke_width(image) - 2) / 2)))
    return cv2.dilate(resized, np.ones((2 * thin + 1, 2 * thin + 1), np.uint8)) if thin else resized


# A symbol drawn along an oblique wire (a fuse cutout hangs about 30 degrees off
# vertical) escapes the quarter-turn search. On scanned sheets the oblique straight
# strokes are hints: each reference is searched turned to their angle, only around
# them. Strokes closer than OBLIQUE_MIN degrees to an axis are left to that search.
OBLIQUE_MIN, OBLIQUE_STROKE, OBLIQUE_HINTS = 10, 12, 600


def oblique_hints(gray, scale):
    """Oblique straight strokes of a page, by angle off the nearest axis (whole
    degrees, clockwise): {angle: [x0, y0, x1, y1] boxes in pixels}."""
    ink_mask = (gray < 128).astype(np.uint8) * 255
    length = round(OBLIQUE_STROKE * scale)
    found = []
    # In tiles: over a whole sheet the probabilistic transform missed the sides of a
    # fuse cutout that it finds in a window around it.
    for top in range(0, ink_mask.shape[0], 512 - 2 * length):
        for left in range(0, ink_mask.shape[1], 512 - 2 * length):
            tile = ink_mask[top : top + 512, left : left + 512]
            lines = cv2.HoughLinesP(tile, 1, np.pi / 180, threshold=max(8, length),
                                    minLineLength=length, maxLineGap=1)
            found += [(q[0][0] + left, q[0][1] + top, q[0][2] + left, q[0][3] + top)
                      for q in ([] if lines is None else lines)]
    oblique_ = []
    for f in found:
        x0, y0, x1, y1 = (int(v) for v in f)
        turn = math.degrees(math.atan2(y1 - y0, x1 - x0)) % 90
        if OBLIQUE_MIN <= turn <= 90 - OBLIQUE_MIN:
            oblique_.append((math.hypot(x1 - x0, y1 - y0), round(turn), [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]))
    # The longest first: axis strokes are left out before the cap, not after it.
    hints = defaultdict(list)
    for _, turn, box in sorted(oblique_, key=lambda o: -o[0])[:OBLIQUE_HINTS]:
        hints[turn].append(box)
    return dict(hints)


def turned(image, degrees):
    """The image turned clockwise by degrees on a canvas that holds all of it."""
    h, w = image.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), -degrees, 1.0)
    cos, sin = abs(m[0, 0]), abs(m[0, 1])
    size = (int(math.ceil(w * cos + h * sin)), int(math.ceil(w * sin + h * cos)))
    m[0, 2] += size[0] / 2 - w / 2
    m[1, 2] += size[1] / 2 - h / 2
    return cv2.warpAffine(image, m, size, flags=cv2.INTER_LINEAR, borderValue=255)


def oblique(gray, template, rotations, scales, hints, check=None):
    """Matches of the template turned to the angle of oblique strokes, searched around
    those strokes only. Yields (box, score, angle, scale) like templates(); a match
    must show every stroke of the turned template."""
    for angle in rotations:
        rotated = np.ascontiguousarray(np.rot90(template, k=angle // 90))
        for scale in scales:
            w, h = round(rotated.shape[1] * scale), round(rotated.shape[0] * scale)
            if min(w, h) < 5 or max(w, h) > 512:
                continue
            resized = sample(rotated, w, h, scale)
            if resized.std() < 3:
                continue
            for turn, boxes in hints.items():
                if check:
                    check()
                sample_ = turned(resized, turn)
                th, tw = sample_.shape
                seen = []
                for x0, y0, x1, y1 in boxes:
                    left, top = max(0, x0 - tw), max(0, y0 - th)
                    window = gray[top : y1 + th, left : x1 + tw]
                    if window.shape[0] < th or window.shape[1] < tw:
                        continue
                    _, score, _, (x, y) = cv2.minMaxLoc(
                        cv2.matchTemplate(window, sample_, cv2.TM_CCOEFF_NORMED)
                    )
                    box = [left + x, top + y, left + x + tw, top + y + th]
                    if score < 0.67 or box in seen:
                        continue
                    seen.append(box)
                    coverage = ink_coverage(sample_, gray[box[1] : box[3], box[0] : box[2]], 0)
                    if coverage >= (MIN_INK_COVERAGE if score >= WEAK_MATCH else WEAK_MATCH_COVERAGE):
                        yield box, float(score), (angle + turn) % 360, scale


def _refine(gray, rotated, box, scale):
    """Best match at a scale near `scale`, in a window around a near-miss box."""
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    best = None
    for ratio in REFINE:
        factor = scale * ratio
        w, h = round(rotated.shape[1] * factor), round(rotated.shape[0] * factor)
        if min(w, h) < 5 or max(w, h) > 512:
            continue
        margin = max(2, round(0.1 * max(w, h)))
        x0, y0 = max(0, int(cx - w / 2) - margin), max(0, int(cy - h / 2) - margin)
        window = gray[y0 : y0 + h + 2 * margin, x0 : x0 + w + 2 * margin]
        if window.shape[0] < h or window.shape[1] < w:
            continue
        resized = sample(rotated, w, h, factor)
        if resized.std() < 3:
            continue
        _, score, _, (x, y) = cv2.minMaxLoc(
            cv2.matchTemplate(window, resized, cv2.TM_CCOEFF_NORMED)
        )
        if score >= 0.67 and (best is None or score > best[1]):
            best = [x0 + x, y0 + y, x0 + x + w, y0 + y + h], float(score), factor
    return best


def templates(gray, template, rotations, scales, check=None, refine=False):
    """Correlation peaks of the template, each rotation and scale. With refine, near
    misses are searched again at nearby scales (at most 64 per tile)."""
    for angle in rotations:
        rotated = np.ascontiguousarray(np.rot90(template, k=angle // 90))
        for scale in scales:
            if check:
                check()
            w, h = round(rotated.shape[1] * scale), round(rotated.shape[0] * scale)
            if min(w, h) < 5 or max(w, h) > 512 or w > gray.shape[1] or h > gray.shape[0]:
                continue
            resized = sample(rotated, w, h, scale)
            if resized.std() < 3:
                continue
            # Overlap tiles by w-1 / h-1 to retain occurrences crossing their boundary.
            for y in range(0, gray.shape[0] - h + 1, 768):
                for x in range(0, gray.shape[1] - w + 1, 768):
                    tile = gray[y : y + 768 + h - 1, x : x + 768 + w - 1]
                    scores = cv2.matchTemplate(tile, resized, cv2.TM_CCOEFF_NORMED)
                    peaks = scores == cv2.dilate(scores, np.ones((5, 5), np.uint8))
                    ys, xs = np.where(peaks & (scores >= 0.67))
                    if len(xs) > 2048:
                        raise ProposalBudget(
                            "Template proposal budget exceeded; narrow sheet selection"
                        )
                    for yy, xx in zip(ys, xs):
                        left, top = x + int(xx), y + int(yy)
                        yield [left, top, left + w, top + h], float(scores[yy, xx]), angle, scale
                    if not refine:
                        continue
                    ys, xs = np.where(peaks & (scores >= NEAR_MISS) & (scores < 0.67))
                    for n in np.argsort(-scores[ys, xs])[:64]:
                        left, top = x + int(xs[n]), y + int(ys[n])
                        found = _refine(gray, rotated, [left, top, left + w, top + h], scale)
                        if found:
                            yield found[0], found[1], angle, found[2]


def _ops(path):
    # PyMuPDF 1.23 stores a closing edge implicitly for some rotated polylines.
    # Later releases can supply that edge explicitly. Keep the source intact.
    ops = path["items"]
    if (
        path.get("closePath")
        and len(ops) >= 2
        and all(i[0] in ("c", "l") for i in ops)
        and ops[-1][-1] != ops[0][1]
        and all(a[-1] == b[1] for a, b in zip(ops, ops[1:]))
    ):
        return [*ops, ["l", ops[-1][-1], ops[0][1]]]
    return ops


def _edges(path):
    """Use four points per primitive so curves retain their control points."""
    for op, *args in _ops(path):
        if op == "c":
            yield args
        elif op == "l":
            yield [args[0], args[0], args[1], args[1]]
        elif op in ("re", "qu"):
            if op == "re":
                x, y, r, b = args[0]
                corners = [(x, y), (x, b), (r, b), (r, y)]
            else:
                ul, ur, ll, lr = args[0]
                corners = [ul, ur, lr, ll]
            for a, b in zip(corners, corners[1:] + corners[:1]):
                yield [a, a, b, b]


def _key(paths):
    operations = [i[0] for p in paths for i in _ops(p)]
    return (
        operations.count("c"),
        operations.count("l") + 4 * (operations.count("re") + operations.count("qu")),
    )


def geometry_signature(paths, box):
    """Normalize strokes under translation and uniform scale, keeping fill type."""
    center = np.array([(box[0] + box[2]) / 2, (box[1] + box[3]) / 2])
    size = max(0.001, box[2] - box[0], box[3] - box[1])
    rows = [(p["type"], edge) for p in paths for edge in _edges(p)]
    if not 0 < len(rows) <= 64:
        return None
    # A stroke is not interchangeable with a filled area of the same shape.
    fills = np.array(["f" in kind for kind, _ in rows], np.float32)
    points = (np.array([edge for _, edge in rows]) - center) / size
    return points, fills


def _compare(ref, observed, angles):
    """Symmetric max nearest-edge distance, independent of path order and direction."""
    source, fill = ref
    actual, other_fill = observed
    mismatch = fill[:, None] != other_fill[None, :]
    best = (float("inf"), 0)
    for angle in angles:
        rotated = source
        for _ in range(angle // 90):
            rotated = np.stack([rotated[..., 1], -rotated[..., 0]], axis=-1)
        direct = np.abs(rotated[:, None] - actual).max(axis=(2, 3))
        reverse = np.abs(rotated[:, None] - actual[:, ::-1]).max(axis=(2, 3))
        d = np.minimum(direct, reverse) + mismatch
        distance = max(d.min(axis=0).max(), d.min(axis=1).max())
        best = min(best, (float(distance), angle))
    return best


def _covers(ref, observed, angle):
    """Distance from the worst reference edge to its nearest observed edge.

    One-sided: the page may add strokes (a G or WP mark, a wire), but every
    stroke of the legend symbol must be there.
    """
    source, fill = ref
    actual, other_fill = observed
    for _ in range(angle // 90 % 4):
        source = np.stack([source[..., 1], -source[..., 0]], axis=-1)
    direct = np.abs(source[:, None] - actual).max(axis=(2, 3))
    reverse = np.abs(source[:, None] - actual[:, ::-1]).max(axis=(2, 3))
    d = np.minimum(direct, reverse) + (fill[:, None] != other_fill[None, :])
    return float(d.min(axis=1).max())


def _place(ref, anchor, found, quarter, scale):
    """Map the reference box through the anchor match: turn, scale, translate."""
    ax, ay = (anchor[0] + anchor[2]) / 2, (anchor[1] + anchor[3]) / 2
    fx, fy = (found[0] + found[2]) / 2, (found[1] + found[3]) / 2
    xs, ys = [], []
    for x, y in ((ref[0], ref[1]), (ref[2], ref[3])):
        dx, dy = x - ax, y - ay
        for _ in range(quarter):
            dx, dy = dy, -dx
        xs.append(fx + dx * scale)
        ys.append(fy + dy * scale)
    return [min(xs), min(ys), max(xs), max(ys)]


class GeometryIndex:
    def __init__(self, paths):
        self.cells = defaultdict(list)
        self.anchors = defaultdict(list)
        ends = defaultdict(list)
        for p in paths:
            if p["type"] == "INSERT":
                continue
            b = p["bbox"]
            self.cells[(int(b[0] // 64), int(b[1] // 64))].append(p)
            # Straight strokes have no area yet make the steadiest anchors.
            if b[2] > b[0] or b[3] > b[1]:
                self.anchors[_key([p])].append(b)
            # Some exporters split an outline into two half-arcs or open paths.
            ops = _ops(p)
            if not 1 <= len(ops) <= 8 or not all(i[0] in ("l", "c") for i in ops):
                continue
            first, last = [tuple(round(n, 2) for n in pt) for pt in (ops[0][1], ops[-1][-1])]
            if first != last:
                pair = tuple(sorted([first, last]))
                for other in ends[pair][:4]:
                    box = union([b, other["bbox"]])
                    if min(box[2] - box[0], box[3] - box[1]) > 0:
                        self.anchors[_key([p, other])].append(box)
                ends[pair].append(p)

    def query(self, box):
        if (box[2] - box[0] + 64) * (box[3] - box[1] + 64) > 4096**2:
            return []
        return [
            p
            for x in range(int(box[0] // 64), int(box[2] // 64) + 1)
            for y in range(int(box[1] // 64), int(box[3] // 64) + 1)
            for p in self.cells.get((x, y), ())
            if inside(p["bbox"], box)
        ]

    def proposals(self, symbol, rotations):
        paths = symbol.get("vector") or []
        if not paths or paths[0]["type"] == "INSERT" or symbol.get("embedded_text"):
            return
        # Anchor on the longest stroke. Curves exported as many short segments give
        # tiny pieces whose aspect ratio is mostly rounding noise.
        anchor = max(
            paths, key=lambda p: (p["bbox"][2] - p["bbox"][0]) + (p["bbox"][3] - p["bbox"][1])
        )
        a = anchor["bbox"]
        width, height = a[2] - a[0], a[3] - a[1]
        length = max(width, height)
        if length <= 0.01:
            return
        straight = min(width, height) <= 0.02 * length
        ref = symbol["bbox"]
        expected = geometry_signature(paths, ref)
        if expected is None:
            return
        anchor_key = _key([anchor])
        if not sum(anchor_key):
            return
        expected_key = _key(paths)
        quarters = sorted({int(r) // 90 % 4 for r in rotations})
        for b in self.anchors.get(anchor_key, ()):
            bw, bh = b[2] - b[0], b[3] - b[1]
            for quarter in quarters:
                # A quarter turn swaps the anchor's width and height. Place the
                # symbol box with the same rotation _compare applies to the strokes.
                w, h = (width, height) if quarter % 2 == 0 else (height, width)
                if straight:
                    # Same axis; the length alone gives the scale.
                    long, short = (bw, bh) if w >= h else (bh, bw)
                    sx = long / length
                    if short > 0.05 * long + 0.05:
                        continue
                else:
                    if min(bw, bh) <= 0:
                        continue
                    sx, sy = bw / w, bh / h
                    if abs(sx / sy - 1) > 0.1:
                        continue
                if not 0.4 <= sx <= 2.5:
                    continue
                box = _place(ref, a, b, quarter, sx)
                neighbors = self.query(box)
                if _key(neighbors) != expected_key:
                    continue
                observed = geometry_signature(neighbors, box)
                if observed is None:
                    continue
                distance, angle = _compare(expected, observed, [quarter * 90])
                if distance <= 0.065:
                    yield box, sx, angle, 1 - 3 * distance

    def tagged(self, symbol, lines):
        """Match a tag box (T3, CP, VFD) through its text, then check its strokes.

        Tags change between instances (T3, T1, T12), so the text gives position and
        scale only; the outline must still match the legend's geometry.
        """
        paths = [p for p in symbol.get("vector") or [] if p["type"] != "INSERT"]
        texts = symbol.get("embedded_text") or []
        boxes = symbol.get("embedded_text_boxes") or []
        if not paths or not texts or len(boxes) != len(texts):
            return
        ref = symbol["bbox"]
        # Compare outlines in their own frame: the hand-drawn region adds margin.
        strokes = union([p["bbox"] for p in paths])
        expected = geometry_signature(paths, strokes)
        if expected is None or min(strokes[2] - strokes[0], strokes[3] - strokes[1]) <= 0:
            return
        tag, anchor = max(zip(texts, boxes), key=lambda tb: len(letters(tb[0])))
        signature, height = letters(tag), anchor[3] - anchor[1]
        if not signature or height <= 0:
            return
        expected_key = _key(paths)
        cx, cy = (anchor[0] + anchor[2]) / 2, (anchor[1] + anchor[3]) / 2
        for text, b in lines:
            if letters(text) != signature:
                continue
            factor = (b[3] - b[1]) / height
            if not 0.6 <= factor <= 1.6:
                continue
            x, y = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            box = [
                x + (ref[0] - cx) * factor,
                y + (ref[1] - cy) * factor,
                x + (ref[2] - cx) * factor,
                y + (ref[3] - cy) * factor,
            ]
            # A longer tag (T12 for T3) can widen its box a little.
            margin = 0.08 * max(box[2] - box[0], box[3] - box[1])
            neighbors = self.query([box[0] - margin, box[1] - margin, box[2] + margin, box[3] + margin])
            if _key(neighbors) != expected_key:
                continue
            found = union([p["bbox"] for p in neighbors])
            observed = geometry_signature(neighbors, found)
            if observed is None:
                continue
            distance, _ = _compare(expected, observed, [0])
            if distance <= 0.065:
                k = (found[2] - found[0]) / (strokes[2] - strokes[0])
                yield [
                    found[0] + (ref[0] - strokes[0]) * k,
                    found[1] + (ref[1] - strokes[1]) * k,
                    found[2] + (ref[2] - strokes[2]) * k,
                    found[3] + (ref[3] - strokes[3]) * k,
                ], k, 0, 1 - 3 * distance


def calibrate(verified, precision_target=0.95, min_support=10):
    """Rows must be independently adjudicated predictions on validation sources."""
    if not 0 < precision_target <= 1 or min_support < 1:
        raise ValueError("Invalid calibration bounds")
    groups = defaultdict(list)
    for row in verified:
        if row["split"] != "validation" or row["verified"] is not True or not row["source_group"]:
            raise ValueError(
                "Calibration requires identified independent verified validation groups"
            )
        score = float(row["score"])
        if not math.isfinite(score) or not 0 <= score <= 1 or type(row["correct"]) is not bool:
            raise ValueError("Invalid validation observation")
        if type(row["class_id"]) is not int or row["class_id"] < 0:
            raise ValueError("Canonical integer class ID required")
        groups[row["class_id"]].append((score, row["correct"], row["source_group"]))
    result = {}
    for class_id, rows in groups.items():
        if len({r[2] for r in rows}) < 2 or not any(not r[1] for r in rows):
            continue
        for cut in sorted({r[0] for r in rows}):
            selected = [r[1] for r in rows if r[0] >= cut]
            if len(selected) >= min_support and sum(selected) / len(selected) >= precision_target:
                result[class_id] = cut
                break
    return result


def status(class_id, score, margin, corroborated, thresholds):
    if class_id is None or margin < 0.06 or not math.isfinite(score + margin):
        return "UNKNOWN"
    if score < 0.69:
        return "REJECTED"
    cutoff = (thresholds or {}).get(class_id)
    if cutoff is not None and 0 <= cutoff <= 1 and corroborated and score >= cutoff:
        return "AUTO_ACCEPTED"
    return "REVIEW_REQUIRED"


def _nested(a, b):
    """The smaller box lies inside the larger one and is not much smaller: the same
    symbol found at two template scales, which IoU alone leaves apart."""
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    small, large = sorted((area_a, area_b))
    return small >= 0.35 * large and intersect(a, b) >= 0.8 * small


def _groups(detections):
    """Joint NMS across tiles, competing classes, scales and methods."""
    grid = defaultdict(set)
    groups = []
    for score, box, symbol, method, angle, factor, mirror in sorted(
        detections, key=lambda d: (-d[0], d[2].get("status") != "APPROVED")
    ):
        cells = [
            (x, y)
            for x in range(int(box[0] // 64), int(box[2] // 64) + 1)
            for y in range(int(box[1] // 64), int(box[3] // 64) + 1)
        ]
        nearby = set().union(*(grid[c] for c in cells))
        key = uid_for_class(symbol)
        group = next(
            (
                i
                for i in sorted(nearby)
                if iou(groups[i][0], box) >= 0.45
                or (key in groups[i][1] and _nested(groups[i][0], box))
            ),
            None,
        )
        if group is None:
            group = len(groups)
            groups.append((box, {}))
            for c in cells:
                grid[c].add(group)
        classes = groups[group][1]
        if key not in classes:
            classes[key] = dict(
                score=score, symbol=symbol, evidence={}, angle=angle, scale=factor, scales=set(),
                mirror=mirror,
            )
        classes[key]["evidence"].setdefault(method, score)
        if method == "template_ncc":
            classes[key]["scales"].add(round(factor, 3))
    return groups


def _rank(classes, patch, context, encoder):
    geometry = np.asarray(descriptor(patch))
    contour = np.asarray(contours(patch))
    normalized_context = {normalize(t) for t in context}
    embeddings = {}
    for item in classes.values():
        symbol = item["symbol"]
        evidence = item["evidence"]
        angle = item["angle"]
        if encoder and symbol.get("embedding"):
            pose = angle, item["mirror"]
            if pose not in embeddings:
                upright = np.rot90(patch, -int(angle // 90))
                embeddings[pose] = encoder(upright[:, ::-1] if item["mirror"] else upright)
            similarity = float(np.clip(np.dot(embeddings[pose], symbol["embedding"]), -1, 1))
            evidence["embedding"] = similarity
        distance = float(np.mean(np.abs(geometry - symbol["descriptor"])))
        item["shape_distance"] = distance
        evidence["shape"] = 1 / (1 + distance)
        if symbol.get("contours"):
            evidence["contour"] = 1 / (1 + float(np.mean(np.abs(contour - symbol["contours"]))))
        evidence["scales"] = len(item["scales"])
        # Nearby context can resolve identical variants only with a literal
        # description match. A bare tag shared across designs is insufficient.
        description = symbol["normalized_description"]
        if len(description) >= 3 and description in normalized_context:
            evidence["context"] = 1.0
            item["score"] = min(1.0, item["score"] + 0.08)
        elif len(classes) > 1 and any(
            c["symbol"]["normalized_description"] in normalized_context
            and len(c["symbol"]["normalized_description"]) >= 3
            for c in classes.values()
        ):
            item["score"] = max(0.0, item["score"] - 0.08)
    return sorted(classes.values(), key=lambda c: -c["score"])


def match_page(
    gray,
    page,
    symbols,
    excluded,
    vectors,
    lines,
    *,
    teacher=None,
    encoder=None,
    thresholds=None,
    check=None,
    methods=("template_ncc", "pdf_vector", "cad_block"),
    rotations=(0, 90, 180, 270),
    scales=(0.75, 1.0, 1.25),
    use_embedding=True,
    notes=None,
    per_symbol=3000,
):
    """Combine competing symbols at one location before removing duplicates.

    notes, when given, collects one line per reference skipped on this page.
    """
    scale = page["render_scale"]
    detections = []
    index = GeometryIndex(vectors)
    page_scales = tuple(scales) + (SCAN_SCALES if page.get("method") == "ocr" else ())
    text = TextIndex(lines[: page.get("native_lines", len(lines))])
    # On a scanned sheet every line is OCR, which also reads symbols as words.
    words = page.get("method") != "ocr"

    def add(found, symbol, box, score, method, angle=0, factor=1, mirror=False):
        if (
            not inside(box, page["extent"])
            or any(intersect(box, b) > 0 for b in excluded)
            or min(box[2] - box[0], box[3] - box[1]) <= 0
        ):
            return
        if max(box[2] - box[0], box[3] - box[1]) * scale > 2048:
            return
        if method != "cad_block" and not plausible(
            symbol, found["ink"], box, gray, scale, text, words
        ):
            return
        if method == "template_ncc" and found["shape"] is not None:
            # On a vector sheet a picture match must be backed by the strokes.
            neighbors = index.query(box)
            observed = geometry_signature(neighbors, box) if neighbors else None
            if observed is None or _covers(found["shape"], observed, angle) > 0.12:
                return
        if method == "template_ncc" and found["shape"] is None:
            reference = found["reference"][:, ::-1] if mirror else found["reference"]
            coverage = ink_coverage(reference, crop(gray, box, scale), angle)
            # A weak correlation must be confirmed by nearly all of the strokes.
            if coverage < (MIN_INK_COVERAGE if score >= WEAK_MATCH else WEAK_MATCH_COVERAGE):
                return
        if len(found["rows"]) >= per_symbol:
            raise ProposalBudget(symbol.get("description") or symbol.get("id"))
        found["rows"].append((score, list(box), symbol, method, angle, factor, mirror))

    hints = oblique_hints(gray, scale) if "template_ncc" in methods and not vectors else {}
    for symbol, reference in symbols:
        if check:
            check()
        found = dict(rows=[], ink=ink(reference) if reference is not None and reference.size else 0,
                     shape=_strokes(symbol, page), reference=reference)
        try:
            # A reference cut where the symbol is drawn has the drawing's size: the
            # extra scanned-sheet scales are for legend glyphs. At 2.5 times, a cut
            # potential transformer read the windings of a main transformer.
            _search(symbol, reference, found, add, gray, page, vectors, lines, index, check,
                    methods, rotations, tuple(scales) if symbol.get("in_drawing") else page_scales,
                    hints)
        except ProposalBudget:
            # A bare line or box matches everywhere. Skip it here, keep the rest.
            if notes is not None:
                notes.append(
                    f"Reference '{(symbol.get('description') or symbol.get('id', ''))[:60]}' "
                    "matches too much of the page to be a symbol; mark a more specific region."
                )
            continue
        if len(detections) + len(found["rows"]) > 30000:
            raise ValueError("Page exceeds proposal budget")
        detections.extend(found["rows"])
    if "template_ncc" in methods and not vectors:
        detections = _specific(detections, symbols, gray, scale, rotations, text, words, check)
    return _resolve(detections, gray, page, symbols, excluded, vectors, lines, teacher,
                    encoder, thresholds, check, methods, use_embedding)


# A legend glyph that repeats another's strokes and adds its own (a three-winding
# transformer over a two-winding one) can score below the simpler glyph where the
# fuller symbol is drawn: its extra winding sits a little off the legend spacing
# (0.55-0.62 against 0.94 on a scanned single-line diagram; 0.48 where the
# transformer is drawn 2.5 times its glyph). Where every stroke of the fuller glyph
# is present around a match of the simpler one, the match is the fuller symbol: the
# coverage test, not the correlation, keeps a real two-winding transformer apart.
# The glyphs must come from one legend (one drawing scale), and the fuller one must
# have at least FULLER times the strokes.
SPECIFIC_MIN, FULLER = 0.45, 1.2


def _stroke_pixels(reference):
    level = (255 + ink(reference)) / 2
    return int((reference < level).sum())


def _specific(detections, symbols, gray, scale, rotations, text, words, check=None):
    """Replace raster matches of a simpler legend glyph by a fuller glyph of the same
    legend whose strokes are all there. Scanned sheets only: vector sheets compare
    strokes directly."""
    refs = [
        (symbol, reference, _stroke_pixels(reference))
        for symbol, reference in symbols
        if reference is not None and reference.size and symbol.get("page") is not None
    ]
    sources = {id(symbol): (reference, strokes) for symbol, reference, strokes in refs}
    found = []
    for score, box, symbol, method, angle, factor, mirror in sorted(detections, key=lambda d: -d[0]):
        if method != "template_ncc" or id(symbol) not in sources:
            continue
        if any(intersect(box, f[1]) >= 0.5 * _area(box) for f in found):
            continue
        strokes = sources[id(symbol)][1]
        fuller = [
            (other, reference, count)
            for other, reference, count in refs
            if other is not symbol
            and other.get("drawing_id") == symbol.get("drawing_id")
            and other["page"] == symbol["page"]
            and uid_for_class(other) != uid_for_class(symbol)
            and count >= FULLER * strokes
        ]
        # The fullest glyph whose strokes are all there, then the best correlation: a
        # pair of coils is a two-winding glyph's, and all of a three-winding one's.
        best = None
        for other, reference, count in fuller:
            if check:
                check()
            hit = _place_fuller(gray, reference, box, factor, scale, rotations)
            if hit and (best is None or (count, hit[1]) > (best[3], best[1][1])):
                best = (other, hit, reference, count)
        if best is None:
            continue
        other, (where, ncc, turn, flip, size), reference, _ = best
        if not plausible(other, ink(reference), where, gray, scale, text, words):
            continue
        # The score is that of the simpler glyph's strokes, which the fuller one repeats.
        found.append((score, where, other, "template_specific", turn, size, flip, uid_for_class(symbol)))
    if not found:
        return detections
    # A match mostly inside a fuller glyph's box, of the replaced glyph or of any glyph
    # with fewer strokes, is part of that symbol: a pair of coils of a transformer.
    strokes = {id(symbol): count for symbol, _, count in refs}
    kept = [
        d
        for d in detections
        if not any(
            intersect(d[1], f[1]) >= 0.5 * _area(d[1])
            and (uid_for_class(d[2]) == f[7] or strokes.get(id(d[2]), math.inf) < strokes[id(f[2])])
            for f in found
        )
    ]
    return kept + [f[:7] for f in found]


def _area(box):
    return max(1e-9, (box[2] - box[0]) * (box[3] - box[1]))


def _place_fuller(gray, reference, box, factor, scale, rotations):
    """Best placement of a fuller glyph around a match box (page units): its
    correlation, at least SPECIFIC_MIN, with all of its strokes present and the match
    mostly inside it. Returns (box, score, angle, mirror, factor) or None."""
    best = None
    x0, y0, x1, y1 = (v * scale for v in box)
    for flip, image, angles in poses(reference, rotations, True):
        for angle in angles:
            turned = np.ascontiguousarray(np.rot90(image, k=angle // 90))
            # Steps of 3 %: drawn 2.5 times its glyph, a transformer peaked between
            # two 6 % steps, where the steps either side missed a stroke or scored low.
            for ratio in (0.91, 0.94, 0.97, 1.0, 1.03, 1.06, 1.09):
                size = factor * ratio
                w, h = round(turned.shape[1] * size), round(turned.shape[0] * size)
                if min(w, h) < 5 or max(w, h) > 512:
                    continue
                left, top = max(0, int(x0) - w), max(0, int(y0) - h)
                window = gray[top : int(y1) + h, left : int(x1) + w]
                if window.shape[0] < h or window.shape[1] < w:
                    continue
                resized = sample(turned, w, h, size)
                if resized.std() < 3:
                    continue
                _, score, _, (x, y) = cv2.minMaxLoc(
                    cv2.matchTemplate(window, resized, cv2.TM_CCOEFF_NORMED)
                )
                where = [(left + x) / scale, (top + y) / scale, (left + x + w) / scale, (top + y + h) / scale]
                if score < SPECIFIC_MIN or (best and score <= best[1]):
                    continue
                if intersect(where, box) < 0.6 * _area(box):
                    continue
                coverage = ink_coverage(image, crop(gray, where, scale), angle)
                if coverage >= WEAK_MATCH_COVERAGE:
                    best = (where, float(score), angle, flip, size)
    return best


def _strokes(symbol, page):
    """Legend strokes to check picture matches against, on vector PDF sheets only."""
    if page["coordinate_system"] != "pdf_points" or symbol.get("coordinate_system") != "pdf_points":
        return None
    paths = [p for p in symbol.get("vector") or [] if p["type"] != "INSERT"]
    return geometry_signature(paths, symbol["bbox"]) if paths else None


def _search(symbol, reference, found, add, gray, page, vectors, lines, index, check,
            methods, rotations, scales, hints=None):
    scale = page["render_scale"]
    # PDF point scales cannot be transferred to drawings in arbitrary CAD or raster units.
    same_units = symbol.get("coordinate_system") == page["coordinate_system"]
    source_scale = symbol.get("render_scale", scale) if same_units else scale
    factors = [f * scale / source_scale for f in scales]
    if "template_ncc" in methods:
        # Mirror images only on sheets without strokes (scans): a vector sheet would
        # need its stroke check mirrored too, and pays the double search for nothing.
        for mirror, image, angles in poses(reference, rotations, not vectors):
            for box, score, angle, factor in templates(gray, image, angles, factors, check,
                                                       refine=not vectors):
                add(
                    found,
                    symbol,
                    [v / scale for v in box],
                    score,
                    "template_ncc",
                    angle,
                    factor * source_scale / scale,
                    mirror,
                )
        for mirror, image, angles in poses(reference, rotations, True) if hints else ():
            for box, score, angle, factor in oblique(gray, image, angles, factors, hints, check):
                add(found, symbol, [v / scale for v in box], score, "template_oblique", angle,
                    factor * source_scale / scale, mirror)
    if page["coordinate_system"] == "pdf_points" and "pdf_vector" in methods:
        for box, factor, angle, score in index.proposals(symbol, rotations):
            add(found, symbol, box, score, "pdf_vector", angle, factor)
        for box, factor, angle, score in index.tagged(symbol, lines):
            add(found, symbol, box, score, "pdf_vector", angle, factor)
    if page["coordinate_system"] == "cad_world" and "cad_block" in methods:
        block = min(
            (v for v in symbol["vector"] if v["type"] == "INSERT"),
            key=lambda v: len(v["parents"]),
            default=None,
        )
        if block is None or not block.get("definition_hash"):
            return
        for ref in vectors:
            if (
                ref["name"] == block["name"]
                and ref["definition_hash"] == block["definition_hash"]
            ):
                add(
                    found,
                    symbol,
                    ref["bbox"],
                    1.0,
                    "cad_block",
                    ref["rotation"],
                    abs(ref["scales"][0]),
                )


def _resolve(detections, gray, page, symbols, excluded, vectors, lines, teacher, encoder,
             thresholds, check, methods, use_embedding):
    scale = page["render_scale"]
    predictions = teacher(gray) if teacher else []
    output = []
    for n, (box, classes) in enumerate(_groups(detections)):
        if check and n % 50 == 0:
            check()
        w = box[2] - box[0]
        neighborhood = [box[0] - 10, box[1] - 10, box[2] + w * 2, box[3] + 10]
        near_text = [text for text, b in lines if intersect(neighborhood, b) > 0][:6]
        patch = crop(gray, box, scale)
        ranked = _rank(classes, patch, near_text, encoder if use_embedding else None)
        best = ranked[0]
        symbol = best["symbol"]
        evidence = best["evidence"]
        class_id = symbol["class_id"]
        teacher_match = False
        conflicts = False
        for prediction in predictions:
            if iou([n / scale for n in prediction["bbox"]], box) >= 0.5:
                if prediction["class_id"] == class_id and class_id is not None:
                    name = prediction.get("method", "yolo11")
                    evidence[name] = max(evidence.get(name, 0), prediction["score"])
                    teacher_match |= name == "yolo11"
                else:
                    conflicts = True
        margin = best["score"] - (ranked[1]["score"] if len(ranked) > 1 else 0)
        corroborated = (
            teacher_match
            and symbol.get("status") == "APPROVED"
            and evidence.get("contour", 1.0) >= 0.35
            and best["angle"] in symbol.get("allowed_rotations", [0])
            and not best["mirror"]
        )
        verdict = status(class_id, best["score"], margin, corroborated, thresholds)
        if conflicts or evidence.get("embedding", 1) < 0.5:
            verdict = "UNKNOWN"
        methods_used = sorted(set(evidence) - {"scales", "shape", "contour", "embedding"})
        output.append(
            dict(
                symbol_id=symbol["id"],
                class_id=class_id if verdict != "UNKNOWN" else None,
                bbox=box,
                score=best["score"],
                method="+".join(methods_used),
                evidence=evidence,
                status=verdict,
                orientation=best["angle"],
                mirrored=best["mirror"],
                scale=best["scale"],
                margin=margin,
                runner_up_class=ranked[1]["symbol"]["class_id"] if len(ranked) > 1 else None,
                context=near_text,
                shape_distance=best["shape_distance"],
                embedding_similarity=evidence.get("embedding"),
                conflicting_teacher=conflicts,
            )
        )
    # Preserve teacher-only proposals, including unknown classes and missed labels.
    for pred in sorted(predictions, key=lambda p: -p["score"]):
        box = [v / scale for v in pred["bbox"]]
        if (
            not inside(box, page["extent"])
            or any(intersect(box, b) for b in excluded)
            or min(box[2] - box[0], box[3] - box[1]) <= 0
        ):
            continue
        if any(iou(box, row["bbox"]) >= 0.45 for row in output):
            continue
        mapped = [
            s
            for s, _ in symbols
            if s["class_id"] == pred["class_id"] and pred["class_id"] is not None
        ]
        method = pred.get("method", "yolo11")
        output.append(
            dict(
                symbol_id=mapped[0]["id"] if mapped else None,
                class_id=pred["class_id"] if mapped else None,
                bbox=box,
                score=float(pred["score"]),
                method=method,
                margin=0.0,
                evidence={method: float(pred["score"])},
                status="REVIEW_REQUIRED" if mapped else "UNKNOWN",
            )
        )
    if page["coordinate_system"] == "cad_world" and "cad_block" in methods:
        # Surface one representative of repeated unclassified definitions for review.
        # A block name alone is insufficient to assign a class or count an object.
        repeated = defaultdict(list)
        for ref in vectors:
            box = ref["bbox"]
            if (
                ref["parents"]
                or not ref.get("definition_hash")
                or not inside(box, page["extent"])
                or any(intersect(box, b) for b in excluded)
                or min(box[2] - box[0], box[3] - box[1]) < 3
                or max(box[2] - box[0], box[3] - box[1]) > 1024
            ):
                continue
            repeated[ref["definition_hash"]].append(ref)
        for instances in repeated.values():
            ref = instances[0]
            if len(instances) < 2 or any(iou(ref["bbox"], row["bbox"]) >= 0.45 for row in output):
                continue
            output.append(
                dict(
                    symbol_id=None,
                    class_id=None,
                    description=ref["name"],
                    bbox=ref["bbox"],
                    method="cad_unmapped",
                    margin=0.0,
                    score=None,
                    evidence={"instances": len(instances)},
                    status="UNKNOWN",
                )
            )
    return output
