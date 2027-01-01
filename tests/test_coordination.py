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


def test_sync_events_keeps_atomic_outcomes_without_building_a_snapshot(project, monkeypatch):
    api, _, root = project
    exchange = api.coordination.exchange
    client = dict(session=A, owner=B)
    other = dict(session=C, owner='d' * 32, view='events')
    claim = dict(action='claim', paths=['x'], note='peer note')
    full = exchange(root, 'sync', dict(client, operation=claim))
    cid = full['lease']['id']
    assert 'events' in full['views'] and full['active'][0]['id'] == cid
    with pytest.raises(ValueError, match='sync.view'):
        exchange(root, 'sync', dict(client, view='unknown', operation=dict(action='release')))

    def unexpected(*args, **kwargs):
        pytest.fail('event view must not build a global snapshot')

    monkeypatch.setattr('praxismesh.coordination._snapshot', unexpected)
    monkeypatch.setattr('praxismesh.workplace_resources.observe', lambda: dict(
        status='fresh', sampled_at=123, resources={'cpu': {}, 'budget': {'blocked': False, 'exhausted': ['cpu']}}))
    recipient = exchange(root, 'sync', other)
    event = dict(client, view='events')
    sent = exchange(root, 'sync', dict(event, operation=dict(action='tell', to=recipient['id'], text='hello')))
    assert sent['lease'] == full['lease'] and sent['operation']['recipient_busy']
    conflict = exchange(root, 'sync', dict(other, paths=['x'], operation=claim))
    assert conflict['status'] == 'conflict' and conflict['operation']['conflicts'][0]['id'] == cid
    assert conflict['matches'][0]['peer'] == full['id'] and conflict['active_count'] == 1
    assert conflict['inbox'][0]['id'] == sent['operation']['id']
    assert not {'active', 'recent', 'feedback', 'peers', 'workspace_id'} & conflict.keys()
    assert conflict['observation']['resources'] == {'budget': {'blocked': False, 'exhausted': ['cpu']}}
    assert exchange(root, 'sync', event)['matches'][0]['waiting_on']['paths'] == ['x']
    exchange(root, 'sync', dict(event, operation=dict(action='release')))
    final = exchange(root, 'sync', dict(other, watch=[cid], ack=[sent['operation']['id']]))
    assert final['watched'][0]['state'] == 'released' and final['active_count'] == 0
    assert [m['sender'] for m in final['inbox']] == ['workplace']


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


def test_partial_handoff_preserves_live_edit_ticket_and_rolls_back_invalid_sets(project):
    api, _, root = project
    exchange = api.coordination.exchange
    spec = {'owner': A, 'mode': 'shared'}
    exchange(root, 'claim', {**spec, 'paths': ['a.md', 'b.md']})
    ticket = exchange(root, 'begin', {**spec, 'paths': ['b.md']})['ticket']
    for paths in ([], ['a.md', 'missing'], ['a.md', 'b.md']):
        with pytest.raises(ValueError):
            exchange(root, 'yield', {'owner': A, 'paths': paths})
    assert exchange(root, 'status', {})['active'][0]['shared'] == ['a.md', 'b.md']
    assert exchange(root, 'yield', {'owner': A, 'paths': ['a.md']})['status'] == 'yielded'
    assert exchange(root, 'claim', {'owner': B, 'paths': ['a.md']})['status'] == 'claimed'
    assert exchange(root, 'end', {'owner': A, 'ticket': ticket})['status'] == 'ended'


def test_yield_allows_claimed_path_that_became_directory_without_touching_other_claims(project):
    api, _, root = project
    exchange = api.coordination.exchange

    assert exchange(root, 'claim', {'owner': A, 'paths': ['future', 'Makefile']})['status'] == 'claimed'
    assert exchange(root, 'claim', {'owner': B, 'paths': ['kept']})['status'] == 'claimed'
    with pytest.raises(ValueError):
        exchange(root, 'claim', {'owner': C, 'paths': ['not-created/']})
    (root / 'future').mkdir()
    for action in ('claim', 'begin'):
        with pytest.raises(ValueError, match='只接受具体文件'):
            exchange(root, action, {'owner': A, 'paths': ['future']})
    with pytest.raises(ValueError, match='本轮仍持有'):
        exchange(root, 'yield', {'owner': B, 'paths': ['future']})
    with pytest.raises(ValueError, match='同一文件不能同时用作目录'):
        exchange(root, 'claim', {'owner': A, 'paths': ['future/child']})
    with pytest.raises(ValueError):
        exchange(root, 'yield', {'owner': A, 'paths': ['future/child']})
    assert exchange(root, 'yield', {'owner': A, 'paths': ['future']})['status'] == 'yielded'
    assert exchange(root, 'claim', {'owner': A, 'paths': ['future/child']})['status'] == 'claimed'
    assert exchange(root, 'claim', {'owner': B, 'paths': ['Makefile']})['status'] == 'conflict'

    exchange(root, 'claim', {'owner': C, 'mode': 'shared', 'paths': ['editing']})
    ticket = exchange(root, 'begin', {'owner': C, 'mode': 'shared',
                                      'paths': ['editing']})['ticket']
    (root / 'editing').mkdir()
    with pytest.raises(ValueError):
        exchange(root, 'yield', {'owner': C, 'paths': ['editing']})
    assert exchange(root, 'end', {'owner': C, 'ticket': ticket})['status'] == 'ended'


def test_full_sync_still_delivers_mail_and_yield_makes_room_without_losing_lease(project):
    api, _, root = project
    exchange = api.coordination.exchange

    def sync(action, paths):
        return exchange(root, 'sync', {'session': C, 'owner': A, 'busy': False,
                                       'operation': {'action': action, 'paths': paths}})

    first = sync('claim', [f'p{i}' for i in range(128)])
    exchange(root, 'pulse', {'session': B, 'owner': 'd' * 32, 'busy': False})
    exchange(root, 'tell', {'session': B, 'to': first['id'], 'text': 'handoff?'})
    full = sync('begin', ['next'])
    assert full['status'] == 'full' and full['operation']['reason'] == 'claim_capacity'
    assert full['operation']['required'] == 129 and full['inbox'][0]['text'] == 'handoff?'
    assert full['lease']['file_count'] == full['lease']['file_limit'] == 128
    assert full['feedback']['counts']['claim_full'] == 1
    yielded = sync('yield', ['p1'])
    assert yielded['lease']['file_count'] == 127 and yielded['feedback']['counts']['yielded_files'] == 1
    resumed = sync('claim', ['next'])
    assert resumed['status'] == 'claimed' and resumed['lease'] == first['lease']
    assert exchange(root, 'claim', {'owner': B, 'paths': ['p0']})['status'] == 'conflict'
    assert exchange(root, 'claim', {'owner': B, 'paths': ['p1']})['status'] == 'claimed'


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
