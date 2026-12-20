"""SQLite 只存运行事实；flock 是首版单写并发上限。"""
import contextlib
import fcntl
import json
import os
import time
from pathlib import Path


class BusyError(RuntimeError):
    pass


@contextlib.contextmanager
def write_lock(state_dir):
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    fd = os.open(state_dir / "write.lock", flags, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise BusyError("已有写任务运行；本次跳过，可稍后重试") from error
        yield
    finally:
        os.close(fd)


class Store:
    def __init__(self, state_dir):
        import sqlite3

        self.state = Path(state_dir)
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(self.state / "runs.sqlite3", timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, resource_id TEXT NOT NULL, action TEXT NOT NULL,
                started REAL NOT NULL, finished REAL, status TEXT NOT NULL, result TEXT
            );
            CREATE TABLE IF NOT EXISTS cache (
                resource_id TEXT PRIMARY KEY, result TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trash (
                id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, resource_id TEXT NOT NULL,
                root TEXT NOT NULL, relative_path TEXT NOT NULL, destination TEXT NOT NULL,
                identity TEXT NOT NULL, status TEXT NOT NULL, error TEXT,
                UNIQUE(destination)
            );
        """)
        self.db.commit()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    def start_run(self, resource_id, action):
        import uuid

        run_id = uuid.uuid4().hex
        self.db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?)",
                        (run_id, resource_id, action, time.time(), None, "running", None))
        self.db.commit()
        return run_id

    def finish_run(self, run_id, status, result):
        self.db.execute("UPDATE runs SET finished=?,status=?,result=? WHERE id=?",
                        (time.time(), status, json.dumps(result, ensure_ascii=False, allow_nan=False), run_id))
        self.db.commit()

    def history(self, limit=20):
        rows = self.db.execute("SELECT * FROM runs ORDER BY started DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row, result=json.loads(row["result"]) if row["result"] else None) for row in rows]

    def cache_get(self, resource_id):
        row = self.db.execute("SELECT result FROM cache WHERE resource_id=?", (resource_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def cache_set(self, resource_id, result):
        self.db.execute("INSERT OR REPLACE INTO cache VALUES(?,?)",
                        (resource_id, json.dumps(result, ensure_ascii=False, allow_nan=False)))
        self.db.commit()

    def trash_add(self, run_id, resource_id, root, relative_path, destination, identity):
        cursor = self.db.execute("""INSERT INTO trash
            (run_id,resource_id,root,relative_path,destination,identity,status) VALUES(?,?,?,?,?,?,?)""",
            (run_id, resource_id, str(root), relative_path, str(destination), json.dumps(identity), "pending"))
        self.db.commit()
        return cursor.lastrowid

    def trash_update(self, item_id, status, error=None):
        self.db.execute("UPDATE trash SET status=?,error=? WHERE id=?", (status, error, item_id))
        self.db.commit()

    def trash_list(self, run_id):
        rows = self.db.execute("SELECT * FROM trash WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
        return [dict(row, identity=json.loads(row["identity"])) for row in rows]
