import asyncio
import time

from test_claude_bridge import body, client_for, install_backup, make_app


def test_expired_claude_tool_round_recovers_with_tools(tmp_path, monkeypatch):
    async def scenario():
        app = make_app(tmp_path, monkeypatch)
        gateway = app.state.gateway
        owner = {"x-session-id": "owner"}
        try:
            async with client_for(app) as client:
                request = body()
                first = await client.post("/v1/messages", json=request, headers=owner)
                assert first.status_code == 200
                assert first.json()["stop_reason"] == "tool_use"
                call = next(block for block in first.json()["content"] if block["type"] == "tool_use")
                result = {"type": "tool_result", "tool_use_id": call["id"], "content": "Completed result"}
                request["messages"] += [
                    {"role": "assistant", "content": first.json()["content"]},
                    {"role": "user", "content": [result]},
                ]
                key, session = next(iter(gateway.native_messages.sessions.items()))
                other = await client.post("/v1/messages", json=request, headers={"x-session-id": "other"})
                assert other.status_code == 400
                assert gateway.native_messages.sessions.get(key) is session

                await gateway.native_messages.remove(key, session)
                # The replacement native turn keeps the client tool catalog and can call tools again.
                monkeypatch.setenv("BRIDGE_TEST_MODE", "tool")
                (tmp_path / "request.json").unlink(missing_ok=True)
                recovered = await client.post("/v1/messages", json=request, headers=owner)
                assert recovered.status_code == 200, recovered.text
                assert recovered.json()["stop_reason"] == "tool_use"
                assert (tmp_path / "request.json").exists()
                assert gateway.native_messages.sessions
        finally:
            await gateway.aclose()

    asyncio.run(scenario())


def test_expired_tool_round_recovers_on_plan_with_tools(tmp_path, monkeypatch):
    async def scenario():
        app = make_app(tmp_path, monkeypatch)
        gateway = app.state.gateway
        backup_calls = install_backup(app)
        owner = {"x-session-id": "owner"}
        try:
            async with client_for(app) as client:
                request = body()
                first = await client.post("/v1/messages", json=request, headers=owner)
                assert first.status_code == 200
                call = next(block for block in first.json()["content"] if block["type"] == "tool_use")
                request["messages"] += [
                    {"role": "assistant", "content": first.json()["content"]},
                    {"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": call["id"], "content": "Completed result"}]},
                ]
                key, session = next(iter(gateway.native_messages.sessions.items()))
                await gateway.native_messages.remove(key, session)
                monkeypatch.setenv("BRIDGE_TEST_MODE", "quota")
                recovered = await client.post("/v1/messages", json=request, headers=owner)
                assert recovered.status_code == 200, recovered.text
                assert recovered.headers["x-gateway-provider"] == "api"
                assert len(backup_calls) == 1
                sent = backup_calls[0]
                assert sent.get("tools") == request["tools"]
                assert sent["messages"] == request["messages"]
        finally:
            await gateway.aclose()

    asyncio.run(scenario())


def test_tool_recovery_reports_all_blocked_successors(tmp_path, monkeypatch):
    async def scenario():
        app = make_app(tmp_path, monkeypatch)
        gateway = app.state.gateway
        gateway.native_messages.cooldowns["official"] = time.time() + 3600
        monkeypatch.setattr(gateway.router, "message_admission",
                            lambda *args: (False, "model lacks long_context"))
        call_id = "toolu_cw_0123456789ab4abc80123456789abcde"
        request = body()
        request["messages"] += [
            {"role": "assistant", "content": [
                {"type": "tool_use", "id": call_id, "name": "Read", "input": {"file_path": "input.txt"}}]},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": call_id, "content": "Completed result"}]},
        ]
        try:
            async with client_for(app) as client:
                response = await client.post("/v1/messages", json=request)
            assert response.status_code == 503, response.text
            assert response.json()["error"]["type"] == "no_target_available"
            assert "official: native_cooldown" in response.text
            assert "backup: model lacks long_context" in response.text
        finally:
            await gateway.aclose()

    asyncio.run(scenario())
