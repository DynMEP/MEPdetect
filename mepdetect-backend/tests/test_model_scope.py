import asyncio

import pytest

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main


def test_unregistered_model_is_private(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "MODELS_DIR", tmp_path)
    monkeypatch.delenv("PUBLIC_LOCAL_MODELS", raising=False)

    def disconnected():
        raise main.psycopg2.OperationalError()

    monkeypatch.setattr(main, "get_db_connection", disconnected)
    for key in ("private", "best", "yolo11n"):
        (tmp_path/f"{key}.pt").write_bytes(b"fixture")
    visible = asyncio.run(main.list_models())["models"]
    assert [row["model_id"] for row in visible] == ["yolo11n"]
    assert main.resolve_model("yolo11n")[0] == tmp_path/"yolo11n.pt"
    with pytest.raises(ValueError):
        main.resolve_model("private")
    with pytest.raises(ValueError):
        main.resolve_model("../private")
    assert main.resolve_model("default")[0] == tmp_path/"best.pt"


def test_registry_precedes_legacy_file(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "MODELS_DIR", tmp_path)
    (tmp_path/"best.pt").write_bytes(b"old")
    model = tmp_path/"production.pt"
    model.write_bytes(b"champion")
    monkeypatch.setattr(main, "get_default_model_path", lambda: (str(model), "production", "Active"))
    assert main.resolve_model(None) == (model, "production")
