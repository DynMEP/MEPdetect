"""Exercise model registration and deletion on disposable SQLite and synthetic bytes."""

import asyncio
import os
import secrets
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session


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
        db.execute(
            text("""
            CREATE TABLE models (
                id INTEGER PRIMARY KEY, name TEXT UNIQUE, display_name TEXT,
                description TEXT, file_path TEXT, file_size INTEGER, version TEXT,
                model_type TEXT, is_public INTEGER, uploaded_by INTEGER, supported_classes TEXT,
                is_default INTEGER DEFAULT 0, is_active INTEGER DEFAULT 1, updated_at TEXT
            )
        """)
        )
        db.commit()
        yield user_api, db, user_api.MODELS_DIR
    engine.dispose()
    user_api.engine.dispose()
    for name in modules:
        sys.modules.pop(name, None)


def insert(db, name, path, default=False, active=True):
    db.execute(
        text("""
        INSERT INTO models(name, display_name, file_path, is_default, is_active)
        VALUES (:name, :name, :file, :flag, :active)
    """),
        dict(name=name, file=str(path), flag=default, active=active),
    )
    db.commit()


def register(api, db, name, path, query=None):
    model = api.ModelCreate(
        name=name, display_name="Synthetic", file_path=str(path) if path else None
    )
    return asyncio.run(
        api.register_existing_model(
            model=model, file_path=query, current_user=SimpleNamespace(id=1), db=db
        )
    )


def remove(api, db, model_id, delete_file=True):
    return asyncio.run(api.delete_model(model_id, delete_file=delete_file, db=db))


def test_reject_alias_and_conflicting_arguments(registry):
    api, db, root = registry
    path = root / "active.pt"
    path.write_bytes(b"original")
    insert(db, "active", path, default=True)
    with pytest.raises(HTTPException) as exc:
        register(api, db, "other", path)
    assert exc.value.status_code == 400
    with pytest.raises(HTTPException):
        register(api, db, "other", root / "other.pt", str(path))
    with pytest.raises(HTTPException):
        remove(api, db, 1)
    assert path.read_bytes() == b"original"
    assert db.scalar(text("SELECT COUNT(*) FROM models")) == 1


@pytest.mark.parametrize("default", [False, True])
def test_legacy_alias_protects_shared_checkpoint_even_if_inactive(registry, default):
    api, db, root = registry
    path = root / "detector.pt"
    path.write_bytes(b"shared")
    insert(db, "old_alias", root / "old" / ".." / "detector.pt", default=default, active=default)
    with pytest.raises(HTTPException) as exc:
        register(api, db, "detector", path)
    assert exc.value.status_code == 409
    insert(db, "detector", path)
    with pytest.raises(HTTPException) as exc:
        remove(api, db, 2)
    assert exc.value.status_code == 409
    with pytest.raises(HTTPException):
        remove(api, db, 1)
    assert path.read_bytes() == b"shared"


@pytest.mark.parametrize("link", ["symbolic", "hard"])
def test_linked_checkpoint(registry, link):
    api, db, root = registry
    path = root / "active.pt"
    path.write_bytes(b"active")
    other = root / "alias.pt"
    if link == "symbolic":
        try:
            other.symlink_to(path)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            # Unprivileged Windows users can create directory junctions.
            # Exercise a real alternate path through a reparse point instead.
            import _winapi

            junction = root.parent / "alias-directory"
            _winapi.CreateJunction(str(root), str(junction))
            try:
                other = junction / path.name
                assert path.samefile(other)
                with pytest.raises(HTTPException):
                    register(api, db, "active", other)
                insert(db, "active", other)
                with pytest.raises(HTTPException):
                    remove(api, db, 1)
                assert path.read_bytes() == b"active"
            finally:
                junction.rmdir()
            return
    else:
        os.link(path, other)
    insert(db, "active", path, default=True)
    with pytest.raises(HTTPException):
        register(api, db, "alias", other)
    insert(db, "alias", other)
    with pytest.raises(HTTPException):
        remove(api, db, 2)
    assert other.exists() and path.read_bytes() == b"active"


@pytest.mark.parametrize("query", [False, True])
def test_normal_register_deactivate_delete(registry, query):
    api, db, root = registry
    path = root / "model.v2.pt"
    path.write_bytes(b"candidate")
    result = register(api, db, "model.v2", None if query else path, str(path) if query else None)
    assert db.scalar(text("SELECT file_path FROM models")) == str(path.resolve())
    remove(api, db, result["id"], delete_file=False)
    assert db.scalar(text("SELECT is_active FROM models")) == 0 and path.exists()
    remove(api, db, result["id"])
    assert not path.exists() and db.scalar(text("SELECT COUNT(*) FROM models")) == 0


def test_outside_root_and_reserved_legacy(registry):
    api, db, root = registry
    for path in (root.parent / "outside.pt", root / "best.pt"):
        path.write_bytes(b"protected")
        with pytest.raises(HTTPException):
            register(api, db, path.stem, path)
        insert(db, path.stem, path)
        with pytest.raises(HTTPException):
            remove(api, db, db.scalar(text("SELECT MAX(id) FROM models")))
        assert path.read_bytes() == b"protected"
