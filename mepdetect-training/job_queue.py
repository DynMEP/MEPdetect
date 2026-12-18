"""Single-host durable training queue. Claims, control and progress are SQLite transactions."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import threading


class JobQueue:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "jobs.sqlite3"
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS jobs(
                id TEXT PRIMARY KEY, status TEXT NOT NULL, document TEXT NOT NULL)""")
        self.shutdown = threading.Event()
        self.threads = []
        self.lock = None

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=15)
        try:
            with db:
                yield db
        finally:
            db.close()

    def enqueue(self, job):
        with self.connection() as db:
            db.execute("INSERT INTO jobs VALUES(?, ?, ?)",
                       (job["job_id"], "queued", json.dumps(job)))

    def get(self, job_id):
        with self.connection() as db:
            row = db.execute("SELECT document FROM jobs WHERE id=?", (job_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def values(self):
        with self.connection() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT document FROM jobs ORDER BY rowid")]

    def active(self):
        with self.connection() as db:
            rows = db.execute("SELECT document FROM jobs WHERE status NOT IN ('failed','completed','stopped')")
            return [json.loads(row[0]) for row in rows]

    def control(self, job_id, action):
        transitions = {
            "stop": {"queued": "stopped", "training": "stopping",
                     "pausing": "stopping", "paused": "stopped"},
            "pause": {"queued": "paused", "training": "pausing"},
            "resume": {"paused": "queued"},
        }
        for old, new in transitions[action].items():
            patch = {"resume": True} if action == "resume" else {}
            if self.update(job_id, {old}, status=new, message="Training " + new, **patch):
                return new
        raise ValueError("Invalid job state for " + action)

    def update(self, job_id, allowed, **patch):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status,document FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row or row[0] not in allowed:
                return False
            job = {**json.loads(row[1]), **patch}
            db.execute("UPDATE jobs SET status=?,document=? WHERE id=?",
                       (job["status"], json.dumps(job), job_id))
            return True

    def claim(self):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id,document FROM jobs WHERE status='queued' ORDER BY rowid LIMIT 1").fetchone()
            if row:
                job = json.loads(row[1])
                job.update(status="training", message="Training started")
                db.execute("UPDATE jobs SET status='training',document=? WHERE id=?", (json.dumps(job), row[0]))
                return job

    def _own_worker(self):
        # OS releases this lock even after an unclean process exit. Only the
        # owner may recover stale claims. API processes can enqueue concurrently.
        file = (self.root / ".worker.lock").open("a+b")
        try:
            file.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            file.close()
            return False
        self.lock = file
        return True

    def start(self, run, concurrency=1):
        if self.threads or not self._own_worker():
            return
        self.shutdown.clear()
        for job in self.active():
            state = job["status"]
            if state in {"training", "pausing", "stopping", "saving"}:
                target = {"training": "queued", "pausing": "paused", "stopping": "stopped",
                          "saving": "queued"}[state]
                self.update(job["job_id"], {state}, status=target, resume=True, message="Recovered after restart")

        def worker():
            while not self.shutdown.is_set():
                job = self.claim()
                if job:
                    try:
                        run(job)
                    except Exception as error:
                        self.update(job["job_id"], {"training", "pausing", "stopping", "saving"}, status="failed",
                                    message=f"Training failed ({type(error).__name__})")
                else:
                    self.shutdown.wait(0.5)

        for index in range(max(1, min(8, concurrency))):
            thread = threading.Thread(target=worker, name=f"trainer-{index}", daemon=True)
            self.threads.append(thread)
            thread.start()

    def close(self):
        self.shutdown.set()
        for thread in self.threads:
            thread.join(timeout=1)
        if all(not thread.is_alive() for thread in self.threads):
            self.threads.clear()
            if self.lock:
                self.lock.close()
                self.lock = None
