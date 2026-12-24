"""在既有 WAL 事实库中扩展队列、资源互斥、指标和操作撤销。"""
import contextlib
import json
import os
from pathlib import Path
import time
import uuid

import psutil
import sqlite3
import threading

from machinepilot.store import Store, BusyError


def alive(pid, started):
    try:
        return abs(psutil.Process(pid).create_time() - started) < 0.01
    except (psutil.Error, OSError, TypeError, ValueError):
        return False


class RunCancellation:
    """本进程 Event + 同一队列的取消位，使另一个 CLI/API 进程也能取消任务。"""
    def __init__(self,state_dir,run_id,event):
        self.database=Path(state_dir)/'runs.sqlite3'
        self.run_id,self.event=run_id,event
        self.next_check=0
        self.lock=threading.Lock()

    def is_set(self):
        if self.event.is_set():return True
        with self.lock:
            if time.monotonic()>=self.next_check:
                with contextlib.closing(sqlite3.connect(self.database,timeout=1)) as db:
                    row=db.execute('SELECT cancel_requested FROM run_requests WHERE run_id=?',(self.run_id,)).fetchone()
                if row and row[0]:self.event.set()
                self.next_check=time.monotonic()+.2
        return self.event.is_set()


class State(Store):
    def __init__(self, state_dir):
        super().__init__(state_dir)
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS run_requests (
                run_id TEXT PRIMARY KEY REFERENCES runs(id), request TEXT NOT NULL,
                owner_pid INTEGER, owner_started REAL, cancel_requested INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS path_leases (
                run_id TEXT NOT NULL, path TEXT NOT NULL, mode TEXT NOT NULL,
                owner_pid INTEGER NOT NULL, owner_started REAL NOT NULL,
                PRIMARY KEY(run_id,path)
            );
            CREATE TABLE IF NOT EXISTS metrics (
                id INTEGER PRIMARY KEY, resource_id TEXT NOT NULL, at REAL NOT NULL, value TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS metrics_resource ON metrics(resource_id,at);
            CREATE TABLE IF NOT EXISTS operation_journal (
                id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, source TEXT NOT NULL, destination TEXT NOT NULL,
                identity TEXT NOT NULL, status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS resource_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS schedule_state (resource_id TEXT PRIMARY KEY, last_run REAL, next_run REAL, input TEXT);
        ''')
        self.db.commit()

    def queue(self, resource_id, action, request, *, unique=False):
        run_id = uuid.uuid4().hex
        with self.db:
            if unique:
                self.db.execute('BEGIN IMMEDIATE')
                duplicate = self.db.execute("SELECT id FROM runs WHERE resource_id=? AND status IN ('pending','running')", (resource_id,)).fetchone()
                if duplicate:
                    raise BusyError('该资源已有在途任务，已合并本次触发')
            self.db.execute('INSERT INTO runs VALUES(?,?,?,?,?,?,?)', (run_id, resource_id, action, time.time(), None, 'pending', None))
            self.db.execute('INSERT INTO run_requests(run_id,request) VALUES(?,?)', (run_id, json.dumps(request, ensure_ascii=False, allow_nan=False)))
        return run_id

    def claim(self, run_id):
        with self.db:
            changed = self.db.execute("UPDATE runs SET status='running' WHERE id=? AND status='pending'", (run_id,)).rowcount
            if not changed:
                return None
            self.db.execute('UPDATE run_requests SET owner_pid=?,owner_started=? WHERE run_id=?', (os.getpid(), psutil.Process().create_time(), run_id))
        row = self.db.execute('SELECT request FROM run_requests WHERE run_id=?', (run_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def cancel(self, run_id):
        with self.db:
            changed = self.db.execute("UPDATE run_requests SET cancel_requested=1 WHERE run_id=? AND run_id IN (SELECT id FROM runs WHERE status IN ('pending','running'))", (run_id,)).rowcount
            self.db.execute("UPDATE runs SET status='cancelled',finished=? WHERE id=? AND status='pending'", (time.time(), run_id))
        return bool(changed)

    def cancelled(self, run_id):
        row = self.db.execute('SELECT cancel_requested FROM run_requests WHERE run_id=?', (run_id,)).fetchone()
        return bool(row and row[0])

    def recover(self):
        # 中断任务不能重新执行：可能已写数据/发请求，结果标为 unknown。
        rows = self.db.execute("SELECT r.id,q.owner_pid,q.owner_started FROM runs r JOIN run_requests q ON r.id=q.run_id WHERE r.status='running'").fetchall()
        recovered = []
        for row in rows:
            if not alive(row['owner_pid'], row['owner_started']):
                self.finish_run(row['id'], 'unknown', {'error': '执行者已退出；不自动重放可能有副作用的动作'})
                recovered.append(row['id'])
        return recovered

    @contextlib.contextmanager
    def lease(self, run_id, paths, *, write=False):
        modes = {str(Path(path).resolve()): bool(mode) for path,mode in paths.items()} if isinstance(paths,dict) else {str(Path(path).resolve()):write for path in paths}
        normalized = sorted(modes)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            rows = self.db.execute('SELECT * FROM path_leases').fetchall()
            for row in rows:
                if not alive(row['owner_pid'], row['owner_started']):
                    self.db.execute('DELETE FROM path_leases WHERE run_id=?', (row['run_id'],))
                    continue
                if row['run_id'] == run_id:
                    continue
                for value in normalized:
                    a, b = Path(value), Path(row['path'])
                    if (modes[value] or row['mode'] == 'write') and (a == b or a.is_relative_to(b) or b.is_relative_to(a)):
                        raise BusyError('受管路径与在途写任务重叠')
            for path in normalized:
                self.db.execute('INSERT INTO path_leases VALUES(?,?,?,?,?)', (run_id, path, 'write' if modes[path] else 'read', os.getpid(), psutil.Process().create_time()))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        try:
            yield
        finally:
            with self.db:
                self.db.execute('DELETE FROM path_leases WHERE run_id=?', (run_id,))

    def get(self, key, default=None):
        row = self.db.execute('SELECT value FROM resource_state WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO resource_state VALUES(?,?)', (key, json.dumps(value, ensure_ascii=False, allow_nan=False)))

    def metric(self, resource_id, value):
        with self.db:
            self.db.execute('INSERT INTO metrics(resource_id,at,value) VALUES(?,?,?)', (resource_id, time.time(), json.dumps(value, allow_nan=False)))
            self.db.execute('DELETE FROM metrics WHERE resource_id=? AND id NOT IN (SELECT id FROM metrics WHERE resource_id=? ORDER BY id DESC LIMIT 1440)', (resource_id, resource_id))

    def measurements(self, resource_id, limit=120):
        rows = self.db.execute('SELECT at,value FROM metrics WHERE resource_id=? ORDER BY id DESC LIMIT ?', (resource_id, min(1440, max(1, limit)))).fetchall()
        return [{**json.loads(row['value']), 'at': row['at']} for row in reversed(rows)]

    def journal(self, run_id, source, destination, identity):
        with self.db:
            cursor = self.db.execute('INSERT INTO operation_journal(run_id,source,destination,identity,status) VALUES(?,?,?,?,?)', (run_id, str(source), str(destination), json.dumps(identity), 'pending'))
        return cursor.lastrowid

    def journal_update(self, operation_id, status):
        with self.db:
            self.db.execute('UPDATE operation_journal SET status=? WHERE id=?', (status, operation_id))

    def operations(self, run_id):
        return [dict(row, identity=json.loads(row['identity'])) for row in self.db.execute('SELECT * FROM operation_journal WHERE run_id=? ORDER BY id DESC', (run_id,))]
