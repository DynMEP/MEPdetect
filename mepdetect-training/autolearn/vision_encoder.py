"""Job-local metric learning. The trained projection is never shared between projects."""

from __future__ import annotations

import hashlib

import cv2
import numpy as np

from .vision_matching import uid_for_class


def features(gray):
    thumb = cv2.resize(gray, (16, 16), interpolation=cv2.INTER_AREA)
    ink = 1 - thumb.astype(np.float32).ravel() / 255
    return ink / max(1e-6, np.linalg.norm(ink))


class SymbolEncoder:
    """A normalized linear network, trained using triplets with mined negatives.

    With one class there is no defensible negative. Use normalized ink features
    and identify them explicitly instead of presenting random weights as learned.
    """

    def __init__(self, references, check=None, epochs=12):
        self.weights = None
        self.version = "ink16-v1"
        self.loss = []
        if len({uid_for_class(symbol) for symbol, _ in references}) < 2:
            return
        import torch
        import torch.nn.functional as F

        # A tiny CPU batch. Local generators leave the trainer's RNGs untouched.
        rng = torch.Generator().manual_seed(718)
        originals = np.stack([features(img) for _, img in references])
        labels = [uid_for_class(row) for row, _ in references]
        triplets = []
        for i, (_, image) in enumerate(references):
            different = [
                j
                for j, label in enumerate(labels)
                if label != labels[i] and not np.array_equal(originals[i], originals[j])
            ]
            if not different:
                continue
            nearest = max(different, key=lambda j: np.dot(originals[i], originals[j]))
            # Legitimate plotting changes only. No mirroring or altering embedded text.
            for positive in (
                cv2.GaussianBlur(image, (3, 3), 0.9),
                cv2.resize(cv2.resize(image, (28, 28)), image.shape[::-1]),
            ):
                triplets.append([originals[i], features(positive), originals[nearest]])
        if not triplets:
            return
        inputs = torch.from_numpy(np.asarray(triplets))
        weights = torch.nn.Parameter(torch.randn(32, 256, generator=rng) * 0.0625)
        opt = torch.optim.Adam([weights], lr=0.003)
        for epoch in range(epochs):
            if check:
                check()
            idx = torch.randperm(len(inputs), generator=rng)[:32]
            projected = F.normalize(F.linear(inputs[idx], weights), dim=2)
            loss = F.triplet_margin_loss(*projected.unbind(dim=1), margin=0.9)
            opt.zero_grad()
            loss.backward()
            opt.step()
            self.loss.append(float(loss.detach()))
        self.weights = weights.detach().numpy().copy()
        self.version = "triplet32-" + hashlib.sha256(self.weights.tobytes()).hexdigest()[:16]

    def __call__(self, gray):
        v = features(gray)
        if self.weights is not None:
            v = self.weights @ v
            v /= max(1e-6, np.linalg.norm(v))
        return v.tolist()
