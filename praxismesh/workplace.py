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
    # One edge per actual blocker, never the requester's other paths. Empty path = topic.
    db.execute('''CREATE TABLE IF NOT EXISTS workplace_waits (
        claim_id TEXT NOT NULL REFERENCES workspace_claims(id) ON DELETE CASCADE,
        recipient TEXT NOT NULL REFERENCES workplace_peers(id) ON DELETE CASCADE,
        path TEXT NOT NULL, PRIMARY KEY(claim_id,recipient,path))''')
    db.execute('CREATE INDEX IF NOT EXISTS waits_recipient ON workplace_waits(recipient)')


def directory(db, wid, now):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='workplace_peers' AND type='table'").fetchone():
        return {}
    return {r['owner_digest']: dict(id=r['id'], busy=bool(r['busy']), interest=r['interest'])
            for r in db.execute('SELECT * FROM workplace_peers WHERE workspace_id=? AND expires_at>?', (wid, now))}


# Peer addresses are always generated with the peer_ prefix. Only the platform
# can originate an advisory; never infer the message type from user text.
_ADVISORY = 'workplace'


def _dependency(topic, exclusive, interest, observed):
    paths = sorted(exclusive.intersection(observed))
    subscribed = bool(topic and topic == interest)
    if subscribed or paths:
        return dict(reason='interest' if subscribed else 'exclusive_read', paths=paths[:3])


def record_waits(db, peer, topic, conflicts):
    if not peer or not peer['busy']:
        return
    rows = []
    for item in conflicts:
        # A shared edit window can close long before release; it has its own counter.
        blockers = set(item['paths']).difference(item['shared'])
        if topic and item['topic'] == topic:
            blockers.add('')
        rows.extend((item['id'], peer['id'], path) for path in blockers)
    db.executemany('INSERT INTO workplace_waits VALUES(?,?,?) ON CONFLICT DO NOTHING', rows)


def clear_waits(db, peer):
    db.execute('DELETE FROM workplace_waits WHERE recipient=?', (peer,))


def _waiters(db, claim_id, *, consume=False, yielded=None):
    if consume:
        sql = 'DELETE FROM workplace_waits WHERE claim_id=?'
        if yielded is not None:
            sql += ' AND path IN (' + ','.join('?' for _ in yielded) + ')'
        rows = db.execute(sql + ' RETURNING recipient,path', (claim_id, *(yielded or ())))
    else:
        rows = db.execute('SELECT recipient,path FROM workplace_waits WHERE claim_id=?', (claim_id,))
    waiting = {}
    for recipient, path in rows:
        waiting.setdefault(recipient, set()).add(path)
    return waiting


def handoff(db, wid, owner, claim, note, now, *, yielded=None):
    """Consume just the released blockers; coalesce contention and observation per recipient."""
    waiting = _waiters(db, claim['id'], consume=True, yielded=yielded)
    exclusive = set(claim['paths'] if yielded is None else yielded).difference(claim['shared'])
    topic = claim['topic'] if yielded is None else ''
    queued = full = contention = 0
    for peer in db.execute('SELECT id,interest,observed FROM workplace_peers WHERE workspace_id=? '
                           'AND owner_digest!=? AND busy=1 AND expires_at>?', (wid, owner, now)):
        recipient = peer['id']
        link = _dependency(topic, exclusive, peer['interest'], json.loads(peer['observed']))
        if recipient in waiting:
            blocked = waiting[recipient] - {''}
            observed = set(link['paths']) if link else set()
            link = dict(reason='contention', paths=(sorted(blocked) + sorted(observed - blocked))[:3])
        if not link:
            continue
        if db.execute('SELECT count(*) FROM workplace_mail WHERE recipient=? AND sender=?',
                      (recipient, _ADVISORY)).fetchone()[0] >= 4:
            full += 1
            continue
        body = encode(dict(claim=claim['id'], topic=topic, note=note,
                           state='released' if yielded is None else 'paths_released', **link))
        db.execute('INSERT INTO workplace_mail VALUES(?,?,?,?,0,?)',
                   (new_id('msg'), recipient, _ADVISORY, body, now))
        queued += 1
        contention += int(recipient in waiting)
    if queued or full:
        count(db, wid, now, handoff_queued=queued, handoff_full=full, contention_handoffs=contention)


def _removed(db, wid, now, rows, event):
    totals = {}
    for sender, in rows:
        kind = ('handoff_' if sender == _ADVISORY else 'mail_') + event
        totals[kind] = totals.get(kind, 0) + 1
    if totals:
        count(db, wid, now, **totals)


def _message(row):
    item = dict(id=row['id'], sender=row['sender'], text=row['body'], wake=bool(row['wake']),
                created_at=row['created_at'])
    if row['sender'] == _ADVISORY:
        handoff = json.loads(row['body'])
        scope = '所列路径已交接，不代表整轮已释放' if handoff['state'] == 'paths_released' else '关联认领已释放'
        item.update(text=scope + '，不代表已完成、文件已修改或可写。', handoff=handoff)
    return item


def _tell(db, wid, sender, payload, now):
    to = text(payload.get('to'), 64)
    body = text(payload.get('text'), 240).strip()
    wake = payload.get('wake', False)
    if not body or not isinstance(wake, bool) or to == sender:
        raise ValueError('需要其他在线参与者、单行消息和布尔 wake')
    recipient = db.execute('SELECT busy FROM workplace_peers WHERE workspace_id=? AND id=?', (wid, to)).fetchone()
    if not recipient:
        return dict(status='offline')
    previous = db.execute('SELECT id,created_at FROM workplace_mail '
                          'WHERE recipient=? AND sender=? AND body=? AND wake=?', (to, sender, body, wake)).fetchone()
    if previous:
        mid, created_at = previous
    else:
        if db.execute('SELECT count(*) FROM workplace_mail WHERE recipient=? AND sender!=?',
                      (to, _ADVISORY)).fetchone()[0] >= 32:
            return dict(status='full')
        mid, created_at = new_id('msg'), now
        db.execute('INSERT INTO workplace_mail VALUES(?,?,?,?,?,?)', (mid, to, sender, body, wake, now))
        count(db, wid, now, mail_queued=1)
    return dict(status='queued', id=mid, created_at=created_at, recipient_busy=bool(recipient['busy']))


def interact(db, wid, action, payload, paths, now, ttl):
    session = digest(payload.get('session'))
    expired = db.execute('DELETE FROM workplace_mail WHERE recipient IN '
                         '(SELECT id FROM workplace_peers WHERE workspace_id=? AND expires_at<=?) RETURNING sender',
                         (wid, now))
    _removed(db, wid, now, expired, 'discarded')
    db.execute('DELETE FROM workplace_peers WHERE workspace_id=? AND expires_at<=?', (wid, now))
    row = db.execute('SELECT id,owner_digest FROM workplace_peers WHERE workspace_id=? AND session_digest=?',
                     (wid, session)).fetchone()
    if action != 'pulse' and not row:
        return dict(status='expired')
    peer = row['id'] if row else new_id('peer')
    if action == 'leave':
        pending = db.execute('DELETE FROM workplace_mail WHERE recipient=? RETURNING sender', (peer,))
        _removed(db, wid, now, pending, 'discarded')
        db.execute('DELETE FROM workplace_peers WHERE id=?', (peer,))
        return dict(status='left')
    if action == 'tell':
        return _tell(db, wid, peer, payload, now)

    owner = digest(payload.get('owner'))
    if owner == session:
        raise ValueError('session 和 owner 不能复用')
    if db.execute('SELECT 1 FROM workplace_peers WHERE workspace_id=? AND owner_digest=? AND id!=?',
                  (wid, owner, peer)).fetchone():
        raise ValueError('owner 已绑定其他在线会话')
    interest = text(payload.get('interest', ''), 96).strip().casefold()
    busy = payload.get('busy', True)
    ack = payload.get('ack', [])
    if not isinstance(busy, bool) or not isinstance(ack, list) or len(ack) > 32:
        raise ValueError('busy 必须是布尔值；ack 是至多 32 个消息 ID 的数组')
    db.execute('''INSERT INTO workplace_peers VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(workspace_id,session_digest) DO UPDATE SET owner_digest=excluded.owner_digest,
        busy=excluded.busy,interest=excluded.interest,observed=excluded.observed,expires_at=excluded.expires_at''',
               (wid, session, peer, owner, busy, interest, encode(sorted(paths)), now + ttl))
    if ack:
        slots = ','.join('?' for _ in ack)
        acknowledged = db.execute(f'DELETE FROM workplace_mail WHERE recipient=? AND id IN ({slots}) RETURNING sender',
                                  (peer, *(text(i, 64) for i in ack)))
        _removed(db, wid, now, acknowledged, 'acked')
    # A final heartbeat may ack the previous turn. Never carry unconsumed automatic
    # observations into an unrelated turn; direct messages still follow the session.
    changed_turn = row and row['owner_digest'] != owner
    if changed_turn or not busy:
        clear_waits(db, peer)
    if changed_turn:
        stale = db.execute('DELETE FROM workplace_mail WHERE recipient=? AND sender=? RETURNING sender',
                           (peer, _ADVISORY))
        _removed(db, wid, now, stale, 'discarded')
    inbox = [_message(r) for r in db.execute('SELECT * FROM workplace_mail WHERE recipient=? '
                                             'ORDER BY sender=?,created_at,rowid LIMIT 8', (peer, _ADVISORY))]
    # Heartbeat also renews this turn's claim. Never resurrect an expired one.
    lease = db.execute('UPDATE workspace_claims SET expires_at=? WHERE workspace_id=? AND owner_digest=? '
                       'AND released_at IS NULL AND expires_at>? RETURNING id,contentions,json_array_length(paths_json) AS file_count',
                       (now + ttl, wid, owner, now)).fetchone()
    if lease:
        db.execute('UPDATE workspaces SET touched_at=? WHERE id=?', (now, wid))
    related = _matches(db, wid, now, owner, peer, paths, interest, ttl)
    count(db, wid, now, pulses=1, matched_pulses=int(bool(related['matches'])),
          truncated_pulses=int(related['match_count'] > len(related['matches'])),
          related_topic_pulses=int(any(m['reason'] == 'related_topic' for m in related['matches'])))
    return dict(status='ok', id=peer, inbox=inbox, lease=dict(lease) if lease else None, **related)


def _topic_prefix(topic):
    """A naming hint between active claims, never a reservation or a subscription."""
    parts = topic.split('-', 2)
    if (len(parts) == 3 and parts[2][:1].isalnum()
            and all(part.isalpha() and len(part) >= 2 for part in parts[:2])):
        return '-'.join(parts[:2])


def _matches(db, wid, now, owner, peer, paths, interest, ttl):
    peers = directory(db, wid, now)
    # Only the sender sees their own outstanding mail. Keep the signal stable across
    # heartbeats: old clients surface changes to matches, not the raw clock or counters.
    pending = {r['recipient']: r['n'] for r in db.execute(
        'SELECT recipient,count(*) AS n FROM workplace_mail JOIN workplace_peers ON recipient=workplace_peers.id '
        'WHERE workspace_id=? AND sender=? AND created_at<=? GROUP BY recipient', (wid, peer, now - ttl))}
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
    mine_exclusive = set()
    if mine:
        claimed = json.loads(mine['paths_json'])
        mine_exclusive = set(claimed).difference(shared.get(owner, {}))
        paths.update(claimed)
        if mine['topic']:
            topics.add(mine['topic'])
    waiting = _waiters(db, mine['id']) if mine else {}
    prefix = _topic_prefix(mine['topic']) if mine else None
    matches = []
    for key in (claims.keys() | peers.keys()) - {owner}:
        other = peers.get(key, {})
        claim = claims.get(key)
        topic = claim['topic'] if claim else ''
        writing = paths.intersection(json.loads(claim['paths_json'])) if claim else set()
        reading = paths.intersection(observed.get(key, [])) - writing
        topic_hit = bool(topics.intersection((topic, other.get('interest'))))
        overdue = pending.get(other.get('id'))
        blocked = waiting.get(other.get('id'))
        related_topic = prefix and not topic_hit and prefix == _topic_prefix(topic)
        windows = shared.get(key, {})
        exclusive = writing - windows.keys()
        # One priority order for the peer's strongest reason and the six visible slots.
        evidence = (('contention', blocked), ('exclusive', exclusive), ('topic', topic_hit),
                    ('shared', writing), ('read', reading), ('related_topic', related_topic),
                    ('awaiting_ack', overdue))
        for rank, (reason, hit) in enumerate(evidence):
            if hit:
                break
        else:
            continue
        visible = (sorted(exclusive) + sorted(writing - exclusive) + sorted(reading))[:3]
        item = dict(peer=other.get('id'), claim=claim['id'] if claim else None,
                    topic=topic or other.get('interest'), note=claim['note'] if claim else '',
                    paths=visible, claimed=bool(writing), reason=reason)
        if related_topic:
            item['topic_prefix'] = prefix
        if blocked:
            item['waiting_on'] = dict(paths=sorted(blocked - {''})[:3], topic='' in blocked)
        if overdue:
            item['awaiting_ack'] = dict(count=overdue, recipient_busy=other['busy'], after_seconds=ttl)
        if mine and other.get('busy'):
            link = _dependency(mine['topic'], mine_exclusive, other['interest'], observed[key])
            if link:
                item['downstream'] = link
        # The visible path order is also the order of the counters; null = not a shared writer.
        if any(p in windows for p in visible):
            item['closed_windows'] = [windows.get(p) for p in visible]
        priority = (rank, 'downstream' not in item, item['peer'] or item['claim'])
        matches.append((priority, item))
    matches.sort(key=lambda pair: pair[0])
    result = dict(online=len(peers) - 1, match_count=len(matches), matches=[item for _, item in matches[:6]])
    if pending:
        result['overdue_mail'] = dict(
            count=sum(pending.values()), recipients=len(pending),
            idle_recipients=sum(not p['busy'] for p in peers.values() if p['id'] in pending),
            hidden_recipients=len(pending) - sum('awaiting_ack' in m for m in result['matches']))
    return result
