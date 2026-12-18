"""One process per busy slot. Project locks also fence crash recovery across API restarts."""

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil
from filelock import FileLock, Timeout

from .store import audit, root, settings, transaction

log = logging.getLogger("uvicorn.error")


class Interrupted(Exception):
    pass


def control(db, key, action):
    row = db.execute("SELECT status,request FROM jobs WHERE id=?", (key,)).fetchone()
    if not row:
        raise KeyError("job")
    status = row["status"]
    if action == "resume" and status == "paused" and settings(db)["enabled"]:
        db.execute("UPDATE jobs SET status='queued',request=NULL,error=NULL WHERE id=?", (key,))
    elif (
        action in ("pause", "cancel")
        and status in ("queued", "paused", "running")
        and row["request"] != "cancel"
    ):
        if status == "running":
            db.execute("UPDATE jobs SET request=? WHERE id=?", (action, key))
        else:
            db.execute(
                "UPDATE jobs SET status=? WHERE id=?",
                ("paused" if action == "pause" else "cancelled", key),
            )
    else:
        raise ValueError("Invalid job transition")
    audit(db, "job." + action, key)


def claim(directory):
    from .pipeline import schedule

    with transaction(directory) as db:
        # This process holds the exclusive project lock. Old running rows are orphaned.
        db.execute("""UPDATE jobs SET status=CASE request WHEN 'pause' THEN 'paused'
                   WHEN 'cancel' THEN 'cancelled' ELSE 'queued' END,request=NULL
                   WHERE status='running'""")
        if not settings(db)["enabled"]:
            return
        schedule(db)
        row = db.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY rowid LIMIT 1").fetchone()
        if row:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (row["id"],))
            return dict(row)


def run_once(directory):
    from .pipeline import execute

    try:
        with FileLock(str(directory / ".runner.lock"), timeout=0):
            job = claim(directory)
            if job:
                run_job(directory, job, execute)
                return True
    except Timeout:
        pass
    return False


def run_job(directory, job, execute):
    key = job["id"]
    budget = int(os.getenv("AUTOLEARN_MEMORY_MB", "6144")) * 1024**2
    process = psutil.Process()
    last = 0

    def check(percent=None, soft=False):
        nonlocal last
        if not soft and percent is not None and percent == last and time.monotonic() - check.ts < 0.2:
            return False
        check.ts = time.monotonic()
        last = percent
        if process.memory_info().rss > budget or shutil.disk_usage(directory).free < 64 * 1024**2:
            raise MemoryError("Resource budget reached")
        with transaction(directory) as db:
            request = db.execute("SELECT request FROM jobs WHERE id=?", (key,)).fetchone()[0]
            if request or not settings(db)["enabled"]:
                if soft:
                    return True
                raise Interrupted()
            if percent is not None:
                db.execute("UPDATE jobs SET progress=? WHERE id=?", (percent, key))
        return False

    check.ts = 0
    error = None
    try:
        check()
        execute(directory, job, check)
    except Exception as exc:
        # Untrusted parsers may include customer strings and full paths in errors.
        error = type(exc).__name__
        if isinstance(exc, (MemoryError, TimeoutError)):
            error += " - check worker budgets"
    with transaction(directory) as db:
        request = db.execute("SELECT request FROM jobs WHERE id=?", (key,)).fetchone()[0]
        if error and request:
            status, error = ("paused" if request == "pause" else "cancelled"), None
        else:
            status = "failed" if error else "completed"
        db.execute(
            """UPDATE jobs SET status=?,error=?,request=NULL,
                   progress=CASE WHEN ?='completed' THEN 100 ELSE progress END WHERE id=?""",
            (status, error, status, key),
        )
        audit(db, "job." + status, key)
    log.info(
        json.dumps(dict(event="learning.job", id=key, kind=job["kind"], status=status, error=error))
    )


def serve(stop):
    children = {}
    slots = min(8, max(1, int(os.getenv("AUTOLEARN_WORKERS", "1"))))
    while not stop.wait(1):
        for directory, child in list(children.items()):
            code = child.poll()
            if code is not None:
                del children[directory]
                if code:
                    log.error(json.dumps(dict(event="learning.worker.exit", code=code)))
                    with transaction(directory) as db:
                        db.execute(
                            "UPDATE jobs SET status='failed',error='Worker exited' WHERE status='running'"
                        )
        for path in root().glob("*/*/state.db"):
            directory = path.parent
            if len(children) >= slots:
                break
            if directory in children:
                continue
            try:
                with transaction(directory) as db:
                    cfg = settings(db)
                    if not cfg["enabled"]:
                        continue
                    if not db.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone():
                        from .pipeline import schedule

                        schedule(db)
                    if not db.execute(
                        "SELECT 1 FROM jobs WHERE status IN ('running','queued')"
                    ).fetchone():
                        continue
                children[directory] = subprocess.Popen(
                    [sys.executable, "-m", "autolearn.worker", str(directory)],
                    cwd=Path(__file__).resolve().parents[1],
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception as exc:
                log.error(json.dumps(dict(event="learning.poll.error", error=type(exc).__name__)))
    # A child already writing a checkpoint can finish under its own project lock.


def start():
    event = threading.Event()
    thread = threading.Thread(target=serve, args=(event,), name="autolearn", daemon=True)
    thread.start()
    return event, thread


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_once(Path(sys.argv[1]))
