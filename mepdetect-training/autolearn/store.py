"""Each project has its own transaction log and private artifact tree."""

import hashlib
import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat()


def uid():
    return uuid.uuid4().hex


def root():
    return Path(
        os.environ.get(
            "AUTOLEARN_ROOT", str(Path(os.getenv("TRAINING_DIR", "/app/training")) / "autolearn")
        )
    ).resolve()


def scope(tenant, project):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", tenant or ""):
        raise ValueError("Tenant identity required")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", project):
        raise ValueError("Invalid project identifier")
    return (
        root()
        / hashlib.sha256(tenant.encode()).hexdigest()[:32]
        / hashlib.sha256(project.encode()).hexdigest()[:32]
    )


@contextmanager
def transaction(directory):
    directory.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(directory / "state.db", timeout=20)
    db.row_factory = sqlite3.Row
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            db.executescript((Path(__file__).parent / "migrations/001.sql").read_text())
        elif version != 1:
            raise ValueError("Unsupported project database version")
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    finally:
        db.close()


def put(db, kind, item):
    db.execute(
        "INSERT INTO records VALUES(?,?,?) ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body",
        (kind, item["id"], json.dumps(item, allow_nan=False)),
    )


def get(db, kind, key):
    row = db.execute("SELECT body FROM records WHERE kind=? AND id=?", (kind, key)).fetchone()
    if row is None:
        raise KeyError(kind)
    return json.loads(row[0])


def items(db, kind):
    return [
        json.loads(r[0])
        for r in db.execute("SELECT body FROM records WHERE kind=? ORDER BY rowid", (kind,))
    ]


def settings(db):
    try:
        return get(db, "settings", "project")
    except KeyError:
        return dict(
            id="project",
            enabled=False,
            classes=[],
            min_new_symbols=0,
            schedule_hours=0,
            on_new_class=False,
            auto_promote=False,
            critical=[],
            approvals=0,
            last_cycle_count=0,
            active=None,
            history=[],
            cycle={},
        )


def audit(db, action, subject):
    db.execute("INSERT INTO audit(created,action,subject) VALUES(?,?,?)", (now(), action, subject))


def enqueue(db, kind, args):
    if not settings(db)["enabled"]:
        raise ValueError("Project learning is disabled")
    if (
        db.execute("SELECT count(*) FROM jobs WHERE status IN ('running','queued','paused')").fetchone()[
            0
        ]
        >= 64
    ):
        raise ValueError("Project job limit reached")
    key = uid()
    db.execute(
        "INSERT INTO jobs(id,kind,status,args,created) VALUES(?,?,?,?,?)",
        (key, kind, "queued", json.dumps(args), now()),
    )
    audit(db, "queue." + kind, key)
    return key


def artifact(directory, relative):
    path = (directory / relative).resolve()
    if not path.is_relative_to(directory.resolve()):
        raise ValueError("Artifact outside project")
    return path


def approved(db, directory):
    return [
        dict(s, raster_path=str(artifact(directory, s["raster_path"])))
        for s in items(db, "symbols")
        if s["status"] == "APPROVED" and not s.get("superseded") and s["class_id"] is not None
    ]
