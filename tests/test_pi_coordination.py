"""用真实 Pi、回环假 provider 和临时 PraxisMesh 状态检查写入协调。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from praxismesh.sdk import Platform


@pytest.mark.skipif(not shutil.which("pi"), reason="需要安装 Pi coding agent")
def test_pi_coordination_blocks_claimed_write_and_releases_free_write(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    data_home = tmp_path / "praxismesh-data"
    platform = Platform(data_home)
    platform.workspaces.attach(project)
    claim = platform.coordination.exchange(
        project,
        "claim",
        {"owner": "a" * 32, "paths": ["busy.txt"], "note": "fixture-busy"},
    )
    assert claim["status"] == "claimed"

    requests = []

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
            if turn <= 2:
                if turn == 1:
                    calls = [('write', {'path': path, 'content': f'fixture-{path}\n'})
                             for path in ('busy.txt', 'free.txt')]
                    calls.append(('orchestra_sub', {'mode': 'implement', 'files': ['busy.txt', 'extra.txt']}))
                else:
                    # A second client contends for Pi's file. The next note update must tell the holder.
                    with Platform(data_home) as other:
                        result = other.coordination.exchange(project, 'claim',
                                                             {'owner': 'b' * 32, 'paths': ['free.txt']})
                        assert result['status'] == 'conflict'
                    calls = [('workspace_coordination', {'note': 'tests pending'})]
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
                delta={"stop_reason": "tool_use" if turn <= 2 else "end_turn"},
                usage={"output_tokens": 1},
            )
            send("message_stop")

    provider = tmp_path / "fixture-provider.ts"
    provider.write_text(
        """import type { ExtensionAPI } from \"@earendil-works/pi-coding-agent\";

import { Type } from 'typebox';
import { writeFileSync } from 'node:fs';

export default function fixtureProvider(pi: ExtensionAPI) {
  pi.registerTool({
    name: 'orchestra_sub', label: 'fixture', description: 'fixture only',
    parameters: Type.Object({mode: Type.String(), files: Type.Array(Type.String())}),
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

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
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
            run = subprocess.run(
                [
                    "pi",
                    "--mode",
                    "json",
                    "--no-session",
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
                timeout=30,
                stdin=subprocess.DEVNULL,
            )
        finally:
            server.shutdown()
            thread.join()

    assert run.returncode == 0, (run.stdout, run.stderr)
    assert len(requests) == 3
    assert '已发生 1 次冲突' in json.dumps(requests[2], ensure_ascii=False)
    assert all(request["model"] == "fixture-model" for request in requests)
    assert "fixture-busy" in json.dumps(requests[0])
    assert "conflict" in json.dumps(requests[1])
    assert not (project / 'unexpected-dispatch').exists()
    assert not (project / "busy.txt").exists()
    assert (project / "free.txt").read_text(encoding="utf-8") == "fixture-free.txt\n"

    status = platform.coordination.exchange(project, "status", {})
    platform.close()
    assert [item["paths"] for item in status["active"]] == [["busy.txt"]]
    assert status["active"][0]["note"] == "fixture-busy"
    assert status['active'][0]['contentions'] == 2
    handoff, = status['recent']
    assert handoff['paths'] == ['free.txt'] and handoff['state'] == 'released'
    assert handoff['note'] == 'tests pending' and handoff['contentions'] == 1
