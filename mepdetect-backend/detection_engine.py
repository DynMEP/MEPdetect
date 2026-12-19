"""
Detection Engine
Wrapper for YOLO11 object detection
"""

from ultralytics import YOLO
import cv2
import json
import numpy as np
from pathlib import Path
from typing import Dict, List, Tuple, Optional
import torch
from datetime import datetime

from vector_evidence import text_only


# A detector trained on COCO knows people and cars, not receptacles. It is
# allowed as the public fallback so the open-source code runs without the
# private weights, but its output on a drawing is meaningless and the result
# has to say so.
_GENERIC_CLASS_MARKERS = {"person", "car", "dog"}


def load_class_thresholds(model_path: Path) -> Dict[str, float]:
    """
    Per-class confidence cut-offs stored next to the weights, if any.

    The file is `<weights>.thresholds.json`, a JSON object mapping class name
    to cut-off, chosen on a validation split. A malformed file is ignored
    rather than half-applied.
    """

    path = Path(model_path).with_suffix(".thresholds.json")
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print(f"⚠️  Ignoring unreadable threshold profile: {path.name}")
        return {}
    if not isinstance(data, dict) or not all(
        isinstance(k, str) and isinstance(v, (int, float)) and 0.0 < v < 1.0
        for k, v in data.items()
    ):
        print(f"⚠️  Ignoring malformed threshold profile: {path.name}")
        return {}
    return {k: float(v) for k, v in data.items()}


class DetectionEngine:
    """YOLO11-based symbol detection engine"""

    def __init__(
        self,
        model_path: Path,
        confidence_threshold: float = 0.25,
        iou_threshold: float = 0.45,
        device: str = None,
        tile_size: int = 1024,
        tile_overlap: float = 0.25,
        tile_above: int = 1600,
        class_thresholds: Optional[Dict[str, float]] = None,
        cross_class_iou: float = 0.7,
        seam_containment: float = 0.6,
    ):
        """
        Initialize detection engine

        Args:
            model_path: Path to YOLO model weights (.pt file)
            confidence_threshold: Minimum confidence for detections
            iou_threshold: IoU threshold for NMS
            device: 'cuda' or 'cpu' (auto-detect if None)
            tile_size: Side of the tiles a large sheet is cut into before
                inference, in pixels of the original image.
            tile_overlap: Fraction of tile side shared between neighbours, so a
                symbol falling on a seam is whole in at least one tile.
            tile_above: Sheets whose long side exceeds this are tiled. Below it
                a single pass is both enough and cheaper.
            class_thresholds: Per-class cut-offs that replace
                confidence_threshold for the classes they name. None reads the
                profile stored next to the weights, if there is one.
            cross_class_iou: Two boxes of different classes overlapping above
                this are one symbol the model could not decide on; the more
                confident class is kept and the other recorded as alternative.
            seam_containment: A box cut by a tile seam is dropped when this
                share of its area lies inside a box found whole elsewhere.
        """
        self.confidence_threshold = confidence_threshold
        self.iou_threshold = iou_threshold
        self.tile_size = tile_size
        self.tile_overlap = tile_overlap
        self.tile_above = tile_above
        self.cross_class_iou = cross_class_iou
        self.seam_containment = seam_containment

        # Auto-detect device
        if device is None:
            self.device = 'cuda' if torch.cuda.is_available() else 'cpu'
        else:
            self.device = device

        print(f"🔧 Loading model: {model_path}")
        print(f"🖥️  Using device: {self.device}")

        # No silent substitute and no download at job time: a missing file
        # means the registry and the disk disagree, and the job must fail
        # with that message instead of returning another model's output.
        model_path = Path(model_path)
        if not model_path.is_file():
            raise FileNotFoundError(f"Model weights not found: {model_path.name}")
        self.model = YOLO(str(model_path))

        # Move model to device
        self.model.to(self.device)

        names = self.model.names if hasattr(self.model, 'names') else {}
        self.is_generic = _GENERIC_CLASS_MARKERS <= set(names.values())
        if self.is_generic:
            print("⚠️  Generic COCO weights loaded: detections on drawings are not meaningful")

        self.class_thresholds = (
            load_class_thresholds(model_path) if class_thresholds is None
            else dict(class_thresholds)
        )
        # Ask the model for everything any class could keep, then cut per class.
        self.predict_conf = min(
            [self.confidence_threshold, *self.class_thresholds.values()]
        )

        print("✅ Model loaded successfully")
    
    
    async def detect(
        self,
        image_path: Path,
        save_annotated: bool = True,
        source: Optional[Tuple[Path, int]] = None,
        dpi: Optional[int] = None,
    ) -> Dict:
        """
        Detect symbols in image
        
        Args:
            image_path: Path to input image
            save_annotated: Whether to save annotated image
            source: (pdf_path, 1-based page) the image was rendered from, if
                any. On a vector sheet, boxes the PDF shows to be text are
                dropped (vector_evidence).
            dpi: Resolution the PDF page was rendered at; needed with source.
            
        Returns:
            Detection results dictionary
        """
        
        start_time = datetime.now()

        # A plotted sheet is thousands of pixels across and its symbols are a
        # few dozen. Handed whole to the model it is scaled down to 640 and the
        # symbols land on a handful of pixels each, below what the detector can
        # see: measured on a 4096 px sheet, 10 of 191 symbols found. Cut into
        # tiles they stay near the size they had in training.
        image = cv2.imread(str(image_path))
        if image is None:
            raise ValueError(f"Could not read image: {image_path.name}")
        if max(image.shape[:2]) > self.tile_above:
            detections = self._detect_tiled(image)
        else:
            results = self.model.predict(
                source=image,
                conf=self.predict_conf,
                iou=self.iou_threshold,
                device=self.device,
                verbose=False
            )
            # Ultralytics' NMS is per class, so one symbol read as two classes
            # still comes back twice; the merge settles that here too.
            detections = self._merge_overlapping(
                self._keep_confident(self._parse_results(results[0]))
            )

        rejected_as_text = 0
        if source is not None and dpi:
            try:
                flags = text_only(detections, source[0], source[1], dpi)
                rejected_as_text = sum(flags)
                detections = [d for d, drop in zip(detections, flags) if not drop]
            except Exception as e:  # evidence is optional; detection is not
                print(f"⚠️  Vector evidence unavailable for {image_path.name}: {e}")

        # Calculate processing time
        processing_time = (datetime.now() - start_time).total_seconds()

        # Prepare output
        output = {
            "rejected_as_text": rejected_as_text,
            "image_name": image_path.name,
            "image_path": str(image_path),
            "total_detections": len(detections),
            "detections": detections,
            "class_counts": self._count_classes(detections),
            "confidences": [d['confidence'] for d in detections],
            "processing_time": processing_time
        }

        # Save annotated image. Drawn from the final detections, so the picture
        # shows exactly what was counted.
        if save_annotated:
            annotated_path = self._save_annotated_boxes(image, detections, image_path)
            output['annotated_path'] = str(annotated_path)

        return output


    def _keep_confident(self, detections: List[Dict]) -> List[Dict]:
        """Apply the per-class cut-off, or the global one for unlisted classes."""

        return [
            det for det in detections
            if det['confidence'] >= self.class_thresholds.get(
                det['class_name'], self.confidence_threshold
            )
        ]


    def _detect_tiled(self, image: np.ndarray) -> List[Dict]:
        """
        Detect over a large sheet by tiling it, then merge the tiles' results.

        Boxes are shifted back to sheet coordinates and de-duplicated with NMS,
        which is what removes the double hits on the overlap between tiles.

        Args:
            image: Sheet as read by cv2 (BGR)

        Returns:
            Detections in sheet coordinates, same shape as _parse_results
        """

        height, width = image.shape[:2]
        step = max(1, int(self.tile_size * (1 - self.tile_overlap)))

        def offsets(length: int) -> List[int]:
            if length <= self.tile_size:
                return [0]
            # Last tile is pulled back to the edge so the far margin is covered.
            pos = list(range(0, length - self.tile_size, step))
            pos.append(length - self.tile_size)
            return sorted(set(pos))

        crops, origins = [], []
        for oy in offsets(height):
            for ox in offsets(width):
                crops.append(image[oy:oy + self.tile_size, ox:ox + self.tile_size])
                origins.append((ox, oy))

        detections: List[Dict] = []
        # Batched so a big sheet does not issue one call per tile.
        BATCH = 8
        for start in range(0, len(crops), BATCH):
            batch = crops[start:start + BATCH]
            results = self.model.predict(
                source=batch,
                conf=self.predict_conf,
                iou=self.iou_threshold,
                device=self.device,
                verbose=False
            )
            for crop, result, (ox, oy) in zip(
                batch, results, origins[start:start + BATCH]
            ):
                tile_h, tile_w = crop.shape[:2]
                # Which sides of this tile are seams rather than sheet edges.
                seams = (ox > 0, oy > 0,
                         ox + tile_w < width, oy + tile_h < height)
                for det in self._keep_confident(self._parse_results(result)):
                    box = det['bbox']
                    det['_cut'] = self._touches_seam(box, tile_w, tile_h, seams)
                    for key_x, key_y in (('x1', 'y1'), ('x2', 'y2'),
                                         ('center_x', 'center_y')):
                        box[key_x] += ox
                        box[key_y] += oy
                    detections.append(det)

        return self._merge_overlapping(detections)


    @staticmethod
    def _touches_seam(box: Dict, tile_w: int, tile_h: int,
                      seams: Tuple[bool, bool, bool, bool],
                      margin: float = 2.0) -> bool:
        """
        True when a box, in tile coordinates, runs into a side that is a seam.

        Such a box is likely a symbol cut in half by the tile: the overlap
        guarantees the whole symbol appears in the neighbouring tile, where
        it should be counted instead.
        """

        left, top, right, bottom = seams
        return ((left and box['x1'] <= margin)
                or (top and box['y1'] <= margin)
                or (right and box['x2'] >= tile_w - margin)
                or (bottom and box['y2'] >= tile_h - margin))


    def _merge_overlapping(self, detections: List[Dict]) -> List[Dict]:
        """
        Reduce overlapping boxes to one per symbol.

        Three kinds of duplicate are removed, always in favour of a box found
        whole and then of the more confident one:

          * the same class twice above the IoU threshold - the double hit on
            the overlap between tiles;
          * a box cut by a tile seam lying mostly inside another box - half a
            symbol whose whole version the neighbouring tile found. Plain IoU
            misses this one, because half a box against a whole one stays
            near 0.5;
          * two classes on the same spot above cross_class_iou - one symbol
            the model could not decide on. Counting both would put one
            device in two takeoff lines; the runner-up is kept as an
            `alternatives` entry for review instead.

        Args:
            detections: Detections in sheet coordinates. A detection may carry
                an internal `_cut` flag, set by the tiler.

        Returns:
            The surviving detections, without internal flags.
        """

        kept: List[Dict] = []
        ordered = sorted(
            detections, key=lambda d: (d.get('_cut', False), -d['confidence'])
        )
        for det in ordered:
            box = det['bbox']
            area = box['width'] * box['height']
            duplicate = False
            for other in kept:
                ob = other['bbox']
                ix = max(0.0, min(box['x2'], ob['x2']) - max(box['x1'], ob['x1']))
                iy = max(0.0, min(box['y2'], ob['y2']) - max(box['y1'], ob['y1']))
                inter = ix * iy
                if inter <= 0:
                    continue
                other_area = ob['width'] * ob['height']
                iou = inter / max(area + other_area - inter, 1e-9)
                contained = inter / max(min(area, other_area), 1e-9)

                if det.get('_cut') and contained > self.seam_containment:
                    duplicate = True
                elif other['class_id'] == det['class_id']:
                    duplicate = iou > self.iou_threshold
                elif iou > self.cross_class_iou:
                    duplicate = True
                    other.setdefault('alternatives', []).append({
                        "class_id": det['class_id'],
                        "class_name": det['class_name'],
                        "confidence": det['confidence'],
                    })
                if duplicate:
                    break
            if not duplicate:
                kept.append(det)

        for det in kept:
            det.pop('_cut', None)
        return kept


    def _save_annotated_boxes(
        self,
        image: np.ndarray,
        detections: List[Dict],
        original_path: Path
    ) -> Path:
        """Draw merged detections on the sheet (result.plot() only knows one tile)"""

        annotated_dir = original_path.parent / "annotated"
        annotated_dir.mkdir(exist_ok=True)
        annotated_path = annotated_dir / f"annotated_{original_path.name}"

        canvas = image.copy()
        # Thickness scaled to the sheet: a 1 px box is invisible on a plot.
        thickness = max(1, int(round(max(canvas.shape[:2]) / 1000)))
        for det in detections:
            box = det['bbox']
            cv2.rectangle(
                canvas,
                (int(box['x1']), int(box['y1'])),
                (int(box['x2']), int(box['y2'])),
                (0, 0, 255), thickness
            )

        cv2.imwrite(str(annotated_path), canvas)
        return annotated_path
    
    
    def _parse_results(self, result) -> List[Dict]:
        """Parse YOLO results into structured format"""
        
        detections = []
        
        if result.boxes is None:
            return detections
        
        boxes = result.boxes.xyxy.cpu().numpy()
        confidences = result.boxes.conf.cpu().numpy()
        class_ids = result.boxes.cls.cpu().numpy().astype(int)
        
        for i in range(len(boxes)):
            x1, y1, x2, y2 = boxes[i]
            
            detection = {
                "class_id": int(class_ids[i]),
                "class_name": result.names[class_ids[i]],
                "confidence": float(confidences[i]),
                "bbox": {
                    "x1": float(x1),
                    "y1": float(y1),
                    "x2": float(x2),
                    "y2": float(y2),
                    "width": float(x2 - x1),
                    "height": float(y2 - y1),
                    "center_x": float((x1 + x2) / 2),
                    "center_y": float((y1 + y2) / 2)
                }
            }
            
            detections.append(detection)
        
        return detections
    
    
    def _count_classes(self, detections: List[Dict]) -> Dict[str, int]:
        """Count detections per class"""
        
        counts = {}
        for det in detections:
            class_name = det['class_name']
            counts[class_name] = counts.get(class_name, 0) + 1
        
        return counts
    
    
    def _save_annotated(self, result, original_path: Path) -> Path:
        """Save annotated image"""
        
        # Create annotated directory
        annotated_dir = original_path.parent / "annotated"
        annotated_dir.mkdir(exist_ok=True)
        
        # Generate output path
        annotated_path = annotated_dir / f"annotated_{original_path.name}"
        
        # Get annotated image from result
        annotated_img = result.plot()
        
        # Save image
        cv2.imwrite(str(annotated_path), annotated_img)
        
        return annotated_path
    
    
    def batch_detect(
        self,
        image_paths: List[Path],
        save_annotated: bool = True
    ) -> List[Dict]:
        """
        Batch detection for multiple images
        
        Args:
            image_paths: List of image paths
            save_annotated: Whether to save annotated images
            
        Returns:
            List of detection results
        """
        
        results = []
        
        # Batch inference
        batch_results = self.model.predict(
            source=[str(p) for p in image_paths],
            conf=self.confidence_threshold,
            iou=self.iou_threshold,
            device=self.device,
            verbose=False,
            stream=True  # Memory efficient
        )
        
        for result, image_path in zip(batch_results, image_paths):
            detections = self._parse_results(result)
            
            output = {
                "image_name": image_path.name,
                "image_path": str(image_path),
                "total_detections": len(detections),
                "detections": detections,
                "class_counts": self._count_classes(detections),
                "confidences": [d['confidence'] for d in detections]
            }
            
            if save_annotated:
                annotated_path = self._save_annotated(result, image_path)
                output['annotated_path'] = str(annotated_path)
            
            results.append(output)
        
        return results
    
    
    def get_model_info(self) -> Dict:
        """Get model information"""
        
        return {
            "model_type": self.model.task,
            "device": self.device,
            "generic": self.is_generic,
            "confidence_threshold": self.confidence_threshold,
            "class_thresholds": dict(self.class_thresholds),
            "iou_threshold": self.iou_threshold,
            "classes": self.model.names if hasattr(self.model, 'names') else {}
        }
