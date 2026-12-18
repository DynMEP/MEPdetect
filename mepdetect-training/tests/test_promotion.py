"""First-model and champion promotion through the project registry and the learning pipeline.

Every report here is an artificial gate input, never a measurement of a real model.
"""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from autolearn.api import router
from autolearn.corpus import import_corpus, load_corpus
from autolearn.demo import CLASSES, drawing, make_corpus
from autolearn.policy import Parameters, Settings, experiments
from autolearn.registry import activate, sha256
from autolearn.store import get, put, scope, settings, transaction
from autolearn.worker import run_once

BASE = "/api/autolearn/"


def report(digest, manifest, **changes):
    per_class = {
        str(i): dict(name=name, support=15, recall=0.8, ap50=0.8, ap50_95=0.6)
        for i, name in enumerate(changes.pop("names", ["A"]))
    }
    return dict(
        dict(verified=True, split="val", corpus_id="holdout", manifest_sha256=manifest, images=12,
             model_sha256=digest, confidence=0.25, image_size=1024, count_wape=0.1, map50=0.8,
             map50_95=0.6, precision=0.8, recall=0.8, per_class=per_class),
        **changes,
    )


@pytest.fixture
def registry(tmp_path):
    """A project database with a verified corpus and a candidate that has no champion."""
    manifest = tmp_path / "corpora" / "holdout" / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("{}")
    digest = sha256(manifest)
    with transaction(tmp_path) as db:
        put(db, "settings", dict(settings(db), enabled=True, classes=["A", "B"]))
        put(db, "corpora", dict(id="holdout", manifest_sha256=digest, verified=True))

    def candidate(db, name, baseline_id=None, names=("A", "B"), **changes):
        (tmp_path / name).write_text(name)
        model = dict(id=name, path=name, sha256=sha256(tmp_path / name), names=list(names),
                     corpus_id="holdout", baseline_id=baseline_id, baseline_metrics={})
        model["metrics"] = report(model["sha256"], digest, names=list(names), **changes)
        put(db, "models", model)
        return model

    return tmp_path, candidate


def test_first_model_clears_absolute_bar(registry):
    folder, candidate = registry
    with transaction(folder) as db:
        candidate(db, "weak", precision=0.5)
        candidate(db, "first")
        with pytest.raises(ValueError, match="First-model"):
            activate(folder, db, "weak")
        put(db, "settings", dict(settings(db), gate=dict(bootstrap_precision=0.9)))
        with pytest.raises(ValueError, match="First-model"):
            activate(folder, db, "first")
        put(db, "settings", dict(settings(db), gate=None))
        assert activate(folder, db, "first") == "first"
        cfg = settings(db)
        assert cfg["active"] == "first" and cfg["history"] == []
        actions = [r[0] for r in db.execute("SELECT action FROM audit")]
        assert actions[-1] == "model.bootstrap"
        # Every other candidate was measured without a champion and must be re-evaluated.
        with pytest.raises(ValueError, match="Re-evaluate"):
            activate(folder, db, "weak")


def test_first_model_requires_verified_corpus_and_current_taxonomy(registry):
    folder, candidate = registry
    with transaction(folder) as db:
        candidate(db, "first")
        candidate(db, "narrow", names=["A"])
        put(db, "corpora", dict(get(db, "corpora", "holdout"), verified=False))
        with pytest.raises(ValueError, match="evaluation gate"):
            activate(folder, db, "first")
        put(db, "corpora", dict(get(db, "corpora", "holdout"), verified=True))
        with pytest.raises(ValueError, match="taxonomy"):
            activate(folder, db, "narrow")
        # Registered by the operator CLI: no evaluation, so no gate can pass.
        (folder / "baseline.pt").write_text("baseline")
        put(db, "models", dict(id="cli", path="baseline.pt", sha256=sha256(folder / "baseline.pt"),
                               names=["A", "B"], metrics={}, origin="baseline"))
        with pytest.raises(ValueError, match="Re-evaluate"):
            activate(folder, db, "cli")
        assert settings(db)["active"] is None


def test_extended_taxonomy_bootstraps_and_keeps_rollback(registry):
    folder, candidate = registry
    with transaction(folder) as db:
        old = candidate(db, "old", names=["A"])
        put(db, "settings", dict(settings(db), active=old["id"]))
        candidate(db, "extended", baseline_id="old")
        assert activate(folder, db, "extended") == "extended"
        assert settings(db)["history"] == ["old"]
        assert activate(folder, db, rollback=True) == "old"


def test_compatible_champion_still_requires_improvement(registry):
    folder, candidate = registry
    with transaction(folder) as db:
        champion = candidate(db, "champion")
        put(db, "settings", dict(settings(db), active="champion"))
        for name, gain in (("same", 0.0), ("better", 0.02)):
            model = candidate(db, name, baseline_id="champion", map50_95=0.6 + gain)
            put(db, "models", dict(model, baseline_metrics=champion["metrics"]))
        with pytest.raises(ValueError, match="Independent evaluation"):
            activate(folder, db, "same")
        assert activate(folder, db, "better") == "better"
        assert settings(db)["history"] == ["champion"]


def test_gate_settings_are_bounded():
    assert Settings(enabled=True, classes=["A"], gate=dict(tolerance=0.02)).gate.tolerance == 0.02
    for unsafe in (dict(tolerance=0.2), dict(min_gain=0), dict(bootstrap_precision=0.1),
                   dict(bootstrap_support=1), dict(unknown=1)):
        with pytest.raises(ValueError):
            Settings(enabled=True, classes=["A"], gate=unsafe)


def test_trials_respect_learning_rate_and_fixed_architecture():
    p = Parameters(trials=5, epochs=2, learning_rate=0.002, model_size="m").model_dump()
    free, fixed = list(experiments(p)), list(experiments(p, vary_model_size=False))
    assert all(0.00002 <= t["learning_rate"] <= 0.002 for t in free)
    assert len({t["learning_rate"] for t in free}) == 5
    assert {t["model_size"] for t in fixed} == {"m"}
    # Only the size differs: a checkpoint fixes it, and every other draw is unchanged.
    assert [dict(t, model_size="m") for t in free] == fixed


@pytest.fixture
def project(monkeypatch, tmp_path):
    monkeypatch.setenv("TRAINING_API_KEY", "temporary")
    monkeypatch.setenv("AUTOLEARN_ROOT", str(tmp_path / "root"))
    monkeypatch.setenv("AUTOLEARN_WORKERS", "0")
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, headers={"X-API-Key": "temporary", "X-Tenant-ID": "7"}) as client:
        client.params = {"project": "campus"}
        response = client.put(BASE + "settings", json={"enabled": True, "classes": CLASSES})
        assert response.status_code == 200, response.text
        yield client, scope("7", "campus")


def test_pipeline_promotes_first_model_through_the_api(project, tmp_path, monkeypatch):
    """Real extraction, generation, corpus and registry; stand-ins for the trainer and benchmark."""
    import training_engine
    from autolearn import evaluation

    client, folder = project
    upload = client.post(BASE + "drawings", data={"authorized": "true"}, files={"file": ("plan.pdf", drawing())})
    assert upload.status_code == 202, upload.text
    assert run_once(folder)
    symbols = client.get(BASE + "state").json()["symbols"]
    for cid, symbol in enumerate(symbols[:2]):
        review = dict(kind="symbol", ids=[symbol["id"]], status="APPROVED", class_id=cid)
        assert client.post(BASE + "review", json=review).is_success
    assert client.post(BASE + "generate", json={"count": 2, "size": 640}).is_success
    assert run_once(folder)
    manifest = make_corpus(tmp_path / "evaluation", "7", "campus")
    spec = json.loads(manifest.read_text(encoding="utf8"))
    # The procedural corpus stands in for a reviewed real one, which is all the gate accepts.
    manifest.write_text(json.dumps(dict(spec, synthetic=False)), encoding="utf8")
    corpus = import_corpus(folder, manifest, "7", "campus")
    assert corpus["verified"]
    dataset = client.get(BASE + "state").json()["datasets"][0]["id"]

    seen = []
    quality = {}

    class Engine:
        device = "cpu"

        async def train(self, key, view, config, on_progress=None, *, output_dir, checkpoints, **_):
            seen.append((key, [str(c) for c in checkpoints], config.model_size))
            best = output_dir / "train" / "weights" / "best.pt"
            best.parent.mkdir(parents=True)
            best.write_text(key)
            source = str(checkpoints[0]) if checkpoints else "yolo11n.yaml"
            return dict(model_path=best, metrics={"budget_stopped": False}, initialization=source,
                        outcome="completed")

    def benchmark(directory, corpus_id, model_path, *, confidence, image_size, **_):
        _, spec, entry = load_corpus(directory, corpus_id)
        precision, recall, primary = quality[model_path.read_text()]
        per_class = {str(i): dict(name=n, support=12, recall=recall, ap50=primary, ap50_95=primary)
                     for i, n in enumerate(spec["classes"])}
        return dict(verified=entry["verified"], split="val", corpus_id=corpus_id, images=2,
                    manifest_sha256=entry["manifest_sha256"], model_sha256=sha256(model_path), confidence=confidence,
                    image_size=image_size, map50=primary, map50_95=primary, precision=precision, recall=recall,
                    count_wape=0.1, unknown_rejection_rate=None, per_class=per_class)

    monkeypatch.setattr(training_engine, "TrainingEngine", Engine)
    monkeypatch.setattr(evaluation, "benchmark", benchmark)

    def train(**quality_by_trial):
        response = client.post(BASE + "train", json=dict(dataset_id=dataset, epochs=1, image_size=160,
                                                          trials=len(quality_by_trial), model_size="s"))
        assert response.status_code == 202, response.text
        job = response.json()["job_id"]
        quality.update({f"{job}-{i}": q for i, q in enumerate(quality_by_trial.values())})
        assert run_once(folder)
        state = client.get(BASE + "state").json()
        assert state["jobs"][0]["status"] == "completed", state["jobs"][0]
        return [m for m in state["models"] if m["id"].startswith(job)]

    weak, good = train(weak=(0.4, 0.9, 0.5), good=(0.8, 0.7, 0.6))
    assert weak["gate"]["decision"] == good["gate"]["decision"] == "bootstrap"
    assert not weak["gate"]["eligible"] and good["gate"]["eligible"]
    assert weak["gate"]["reasons"] == ["Precision below the first-model floor"]
    assert weak["baseline_id"] is None and weak["baseline_metrics"] == {}
    assert client.post(BASE + "models/" + weak["id"] + "/activate").status_code == 422
    assert client.post(BASE + "models/" + good["id"] + "/activate").json() == {"active": good["id"]}
    state = client.get(BASE + "state").json()
    assert state["active"] == good["id"] and not state["can_rollback"]
    assert state["audit"][0]["action"] == "model.bootstrap"

    # With a champion the candidate is compared to it and initialized from it.
    better, = train(better=(0.8, 0.7, 0.65))
    assert better["gate"] == dict(eligible=True, decision="champion", reasons=[])
    assert better["baseline_id"] == good["id"] and better["baseline_metrics"]["map50_95"] == 0.6
    with transaction(folder) as db:
        champion = folder / get(db, "models", good["id"])["path"]
    assert seen[-1] == (better["id"], [str(champion)], "s") and better["initialization"] == "best.pt"
    assert client.post(BASE + "models/" + better["id"] + "/activate").json() == {"active": better["id"]}
    assert client.get(BASE + "state").json()["can_rollback"]
