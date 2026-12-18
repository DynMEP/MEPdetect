"""
Score the production detection path against annotated drawings.

Every image goes through DetectionEngine.detect - the same tiling, merging and
cut-offs a job uses - so the numbers describe what a user gets, not what the
bare network scores on training-sized tiles.

The annotated set lives outside the repository (drawings are private). It is a
YOLO-style folder:

    <set>/images/<name>.png        sheets or windows, any size
    <set>/labels/<name>.txt        class cx cy w h, normalised, one per line
    <set>/names.txt                the label classes, one per line, in id order

Usage:

    python tools/benchmark.py --model weights.pt --set <set> [--out report.json]
        [--map receptacle_duplex=receptacle] [--conf 0.25] [--tile 1024]

Without --map, a prediction counts toward the label class of the same name.
With --map, only the mapped model classes are scored, under the label class
they are mapped to; any other prediction is ignored. That is how a set
annotated for one family is scored against a many-class model.

Reported per class and overall: TP, FP, FN, precision, recall, F1, and the
count WAPE - absolute count error per image and class, summed, over the true
total. WAPE is what a takeoff feels; F1 alone hides a miss and a false alarm
that cancel out in the count.
"""

import argparse
import asyncio
import json
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from detection_engine import DetectionEngine  # noqa: E402


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}


def read_labels(path: Path, width: int, height: int, names: Sequence[str]) -> List[Dict]:
    """Ground-truth boxes of one image, in pixels."""

    boxes = []
    if not path.is_file():
        return boxes
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) != 5:
            continue
        cls = int(parts[0])
        cx, cy, w, h = (float(v) for v in parts[1:])
        boxes.append({
            "class": names[cls],
            "box": [(cx - w / 2) * width, (cy - h / 2) * height,
                    (cx + w / 2) * width, (cy + h / 2) * height],
        })
    return boxes


def iou(a: Sequence[float], b: Sequence[float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def match(predictions: List[Dict], truth: List[Dict], min_iou: float = 0.5):
    """
    One-to-one matching within a class, most confident prediction first.

    Returns per-class tp, fp, fn and the predicted / true counts.
    """

    stats: Dict[str, Dict[str, int]] = defaultdict(
        lambda: {"tp": 0, "fp": 0, "fn": 0, "pred": 0, "true": 0})
    for t in truth:
        stats[t["class"]]["true"] += 1
    used = set()
    for p in sorted(predictions, key=lambda d: -d["confidence"]):
        stats[p["class"]]["pred"] += 1
        best, best_j = 0.0, None
        for j, t in enumerate(truth):
            if j in used or t["class"] != p["class"]:
                continue
            value = iou(p["box"], t["box"])
            if value > best:
                best, best_j = value, j
        if best >= min_iou:
            used.add(best_j)
            stats[p["class"]]["tp"] += 1
        else:
            stats[p["class"]]["fp"] += 1
    for cls, s in stats.items():
        s["fn"] = s["true"] - s["tp"]
    return stats


def summarize(total: Dict[str, int], abs_error: int) -> Dict:
    tp, fp, fn, true = total["tp"], total["fp"], total["fn"], total["true"]
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / true if true else 0.0
    f1 = 2 * tp / (2 * tp + fp + fn) if (2 * tp + fp + fn) else 0.0
    return {
        "tp": tp, "fp": fp, "fn": fn, "support": true,
        "precision": round(precision, 4), "recall": round(recall, 4),
        "f1": round(f1, 4),
        "count_wape": round(abs_error / true, 4) if true else None,
    }


def parse_map(pairs: Optional[Sequence[str]]) -> Optional[Dict[str, str]]:
    if not pairs:
        return None
    mapping = {}
    for pair in pairs:
        source, _, target = pair.partition("=")
        if not source or not target:
            raise SystemExit(f"--map expects model_class=label_class, got: {pair}")
        mapping[source] = target
    return mapping


async def run(args) -> Dict:
    root = Path(args.set)
    names = [n.strip() for n in (root / "names.txt").read_text(encoding="utf-8").splitlines() if n.strip()]
    mapping = parse_map(args.map)
    engine = DetectionEngine(
        model_path=Path(args.model),
        confidence_threshold=args.conf,
        tile_size=args.tile,
        **({"class_thresholds": {}} if args.no_profile else {}),
    )

    per_class: Dict[str, Dict[str, int]] = defaultdict(
        lambda: {"tp": 0, "fp": 0, "fn": 0, "pred": 0, "true": 0})
    abs_error: Dict[str, int] = defaultdict(int)
    images = sorted(p for p in (root / "images").iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
    if not images:
        raise SystemExit("No images in the set")

    with tempfile.TemporaryDirectory() as scratch:
        for image_path in images:
            height, width = cv2.imread(str(image_path), cv2.IMREAD_UNCHANGED).shape[:2]
            truth = read_labels(root / "labels" / (image_path.stem + ".txt"), width, height, names)
            # detect() writes beside its input; keep the private set untouched.
            staged = Path(scratch) / image_path.name
            staged.write_bytes(image_path.read_bytes())
            result = await engine.detect(staged, save_annotated=False)
            predictions = []
            for d in result["detections"]:
                cls = d["class_name"]
                if mapping is not None:
                    if cls not in mapping:
                        continue
                    cls = mapping[cls]
                b = d["bbox"]
                predictions.append({"class": cls, "confidence": d["confidence"],
                                    "box": [b["x1"], b["y1"], b["x2"], b["y2"]]})
            # A family set scores only its own classes: with a map, predictions
            # of label classes the set does not annotate are out of scope.
            for cls, s in match(predictions, truth, args.iou).items():
                for key in s:
                    per_class[cls][key] += s[key]
                abs_error[cls] += abs(s["pred"] - s["true"])

    total = {"tp": 0, "fp": 0, "fn": 0, "true": 0}
    report_classes = {}
    for cls in sorted(per_class):
        s = per_class[cls]
        report_classes[cls] = summarize(s, abs_error[cls])
        for key in total:
            total[key] += s[key]
    return {
        "model": Path(args.model).name,
        "set": root.name,
        "images": len(images),
        "settings": {"conf": args.conf, "tile": args.tile, "iou": args.iou,
                     "class_thresholds": getattr(engine, "class_thresholds", {}),
                     "map": mapping},
        "overall": summarize(total, sum(abs_error.values())),
        "per_class": report_classes,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", required=True)
    parser.add_argument("--set", required=True, help="Annotated set folder (images/, labels/, names.txt)")
    parser.add_argument("--out", help="Write the report here as JSON")
    parser.add_argument("--map", action="append", help="model_class=label_class; repeatable")
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--tile", type=int, default=1024)
    parser.add_argument("--iou", type=float, default=0.5, help="Minimum IoU for a match")
    parser.add_argument("--no-profile", action="store_true",
                        help="Ignore a per-class threshold profile stored with the weights")
    args = parser.parse_args()
    report = asyncio.run(run(args))
    text = json.dumps(report, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
