"""Trusted, local bootstrap and guarded project-model activation."""

import argparse
import hashlib
import json
import shutil
from pathlib import Path

from .store import artifact, audit, get, now, put, scope, settings, transaction, uid


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def checked_path(directory, record):
    path = artifact(directory, record["path"])
    if not path.is_file() or sha256(path) != record["sha256"]:
        raise ValueError("Project checkpoint missing or changed")
    return path


def bootstrap(directory, source, digest, authorization):
    """Register the already deployed baseline once, from a trusted operator CLI only."""
    if source.suffix != ".pt" or not authorization.strip() or sha256(source) != digest:
        raise ValueError("Trusted local .pt file, checksum and authorization required")
    from training_engine import YOLO

    key = uid()
    dest = directory / "baseline" / (key + ".pt")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with transaction(directory) as db:
        cfg = settings(db)
        if not cfg["enabled"] or cfg["active"]:
            raise ValueError("Enable a project without an existing baseline first")
        shutil.copyfile(source, dest)
        if sha256(dest) != digest:
            raise ValueError("Source changed during registration")
        model = YOLO(str(dest))
        names = [model.names[i] for i in range(len(model.names))]
        if (
            model.task != "detect"
            or (cfg["classes"] and names != cfg["classes"])
            or not names
            or len(set(n.casefold() for n in names)) != len(names)
            or any(not n or n.strip() != n or not n.isprintable() for n in names)
        ):
            raise ValueError("Baseline taxonomy mismatch")
        cfg.update(classes=names, active=key)
        put(db, "settings", cfg)
        put(
            db,
            "models",
            dict(
                id=key,
                created=now(),
                names=names,
                sha256=digest,
                path=dest.relative_to(directory).as_posix(),
                origin="baseline",
                authorization=authorization,
                metrics={},
            ),
        )
        audit(db, "baseline.registered", key)
    return key


def activate(directory, db, model_id=None, *, rollback=False):
    """Make a candidate the project model after re-checking its evaluation gate.

    With a champion of the current taxonomy the candidate must beat it
    (evaluation.compare). A project without one, either new or with an extended
    class list, accepts a candidate that clears the absolute first-model bar
    (evaluation.bootstrap); a replaced champion stays available for rollback.
    """
    from .evaluation import bootstrap, compare
    from .policy import gate

    cfg = settings(db)
    if not cfg["enabled"]:
        raise ValueError("Learning is disabled")
    action = "model.activate"
    if rollback:
        if not cfg["history"]:
            raise ValueError("No prior project model")
        model_id = cfg["history"].pop()
        action = "model.rollback"
    model = get(db, "models", model_id)
    checked_path(directory, model)
    if not rollback:
        if "baseline_id" not in model or model["baseline_id"] != cfg["active"]:
            raise ValueError("Re-evaluate against the current champion")
        if model["names"] != cfg["classes"]:
            raise ValueError("Project taxonomy has changed")
        metrics = model.get("metrics") or {}
        if "corpus_id" not in metrics:
            raise ValueError("Independent evaluation gate did not pass")
        corpus = get(db, "corpora", metrics["corpus_id"])
        manifest = artifact(directory, "corpora/" + corpus["id"] + "/manifest.json")
        if (
            corpus.get("verified") is not True
            or corpus.get("manifest_sha256") != metrics["manifest_sha256"]
            or model.get("corpus_id") != corpus["id"]
            or metrics["model_sha256"] != model["sha256"]
            or metrics["manifest_sha256"] != sha256(manifest)
        ):
            raise ValueError("Independent evaluation gate did not pass")
        options = gate(cfg)
        baseline = get(db, "models", cfg["active"]) if cfg["active"] else None
        if baseline and baseline["names"] == cfg["classes"]:
            checked_path(directory, baseline)
            reference = model["baseline_metrics"]
            if (
                reference["model_sha256"] != baseline["sha256"]
                or not compare(reference, metrics, critical=cfg["critical"], **options.champion())["eligible"]
            ):
                raise ValueError("Independent evaluation gate did not pass")
        else:
            if not bootstrap(metrics, cfg["critical"], **options.first())["eligible"]:
                raise ValueError("First-model evaluation gate did not pass")
            action = "model.bootstrap"
        if cfg["active"]:
            cfg["history"].append(cfg["active"])
    cfg["active"] = model_id
    put(db, "settings", cfg)
    audit(db, action, model_id)
    return model_id


def calibrate_project(directory, source):
    from .vision_matching import calibrate

    with transaction(directory) as db:
        cfg = settings(db)
        data = json.loads(source.read_text(encoding="utf8"))
        if (
            not cfg["enabled"]
            or not data.get("reviewer")
            or data["classes"] != cfg["classes"]
            or data["project"] != cfg["project"]
            or data["tenant"] != cfg["tenant"]
        ):
            raise ValueError("Review, authorization scope or taxonomy mismatch")
        corpus = get(db, "corpora", data["corpus_id"])
        manifest = artifact(directory, "corpora/" + corpus["id"] + "/manifest.json")
        if sha256(manifest) != corpus["manifest_sha256"]:
            raise ValueError("Corpus manifest changed")
        spec = json.loads(manifest.read_text(encoding="utf8"))
        groups = {row["source_project"] for row in spec["samples"] if row["split"] == "val"}
        if (
            spec.get("synthetic") is not False
            or spec["classes"] != cfg["classes"]
            or any(row["source_group"] not in groups for row in data["observations"])
        ):
            raise ValueError("Calibration requires reviewed validation projects")
        thresholds = calibrate(data["observations"])
        if not thresholds or not set(thresholds).issubset(range(len(cfg["classes"]))):
            raise ValueError("Insufficient independent validation support")
        cfg.update(thresholds=thresholds, calibration_sha256=sha256(source))
        put(db, "settings", cfg)
        audit(db, "thresholds.calibrate", cfg["calibration_sha256"])
        return thresholds


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["baseline", "calibrate"])
    parser.add_argument("tenant")
    parser.add_argument("project")
    parser.add_argument("source", type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--authorization", default="")
    args = parser.parse_args()
    folder = scope(args.tenant, args.project)
    if args.action == "baseline":
        print(bootstrap(folder, args.source, args.sha256, args.authorization))
    else:
        print(json.dumps(calibrate_project(folder, args.source)))
