"""Independent, local detection evaluation. Only sealed validation can pass a gate."""
import math
import os
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np

from .corpus import load_corpus, read_sample
from .registry import sha256


def _iou(box, others):
    if not len(others):
        return np.empty(0)
    overlap = np.minimum(box[2:], others[:, 2:]) - np.maximum(box[:2], others[:, :2])
    common = np.prod(np.maximum(0, overlap), axis=1)
    area = np.prod(box[2:] - box[:2]) + np.prod(others[:, 2:] - others[:, :2], axis=1)
    return common / (area - common)


def _ap(hits, support):
    """101-point interpolated AP over detections in descending score order."""
    if not hits:
        return 0.0
    tp = np.cumsum(hits)
    precision = tp / np.arange(1, len(hits) + 1)
    envelope = np.maximum.accumulate(precision[::-1])[::-1]
    indices = np.searchsorted(tp / support, np.arange(101) / 100)
    return float(np.append(envelope, 0)[indices].mean())


def _class_id(row, n, unknown=False):
    box = np.asarray(row['bbox'], dtype=float)
    if box.shape != (4,) or not np.isfinite(box).all() or (box[:2] >= box[2:]).any():
        raise ValueError('Invalid xyxy evaluation box')
    if unknown and row['class_id'] is None:
        return n
    cid = row['class_id']
    if type(cid) is not int or not 0 <= cid < n:
        raise ValueError('Unmapped evaluation class')
    return cid


def evaluate(truth, predictions, classes, *, confidence=.25):
    """Mappings of image ID to lists of {class_id, bbox: pixel xyxy, score (pred only)}.

    Class None in truth denotes verified out-of-distribution symbols. Absence of a
    known detection at their location counts as rejection. Empty tiles are scored.
    """
    n = len(classes)
    if not truth or set(truth) != set(predictions) or not n or not 0 <= confidence <= 1:
        raise ValueError('All evaluation images need truth and predictions')
    thresholds = np.arange(50, 96, 5) / 100
    classes_hits = [[] for _ in classes]
    support = np.zeros(n, dtype=int)
    confusion = np.zeros((n + 2, n + 1), dtype=int)
    total_error = unknown = unknown_hits = 0
    for key, rows in truth.items():
        ids = np.array([_class_id(r, n, unknown=True) for r in rows], dtype=int)
        boxes = np.asarray([r['bbox'] for r in rows], dtype=float)
        counts = np.bincount(ids, minlength=n + 1)[:n]
        support += counts
        unknown += int((ids == n).sum())
        claimed = np.zeros((len(thresholds), len(rows)), dtype=bool)
        accepted_unknown = np.zeros(len(rows), dtype=bool)
        detected = np.zeros(n, dtype=int)
        errors = []
        available = np.ones(len(ids), dtype=bool)
        for pred in sorted(predictions[key], key=lambda r: -r['score']):
            k = _class_id(pred, n)
            score = float(pred['score'])
            if not 0 <= score <= 1:
                raise ValueError('Invalid detection score')
            overlaps = _iou(np.asarray(pred['bbox']), boxes)
            hits = []
            for i, threshold in enumerate(thresholds):
                viable = np.flatnonzero((ids == k) & ~claimed[i] & (overlaps >= threshold))
                hits.append(bool(len(viable)))
                if len(viable):
                    matched = viable[overlaps[viable].argmax()]
                    claimed[i, matched] = True
                    if i == 0 and score >= confidence:
                        available[matched] = False
            classes_hits[k].append((score, hits))
            if score >= confidence:
                detected[k] += 1
                accepted_unknown |= (ids == n) & (overlaps >= .5)
                if hits[0]:
                    confusion[k, k] += 1
                else:
                    errors.append((k, overlaps))
        total_error += int(abs(counts - detected).sum())
        unknown_hits += int(accepted_unknown.sum())
        # Attribute the remaining false positives once correct matches are reserved.
        for k, overlaps in errors:
            viable = np.flatnonzero(available & (overlaps >= .5))
            if len(viable):
                index = viable[overlaps[viable].argmax()]
                confusion[ids[index], k] += 1
                available[index] = False
            else:
                confusion[n + 1, k] += 1
        for cid in ids[available]:
            confusion[cid, n] += 1

    per_class = {}
    for cid, name in enumerate(classes):
        ranked = sorted(classes_hits[cid], key=lambda pair: -pair[0])
        count = int(support[cid])
        aps = [_ap([row[1][i] for row in ranked], count)
               for i in range(len(thresholds))] if count else []
        per_class[str(cid)] = dict(name=name, support=count,
                                   recall=float(confusion[cid, cid] / count) if count else None,
                                   ap50=aps[0] if count else None,
                                   ap50_95=sum(aps) / len(aps) if count else None)

    tp = int(confusion[:n, :n].trace())
    fp = int(confusion[:, :n].sum()) - tp
    total = int(support.sum())
    fn = total - tp
    present = [c for c in per_class.values() if c['support']]
    return dict(
        map50=sum(c['ap50'] for c in present) / len(present) if present else None,
        map50_95=sum(c['ap50_95'] for c in present) / len(present) if present else None,
        precision=tp / max(1, tp + fp), recall=tp / max(1, total),
        f1=2 * tp / max(1, 2 * tp + fp + fn), tp=tp, fp=fp, fn=fn,
        count_wape=total_error / total if total else None, count_mae=total_error / (len(truth) * n),
        unknown_rejection_rate=(unknown - unknown_hits) / unknown if unknown else None,
        unknown=unknown, per_class=per_class, confusion_matrix=confusion.tolist(),
        images=len(truth), confidence=confidence,
    )


def benchmark(directory, corpus_id, model_path, *, split='val', confidence=.25,
              image_size=1024, device=None, check=None):
    """Evaluate a trusted local detection checkpoint on one sealed split."""
    if split not in ('val', 'test') or not .001 <= confidence <= 1:
        raise ValueError('Expected val or test split and valid confidence')
    path = Path(model_path)
    if not path.is_file() or path.suffix != '.pt':
        raise ValueError('A trusted local checkpoint is required')
    base, spec, entry = load_corpus(directory, corpus_id)
    os.environ['YOLO_OFFLINE'] = 'true'
    os.environ['YOLO_AUTOINSTALL'] = 'false'
    import psutil
    import torch
    from training_engine import YOLO

    device = device or os.getenv('TRAINING_DEVICE') or ('0' if torch.cuda.is_available() else 'cpu')
    digest = sha256(path)
    model = YOLO(str(path.resolve()))
    if model.task != 'detect' or [model.names[i] for i in range(len(model.names))] != spec['classes']:
        raise ValueError('Model and corpus taxonomy differ')
    truth, predicted = {}, {}
    elapsed = 0.
    process = psutil.Process()
    rss = process.memory_info().rss
    for row in spec['samples']:
        if row['split'] != split:
            continue
        if check:
            check(len(truth))
        data, labels = read_sample(base, row, spec['classes'])
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        h, w = frame.shape[:2]
        key = row['image']
        truth[key] = [dict(class_id=k, bbox=[(x-a/2)*w, (y-b/2)*h, (x+a/2)*w, (y+b/2)*h])
                      for k, x, y, a, b in sorted(labels)]
        truth[key].extend(dict(class_id=None, bbox=box) for box in row.get('unknown_boxes', []))
        start = perf_counter()
        result = model.predict(frame, imgsz=image_size, device=device, verbose=False,
                               conf=.001, max_det=1000, save=False)[0]
        predicted[key] = [dict(class_id=int(k), score=score, bbox=[x1, y1, x2, y2])
                          for x1, y1, x2, y2, score, k in result.boxes.data.cpu().tolist()]
        elapsed += perf_counter() - start
        rss = max(rss, process.memory_info().rss)
    if sha256(path) != digest:
        raise ValueError('Checkpoint changed during evaluation')
    metrics = evaluate(truth, predicted, spec['classes'], confidence=confidence)
    return dict(metrics, corpus_id=corpus_id, manifest_sha256=entry['manifest_sha256'],
                verified=entry['verified'], split=split, image_size=image_size, model_sha256=digest,
                latency_ms=elapsed * 1000 / len(truth), sampled_peak_rss_bytes=rss,
                manual_review_minutes=spec.get('review_minutes'))


_INVALID = (KeyError, ValueError, TypeError, AttributeError, OverflowError)


def _check_report(model, reasons):
    """Raise on malformed evidence. Note, but do not raise on, an inadmissible split."""
    if model.get('verified') is not True or model.get('split') != 'val':
        reasons.append('Independent verified real validation required')
    for key in ('map50', 'map50_95', 'precision', 'recall', 'count_wape'):
        value = model[key]
        if type(value) not in (float, int) or not math.isfinite(value) or value < 0 or (key != 'count_wape' and value > 1):
            raise ValueError
    for key in ('model_sha256', 'manifest_sha256'):
        if len(bytes.fromhex(model[key])) != 32:
            raise ValueError
    if not model['per_class']:
        raise ValueError
    for row in model['per_class'].values():
        if type(row['support']) is not int or row['support'] < 0:
            raise ValueError
        for m in ('recall', 'ap50', 'ap50_95'):
            if row['support'] and not 0 <= row[m] <= 1:
                raise ValueError


def _class_keys(per_class, critical):
    by_name = {c['name']: k for k, c in per_class.items()}
    return [str(c) if str(c) in per_class else by_name[c] for c in critical]


def compare(champion, challenger, critical=(), *, min_gain=.005, tolerance=.01,
            class_tolerance=.02, min_support=20):
    """Fail closed on missing evidence. Returns advice without touching a registry.

    Both reports must come from the same verified real validation split, at the
    same confidence and image size, for different checkpoints. Then:

    - mAP50-95, the primary metric, must improve by at least min_gain.
    - mAP50, precision, recall and the unknown rejection rate may each fall by at
      most tolerance (absolute), and count WAPE may rise by at most tolerance.
      A small real validation set cannot tell smaller differences from noise.
    - Per class, recall, AP50 and AP50-95 may each fall by at most
      max(class_tolerance, 1 / support): one instance out of support is the
      resolution of the measurement. When critical classes are configured only
      they are checked, at any support, and a critical class without validation
      instances blocks promotion because it cannot be protected. Otherwise every
      class with at least min_support instances is checked; rarer classes are too
      noisy to veto a model that is better overall.
    """
    reasons = []
    if not champion or not challenger:
        return dict(eligible=False, decision='champion', reasons=['Missing independent baseline or challenger'])
    try:
        if not 0 < min_gain <= 1 or not 0 <= tolerance < 1 or not 0 <= class_tolerance < 1 or min_support < 1:
            raise ValueError
        for model in (champion, challenger):
            _check_report(model, reasons)
        for key in ('corpus_id', 'manifest_sha256', 'confidence', 'image_size', 'images'):
            if not champion[key] or champion[key] != challenger[key]:
                reasons.append('Mismatched ' + key)
        if champion['model_sha256'] == challenger['model_sha256']:
            reasons.append('Identical checkpoint')
        if challenger['map50_95'] < champion['map50_95'] + min_gain:
            reasons.append('Insufficient mAP50-95 improvement')
        for key in ('map50', 'precision', 'recall', 'unknown_rejection_rate'):
            before = champion.get(key)
            if before is not None and not before - tolerance <= challenger[key] <= 1:
                reasons.append(key + ' regression')
        if challenger['count_wape'] > champion['count_wape'] + tolerance:
            reasons.append('Count WAPE regression')
        old, new = champion['per_class'], challenger['per_class']
        if set(old) != set(new):
            raise ValueError
        watched = set(_class_keys(old, critical))
        for key in old:
            a, b = old[key], new[key]
            if (a['name'], a['support']) != (b['name'], b['support']):
                raise ValueError
            support = b['support']
            if key in watched and not support:
                reasons.append('No validation support for critical class ' + key)
            elif key in watched or (not watched and support >= min_support):
                allowed = max(class_tolerance, 1 / support)
                if any(b[m] < a[m] - allowed for m in ('recall', 'ap50_95', 'ap50')):
                    reasons.append(('Critical class' if watched else 'Class') + ' regression ' + key)
    except _INVALID:
        reasons.append('Incomplete or invalid evaluation evidence')
    return dict(eligible=not reasons, decision='champion', reasons=list(dict.fromkeys(reasons)))


def bootstrap(challenger, critical=(), *, min_precision=.6, min_recall=.5, min_support=20):
    """Gate the first model of a project that has no compatible champion.

    With nothing to compare against, the candidate must clear an absolute bar on
    the project's verified real validation split: at least min_support annotated
    instances, aggregate precision and recall at or above their floors, and the
    recall floor for each configured critical class, which needs validation
    instances. Precision has the higher default floor because an active project
    model also proposes pseudo-labels, and false positives cost review time.
    """
    reasons = []
    if not challenger:
        return dict(eligible=False, decision='bootstrap', reasons=['Missing independent evaluation'])
    try:
        if not (0 <= min_precision <= 1 and 0 <= min_recall <= 1) or min_support < 1:
            raise ValueError
        _check_report(challenger, reasons)
        per_class = challenger['per_class']
        support = sum(row['support'] for row in per_class.values())
        if support < min_support:
            reasons.append(f'Insufficient validation support ({support} of {min_support} instances)')
        if challenger['precision'] < min_precision:
            reasons.append('Precision below the first-model floor')
        if challenger['recall'] < min_recall:
            reasons.append('Recall below the first-model floor')
        for key in _class_keys(per_class, critical):
            if not per_class[key]['support']:
                reasons.append('No validation support for critical class ' + key)
            elif per_class[key]['recall'] < min_recall:
                reasons.append('Critical class below the first-model recall floor ' + key)
    except _INVALID:
        reasons.append('Incomplete or invalid evaluation evidence')
    return dict(eligible=not reasons, decision='bootstrap', reasons=list(dict.fromkeys(reasons)))
