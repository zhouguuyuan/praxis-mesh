"""Ordinary sessions: no roles, prompts, model calls or production data."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier

import pytest

from praxismesh.coordination import TTL, _SCHEMA
from praxismesh.sdk import Platform
from praxismesh.workplace import digest


@pytest.fixture
def office(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    monkeypatch.setenv('PRAXISMESH_RESOURCE_STATE_DIR', str(tmp_path / 'resources'))
    with Platform(tmp_path / 'state') as api:
        api.workspaces.attach(root)
        yield api, root


A, B, C = ({'session': str(i) * 32, 'owner': c * 32} for i, c in enumerate('abc'))


def test_sync_post_action_snapshot_conflict_mail_and_rollback(office):
    api, root = office

    def sync(identity, **payload):
        return api.coordination.exchange(root, 'sync', {**identity, **payload})

    claim = dict(action='claim', paths=['api.py'], topic='v2')
    a = sync(A, operation=claim)
    assert a['status'] == 'claimed' and a['lease']['id'] == a['operation']['id'] == a['active'][0]['id']
    assert a['active'][0]['peer'] == a['id'] and a['observation']['status'] == 'fresh'
    b = sync(B, operation=dict(action='tell', to=a['id'], text='question'))
    assert b['status'] == 'queued' and b['operation']['id'] != b['id']
    letter, = sync(A, operation=dict(action='renew', note='pending'))['inbox']
    assert letter['sender'] == b['id'] and letter['id'] == b['operation']['id']
    with pytest.raises(ValueError):
        sync(A, ack=[letter['id']], operation=dict(action='tell', to=b['id'], text=''))
    with pytest.raises(ValueError):
        sync(A, ack=[1], operation=dict(action='release'))
    with pytest.raises(ValueError):
        sync(A, operation=dict(action='release', owner=B['owner']))
    reply = sync(A, operation=dict(action='tell', to=b['id'], text='answer'))
    assert reply['inbox'] == [letter] and reply['lease']
    conflict = sync(B, operation=claim, paths=['api.py'])
    assert conflict['status'] == 'conflict' and not conflict['lease']
    assert conflict['operation']['conflicts'][0]['id'] == a['lease']['id']
    assert conflict['matches'][0]['note'] == 'pending' and conflict['inbox'][0]['text'] == 'answer'
    final = sync(A, ack=[letter['id']], operation=dict(action='release', note='verify'))
    assert not final['active'] and not final['inbox'] and not final['lease']
    assert final['recent'][0]['note'] == 'verify'
    got = sync(B, watch=[a['lease']['id']], ack=[conflict['inbox'][0]['id']], operation=claim)
    assert got['watched'][0]['state'] == 'released' and got['inbox'][0]['handoff']['note'] == 'verify'
    assert got['status'] == 'claimed' and got['feedback']['counts']['syncs'] == 7
    assert all(secret not in json.dumps(got) for secret in (*A.values(), *B.values()))


def test_observe_and_targeted_mail_survive_turn_but_not_session(office, tmp_path, monkeypatch):
    api, root = office
    exchange = api.coordination.exchange
    a = exchange(root, 'pulse', {**A, 'interest': 'API', 'paths': ['x.py', '../secret']})
    assert a['observation']['status'] == 'fresh' and not a['matches']
    b = exchange(root, 'pulse', {**B, 'busy': False, 'interest': 'api'})
    assert b['matches'][0]['peer'] == a['id'] and 'observation' not in b
    assert exchange(root, 'claim', {'owner': B['owner'], 'paths': ['x.py'], 'note': 'testing'})['status'] == 'claimed'
    match, = exchange(root, 'pulse', {**A, 'paths': ['x.py']})['matches']
    assert match['peer'] == b['id'] and match['paths'] == ['x.py'] and match['note'] == 'testing'
    conflict = exchange(root, 'claim', {'owner': A['owner'], 'paths': ['x.py']})
    assert conflict['conflicts'][0]['peer'] == b['id']
    msg = dict(session=A['session'], to=b['id'], text='please confirm', wake=True)
    queued = exchange(root, 'tell', msg)
    assert queued['status'] == 'queued' and exchange(root, 'tell', msg) == queued
    mid = queued['id']
    other = tmp_path / 'other'
    other.mkdir()
    api.workspaces.attach(other)
    exchange(other, 'pulse', C)
    assert exchange(other, 'tell', {**msg, 'session': C['session']})['status'] == 'offline'
    assert not exchange(root, 'pulse', {**C, 'ack': [mid]})['inbox']
    view = exchange(root, 'status', {})
    assert len(view['peers']) == 3 and 'please confirm' not in json.dumps(view)
    assert all(v not in json.dumps(view) for v in (*A.values(), *B.values()))
    assert 'secret' not in str(api.store.connection.execute('SELECT observed FROM workplace_peers').fetchone()[0])
    pulse = exchange(root, 'pulse', B)
    letter, = pulse['inbox']
    assert pulse['lease']['contentions'] == 1 and letter['sender'] == a['id'] and letter['wake']
    exchange(root, 'release', {'owner': B['owner']})
    next_turn = {**B, 'owner': 'd' * 32}
    assert exchange(root, 'pulse', next_turn)['inbox'] == [letter]
    assert not exchange(root, 'pulse', {**next_turn, 'ack': [mid]})['inbox']
    assert exchange(root, 'leave', {'session': B['session']})['status'] == 'left'
    assert exchange(root, 'tell', msg)['status'] == 'offline'
    assert not api.store.connection.execute('SELECT 1 FROM tasks').fetchone()
    monkeypatch.setattr('praxismesh.coordination.time.time', lambda: letter['created_at'] + TTL + 10)
    assert not exchange(root, 'status', {})['peers']
    assert exchange(root, 'tell', msg)['status'] == 'expired'


def test_release_routes_to_current_readers_and_topic_subscribers_only(office, tmp_path):
    api, root = office
    exchange = api.coordination.exchange
    paths = ['a', 'b', 'c', 'api.py']
    reader = {**B, 'paths': ['api.py', 'guide.md']}
    subscriber = {**C, 'interest': ' API ', 'paths': ['client.py']}
    guide = {'owner': 'd' * 32, 'session': '3' * 32, 'paths': ['guide.md']}
    idle = {'owner': 'e' * 32, 'session': '4' * 32, 'interest': 'api', 'busy': False}
    other = tmp_path / 'other'
    other.mkdir()
    api.workspaces.attach(other)
    exchange(other, 'pulse', subscriber)
    for peer in (reader, subscriber, guide, idle):
        exchange(root, 'pulse', peer)
    src = {'owner': A['owner']}
    cid = exchange(root, 'claim', {**src, 'paths': paths, 'topic': 'api', 'note': 'draft'})['id']
    exchange(root, 'claim', {**src, 'paths': ['guide.md'], 'mode': 'shared'})
    links = [m['downstream'] for m in exchange(root, 'pulse', A)['matches'] if 'downstream' in m]
    assert links == [{'reason': 'interest', 'paths': []}, {'reason': 'exclusive_read', 'paths': ['api.py']}]
    assert exchange(root, 'release', {**src, 'note': 'review pending'})['status'] == 'released'
    assert exchange(root, 'release', src)['status'] == 'expired'
    # A new claim in between heartbeats must neither erase the event nor appear released.
    replacement = exchange(root, 'claim', {'owner': 'f' * 32, 'paths': ['api.py']})
    result = exchange(root, 'pulse', reader)
    assert result['matches'][0]['claim'] == replacement['id']
    msg, = result['inbox']
    assert msg['sender'] == 'workplace' and not msg['wake']
    assert msg['handoff'] == dict(claim=cid, topic='api', note='review pending', state='released', **links[1])
    topic, = exchange(root, 'pulse', subscriber)['inbox']
    assert topic['handoff'] == {**msg['handoff'], **links[0]}
    for peer in (guide, idle, A):
        assert not exchange(root, 'pulse', peer)['inbox']
    assert not exchange(other, 'pulse', subscriber)['inbox']
    assert exchange(root, 'pulse', {**subscriber, 'ack': [msg['id']]})['inbox'] == [topic]
    assert exchange(root, 'pulse', reader)['inbox'] == [msg]
    assert not exchange(root, 'pulse', {**reader, 'owner': '5' * 32, 'ack': [msg['id']] * 2})['inbox']
    assert not exchange(root, 'pulse', {**subscriber, 'owner': '6' * 32})['inbox']
    counts = exchange(root, 'status', {})['feedback']['counts']
    assert counts['handoff_queued'] == 2 and counts['handoff_acked'] == counts['handoff_discarded'] == 1
    assert not any(k.startswith('mail_') for k in counts)


def test_release_uses_current_audience_not_displayed_matches(office):
    api, root = office
    exchange = api.coordination.exchange
    src = {'owner': A['owner']}
    exchange(root, 'claim', {**src, 'topic': 'v2', 'paths': ['api']})
    readers = [dict(session=f'{i+10:032x}', owner=f'{i+100:032x}', interest='v2', paths=['api']) for i in range(8)]
    for reader in readers:
        exchange(root, 'pulse', reader)
    assert len(exchange(root, 'pulse', A)['matches']) == 6
    withdrawn = {**readers.pop(), 'interest': '', 'paths': []}
    exchange(root, 'pulse', withdrawn)
    exchange(root, 'release', src)
    assert not exchange(root, 'pulse', withdrawn)['inbox']
    for reader in readers:
        event, = exchange(root, 'pulse', reader)['inbox']
        assert event['handoff']['reason'] == 'interest' and event['handoff']['paths'] == ['api']
    assert exchange(root, 'status', {})['feedback']['counts']['handoff_queued'] == 7


def test_handoff_is_bounded_and_never_displaces_direct_mail(office, monkeypatch):
    api, root = office
    exchange = api.coordination.exchange
    now = 6000
    monkeypatch.setattr('praxismesh.coordination.time.time', lambda: now)
    reader = {**B, 'paths': ['api']}
    to = exchange(root, 'pulse', reader)['id']
    exchange(root, 'pulse', {**A, 'busy': False})
    for i in range(5):
        src = {'owner': f'{100+i:032x}'}
        exchange(root, 'claim', {**src, 'paths': ['api']})
        exchange(root, 'release', src)
    assert len(exchange(root, 'pulse', reader)['inbox']) == 4
    for i in range(32):
        msg = {'session': A['session'], 'to': to, 'text': str(i)}
        assert exchange(root, 'tell', msg)['status'] == 'queued'
    assert exchange(root, 'tell', {**msg, 'text': 'overflow'})['status'] == 'full'
    assert [m['text'] for m in exchange(root, 'pulse', reader)['inbox']] == list(map(str, range(8)))
    now += TTL
    exchange(root, 'pulse', reader)
    counts = exchange(root, 'status', {})['feedback']['counts']
    assert counts['handoff_full'] == 1 and counts['handoff_discarded'] == 4 and counts['mail_discarded'] == 32
    exchange(root, 'claim', {'owner': A['owner'], 'paths': ['api']})
    now += TTL - 1
    exchange(root, 'pulse', reader)
    now += 1
    assert exchange(root, 'release', {'owner': A['owner']})['status'] == 'expired'
    assert not exchange(root, 'pulse', reader)['inbox']


def test_public_guide_does_not_hide_topic_or_write_paths(office):
    api, root = office
    exchange = api.coordination.exchange
    reads = ['a', 'b', 'c']
    for i in range(6):
        owner = f'{i + 100:032x}'
        exchange(root, 'pulse', {'session': f'{i + 200:032x}', 'owner': owner, 'busy': False})
        exchange(root, 'claim', {'owner': owner, 'paths': ['guide.md'], 'mode': 'shared'})
    topic = exchange(root, 'pulse', {**B, 'interest': 'same-task', 'busy': False})
    writer = exchange(root, 'pulse', {**C, 'paths': reads, 'busy': False})
    exchange(root, 'claim', {'owner': C['owner'], 'paths': ['z.py']})
    payload = {**A, 'paths': [*reads, 'guide.md', 'z.py'], 'interest': 'same-task', 'busy': False}
    result = exchange(root, 'pulse', payload)
    assert result['match_count'] == 8 and len(result['matches']) == 6
    first, second, *others = result['matches']
    assert first['peer'] == writer['id'] and first['reason'] == 'exclusive'
    assert first['paths'] == ['z.py', 'a', 'b']
    assert second['peer'] == topic['id'] and second['reason'] == 'topic'
    assert all(m['reason'] == 'shared' for m in others)
    assert exchange(root, 'pulse', payload)['matches'] == result['matches']
    assert exchange(root, 'status', {})['feedback']['counts']['truncated_pulses'] == 2


def test_related_topics_cross_files_without_reserving_or_subscribing(office, tmp_path, monkeypatch):
    api, root = office
    exchange = api.coordination.exchange
    now = 6000
    monkeypatch.setattr('praxismesh.coordination.time.time', lambda: now)
    a = exchange(root, 'pulse', A)
    exchange(root, 'claim', dict(owner=A['owner'], topic=' Order-Sync-Parser ', paths=['a.py'], note='draft'))
    op = dict(action='claim', topic='order-sync-client', paths=['b.py'])
    b = exchange(root, 'sync', {**B, 'operation': op})
    assert b['status'] == 'claimed' and b['lease']['contentions'] == 0
    match, = b['matches']
    assert match['peer'] == a['id'] and match['note'] == 'draft' and match['topic'] == 'order-sync-parser'
    assert match['reason'] == 'related_topic' and match['topic_prefix'] == 'order-sync'
    assert not match['paths'] and not match['claimed'] and 'downstream' not in match
    reverse, = exchange(root, 'pulse', A)['matches']
    assert reverse['peer'] == b['id'] and reverse['reason'] == 'related_topic'
    assert exchange(root, 'status', {})['feedback']['counts']['related_topic_pulses'] == 2
    other = tmp_path / 'elsewhere'
    other.mkdir()
    api.workspaces.attach(other)
    assert not exchange(other, 'sync', {**B, 'operation': op})['matches']
    # A real read dependency outranks the hint. Clear it before checking release.
    stronger, = exchange(root, 'pulse', {**B, 'paths': ['a.py']})['matches']
    assert stronger['reason'] == 'exclusive' and stronger['topic_prefix'] == 'order-sync'
    assert exchange(root, 'status', {})['feedback']['counts']['related_topic_pulses'] == 2
    exchange(root, 'pulse', B)
    assert exchange(root, 'release', {'owner': A['owner']})['status'] == 'released'
    after = exchange(root, 'pulse', B)
    assert not after['matches'] and not after['inbox']
    exact = exchange(root, 'sync', {**C, 'operation': {**op, 'paths': ['c.py']}})
    assert exact['status'] == 'conflict' and not exact['operation']['conflicts'][0]['paths']
    now += TTL
    assert not exchange(other, 'sync', {**C, 'operation': dict(action='claim', topic='order-sync-api')})['matches']


def test_related_topics_are_weak_and_require_complete_segments(office):
    api, root = office
    exchange = api.coordination.exchange
    for i, topic in enumerate(('order-sync', 'order-syncing-api', 'order-queue-api', 'order-sync-',
                               'order--sync-api', 'new-fix-order-sync', 'order-sync:api')):
        exchange(root, 'claim', dict(owner=f'{i+100:032x}', topic=topic, note='order-sync-test'))
    exchange(root, 'claim', dict(owner=A['owner'], topic='order-sync-test'))
    assert not exchange(root, 'pulse', A)['matches']
    for i in range(7):
        exchange(root, 'claim', dict(owner=f'{i+200:032x}', topic=f'order-sync-component-{i}'))
    reader = exchange(root, 'pulse', {**B, 'paths': ['a.py']})
    result = exchange(root, 'pulse', {**A, 'paths': ['a.py']})
    assert result['match_count'] == 8 and len(result['matches']) == 6
    assert result['matches'][0]['peer'] == reader['id'] and result['matches'][0]['reason'] == 'read'
    assert all(m['reason'] == 'related_topic' for m in result['matches'][1:])


def test_upgrade_with_open_ticket_and_callback_counts(office):
    api, root = office
    exchange = api.coordination.exchange
    assert exchange(root, 'status', {})['feedback'] is None
    db = api.store.connection
    db.execute('''CREATE TABLE workspace_shared (claim_id TEXT NOT NULL REFERENCES workspace_claims(id)
                  ON DELETE CASCADE, path TEXT NOT NULL, ticket TEXT UNIQUE, PRIMARY KEY(claim_id,path))''')
    wid = api.workspaces.list()[0].id
    db.execute(_SCHEMA)
    db.execute('''INSERT INTO workspace_claims VALUES(?,?, 'existing','','["g.md"]','',unixepoch()+180,NULL,0)''',
               (wid, digest(B['owner'])))
    db.execute("INSERT INTO workspace_shared VALUES('existing','g.md','open')")
    assert exchange(root, 'status', {})['active'][0]['shared'] == ['g.md']
    payload = {**A, 'paths': ['g.md'], 'busy': False}
    before, = exchange(root, 'pulse', payload)['matches']
    assert before['closed_windows'] == [0]
    assert exchange(root, 'begin', {'owner': A['owner'], 'paths': ['g.md'], 'mode': 'shared'})['status'] == 'conflict'
    end = {'owner': B['owner'], 'ticket': 'open'}
    assert exchange(root, 'end', end)['status'] == 'ended'
    assert exchange(root, 'end', end)['status'] == 'expired'
    after, = exchange(root, 'pulse', payload)['matches']
    assert after == {**before, 'closed_windows': [1]}
    assert exchange(root, 'status', {})['feedback']['counts'] == {
        'pulses': 2, 'matched_pulses': 2, 'shared_ends': 1, 'conflicts': 1}


def test_feedback_counts_actual_mail_transitions_not_attempts(office, monkeypatch, tmp_path):
    api, root = office
    exchange = api.coordination.exchange
    now = 6000
    monkeypatch.setattr('praxismesh.coordination.time.time', lambda: now)
    exchange(root, 'pulse', {**A, 'busy': False})
    to = exchange(root, 'pulse', {**B, 'busy': False})['id']
    msg = {'session': A['session'], 'to': to, 'text': 'private body'}
    mid = exchange(root, 'tell', msg)['id']
    assert exchange(root, 'tell', msg)['id'] == mid
    exchange(root, 'pulse', {**A, 'busy': False, 'ack': [mid]})
    exchange(root, 'pulse', {**B, 'busy': False, 'ack': [mid, mid]})
    exchange(root, 'tell', msg)
    exchange(root, 'leave', {'session': B['session']})
    to = exchange(root, 'pulse', {**B, 'busy': False})['id']
    exchange(root, 'tell', {**msg, 'to': to})
    now += TTL
    exchange(root, 'pulse', {**A, 'busy': False})
    feedback = exchange(root, 'status', {})['feedback']
    assert feedback['counts'] == {'pulses': 6, 'mail_queued': 3, 'mail_acked': 1, 'mail_discarded': 2}
    assert 'private body' not in str(feedback) and to not in str(feedback)
    other = tmp_path / 'elsewhere'
    other.mkdir()
    api.workspaces.attach(other)
    assert exchange(other, 'status', {})['feedback'] is None
    now += 1800
    assert exchange(root, 'status', {})['feedback'] is None
    exchange(root, 'pulse', {**A, 'busy': False})
    assert api.store.connection.execute('SELECT count(*) FROM workplace_counts').fetchone()[0] == 1


def test_shared_edit_windows_and_exclusive_upgrade_are_atomic(office):
    api, root = office
    exchange = api.coordination.exchange
    shared = dict(paths=['guide.md'], mode='shared')
    for who in (A, B):
        assert exchange(root, 'claim', {**shared, 'owner': who['owner']})['status'] == 'claimed'
    assert exchange(root, 'claim', {'owner': A['owner'], 'paths': ['guide.md', 'free']})['status'] == 'conflict'
    assert exchange(root, 'claim', {'owner': C['owner'], 'paths': ['free']})['status'] == 'claimed'
    start = Barrier(2, timeout=10)

    def compete(who):
        with Platform(api.store.home) as client:
            start.wait()
            return client.coordination.exchange(root, 'begin', {**shared, 'owner': who['owner']})

    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(compete, (A, B)))
    i, = [i for i, r in enumerate(replies) if r['status'] == 'claimed']
    assert replies[1-i]['status'] == 'conflict'
    winner, loser = ((A, B), (B, A))[i]
    ticket = replies[i]['ticket']
    assert ticket and exchange(root, 'end', {'owner': loser['owner'], 'ticket': ticket})['status'] == 'expired'
    assert exchange(root, 'end', {'owner': winner['owner'], 'ticket': ticket})['status'] == 'ended'
    second = exchange(root, 'begin', {**shared, 'owner': loser['owner']})
    assert second['ticket'] != ticket
    exchange(root, 'end', {'owner': loser['owner'], 'ticket': second['ticket']})
    exchange(root, 'release', {'owner': winner['owner']})
    assert exchange(root, 'claim', {'owner': loser['owner'], 'paths': ['guide.md']})['status'] == 'claimed'
    assert exchange(root, 'begin', {**shared, 'owner': C['owner']})['status'] == 'conflict'
    with pytest.raises(ValueError):
        exchange(root, 'claim', {'owner': C['owner'], 'paths': ['x'], 'mode': 'observe'})
    with pytest.raises(ValueError):
        exchange(root, 'pulse', {**C, 'prompt': 'never'})


def test_direct_mail_waits_for_ack_after_ttl_without_replacing_exclusive_match(office, monkeypatch):
    api, root = office
    exchange = api.coordination.exchange
    now = 6000
    monkeypatch.setattr('praxismesh.coordination.time.time', lambda: now)
    exchange(root, 'pulse', {**A, 'busy': False})
    to = exchange(root, 'pulse', {**B, 'busy': False})['id']
    exchange(root, 'pulse', {**C, 'busy': True})
    exchange(root, 'claim', {'owner': C['owner'], 'paths': ['exclusive.py']})
    sender = {**A, 'paths': ['exclusive.py'], 'busy': False}
    msg = {'session': A['session'], 'to': to, 'text': 'please confirm', 'wake': False}
    mid = exchange(root, 'tell', msg)['id']

    now += TTL - 1
    for peer in (sender, {**B, 'busy': False}, C):
        assert not any('awaiting_ack' in m for m in exchange(root, 'pulse', peer)['matches'])
    now += 1
    first = exchange(root, 'pulse', sender)
    by_peer = {match['peer']: match for match in first['matches']}
    waiting = by_peer[to]
    assert waiting['reason'] == 'awaiting_ack'
    assert waiting['awaiting_ack'] == dict(count=1, recipient_busy=False, after_seconds=TTL)
    assert msg['text'] not in str(waiting) and mid not in str(waiting)
    exclusive = [m for m in first['matches'] if m['peer'] != to]
    assert len(exclusive) == 1 and exclusive[0]['reason'] == 'exclusive'
    assert exchange(root, 'sync', sender)['matches'] == first['matches']

    third = exchange(root, 'pulse', {**C, 'paths': ['exclusive.py'], 'busy': True})
    assert not any(m['reason'] == 'awaiting_ack' for m in third['matches'])
    exchange(root, 'pulse', {**B, 'busy': False, 'ack': [mid]})
    assert exchange(root, 'pulse', sender)['matches'] == exclusive


def test_overdue_mail_never_displaces_current_collaborators(office, monkeypatch):
    api, root = office
    exchange = api.coordination.exchange
    now = 6000
    monkeypatch.setattr('praxismesh.coordination.time.time', lambda: now)
    exchange(root, 'pulse', A)
    idle = [dict(session=f'{i+10:032x}', owner=f'{i+100:032x}', busy=False) for i in range(6)]
    for person in idle:
        to = exchange(root, 'pulse', person)['id']
        exchange(root, 'tell', dict(session=A['session'], to=to, text='check', wake=True))
    now += TTL - 1
    for person in idle:
        exchange(root, 'pulse', person)
    sender = {**A, 'paths': ['guide.md', 'api.py']}
    assert 'overdue_mail' not in exchange(root, 'pulse', sender)
    now += 1
    writer = exchange(root, 'sync', {**B, 'operation': dict(action='claim', paths=['guide.md'], mode='shared')})
    reader = exchange(root, 'pulse', {**C, 'paths': ['api.py']})
    result = exchange(root, 'pulse', sender)
    assert [(m['peer'], m['reason']) for m in result['matches'][:2]] == [
        (writer['id'], 'shared'), (reader['id'], 'read')]
    assert result['match_count'] == 8 and len(result['matches']) == 6
    assert result['overdue_mail'] == dict(count=6, recipients=6, idle_recipients=6, hidden_recipients=2)
    assert 'overdue_mail' not in exchange(root, 'pulse', B)
    # An idle recipient starts working on the same file without acknowledging yet.
    returning = {**idle[-1], 'busy': True, 'paths': ['api.py']}
    inbox = exchange(root, 'pulse', returning)['inbox']
    result = exchange(root, 'sync', sender)
    assert result['overdue_mail'] == dict(count=6, recipients=6, idle_recipients=5, hidden_recipients=2)
    reading = [m for m in result['matches'] if m['reason'] == 'read']
    assert len(reading) == 2 and sum('awaiting_ack' in m for m in reading) == 1
    exchange(root, 'pulse', {**returning, 'ack': [inbox[0]['id']]})
    assert exchange(root, 'pulse', sender)['overdue_mail']['count'] == 5


def test_tell_reports_current_presence_without_refreshing_duplicate_wake(office, monkeypatch):
    api, root = office
    exchange = api.coordination.exchange
    now = 6000
    monkeypatch.setattr('praxismesh.coordination.time.time', lambda: now)
    to = exchange(root, 'pulse', {**B, 'busy': False})['id']
    op = dict(action='tell', to=to, text='check', wake=True)
    first = exchange(root, 'sync', {**A, 'operation': op})['operation']
    assert first['recipient_busy'] is False and first['created_at'] == now
    now += TTL - 1
    exchange(root, 'pulse', B)
    exchange(root, 'pulse', A)
    now += 1
    again = exchange(root, 'tell', dict(session=A['session'], to=to, text='check', wake=True))
    assert again == dict(status='queued', id=first['id'], recipient_busy=True, created_at=first['created_at'])
    assert exchange(root, 'pulse', A)['overdue_mail']['count'] == 1
    assert exchange(root, 'status', {})['feedback']['counts']['mail_queued'] == 1


def test_yield_only_notifies_busy_readers_of_yielded_paths(office):
    api, root = office
    exchange = api.coordination.exchange
    yielded_reader = {**B, 'paths': ['part.py'], 'busy': True}
    other_reader = {**C, 'paths': ['keep.py'], 'busy': True}
    idle_reader = {'session': '7' * 32, 'owner': '8' * 32, 'paths': ['part.py'], 'busy': False}
    subscriber = {'session': '9' * 32, 'owner': 'f' * 32, 'interest': 'work', 'busy': True}
    for peer in (yielded_reader, other_reader, idle_reader, subscriber):
        exchange(root, 'pulse', peer)
    claim = exchange(root, 'claim', {
        'owner': A['owner'], 'paths': ['part.py', 'keep.py'], 'topic': 'work', 'note': 'draft'})
    assert claim['status'] == 'claimed'

    result = exchange(root, 'yield', {'owner': A['owner'], 'paths': ['part.py']})
    assert result['status'] == 'yielded'
    delivered = exchange(root, 'pulse', yielded_reader)['inbox']
    message, = delivered
    assert message['sender'] == 'workplace'
    assert message['handoff']['state'] == 'paths_released'
    assert message['handoff']['paths'] == ['part.py']
    assert not exchange(root, 'pulse', other_reader)['inbox']
    assert not exchange(root, 'pulse', idle_reader)['inbox']
    topic_view = exchange(root, 'pulse', subscriber)
    assert not topic_view['inbox']
    assert any(m['claim'] == claim['id'] and m['topic'] == 'work' for m in topic_view['matches'])

    assert exchange(root, 'claim', {'owner': B['owner'], 'paths': ['part.py']})['status'] == 'claimed'
    assert exchange(root, 'claim', {'owner': 'd' * 32, 'paths': ['keep.py']})['status'] == 'conflict'
