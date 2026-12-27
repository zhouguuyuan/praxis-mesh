"""Exercise the Messages HTTP successor with a changing inline catalog."""
import asyncio
import json
import time

import httpx
import pytest

from orchestra.core.stream import SSESplitter
from test_claude_bridge import body, client_for, make_app
from test_http_server_search import BASIC, blocks_from, upstream_response


def addition(name, **fields):
    definition = {"name": name, "input_schema": {"type": "object"}, **fields}
    return {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": definition}}


def reference(name, action="tool_removal"):
    return {"type": action, "tool": {"type": "tool_reference", "name": name}}


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("mode", ["auto", "forced", "search"])
def test_inline_call_and_result(tmp_path, monkeypatch, stream, mode):
    async def check():
        app = make_app(tmp_path, monkeypatch)
        gw = app.state.gateway
        gw.native_messages.cooldowns["official"] = time.time() + 3600
        request = body(stream)
        if mode == "search":
            request["tools"].append(BASIC)
        elif mode == "forced":
            request.update(tools=[], tool_choice={"type": "tool", "name": "Lookup"})
        changes = [addition("Lookup"), reference("Lookup"), reference("Lookup", "tool_addition")]
        request["messages"].append({"role": "system", "content": changes})
        call = {"type": "tool_use", "id": "lookup-1", "name": "Lookup", "input": {}}
        sent = []

        def upstream(req):
            payload = json.loads(req.content)
            sent.append(payload)
            if len(sent) == 1:
                return upstream_response(payload, [call], "tool_use")
            return upstream_response(payload, [{"type": "text", "text": "done"}])

        gw._clients[None] = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        try:
            async with client_for(app) as client:
                async def post():
                    response = await client.post("/v1/messages", json=request, headers={"x-session-id": "inline"})
                    assert response.status_code == 200, response.text
                    return blocks_from(response, stream)

                assert await post() == [call]
                assert sent[0]["messages"][-1]["content"] == changes
                assert [s.pending for s in gw.native_messages.sessions.values()] == [{"lookup-1"}]
                result = {"type": "tool_result", "tool_use_id": "lookup-1", "content": "ok"}
                request["messages"] += [{"role": "assistant", "content": [call]},
                                        {"role": "user", "content": [result, {"type": "text", "text": "continue"}]}]
                request.pop("tool_choice", None)
                await post()
                assert len(sent) == 2 and sent[1]["messages"][-1]["content"][0] == result
                assert not gw.native_messages.sessions and not gw._active_calls
        finally:
            await gw.aclose()
    asyncio.run(check())


@pytest.mark.parametrize("role,changes,name,reason", [
    ("system", [addition("Lookup")], "Lookup", "duplicate_id"),
    ("system", [addition("Lookup")], "Lookup", "empty_turn"),
    ("system", [addition("Lookup")], "Lookup", "tool_choice"),
    ("system", [reference("Read")], "Read", "unoffered_tool"),
    ("system", [addition("Hidden"), reference("Hidden")], "Hidden", "unoffered_tool"),
    ("system", [reference("Hidden", "tool_addition")], "Hidden", "unoffered_tool"),
    ("system", [addition("Hidden", input_schema=None)], "Hidden", "unoffered_tool"),
    ("system", [addition("Hidden", type="web_search_20250305")], "Hidden", "unoffered_tool"),
    ("user", [addition("Hidden")], "Hidden", "unoffered_tool"),
    ("assistant", [addition("Hidden")], "Hidden", "unoffered_tool"),
])
def test_invalid_call_is_not_replayed_or_parked(tmp_path, monkeypatch, role, changes, name, reason, caplog):
    async def check():
        app = make_app(tmp_path, monkeypatch)
        gw = app.state.gateway
        gw.native_messages.cooldowns["official"] = time.time() + 3600
        request = body(True)
        request["messages"].append({"role": role, "content": changes})
        if reason == "tool_choice":
            request["tool_choice"] = {"type": "tool", "name": "Read"}
        calls = []

        def upstream(req):
            calls.append(req)
            call = {"type": "tool_use", "id": "sensitive-id", "name": name, "input": {}}
            count = {"duplicate_id": 2, "empty_turn": 0}.get(reason, 1)
            return upstream_response(json.loads(req.content), [call] * count, "tool_use")

        gw._clients[None] = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        try:
            async with client_for(app) as client:
                response = await client.post("/v1/messages", json=request)
                frames = [json.loads(data) for data in SSESplitter().feed(response.content)]
                assert frames[-1]["error"]["type"] == "invalid_http_tool_turn"
                expected = {"duplicate_id": "ID 重复", "empty_turn": "没有客户端调用", "tool_choice": "tool_choice"}
                assert expected.get(reason, "工具未授权") in frames[-1]["error"]["message"]
                assert f"reason={reason}" in caplog.text and "sensitive-id" not in caplog.text
                assert "message_stop" not in response.text and len(calls) == 1
                assert not gw.native_messages.sessions and not gw._active_calls
        finally:
            await gw.aclose()
    asyncio.run(check())
