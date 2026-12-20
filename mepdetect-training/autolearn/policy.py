"""Validated project policy and bounded experiment search."""

import math
import os
import random
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, protected_namespaces=())


class Generation(Payload):
    count: int = Field(100, ge=1, le=100000)
    size: int = Field(1024, ge=128, le=2048)
    seed: int = Field(42, ge=0, le=2147483647)
    augmentation_strength: float = Field(0.5, ge=0, le=1)
    negative_fraction: float = Field(0.15, ge=0, le=0.9)

    @model_validator(mode="after")
    def capacity(self):
        if self.count > int(os.getenv("AUTOLEARN_MAX_SAMPLES", "1000")):
            raise ValueError("Generation exceeds sample budget")
        return self


class Parameters(Payload):
    epochs: int = Field(1, ge=1, le=300)
    batch_size: int = Field(2, ge=1, le=32)
    image_size: int = Field(1024, ge=128, le=1536, multiple_of=32)
    model_size: Literal["n", "s", "m", "l", "x"] = "n"
    optimizer: Literal["SGD", "AdamW", "Adam"] = "AdamW"
    learning_rate: float = Field(0.001, ge=0.00001, le=0.05)
    patience: int = Field(5, ge=1, le=100)
    freeze: int = Field(0, ge=0, le=16)
    augment: bool = True
    augmentation_strength: float = Field(0.5, ge=0, le=1)
    synthetic_fraction: float = Field(1, ge=0, le=1)
    verified_fraction: float = Field(1, ge=0, le=1)
    pseudo_fraction: float = Field(0, ge=0, le=1)
    replay_limit: int = Field(100, ge=0, le=10000)
    confidence: float = Field(0.25, ge=0.01, le=0.99)
    max_seconds: int = Field(600, ge=10, le=86400)
    seed: int = Field(42, ge=0, le=2147483647)
    trials: int = Field(1, ge=1, le=5)

    @model_validator(mode="after")
    def budget(self):
        if self.max_seconds * self.trials > int(os.getenv("AUTOLEARN_MAX_SECONDS", "3600")):
            raise ValueError("Experiment exceeds time budget")
        if self.epochs * self.trials > int(os.getenv("AUTOLEARN_MAX_EPOCHS", "30")):
            raise ValueError("Experiment exceeds epoch budget")
        return self


class Training(Parameters):
    dataset_id: str
    corpus_id: str | None = None


class Cycle(Payload):
    generate: Generation = Field(default_factory=Generation)
    train: Parameters = Field(default_factory=Parameters)


class Gate(Payload):
    """Promotion gate tolerances. evaluation.compare and evaluation.bootstrap state the rules.

    The bounds keep a project from configuring the gate away: a challenger must
    always improve mAP50-95, and a first model must always clear real floors.
    """

    min_gain: float = Field(0.005, ge=0.001, le=0.2)
    tolerance: float = Field(0.01, ge=0, le=0.05)
    class_tolerance: float = Field(0.02, ge=0, le=0.1)
    class_support: int = Field(20, ge=5, le=100000)
    bootstrap_precision: float = Field(0.6, ge=0.3, le=1)
    bootstrap_recall: float = Field(0.5, ge=0.3, le=1)
    bootstrap_support: int = Field(20, ge=10, le=100000)

    def champion(self):
        """Keyword arguments for evaluation.compare."""
        return dict(min_gain=self.min_gain, tolerance=self.tolerance,
                    class_tolerance=self.class_tolerance, min_support=self.class_support)

    def first(self):
        """Keyword arguments for evaluation.bootstrap."""
        return dict(min_precision=self.bootstrap_precision, min_recall=self.bootstrap_recall,
                    min_support=self.bootstrap_support)


def gate(cfg):
    """Gate options from project settings, with the defaults for older projects."""
    return Gate.model_validate(cfg.get("gate") or {})


class Settings(Payload):
    enabled: bool
    classes: list[str] = Field(max_length=2048)
    min_new_symbols: int | None = Field(None, ge=0, le=100000)
    schedule_hours: int | None = Field(None, ge=0, le=8760)
    on_new_class: bool | None = None
    critical: list[int] | None = None
    auto_promote: bool | None = None
    cycle: Cycle | None = None
    gate: Gate | None = None


class Region(Payload):
    page: int = Field(ge=1)
    bbox: tuple[float, float, float, float]
    # symbol: a reference; exclude: an area not counted; drop: remove the automatic
    # legend reference at this box, without excluding the area.
    kind: Literal["exclude", "symbol", "drop"] = "symbol"
    description: str = Field("", max_length=512)
    # Where the description is written on the sheet, to show and correct it.
    text_bbox: tuple[float, float, float, float] | None = None
    # The automatic reference a corrected symbol box replaces, when they barely overlap.
    replaces: tuple[float, float, float, float] | None = None
    # A reference marked on the symbol itself in the drawing, where no legend shows
    # it: the area stays searchable, so this symbol is counted too.
    counted: bool = False

    @model_validator(mode="after")
    def valid(self):
        boxes = [b for b in (self.bbox, self.text_bbox, self.replaces) if b is not None]
        if any(b[0] >= b[2] or b[1] >= b[3] for b in boxes) or (
            self.kind == "symbol" and not self.description.strip()
        ):
            raise ValueError("Select a nonempty region and describe the symbol")
        if self.counted and self.kind != "symbol":
            raise ValueError("Only a symbol reference can be counted")
        return self


class RegionKey(Payload):
    page: int = Field(ge=1)
    bbox: tuple[float, float, float, float]


class TextQuery(Payload):
    page: int = Field(ge=1)
    bbox: tuple[float, float, float, float]
    # inside: the words in the box; beside: the legend paragraph right of a symbol.
    mode: Literal["inside", "beside"] = "inside"


class Extraction(Payload):
    regions: list[Region] = Field(default_factory=list, max_length=128)
    # Saved regions to drop, named by page and box: indexes could shift under a
    # concurrent extraction.
    remove: list[RegionKey] = Field(default_factory=list, max_length=128)


class Correction(Payload):
    """A person's correction of one proposal: its box, and the legend reference it
    shows (symbol_id) or a description when no reference fits."""

    bbox: tuple[float, float, float, float] | None = None
    symbol_id: str | None = Field(None, max_length=64)
    description: str | None = Field(None, max_length=512)

    @model_validator(mode="after")
    def valid(self):
        if self.bbox is None and self.symbol_id is None and not (self.description or "").strip():
            raise ValueError("Nothing to correct")
        if self.symbol_id is not None and (self.description or "").strip():
            raise ValueError("Choose a legend reference or type a description, not both")
        if self.bbox is not None and (self.bbox[0] >= self.bbox[2] or self.bbox[1] >= self.bbox[3]):
            raise ValueError("Select a nonempty box")
        return self


class Review(Payload):
    kind: Literal["symbol", "candidate"]
    ids: list[str] = Field(min_length=1, max_length=500)
    status: Literal["APPROVED", "REJECTED"]
    class_id: int | None = None
    save_variant: bool = False
    allowed_rotations: list[Literal[0, 90, 180, 270]] = Field(default_factory=lambda: [0], max_length=4)


def experiments(params, *, vary_model_size=True):
    """Sample only within the requested per-trial maxima. Baseline is always trial zero.

    The learning rate is drawn log-uniformly from two decades below the requested
    rate up to that rate. Pass vary_model_size=False when training starts from a
    project checkpoint: the checkpoint fixes the architecture, so a sampled size
    would be recorded but have no effect. The draws stay the same either way.
    """
    initial = Parameters.model_validate(params).model_dump()
    top = math.log10(initial["learning_rate"])
    # 0.00001 is the field's lower bound.
    bottom = math.log10(max(0.00001, initial["learning_rate"] / 100))
    rng = random.Random(initial["seed"])
    yield initial
    for _ in range(1, initial["trials"]):
        values = dict(initial)
        for key, choices in {
            "batch_size": [1, 2, 4, 8],
            "image_size": [320, 640, 1024, 1280, 1536],
            "epochs": [1, 3, 5, 10, 20],
            "synthetic_fraction": [0.25, 0.5, 0.75],
            "augmentation_strength": [0.15, 0.35, 0.6],
        }.items():
            values[key] = rng.choice([initial[key]] + [v for v in choices if v < initial[key]])
        values.update(
            optimizer=rng.choice(["AdamW", "SGD", "Adam"]),
            learning_rate=min(initial["learning_rate"], 10 ** rng.uniform(bottom, top)),
            freeze=rng.choice([0, 4, 8]),
            model_size=rng.choice("nsmlx"[: 1 + "nsmlx".index(initial["model_size"])]),
            confidence=rng.choice([initial["confidence"], 0.15, 0.35]),
        )
        if not vary_model_size:
            values["model_size"] = initial["model_size"]
        yield Parameters.model_validate(values).model_dump()
