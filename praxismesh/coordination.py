"""Local, workspace-public intentions. Not appointments, permissions or execution results."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time

from .core.store import Store, encode, new_id

TTL = 180
RECENT = 1800
_SCHEMA = """CREATE TABLE IF NOT EXISTS workspace_claims (
 workspace_id TEXT NOT NULL REFERENCES workspaces(id), owner_digest TEXT NOT NULL,
 id TEXT NOT NULL UNIQUE, topic TEXT NOT NULL, paths_json TEXT NOT NULL, note TEXT NOT NULL,
 expires_at REAL NOT NULL, released_at REAL, contentions INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(workspace_id,owner_digest)
)"""


def _installed(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_claims'").fetchone()


def has_active_claim(db, workspace_id):
    return bool(_installed(db) and db.execute(
        'SELECT 1 FROM workspace_claims WHERE workspace_id=? AND released_at IS NULL AND expires_at>? LIMIT 1',
        (workspace_id, time.time())).fetchone())


def _text(value, limit):
    if not isinstance(value, str) or len(value) > limit or (value and not value.isprintable()):
        raise ValueError(f'需要不超过 {limit} 字符的单行可打印文本')
    return value


def _file(cwd, root, raw):
    raw = _text(raw, 1024)
    target = (cwd / raw).resolve()
    if not target.is_relative_to(root) or target == root:
        raise ValueError('只可认领当前工作空间内的文件')
    path = target.relative_to(root)
    if '.git' in path.parts or target.is_dir() or any(c in raw for c in '*?[]'):
        raise ValueError('只接受具体文件，不接受目录、.git 或通配符')
    return _text(path.as_posix(), 1024)


def _public(row, now):
    state = 'released' if row['released_at'] is not None else 'active' if row['expires_at'] > now else 'expired'
    return dict(id=row['id'], state=state, topic=row['topic'], paths=json.loads(row['paths_json']),
                note=row['note'], expires_at=row['expires_at'], released_at=row['released_at'],
                contentions=row['contentions'])


def _overlap(paths, other):
    # Two non-existent targets can also require the same name as a file and a directory.
    return [b for b in other if any(a == b or a.startswith(b + '/') or b.startswith(a + '/') for a in paths)]


class Coordination:
    def __init__(self, workspaces):
        self.workspaces = workspaces

    def exchange(self, cwd, action: str, payload: dict) -> dict:
        fields = {'status': set(), 'claim': {'owner', 'topic', 'paths', 'note'},
                  'renew': {'owner', 'note'}, 'release': {'owner', 'note'}}
        if not isinstance(action, str) or action not in fields or not isinstance(payload, dict) or payload.keys() - fields[action]:
            raise ValueError('协调操作或字段无效')
        cwd = Path(cwd).expanduser().resolve(strict=True)
        if not cwd.is_dir():
            raise ValueError('cwd 必须是目录')
        root = self.workspaces.project_root(cwd)
        if action != 'status':
            owner = payload.get('owner')
            if not isinstance(owner, str) or not re.fullmatch('[0-9a-f]{32}', owner):
                raise ValueError('owner 必须是宿主为本次工作生成的 32 位小写十六进制随机串')
            digest = hashlib.sha256(owner.encode()).hexdigest()
        note = _text(payload.get('note', ''), 240).strip()
        topic = _text(payload.get('topic', ''), 96).strip().casefold()
        raw = payload.get('paths', [])
        if not isinstance(raw, list) or len(raw) > 128:
            raise ValueError('paths 必须是至多 128 个文件的数组')
        paths = {_file(cwd, root, p) for p in raw}
        if action == 'claim' and not (topic or paths):
            raise ValueError('claim 至少提供 topic 或 paths')

        # Serialize the entire compare-and-extend decision, not just the final INSERT.
        with self.workspaces.store.transaction(immediate=action != 'status') as db:
            workspace = db.execute('SELECT id,kind,status FROM workspaces WHERE root=?', (str(root),)).fetchone()
            if not workspace or workspace['status'] != 'active' or workspace['kind'] == 'external':
                raise ValueError('需要已激活的非外部工作空间；请先核对 workspace list / workspace attach')
            wid = workspace['id']
            now = time.time()
            if action == 'status':
                rows = db.execute('SELECT * FROM workspace_claims WHERE workspace_id=? '
                                  'AND COALESCE(released_at,expires_at)>? ORDER BY expires_at DESC',
                                  (wid, now - RECENT)) if _installed(db) else []
                items = [_public(r, now) for r in rows]
                return dict(status='ok', workspace_id=wid, active=[i for i in items if i['state'] == 'active'],
                            recent=sorted((i for i in items if i['state'] != 'active'),
                                          key=lambda i: i['released_at'] or i['expires_at'], reverse=True)[:20])

            db.execute(_SCHEMA)
            db.execute('DELETE FROM workspace_claims WHERE workspace_id=? AND COALESCE(released_at,expires_at)<=?',
                       (wid, now - RECENT))
            row = db.execute('SELECT * FROM workspace_claims WHERE workspace_id=? AND owner_digest=?',
                             (wid, digest)).fetchone()
            current = _public(row, now) if row else None
            if (current and current['state'] != 'active') or (not current and action != 'claim'):
                return dict(status='expired')
            if current and 'note' not in payload:
                note = current['note']
            if action == 'claim':
                if current:
                    if topic and current['topic'] and topic != current['topic']:
                        raise ValueError('同一轮只能持有一个主题；请先交接')
                    topic = topic or current['topic']
                    paths.update(current['paths'])
                if len(paths) > 128:
                    raise ValueError('单轮最多认领 128 个文件，请拆分交接')
                peers = db.execute('SELECT * FROM workspace_claims WHERE workspace_id=? AND owner_digest!=? '
                                   'AND released_at IS NULL AND expires_at>?', (wid, digest, now))
                conflicts = []
                for peer in peers:
                    item = _public(peer, now)
                    # Don't bury the actual blocker under a peer's unrelated files.
                    item['paths'] = _overlap(paths, item['paths'])
                    if (topic and topic == item['topic']) or item['paths']:
                        conflicts.append(item)
                if conflicts:
                    # The holder learns about contention without disclosing the losing request.
                    db.executemany('UPDATE workspace_claims SET contentions=contentions+1 WHERE id=?',
                                   [(i['id'],) for i in conflicts])
                    return dict(status='conflict', conflicts=conflicts)
                claim_id = current['id'] if current else new_id('claim')
                db.execute('INSERT INTO workspace_claims VALUES(?,?,?,?,?,?,?,NULL,0) '
                           'ON CONFLICT(workspace_id,owner_digest) DO UPDATE SET topic=excluded.topic, '
                           'paths_json=excluded.paths_json,note=excluded.note,expires_at=excluded.expires_at',
                           (wid, digest, claim_id, topic, encode(sorted(paths)), note, now + TTL))
            else:
                claim_id = current['id']
                db.execute('UPDATE workspace_claims SET note=?,expires_at=?,released_at=? WHERE id=?',
                           (note, now if action == 'release' else now + TTL,
                            now if action == 'release' else None, claim_id))
            status = {'claim': 'claimed', 'release': 'released', 'renew': 'renewed'}[action]
            if (not current or action == 'release' or current['note'] != note or
                    (action == 'claim' and (current['topic'] != topic or current['paths'] != sorted(paths)))):
                Store.emit(db, 'coordination.' + status, workspace_id=wid, payload={'id': claim_id})
            db.execute('UPDATE workspaces SET touched_at=? WHERE id=?', (now, wid))
            return dict(status=status, id=claim_id, expires_at=now if action == 'release' else now + TTL,
                        contentions=current['contentions'] if current else 0)
