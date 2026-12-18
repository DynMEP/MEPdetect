"""
Tile merging and per-class cut-offs in DetectionEngine.

The engine is built without loading weights: these rules act on detection
dicts, and a fake model stands in where a prediction is needed.
"""

import json

import numpy as np
import pytest

from detection_engine import DetectionEngine, load_class_thresholds


def make_engine(**overrides):
    engine = object.__new__(DetectionEngine)
    engine.confidence_threshold = 0.25
    engine.iou_threshold = 0.45
    engine.tile_size = 100
    engine.tile_overlap = 0.25
    engine.tile_above = 150
    engine.cross_class_iou = 0.7
    engine.seam_containment = 0.6
    engine.class_thresholds = {}
    engine.device = "cpu"
    engine.is_generic = False
    for key, value in overrides.items():
        setattr(engine, key, value)
    engine.predict_conf = min([engine.confidence_threshold,
                               *engine.class_thresholds.values()])
    return engine


def det(x1, y1, x2, y2, conf=0.9, cls=0, name=None, cut=False):
    d = {
        "class_id": cls,
        "class_name": name or f"class{cls}",
        "confidence": conf,
        "bbox": {"x1": x1, "y1": y1, "x2": x2, "y2": y2,
                 "width": x2 - x1, "height": y2 - y1,
                 "center_x": (x1 + x2) / 2, "center_y": (y1 + y2) / 2},
    }
    if cut:
        d["_cut"] = True
    return d


def test_same_class_double_hit_is_merged():
    engine = make_engine()
    kept = engine._merge_overlapping([det(0, 0, 10, 10, 0.9), det(1, 1, 11, 11, 0.8)])
    assert len(kept) == 1 and kept[0]["confidence"] == 0.9


def test_half_symbol_on_a_seam_yields_to_the_whole_one():
    # The cut half is more confident, and its IoU with the whole box is only
    # 0.5 - plain NMS kept both and counted the symbol twice.
    engine = make_engine()
    whole = det(0, 0, 20, 20, 0.6)
    half = det(10, 0, 20, 20, 0.95, cut=True)
    kept = engine._merge_overlapping([half, whole])
    assert kept == [whole]
    assert "_cut" not in kept[0]


def test_cut_box_with_no_whole_counterpart_is_kept():
    # A symbol bigger than the overlap is cut in every tile; dropping all its
    # pieces would lose it.
    engine = make_engine()
    kept = engine._merge_overlapping([det(0, 0, 10, 10, cut=True)])
    assert len(kept) == 1 and "_cut" not in kept[0]


def test_one_symbol_read_as_two_classes_is_counted_once():
    engine = make_engine()
    kept = engine._merge_overlapping([
        det(0, 0, 10, 10, 0.7, cls=0, name="receptacle_duplex"),
        det(0, 0, 10, 11, 0.5, cls=2, name="receptacle_gfci"),
    ])
    assert len(kept) == 1
    assert kept[0]["class_name"] == "receptacle_duplex"
    assert kept[0]["alternatives"] == [
        {"class_id": 2, "class_name": "receptacle_gfci", "confidence": 0.5}
    ]


def test_neighbouring_symbols_of_other_classes_both_survive():
    # A switch beside a receptacle overlaps it a little; both are real.
    engine = make_engine()
    kept = engine._merge_overlapping([
        det(0, 0, 10, 10, cls=0), det(7, 0, 17, 10, cls=6),
    ])
    assert len(kept) == 2
    assert all("alternatives" not in d for d in kept)


def test_seam_test_ignores_sheet_edges():
    box = {"x1": 0.0, "y1": 0.0, "x2": 10.0, "y2": 10.0}
    # Top-left tile: its left and top sides are the sheet's own edges.
    assert not DetectionEngine._touches_seam(box, 100, 100, (False, False, True, True))
    # A tile further right: its left side is a seam.
    assert DetectionEngine._touches_seam(box, 100, 100, (True, False, True, True))
    far = {"x1": 50.0, "y1": 50.0, "x2": 99.0, "y2": 60.0}
    assert DetectionEngine._touches_seam(far, 100, 100, (False, False, True, False))
    assert not DetectionEngine._touches_seam(far, 100, 100, (False, False, False, False))


def test_per_class_cut_offs_replace_the_global_one():
    engine = make_engine(class_thresholds={"rare": 0.1, "noisy": 0.6})
    assert engine.predict_conf == 0.1
    kept = engine._keep_confident([
        det(0, 0, 1, 1, 0.15, name="rare"),
        det(0, 0, 1, 1, 0.5, name="noisy"),
        det(0, 0, 1, 1, 0.3, name="other"),
        det(0, 0, 1, 1, 0.2, name="other"),
    ])
    assert [(d["class_name"], d["confidence"]) for d in kept] == [
        ("rare", 0.15), ("other", 0.3)
    ]


def test_threshold_profile_is_read_next_to_the_weights(tmp_path):
    weights = tmp_path / "model.pt"
    weights.write_bytes(b"")
    assert load_class_thresholds(weights) == {}
    (tmp_path / "model.thresholds.json").write_text(json.dumps({"a": 0.4}))
    assert load_class_thresholds(weights) == {"a": 0.4}
    (tmp_path / "model.thresholds.json").write_text(json.dumps({"a": 4}))
    assert load_class_thresholds(weights) == {}


def test_missing_weights_fail_instead_of_falling_back(tmp_path):
    with pytest.raises(FileNotFoundError):
        DetectionEngine(model_path=tmp_path / "absent.pt", device="cpu")


class _Boxes:
    def __init__(self, rows):
        rows = np.array(rows, dtype=float).reshape(-1, 6)
        self.xyxy = _T(rows[:, :4])
        self.conf = _T(rows[:, 4])
        self.cls = _T(rows[:, 5])


class _T:
    def __init__(self, a):
        self.a = a

    def cpu(self):
        return self

    def numpy(self):
        return self.a


class _Result:
    def __init__(self, rows):
        self.boxes = _Boxes(rows)
        self.names = {0: "sym"}


class _SymbolOnASeam:
    """Sees one 20 px symbol centred on the seam at x=75 of a 175 px sheet."""

    def predict(self, source, **kwargs):
        out = []
        for crop in source:
            # The tile starting at 0 is 100 wide and cuts the symbol at 100;
            # the one starting at 75 holds it whole at 0..20.
            if crop.shape[1] == 100 and crop[0, 0, 0] == 0:
                out.append(_Result([[85, 40, 100, 60, 0.95, 0]]))
            else:
                out.append(_Result([[10, 40, 30, 60, 0.8, 0]]))
        return out


def test_tiled_sheet_counts_a_seam_symbol_once():
    engine = make_engine(model=_SymbolOnASeam())
    sheet = np.full((100, 175, 3), 255, dtype=np.uint8)
    sheet[:, :75] = 0  # lets the fake model tell the left tile apart
    found = engine._detect_tiled(sheet)
    assert len(found) == 1
    assert found[0]["bbox"]["x1"] == 85 and found[0]["bbox"]["x2"] == 105
