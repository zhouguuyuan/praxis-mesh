"""Ordinary sessions: no roles, prompts, model calls or production data."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier

import pytest

from praxismesh.coordination import TTL
from praxismesh.sdk import Platform


@pytest.fixture
def office(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    monkeypatch.setenv('PRAXISMESH_RESOURCE_STATE_DIR', str(tmp_path / 'resources'))
    with Platform(tmp_path / 'state') as api:
        api.workspaces.attach(root)
        yield api, root


A, B, C = ({'session': str(i) * 32, 'owner': c * 32} for i, c in enumerate('abc'))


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
