"""Offline detection uploads, authenticated ownership and standalone jobs."""
import asyncio
from io import BytesIO
from pathlib import Path
import sys
import time

from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient
import jwt
from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main

KEY = "only-a-local-detection-test-secret"
OWNER = "owner@example.invalid"


def headers(email=OWNER, kind="access", lifetime=300):
    token = jwt.encode({"sub": email, "type": kind, "exp": int(time.time()) + lifetime},
                       KEY, algorithm="HS256")
    return {"Authorization": "Bearer " + token}


class EmptySheetDetector:
    """Skip only the unavailable checkpoint. Run the real file processing and exporters."""
    def __init__(self, **kwargs):
        pass

    async def detect(self, path, save_annotated, source=None, dpi=None):
        return dict(image_name=path.name, image_path=str(path), total_detections=0, class_counts={},
                    detections=[], confidences=[])


@pytest.fixture
def client(tmp_path, monkeypatch):
    for name in ("UPLOAD_DIR", "RESULTS_DIR", "MODELS_DIR"):
        folder = tmp_path / name
        folder.mkdir()
        monkeypatch.setattr(main, name, folder)
    db = create_engine("sqlite:///" + (tmp_path / "accounts.db").as_posix())
    main.User.__table__.create(db)
    with db.begin() as connection:
        connection.execute(main.User.__table__.insert(), [
            dict(email=email, hashed_password="unused", is_active=active)
            for email, active in ((OWNER, True), ("other@example.invalid", True),
                                  ("inactive@example.invalid", False))
        ])
    monkeypatch.setenv("JWT_SECRET_KEY", KEY)
    monkeypatch.setenv("MAX_UPLOAD_SIZE", "1MiB")
    monkeypatch.setenv("MAX_BATCH_SIZE", "2")
    monkeypatch.setattr(main, "jobs", {})
    monkeypatch.setattr(main, "SessionLocal", sessionmaker(bind=db))
    monkeypatch.setattr(main, "DATABASE_AVAILABLE", False)  # No usage logging.
    monkeypatch.setattr(main, "resolve_model", lambda _: (tmp_path / "unused.pt", "fixture"))
    monkeypatch.setattr(main, "DetectionEngine", EmptySheetDetector)
    try:
        with TestClient(main.app) as http:
            yield http
    finally:
        db.dispose()


def upload(client, auth, batch=False):
    stream = BytesIO()
    Image.new("RGB", (64, 64), "white").save(stream, "PNG")
    item = ("Sheet 12.PNG", stream.getvalue(), "image/png")
    route = "/api/detect/batch" if batch else "/api/detect"
    files = [("files", item), ("files", item)] if batch else {"file": item}
    return client.post(route, headers=auth, files=files, data={"export_formats": "json"})


@pytest.mark.parametrize("batch", [False, True])
def test_access_to_owned_jobs(client, batch):
    result = upload(client, headers(), batch)
    assert result.status_code == 200
    key = result.json()["job_id"]
    status = "/api/jobs/" + key
    download = status + "/download/json"
    paths = list((main.UPLOAD_DIR / key).glob("*.png"))
    assert sorted(p.name for p in paths) == ["001_Sheet_12.png", "002_Sheet_12.png"][:1 + batch]
    for url in (status, download):
        for auth in ({}, headers("other@example.invalid"), headers(kind="refresh"), headers(lifetime=-1)):
            assert client.get(url, headers=auth).status_code == 404
    response = client.get(status, headers=headers())
    assert response.json()["status"] == "completed"
    assert response.json()["result"]["processing_time"] >= 0
    assert "no-store" in response.headers["cache-control"]
    report = client.get(download, headers=dict(headers(), Origin="http://localhost:8090"))
    assert report.status_code == 200
    assert "Content-Disposition" in report.headers["access-control-expose-headers"]
    assert "no-store" in report.headers["cache-control"]
    assert report.content == Path(main.jobs[key]["result"]["files"]["json"]).read_bytes()
    with main.SessionLocal.begin() as db:
        db.query(main.User).filter(main.User.email == OWNER).update({"is_active": False})
    assert client.get(download, headers=headers()).status_code == 404


def test_standalone_job_and_result_scope(client, monkeypatch):
    monkeypatch.setattr(main, "SessionLocal", None)
    assert upload(client, headers()).status_code == 503
    result = upload(client, {})
    key = result.json()["job_id"]
    status = "/api/jobs/" + key
    assert client.get(status).json()["status"] == "completed"
    assert client.get(status + "/download/json").status_code == 200
    unrelated = main.RESULTS_DIR / "unrelated.json"
    unrelated.write_bytes(b"{}")
    main.jobs[key]["result"]["files"]["json"] = str(unrelated)
    assert client.get(status + "/download/json").status_code == 404


def test_invalid_identity_never_downgraded_to_anonymous(client):
    for auth in (headers(kind="refresh"), headers(lifetime=-1), headers("inactive@example.invalid"),
                 {"Authorization": "Bearer invalid"}, headers("missing@example.invalid")):
        assert upload(client, auth).status_code == 401
    assert not main.jobs and not list(main.UPLOAD_DIR.iterdir())


@pytest.mark.parametrize("name", ["folder/sheet.pdf", r"folder\sheet.pdf", "sheet.txt", "drawing.dwg"])
def test_every_file_validated_before_writing(client, name):
    data = (name, b"test")
    assert client.post("/api/detect", files={"file": data}).status_code == 400
    result = client.post("/api/detect/batch", files=[("files", ("valid.pdf", b"test")), ("files", data)])
    assert result.status_code == 400
    assert not main.jobs and not list(main.UPLOAD_DIR.iterdir())


def test_upload_budgets_and_cleanup(client, monkeypatch):
    monkeypatch.setenv("MAX_UPLOAD_SIZE", "4B")
    assert client.post("/api/detect", files={"file": ("large.pdf", b"12345")}).status_code == 413
    assert client.post("/api/detect", files={"file": ("empty.pdf", b"")}).status_code == 400
    files = [("files", ("small.pdf", b"a"))] * 3
    assert client.post("/api/detect/batch", files=files).status_code == 400
    # Without a size hint the streaming limit must still clean up all earlier files.
    entries = [UploadFile(BytesIO(content), filename="page.pdf") for content in (b"a", b"12345")]
    with pytest.raises(HTTPException) as err:
        asyncio.run(main.save_uploads("batch", entries))
    assert err.value.status_code == 413
    assert not main.jobs and not list(main.UPLOAD_DIR.iterdir())
