"""Ephemeral, workspace-local peer directory and addressed negotiation, not role mail."""
from __future__ import annotations

import hashlib
import json
import re

from .core.store import encode, new_id

FIELDS = {'pulse': {'session', 'owner', 'paths', 'interest', 'busy', 'ack'},
          'tell': {'session', 'to', 'text', 'wake'}, 'leave': {'session'}}


def digest(key):
    if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{32}', key):
        raise ValueError('owner/session 必须是宿主生成的独立 32 位小写十六进制随机串')
    return hashlib.sha256(key.encode()).hexdigest()


def text(value, limit):
    if not isinstance(value, str) or len(value) > limit or (value and not value.isprintable()):
        raise ValueError(f'需要不超过 {limit} 字符的单行可打印文本')
    return value


def count(db, wid, now, **deltas):
    """Minute buckets in the same transaction as the callback. No addresses or content."""
    minute = int(now // 60)
    db.execute('''CREATE TABLE IF NOT EXISTS workplace_counts (
        workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        minute INTEGER NOT NULL, kind TEXT NOT NULL, n INTEGER NOT NULL,
        PRIMARY KEY(workspace_id,minute,kind))''')
    db.execute('DELETE FROM workplace_counts WHERE workspace_id=? AND minute<=?', (wid, minute - 30))
    db.executemany('''INSERT INTO workplace_counts VALUES(?,?,?,?)
        ON CONFLICT(workspace_id,minute,kind) DO UPDATE SET n=n+excluded.n''',
                   [(wid, minute, kind, n) for kind, n in deltas.items() if n])


def feedback(db, wid, now):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='workplace_counts' AND type='table'").fetchone():
        return None
    minute = int(now // 60)
    rows = db.execute('SELECT kind,sum(n),min(minute) FROM workplace_counts '
                      'WHERE workspace_id=? AND minute BETWEEN ? AND ? GROUP BY kind',
                      (wid, minute - 29, minute)).fetchall()
    if not rows:
        return None
    return dict(first_bucket_at=min(r[2] for r in rows) * 60, as_of=now,
                counts={kind: n for kind, n, _ in rows})


def install(db):
    db.execute('''CREATE TABLE IF NOT EXISTS workplace_peers (
        workspace_id TEXT NOT NULL REFERENCES workspaces(id), session_digest TEXT NOT NULL,
        id TEXT UNIQUE NOT NULL, owner_digest TEXT NOT NULL, busy INTEGER NOT NULL,
        interest TEXT NOT NULL, observed TEXT NOT NULL, expires_at REAL NOT NULL,
        PRIMARY KEY(workspace_id,session_digest), UNIQUE(workspace_id,owner_digest))''')
    db.execute('''CREATE TABLE IF NOT EXISTS workplace_mail (
        id TEXT PRIMARY KEY, recipient TEXT NOT NULL REFERENCES workplace_peers(id) ON DELETE CASCADE,
        sender TEXT NOT NULL, body TEXT NOT NULL, wake INTEGER NOT NULL, created_at REAL NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS mail_recipient ON workplace_mail(recipient,created_at)')


def directory(db, wid, now):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='workplace_peers' AND type='table'").fetchone():
        return {}
    return {r['owner_digest']: dict(id=r['id'], busy=bool(r['busy']), interest=r['interest'])
            for r in db.execute('SELECT * FROM workplace_peers WHERE workspace_id=? AND expires_at>?', (wid, now))}


def _tell(db, wid, sender, payload, now):
    to = text(payload.get('to'), 64)
    body = text(payload.get('text'), 240).strip()
    wake = payload.get('wake', False)
    if not body or not isinstance(wake, bool) or to == sender:
        raise ValueError('需要其他在线参与者、单行消息和布尔 wake')
    if not db.execute('SELECT 1 FROM workplace_peers WHERE workspace_id=? AND id=?', (wid, to)).fetchone():
        return dict(status='offline')
    previous = db.execute('SELECT id FROM workplace_mail WHERE recipient=? AND sender=? AND body=? AND wake=?',
                          (to, sender, body, wake)).fetchone()
    if previous:
        return dict(status='queued', id=previous['id'])
    if db.execute('SELECT count(*) FROM workplace_mail WHERE recipient=?', (to,)).fetchone()[0] >= 32:
        return dict(status='full')
    mid = new_id('msg')
    db.execute('INSERT INTO workplace_mail VALUES(?,?,?,?,?,?)', (mid, to, sender, body, wake, now))
    count(db, wid, now, mail_queued=1)
    return dict(status='queued', id=mid)


def interact(db, wid, action, payload, paths, now, ttl):
    install(db)
    session = digest(payload.get('session'))
    expired = db.execute('DELETE FROM workplace_mail WHERE recipient IN '
                         '(SELECT id FROM workplace_peers WHERE workspace_id=? AND expires_at<=?)',
                         (wid, now)).rowcount
    if expired:
        count(db, wid, now, mail_discarded=expired)
    db.execute('DELETE FROM workplace_peers WHERE workspace_id=? AND expires_at<=?', (wid, now))
    row = db.execute('SELECT id FROM workplace_peers WHERE workspace_id=? AND session_digest=?',
                     (wid, session)).fetchone()
    if action != 'pulse' and not row:
        return dict(status='expired')
    peer = row['id'] if row else new_id('peer')
    if action == 'leave':
        pending = db.execute('DELETE FROM workplace_mail WHERE recipient=?', (peer,)).rowcount
        if pending:
            count(db, wid, now, mail_discarded=pending)
        db.execute('DELETE FROM workplace_peers WHERE id=?', (peer,))
        return dict(status='left')
    if action == 'tell':
        return _tell(db, wid, peer, payload, now)

    owner = digest(payload.get('owner'))
    if owner == session:
        raise ValueError('session 和 owner 不能复用')
    interest = text(payload.get('interest', ''), 96).strip().casefold()
    busy = payload.get('busy', True)
    ack = payload.get('ack', [])
    if not isinstance(busy, bool) or not isinstance(ack, list) or len(ack) > 32:
        raise ValueError('busy 必须是布尔值；ack 是至多 32 个消息 ID 的数组')
    db.execute('''INSERT INTO workplace_peers VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(workspace_id,session_digest) DO UPDATE SET owner_digest=excluded.owner_digest,
        busy=excluded.busy,interest=excluded.interest,observed=excluded.observed,expires_at=excluded.expires_at''',
               (wid, session, peer, owner, busy, interest, encode(sorted(paths)), now + ttl))
    acknowledged = db.executemany('DELETE FROM workplace_mail WHERE recipient=? AND id=?',
                                  [(peer, text(i, 64)) for i in ack]).rowcount
    inbox = [dict(id=r['id'], sender=r['sender'], text=r['body'], wake=bool(r['wake']), created_at=r['created_at'])
             for r in db.execute('SELECT * FROM workplace_mail WHERE recipient=? ORDER BY created_at LIMIT 8', (peer,))]
    # Heartbeat also renews this turn's claim. Never resurrect an expired one.
    lease = db.execute('UPDATE workspace_claims SET expires_at=? WHERE workspace_id=? AND owner_digest=? '
                       'AND released_at IS NULL AND expires_at>? RETURNING id,contentions',
                       (now + ttl, wid, owner, now)).fetchone()
    if lease:
        db.execute('UPDATE workspaces SET touched_at=? WHERE id=?', (now, wid))
    related = _matches(db, wid, now, owner, paths, interest)
    count(db, wid, now, pulses=1, matched_pulses=int(bool(related['matches'])),
          truncated_pulses=int(related['match_count'] > len(related['matches'])), mail_acked=acknowledged)
    return dict(status='ok', id=peer, inbox=inbox, lease=dict(lease) if lease else None, **related)


def _matches(db, wid, now, owner, paths, interest):
    peers = directory(db, wid, now)
    claims = {r['owner_digest']: r for r in db.execute(
        'SELECT * FROM workspace_claims WHERE workspace_id=? AND released_at IS NULL AND expires_at>?', (wid, now))}
    observed = {r['owner_digest']: json.loads(r['observed']) for r in db.execute(
        'SELECT owner_digest,observed FROM workplace_peers WHERE workspace_id=?', (wid,))}
    shared = {}
    for key, path, closed in db.execute(
            'SELECT owner_digest,path,closed_windows FROM workspace_shared JOIN workspace_claims ON claim_id=id '
            'WHERE workspace_id=? AND released_at IS NULL AND expires_at>?', (wid, now)):
        shared.setdefault(key, {})[path] = closed
    mine = claims.pop(owner, None)
    topics = {interest} - {''}
    if mine:
        paths.update(json.loads(mine['paths_json']))
        if mine['topic']:
            topics.add(mine['topic'])
    matches = []
    for key in (claims.keys() | peers.keys()) - {owner}:
        other = peers.get(key, {})
        claim = claims.get(key)
        topic = claim['topic'] if claim else ''
        writing = paths.intersection(json.loads(claim['paths_json'])) if claim else set()
        reading = paths.intersection(observed.get(key, [])) - writing
        topic_hit = bool(topics.intersection((topic, other.get('interest'))))
        if not (writing or reading or topic_hit):
            continue
        windows = shared.get(key, {})
        exclusive = writing - windows.keys()
        # Rank evidence before applying either limit. A common guide is not a code collision.
        reason = ('exclusive' if exclusive else 'topic' if topic_hit else 'shared' if writing else 'read')
        visible = (sorted(exclusive) + sorted(writing - exclusive) + sorted(reading))[:3]
        item = dict(peer=other.get('id'), claim=claim['id'] if claim else None,
                    topic=topic or other.get('interest'), note=claim['note'] if claim else '',
                    paths=visible, claimed=bool(writing), reason=reason)
        # The visible path order is also the order of the counters; null = not a shared writer.
        if any(p in windows for p in visible):
            item['closed_windows'] = [windows.get(p) for p in visible]
        matches.append(item)
    order = {'exclusive': 0, 'topic': 1, 'shared': 2, 'read': 3}
    matches.sort(key=lambda m: (order[m['reason']], m['peer'] or m['claim']))
    return dict(online=len(peers) - 1, match_count=len(matches), matches=matches[:6])
