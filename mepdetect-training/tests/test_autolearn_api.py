"""Cross-module acceptance tests on unprivileged synthetic projects."""

import hashlib
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from autolearn.api import router
from autolearn.corpus import import_corpus
from autolearn.demo import CLASSES, drawing, make_corpus
from autolearn.policy import Parameters, experiments
from autolearn.registry import sha256
from autolearn.store import artifact, enqueue, get, items, put, scope, settings, transaction
from autolearn.worker import claim, run_once

BASE = "/api/autolearn/"


@pytest.fixture
def project(monkeypatch, tmp_path):
    monkeypatch.setenv("TRAINING_API_KEY", "temporary")
    monkeypatch.setenv("AUTOLEARN_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTOLEARN_WORKERS", "0")
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, headers={"X-API-Key": "temporary", "X-Tenant-ID": "7"}) as client:
        client.params = {"project": "campus"}
        response = client.put(BASE + "settings", json={"enabled": True, "classes": CLASSES})
        assert response.status_code == 200, response.text
        yield client, scope("7", "campus")


def upload(client):
    res = client.post(
        BASE + "drawings", data={"authorized": "true"}, files={"file": ("plan.pdf", drawing())}
    )
    assert res.status_code == 202, res.text
    return res.json()


def test_project_and_file_boundaries(project):
    client, folder = project
    assert client.get(BASE + "state", headers={"X-API-Key": "wrong"}).status_code == 401
    for key in ("../other", ".", "bad/project", "campus."):
        assert client.get(BASE + "state", params={"project": key}).status_code == 422
    with pytest.raises(ValueError):
        artifact(folder, "../sibling.png")
    assert client.post(BASE + "drawings", files={"file": ("x.pdf", drawing())}).status_code == 403
    assert (
        client.post(
            BASE + "drawings", data={"authorized": "true"}, files={"file": ("x.dwg", b"unsupported")}
        ).status_code
        == 415
    )
    row = upload(client)
    assert (
        client.post(
            BASE + "drawings", data={"authorized": "true"}, files={"file": ("copy.pdf", drawing())}
        ).status_code
        == 422
    )
    assert run_once(folder)
    state = client.get(BASE + "state").json()
    assert len(state["symbols"]) == 2 and len(state["candidates"]) == 4
    assert state["drawings"][0]["id"] == row["id"]
    key = state["symbols"][0]["id"]
    assert client.get(BASE + "images/" + key).content.startswith(b"\x89PNG")
    assert client.get(BASE + "images/" + key, headers={"X-Tenant-ID": "8"}).status_code == 404
    assert client.get(BASE + "images/" + key, params={"project": "Campus"}).status_code == 404
    assert "raster_path" not in json.dumps(state)
    assert "path" not in state["drawings"][0]
    assert not state["auto_promote"]
    plan = BASE + "drawings/" + row["id"] + "/takeoff"
    assert not client.get(plan).json()["pages"][1]["counts"]
    item = state["candidates"][0]
    response = client.post(
        BASE + "review",
        json=dict(
            kind="candidate",
            ids=[item["id"]],
            status="APPROVED",
            class_id=item["class_id"],
            save_variant=True,
        ),
    )
    assert response.is_success, response.text
    assert client.get(plan).json()["pages"][1]["counts"] == {CLASSES[item["class_id"]]: 1}
    assert client.get(plan, headers={"X-Tenant-ID": "8"}).status_code == 404
    variant = client.get(BASE + "state").json()["symbols"][-1]
    assert variant["provenance"] == "candidate"
    assert variant["status"] == "APPROVED"
    assert client.post(BASE + "generate", json={"count": 2, "size": 640}).is_success
    assert run_once(folder)
    state = client.get(BASE + "state").json()
    assert state["datasets"][0]["count"] == 2
    assert (
        client.post(BASE + "train", json={"dataset_id": state["datasets"][0]["id"]}).status_code == 422
    )


def test_settings_and_schedule(project, tmp_path):
    client, folder = project
    for bad in (CLASSES[::-1], CLASSES[:1], CLASSES + [""], CLASSES + ["PANELBOARD"]):
        res = client.put(BASE + "settings", json=dict(enabled=True, classes=bad))
        assert res.status_code == 422
    upload(client)
    run_once(folder)
    state = client.get(BASE + "state").json()
    key = state["symbols"][0]["id"]
    config = dict(
        enabled=True,
        classes=CLASSES,
        min_new_symbols=1,
        on_new_class=True,
        cycle=dict(generate=dict(count=2), train=dict(epochs=1, image_size=160)),
    )
    assert client.put(BASE + "settings", json=config).status_code == 200
    assert client.post(BASE + "generate", json={}).status_code == 422
    review = dict(kind="symbol", ids=[key, "missing"], status="APPROVED", class_id=0)
    assert client.post(BASE + "review", json=review).status_code == 404
    with transaction(folder) as db:
        assert get(db, "symbols", key)["status"] == "REVIEW_REQUIRED"
    review["ids"] = [key]
    assert client.post(BASE + "review", json=review).status_code == 200
    assert claim(folder) is None
    manifest = make_corpus(tmp_path / "evaluation", "7", "campus")
    import_corpus(folder, manifest, "7", "campus")
    job = claim(folder)
    assert job["kind"] == "cycle"
    assert json.loads(job["args"])["generate"]["count"] == 2
    with transaction(folder) as db:
        assert len(items(db, "versions")) == 1
        assert not settings(db)["new_class"]
        db.execute("UPDATE jobs SET status='completed'")
    assert claim(folder) is None


def test_interrupted_job_and_disable(project):
    client, folder = project
    key = upload(client)["job_id"]
    action = BASE + "jobs/" + key + "/"
    assert client.post(action + "pause").is_success
    assert claim(folder) is None
    assert client.post(action + "resume").is_success
    assert claim(folder)["id"] == key
    assert claim(folder)["id"] == key
    assert client.post(action + "cancel").is_success
    assert claim(folder) is None
    assert client.get(BASE + "state").json()["jobs"][0]["status"] == "cancelled"
    assert client.post(action + "resume").status_code == 422
    assert client.put(BASE + "settings", json=dict(enabled=False, classes=CLASSES)).is_success
    with transaction(folder) as db, pytest.raises(ValueError):
        enqueue(db, "train", {})


def test_changed_source_not_processed(project):
    client, folder = project
    key = upload(client)["id"]
    with transaction(folder) as db:
        artifact(folder, get(db, "drawings", key)["path"]).write_bytes(b"different")
    assert run_once(folder)
    state = client.get(BASE + "state").json()
    assert state["jobs"][0]["status"] == "failed"
    assert not state["symbols"]


def test_protected_drawing(project):
    client, folder = project
    with transaction(folder) as db:
        put(
            db,
            "split_assignment",
            dict(id="source:" + hashlib.sha256(drawing()).hexdigest(), split="test"),
        )
    response = client.post(
        BASE + "drawings", data={"authorized": "true"}, files={"file": ("x.pdf", drawing())}
    )
    assert response.status_code == 422
    assert not list((folder / "drawings").iterdir())


def test_guard_activation_and_rollback(project):
    client, folder = project
    # Registry control fixture, not an inference checkpoint or measured result.
    with transaction(folder) as db:
        cfg = settings(db)
        for key in ("before", "after"):
            path = folder / key
            path.write_bytes(key.encode())
            put(db, "models", dict(id=key, sha256=sha256(path), path=key, names=CLASSES))
        put(db, "settings", dict(cfg, active="after", history=["before"]))
    assert client.post(BASE + "models/before/activate").status_code == 422
    assert client.post(BASE + "rollback").json()["active"] == "before"
    assert client.post(BASE + "rollback").status_code == 422
    with transaction(folder) as db:
        cfg = settings(db)
        put(db, "settings", dict(cfg, history=["after"]))
        (folder / "after").write_bytes(b"changed")
    assert client.post(BASE + "rollback").status_code == 422
    with transaction(folder) as db:
        assert settings(db)["active"] == "before"


def test_bounded_experiments(monkeypatch):
    p = Parameters(trials=4, epochs=3, image_size=640, batch_size=4).model_dump()
    choices = list(experiments(p))
    assert choices == list(experiments(p))
    assert len(choices) == 4 and choices[0] == p
    assert all(t["batch_size"] <= 4 and t["image_size"] <= 640 and t["epochs"] <= 3 for t in choices)
    monkeypatch.setenv("AUTOLEARN_MAX_SECONDS", "300")
    with pytest.raises(ValueError):
        list(experiments(p))


def test_corrected_and_rejected_proposals_survive_extraction(project):
    client, folder = project
    row = upload(client)
    assert run_once(folder)
    state = client.get(BASE + "state").json()
    first, second = state["candidates"][:2]
    before = client.get(BASE + "images/" + first["id"]).content
    x0, y0, x1, y1 = first["bbox"]
    moved = [x0 - 2, y0 - 2, x1 + 6, y1 + 6]
    other = next(s for s in state["symbols"] if s["id"] != first["symbol_id"])
    fixed = client.post(BASE + "candidates/" + first["id"] + "/correct",
                        json=dict(bbox=moved, symbol_id=other["id"]))
    assert fixed.is_success, fixed.text
    assert fixed.json()["bbox"] == moved and fixed.json()["class_id"] == other["class_id"]
    assert client.get(BASE + "images/" + first["id"]).content != before  # cut again
    assert client.post(BASE + "candidates/" + first["id"] + "/correct", json={}).status_code == 422
    assert client.post(BASE + "candidates/" + first["id"] + "/correct",
                       json=dict(bbox=[0, 0, 1e6, 1e6])).status_code == 422
    rejected = client.post(BASE + "review", json=dict(kind="candidate", ids=[second["id"]], status="REJECTED"))
    assert rejected.is_success, rejected.text
    count = len(state["candidates"])

    assert client.post(BASE + "drawings/" + row["id"] + "/extract", json={"regions": []}).is_success
    assert run_once(folder)
    again = client.get(BASE + "state").json()
    kept = {c["id"]: c for c in again["candidates"]}
    assert kept[first["id"]]["bbox"] == moved and kept[first["id"]]["corrected"]
    assert kept[first["id"]]["description"] == other["description"]
    assert kept[first["id"]]["symbol_id"] in {s["id"] for s in again["symbols"]}
    assert kept[second["id"]]["status"] == "REJECTED"
    assert len(again["candidates"]) == count  # nothing proposed again at those places
