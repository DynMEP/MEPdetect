"""Exercise the pinned YOLO11 trainer with tiny synthetic plans on CPU."""

import asyncio
import json
import socket
from types import SimpleNamespace

from PIL import Image, ImageDraw
import pytest


def create_plans(path):
    for split, count in (("train", 4), ("val", 2)):
        for part in ("images", "labels"):
            (path / part / split).mkdir(parents=True)
        for i in range(count):
            plan = Image.new("RGB", (128, 128), "white")
            draw = ImageDraw.Draw(plan)
            x, y = 24 + i * 20, 44 if split == "train" else 82
            draw.line((0, y, 128, y), fill="gray", width=1)
            draw.rectangle((4, 8, 118, 114), outline="gray")
            draw.ellipse((x - 10, y - 10, x + 10, y + 10), outline="black", width=2)
            draw.line((x, y - 10, x, y + 10), fill="black", width=2)
            plan.save(path / "images" / split / f"{i}.png")
            (path / "labels" / split / f"{i}.txt").write_text(
                f"0 {x / 128} {y / 128} {20 / 128} {20 / 128}\n"
            )
    (path / "classes.txt").write_text("synthetic_outlet\n")


@pytest.fixture
def offline(tmp_path, monkeypatch):
    """CPU trainer settings with every non-loopback connection refused and recorded."""
    monkeypatch.setenv("TRAINING_DIR", str(tmp_path))
    monkeypatch.setenv("TRAINING_DEVICE", "cpu")
    monkeypatch.setenv("GENERIC_WEIGHTS_DIR", str(tmp_path))
    monkeypatch.setenv("TRAINING_WORKERS", "0")
    monkeypatch.setenv("YOLO_CONFIG_DIR", str(tmp_path / "settings"))
    attempts = []
    original_connect = socket.socket.connect

    def offline(*args):
        # Python's asyncio socketpair on Windows uses a loopback TCP socket.
        if isinstance(args[0], socket.socket) and args[1][0] in {"127.0.0.1", "::1"}:
            return original_connect(*args)
        attempts.append(True)
        raise OSError("Network disabled during CPU smoke")

    monkeypatch.setattr(socket, "getaddrinfo", offline)
    monkeypatch.setattr(socket.socket, "connect", offline)
    return attempts


@pytest.fixture
def two_threads():
    import torch

    old_threads = torch.get_num_threads()
    torch.set_num_threads(2)
    yield
    torch.set_num_threads(old_threads)


def test_cpu_pause_resume_and_custom_checkpoint(tmp_path, offline, two_threads):
    attempts = offline
    from training_engine import TrainingEngine, TrainingStopped, select_initial_model
    from ultralytics.hub.utils import events
    from ultralytics.utils import SETTINGS
    assert not events.enabled and not SETTINGS["sync"] and not SETTINGS["hub"]
    data = tmp_path / "drawings"
    create_plans(data)
    cfg = SimpleNamespace(model_size="n", epochs=2, batch_size=2, image_size=128,
                          learning_rate=0.001, patience=10, save_period=-1, augment=False)
    engine = TrainingEngine()
    progress = []
    with pytest.raises(TrainingStopped):
        asyncio.run(engine.train("smoke", data, cfg, progress.append, should_stop=lambda: bool(progress)))
    assert [p["epoch"] for p in progress] == [1]
    assert (tmp_path / "smoke" / "resume.pt").is_file()
    result = asyncio.run(engine.train("smoke", data, cfg, progress.append, resume=True))
    assert asyncio.run(engine.train("smoke", data, cfg, progress.append, resume=True)) == result
    assert [p["epoch"] for p in progress] == [1, 2]
    assert result["initialization"] == "yolo11n.yaml"
    assert result["outcome"] == "completed" and result["metrics"]["budget_stopped"] is False
    assert result["model_path"].is_file()
    assert {"precision", "recall", "mAP50", "mAP50-95", "training_time"} <= result["metrics"].keys()
    _, selected = select_initial_model(["synthetic_outlet"], [result["model_path"]], "s")
    assert selected == str(result["model_path"])
    _, selected = select_initial_model(["incompatible"], [result["model_path"]], "s")
    assert selected == "yolo11s.yaml"
    cfg.epochs = 1
    final_progress = []
    with pytest.raises(TrainingStopped):
        asyncio.run(engine.train("final", data, cfg, final_progress.append,
                                 checkpoints=[result["model_path"]],
                                 should_stop=lambda: bool(final_progress)))
    completed = asyncio.run(engine.train("final", data, cfg, final_progress.append, resume=True))
    assert completed["initialization"] == str(result["model_path"])
    assert [p["epoch"] for p in final_progress] == [1]
    assert not attempts
    print(json.dumps({"epochs": progress, "resumed_metrics": result["metrics"]}))


def test_budget_stop_keeps_best_and_extended_taxonomy_reuses_features(tmp_path, offline, two_threads):
    import torch
    from training_engine import TrainingEngine, _local_amp_check, select_initial_model
    from ultralytics.engine import trainer as yolo_trainer
    from ultralytics.nn.tasks import DetectionModel

    data = tmp_path / "drawings"
    create_plans(data)
    cfg = SimpleNamespace(model_size="n", epochs=3, batch_size=2, image_size=128, learning_rate=0.001,
                          patience=10, save_period=-1, augment=False, max_seconds=0.001)
    progress = []
    result = asyncio.run(TrainingEngine().train("budget", data, cfg, progress.append))
    # The budget stops at the first epoch boundary and the run still ends normally.
    assert [p["epoch"] for p in progress] == [1]
    assert result["outcome"] == "budget_stopped" and result["metrics"]["budget_stopped"] is True
    checkpoint = torch.load(result["model_path"], map_location="cpu", weights_only=False)
    assert checkpoint["optimizer"] is None and checkpoint["train_args"]["amp"] is False
    replay = asyncio.run(TrainingEngine().train("budget", data, cfg, progress.append, resume=True))
    assert replay["outcome"] == "budget_stopped" and len(progress) == 1

    # AMP needs CUDA. The local check replaces the upstream one, which downloads a model.
    assert yolo_trainer.check_amp is _local_amp_check
    assert not _local_amp_check(torch.nn.Linear(1, 1))

    # One appended class: the prior detector still initializes the shared layers.
    prior, selected = select_initial_model(["synthetic_outlet", "synthetic_switch"], [result["model_path"]], "n")
    assert selected == str(result["model_path"])
    _, selected = select_initial_model(["synthetic_switch"], [result["model_path"]], "n")
    assert selected == "yolo11n.yaml"
    # The same construction as DetectionTrainer.get_model in Ultralytics 8.3.0.
    fresh = DetectionModel(prior.model.yaml, nc=2, verbose=False)
    fresh.load(prior.model, verbose=False)
    old, new = prior.model.state_dict(), fresh.state_dict()
    shared = [k for k in new if k in old and old[k].shape == new[k].shape]
    assert len(shared) > 0.95 * len(new)
    assert all(torch.equal(new[k].float(), old[k].float()) for k in shared)
    head = [k for k in new if new[k].shape != old.get(k, new[k]).shape]
    assert head and all(".cv3." in k for k in head)
    assert not offline
