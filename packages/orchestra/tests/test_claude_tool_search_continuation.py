import asyncio
import json
import sys
import time
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_claude_bridge import WORKER, body, client_for, install_backup, make_app

from orchestra.engine import GatewayError


def response_payload(response):
    if "text/event-stream" not in response.headers.get("content-type", ""):
        return response.json()
    blocks, inputs = [], {}
    for line in response.text.splitlines():
        if line.startswith("data: "):
            event = json.loads(line[6:])
            assert event["type"] != "error", event
            if event["type"] == "content_block_start":
                blocks.append(event["content_block"])
            elif event["type"] == "content_block_delta" and event["delta"]["type"] == "input_json_delta":
                index = event["index"]
                inputs[index] = inputs.get(index, "") + event["delta"]["partial_json"]
    for index, value in inputs.items():
        blocks[index]["input"] = json.loads(value)
    return {"content": blocks}


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("discovered", [1, 6])
def test_tool_search_expands_catalog_and_offers_discovered_tool(tmp_path, monkeypatch, stream, discovered):
    async def scenario():
        app = make_app(tmp_path, monkeypatch)
        worker = WORKER.replace(
            "result=rpc('tools/call',{'name':first_tool,'arguments':{'file_path':'input.txt'}})",
            """if len(tools) == 1:
  rpc('tools/call',{'name':first_tool,'arguments':{'query':'synthetic'}})
  Path(os.environ['BRIDGE_TEST_RECORD']+'.replayed').touch()
  sys.exit(1)
 lookup=next(t['name'] for t in tools if t['description'].startswith('LookupRecord:'))
 result=rpc('tools/call',{'name':lookup,'arguments':{'record':'synthetic'}})""",
        )
        (tmp_path / "claude").write_text(worker.replace("#!PYTHON", "#!" + sys.executable))
        gateway = app.state.gateway
        try:
            async with client_for(app) as client:
                request = body()
                request["tools"] = [{
                    "name": "ToolSearch", "input_schema": {"type": "object",
                    "properties": {"query": {"type": "string"}}, "required": ["query"]},
                }]
                first = await client.post("/v1/messages", json=request)
                assert first.status_code == 200
                call = next(block for block in first.json()["content"] if block["type"] == "tool_use")
                assert call["name"] == "ToolSearch"
                original = next(iter(gateway.native_messages.sessions.values()))
                request["messages"] += [
                    {"role": "assistant", "content": first.json()["content"]},
                    {"role": "user", "content": [{
                        "type": "tool_result", "tool_use_id": call["id"],
                        "content": [{"type": "tool_reference", "tool_name": "LookupRecord"}],
                    }]},
                ]
                request["tools"].append({
                    "name": "LookupRecord", "input_schema": {"type": "object",
                    "properties": {"record": {"type": "string"}}, "required": ["record"]},
                })
                for index in range(1, discovered):
                    name = f"LookupRecord{index}"
                    request["tools"].append({**request["tools"][1], "name": name})
                    request["messages"][-1]["content"][0]["content"].append(
                        {"type": "tool_reference", "tool_name": name})
                # server tool 约束不能在续接中变化；拒绝时保留原会话并说明差异。
                rejected = deepcopy(request)
                rejected["tools"].append({"type": "web_search_20250305", "name": "web_search"})
                response = await client.post("/v1/messages", json=rejected)
                assert response.status_code == 400
                assert response.json()["error"]["type"] == "tool_catalog_changed"
                assert "added=" in response.json()["error"]["message"]
                assert next(iter(gateway.native_messages.sessions.values())) is original

                request["stream"] = stream
                request["tools"][0].update(cache_control={"type": "ephemeral"}, defer_loading=False)
                resumed = await client.post("/v1/messages", json=request)
                assert resumed.status_code == 200, resumed.text
                resumed_payload = response_payload(resumed)
                found = next(block for block in resumed_payload["content"] if block["type"] == "tool_use")
                assert found["name"] == "LookupRecord" and found["input"] == {"record": "synthetic"}
                assert found["id"] != call["id"] and original.process.returncode is not None
                replacement = next(iter(gateway.native_messages.sessions.values()))
                assert replacement.workspace_path == original.workspace_path
                assert replacement._tmp.name != original._tmp.name
                assert not (tmp_path / "request.json.replayed").exists()
                recorded = json.loads((tmp_path / "request.json").read_text())
                assert recorded["messages"] == request["messages"]

                request["stream"] = False
                request["messages"] += [
                    {"role": "assistant", "content": resumed_payload["content"]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": found["id"],
                                                "content": "DISCOVERED_TOOL_OK"}]},
                ]
                completed = await client.post("/v1/messages", json=request)
                assert completed.status_code == 200 and completed.json()["stop_reason"] == "end_turn"
                assert "DISCOVERED_TOOL_OK" in completed.text
                assert not gateway.native_messages.sessions
        finally:
            await gateway.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("native_only", [False, True])
def test_tool_search_during_confirmed_cooldown_skips_cold_restart(tmp_path, monkeypatch, native_only):
    async def scenario():
        app = make_app(tmp_path, monkeypatch, native_only=native_only)
        gateway = app.state.gateway
        native = gateway.native_messages
        calls = install_backup(app)
        try:
            async with client_for(app) as client:
                request = body()
                request["tools"][0]["name"] = "ToolSearch"
                first = await client.post("/v1/messages", json=request)
                blocks = first.json()["content"]
                call = next(b for b in blocks if b["type"] == "tool_use")
                original = next(iter(native.sessions.values()))
                request["messages"] += [
                    {"role": "assistant", "content": blocks},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call["id"],
                      "content": [{"type": "tool_reference", "tool_name": "LookupRecord"}]}]},
                ]
                request["tools"].append({"name": "LookupRecord", "input_schema": {"type": "object"}})
                reset = time.time() + 3600
                native.note_bridge_limit("official", {"resets_at": reset}, "concurrent-request")
                native.note_bridge_limit("official", {}, "other-request")
                assert native.cooldowns["official"] == pytest.approx(reset, abs=0.001)
                (tmp_path / "request.json").unlink()
                response = await client.post("/v1/messages", json=request)
                assert not (tmp_path / "request.json").exists(), "cold launch during known cooldown"
                if native_only:
                    assert response.status_code == 429 and not calls
                    assert response.json()["error"]["type"] == "rate_limit"
                else:
                    assert response.status_code == 200 and len(calls) == 1
                    assert calls[0]["messages"] == request["messages"]
                assert original.process.returncode is not None and not native.sessions
        finally:
            await gateway.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", [OSError, ValueError, TypeError, TimeoutError, asyncio.CancelledError])
def test_tool_search_restart_failure_cleans_up_without_replay(monkeypatch, failure):
    from orchestra.native_messages import NativeMessages

    async def scenario():
        native = NativeMessages(None)
        created = []

        class Session:
            def __init__(self, target, timeout):
                self.target = target
                self.spec = SimpleNamespace(timeout=timeout)
                self.lock = asyncio.Lock()
                self.pending = set()
                self.closed = False
                created.append(self)

            async def start(self, body):
                assert previous.closed
                assert self.pending == {"completed-search"}
                assert native.sessions[key] is self and self.lock.locked()
                raise failure("synthetic startup failure")

            async def close(self):
                self.closed = True

        monkeypatch.setattr("orchestra.claude_bridge.ClaudeBridgeSession", Session)
        key = ("pool", "identity", "execution")
        previous = Session(SimpleNamespace(channel="claude-official"), 1)
        previous.pending.add("completed-search")
        native.sessions[key] = previous
        if failure is asyncio.CancelledError:
            with pytest.raises(asyncio.CancelledError):
                await native._continue_with_catalog(key, previous, {})
        else:
            with pytest.raises(GatewayError) as error:
                await native._continue_with_catalog(key, previous, {})
            assert error.value.status == 502
            assert error.value.code == "native_continuation_failed"
        assert not native.sessions
        assert len(created) == 2 and all(session.closed for session in created)
        assert all(not session.lock.locked() for session in created)

    asyncio.run(scenario())


@pytest.mark.parametrize("mutation", ["removed", "changed_description", "added_unreferenced"])
def test_client_catalog_change_restarts_with_imported_history(tmp_path, monkeypatch, mutation):
    """Claude Code 压缩、插件或 MCP 重载会在工具轮之间改目录（真实故障：移除 McpTaskCheck/SavePlugin）。"""
    async def scenario():
        app = make_app(tmp_path, monkeypatch, native_only=True)
        gateway = app.state.gateway
        try:
            async with client_for(app) as client:
                request = body()
                request["tools"].append({"name": "SavePlugin", "description": "保存插件",
                                         "input_schema": {"type": "object"}})
                first = await client.post("/v1/messages", json=request)
                assert first.status_code == 200, first.text
                call = next(block for block in first.json()["content"] if block["type"] == "tool_use")
                original = next(iter(gateway.native_messages.sessions.values()))
                request["messages"] += [
                    {"role": "assistant", "content": first.json()["content"]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call["id"],
                                                "content": "已读取"}]},
                ]
                if mutation == "removed":
                    request["tools"].pop()
                elif mutation == "changed_description":
                    request["tools"][1]["description"] = "新版保存插件"
                else:
                    request["tools"].append({"name": "McpTaskCheck", "input_schema": {"type": "object"}})
                resumed = await client.post("/v1/messages", json=request)
                assert resumed.status_code == 200, resumed.text
                assert original.process.returncode is not None
                # 新进程导入已完成的工具结果作为历史，而不是重放工具调用。
                recorded = json.loads((tmp_path / "request.json").read_text())
                assert recorded["messages"] == request["messages"]
        finally:
            await gateway.aclose()

    asyncio.run(scenario())
