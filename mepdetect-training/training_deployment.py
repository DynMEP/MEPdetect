"""Controlled activation for operator-managed global detectors only."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

import psycopg2

from autolearn.registry import sha256


def _database():
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("PostgreSQL model registry is not configured")
    return psycopg2.connect(url, connect_timeout=5)


def _default(cursor):
    cursor.execute("SELECT name,file_path,supported_classes FROM models WHERE is_default AND is_active")
    rows = cursor.fetchall()
    if len(rows) > 1:
        raise ValueError("Multiple active defaults in model registry")
    return rows[0] if rows else None


def current_default():
    with closing(_database()) as db, db.cursor() as cursor:
        row = _default(cursor)
    if row is None:
        return {"deployed": False, "message": "No PostgreSQL default selected"}
    name, path, classes = row
    return {"deployed": Path(path).is_file(), "deployment_path": path,
            "deployed_model": {"model_id": name, "classes": classes}}


# Recorded in the response and in model_deployments for each default change.
GATE_CHAMPION = "beat champion"
GATE_BOOTSTRAP = "bootstrap, no champion"


def _evidence_file(model):
    root = os.getenv("TRAINING_EVALUATIONS_DIR")
    if not root or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,99}", model["model_id"]):
        return None
    return Path(root) / (model["model_id"] + ".json")


def _authorized(evidence):
    data = json.loads(evidence.read_text(encoding="utf-8"))
    if not (data.get("authorized_for_global") is True and data.get("reviewer")
            and data.get("authorization_reference")):
        raise ValueError("Global training and deployment authorization required")
    return data


def _class_names(metrics):
    return [metrics["per_class"][str(i)]["name"] for i in range(len(metrics["per_class"]))]


def approved_evaluation(model, baseline):
    """Read operator-owned evidence. The public API takes only a registry ID."""
    from autolearn.evaluation import compare
    evidence = _evidence_file(model)
    if evidence is None:
        raise ValueError("Trusted global validation report required")
    if not evidence.is_file() or not baseline:
        raise ValueError("Missing validation evidence or active reference model")
    data = _authorized(evidence)
    old, new = data["champion"], data["challenger"]
    decision = compare(old, new)
    if not decision["eligible"]:
        raise ValueError(", ".join(decision["reasons"]))
    names = _class_names(new)
    if names != model["classes"] or names != baseline[2]:
        raise ValueError("Canonical class order mismatch")
    if old["model_sha256"] != sha256(baseline[1]) or new["model_sha256"] != sha256(model["path"]):
        raise ValueError("Evaluation is stale or checkpoint changed")
    return new


def bootstrap_evaluation(model):
    """First global default: no champion exists, so there is nothing to beat.

    A report, when the operator wrote one, must still be authorized and match
    this checkpoint. Without one the activation carries no accuracy metrics.
    """
    digest = sha256(model["path"])
    evidence = _evidence_file(model)
    if evidence is None or not evidence.is_file():
        return {"model_sha256": digest}
    new = _authorized(evidence)["challenger"]
    if new.get("verified") is not True or new.get("split") != "val":
        raise ValueError("Independent verified real validation required")
    if _class_names(new) != model["classes"]:
        raise ValueError("Canonical class order mismatch")
    if new["model_sha256"] != digest:
        raise ValueError("Evaluation is stale or checkpoint changed")
    return new


def _publish_copy(source, destination, digest):
    """Atomic create with no replacement, even in the presence of a race."""
    if destination.exists():
        if sha256(destination) != digest or destination.is_symlink():
            raise ValueError("Destination already exists with different weights")
        return
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        staged = Path(staging) / "validated"
        shutil.copyfile(source, staged)
        if sha256(staged) != digest:
            raise ValueError("Checkpoint changed during activation")
        os.link(staged, destination)


def registered_global(cursor, name, models_dir):
    """Resolve an existing active global registry row without trusting a client path."""
    cursor.execute("""SELECT display_name,file_path,supported_classes,model_type
                      FROM models WHERE name=%s AND is_active""", (name,))
    rows = cursor.fetchall()
    if len(rows) != 1:
        raise LookupError("Global model missing or ambiguous")
    display, file_path, classes, model_type = rows[0]
    path = Path(file_path)
    if (path.resolve().parent != models_dir.resolve() or path.name != name + ".pt"
            or not path.is_file() or path.is_symlink()):
        raise ValueError("Expected a local, registered global checkpoint")
    return dict(model_id=name, name=display, path=file_path, classes=classes, model_type=model_type)


def _check_registry_name(cursor, name, destination, digest):
    """Allow the same checkpoint under its own name, active or not. Refuse anything else."""
    cursor.execute("SELECT file_path,is_active,file_sha256 FROM models WHERE name=%s", (name,))
    rows = cursor.fetchall()
    if not rows:
        return False
    if len(rows) != 1 or rows[0][0] != str(destination):
        raise ValueError("Registry name collision")
    _, active, recorded = rows[0]
    if recorded and recorded != digest:
        raise ValueError("Registry name collision")
    if not active:
        # Reactivation: the weights must be provably the same file.
        on_disk = sha256(destination) if destination.is_file() and not destination.is_symlink() else None
        if digest not in (recorded, on_disk):
            raise ValueError("Registry name collision")
    return True


def record_deployment(cursor, name, action, gate, previous, digest, reason=None, actor=None):
    """Audit row for every change of the global default, in the caller's transaction."""
    cursor.execute("""INSERT INTO model_deployments (model_name,action,gate,previous_model,
                      file_sha256,reason,actor) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                   (name, action, gate, previous, digest, reason, actor))


def deploy_global(model_id, model, models_dir):
    """Serialize default changes with existing PostgreSQL administrative updates.

    With an active default, the candidate must beat it on trusted evidence.
    With none (a new installation), the first default is bootstrapped without
    a champion comparison and the response and audit row say so.
    """
    name = model_id
    if name.casefold() == "best" or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,99}", name):
        raise ValueError("Reserved legacy checkpoint")
    with closing(_database()) as db, db, db.cursor() as cursor:
        cursor.execute("LOCK TABLE models IN SHARE ROW EXCLUSIVE MODE")
        if model is None:
            model = registered_global(cursor, name, models_dir)
        if model["model_id"] != name:
            raise ValueError("Registry ID does not match deployment request")
        baseline = _default(cursor)
        if baseline is None:
            gate, action = GATE_BOOTSTRAP, "bootstrap"
            metrics = bootstrap_evaluation(model)
        else:
            gate, action = GATE_CHAMPION, "promote"
            metrics = approved_evaluation(model, baseline)
        digest = metrics["model_sha256"]
        # The detection model picker can expose accuracy_metrics. Keep project
        # IDs, hashes, support counts and review effort in the private report.
        summary = None
        if "map50" in metrics:
            summary = {"mAP50": metrics["map50"], "mAP50-95": metrics["map50_95"],
                       "precision": metrics["precision"], "recall": metrics["recall"],
                       "count_wape": metrics["count_wape"]}
        destination = models_dir / (name + ".pt")
        exists = _check_registry_name(cursor, name, destination, digest)
        cursor.execute("UPDATE models SET is_default=false, updated_at=now() WHERE is_default")
        # The global default is what every tenant runs, so it is always public.
        if exists:
            cursor.execute("""UPDATE models SET is_default=true,is_active=true,is_public=true,
                              accuracy_metrics=COALESCE(%s::jsonb,accuracy_metrics),
                              supported_classes=%s::jsonb,file_sha256=%s,
                              updated_at=now() WHERE name=%s""",
                           (json.dumps(summary) if summary else None,
                            json.dumps(model["classes"]), digest, name))
        else:
            cursor.execute("""INSERT INTO models (name,display_name,file_path,file_size,model_type,
                              is_default,is_active,is_public,accuracy_metrics,supported_classes,
                              file_sha256)
                              VALUES (%s,%s,%s,%s,%s,true,true,true,%s::jsonb,%s::jsonb,%s)""",
                           (name, model["name"], str(destination), Path(model["path"]).stat().st_size,
                            model.get("model_type", "yolo11"),
                            json.dumps(summary) if summary else None,
                            json.dumps(model["classes"]), digest))
        previous = baseline[0] if baseline else None
        record_deployment(cursor, name, action, gate, previous, digest, actor="training-api")
        # Run SQL checks first. A failed copy rolls back both default updates.
        _publish_copy(model["path"], destination, digest)
    return {"message": "PostgreSQL default activated", "model_id": name,
            "model_name": model["name"], "previous_model_id": previous, "gate": gate,
            "deployment_path": str(destination), "metrics": summary}
