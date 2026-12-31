"""Regression coverage for contention waiting and partial handoffs."""

import pytest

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


def test_sync_contention_tracks_only_blocking_paths_and_replays_handoff(office):
    api, root = office
    exchange = api.coordination.exchange

    def sync(identity, **payload):
        return exchange(root, 'sync', {**identity, **payload})

    held = sync(A, operation=dict(action='claim', paths=['x', 'y']))
    request = dict(action='claim', paths=['x', 'free'])
    first = sync(B, operation=request)
    assert first['status'] == 'conflict'
    contention, = exchange(root, 'pulse', A)['matches']
    assert contention['peer'] == first['id']
    assert contention['reason'] == 'contention'
    assert contention['waiting_on'] == {'paths': ['x'], 'topic': False}
    assert sync(B, operation=request)['status'] == 'conflict'
    assert sync(A, operation=dict(action='renew'))['matches'] == [contention]
    assert not sync(C)['matches']

    exchange(root, 'yield', {'owner': A['owner'], 'paths': ['y']})
    assert not exchange(root, 'pulse', B)['inbox']

    exchange(root, 'yield', {'owner': A['owner'], 'paths': ['x']})
    handoff, = exchange(root, 'pulse', B)['inbox']
    assert handoff['handoff'] == {
        'reason': 'contention', 'state': 'paths_released', 'paths': ['x'],
        'claim': held['lease']['id'], 'note': '', 'topic': ''}
    assert handoff['wake'] is False
    assert sync(B)['inbox'] == [handoff]
    assert not sync(A)['matches']

    assert exchange(root, 'claim', {'owner': C['owner'], 'paths': ['x']})['status'] == 'claimed'
    replay = sync(B, ack=[handoff['id']], operation=request)
    assert replay['status'] == 'conflict'
    assert not replay['inbox']
    assert not exchange(root, 'pulse', B)['inbox']


def test_legacy_pulse_claim_keeps_topic_waiting_after_path_yield(office):
    api, root = office
    exchange = api.coordination.exchange

    exchange(root, 'pulse', {**A, 'paths': ['x'], 'interest': 'work', 'busy': True})
    assert exchange(root, 'claim', {
        'owner': A['owner'], 'paths': ['x'], 'topic': 'work'})['status'] == 'claimed'
    b_pulse = exchange(root, 'pulse', B)
    conflict = exchange(root, 'claim', {
        'owner': B['owner'], 'paths': ['x'], 'topic': 'work'})
    assert conflict['status'] == 'conflict'

    match, = [m for m in exchange(root, 'pulse', A)['matches'] if m['peer'] == b_pulse['id']]
    assert match['reason'] == 'contention'
    assert match['waiting_on'] == {'paths': ['x'], 'topic': True}

    exchange(root, 'yield', {'owner': A['owner'], 'paths': ['x']})
    path_msg, = exchange(root, 'pulse', B)['inbox']
    assert path_msg['handoff']['reason'] == 'contention'
    assert path_msg['handoff']['state'] == 'paths_released'
    assert path_msg['handoff']['paths'] == ['x']
    assert path_msg['wake'] is False

    remaining, = [m for m in exchange(root, 'pulse', A)['matches'] if m['peer'] == b_pulse['id']]
    assert remaining['waiting_on']['topic'] is True
    assert remaining['waiting_on']['paths'] == []

    # An explicit subscription in addition to a real conflict must not double-send.
    exchange(root, 'pulse', {**B, 'ack': [path_msg['id']], 'interest': 'work'})
    assert exchange(root, 'release', {'owner': A['owner']})['status'] == 'released'
    topic_msg, = exchange(root, 'pulse', B)['inbox']
    assert topic_msg['handoff']['reason'] == 'contention'
    assert topic_msg['handoff']['topic'] == 'work'


@pytest.mark.parametrize('finish', ['switch', 'idle', 'leave', 'release'])
def test_wait_does_not_survive_waiter_turn(office, finish):
    api, root = office
    exchange = api.coordination.exchange
    exchange(root, 'sync', {**A, 'operation': dict(action='claim', paths=['x'])})
    exchange(root, 'sync', {**B, 'operation': dict(action='claim', paths=['other'])})
    assert exchange(root, 'claim', dict(owner=B['owner'], paths=['x']))['status'] == 'conflict'
    assert exchange(root, 'pulse', A)['matches'][0]['reason'] == 'contention'
    next_turn = B
    if finish == 'switch':
        next_turn = {**B, 'owner': 'd' * 32}
    elif finish == 'idle':
        exchange(root, 'pulse', {**B, 'busy': False})
    elif finish == 'leave':
        exchange(root, 'leave', dict(session=B['session']))
    else:
        exchange(root, 'release', dict(owner=B['owner']))
    exchange(root, 'pulse', next_turn)
    assert not exchange(root, 'pulse', A)['matches']
    exchange(root, 'release', dict(owner=A['owner']))
    assert not exchange(root, 'pulse', next_turn)['inbox']


def test_handoff_reaches_waiters_beyond_match_limit_and_does_not_repeat(office):
    api, root = office
    exchange = api.coordination.exchange
    op = dict(action='claim', paths=['x'])
    exchange(root, 'sync', {**A, 'operation': op})
    peers = [dict(session=f'{i+20:032x}', owner=f'{i+40:032x}') for i in range(8)]
    for peer in peers:
        assert exchange(root, 'sync', {**peer, 'operation': op})['status'] == 'conflict'
    view = exchange(root, 'pulse', A)
    assert len(view['matches']) == 6 and view['match_count'] == 8
    exchange(root, 'yield', dict(owner=A['owner'], paths=['x']))
    exchange(root, 'sync', {**A, 'operation': op})
    exchange(root, 'release', dict(owner=A['owner']))
    for peer in peers:
        letter, = exchange(root, 'pulse', peer)['inbox']
        assert letter['handoff']['state'] == 'paths_released'
    counts = exchange(root, 'status', {})['feedback']['counts']
    assert counts['contention_handoffs'] == counts['handoff_queued'] == 8


def test_shared_window_contention_is_not_a_release_dependency(office):
    api, root = office
    exchange = api.coordination.exchange
    op = dict(action='begin', paths=['guide'], mode='shared')
    opened = exchange(root, 'sync', {**A, 'operation': op})
    assert exchange(root, 'sync', {**B, 'operation': op})['status'] == 'conflict'
    assert not exchange(root, 'pulse', A)['matches']
    exchange(root, 'end', dict(owner=A['owner'], ticket=opened['operation']['ticket']))
    exchange(root, 'release', dict(owner=A['owner']))
    assert not exchange(root, 'pulse', B)['inbox']
