"""Exercise the global deployment gate on a disposable loopback PostgreSQL only."""

import argparse
import asyncio
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile

from fastapi.testclient import TestClient
import psycopg2

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mepdetect-training"))
sys.path.insert(0, str(ROOT / "scripts"))
from verify_autolearn import postgres


def fixture_report(old, new):
    """Artificial gate inputs only. Neither file contains a real model."""
    reference = dict(verified=True, split="val", corpus_id="test", confidence=.25,
                     image_size=640, images=20, map50=.8, map50_95=.5,
                     precision=.6, recall=.6, count_wape=.25,
                     model_sha256=hashlib.sha256(old.read_bytes()).hexdigest(),
                     manifest_sha256="a"*64,
                     per_class={"0": dict(name="a", support=20, recall=.6, ap50=.8, ap50_95=.5)})
    candidate = dict(reference, map50_95=.6, model_sha256=hashlib.sha256(new.read_bytes()).hexdigest())
    return dict(champion=reference, challenger=candidate, reviewer="test",
                authorization_reference="test", authorized_for_global=True)


def verify(folder, url):
    for name in ("MODELS_DIR", "TRAINING_DIR", "DATASETS_DIR", "AUTOLEARN_ROOT",
                 "YOLO_CONFIG_DIR", "TRAINING_EVALUATIONS_DIR"):
        os.environ[name] = str(folder / name.lower())
    os.environ.update(DATABASE_URL=url, TRAINING_CONCURRENCY="0", AUTOLEARN_WORKERS="0",
                      TRAINING_API_KEY=secrets.token_hex(32), TRAINING_DEVICE="cpu")
    import train_main

    models = train_main.MODELS_DIR
    reports = Path(os.environ["TRAINING_EVALUATIONS_DIR"])
    reports.mkdir()
    baseline = models / "best.pt"
    alternate = models / "alternate.pt"
    candidate = folder / "candidate.pt"
    baseline.write_bytes(b"original fixture")
    alternate.write_bytes(b"registered fixture")
    candidate.write_bytes(b"private fixture")
    migration = ROOT / "mepdetect-user-api/migrations/001_model_registry.sql"
    with closing(psycopg2.connect(url)) as db, db.cursor() as cursor:
        db.autocommit = True
        cursor.execute("CREATE TABLE users(id SERIAL PRIMARY KEY)")
        cursor.execute(migration.read_text(encoding="utf-8"))
        cursor.execute(migration.read_text(encoding="utf-8"))
        for path in (baseline, alternate):
            cursor.execute("""INSERT INTO models (name,display_name,file_path,is_default,supported_classes)
                              VALUES (%s,%s,%s,%s,%s::jsonb)""",
                           (path.stem, path.stem, str(path), path == baseline, json.dumps(["a"])))

        def check_default(name):
            cursor.execute("SELECT name FROM models WHERE is_default AND is_active")
            assert cursor.fetchall() == [(name,)]
            assert baseline.read_bytes() == b"original fixture"

        with TestClient(train_main.app) as client:
            deploy = "/api/models/alternate/deploy"
            assert client.post(deploy).status_code == 401
            client.headers.update({"x-api-key": os.environ["TRAINING_API_KEY"]})
            assert client.post(deploy).status_code == 409
            check_default("best")
            evidence = reports / "alternate.json"
            valid = fixture_report(baseline, alternate)
            rejected = dict(valid, authorized_for_global=False)
            evidence.write_text(json.dumps(rejected))
            assert client.post(deploy).status_code == 409
            rejected = dict(valid, challenger=dict(valid["challenger"], map50_95=.1))
            evidence.write_text(json.dumps(rejected))
            assert client.post(deploy).status_code == 409
            rejected = dict(valid, champion=dict(valid["champion"], model_sha256="b"*64))
            evidence.write_text(json.dumps(rejected))
            assert client.post(deploy).status_code == 409
            check_default("best")
            evidence.write_text(json.dumps(valid))
            cursor.execute("UPDATE models SET is_active=false WHERE name='alternate'")
            assert client.post(deploy).status_code == 404
            cursor.execute("UPDATE models SET is_active=true WHERE name='alternate'")
            assert client.post(deploy).status_code == 200
            check_default("alternate")
            assert client.get("/api/deployment/status").json()["deployed_model"]["model_id"] == "alternate"
            assert client.post(deploy).status_code == 409
            check_default("alternate")

            for key in ("collision", "approved"):
                asyncio.run(train_main.model_registry.save_model(key, candidate, "synthetic", ["a"], {}))
                (reports / (key + ".json")).write_text(json.dumps(fixture_report(alternate, candidate)))
            collision = models / "collision.pt"
            collision.write_bytes(b"pre-existing fixture")
            assert client.post("/api/models/collision/deploy").status_code == 409
            assert collision.read_bytes() == b"pre-existing fixture"
            cursor.execute("SELECT count(*) FROM models WHERE name='collision'")
            assert cursor.fetchone() == (0,)
            check_default("alternate")
            assert client.post("/api/models/approved/set-as-best").status_code == 200
            check_default("approved")
            assert (models / "approved.pt").read_bytes() == candidate.read_bytes()
            cursor.execute("SELECT accuracy_metrics FROM models WHERE name='approved'")
            assert "manifest_sha256" not in cursor.fetchone()[0]
    print("Verified operator authorization, evidence, stale hashes, regression and collision rejection")
    print("Verified global DB lookup, candidate insertion, rollback on copy failure, unchanged best.pt")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with postgres(root, args.pg_bin.resolve()) as db_url:
            verify(root, db_url)
