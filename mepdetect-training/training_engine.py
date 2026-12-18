"""Local YOLO11 fine-tuning with explicit taxonomy and checkpoint provenance."""

import json
import math
import os
from pathlib import Path
import shutil
import threading
import time

os.environ["YOLO_OFFLINE"] = "true"
os.environ["YOLO_AUTOINSTALL"] = "false"
os.environ.setdefault("YOLO_CONFIG_DIR", str(Path(os.getenv("TRAINING_DIR", "/app/training")) / ".yolo"))

import torch
import yaml
import matplotlib
from ultralytics import YOLO
from ultralytics.data import utils as yolo_data
from ultralytics.engine import trainer as yolo_trainer
from ultralytics.hub.utils import events
from ultralytics.utils import SETTINGS, plotting
from autolearn.registry import sha256

# Integrations can transmit training artifacts when a host has saved credentials.
events.enabled = False
for integration in ("hub", "sync", "wandb", "comet", "clearml", "mlflow", "neptune", "dvc", "raytune"):
    if integration in SETTINGS:
        # SETTINGS.__setitem__ writes to disk, including when a local developer
        # has explicitly configured an existing YOLO_CONFIG_DIR.
        dict.__setitem__(SETTINGS, integration, False)


def _local_font(font=None):
    """Use the font shipped with Matplotlib, including for non-ASCII labels."""
    return Path(matplotlib.get_data_path()) / "fonts" / "ttf" / "DejaVuSans.ttf"


# In 8.3.0 these import sites call check_font even with YOLO_OFFLINE=true.
# Restrict the override to this training process and leave host fonts untouched.
yolo_data.check_font = _local_font
plotting.check_font = _local_font


def _local_amp_check(model):
    """Allow AMP on CUDA without the upstream check's reference checkpoint download."""
    return next(model.parameters()).device.type == "cuda" and os.getenv("TRAINING_AMP", "1") != "0"


# The upstream check compares against a downloaded YOLOv8n, which this offline
# process must not fetch. TRAINING_AMP=0 disables AMP on a GPU that shows NaN losses.
yolo_trainer.check_amp = _local_amp_check


class TrainingStopped(Exception):
    """A requested stop was honored at an epoch boundary."""


def _names(model):
    return [model.names[i] for i in range(len(model.names))]


def extract_metrics(result):
    values = getattr(result, "results_dict", result) or {}
    keys = {"precision": "precision(B)", "recall": "recall(B)",
            "mAP50": "mAP50(B)", "mAP50-95": "mAP50-95(B)"}
    metrics = {key: float(values["metrics/" + metric]) for key, metric in keys.items()
               if "metrics/" + metric in values}
    if not all(map(math.isfinite, metrics.values())):
        raise ValueError("Nonfinite validation result")
    return metrics


def select_initial_model(classes, checkpoints, model_size):
    """Select a local detector in the caller's authorized scope to initialize training.

    The first checkpoint with exactly these classes wins. Otherwise the first one
    that shares a class name but has a different class count is used: training
    builds a fresh model for the new count and Ultralytics copies every tensor
    whose shape matches, i.e. the backbone, neck and box regression, while the
    class output layer starts fresh. Equal counts with different names are
    skipped because their class rows would transfer to the wrong classes.
    Any project checkpoint fixes the architecture, so model_size then applies
    only to the generic fallback.
    """
    related = None
    for checkpoint in checkpoints:
        path = Path(checkpoint)
        if path.is_file():
            model = YOLO(str(path))
            if model.task != "detect":
                continue
            names = _names(model)
            if names == classes:
                return model, str(path)
            if related is None and len(names) != len(classes) and set(names) & set(classes):
                related = model, str(path)
    if related:
        return related
    # A generic checkpoint is permitted as a feature initializer only.
    generic = Path(os.getenv("GENERIC_WEIGHTS_DIR", os.getenv("MODELS_DIR", "/app/models"))) / f"yolo11{model_size}.pt"
    source = str(generic) if generic.is_file() else f"yolo11{model_size}.yaml"
    return YOLO(source), source


class TrainingEngine:
    def __init__(self):
        self.active_trainings = {}
        self.device = os.getenv("TRAINING_DEVICE") or ("0" if torch.cuda.is_available() else "cpu")

    async def train(self, job_id, dataset_path, config, on_progress=None, *,
                    output_dir=None, checkpoints=(), resume=False, should_stop=None):
        run = (Path(output_dir) if output_dir else
               Path(os.getenv("TRAINING_DIR", "/app/training")) / job_id).resolve()
        run.mkdir(parents=True, exist_ok=True)
        classes = (Path(dataset_path) / "classes.txt").read_text(encoding="utf-8-sig").splitlines()
        if not classes or not all(classes) or len(set(classes)) != len(classes):
            raise ValueError("Expected a unique nonempty name at each canonical class ID")
        data = {"path": str(Path(dataset_path).resolve()), "train": "images/train",
                "val": "images/val", "names": classes}
        # The operator queue verifies the full snapshot digest before each run
        # and materializes the same dataset in a fresh temporary directory.
        identity = dict(data, path=getattr(config, "dataset_id", data["path"]))
        best = run / "train" / "weights" / "best.pt"
        journal = run / "fit.json"
        state = {}
        if resume and journal.is_file():
            state = json.loads(journal.read_text(encoding="utf-8"))
            if state["job_id"] != job_id or state["data"] != identity or state["epochs"] != config.epochs:
                raise ValueError("Training job does not match its recovery metadata")
            # Pausing or losing power during subsequent independent evaluation
            # must not trigger a second fit or try to resume a stripped last.pt.
            if "completed" in state:
                if sha256(best) != state["completed"]:
                    raise ValueError("Candidate checkpoint changed after training")
                return dict(model_path=best, metrics=state["metrics"], initialization=state["initialization"],
                            outcome=state.get("outcome", "completed"))
        yaml_path = run / "dataset.yaml"
        yaml_path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
        recovery = run / "resume.pt"
        last = run / "train" / "weights" / "last.pt"
        resume_path = recovery if recovery.exists() else last
        if resume and resume_path.is_file():
            model, initialization = YOLO(str(resume_path)), str(resume_path)
            if model.ckpt.get("epoch", -1) < 0 or model.ckpt.get("optimizer") is None:
                raise ValueError("Interrupted job checkpoint has no optimizer state")
            args = model.ckpt["train_args"]
            if (_names(model) != classes or
                    Path(args["project"]).resolve() != run or
                    Path(args["data"]).resolve() != yaml_path or args["epochs"] != config.epochs):
                raise ValueError("Resume checkpoint does not belong to this run")
        else:
            resume = False
            model, initialization = select_initial_model(classes, checkpoints, config.model_size)

        event = threading.Event()
        self.active_trainings[job_id] = event
        finished = False
        elapsed = state.get("seconds", 0.0)
        initialization = state.get("initialization", initialization)

        def record(**extra):
            info = dict(job_id=job_id, data=identity, epochs=config.epochs, initialization=initialization,
                        seconds=elapsed + time.monotonic() - started, **extra)
            staged = journal.with_suffix(".tmp")
            staged.write_text(json.dumps(info, allow_nan=False), encoding="utf-8")
            staged.replace(journal)

        def stopped():
            return event.is_set() or (should_stop is not None and should_stop())

        def after_validation(trainer):
            nonlocal finished
            # on_model_save is after validation, and unlike on_fit_epoch_end
            # it is never repeated after the optimizer has been stripped.
            finished = bool(trainer.stop)
            if not finished:
                temporary = recovery.with_suffix(".tmp")
                shutil.copyfile(trainer.last, temporary)
                temporary.replace(recovery)
                record()
            if on_progress:
                on_progress({"epoch": trainer.epoch + 1,
                             "progress": min(100, int((trainer.epoch + 1) / config.epochs * 100)),
                             "metrics": extract_metrics(trainer.metrics)})
            if stopped():
                event.set()
                trainer.stop = True

        started = time.monotonic()
        max_seconds = getattr(config, "max_seconds", None)
        budget_stopped = False

        def enforce_budget(trainer):
            nonlocal budget_stopped
            # Ultralytics checks trainer.stop after validation, so the current
            # epoch finishes and best.pt stays a complete, registrable candidate.
            # The budget can therefore overrun by up to one epoch and one
            # validation pass. The time= train argument is not used because it
            # also stretches the epoch count to fill the time.
            if max_seconds and elapsed + time.monotonic() - started >= max_seconds:
                budget_stopped = trainer.stop = True

        model.add_callback("on_model_save", after_validation)
        model.add_callback("on_train_batch_end", enforce_budget)
        try:
            if stopped():
                raise TrainingStopped()
            strength = getattr(config, "augmentation_strength", 1.0) if config.augment else 0
            if not 0 <= strength <= 1:
                raise ValueError("Augmentation strength must be between 0 and 1")
            result = model.train(
                data=str(yaml_path), epochs=config.epochs, batch=config.batch_size,
                imgsz=config.image_size, lr0=config.learning_rate, patience=config.patience,
                save_period=getattr(config, "save_period", -1), device=self.device, project=str(run),
                name="train", exist_ok=True, workers=int(os.getenv("TRAINING_WORKERS", "0")),
                resume=bool(resume), pretrained=False, plots=False,
                amp=self.device != "cpu" and torch.cuda.is_available(),
                optimizer=getattr(config, "optimizer", "AdamW"), freeze=getattr(config, "freeze", None),
                seed=getattr(config, "seed", 0),
                # Flips and geometric distortion can change engineering meaning.
                fliplr=0, flipud=0, perspective=0, shear=0, degrees=0, mosaic=0,
                mixup=0, scale=0.15 * strength,
                translate=0.05 * strength, hsv_h=0, hsv_s=0, hsv_v=0.15 * strength)
            metrics = extract_metrics(result)
            metrics["training_time"] = elapsed + time.monotonic() - started
            if self.device != "cpu" and torch.cuda.is_available():
                metrics["gpu_peak_allocated_mb"] = torch.cuda.max_memory_allocated() / 1024**2
            if not best.is_file():
                raise RuntimeError("Training did not produce a candidate checkpoint")
            outcome = "budget_stopped" if budget_stopped else "completed"
            metrics["budget_stopped"] = budget_stopped
            if finished:
                record(completed=sha256(best), metrics=metrics, outcome=outcome)
            if stopped():
                raise TrainingStopped()
            return {"model_path": best, "metrics": metrics, "initialization": initialization,
                    "outcome": outcome}
        finally:
            self.active_trainings.pop(job_id, None)

    async def stop_training(self, job_id):
        if job_id in self.active_trainings:
            self.active_trainings[job_id].set()

    def get_device_info(self):
        info = {"device": self.device, "cuda_available": torch.cuda.is_available(),
                "cuda_version": torch.version.cuda, "cpu_cores": os.cpu_count()}
        if torch.cuda.is_available():
            info.update(cuda_device=torch.cuda.get_device_name(0),
                        cuda_memory_total=torch.cuda.get_device_properties(0).total_memory / 1e9)
        return info
