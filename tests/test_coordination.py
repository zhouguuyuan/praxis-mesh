"""Independent local clients sharing only the platform database."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier

import pytest

from praxismesh.coordination import RECENT, TTL
from praxismesh.sdk import Platform

A, B, C = ('a' * 32, 'b' * 32, 'c' * 32)


@pytest.fixture
def project(tmp_path):
    root = tmp_path / 'project'
    (root / '.git').mkdir(parents=True)
    (root / 'src').mkdir()
    with Platform(tmp_path / 'data') as api:
        ws = api.workspaces.attach(root)
        yield api, ws, root


def test_concurrent_same_file_has_one_winner_and_no_partial_reservations(project):
    api, ws, root = project
    count = 12
    start = Barrier(count, timeout=10)

    def compete(n):
        with Platform(api.store.home) as client:
            start.wait()
            return client.coordination.exchange(root, 'claim', {
                'owner': f'{n:032x}', 'paths': ['shared', f'independent-{n}'], 'note': f'part {n}'})

    with ThreadPoolExecutor(count) as pool:
        replies = list(pool.map(compete, range(count)))
    winner, = [i for i, r in enumerate(replies) if r['status'] == 'claimed']
    for i, response in enumerate(replies):
        if i != winner:
            assert response['status'] == 'conflict'
            assert response['conflicts'][0]['id'] == replies[winner]['id']
            assert response['conflicts'][0]['paths'] == ['shared']
    exchange = api.coordination.exchange
    assert exchange(root, 'renew', {'owner': f'{winner:032x}'})['contentions'] == count - 1
    assert exchange(root, 'claim', {'owner': A, 'paths': [f'independent-{i}' for i in range(count) if i != winner]})['status'] == 'claimed'
    assert api.tasks.list(ws.id) == []


def test_topic_and_canonical_paths_are_atomic_and_workspace_local(project, tmp_path):
    api, ws, root = project
    exchange = api.coordination.exchange
    other = tmp_path / 'other'
    other.mkdir()
    with pytest.raises(ValueError, match='attach'):
        exchange(other, 'status', {})
    assert len(api.workspaces.list()) == 1
    api.workspaces.attach(other)
    (root / 'link').symlink_to('src')
    spec = {'owner': A, 'paths': ['link/new.py'], 'topic': ' Ticket-3 ', 'note': 'draft'}
    first = exchange(root, 'claim', spec)
    assert exchange(other, 'claim', {**spec, 'owner': B})['status'] == 'claimed'
    assert exchange(root / 'src', 'claim', {'owner': B, 'paths': ['new.py']})['status'] == 'conflict'
    topic_conflict = exchange(root, 'claim', {'owner': B, 'topic': 'ticket-3'})
    assert topic_conflict['status'] == 'conflict' and topic_conflict['conflicts'][0]['paths'] == []
    assert exchange(root, 'claim', {'owner': B, 'paths': ['missing/file']})['status'] == 'claimed'
    assert exchange(root, 'claim', {'owner': A, 'paths': ['missing', 'free'], 'note': 'lost'})['status'] == 'conflict'
    assert exchange(root, 'claim', {'owner': C, 'paths': ['free']})['status'] == 'claimed'
    assert exchange(root, 'claim', {'owner': A, 'paths': ['second']})['id'] == first['id']
    previous = api.store.events(ws.id)
    assert exchange(root, 'claim', spec)['id'] == first['id']
    assert api.store.events(ws.id) == previous  # same-scope preflights do not spam the event stream
    view = exchange(root, 'status', {})
    item, = [r for r in view['active'] if r['id'] == first['id']]
    assert item['topic'] == 'ticket-3' and item['paths'] == ['second', 'src/new.py'] and item['note'] == 'draft'
    assert A not in json.dumps(view) and 'lost' not in json.dumps(view)
    with pytest.raises(ValueError):
        api.workspaces.set_status(ws.id, 'idle')
    assert not api.workspaces.maintain(idle_after=0)


def test_renew_expire_handoff_and_stale_owner(project, monkeypatch):
    api, ws, root = project
    now = ws.created_at
    monkeypatch.setattr('praxismesh.coordination.time.time', lambda: now)
    exchange = api.coordination.exchange
    exchange(root, 'claim', {'owner': A, 'paths': ['a']})
    now += TTL - 1
    assert exchange(root, 'renew', {'owner': A, 'note': 'checking'})['status'] == 'renewed'
    now += 1
    assert exchange(root, 'claim', {'owner': B, 'paths': ['a']})['status'] == 'conflict'
    now += TTL - 1
    assert exchange(root, 'claim', {'owner': B, 'paths': ['a']})['status'] == 'claimed'
    for action in ('renew', 'release'):
        assert exchange(root, action, {'owner': A})['status'] == 'expired'
    assert exchange(root, 'status', {})['recent'][0]['state'] == 'expired'
    now += 1
    assert exchange(root, 'release', {'owner': B, 'note': 'tests pending'})['status'] == 'released'
    view = exchange(root, 'status', {})
    assert not view['active'] and view['recent'][0]['note'] == 'tests pending'
    now += RECENT
    assert not exchange(root, 'status', {})['recent']
    assert api.workspaces.set_status(ws.id, 'idle').status == 'idle'


def test_reject_external_and_unsafe_inputs(project, tmp_path):
    api, ws, root = project
    exchange = api.coordination.exchange
    (root / 'outside').symlink_to(tmp_path)
    for path in ('outside/private', '../x', '.git/config', 'src', 'a/*', 'x\ny'):
        with pytest.raises(ValueError):
            exchange(root, 'claim', {'owner': A, 'paths': [path]})
    for payload in ({'owner': A}, {'owner': A, 'topic': 'a', 'note': 'x' * 241},
                    {'owner': 'bad', 'topic': 'x'}, {'owner': A, 'topic': 'x', 'execution_id': 'x'}):
        with pytest.raises(ValueError):
            exchange(root, 'claim', payload)
    assert not exchange(root, 'status', {})['active']
    api.workspaces.configure(ws.id, kind='external')
    with pytest.raises(ValueError):
        exchange(root, 'claim', {'owner': A, 'topic': 'x'})
