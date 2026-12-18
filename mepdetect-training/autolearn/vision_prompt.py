"""Optional experiment for a separate YOLOE environment. No changes to YOLO11."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def local_yoloe(checkpoint):
    """Return a job-local visual prompt detector for analyze(..., visual_prompt=...)."""
    path = Path(checkpoint).resolve(strict=True)
    if path.suffix.lower() != ".pt" or not path.is_file():
        raise ValueError("A local YOLOE prompt-capable checkpoint is required")
    try:
        from ultralytics import YOLOE
    except ImportError as exc:
        raise RuntimeError("Use a separate environment with YOLOE visual prompt support") from exc
    model = YOLOE(str(path))

    def detect(gray, references):
        # Each reference is its own prompt group. Model IDs are temporary indices.
        for symbol, image in references:
            if symbol["class_id"] is None or symbol.get("status") != "APPROVED":
                continue
            h, w = image.shape
            prompt = dict(bboxes=np.array([[0, 0, w, h]], dtype=np.float32), cls=np.array([0]))
            result = model.predict(
                source=cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR),
                refer_image=cv2.cvtColor(image, cv2.COLOR_GRAY2BGR),
                visual_prompts=prompt,
                verbose=False,
                save=False,
            )[0]
            if result.boxes is None:
                continue
            for box, score, cls in zip(
                result.boxes.xyxy.tolist(), result.boxes.conf.tolist(), result.boxes.cls.tolist()
            ):
                if int(cls) == 0:
                    yield dict(bbox=box, score=float(score), class_id=symbol["class_id"])

    return detect
