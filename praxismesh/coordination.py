"""Local, workspace-public intentions. Not appointments, permissions or execution results."""
from __future__ import annotations

import json
from pathlib import Path
import time

from . import workplace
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


def _file(cwd, root, raw):
    raw = workplace.text(raw, 1024)
    target = (cwd / raw).resolve()
    if not target.is_relative_to(root) or target == root:
        raise ValueError('只可认领当前工作空间内的文件')
    path = target.relative_to(root)
    if '.git' in path.parts or target.is_dir() or any(c in raw for c in '*?[]'):
        raise ValueError('只接受具体文件，不接受目录、.git 或通配符')
    return workplace.text(path.as_posix(), 1024)


def _install_shared(db):
    db.execute('''CREATE TABLE IF NOT EXISTS workspace_shared (
        claim_id TEXT NOT NULL REFERENCES workspace_claims(id) ON DELETE CASCADE,
        path TEXT NOT NULL, ticket TEXT UNIQUE, closed_windows INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(claim_id,path))''')
    # Upgrade under BEGIN IMMEDIATE, preserving existing claims and in-flight tickets.
    if not db.execute("SELECT 1 FROM pragma_table_info('workspace_shared') WHERE name='closed_windows'").fetchone():
        db.execute('ALTER TABLE workspace_shared ADD COLUMN closed_windows INTEGER NOT NULL DEFAULT 0')


def _shared(db, wid):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='workspace_shared' AND type='table'").fetchone():
        return {}
    result = {}
    for row in db.execute('SELECT claim_id,path,ticket FROM workspace_shared JOIN workspace_claims '
                          'ON claim_id=id WHERE workspace_id=?', (wid,)):
        result.setdefault(row['claim_id'], {})[row['path']] = row['ticket']
    return result


def _public(row, now, shared, people):
    state = 'released' if row['released_at'] is not None else 'active' if row['expires_at'] > now else 'expired'
    return dict(id=row['id'], state=state, topic=row['topic'], paths=json.loads(row['paths_json']),
                note=row['note'], expires_at=row['expires_at'], released_at=row['released_at'],
                contentions=row['contentions'], peer=people.get(row['owner_digest'], {}).get('id'),
                shared=sorted(shared.get(row['id'], {})))


def _overlap(paths, other):
    # Two non-existent targets can also require the same name as a file and a directory.
    return [b for b in other if any(a == b or a.startswith(b + '/') or b.startswith(a + '/') for a in paths)]


def _conflicts(db, wid, digest, now, topic, requested, sharing, editing, shared, people):
    peers = db.execute('SELECT * FROM workspace_claims WHERE workspace_id=? AND owner_digest!=? '
                       'AND released_at IS NULL AND expires_at>?', (wid, digest, now))
    conflicts = []
    for peer in peers:
        item = _public(peer, now, shared, people)
        theirs = shared.get(item['id'], {})
        # Shared intent can coexist; only one short edit window may be open.
        common = sharing.intersection(requested, theirs)
        item['paths'] = [p for p in _overlap(requested, item['paths'])
                         if p not in common or (editing and theirs[p])]
        item['shared'] = sorted(theirs.keys() & set(item['paths']))
        if (topic and topic == item['topic']) or item['paths']:
            conflicts.append(item)
    if conflicts:
        db.executemany('UPDATE workspace_claims SET contentions=contentions+1 WHERE id=?',
                       [(i['id'],) for i in conflicts])
    return conflicts


class Coordination:
    def __init__(self, workspaces):
        self.workspaces = workspaces

    def exchange(self, cwd, action: str, payload: dict) -> dict:
        result = self._exchange(cwd, action, payload)
        # Never wait on host sampling or admission.lock inside a SQLite transaction.
        if action == 'pulse' and payload.get('busy', True):
            from .workplace_resources import observe
            result['observation'] = observe()
        return result

    def _exchange(self, cwd, action, payload):
        fields = {**workplace.FIELDS, 'status': set(), 'claim': {'owner', 'topic', 'paths', 'note', 'mode'},
                  'begin': {'owner', 'paths', 'mode'}, 'end': {'owner', 'ticket'},
                  'renew': {'owner', 'note'}, 'release': {'owner', 'note'}}
        if not isinstance(action, str) or action not in fields or not isinstance(payload, dict) or payload.keys() - fields[action]:
            raise ValueError('协调操作或字段无效')
        cwd = Path(cwd).expanduser().resolve(strict=True)
        if not cwd.is_dir():
            raise ValueError('cwd 必须是目录')
        root = self.workspaces.project_root(cwd)
        mode = payload.get('mode', 'exclusive')
        if mode not in ('exclusive', 'shared'):
            raise ValueError('写入模式为 exclusive 或 shared；只观察请用 pulse')
        note = workplace.text(payload.get('note', ''), 240).strip()
        topic = workplace.text(payload.get('topic', ''), 96).strip().casefold()
        raw = payload.get('paths', [])
        if not isinstance(raw, list) or len(raw) > 128:
            raise ValueError('paths 必须是至多 128 个文件的数组')
        paths = set()
        for p in raw:
            try:
                paths.add(_file(cwd, root, p))
            except (OSError, ValueError, RuntimeError):
                # A read outside the workspace must neither be published nor break heartbeats.
                if action != 'pulse':
                    raise
        if action == 'begin' and len(paths) != 1:
            raise ValueError('begin 只接受一个具体文件')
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
                people = workplace.directory(db, wid, now)
                shared = _shared(db, wid)
                items = [_public(r, now, shared, people) for r in rows]
                return dict(status='ok', workspace_id=wid, peers=list(people.values()),
                            feedback=workplace.feedback(db, wid, now),
                            active=[i for i in items if i['state'] == 'active'],
                            recent=sorted((i for i in items if i['state'] != 'active'),
                                          key=lambda i: i['released_at'] or i['expires_at'], reverse=True)[:20])

            db.execute(_SCHEMA)
            db.execute('DELETE FROM workspace_claims WHERE workspace_id=? AND COALESCE(released_at,expires_at)<=?',
                       (wid, now - RECENT))
            _install_shared(db)
            if action in workplace.FIELDS:
                return workplace.interact(db, wid, action, payload, paths, now, TTL)
            digest = workplace.digest(payload.get('owner'))
            people = workplace.directory(db, wid, now)
            shared = _shared(db, wid)
            row = db.execute('SELECT * FROM workspace_claims WHERE workspace_id=? AND owner_digest=?',
                             (wid, digest)).fetchone()
            current = _public(row, now, shared, people) if row else None
            if (current and current['state'] != 'active') or (not current and action not in ('claim', 'begin')):
                return dict(status='expired')
            if current and 'note' not in payload:
                note = current['note']
            if action == 'end':
                ticket = workplace.text(payload.get('ticket'), 64)
                count = db.execute('UPDATE workspace_shared SET ticket=NULL,closed_windows=closed_windows+1 '
                                   'WHERE claim_id=? AND ticket=?', (current['id'], ticket)).rowcount
                if count:
                    workplace.count(db, wid, now, shared_ends=1)
                return dict(status='ended' if count else 'expired')
            ticket = None
            if action in ('claim', 'begin'):
                requested = paths.copy()
                mine = shared.get(current['id'], {}) if current else {}
                if any(mine.get(p) for p in requested):
                    raise ValueError('共享编辑尚未结束，不能重复进入或升级')
                sharing = set(mine)
                if mode == 'shared':
                    # Never silently downgrade an exclusive reservation.
                    sharing.update(requested.difference(current['paths'] if current else []))
                elif action == 'claim':
                    sharing.difference_update(requested)
                if current:
                    if topic and current['topic'] and topic != current['topic']:
                        raise ValueError('同一轮只能持有一个主题；请先交接')
                    topic = topic or current['topic']
                    paths.update(current['paths'])
                if len(paths) > 128:
                    raise ValueError('单轮最多认领 128 个文件，请拆分交接')
                if any(parent.as_posix() in paths for p in paths for parent in Path(p).parents):
                    raise ValueError('同一文件不能同时用作目录')
                conflicts = _conflicts(db, wid, digest, now, topic, requested, sharing, action == 'begin',
                                       shared, people)
                if conflicts:
                    workplace.count(db, wid, now, conflicts=1)
                    return dict(status='conflict', conflicts=conflicts)
                claim_id = current['id'] if current else new_id('claim')
                db.execute('INSERT INTO workspace_claims VALUES(?,?,?,?,?,?,?,NULL,0) '
                           'ON CONFLICT(workspace_id,owner_digest) DO UPDATE SET topic=excluded.topic, '
                           'paths_json=excluded.paths_json,note=excluded.note,expires_at=excluded.expires_at',
                           (wid, digest, claim_id, topic, encode(sorted(paths)), note, now + TTL))
                db.executemany('DELETE FROM workspace_shared WHERE claim_id=? AND path=?',
                               [(claim_id, p) for p in mine.keys() - sharing])
                db.executemany('INSERT INTO workspace_shared(claim_id,path) VALUES(?,?)',
                               [(claim_id, p) for p in sharing - mine.keys()])
                if action == 'begin' and requested <= sharing:
                    workplace.count(db, wid, now, shared_begins=1)
                    ticket = new_id('edit')
                    db.execute('UPDATE workspace_shared SET ticket=? WHERE claim_id=? AND path=?',
                               (ticket, claim_id, next(iter(requested))))
            else:
                claim_id = current['id']
                db.execute('UPDATE workspace_claims SET note=?,expires_at=?,released_at=? WHERE id=?',
                           (note, now if action == 'release' else now + TTL,
                            now if action == 'release' else None, claim_id))
                if action == 'release' and people:
                    workplace.handoff(db, wid, digest, current, note, now)
            status = {'claim': 'claimed', 'begin': 'claimed', 'release': 'released', 'renew': 'renewed'}[action]
            if (not current or action == 'release' or current['note'] != note or
                    (status == 'claimed' and (current['topic'] != topic or current['paths'] != sorted(paths)
                                              or current['shared'] != sorted(sharing)))):
                Store.emit(db, 'coordination.' + status, workspace_id=wid, payload={'id': claim_id})
            db.execute('UPDATE workspaces SET touched_at=? WHERE id=?', (now, wid))
            return dict(status=status, id=claim_id, ticket=ticket, expires_at=now if action == 'release' else now + TTL,
                        contentions=current['contentions'] if current else 0)
