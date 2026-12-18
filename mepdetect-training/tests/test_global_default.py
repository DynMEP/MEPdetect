"""Global default changes: public flag, bootstrap, reactivation and audit, on SQLite.

deploy_global talks to PostgreSQL through psycopg2. These tests replace the
connection with a thin SQLite adapter that runs the same SQL text, so the
gate decisions and the rows written are checked without a live database.
tests/check_global_gate.py still covers the real PostgreSQL path.
"""

import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

import training_deployment
from training_deployment import GATE_BOOTSTRAP, GATE_CHAMPION, deploy_global


SCHEMA = """
CREATE TABLE models (
    id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, display_name TEXT NOT NULL,
    file_path TEXT NOT NULL, file_size INTEGER, model_type TEXT DEFAULT 'yolo11',
    is_default BOOLEAN NOT NULL DEFAULT FALSE, is_active BOOLEAN NOT NULL DEFAULT TRUE,
    is_public BOOLEAN NOT NULL DEFAULT FALSE, accuracy_metrics TEXT, supported_classes TEXT,
    file_sha256 TEXT, updated_at TEXT
);
CREATE TABLE model_deployments (
    id INTEGER PRIMARY KEY, model_name TEXT NOT NULL, action TEXT NOT NULL, gate TEXT NOT NULL,
    previous_model TEXT, file_sha256 TEXT, reason TEXT, actor TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


class Cursor:
    def __init__(self, db):
        self.cursor = db.cursor()
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cursor.close()

    def execute(self, sql, params=()):
        self.statements.append(" ".join(sql.split()))
        if sql.lstrip().startswith("LOCK TABLE"):
            return
        sql = sql.replace("%s", "?").replace("::jsonb", "").replace("now()", "CURRENT_TIMESTAMP")
        self.cursor.execute(sql, params)

    def fetchall(self):
        # psycopg2 returns jsonb columns already decoded.
        return [tuple(json.loads(v) if isinstance(v, str) and v[:1] in "[{" else v for v in row)
                for row in self.cursor.fetchall()]


class Connection:
    """psycopg2-like: the with block commits or rolls back, close keeps the data."""

    def __init__(self, db):
        self.db = db
        self.cursors = []

    def __enter__(self):
        return self

    def __exit__(self, kind, *exc):
        (self.db.rollback if kind else self.db.commit)()

    def cursor(self):
        self.cursors.append(Cursor(self.db))
        return self.cursors[-1]

    def close(self):
        pass


@pytest.fixture
def registry(tmp_path, monkeypatch):
    db = sqlite3.connect(":memory:", isolation_level="DEFERRED")
    db.executescript(SCHEMA)
    connection = Connection(db)
    monkeypatch.setattr(training_deployment, "_database", lambda: connection)
    monkeypatch.delenv("TRAINING_EVALUATIONS_DIR", raising=False)
    models = tmp_path / "models"
    models.mkdir()
    yield db, connection, models
    db.close()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def insert(db, name, path, default=False, active=True, public=False, recorded=None):
    db.execute("""INSERT INTO models (name,display_name,file_path,is_default,is_active,is_public,
                  supported_classes,file_sha256) VALUES (?,?,?,?,?,?,?,?)""",
               (name, name, str(path), default, active, public, json.dumps(["a"]), recorded))
    db.commit()


def row(db, name):
    db.row_factory = sqlite3.Row
    try:
        return db.execute("SELECT * FROM models WHERE name=?", (name,)).fetchone()
    finally:
        db.row_factory = None


def audit(db):
    return db.execute("SELECT model_name,action,gate,previous_model,file_sha256,actor "
                      "FROM model_deployments ORDER BY id").fetchall()


def report(folder, name, old, new, **changes):
    """Artificial gate input only, never a measurement or promotion report."""
    reference = dict(verified=True, split="val", corpus_id="example", confidence=.25, image_size=640,
                     images=20, map50=.8, map50_95=.5, precision=.6, recall=.6, count_wape=.25,
                     model_sha256=digest(old) if old else "0" * 64, manifest_sha256="a" * 64,
                     per_class={"0": dict(name="a", support=20, recall=.6, ap50=.8, ap50_95=.5)})
    candidate = dict(reference, map50_95=.6, model_sha256=digest(new))
    candidate.update(changes)
    folder.mkdir(exist_ok=True)
    (folder / (name + ".json")).write_text(json.dumps(dict(
        champion=reference if old else None, challenger=candidate, reviewer="test",
        authorization_reference="test", authorized_for_global=True)))


def test_bootstrap_first_default_without_report(registry):
    db, connection, models = registry
    path = models / "first.pt"
    path.write_bytes(b"first fixture")
    insert(db, "first", path)
    result = deploy_global("first", None, models)
    assert result["gate"] == GATE_BOOTSTRAP and result["previous_model_id"] is None
    assert result["metrics"] is None
    saved = row(db, "first")
    assert saved["is_default"] and saved["is_active"] and saved["is_public"]
    assert saved["file_sha256"] == digest(path)
    assert audit(db) == [("first", "bootstrap", GATE_BOOTSTRAP, None, digest(path), "training-api")]
    assert connection.cursors[-1].statements[0].startswith("LOCK TABLE models")


def test_bootstrap_rejects_stale_report(registry, tmp_path, monkeypatch):
    db, _, models = registry
    path = models / "first.pt"
    path.write_bytes(b"first fixture")
    insert(db, "first", path)
    reports = tmp_path / "reports"
    monkeypatch.setenv("TRAINING_EVALUATIONS_DIR", str(reports))
    report(reports, "first", None, path, model_sha256="b" * 64)
    with pytest.raises(ValueError, match="stale"):
        deploy_global("first", None, models)
    assert not row(db, "first")["is_default"] and audit(db) == []
    report(reports, "first", None, path)
    result = deploy_global("first", None, models)
    assert result["gate"] == GATE_BOOTSTRAP and result["metrics"]["mAP50-95"] == .6


def test_existing_default_still_needs_to_be_beaten(registry):
    db, _, models = registry
    current = models / "current.pt"
    current.write_bytes(b"champion fixture")
    insert(db, "current", current, default=True, public=True)
    other = models / "other.pt"
    other.write_bytes(b"challenger fixture")
    insert(db, "other", other)
    with pytest.raises(ValueError):
        deploy_global("other", None, models)
    assert row(db, "current")["is_default"] and not row(db, "other")["is_default"]
    assert audit(db) == []


def test_promotion_inserts_public_default(registry, tmp_path, monkeypatch):
    db, _, models = registry
    current = models / "current.pt"
    current.write_bytes(b"champion fixture")
    insert(db, "current", current, default=True, public=True)
    candidate = tmp_path / "candidate.pt"
    candidate.write_bytes(b"challenger fixture")
    reports = tmp_path / "reports"
    monkeypatch.setenv("TRAINING_EVALUATIONS_DIR", str(reports))
    report(reports, "next", current, candidate)
    model = dict(model_id="next", name="Next", path=str(candidate), classes=["a"])
    result = deploy_global("next", model, models)
    assert result["gate"] == GATE_CHAMPION and result["previous_model_id"] == "current"
    saved = row(db, "next")
    assert saved["is_default"] and saved["is_public"] and saved["file_sha256"] == digest(candidate)
    assert not row(db, "current")["is_default"]
    assert (models / "next.pt").read_bytes() == candidate.read_bytes()
    assert audit(db)[-1][:4] == ("next", "promote", GATE_CHAMPION, "current")


@pytest.mark.parametrize("recorded", [False, True])
def test_reactivates_inactive_row_with_same_weights(registry, tmp_path, monkeypatch, recorded):
    db, _, models = registry
    current = models / "current.pt"
    current.write_bytes(b"champion fixture")
    insert(db, "current", current, default=True, public=True)
    candidate = tmp_path / "candidate.pt"
    candidate.write_bytes(b"challenger fixture")
    destination = models / "next.pt"
    destination.write_bytes(candidate.read_bytes())
    insert(db, "next", destination, active=False, recorded=digest(candidate) if recorded else None)
    reports = tmp_path / "reports"
    monkeypatch.setenv("TRAINING_EVALUATIONS_DIR", str(reports))
    report(reports, "next", current, candidate)
    model = dict(model_id="next", name="Next", path=str(candidate), classes=["a"])
    deploy_global("next", model, models)
    saved = row(db, "next")
    assert saved["is_default"] and saved["is_active"] and saved["is_public"]
    assert db.execute("SELECT COUNT(*) FROM models WHERE name='next'").fetchone() == (1,)


@pytest.mark.parametrize("case", ["other bytes on disk", "other recorded hash", "other path"])
def test_inactive_row_with_other_weights_is_a_collision(registry, tmp_path, monkeypatch, case):
    db, _, models = registry
    current = models / "current.pt"
    current.write_bytes(b"champion fixture")
    insert(db, "current", current, default=True, public=True)
    candidate = tmp_path / "candidate.pt"
    candidate.write_bytes(b"challenger fixture")
    destination = models / "next.pt"
    if case == "other bytes on disk":
        destination.write_bytes(b"older weights")
        insert(db, "next", destination, active=False)
    elif case == "other recorded hash":
        insert(db, "next", destination, active=False, recorded="c" * 64)
    else:
        insert(db, "next", models / "elsewhere" / "next.pt", active=False)
    reports = tmp_path / "reports"
    monkeypatch.setenv("TRAINING_EVALUATIONS_DIR", str(reports))
    report(reports, "next", current, candidate)
    model = dict(model_id="next", name="Next", path=str(candidate), classes=["a"])
    with pytest.raises(ValueError, match="collision"):
        deploy_global("next", model, models)
    assert row(db, "current")["is_default"] and not row(db, "next")["is_active"]
    assert audit(db) == []
    if case == "other bytes on disk":
        assert destination.read_bytes() == b"older weights"


def test_failed_copy_rolls_back_registry_and_audit(registry, tmp_path, monkeypatch):
    db, _, models = registry
    candidate = tmp_path / "candidate.pt"
    candidate.write_bytes(b"challenger fixture")
    (models / "next.pt").write_bytes(b"unregistered weights")
    model = dict(model_id="next", name="Next", path=str(candidate), classes=["a"])
    with pytest.raises(ValueError, match="Destination"):
        deploy_global("next", model, models)
    assert db.execute("SELECT COUNT(*) FROM models").fetchone() == (0,)
    assert audit(db) == []
