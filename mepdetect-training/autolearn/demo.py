"""Offline acceptance run on disposable, procedural engineering sheets."""

import argparse
import json
import os
import secrets
from pathlib import Path

from PIL import Image, ImageDraw

from .registry import sha256

CLASSES = ["Panelboard", "Duplex receptacle"]


def drawing():
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    with fitz.open() as doc:
        legend = doc.new_page(width=320, height=200)
        legend.insert_text((30, 28), "ELECTRICAL LEGEND", fontsize=12)
        plan = doc.new_page(width=320, height=200)
        legend = doc[0]
        plan.insert_text((10, 18), "E-01 REV B", fontsize=9)
        plan.draw_line((24, 32), (295, 32), color=(0.65,) * 3)
        for cid, label in enumerate(CLASSES):
            y = 68 + cid * 48
            legend.insert_text((90, y + 4), label, fontsize=11)
            for page, x in [(legend, 56), (plan, 72), (plan, 192)]:
                if cid:
                    page.draw_circle((x, y), 10)
                    for delta in (-3, 3):
                        page.draw_line((x + delta, y - 12), (x + delta, y + 12))
                else:
                    page.draw_rect((x - 10, y - 10, x + 10, y + 10))
                    page.draw_line((x - 10, y - 10), (x + 10, y + 10))
        return doc.tobytes(no_new_id=True)


def make_corpus(path, tenant, project):
    """Different renderers, source projects and geometry from the legend tiles."""
    path.mkdir(parents=True)
    samples = []
    for index, split in enumerate(("val", "val", "test", "test")):
        source = "procedural-" + split
        image = Image.new("L", (160, 160), 248)
        draw = ImageDraw.Draw(image)
        draw.line((6, 12 + index * 38, 150, 12 + index * 38), fill=120, width=2)
        rows = []
        for cid in range(2):
            x, y = 25 + index * 27, 38 + cid * 68
            box = (x - 12, y - 12, x + 11, y + 11)
            if cid:
                draw.ellipse(box, outline=0, width=2)
                for d in (-4, 4):
                    draw.line((x + d, y - 12, x + d, y + 11), fill=0)
            else:
                draw.rectangle(box, outline=0, width=2)
                draw.line(box, fill=0, width=2)
            rows.append(f"{cid} {x / 160} {y / 160} 0.15 0.15")
        png = path / f"{index}.png"
        image.save(png)
        labels = png.with_suffix(".txt")
        labels.write_text("\n".join(rows) + "\n", encoding="ascii")
        samples.append(
            dict(
                image=png.name,
                label=labels.name,
                kind="verified",
                complete=True,
                split=split,
                source_project=source,
                revision="A",
                source_sha256=sha256(png),
            )
        )
    spec = dict(
        synthetic=True,
        authorized_for=dict(tenant=tenant, project=project),
        reviewer="procedural ground truth only",
        authorization_reference="generated internally",
        classes=CLASSES,
        samples=samples,
    )
    manifest = path / "corpus.json"
    manifest.write_text(json.dumps(spec, indent=2), encoding="utf8")
    return manifest


def run(path, count=8, train=False, device="auto", image_size=160, epochs=1):
    path = path.resolve()
    path.mkdir(parents=True, exist_ok=False)
    tenant, project = "demo", "pilot"
    import torch

    if device == "auto":
        device = "0" if torch.cuda.is_available() else "cpu"
    if device != "cpu" and not torch.cuda.is_available():
        raise RuntimeError("Install the CUDA environment to request GPU training")
    # Do not inherit a deployment's paths, tokens or job scheduler.
    os.environ.update(
        AUTOLEARN_ROOT=str(path / "private"),
        TRAINING_DEVICE=device,
        AUTOLEARN_WORKERS="0",
        TRAINING_API_KEY=secrets.token_hex(32),
        GENERIC_WEIGHTS_DIR=str(path / "empty"),
        YOLO_CONFIG_DIR=str(path / "config"),
        YOLO_OFFLINE="true",
        YOLO_AUTOINSTALL="false",
        OMP_NUM_THREADS="2",
        MKL_NUM_THREADS="2",
    )
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from .api import router
    from .corpus import import_corpus
    from .store import scope
    from .worker import run_once

    app = FastAPI()
    app.include_router(router)
    directory = scope(tenant, project)
    with TestClient(
        app, headers={"X-API-Key": os.environ["TRAINING_API_KEY"], "X-Tenant-ID": tenant}
    ) as client:

        def call(route, body=None, method="POST", **kwargs):
            response = client.request(
                method, "/api/autolearn/" + route, params={"project": project}, json=body, **kwargs
            )
            response.raise_for_status()
            return response.json()

        def process():
            if not run_once(directory):
                raise RuntimeError("Worker found no pending job")
            state = call("state", method="GET")
            if state["jobs"][0]["status"] != "completed":
                raise RuntimeError(state["jobs"][0])
            return state

        call("settings", dict(enabled=True, classes=CLASSES), "PUT")
        pdf = drawing()
        (path / "sample.pdf").write_bytes(pdf)
        call("drawings", files={"file": ("sample.pdf", pdf)}, data={"authorized": "true"})
        data = process()
        if sorted(s["description"] for s in data["symbols"]) != sorted(CLASSES):
            raise RuntimeError("Unexpected extraction")
        for symbol in data["symbols"]:
            # Only this procedural fixture knows the answers by construction.
            call(
                "review",
                dict(
                    kind="symbol",
                    ids=[symbol["id"]],
                    status="APPROVED",
                    class_id=CLASSES.index(symbol["description"]),
                ),
            )
        call("generate", dict(count=count, seed=42, size=1024))
        data = process()
        dataset = data["datasets"][0]
        corpus = import_corpus(
            directory, make_corpus(path / "evaluation", tenant, project), tenant, project
        )
        report = dict(
            synthetic=True,
            device=device,
            torch=torch.__version__,
            cuda=torch.version.cuda,
            gpu=torch.cuda.get_device_name(0) if device != "cpu" else None,
            references=len(data["symbols"]),
            proposals=len(data["candidates"]),
            dataset=dataset,
            corpus=corpus,
            counts_expected=[2, 2],
        )
        if train:
            call(
                "train",
                dict(
                    dataset_id=dataset["id"],
                    corpus_id=corpus["id"],
                    epochs=epochs,
                    batch_size=2,
                    image_size=image_size,
                    seed=42,
                    max_seconds=120,
                ),
            )
            state = process()
            report["candidate"] = state["models"][0]
            if state["active"] or report["candidate"]["gate"]["eligible"]:
                raise RuntimeError("Synthetic promotion guard failed")
        (path / "report.json").write_text(json.dumps(report, indent=2), encoding="utf8")
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--train", action="store_true")
    parser.add_argument("--count", type=int, default=8)
    parser.add_argument("--device", choices=["auto", "0", "cpu"], default="auto")
    parser.add_argument("--image-size", type=int, default=160)
    parser.add_argument("--epochs", type=int, choices=range(1, 6), default=1)
    args = parser.parse_args()
    print(
        json.dumps(
            run(args.output, args.count, args.train, args.device, args.image_size, args.epochs), indent=2
        )
    )
