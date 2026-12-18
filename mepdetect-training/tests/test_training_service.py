"""Local regression checks for the operator training service, no live database."""

import asyncio
import hashlib
import io
import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
import zipfile

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pytest
import yaml

from dataset_integrity import check_archive_taxonomy, check_groups, grouped_split, labels, merge, read_groups
from dataset_manager import DatasetManager
from job_queue import JobQueue
from model_registry import ModelRegistry
from training_deployment import _publish_copy, approved_evaluation, registered_global


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    for key in ("DATASETS_DIR", "MODELS_DIR", "TRAINING_DIR", "AUTOLEARN_ROOT", "YOLO_CONFIG_DIR"):
        monkeypatch.setenv(key, str(tmp_path / key.lower()))
    monkeypatch.setenv("TRAINING_API_KEY", "test-key")
    monkeypatch.setenv("AUTOLEARN_WORKERS", "0")
    monkeypatch.setenv("TRAINING_CONCURRENCY", "0")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("TRAINING_TRUSTED_UPLOAD_SHA256", raising=False)
    monkeypatch.delenv("TRAINING_EVALUATIONS_DIR", raising=False)
    return tmp_path


@pytest.fixture
def api(isolated, monkeypatch):
    # Reload only this service to avoid leaking temporary storage across tests.
    monkeypatch.delitem(sys.modules, "train_main", raising=False)
    import train_main

    with TestClient(train_main.app) as client:
        client.headers.update({"x-api-key": "test-key"})
        yield client, train_main
    sys.modules.pop("train_main", None)


def image_bytes(i):
    out = io.BytesIO()
    img = Image.new("RGB", (128, 128), "white")
    ImageDraw.Draw(img).line((0, i + 10, 127, i + 10), "black")
    img.save(out, format="PNG")
    return out.getvalue()


def flat_zip():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        groups = {}
        for index in range(8):
            name = f"{index}.png"
            groups[name] = "project_" + str(index // 2)
            archive.writestr(name, image_bytes(index))
            archive.writestr(f"{index}.txt", "0 0.5 0.5 0.1 0.1\n")
        archive.writestr("classes.txt", "outlet\nswitch")
        archive.writestr("source_groups.json", json.dumps(groups))
    return {"file": ("dataset.zip", stream.getvalue(), "application/zip")}


def test_authorization_and_router(api, monkeypatch):
    client, _ = api
    assert client.get("/api/autolearn/state?project=A", headers={"x-tenant-id": "t1"}).status_code == 200
    assert client.get("/api/models/none/download", headers={"x-api-key": "wrong"}).status_code == 401
    assert client.get("/api/deployment/status").status_code == 503
    monkeypatch.delenv("TRAINING_API_KEY")
    assert client.get("/api/models").status_code == 503
    assert client.get("/health").status_code == 200


def test_zip_ready_labeled_queue_and_control(api):
    client, service = api
    result = client.post("/api/datasets/upload-zip", files=flat_zip(),
                         data={"dataset_name": "A", "classes": "outlet,switch"})
    assert result.status_code == 200, result.text
    dataset_id = result.json()["dataset_id"]
    assert service.datasets[dataset_id]["status"] == "ready"
    for status in ("ready", "labeled"):
        service.datasets[dataset_id]["status"] = status
        created = client.post("/api/train", json={"dataset_id": dataset_id, "epochs": 1})
        assert created.status_code == 200, created.text
        key = created.json()["job_id"]
        assert JobQueue(service.TRAINING_DIR).get(key)["status"] == "queued"
        assert client.post(f"/api/training/{key}/pause").json()["status"] == "paused"
        assert client.delete(f"/api/datasets/{dataset_id}").status_code == 409
        assert client.post(f"/api/training/{key}/resume").json()["status"] == "queued"
        assert client.post(f"/api/training/{key}/stop").json()["status"] == "stopped"
        assert client.post(f"/api/training/{key}/resume").status_code == 409
    Path(service.datasets[dataset_id]["path"], "source_groups.json").unlink()
    assert client.post("/api/train", json={"dataset_id": dataset_id}).status_code == 422


def test_operator_training_smoke(api, isolated, monkeypatch):
    """Run the actual SQLite worker, not just the trainer or a stubbed API."""
    import torch
    from training_engine import TrainingEngine

    client, service = api
    monkeypatch.setenv("GENERIC_WEIGHTS_DIR", str(isolated))
    monkeypatch.setenv("TRAINING_DEVICE", "cpu")
    monkeypatch.setenv("TRAINING_WORKERS", "0")
    monkeypatch.setattr(service, "training_engine", TrainingEngine())
    old_threads = torch.get_num_threads()
    torch.set_num_threads(2)
    try:
        service.training_jobs.start(service.run_training)
        result = client.post("/api/datasets/upload-zip", files=flat_zip(),
                             data={"dataset_name": "smoke", "classes": "outlet,switch"})
        assert result.status_code == 200, result.text
        created = client.post("/api/train", json=dict(dataset_id=result.json()["dataset_id"],
                              epochs=1, model_size="n", batch_size=2, image_size=320,
                              max_seconds=90, learning_rate=.001))
        assert created.status_code == 200, created.text
        key = created.json()["job_id"]
        deadline = time.monotonic() + 110
        while True:
            job = client.get("/api/training/" + key).json()
            if job["status"] in {"completed", "failed"}:
                break
            assert time.monotonic() < deadline, job
            time.sleep(.2)
        assert job["status"] == "completed", job
        assert [m["model_id"] for m in client.get("/api/models").json()["models"]] == [key]
        assert client.post(f"/api/models/{key}/deploy").status_code == 503
        assert not list(service.MODELS_DIR.glob("*.pt"))
        assert not list(service.DATASETS_DIR.rglob("*.cache"))
        assert not list(service.TRAINING_DIR.glob("inputs-*"))
    finally:
        service.training_jobs.close()
        torch.set_num_threads(old_threads)


def test_zip_class_mismatch_and_untrusted_weights(api):
    client, service = api
    result = client.post("/api/datasets/upload-zip", files=flat_zip(),
                         data={"dataset_name": "A", "classes": "switch,outlet"})
    assert result.status_code == 422
    assert not service.datasets
    result = client.post("/api/models/upload", files={"file": ("../untrusted.pt", b"not a model")},
                         data={"name": "test", "classes": "switch,outlet"})
    assert result.status_code == 422
    assert not list(service.TRAINING_DIR.rglob("*.pt"))


def test_taxonomy_in_standard_zip_is_checked_even_without_classes_txt(isolated):
    data = isolated / "data.yaml"
    data.write_text("names: {0: a, 1: b}\n")
    check_archive_taxonomy(isolated, ["a", "b"])
    with pytest.raises(ValueError, match="order"):
        check_archive_taxonomy(isolated, ["b", "a"])
    data.write_text("names: {0: a, 2: b}\n")
    with pytest.raises(ValueError, match="contiguous"):
        check_archive_taxonomy(isolated, ["a", "b"])


def test_persistent_worker_reclaims_only_unfinished_jobs(isolated):
    first = JobQueue(isolated)
    for key in ("interrupted", "paused", "cancelled"):
        first.enqueue({"job_id": key, "status": "queued"})
        first.claim()
    first.control("paused", "pause")
    first.control("cancelled", "stop")
    resumed = threading.Event()
    restarted = JobQueue(isolated)

    def complete(job):
        assert job["resume"]
        restarted.update(job["job_id"], {"training"}, status="completed")
        resumed.set()

    try:
        restarted.start(complete)
        assert resumed.wait(5)
        first.start(complete)
        assert not first.threads
        assert first.get("interrupted")["status"] == "completed"
        assert first.get("paused")["status"] == "paused"
        assert first.get("cancelled")["status"] == "stopped"
    finally:
        restarted.close()
        first.close()


def test_source_split_and_conflicting_boxes(isolated):
    manager = DatasetManager()
    base = asyncio.run(manager.create_dataset("plan", "plan", ["a"]))
    for i in range(8):
        (base / "images/train" / f"{i}.png").write_bytes(image_bytes(i))
        (base / "labels/train" / f"{i}.txt").write_text("0 .5 .5 .2 .2\n")
    with pytest.raises(ValueError, match="source_groups"):
        grouped_split(base, .7, .2)
    groups = {f"{i}.png": str(i // 2) for i in range(8)}
    asyncio.run(manager.set_groups("plan", groups))
    grouped_split(base, .7, .2)
    assert set(check_groups(base, read_groups(base)).values()) == {"train", "val", "test"}
    assert asyncio.run(manager.validate_dataset("plan"))["valid"]
    lab = next((base / "labels/val").glob("*.txt"))
    for row in ("0 0 0 1 1", "1 .5 .5 1 1", "0 nan .5 .5 .1", "0 .5 .5 0 0",
                "0 .5 .5 .2 .2\n0 .5 .5 .2 .2"):
        lab.write_text(row)
        with pytest.raises(ValueError):
            labels(lab, 1)
    lab.unlink()
    assert not asyncio.run(manager.validate_dataset("plan"))["valid"]


def test_merge_reindexes_by_name_and_prevents_leakage(isolated):
    manager = DatasetManager()
    src = asyncio.run(manager.create_dataset("src", "src", ["b", "a"]))
    dst = asyncio.run(manager.create_dataset("dst", "dst", ["a", "b"]))
    (src / "images/train/a.png").write_bytes(image_bytes(0))
    (src / "labels/train/a.txt").write_text("0 .5 .5 .2 .2\n")
    asyncio.run(manager.set_groups("src", {"a.png": "project1"}))
    assert merge(src, dst) == 1
    assert merge(src, dst) == 0
    assert (dst / "labels/train/src_a.txt").read_text().startswith("1 ")
    (src / "classes.txt").write_text("unknown")
    with pytest.raises(ValueError, match="taxonomy"):
        merge(src, dst)
    (src / "classes.txt").write_text("b\na")
    (src / "images/val/b.png").write_bytes(image_bytes(0))
    (src / "labels/val/b.txt").write_text("")
    asyncio.run(manager.set_groups("src", {"a.png": "project1", "b.png": "project2"}))
    with pytest.raises(ValueError, match="Duplicate"):
        merge(src, dst)


def test_candidates_private_ranked_and_immutable(isolated):
    registry = ModelRegistry()
    new = isolated / "new.pt"
    new.write_bytes(b"fixture")
    for name, score, dataset in (("low", .1, "a"), ("high", .2, "a"), ("other", .9, "b")):
        asyncio.run(registry.save_model(name, new, dataset, ["a"], {"mAP50-95": score}, dataset))
    assert not list(registry.models_dir.glob("*.pt"))
    assert registry.checkpoints("a", ["a"])[:2] == [registry.candidates / "high.pt", registry.candidates / "low.pt"]
    with pytest.raises(ValueError, match="immutable"):
        asyncio.run(registry.update_model_info("low", classes=["b"]))
    new.write_bytes(b"different")
    with pytest.raises(ValueError, match="replace"):
        asyncio.run(registry.save_model("low", new, "a", ["a"], {}, "a"))


def test_trusted_activation_requires_matching_hashes_and_verification(isolated, monkeypatch):
    old = isolated / "best.pt"
    old.write_bytes(b"existing")
    new = isolated / "new.pt"
    new.write_bytes(b"candidate")
    data = {"model_id": "candidate", "classes": ["a"], "path": str(new)}
    baseline = ("current", str(old), ["a"])
    with pytest.raises(ValueError):
        approved_evaluation(data, baseline)
    monkeypatch.setenv("TRAINING_EVALUATIONS_DIR", str(isolated))
    # This is a unit-test fixture, never a measurement or promotion report.
    reference = dict(verified=True, split="val", corpus_id="example", confidence=.25, image_size=640,
                     images=20, map50=.8, map50_95=.5, precision=.6, recall=.6, count_wape=.25,
                     model_sha256=hashlib.sha256(old.read_bytes()).hexdigest(), manifest_sha256="a"*64,
                     per_class={"0": dict(name="a", support=20, recall=.6, ap50=.8, ap50_95=.5)})
    candidate = dict(reference, map50_95=.6, model_sha256=hashlib.sha256(new.read_bytes()).hexdigest())
    evidence = dict(champion=reference, challenger=candidate, reviewer="test", authorization_reference="test",
                    authorized_for_global=True)
    (isolated / "candidate.json").write_text(json.dumps(evidence))
    assert approved_evaluation(data, baseline) == candidate
    with pytest.raises(ValueError):
        _publish_copy(new, old, candidate["model_sha256"])
    assert old.read_bytes() == b"existing"
    new.write_bytes(b"tampered")
    with pytest.raises(ValueError):
        approved_evaluation(data, baseline)


def test_registered_global_requires_active_safe_path(isolated):
    class RegistryRows:
        def execute(self, sql, params):
            assert "AND is_active" in sql and params == ("global",)

        def fetchall(self):
            return self.rows

    cursor = RegistryRows()
    cursor.rows = []
    with pytest.raises(LookupError):
        registered_global(cursor, "global", isolated)
    path = isolated / "global.pt"
    path.write_bytes(b"fixture")
    cursor.rows = [("Global", str(path), ["a"], "yolo11")]
    assert registered_global(cursor, "global", isolated)["classes"] == ["a"]
    with pytest.raises(ValueError):
        registered_global(cursor, "global", isolated / "other")


def test_pinned_metrics_and_dependency_boundary(isolated):
    from training_engine import extract_metrics

    direct = {"metrics/mAP50(B)": .4}
    assert extract_metrics(direct) == extract_metrics(SimpleNamespace(results_dict=direct)) == {"mAP50": .4}
    assert extract_metrics(None) == {}
    with pytest.raises(ValueError, match="Nonfinite"):
        extract_metrics({"metrics/recall(B)": float("nan")})
    base = Path(__file__).resolve().parents[1]
    requirements = (base / "requirements.txt").read_text()
    assert "ultralytics==8.3.0" in requirements and "yoloe" not in requirements.lower()
    compose = yaml.safe_load((base / "docker-compose.yml").read_text())
    service = compose["services"]["mepdetect-training"]
    assert "TRAINING_MEMORY" in service["deploy"]["resources"]["limits"]["memory"]
