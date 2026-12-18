"""Global default: always public, explicit audited rollback, bootstrap pass-through.

Runs on disposable SQLite and synthetic bytes, like test_model_paths.py.
"""

import asyncio
import hashlib
import secrets
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "001_model_registry.sql"
ADMIN = SimpleNamespace(id=1, email="admin@example.test")
REASON = "Promoted model misses panel tags"


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    # The detector has unrelated modules with the same short import names.
    modules = ("auth", "db_models", "user_api", "autolearn_gateway")
    for name in modules:
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setenv("DATABASE_URL", "sqlite+pysqlite:///:memory:")
    monkeypatch.setenv("MODELS_DIR", str(tmp_path / "models"))
    monkeypatch.setenv("JWT_SECRET_KEY", secrets.token_hex(32))
    import user_api

    engine = create_engine("sqlite+pysqlite:///:memory:")
    with Session(engine) as db:
        db.execute(text("""
            CREATE TABLE models (
                id INTEGER PRIMARY KEY, name TEXT UNIQUE, display_name TEXT,
                description TEXT, file_path TEXT, file_size INTEGER, version TEXT,
                model_type TEXT, is_public INTEGER DEFAULT 0, uploaded_by INTEGER,
                supported_classes TEXT, training_data_info TEXT, file_sha256 TEXT,
                is_default INTEGER DEFAULT 0, is_active INTEGER DEFAULT 1, updated_at TEXT
            )
        """))
        db.execute(text("""
            CREATE TABLE model_deployments (
                id INTEGER PRIMARY KEY, model_name TEXT NOT NULL, action TEXT NOT NULL,
                gate TEXT NOT NULL, previous_model TEXT, file_sha256 TEXT, reason TEXT,
                actor TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """))
        db.commit()
        user_api.MODELS_DIR.mkdir(parents=True, exist_ok=True)
        yield user_api, db, user_api.MODELS_DIR
    engine.dispose()
    user_api.engine.dispose()
    for name in modules:
        sys.modules.pop(name, None)


def insert(db, name, path, default=False, active=True, public=False, recorded=None, deployed=True):
    db.execute(text("""
        INSERT INTO models(name, display_name, file_path, is_default, is_active, is_public, file_sha256)
        VALUES (:name, :name, :file, :flag, :active, :public, :recorded)
    """), dict(name=name, file=str(path), flag=default, active=active, public=public,
               recorded=recorded))
    if deployed:
        db.execute(text("INSERT INTO model_deployments(model_name, action, gate) "
                        "VALUES (:name, 'promote', 'beat champion')"), {"name": name})
    db.commit()
    return db.scalar(text("SELECT id FROM models WHERE name = :name"), {"name": name})


def checkpoint(root, name, content):
    path = root / (name + ".pt")
    path.write_bytes(content)
    return path, hashlib.sha256(content).hexdigest()


def rollback(api, db, model_id, reason=REASON):
    return asyncio.run(api.rollback_default_model(
        model_id, api.ModelRollback(reason=reason), current_user=ADMIN, db=db))


def flags(db, name):
    return tuple(db.execute(text(
        "SELECT is_default, is_active, is_public FROM models WHERE name = :name"
    ), {"name": name}).one())


def test_rollback_restores_previous_default_with_audit(registry):
    api, db, root = registry
    old, old_hash = checkpoint(root, "old", b"previous weights")
    new, _ = checkpoint(root, "new", b"bad promotion")
    old_id = insert(db, "old", old, active=False, recorded=old_hash)
    insert(db, "new", new, default=True, public=True)
    result = rollback(api, db, old_id)
    assert result["gate"] == api.ROLLBACK_GATE and result["hash_verified"] is True
    assert result["previous_model_id"] == "new"
    assert flags(db, "old") == (1, 1, 1) and flags(db, "new") == (0, 1, 1)
    entry = db.execute(text("SELECT action, gate, previous_model, file_sha256, reason, actor "
                            "FROM model_deployments ORDER BY id DESC LIMIT 1")).one()
    assert tuple(entry) == ("rollback", api.ROLLBACK_GATE, "new", old_hash, REASON, ADMIN.email)


def test_rollback_records_hash_when_none_was_tracked(registry):
    api, db, root = registry
    old, old_hash = checkpoint(root, "old", b"legacy default")
    old_id = insert(db, "old", old)
    assert rollback(api, db, old_id)["hash_verified"] is False
    assert db.scalar(text("SELECT file_sha256 FROM models WHERE id = :id"), {"id": old_id}) == old_hash


@pytest.mark.parametrize("case", ["no reason", "changed file", "missing file",
                                  "never deployed", "outside registry"])
def test_rollback_refusals_change_nothing(registry, case):
    api, db, root = registry
    current, _ = checkpoint(root, "current", b"current weights")
    insert(db, "current", current, default=True, public=True)
    old, old_hash = checkpoint(root, "old", b"previous weights")
    reason = REASON
    if case == "no reason":
        reason = "  short  "
    elif case == "changed file":
        old.write_bytes(b"replaced weights")
    elif case == "missing file":
        old.unlink()
    elif case == "outside registry":
        old = root.parent / "old.pt"
        old.write_bytes(b"previous weights")
    old_id = insert(db, "old", old, active=False, recorded=old_hash,
                    deployed=case != "never deployed")
    before = db.scalar(text("SELECT COUNT(*) FROM model_deployments"))
    with pytest.raises(HTTPException) as exc:
        rollback(api, db, old_id, reason)
    db.rollback()
    assert exc.value.status_code in (400, 404, 409)
    assert flags(db, "current") == (1, 1, 1) and flags(db, "old")[0] == 0
    assert db.scalar(text("SELECT COUNT(*) FROM model_deployments")) == before


def test_default_cannot_be_made_private(registry):
    api, db, root = registry
    path, _ = checkpoint(root, "current", b"current weights")
    model_id = insert(db, "current", path, default=True, public=True)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(api.update_model(model_id, api.ModelUpdate(is_public=False), db=db))
    assert exc.value.status_code == 409
    with pytest.raises(HTTPException) as exc:
        asyncio.run(api.update_model(model_id, api.ModelUpdate(is_default=True), db=db))
    assert exc.value.status_code == 409 and "rollback" in exc.value.detail
    assert flags(db, "current") == (1, 1, 1)


def test_public_default_found_even_if_marked_private(registry):
    api, db, root = registry
    path, _ = checkpoint(root, "legacy", b"weights")
    insert(db, "legacy", path, default=True, public=False)
    insert(db, "tenant", root / "tenant.pt", public=False)
    assert asyncio.run(api.get_default_model(db=db))["name"] == "legacy"


def test_set_default_reports_bootstrap_gate(registry, monkeypatch):
    api, db, root = registry
    path, _ = checkpoint(root, "first", b"weights")
    model_id = insert(db, "first", path, deployed=False)
    monkeypatch.setenv("TRAINING_API_KEY", "test-key")
    calls = []

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, headers):
            calls.append(url)
            return SimpleNamespace(status_code=200, json=lambda: {
                "gate": "bootstrap, no champion", "previous_model_id": None})

    monkeypatch.setattr(api.httpx, "AsyncClient", Client)
    result = asyncio.run(api.set_default_model(model_id, db=db))
    assert calls == ["http://training-api:8000/api/models/first/deploy"]
    assert result["gate"] == "bootstrap, no champion" and result["previous_model_id"] is None


def test_migration_makes_defaults_public_and_seeds_audit(registry):
    """Run the data statements of the real migration; SQLite lacks its DDL syntax."""
    _, db, root = registry
    insert(db, "legacy", root / "legacy.pt", default=True, public=False, deployed=False)
    insert(db, "tenant", root / "tenant.pt", public=False, deployed=False)
    statements = [s for s in MIGRATION.read_text(encoding="utf-8").split(";")
                  if any(line.startswith(("UPDATE", "INSERT")) for line in s.splitlines())]
    assert len(statements) == 2
    for _ in range(2):  # the user API reruns it at every start
        for statement in statements:
            db.execute(text(statement))
        db.commit()
    assert flags(db, "legacy") == (1, 1, 1) and flags(db, "tenant") == (0, 1, 0)
    rows = db.execute(text("SELECT model_name, action FROM model_deployments")).all()
    assert [tuple(r) for r in rows] == [("legacy", "baseline")]
