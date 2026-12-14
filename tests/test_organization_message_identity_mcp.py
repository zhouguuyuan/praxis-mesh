"""MCP messages reuse the same historical sender projection."""
import asyncio
import json

import pytest

pytest.importorskip("mcp")
from mcp.shared.memory import create_connected_server_and_client_session

from praxismesh.organization_mcp import create_server
from praxismesh.sdk import Platform

IDENTITY_FIELDS = {
    "sender_agent_id",
    "sender_role_id",
    "sender_execution_id",
    "sender_appointment_id",
}


def assert_identity(message, *, agent_id, role_id, execution_id, appointment_id):
    assert {field: message[field] for field in IDENTITY_FIELDS} == {
        'sender_agent_id': agent_id,
        'sender_role_id': role_id,
        'sender_execution_id': execution_id,
        'sender_appointment_id': appointment_id,
    }
    assert "token" not in message
    assert "fencing_token" not in message


def test_mcp_projects_request_reply_identity_and_preserves_scope(tmp_path):
    home = tmp_path / "state"
    project = tmp_path / "project"
    project.mkdir()
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        service = platform.organization
        org = service.create("MCP message identity", workspace_id=workspace.id)
        source_role = service.create_role(org.id, "Source")
        target_role = service.create_role(org.id, "Target")
        successor_role = service.create_role(org.id, "Successor")
        source_task = service.create_task(source_role.id, workspace.id, "source goal", ["Delivery"])
        sibling = service.create_task(target_role.id, workspace.id, "sibling secret", ["Delivery"])
        service.send(org.id, target_role.id, "sibling private message", kind="request",
                     task_id=sibling.id, slice_id=sibling.slice_id)
        source_agent = service.register(org.id, workspace.id, "manual")
        source_appointment = service.acquire(source_agent.id, source_role.id)
        source_execution = service.claim(source_appointment.id, source_appointment.token, source_task.id)

    source_server = create_server(
        home,
        workspace_id=workspace.id,
        role_id=source_role.id,
        execution_id=source_execution.id,
        token=source_appointment.token,
        enable_execution=True,
    )

    async def check():
        async with create_connected_server_and_client_session(source_server) as source_client:
            requested_call = await source_client.call_tool(
                "organization_request",
                {
                    "target_role_id": target_role.id,
                    "content": "Share this question only",
                    "request_id": "identity-mcp-1",
                },
            )
            assert not requested_call.isError
            requested = requested_call.structuredContent

            with Platform(home) as platform:
                service = platform.organization
                target_agent = service.register(org.id, workspace.id, "manual")
                target_appointment = service.acquire(target_agent.id, target_role.id)
                target_execution = service.claim(
                    target_appointment.id, target_appointment.token, requested["target_task_id"]
                )

            target_server = create_server(
                home,
                workspace_id=workspace.id,
                role_id=target_role.id,
                execution_id=target_execution.id,
                token=target_appointment.token,
                enable_execution=True,
            )
            async with create_connected_server_and_client_session(target_server) as target_client:
                inbox_call = await target_client.call_tool("role_inbox", {})
                assert not inbox_call.isError
                request_message = next(
                    item for item in inbox_call.structuredContent["messages"]
                    if item["id"] == requested["message_id"]
                )
                assert_identity(
                    request_message,
                    agent_id=source_agent.id,
                    role_id=source_role.id,
                    execution_id=source_execution.id,
                    appointment_id=source_appointment.id,
                )
                assert request_message["sender"] == source_agent.id
                assert "sibling private message" not in json.dumps(
                    inbox_call.structuredContent, ensure_ascii=False
                )

                reply_call = await target_client.call_tool(
                    "message_reply",
                    {"message_id": requested["message_id"], "content": "Actual MCP specialist reply"},
                )
                assert not reply_call.isError
                reply_message = reply_call.structuredContent
                assert_identity(
                    reply_message,
                    agent_id=target_agent.id,
                    role_id=target_role.id,
                    execution_id=target_execution.id,
                    appointment_id=target_appointment.id,
                )

                with Platform(home) as platform:
                    service = platform.organization
                    human_message = service.send(org.id, target_role.id, "Ordinary human notice")
                    forged_message = service.send(
                        org.id,
                        target_role.id,
                        "Impersonate Agent in sender field only",
                        sender=source_agent.id,
                        task_id=requested["target_task_id"],
                    )
                refreshed = await target_client.call_tool("role_inbox", {})
                assert not refreshed.isError
                refreshed_messages = refreshed.structuredContent["messages"]
                human = next(item for item in refreshed_messages if item["id"] == human_message.id)
                forged = next(item for item in refreshed_messages if item["id"] == forged_message.id)
                assert all(human[field] is None for field in IDENTITY_FIELDS)
                assert all(forged[field] is None for field in IDENTITY_FIELDS)
                encoded = json.dumps(refreshed.structuredContent, ensure_ascii=False)
                assert "token" not in encoded and "fencing_token" not in encoded

                result_call = await source_client.call_tool(
                    "organization_request_result", {"request_id": "identity-mcp-1"}
                )
                assert not result_call.isError
                result = result_call.structuredContent
                assert result["replies"] == [reply_message]
                assert_identity(
                    result["replies"][0],
                    agent_id=target_agent.id,
                    role_id=target_role.id,
                    execution_id=target_execution.id,
                    appointment_id=target_appointment.id,
                )

            with Platform(home) as platform:
                service = platform.organization
                service.finish(source_execution.id, source_appointment.token, "failed")
                service.cancel_task(source_task.id)
                service.archive_role(source_role.id)
                switched = service.switch(source_agent.id, successor_role.id)
                assert switched.role_id == successor_role.id
                assert service.get_role(source_role.id).status == "archived"
                assert service.get_execution(source_execution.id).appointment_id == source_appointment.id
                assert service.get_appointment(source_appointment.id).role_id == source_role.id

            # New MCP session reopens SQLite; archival never rewrites historical sender identity.
            async with create_connected_server_and_client_session(target_server) as reopened_client:
                reopened = await reopened_client.call_tool("role_inbox", {})
                assert not reopened.isError
                persisted_request = next(
                    item for item in reopened.structuredContent["messages"]
                    if item["id"] == requested["message_id"]
                )
                assert_identity(
                    persisted_request,
                    agent_id=source_agent.id,
                    role_id=source_role.id,
                    execution_id=source_execution.id,
                    appointment_id=source_appointment.id,
                )
                assert persisted_request["sender_role_id"] != switched.role_id

    asyncio.run(check())
