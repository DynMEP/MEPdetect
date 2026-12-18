"""
Pre-label windows of real sheets for human review.

A benchmark is only as good as its ground truth, and the truth for real
drawings has to come from a person. This tool makes that person's job a
correction instead of a blank page: it renders the chosen PDF pages the way a
detection job does, runs the production DetectionEngine over each whole sheet,
and cuts review windows with the model's boxes written as YOLO labels. Open the
folder in an offline annotator that reads YOLO labels (LabelImg, X-AnyLabeling),
fix every box, add the missed symbols, delete the false ones, and the folder
becomes an annotated set for tools/benchmark.py.

Rule for the reviewer, stated in the output's README: a symbol belongs to a
window when its centre is inside it. Symbols cut by the window edge with their
centre outside are not labelled there.

The input is a JSON list of pages, kept outside the repository:

    [{"pdf": "<path>", "page": 3, "group": "<opaque project id>"}, ...]

Nothing identifying is written to the output: windows are named by a hash, and
the manifest keeps only the opaque group id, page number and window offset, so
that the split into benchmark / calibration / training can be made per project.

Usage:

    python tools/prelabel.py --model weights.pt --pages pages.json --out <new folder>
        [--dpi 400] [--window 1024] [--per-page 8] [--empty-per-page 2] [--conf 0.15]
"""

import argparse
import asyncio
import hashlib
import json
import random
import sys
import tempfile
from pathlib import Path

import cv2
import fitz  # PyMuPDF
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from detection_engine import DetectionEngine  # noqa: E402


README = """Review windows - pre-labelled by {model}

Each image has a YOLO label file with the model's proposals (confidence >= {conf}).
They are suggestions, not truth. For every window:

  1. Delete boxes that are not a symbol of their class.
  2. Fix the class of boxes that are the right place but the wrong symbol.
  3. Add every symbol the model missed.
  4. A symbol belongs to this window when its centre is inside it.
  5. Leave legends, schedules and title blocks unlabelled; skip windows that
     show only those (move them to the skipped/ folder).

classes.txt lists the class ids. manifest.json maps windows to opaque
project ids only. When a window is done, its label file is the truth.
"""


def render(pdf: Path, page_number: int, dpi: int) -> np.ndarray:
    with fitz.open(str(pdf)) as document:
        page = document[page_number - 1]
        zoom = dpi / 72.0
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csRGB, alpha=False)
        image = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        return cv2.cvtColor(image, cv2.COLOR_RGB2BGR)


def choose_windows(image, detections, size, per_page, empty_per_page, rng):
    """
    Windows centred on detections first, then a few on ink with no detection.

    The second kind is where misses hide: a set drawn only around the model's
    own proposals would never show what it does not see.
    """

    height, width = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

    def clamp(x, y):
        return (int(min(max(0, x - size // 2), max(0, width - size))),
                int(min(max(0, y - size // 2), max(0, height - size))))

    chosen = []

    def overlaps(origin):
        return any(abs(origin[0] - o[0]) < size * 0.6 and abs(origin[1] - o[1]) < size * 0.6
                   for o in chosen)

    centres = [(d["bbox"]["center_x"], d["bbox"]["center_y"]) for d in detections]
    rng.shuffle(centres)
    for cx, cy in centres:
        if len(chosen) >= per_page:
            break
        origin = clamp(cx, cy)
        if not overlaps(origin):
            chosen.append(origin)

    target = len(chosen) + empty_per_page
    for _ in range(200):
        if len(chosen) >= target:
            break
        origin = clamp(rng.uniform(0, width), rng.uniform(0, height))
        crop = gray[origin[1]:origin[1] + size, origin[0]:origin[0] + size]
        ink = float((crop < 128).mean()) if crop.size else 0.0
        hits = sum(1 for cx, cy in centres
                   if origin[0] <= cx < origin[0] + size and origin[1] <= cy < origin[1] + size)
        if 0.01 < ink < 0.25 and hits == 0 and not overlaps(origin):
            chosen.append(origin)
    return chosen


async def run(args) -> None:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    (out / "images").mkdir()
    (out / "labels").mkdir()
    (out / "skipped").mkdir()
    pages = json.loads(Path(args.pages).read_text(encoding="utf-8"))
    engine = DetectionEngine(model_path=Path(args.model), confidence_threshold=args.conf,
                             tile_size=args.tile, class_thresholds={})
    names = engine.model.names
    (out / "classes.txt").write_text("\n".join(names[i] for i in sorted(names)) + "\n", encoding="utf-8")
    rng = random.Random(args.seed)
    manifest = []

    with tempfile.TemporaryDirectory() as scratch:
        for entry in pages:
            image = render(Path(entry["pdf"]), int(entry["page"]), args.dpi)
            staged = Path(scratch) / "sheet.png"
            cv2.imwrite(str(staged), image)
            result = await engine.detect(staged, save_annotated=False)
            detections = result["detections"]
            for ox, oy in choose_windows(image, detections, args.window, args.per_page,
                                         args.empty_per_page, rng):
                crop = image[oy:oy + args.window, ox:ox + args.window]
                h, w = crop.shape[:2]
                key = hashlib.sha256(
                    f"{entry['group']}|{entry['pdf']}|{entry['page']}|{ox}|{oy}".encode()
                ).hexdigest()[:16]
                rows = []
                for d in detections:
                    b = d["bbox"]
                    cx, cy = b["center_x"] - ox, b["center_y"] - oy
                    if not (0 <= cx < w and 0 <= cy < h):
                        continue
                    x1, y1 = max(0.0, b["x1"] - ox), max(0.0, b["y1"] - oy)
                    x2, y2 = min(float(w), b["x2"] - ox), min(float(h), b["y2"] - oy)
                    rows.append(f"{d['class_id']} {(x1 + x2) / 2 / w:.6f} {(y1 + y2) / 2 / h:.6f} "
                                f"{(x2 - x1) / w:.6f} {(y2 - y1) / h:.6f}")
                cv2.imwrite(str(out / "images" / f"{key}.png"), crop)
                (out / "labels" / f"{key}.txt").write_text("\n".join(rows) + ("\n" if rows else ""),
                                                          encoding="utf-8")
                manifest.append({"window": key, "group": entry["group"], "page": int(entry["page"]),
                                 "origin": [ox, oy], "size": [w, h], "proposals": len(rows),
                                 "dpi": args.dpi, "reviewed": False})
            print(f"group {entry['group']} page {entry['page']}: {len(detections)} detections")

    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (out / "README.txt").write_text(README.format(model=Path(args.model).name, conf=args.conf),
                                    encoding="utf-8")
    print(f"{len(manifest)} windows in {out}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", required=True)
    parser.add_argument("--pages", required=True, help="JSON list of {pdf, page, group}")
    parser.add_argument("--out", required=True, help="New folder; must not exist")
    parser.add_argument("--dpi", type=int, default=400, help="Render resolution, as a detection job")
    parser.add_argument("--tile", type=int, default=1024)
    parser.add_argument("--window", type=int, default=1024)
    parser.add_argument("--per-page", type=int, default=8)
    parser.add_argument("--empty-per-page", type=int, default=2)
    parser.add_argument("--conf", type=float, default=0.15,
                        help="Proposal cut-off; low on purpose, deleting is cheaper than drawing")
    parser.add_argument("--seed", type=int, default=0)
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
