"""Job implementations. Artifacts remain private until their database transaction commits."""

import asyncio
import json
import os
import shutil
import time
from types import SimpleNamespace

import psutil

from .policy import Cycle, experiments, gate
from .registry import activate, checked_path, sha256
from .store import approved, artifact, audit, enqueue, get, items, now, put, settings, transaction, uid


def revisions(refs):
    return {(s["id"], s["class_id"], s["version"]) for s in refs}


def verify_templates(refs):
    for ref in refs:
        if sha256(ref["raster_path"]) != ref["raster_sha256"]:
            raise ValueError("Approved template changed")


def publish_image(directory, folder, db, item):
    source = artifact(folder, item["raster_path"])
    if not source.is_file():
        raise ValueError("Missing preview")
    item["raster_sha256"] = sha256(source)
    item["raster_path"] = source.relative_to(directory).as_posix()
    put(db, "images", {"id": item["id"], "path": item["raster_path"]})


def _same_region(a, b):
    return a["page"] == b["page"] and all(abs(x - y) < 0.01 for x, y in zip(a["bbox"], b["bbox"]))


def merge_regions(saved, new, remove=()):
    """Saved regions minus the removed ones, then the new ones.

    Marking the same box again replaces it, so a corrected description or kind
    does not leave a duplicate reference behind.
    """
    kept = [r for r in saved if not any(_same_region(r, k) for k in remove)]
    for region in new:
        kept = [r for r in kept if not _same_region(r, region)]
        kept.append(region)
    return kept


def page_crop(directory, db, page, bbox, key):
    """Cut a box (page units) from a published page raster into a new image record.
    Returns the candidate's raster_path and raster_sha256."""
    import numpy as np
    from PIL import Image

    from .vision_pages import crop

    x0, y0, x1, y1 = page["extent"]
    if not (x0 <= bbox[0] < bbox[2] <= x1 and y0 <= bbox[1] < bbox[3] <= y1):
        raise ValueError("Box outside page")
    path = artifact(directory, page["raster_path"])
    if sha256(path) != page["raster_sha256"]:
        raise ValueError("Page image changed")
    with Image.open(path) as image:
        gray = np.array(image.convert("L"))
    scale = page["render_scale"]
    # Page units to the raster's own units: CAD sheets count Y upwards.
    width, height = gray.shape[1] / scale, gray.shape[0] / scale
    left = (bbox[0] - x0) / (x1 - x0) * width
    right = (bbox[2] - x0) / (x1 - x0) * width
    if page["coordinate_system"] == "cad_world":
        top, bottom = (y1 - bbox[3]) / (y1 - y0) * height, (y1 - bbox[1]) / (y1 - y0) * height
    else:
        top, bottom = (bbox[1] - y0) / (y1 - y0) * height, (bbox[3] - y0) / (y1 - y0) * height
    patch = crop(gray, [left, top, right, bottom], scale)
    if min(patch.shape) < 3:
        raise ValueError("Box too small")
    folder = directory / "corrections"
    folder.mkdir(exist_ok=True)
    target = folder / (uid() + ".png")
    with target.open("xb") as handle:
        Image.fromarray(patch).save(handle, format="PNG")
    relative = target.relative_to(directory).as_posix()
    put(db, "images", {"id": key, "path": relative})
    return dict(raster_path=relative, raster_sha256=sha256(target))


def _carry_reviewed(db, drawing, result):
    """Proposals a person reviewed or corrected survive a new extraction; new
    detections at their place are dropped, so a rejected box stays rejected and a
    corrected one is not proposed again. Their legend reference is matched again by
    page and description, since references get new ids each extraction."""
    from .vision_matching import iou

    kept = [
        c
        for c in items(db, "candidates")
        if c["drawing_id"] == drawing["id"]
        and not c.get("superseded")
        and (c.get("reviewed") or c.get("corrected"))
    ]
    result["candidates"] = [
        c
        for c in result["candidates"]
        if not any(k["page"] == c["page"] and iou(k["bbox"], c["bbox"]) >= 0.45 for k in kept)
    ]
    names = {(s["page"], s.get("description")): s["id"] for s in result["symbols"]}
    for row in kept:
        old = get(db, "symbols", row["symbol_id"]) if row.get("symbol_id") else None
        if old and old.get("drawing_id") == drawing["id"]:
            row["description"] = row.get("description") or old.get("description")
            row["symbol_id"] = names.get((old["page"], old.get("description")))
    return {row["id"]: row for row in kept}


def extract(directory, args, check):
    from .vision import analyze

    with transaction(directory) as db:
        cfg = settings(db)
        drawing = get(db, "drawings", args["drawing_id"])
        library = approved(db, directory)
        champion = get(db, "models", cfg["active"]) if cfg["active"] else None
    teacher = None
    if champion:
        from training_engine import YOLO

        teacher = YOLO(str(checked_path(directory, champion)))
    regions = merge_regions(drawing.get("regions", []), args["regions"], args.get("remove", []))
    if len(regions) > 128:
        raise ValueError("Too many manual regions")
    folder = directory / "extracts" / uid()
    folder.parent.mkdir(parents=True, exist_ok=True)
    try:
        verify_templates(library)
        check(5)
        result = analyze(
            checked_path(directory, drawing),
            folder,
            classes=cfg["classes"],
            regions=regions,
            library=library,
            detector=teacher,
            check=check,
            thresholds={int(k): v for k, v in cfg.get("thresholds", {}).items()},
        )
        check(90)
        version = drawing.get("version", 0) + 1
        with transaction(directory) as db:
            if settings(db)["classes"] != cfg["classes"] or revisions(library) != revisions(
                approved(db, directory)
            ):
                raise ValueError("Taxonomy changed. Extract again")
            for page in result["pages"]:
                publish_image(directory, folder, db, page)
                if not drawing["revision"] and page.get("revision"):
                    drawing["revision"] = page["revision"]
            drawing.update(
                encoder=result.get("encoder"),
                pages=result["pages"],
                version=version,
                warnings=result["warnings"],
                regions=regions,
                updated=now(),
            )
            put(db, "drawings", drawing)
            reviewed = _carry_reviewed(db, drawing, result)
            for kind in ("symbols", "candidates"):
                for previous in items(db, kind):
                    if previous["drawing_id"] == drawing["id"] and not previous.get("superseded"):
                        # Retain reviewed templates across re-extractions. Never double-count old detections.
                        if kind == "symbols" and previous["status"] == "APPROVED":
                            continue
                        if kind == "candidates" and previous["id"] in reviewed:
                            put(db, kind, reviewed[previous["id"]])
                            continue
                        put(db, kind, dict(previous, superseded=True))
                for item in result[kind]:
                    publish_image(directory, folder, db, item)
                    item.update(
                        drawing_id=drawing["id"],
                        source_sha256=drawing["sha256"],
                        tenant=cfg["tenant"],
                        project=cfg["project"],
                        revision=drawing["revision"],
                        training_scope="project",
                        version=version,
                        created=now(),
                        updated=now(),
                        provenance="legend" if kind == "symbols" else "pseudo",
                    )
                    put(db, kind, item)
            audit(db, "drawing.extracted", drawing["id"])
    except BaseException:
        if folder.is_dir():
            shutil.rmtree(folder)
        raise


def generate_dataset(directory, args, check):
    from .generation import generate

    with transaction(directory) as db:
        cfg = settings(db)
        refs = approved(db, directory)
    key = uid()
    folder = directory / "datasets" / key
    try:
        verify_templates(refs)
        meta = generate(
            folder, refs, cfg["classes"], **args, check=lambda i: check(int(95 * i / args["count"]))
        )
        check(98)
        meta.update(
            id=key,
            created=now(),
            path=folder.relative_to(directory).as_posix(),
            manifest_sha256=sha256(folder / "manifest.jsonl"),
            sources=[{"id": r["id"], "version": r["version"], "class_id": r["class_id"]} for r in refs],
        )
        with transaction(directory) as db:
            if settings(db)["classes"] != cfg["classes"] or revisions(refs) != revisions(
                approved(db, directory)
            ):
                raise ValueError("Approved references changed during generation")
            put(db, "datasets", meta)
            audit(db, "dataset.created", key)
        return key
    except BaseException:
        if folder.is_dir():
            shutil.rmtree(folder)
        raise


def train(directory, job_id, args, check):
    from training_engine import TrainingEngine
    from .corpus import prepare_run
    from .evaluation import benchmark, bootstrap, compare

    with transaction(directory) as db:
        cfg = settings(db)
        dataset = get(db, "datasets", args["dataset_id"])
        corpus = get(db, "corpora", args["corpus_id"])
        champion = get(db, "models", cfg["active"]) if cfg["active"] else None
        if not {(r["id"], r["class_id"], r["version"]) for r in dataset["sources"]}.issubset(
            revisions(approved(db, directory))
        ):
            raise ValueError("An approved reference changed. Generate a new dataset")
        history = [
            x["id"]
            for x in items(db, "corpora")
            if x["classes"] == cfg["classes"] and x["id"] != corpus["id"]
        ]
        try:
            history = get(db, "replay", job_id)["corpora"]
        except KeyError:
            put(db, "replay", dict(id=job_id, corpora=history))
    if dataset["names"] != cfg["classes"] or corpus["classes"] != dataset["names"]:
        raise ValueError("Taxonomy mismatch")
    if sha256(artifact(directory, dataset["path"]) / "manifest.jsonl") != dataset["manifest_sha256"]:
        raise ValueError("Dataset changed")
    # Only a champion of the current taxonomy can be beaten on the same corpus.
    # After classes are appended it still initializes the shared layers
    # (training_engine.select_initial_model), and candidates face the first-model gate.
    compatible = bool(champion) and champion["names"] == cfg["classes"]
    checkpoints = [checked_path(directory, champion)] if champion else []
    options = gate(cfg)
    trainer = TrainingEngine()
    params = args["params"]
    candidates = []
    for index, trial in enumerate(experiments(params, vary_model_size=not checkpoints)):
        key = f"{job_id}-{index}"
        with transaction(directory) as db:
            existing = next((m for m in items(db, "models") if m["id"] == key), None)
        if existing:
            candidates.append(existing)
            continue

        def progress(percent=0):
            check(int((index * 100 + percent) / params["trials"]))

        progress()
        run = directory / "runs" / key
        view = run / "dataset"
        composition = prepare_run(
            directory, dataset, corpus["id"], view, dict(trial, replay_corpora=history)
        )
        start = time.monotonic()
        peak = psutil.Process().memory_info().rss

        def on_progress(data):
            nonlocal peak
            peak = max(peak, psutil.Process().memory_info().rss)
            check(int((index * 100 + 0.8 * data["progress"]) / params["trials"]), soft=True)

        result = asyncio.run(
            trainer.train(
                key,
                view,
                SimpleNamespace(**trial, save_period=-1),
                on_progress=on_progress,
                output_dir=run,
                checkpoints=checkpoints,
                resume=True,
                should_stop=lambda: check(soft=True),
            )
        )
        progress(82)
        model_path = result["model_path"]
        evaluation = dict(
            image_size=trial["image_size"],
            confidence=trial["confidence"],
            check=lambda *_: progress(88),
            device=trainer.device,
        )
        metrics = benchmark(directory, corpus["id"], model_path, **evaluation)
        if compatible:
            reference = benchmark(directory, corpus["id"], checkpoints[0], **evaluation)
            decision = compare(reference, metrics, critical=cfg["critical"], **options.champion())
        else:
            # No compatible champion: an absolute bar instead of a comparison.
            reference = {}
            decision = bootstrap(metrics, cfg["critical"], **options.first())
        record = dict(
            id=key,
            created=now(),
            names=dataset["names"],
            dataset_id=dataset["id"],
            corpus_id=corpus["id"],
            path=model_path.relative_to(directory).as_posix(),
            sha256=sha256(model_path),
            metrics=metrics,
            baseline_metrics=reference,
            baseline_id=cfg["active"],
            gate=decision,
            parameters=trial,
            initialization=os.path.basename(result["initialization"]),
            training=result["metrics"],
            outcome=result.get("outcome", "completed"),
            composition=composition,
            observed_rss_bytes=max(peak, psutil.Process().memory_info().rss),
            elapsed_seconds=time.monotonic() - start,
            origin="candidate",
        )
        progress(99)
        with transaction(directory) as db:
            put(db, "models", record)
            audit(db, "candidate.evaluated", f"{key} {decision['decision']} eligible={decision['eligible']}")
        candidates.append(record)
    eligible = [m for m in candidates if m["gate"]["eligible"]]
    if eligible and cfg["auto_promote"]:
        winner = max(eligible, key=lambda m: m["metrics"]["map50_95"])
        with transaction(directory) as db:
            if settings(db)["auto_promote"]:
                activate(directory, db, winner["id"])


def schedule(db):
    """Run only on explicit opt-in. Consume each event once even after failure."""
    cfg = settings(db)
    if not cfg["enabled"] or not (
        cfg["schedule_hours"] or cfg["min_new_symbols"] or cfg["on_new_class"]
    ):
        return
    if db.execute("SELECT 1 FROM jobs WHERE status IN ('running','paused','queued')").fetchone():
        return
    elapsed = time.time() - cfg.get("last_cycle", 0)
    count = cfg["approvals"] - cfg["last_cycle_count"]
    if not (
        (cfg["schedule_hours"] and elapsed >= 3600 * cfg["schedule_hours"])
        or (cfg["min_new_symbols"] and count >= cfg["min_new_symbols"])
        or (cfg["on_new_class"] and cfg.get("new_class"))
    ):
        return
    corpora = [x for x in items(db, "corpora") if x["classes"] == cfg["classes"]]
    if not corpora or not any(s["status"] == "APPROVED" for s in items(db, "symbols")):
        return
    params = Cycle.model_validate(cfg["cycle"]).model_dump()
    enqueue(db, "cycle", dict(**params, corpus_id=corpora[-1]["id"]))
    cfg.update(last_cycle=time.time(), last_cycle_count=cfg["approvals"], new_class=False)
    put(db, "settings", cfg)


def execute(directory, job, check):
    args = json.loads(job["args"])
    if job["kind"] == "extract":
        extract(directory, args, check)
    elif job["kind"] == "generate":
        generate_dataset(directory, args, check)
    elif job["kind"] == "train":
        train(directory, job["id"], args, check)
    elif job["kind"] == "cycle":
        if not args.get("dataset_id"):
            args["dataset_id"] = generate_dataset(directory, args["generate"], lambda n: check(n // 4))
            with transaction(directory) as db:
                db.execute("UPDATE jobs SET args=? WHERE id=?", (json.dumps(args), job["id"]))
        train(
            directory,
            job["id"],
            dict(dataset_id=args["dataset_id"], corpus_id=args["corpus_id"], params=args["train"]),
            check,
        )
    else:
        raise ValueError("Unrecognized learning job")
