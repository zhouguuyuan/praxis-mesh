"""HTTP organization messages expose only verifiable historical sender appointments."""
import json

from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app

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


def test_http_projects_historical_request_and_reply_identity(tmp_path):
    home = tmp_path / "state"
    project = tmp_path / "project"
    project.mkdir()
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        service = platform.organization
        org = service.create("HTTP message identity", workspace_id=workspace.id)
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

    token = "local-message-identity-api"
    with TestClient(
        create_app(home, token=token),
        base_url="http://127.0.0.1:8765",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        request_response = client.post(
            f"/api/executions/{source_execution.id}/requests",
            json={
                "token": source_appointment.token,
                "target_role_id": target_role.id,
                "content": "Share this question only",
                "request_id": "identity-http-1",
            },
        )
        assert request_response.status_code == 201, request_response.text
        requested = request_response.json()

        target_task_id = requested["target_task_id"]
        with Platform(home) as platform:
            service = platform.organization
            target_agent = service.register(org.id, workspace.id, "manual")
            target_appointment = service.acquire(target_agent.id, target_role.id)
            target_execution = service.claim(
                target_appointment.id, target_appointment.token, target_task_id
            )
            target_task = platform.tasks.get(target_task_id)

        target_inbox = client.get(
            f"/api/roles/{target_role.id}/inbox",
            params={"slice_id": target_task.slice_id},
        )
        assert target_inbox.status_code == 200, target_inbox.text
        request_message = next(
            item for item in target_inbox.json()["messages"] if item["id"] == requested["message_id"]
        )
        assert_identity(
            request_message,
            agent_id=source_agent.id,
            role_id=source_role.id,
            execution_id=source_execution.id,
            appointment_id=source_appointment.id,
        )
        assert request_message["sender"] == source_agent.id

        reply_response = client.post(
            f"/api/executions/{target_execution.id}/reply",
            json={
                "token": target_appointment.token,
                "message_id": requested["message_id"],
                "content": "Actual HTTP specialist reply",
            },
        )
        assert reply_response.status_code == 201, reply_response.text
        reply_message = reply_response.json()
        assert_identity(
            reply_message,
            agent_id=target_agent.id,
            role_id=target_role.id,
            execution_id=target_execution.id,
            appointment_id=target_appointment.id,
        )

        result_response = client.post(
            f"/api/executions/{source_execution.id}/requests/result",
            json={"token": source_appointment.token, "request_id": "identity-http-1"},
        )
        assert result_response.status_code == 200, result_response.text
        result = result_response.json()
        assert result["replies"] == [reply_message]
        assert_identity(
            result["replies"][0],
            agent_id=target_agent.id,
            role_id=target_role.id,
            execution_id=target_execution.id,
            appointment_id=target_appointment.id,
        )

        human_response = client.post(
            f"/api/organizations/{org.id}/messages",
            json={"role_id": target_role.id, "content": "Ordinary human notice"},
        )
        assert human_response.status_code == 201, human_response.text
        human_message = human_response.json()
        assert human_message["sender"] == "human"
        assert all(human_message[field] is None for field in IDENTITY_FIELDS)

        forged_response = client.post(
            f"/api/organizations/{org.id}/messages",
            json={
                "role_id": target_role.id,
                "task_id": target_task_id,
                "sender": source_agent.id,
                "content": "Impersonate Agent in sender field only",
                "kind": "inform",
            },
        )
        assert forged_response.status_code == 201, forged_response.text
        forged_message = forged_response.json()
        assert forged_message["sender"] == source_agent.id
        assert all(forged_message[field] is None for field in IDENTITY_FIELDS)
        assert "token" not in json.dumps(forged_message)
        assert "fencing_token" not in json.dumps(forged_message)

        scoped = client.get(
            f"/api/roles/{target_role.id}/inbox",
            params={"slice_id": target_task.slice_id},
        )
        assert scoped.status_code == 200
        scoped_messages = scoped.json()["messages"]
        assert {item["id"] for item in scoped_messages} >= {
            requested["message_id"],
            reply_message["id"],
            forged_message["id"],
            human_message["id"],
        }
        encoded = json.dumps(scoped_messages, ensure_ascii=False)
        assert "sibling private message" not in encoded
        assert client.get(
            f"/api/roles/{source_role.id}/inbox",
            params={"slice_id": target_task.slice_id},
        ).json()["messages"] == []
        # Any slice can see public Role notices, but not other slices’ messages.
        other_slice = client.get(
            f"/api/roles/{target_role.id}/inbox",
            params={"slice_id": source_task.slice_id},
        ).json()["messages"]
        assert {item['id'] for item in other_slice} == {human_message['id']}
        assert requested['message_id'] not in {item['id'] for item in other_slice}
        assert reply_message['id'] not in {item['id'] for item in other_slice}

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

        # Reopen retains send-time Role/Execution/Appointment in historical messages.
        reopened = client.get(
            f"/api/roles/{target_role.id}/inbox",
            params={"slice_id": target_task.slice_id},
        )
        assert reopened.status_code == 200
        persisted_request = next(
            item for item in reopened.json()["messages"] if item["id"] == requested["message_id"]
        )
        assert_identity(
            persisted_request,
            agent_id=source_agent.id,
            role_id=source_role.id,
            execution_id=source_execution.id,
            appointment_id=source_appointment.id,
        )
        assert persisted_request["sender_role_id"] != switched.role_id
