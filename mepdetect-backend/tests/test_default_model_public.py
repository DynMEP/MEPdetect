"""The global default stays reachable when an older row marks it private.

Private tenant models must still be hidden from the picker and from
resolution by name. Runs on SQLite behind a psycopg2-like adapter.
"""

import asyncio
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main


class Cursor:
    def __init__(self, db, as_dict):
        self.cursor = db.cursor()
        self.as_dict = as_dict

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def execute(self, sql, params=()):
        self.cursor.execute(sql.replace("%s", "?"), params)

    def _shape(self, row):
        if row is None or not self.as_dict:
            return row
        return {d[0]: value for d, value in zip(self.cursor.description, row)}

    def fetchone(self):
        return self._shape(self.cursor.fetchone())

    def fetchall(self):
        return [self._shape(row) for row in self.cursor.fetchall()]

    def close(self):
        self.cursor.close()


class Connection:
    def __init__(self, db):
        self.db = db

    def cursor(self, cursor_factory=None):
        return Cursor(self.db, cursor_factory is not None)

    def close(self):
        pass


@pytest.fixture
def registry(monkeypatch, tmp_path):
    db = sqlite3.connect(":memory:")
    db.execute("""CREATE TABLE models (name TEXT, display_name TEXT, description TEXT,
                  file_path TEXT, is_default BOOLEAN, is_active BOOLEAN, is_public BOOLEAN,
                  accuracy_metrics TEXT, supported_classes TEXT)""")
    monkeypatch.setattr(main, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(main, "get_db_connection", lambda: Connection(db))
    monkeypatch.delenv("PUBLIC_LOCAL_MODELS", raising=False)

    def add(name, default=False, active=True, public=False):
        path = tmp_path / (name + ".pt")
        path.write_bytes(b"fixture " + name.encode())
        db.execute("INSERT INTO models VALUES (?,?,NULL,?,?,?,?,NULL,NULL)",
                   (name, name.title(), str(path), default, active, public))
        return path

    yield add
    db.close()


def test_private_default_is_resolved_listed_and_warned(registry, capsys):
    default = registry("production", default=True, public=False)
    registry("tenant_a", public=False)
    public = registry("shared", public=True)
    assert main.get_default_model_path() == (str(default), "production", "Production")
    assert "marked private" in capsys.readouterr().out
    assert main.resolve_model(None) == (default, "production")
    assert main.resolve_model("production") == (default.resolve(), "production")
    assert main.resolve_model("shared") == (public.resolve(), "shared")
    listed = asyncio.run(main.list_models())["models"]
    assert [(m["model_id"], m["is_default"]) for m in listed] == [("production", True), ("shared", False)]


def test_private_tenant_models_stay_hidden(registry):
    registry("production", default=True, public=True)
    registry("tenant_a", public=False)
    registry("retired", default=False, active=False, public=True)
    with pytest.raises(ValueError):
        main.resolve_model("tenant_a")
    with pytest.raises(ValueError):
        main.resolve_model("retired")
    assert [m["model_id"] for m in asyncio.run(main.list_models())["models"]] == ["production"]


def test_inactive_default_is_not_used(registry, capsys):
    registry("production", default=True, active=False, public=True)
    assert main.get_default_model_path() == (None, None, None)
    with pytest.raises(ValueError):
        main.resolve_model("production")
