"""用真实 Pi、回环假 provider 和临时 PraxisMesh 状态检查写入协调。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from praxismesh.sdk import Platform


@pytest.mark.skipif(not shutil.which("pi"), reason="需要安装 Pi coding agent")
@pytest.mark.parametrize('batch', [False, True])
def test_pi_coordination_blocks_claimed_write_and_releases_free_write(tmp_path, batch):
    project = tmp_path / "project"
    project.mkdir()
    (project / '.git').mkdir()  # Isolate root discovery even with a repo-local TMPDIR.
    data_home = tmp_path / "praxismesh-data"
    platform = Platform(data_home)
    platform.workspaces.attach(project)
    claim = platform.coordination.exchange(
        project,
        "claim",
        {"owner": "a" * 32, "paths": ["busy.txt"], "note": "fixture-busy", "topic": "order-sync-server"},
    )
    assert claim["status"] == "claimed"

    (project / 'api.txt').write_text('contract')
    upstream = {'owner': 'c' * 32}
    assert platform.coordination.exchange(project, 'claim', {**upstream, 'paths': ['api.txt']})['status'] == 'claimed'
    guide = project / 'guide.md'
    guide.write_text('original\n')
    peer = {'session': 'd' * 32, 'owner': 'e' * 32, 'paths': ['guide.md'], 'busy': False}
    other_id = platform.coordination.exchange(project, 'pulse', peer)['id']
    shared = {'owner': peer['owner'], 'paths': ['guide.md'], 'mode': 'shared'}
    assert platform.coordination.exchange(project, 'claim', shared)['status'] == 'claimed'
    waiter = {'session': 'f' * 32, 'owner': 'b' * 32}
    requests = []
    incoming = []
    ack_counts = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            assert self.path.partition('?')[0] == "/v1/messages"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def send(kind, **kwargs):
                data = json.dumps({"type": kind, **kwargs}, separators=(",", ":"))
                self.wfile.write(f"event: {kind}\ndata: {data}\n\n".encode())
                self.wfile.flush()

            turn = len(requests)
            with Platform(data_home) as other:
                counts = other.coordination.exchange(project, 'status', {})['feedback']['counts']
                ack_counts.append(counts.get('mail_acked', 0))
            send(
                "message_start",
                message={
                    "id": "fixture-message",
                    "type": "message",
                    "role": "assistant",
                    "content": [],
                    "model": body["model"],
                    "usage": {"input_tokens": 1, "output_tokens": 0},
                },
            )
            if turn <= 7:
                if turn == 1:
                    with Platform(data_home) as other:
                        exchange = other.coordination.exchange
                        recipient, = [p for p in exchange(project, 'status', {})['peers'] if p['busy']]
                        result = exchange(project, 'tell', {'session': peer['session'], 'to': recipient['id'],
                                                           'text': 'fixture-incoming', 'wake': True})
                        assert result['status'] == 'queued'
                        incoming.append(result['id'])
                    calls = [('workspace_coordination', {'topic': 'order-sync-client'})]
                    calls.extend(('write', {'path': path, 'content': f'fixture-{path}\n'})
                                 for path in ('busy.txt', 'free.txt'))
                    calls.append(('orchestra_sub', {'tasks': [
                        {'mode': 'inspect', 'files': []},
                        {'mode': 'implement', 'files': ['extra.txt']},
                        {'mode': 'implement', 'files': ['busy.txt']},
                    ]} if batch else {'mode': 'implement', 'files': ['busy.txt', 'extra.txt']}))
                    calls.append(('edit', {'path': 'guide.md', 'edits': [{'oldText': 'original', 'newText': 'unread'}]}))
                    calls.extend(('read', {'path': p}) for p in ('guide.md', 'api.txt'))
                    calls.append(('workspace_coordination', {'paths': ['future'], 'note': 'first\nstep'}))
                elif turn == 2:
                    (project / 'future').mkdir()
                    # The anchor still matches: only the observed file version can catch this stale edit.
                    with Platform(data_home) as other:
                        edit = other.coordination.exchange(project, 'begin', shared)
                        guide.write_text('original\npeer change\n')
                        assert other.coordination.exchange(project, 'end', {
                            'owner': peer['owner'], 'ticket': edit['ticket']})['status'] == 'ended'
                    # A repeated attempt is two rejections but only one waiting peer.
                    with Platform(data_home) as other:
                        exchange = other.coordination.exchange
                        recipient, = [p for p in exchange(project, 'status', {})['peers'] if p['busy']]
                        exchange(project, 'pulse', waiter)
                        for _ in range(2):
                            result = exchange(project, 'claim', {'owner': waiter['owner'], 'paths': ['free.txt']})
                            assert result['status'] == 'conflict'
                        # Pi never read busy.txt; the holder keeps its note and lease.
                        assert exchange(project, 'yield', {'owner': 'a' * 32, 'paths': ['busy.txt']})['status'] == 'yielded'
                        second = exchange(project, 'tell', dict(
                            session=peer['session'], to=recipient['id'], text='fixture-piggyback'))
                        assert second['status'] == 'queued'
                        incoming.append(second['id'])
                    calls = [('workspace_coordination', {'note': 'tests pending'}),
                             ('workspace_coordination', {'note': 'tests pending'}),
                             ('edit', {'path': 'guide.md', 'edits': [{'oldText': 'original', 'newText': 'stale'}]}),
                             ('workspace_coordination', {'paths': ['future']}),
                             ('workspace_coordination', {'paths': ['future/child']})]
                elif turn == 3:
                    with Platform(data_home) as other:
                        released = other.coordination.exchange(project, 'release', {**upstream, 'note': 'fixture-final-api'})
                        assert released['status'] == 'released'
                    calls = [('read', {'path': 'guide.md'}),
                             ('workspace_coordination', {'to': other_id, 'text': 'fixture-reply'}),
                             ('workspace_coordination', {'mode': 'yield', 'paths': ['future']}),
                             ('workspace_coordination', {'review': {
                                 'id': incoming[1], 'outcome': 'applied', 'reason': '  '}}),
                             ('workspace_coordination', {'note': 'mixed', 'review': {
                                 'id': incoming[0], 'outcome': 'noted', 'reason': 'mixed'}})]
                elif turn == 4:
                    calls = [('workspace_coordination', {'review': {
                                 'id': incoming[0], 'outcome': 'noted', 'reason': 'fixture is informational'}}),
                             ('edit', {'path': 'guide.md', 'edits': [{'oldText': 'original', 'newText': 'revised'}]}),
                             ('workspace_coordination', {'mode': 'yield', 'paths': ['free.txt']}),
                             ('write', {'path': 'future/child', 'content': 'created'})]
                elif turn == 5:
                    calls = [('workspace_coordination', {'review': {
                                 'id': incoming[0], 'outcome': 'applied', 'reason': 'stale id'}}),
                             ('workspace_coordination', {'review': {
                                 'id': incoming[0], 'outcome': 'noted', 'reason': 'same stale id'}}),
                             ('workspace_coordination', {'review': {
                                 'id': incoming[1], 'outcome': 'applied', 'reason': 'guide contains revised'}}),
                             ('edit', {'path': 'guide.md', 'edits': [{'oldText': 'revised', 'newText': 'again'}]}),
                             ('read', {'path': 'future/child'})]
                elif turn == 6:
                    guide.write_text(guide.read_text() + 'external\n')
                    calls = [('edit', {'path': 'guide.md', 'edits': [{'oldText': 'again', 'newText': 'unsafe'}]}),
                             ('write', {'path': 'future/child', 'content': 'rewritten'}),
                             ('workspace_coordination', {'view': 'full'}),
                             ('workspace_coordination', {'view': 'full', 'note': 'must not change'}),
                             ('workspace_coordination', {'review': {
                                 'id': 'msg_unknown', 'outcome': 'noted', 'reason': 'not a letter'}})]
                else:
                    calls = [('edit', {'path': 'future/child', 'edits': [{'oldText': 'rewritten', 'newText': 'final'}]}),
                             ('workspace_coordination', {}),
                             ('workspace_coordination', {'mode': 'observe', 'paths': ['future/child']}),
                             ('workspace_coordination', {
                                 'mode': 'observe', 'topic': 'order-sync-server',
                                 'note': 'ignored observation note'})]
                for index, (name, inputs) in enumerate(calls):
                    tool_id = f"tool-{turn}-{index}"
                    send(
                        "content_block_start",
                        index=index,
                        content_block={"type": "tool_use", "id": tool_id, "name": name, "input": {}},
                    )
                    send(
                        "content_block_delta",
                        index=index,
                        delta={
                            "type": "input_json_delta",
                            "partial_json": json.dumps(inputs),
                        },
                    )
                    send("content_block_stop", index=index)
            else:
                send("content_block_start", index=0, content_block={"type": "text", "text": ""})
                send(
                    "content_block_delta",
                    index=0,
                    delta={"type": "text_delta", "text": "done"},
                )
                send("content_block_stop", index=0)
            send(
                "message_delta",
                delta={"stop_reason": "tool_use" if turn <= 7 else "end_turn"},
                usage={"output_tokens": 1},
            )
            send("message_stop")

    run = _run_pi(tmp_path, Handler, '--no-session')
    assert run.returncode == 0, (run.stdout, run.stderr)
    assert len(requests) == 8
    # Busy hosts may send a budget alert, never a healthy presence snapshot.
    initial = json.dumps(requests[0]['messages'])
    if 'budgetChange' in initial:
        assert 'sampled_at' in initial and 'blocked\\":false' not in initial
    else:
        assert len(requests[0]['messages']) == 1 and len(requests[0]['messages'][0]['content']) == 1
    assert 'fixture-incoming' in json.dumps(requests[1])
    # Context construction, writes, syncs and even replying must not dismiss a direct message.
    assert ack_counts == [0, 0, 0, 0, 1, 2, 2, 2]

    def reminders(request):
        return [b['text'] for b in request['messages'][-1]['content']
                if isinstance(b, dict) and '待处理直信' in b.get('text', '')]

    assert all(len(reminders(r)) == 1 for r in requests[1:5])
    assert all(mid in reminders(requests[3])[0] for mid in incoming)
    assert incoming[0] not in reminders(requests[4])[0] and incoming[1] in reminders(requests[4])[0]
    assert not any(reminders(r) for r in requests[5:])
    assert str(requests[3]['messages']).count('单传 review，写明核对结果或阻碍') == 2
    for turn, index, remaining in [(5, 0, [incoming[1]]), (5, 1, [incoming[1]]), (6, 4, [])]:
        result, = [b for message in requests[turn]['messages'] for b in message['content']
                   if isinstance(b, dict) and b.get('tool_use_id') == f'tool-{turn}-{index}']
        assert not result.get('is_error') and '勿重试此 ID' in str(result)
        assert '"status":"not_pending"' in str(result) and '"review":' not in str(result)
        assert '"pending":' + json.dumps(remaining) in str(result)
    assert '不是当前待处理直信' not in str(requests)
    _check_coordination(platform, project, requests, other_id, guide, peer, waiter, claim)


def _run_pi(tmp_path, handler, *session, timeout=30):
    project = tmp_path / 'project'
    data_home = tmp_path / 'praxismesh-data'
    provider = tmp_path / "fixture-provider.ts"
    provider.write_text(
        """import type { ExtensionAPI } from \"@earendil-works/pi-coding-agent\";

import { Type } from 'typebox';
import { writeFileSync } from 'node:fs';

export default function fixtureProvider(pi: ExtensionAPI) {
  const item = Type.Object({mode: Type.String(), files: Type.Array(Type.String())});
  pi.registerTool({
    name: 'orchestra_sub', label: 'fixture', description: 'fixture only',
    parameters: Type.Object({tasks: Type.Optional(Type.Array(item)), ...Type.Partial(item).properties}),
    async execute() {
      writeFileSync('unexpected-dispatch', 'called');
      return {content: [{type: 'text', text: 'unexpected'}], details: {}};
    },
  });
  pi.registerProvider(\"fixture\", {
    baseUrl: process.env.FIXTURE_URL!,
    api: \"anthropic-messages\",
    apiKey: \"fixture\",
    models: [{
      id: \"fixture-model\", name: \"Fixture model\", reasoning: true, input: [\"text\"],
      contextWindow: 128000, maxTokens: 4096,
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
    }],
  });
}
""",
        encoding="utf-8",
    )
    repo = Path(__file__).resolve().parents[1]
    coordination = repo / "examples/pi/coordination.ts"

    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            env = {
                "HOME": str(tmp_path),
                "PATH": os.environ["PATH"],
                "PI_OFFLINE": "1",
                "PRAXISMESH_BIN": str(repo / "scripts/praxismesh"),
                "PRAXISMESH_DATA_HOME": str(data_home),
                "FIXTURE_URL": f"http://127.0.0.1:{server.server_port}",
                "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost",
            }
            return subprocess.run(
                [
                    "pi",
                    "--mode",
                    "json",
                    "--no-extensions",
                    "--no-context-files",
                    *session,
                    "--provider",
                    "fixture",
                    "--model",
                    "fixture-model",
                    "-e",
                    str(provider.resolve()),
                    "-e",
                    str(coordination),
                    "-p",
                    "Write busy.txt and free.txt with the built-in write tool, then finish.",
                ],
                cwd=project,
                env=env,
                text=True,
                capture_output=True,
                timeout=timeout,
                stdin=subprocess.DEVNULL,
            )
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.skipif(not shutil.which('pi'), reason='需要安装 Pi coding agent')
def test_pi_mail_during_bash_survives_provider_failure_and_resume(tmp_path):
    project = tmp_path / 'project'
    (project / '.git').mkdir(parents=True)
    home = tmp_path / 'praxismesh-data'
    sender = dict(session='a' * 32, owner='b' * 32, busy=False)
    with Platform(home) as p:
        p.workspaces.attach(project)
        p.coordination.exchange(project, 'pulse', sender)
    requests = []
    incoming = []
    heartbeat = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append(body['messages'][-1])
            if len(requests) not in (1, 3):
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(b'{"type":"error","error":{"type":"invalid_request_error","message":"fixture-failure"}}')
                return
            if len(requests) == 1:
                with Platform(home) as p:
                    exchange = p.coordination.exchange
                    # Stall the first provider response. No tools or new context hooks can run;
                    # only the host timer can advance the unified sync count here.
                    status = exchange(project, 'status', {})
                    recipient, = [r for r in status['peers'] if r['busy']]
                    baseline = status['feedback']['counts']['syncs']
                    deadline = time.monotonic() + 40
                    while time.monotonic() < deadline:
                        time.sleep(0.25)
                        if exchange(project, 'status', {})['feedback']['counts']['syncs'] > baseline:
                            heartbeat.append(True)
                            break
                    # A letter just AFTER that tick must reach the request following plain bash.
                    result = exchange(project, 'tell', dict(session=sender['session'], to=recipient['id'],
                                                            text='fixture-no-poll'))
                    assert result['status'] == 'queued'
                    incoming.append(result['id'])
                name, inputs = 'bash', {'command': 'pwd'}
            else:
                name, inputs = 'workspace_coordination', {'review': {
                    'id': incoming[0], 'outcome': 'noted', 'reason': 'recovered after failure'}}
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()

            def send(kind, **fields):
                data = json.dumps(dict(type=kind, **fields))
                self.wfile.write(f'event: {kind}\ndata: {data}\n\n'.encode())

            send('message_start', message=dict(id='m', type='message', role='assistant', content=[],
                                               model=body['model'], usage=dict(input_tokens=1, output_tokens=0)))
            send('content_block_start', index=0, content_block=dict(type='tool_use', id=f'b{len(requests)}',
                                                                    name=name, input={}))
            send('content_block_delta', index=0, delta=dict(type='input_json_delta', partial_json=json.dumps(inputs)))
            send('content_block_stop', index=0)
            send('message_delta', delta=dict(stop_reason='tool_use'), usage=dict(output_tokens=1))
            send('message_stop')

    for expected in (2, 4):
        run = _run_pi(tmp_path, Handler, '--session-id', 'mail-recovery', timeout=55)
        assert heartbeat, 'no unified sync while waiting on provider'
        assert 'fixture-failure' in run.stdout + run.stderr, run.stderr
        assert len(requests) == expected
    for message in requests[1:3]:
        assert 'fixture-no-poll' in str(message) and '待处理直信' in str(message)
    assert '宿主定时同步' not in str(requests) and '"periodic":' not in str(requests)
    assert '"pending":["' + incoming[0] + '"]' in str(requests[1])
    assert 'recovered after failure' in str(requests[-1]) and '待处理直信' not in str(requests[-1])
    with Platform(home) as p:
        counts = p.coordination.exchange(project, 'status', {})['feedback']['counts']
        assert counts.get('mail_acked', 0) == 0 and counts['mail_discarded'] == 1


def _check_coordination(platform, project, requests, other_id, guide, peer, waiter, claim):
    # Pi learns about the sibling claim before reading or trying to write its file.
    initial, = [block for message in requests[1]['messages'] for block in message['content']
                if isinstance(block, dict) and block.get('tool_use_id') == 'tool-1-0']
    assert '"reason":"related_topic"' in str(initial) and '"topic_prefix":"order-sync"' in str(initial)
    assert other_id in json.dumps(requests[1])
    # No manual note or release: a matching peer's short edit window alone changes the next callback.
    assert '"closed_windows":[0]' in str(requests[1])
    assert '"closed_windows":[1]' in str(requests[2])
    tool_reply, = [block for message in requests[2]['messages'] for block in message['content']
                   if isinstance(block, dict) and block.get('tool_use_id') == 'tool-2-0']
    assert 'fixture-piggyback' in str(tool_reply) and 'renewed' in str(tool_reply)
    assert not any(f'"{field}":' in str(tool_reply) for field in ('peers', 'active', 'recent', 'observation', 'feedback'))
    assert '"waiting_on":{"paths":["free.txt"],"topic":false}' in str(tool_reply)
    assert 'paths_released' in str(tool_reply) and claim['id'] in str(tool_reply)
    # A handoff and a direct letter arrive together. Only the latter exposes a review ID.
    assert '"sender":"workplace"' in str(tool_reply)
    assert str(tool_reply).count('"id":"msg_') == str(tool_reply).count('"sender":"peer_') == 2
    assert str(requests[2]).count('paths_released') == 1
    repeated, = [block for message in requests[2]['messages'] for block in message['content']
                 if isinstance(block, dict) and block.get('tool_use_id') == 'tool-2-1']
    assert 'renewed' in str(repeated) and 'tests pending' in str(repeated)
    assert '"matches":' not in str(repeated) and '"inbox":' not in str(repeated)
    assert len(str(repeated)) * 2 < len(str(tool_reply))
    assert str(requests[2]).count('fixture-piggyback') == 1
    assert 'fixture-final-api' not in str(requests[2])
    assert 'fixture-final-api' in str(requests[3]) and 'exclusive_read' in str(requests[3])
    assert guide.read_text() == 'again\npeer change\nexternal\n'
    assert (project / 'future/child').read_text() == 'final'
    assert '共享编辑前需在本轮先用 read' in str(requests[1])
    assert 'first step' in str(requests[1])
    assert '只接受具体文件' in str(requests[2]) and '文件与目录' in str(requests[2])
    assert '协调请求未确认' not in str(requests[2]) and 'yielded' in str(requests[3])
    for turn in (2, 6):
        assert any('读取后已变化' in str(block) and block.get('is_error')
                   for message in requests[turn]['messages'] for block in message['content']
                   if isinstance(block, dict) and block.get('tool_use_id', '').startswith(f'tool-{turn}-'))
    reply, = platform.coordination.exchange(project, 'pulse', peer)['inbox']
    assert reply['text'] == 'fixture-reply'
    receipt, = [block for message in requests[3]['messages'] for block in message['content']
                if isinstance(block, dict) and block.get('tool_use_id') == 'tool-3-1']
    assert reply['id'] in str(receipt) and '"recipient_busy":false' in str(receipt)
    assert '"contentions":2' in str(tool_reply)
    assert '"waiting_on":' not in str(requests[2]['messages'][-1])  # exact match already in tool result
    assert '有同事申请过当前范围' in str(requests[2]['messages'][-1])
    assert '有同事申请过当前范围' not in str(requests[4]['messages'][-1])
    assert '次冲突' not in str(requests)
    assert all(request["model"] == "fixture-model" for request in requests)
    assert 'fixture-busy' not in str(requests[0]) and '"activeCount":' not in str(requests[0])
    assert '"online":' not in str(requests[0]['messages'])
    assert 'fixture-busy' in str(initial)  # surfaced on related topic, not broadcast
    assert '单传 view=full' in str(requests[6]['messages'][-1])
    blocks = {b['tool_use_id']: b for m in requests[-1]['messages'] for b in m['content']
              if isinstance(b, dict) and 'tool_use_id' in b}
    replies = {key: str(block) for key, block in blocks.items()}
    for field in ('peers', 'active', 'recent', 'feedback', 'resources'):
        assert f'"{field}":' in replies['tool-6-2'] and f'"{field}":' not in replies['tool-7-1']
    assert 'sampled_at' in replies['tool-7-1'] and 'online' in replies['tool-7-1']
    assert len(replies['tool-7-1']) * 2 < len(replies['tool-6-2'])
    assert '"status":"ok"' in replies['tool-7-2']
    assert all(f'"{k}":' not in replies['tool-7-2'] for k in ('online', 'observation', 'active_count'))
    # The exact subscription replaces the related-topic match without changing the handoff note below.
    observed = replies['tool-7-3']
    assert not blocks['tool-7-3'].get('is_error') and '"status":"ok"' in observed
    assert '"reason":"topic"' in observed and 'fixture-busy' in observed
    assert 'ignored observation note' not in observed
    assert 'conflict' in replies['tool-1-3'] and 'busy.txt' in replies['tool-1-3']
    assert not (project / 'unexpected-dispatch').exists()
    assert not (project / "busy.txt").exists()
    assert (project / "free.txt").read_text(encoding="utf-8") == "fixture-free.txt\n"

    handover, = platform.coordination.exchange(project, 'pulse', waiter)['inbox']
    assert handover['handoff']['reason'] == 'contention' and handover['handoff']['paths'] == ['free.txt']
    platform.coordination.exchange(project, 'pulse', {**waiter, 'ack': [handover['id']]})
    platform.coordination.exchange(project, 'leave', {'session': waiter['session']})
    status = platform.coordination.exchange(project, "status", {})
    platform.close()
    assert sorted(item['paths'] for item in status['active']) == [[], ['guide.md']]
    busy, = [item for item in status['active'] if item['id'] == claim['id']]
    assert busy['note'] == 'fixture-busy' and busy['contentions'] == 2
    counts = status['feedback']['counts']
    assert counts['mail_acked'] == 2 and counts['mail_queued'] == 3 and counts['syncs'] > 0
    assert counts['shared_ends'] == counts['shared_begins'] == 6
    assert counts['handoff_queued'] == counts['handoff_acked'] == 3
    assert counts['contention_handoffs'] == 2
    assert 'yielded' in str(requests[4]) and counts['yielded_files'] == 3
    handoff, = [item for item in status['recent'] if 'guide.md' in item['paths']]
    assert handoff['paths'] == ['future/child', 'guide.md'] and handoff['state'] == 'released'
    assert handoff['shared'] == ['guide.md'] and len(status['peers']) == 1
    assert handoff['note'] == 'tests pending' and handoff['contentions'] == 2
