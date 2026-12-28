"""用真实 Pi 与回环假网关检查工具往返；不使用用户配置、账号或模型。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from orchestra.pi_executor import parse_pi_events


@pytest.mark.skipif(not shutil.which('pi'), reason='需要安装 Pi coding agent')
@pytest.mark.parametrize('flags', [[], ['-nc'], ['--no-context-files']])
def test_pi_parallel_sub_receipts_and_session_identity(tmp_path, flags):
    requests = []
    batches = [['read $(false)', 'denied', 'broken', 'exit', 'ok'],
               ['unknown-count', 'tool-error', 'unknown-cleanup', 'wrong-alias', 'ok']]

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.path, body))
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()

            def send(kind, **kwargs):
                data = json.dumps(dict(type=kind, **kwargs))
                self.wfile.write(f'event: {kind}\ndata: {data}\n\n'.encode())

            first = len(body['messages']) == 1
            send('message_start', message=dict(id='fixture', type='message', role='assistant',
                 content=[], model=body['model'], usage={'input_tokens': 1, 'output_tokens': 0}))
            if first:
                for i, task in enumerate(batch):
                    send('content_block_start', index=i, content_block=dict(type='tool_use',
                         id=f'sub{i}', name='orchestra_sub', input={}))
                    send('content_block_delta', index=i, delta=dict(type='input_json_delta',
                         partial_json=json.dumps(dict(task=task))))
                    send('content_block_stop', index=i)
            else:
                send('content_block_start', index=0, content_block={'type': 'text', 'text': ''})
                send('content_block_delta', index=0, delta={'type': 'text_delta', 'text': 'done'})
                send('content_block_stop', index=0)
            send('message_delta', delta={'stop_reason': 'tool_use' if first else 'end_turn'},
                 usage={'output_tokens': 1})
            send('message_stop')

    project = tmp_path / 'project'
    project.mkdir()
    (project / 'AGENTS.md').write_text('PROJECT_RULE')
    (project / 'CLAUDE.md').write_text('SECONDARY_RULE')
    agent = tmp_path / '.pi/agent'
    (agent / 'extensions').mkdir(parents=True)
    shutil.copy(Path(__file__).parents[1] / 'examples/pi/orchestra.ts', agent / 'extensions')
    (agent / 'AGENTS.md').write_text('GLOBAL_RULE')
    (agent / 'settings.json').write_text(json.dumps(dict(defaultProvider='orchestra',
        defaultModel='agentos-superior', defaultThinkingLevel='high', retry={'enabled': False, 'provider': {'maxRetries': 0}})))
    cli = tmp_path / '.local/bin/orchestra'
    cli.parent.mkdir(parents=True)
    cli.write_text('''#!/usr/bin/env python3
import json, os, sys, pathlib, time
if sys.argv[1:] == ['url']:
    print(os.environ['FIXTURE_URL'])
    sys.exit()
assert os.environ['ORCHESTRA_HOST'] == 'pi' and os.environ['ORCHESTRA_HOST_CHANNEL'] == 'gateway'
assert os.getenv('ORCHESTRA_PI_NO_CONTEXT_FILES') == os.getenv('EXPECTED_NO_CONTEXT')
task = sys.stdin.read()
assert sys.argv[1:] == ['sub', '--harness', 'pi', '--host-channel', 'gateway', '--cwd', os.getcwd(), '--timeout', '600', '--gateway-url', os.environ['FIXTURE_URL']]
with open('called', 'a') as log:
    print(task, file=log)
for _ in range(80):
    if len(pathlib.Path('called').read_text().splitlines()) == int(os.environ['BATCH_SIZE']):
        break
    time.sleep(.025)
else:
    sys.exit(3)
if task == 'broken':
    print('RAW-MARKER' + chr(133) + chr(8232) + chr(8233), file=sys.stderr)
    print('invalid')
    sys.exit(2)
if task == 'denied':
    print(json.dumps(dict(status='error', permission_denials=['read'], response='RAW-MARKER', error={'code':'permission_denied','message':'RAW-MARKER'})))
    sys.exit(1)
receipt = dict(status='success', native_exit_code=0, native_cli='pi', worker='pi', stop_reason='stop',
      exit_code=0, descendants_at_exit=False, native_protocol='pi-json', provider='orchestra',
      target_id=None, requested_model='agentos-subordinate', requested_alias='agentos-subordinate',
      tool_errors=0, extra='RAW-MARKER', response='content from sub' if task in ('read $(false)', 'ok') else 'RAW-MARKER')
if task == 'unknown-count': del receipt['tool_errors']
if task == 'tool-error': receipt['tool_errors'] = 1
if task == 'unknown-cleanup': del receipt['descendants_at_exit']
if task == 'wrong-alias': receipt['requested_alias'] = 'agentos-superior'
print(json.dumps(receipt))
sys.exit(int(task == 'exit'))
''')
    cli.chmod(0o700)
    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            env = dict(HOME=str(tmp_path), PATH=os.environ['PATH'], PI_OFFLINE='1',
                       FIXTURE_URL=f'http://127.0.0.1:{server.server_port}')
            if flags:
                env['EXPECTED_NO_CONTEXT'] = '1'
            for batch in batches:
                env['BATCH_SIZE'] = str(len(batch))
                run = subprocess.run(['pi', '--mode', 'json', '--no-session', *flags, '-p', 'same first question'], cwd=project,
                                     env=env, text=True, capture_output=True, timeout=20, stdin=subprocess.DEVNULL)
                assert run.returncode == 0 and 'done' in run.stdout, (run.stdout, run.stderr)
                assert sorted((project / 'called').read_text().splitlines()) == sorted(batch)
                events = [json.loads(line) for line in run.stdout.split('\n') if line.startswith('{')]
                if 'broken' in batch:
                    assert '\u0085\u2028\u2029' in run.stdout
                failed = {'sub1', 'sub2', 'sub3'} if 'broken' in batch else {'sub2', 'sub3'}
                receipt, code, _ = parse_pi_events(run.stdout.encode(), '', run.returncode, False,
                                                   'gateway', time.monotonic())
                assert code == 0 and receipt['response'] == 'done' and receipt['tool_errors'] == len(failed)
                # 只移除一条失败事件，保留最终回复和其余并行工具。
                partial = '\n'.join(json.dumps(e) for e in events
                                    if not (e['type'] == 'tool_execution_end' and e['toolCallId'] == 'sub2'))
                receipt, code, _ = parse_pi_events(partial.encode(), '', 0, False, 'gateway', time.monotonic())
                assert code == 1 and receipt['error']['code'] == 'invalid_result'
                ends = {e['toolCallId']: e for e in events if e['type'] == 'tool_execution_end'}
                assert {key for key, end in ends.items() if end['isError']} == failed
                for i, task in enumerate(batch):
                    if task not in ('read $(false)', 'ok'):
                        assert 'RAW-MARKER' in str(ends[f'sub{i}']['result']['details'])
                (project / 'called').unlink()
        finally:
            server.shutdown()
            thread.join()
    assert len(requests) == 4
    ids = []
    for path, body in requests:
        assert path.startswith('/v1/messages') and body['model'] == 'agentos-superior'
        assert body['thinking'] == {'type': 'adaptive'} and body['output_config']['effort'] == 'high'
        system = str(body['system'])
        assert ('GLOBAL_RULE' in system) == (not flags)
        assert ('PROJECT_RULE' in system) == (not flags)
        assert 'SECONDARY_RULE' not in system
        assert any(t['name'] == 'orchestra_sub' for t in body['tools'])
        ids.append(body['metadata']['user_id'])
    assert ids[0] == ids[1] != ids[2] == ids[3]
    for tasks, (_, body) in zip(batches, requests[1::2], strict=True):
        results = {r['tool_use_id']: r for r in body['messages'][-1]['content'] if r['type'] == 'tool_result'}
        assert 'RAW-MARKER' not in str(body)
        assert not results['sub4'].get('is_error') and 'content from sub' in str(results['sub4'])
        if 'broken' in tasks:
            assert not results['sub0'].get('is_error') and 'content from sub' in str(results['sub0'])
            for key in ['sub1', 'sub2', 'sub3']:
                assert results[key]['is_error'] and '禁止重放' in str(results[key])
            assert 'invalid_receipt' in str(results['sub2']) and 'cli_failed' in str(results['sub3'])
            assert 'permission_denied' in str(results['sub1'])
        else:
            for key in ['sub0', 'sub1']:
                assert not results[key].get('is_error') and '已隔离自述' in str(results[key])
            for key in ['sub2', 'sub3']:
                assert results[key]['is_error'] and 'contract_mismatch' in str(results[key])
