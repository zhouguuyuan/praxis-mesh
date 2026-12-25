"""原生 MCP 并行请求必须逐 ID 配对，前端仍负责执行与审批。"""
import asyncio
import sys

import pytest

from test_claude_bridge import WORKER, body, client_for, make_app
from test_claude_tool_search_continuation import response_payload


# 先连好所有 socket，一起发出调用，再按原顺序读各自的回复。
BURST = '''peers=[]
 for index in range(COUNT):
  s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM); s.connect(path)
  params={'name':first_tool,'arguments':{'file_path':str(index)}}
  peers.append((s,json.dumps({'jsonrpc':'2.0','id':index,'method':'tools/call','params':params}).encode()+b'\\n'))
 for s,data in peers: s.sendall(data)
 replies=[]
 for s,_ in peers:
  with s.makefile('rb') as f: replies.append(json.loads(f.readline())['result']['content'][0]['text'])
  s.close()
 assert replies==['reply-'+str(i) for i in range(COUNT)]
 result={'result':replies}'''


def make_parallel_app(tmp_path, monkeypatch, count=2):
    app = make_app(tmp_path, monkeypatch, native_only=True)
    worker = WORKER.replace("result=rpc('tools/call',{'name':first_tool,'arguments':{'file_path':'input.txt'}})",
                            BURST.replace('COUNT', str(count)))
    (tmp_path / 'claude').write_text(worker.replace('#!PYTHON', '#!' + sys.executable))
    return app


def replies(calls):
    return [{'type': 'tool_result', 'tool_use_id': call['id'],
             'content': 'reply-' + call['input']['file_path']} for call in reversed(calls)]


@pytest.mark.parametrize('boundary', [
    {'type': 'text', 'text': '下一段'},
    {'type': 'error', 'error': {'code': 'native_tool_disconnected'}},
    {'type': 'tool', 'name': 'web_search'},
    {'type': 'tool', 'name': 'Read', 'usage': {'input_tokens': 9}},
])
def test_batch_leaves_next_event_for_prefetch(boundary):
    from types import SimpleNamespace
    from orchestra.claude_bridge import ClaudeBridgeSession

    async def scenario():
        session = ClaudeBridgeSession(SimpleNamespace(model='synthetic'))
        first = {'type': 'tool', 'id': 'a', 'name': 'Read'}
        later = {**first, 'id': 'b'}
        definitions = {'Read': {'name': 'Read'}, 'web_search': {'type': 'web_search_20250305'}}
        try:
            if boundary['type'] == 'text':
                await session._queue.text(boundary['text'])
            else:
                session._queue.put_nowait(boundary)
            session._queue.put_nowait(later)
            assert await session.client_calls(first, definitions) == [first]
            result = await session.prefetch()
            if boundary['type'] == 'error':
                assert result == boundary
            else:
                assert result['type'] == 'ready' and await session.event() == boundary
            assert await session.event() == later
        finally:
            await session.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('stream', [False, True])
@pytest.mark.parametrize('serial', [False, True])
def test_parallel_calls_keep_independent_results(tmp_path, monkeypatch, stream, serial):
    async def scenario():
        app = make_parallel_app(tmp_path, monkeypatch)
        gw = app.state.gateway
        # 固定“两个调用都已到达”的前提，不依赖测试机的进程调度或 socket 到达顺序。
        from orchestra.claude_bridge import ClaudeBridgeSession
        collect = ClaudeBridgeSession.client_calls

        async def both_ready(session, first, definitions):
            if not seen:
                async with asyncio.timeout(3):
                    while len(session._waiters) < 2:
                        await asyncio.sleep(0)
            return await collect(session, first, definitions)

        monkeypatch.setattr(ClaudeBridgeSession, 'client_calls', both_ready)
        request = body(stream)
        if serial:
            request['tool_choice'] = {'type': 'auto', 'disable_parallel_tool_use': True}
        try:
            async with client_for(app) as client:
                seen = set()
                session = None
                for _ in range(2 if serial else 1):
                    response = await client.post('/v1/messages', json=request)
                    assert response.status_code == 200, response.text
                    blocks = response_payload(response)['content']
                    calls = [b for b in blocks if b['type'] == 'tool_use']
                    assert len(calls) == (1 if serial else 2)
                    session, = gw.native_messages.sessions.values()
                    assert session.pending == {call['id'] for call in calls}
                    assert len(session.pending) == len(calls) and not session.lock.locked()
                    seen.update(call['input']['file_path'] for call in calls)
                    request['messages'].append({'role': 'assistant', 'content': blocks})
                    results = replies(calls)
                    if not serial:
                        incomplete = [*request['messages'], {'role': 'user', 'content': results[:1]}]
                        rejected = await client.post('/v1/messages', json={**request, 'messages': incomplete})
                        assert rejected.status_code == 400
                        assert rejected.json()['error']['type'] == 'invalid_tool_result'
                        assert len(session.pending) == 2 and session.process.returncode is None
                    request['messages'].append({'role': 'user', 'content': results})
                assert seen == {'0', '1'}
                last = await client.post('/v1/messages', json={**request, 'stream': False})
                assert last.status_code == 200, last.text
                assert last.json()['stop_reason'] == 'end_turn'
                assert session is not None and session.process.returncode == 0 and not gw.native_messages.sessions
        finally:
            await gw.aclose()
    asyncio.run(scenario())
