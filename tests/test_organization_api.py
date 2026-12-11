"""组织 HTTP 真实消费路径；仅临时 SQLite，不调用模型或生产实例。"""
import pytest
from fastapi.testclient import TestClient

from praxismesh.server import create_app

TOKEN = "organization-api-local-test"
HEADERS = {"Authorization": "Bearer " + TOKEN}


def client_for(home):
    return TestClient(create_app(home, token=TOKEN), base_url="http://127.0.0.1:8765", headers=HEADERS)


def post(client, path, body=None):
    response = client.post("/api" + path, json=body or {})
    assert response.status_code in {200, 201}, response.text
    return response.json()


@pytest.fixture
def setup(tmp_path):
    with client_for(tmp_path / "state") as client:
        project = tmp_path / "project"
        project.mkdir()
        workspace = post(client, "/workspaces", {"path": str(project), "kind": "persistent"})
        org = post(client, "/organizations", {"name": "交付组织", "workspace_id": workspace["id"]})
        role = post(client, f"/organizations/{org['id']}/roles", {"name": "研发", "purpose": "交付实现"})
        agent = post(client, f"/organizations/{org['id']}/agents", {"workspace_id": workspace["id"], "runtime": "fixture"})
        yield client, workspace, org, role, agent


def test_http_role_task_claim_checkpoint_and_evidenced_completion(setup):
    client, workspace, org, role, agent = setup
    task = post(client, f"/roles/{role['id']}/tasks", {
        "workspace_id": workspace["id"], "goal": "实现明确目标", "acceptance": ["结果可复现"], "human": True,
    })
    appointment = post(client, f"/agents/{agent['id']}/appointments", {"role_id": role["id"]})
    execution = post(client, f"/appointments/{appointment['id']}/claim", {"token": appointment["token"]})
    assert execution["task_id"] == task["id"]
    checkpoint = post(client, f"/executions/{execution['id']}/checkpoint", {
        "token": appointment["token"], "data": {"artifact": "partial.txt", "completed_steps": ["analysis"]},
    })
    assert checkpoint["checkpoint"]["artifact"] == "partial.txt"
    # 进程/模型没有运行，任务也不能仅凭一个无证据的请求变成 Done。
    response = client.post(f"/api/executions/{execution['id']}/finish", json={"token": appointment["token"], "status": "done"})
    assert response.status_code == 400
    result = post(client, f"/executions/{execution['id']}/finish", {
        "token": appointment["token"], "status": "done", "evidence": {"结果可复现": "调用方验收声明：fixture产物已核对"},
    })
    assert result["status"] == "done"
    queue = client.get(f"/api/roles/{role['id']}/tasks").json()["tasks"]
    assert queue[0]["id"] == task["id"] and queue[0]["status"] == "done"
    snapshot = client.get(f"/api/organizations/{org['id']}/snapshot").json()
    assert snapshot["agents"][0]["id"] == agent["id"]
    assert snapshot["roles"][0]["id"] == role["id"]


def test_http_dual_appointment_conflict_and_stale_fencing(setup):
    client, workspace, org, role, agent = setup
    second_role = post(client, f"/organizations/{org['id']}/roles", {"name": "测试"})
    appointment = post(client, f"/agents/{agent['id']}/appointments", {"role_id": role["id"]})
    conflict = client.post(f"/api/agents/{agent['id']}/appointments", json={"role_id": second_role["id"]})
    assert conflict.status_code in {400, 409}
    renewed = post(client, f"/appointments/{appointment['id']}/heartbeat", {"token": appointment["token"], "ttl": 120})
    assert renewed["expires_at"] > appointment["expires_at"]
    post(client, f"/appointments/{appointment['id']}/release", {"token": appointment["token"]})
    stale = client.post(f"/api/appointments/{appointment['id']}/heartbeat", json={"token": appointment["token"]})
    assert stale.status_code in {400, 403}
    switched = post(client, f"/agents/{agent['id']}/switch", {"role_id": second_role["id"]})
    assert switched["role_id"] == second_role["id"]


def test_http_vacant_role_inbox_and_memory_survive_service_restart(setup, tmp_path):
    client, workspace, org, role, agent = setup
    message = post(client, f"/organizations/{org['id']}/messages", {
        "role_id": role["id"], "content": "请保留专业请求", "kind": "request", "mode": "assistance",
    })
    memory = post(client, f"/organizations/{org['id']}/memories", {
        "scope": "role", "owner_id": role["id"], "content": "长期角色知识", "source": "人工确认的职责说明",
    })
    post(client, f"/agents/{agent['id']}/close")
    # 新建 API 实例和 SQLite 连接，角色不依赖原 Agent 在线。
    with client_for(tmp_path / "state") as restarted:
        inbox = restarted.get(f"/api/roles/{role['id']}/inbox").json()["messages"]
        assert inbox[0]["id"] == message["id"]
        knowledge = restarted.get(f"/api/organizations/{org['id']}/memories", params={"scope": "role", "owner_id": role["id"]}).json()["memories"]
        assert knowledge[0]["id"] == memory["id"]
        snapshot = restarted.get(f"/api/organizations/{org['id']}/snapshot").json()
        assert snapshot["appointments"] == []
        assert snapshot["agents"][0]["lifecycle"] == "closed"


def test_http_human_input_idempotency_unresolved_and_revocation(setup):
    client, workspace, org, role, agent = setup
    body = {"content": "不得改动生产配置", "request_id": "human-1", "source": "workbench", "intent": "directive", "role_id": role["id"]}
    first = post(client, f"/organizations/{org['id']}/intake", body)
    duplicate = post(client, f"/organizations/{org['id']}/intake", body)
    assert duplicate["id"] == first["id"]
    assert first["status"] == "active"
    conflict = client.post(f"/api/organizations/{org['id']}/intake", json=body | {"content": "不同原文"})
    assert conflict.status_code == 400
    unresolved = post(client, f"/organizations/{org['id']}/intake", {"content": "归属尚未明确的原始内容", "request_id": "human-2"})
    assert unresolved["status"] == "unresolved" and unresolved["task_id"] is None
    revoked = post(client, f"/directives/{first['id']}/override")
    assert revoked["status"] == "revoked"
    task_input = post(client, f"/organizations/{org['id']}/intake", {
        "content": "优先交付人类任务", "request_id": "human-3", "intent": "task", "role_id": role["id"], "workspace_id": workspace["id"],
    })
    queue = client.get(f"/api/roles/{role['id']}/tasks").json()["tasks"]
    assert len(queue) == 1 and queue[0]["id"] == task_input["task_id"] and queue[0]["human"]


def test_http_role_memory_versioning_and_organization_boundary(setup):
    client, workspace, org, role, agent = setup
    body = {"scope": "role", "owner_id": role["id"], "content": "旧职责知识", "source": "职责文档"}
    previous = post(client, f"/organizations/{org['id']}/memories", body)
    current = post(client, f"/organizations/{org['id']}/memories", body | {"content": "新职责知识", "supersedes": previous["id"]})
    records = client.get(f"/api/organizations/{org['id']}/memories", params={"scope": "role", "owner_id": role["id"]}).json()["memories"]
    assert [record["id"] for record in records] == [current["id"]]
    other = post(client, "/organizations", {"name": "另一个组织"})
    denied = client.get(f"/api/organizations/{other['id']}/memories", params={"scope": "role", "owner_id": role["id"]})
    assert denied.status_code == 400
    post(client, f"/organization-memories/{current['id']}/invalidate")
    assert client.get(f"/api/organizations/{org['id']}/memories", params={"scope": "role", "owner_id": role["id"]}).json()["memories"] == []


def test_http_authorization_input_validation_and_archive(setup, tmp_path):
    client, workspace, org, role, agent = setup
    with TestClient(create_app(tmp_path / "state", token=TOKEN), base_url="http://127.0.0.1") as unauthenticated:
        assert unauthenticated.get("/api/organizations").status_code == 401
        assert unauthenticated.post(f"/api/agents/{agent['id']}/close").status_code == 401
    assert client.get("/api/organizations", headers={"Host": "attacker.invalid"}).status_code == 403
    invalid = client.post(f"/api/agents/{agent['id']}/appointments", json={"role_id": role["id"], "ttl": 0})
    assert invalid.status_code == 422
    assert client.post(f"/api/appointments/missing/heartbeat", json={"token": True}).status_code == 422
    assert client.post(f"/api/organizations/{org['id']}/agents", json={"workspace_id": workspace["id"], "runtime": "fixture", "shell": "unapproved"}).status_code == 422
    archived = post(client, f"/roles/{role['id']}/archive")
    assert archived["status"] == "archived"
    response = client.post(f"/api/roles/{role['id']}/tasks", json={"workspace_id": workspace["id"], "goal": "不可进入归档职责", "acceptance": ["检查"]})
    assert response.status_code == 400
    listing = client.get("/api/organizations", params={"workspace_id": workspace["id"]}).json()
    assert org["id"] in {item["id"] for item in listing["organizations"]}
    detached = post(client, "/organizations", {"name": "先有组织，后接工作环境"})
    post(client, f"/organizations/{detached['id']}/workspaces", {"workspace_id": workspace["id"]})
    linked = client.get("/api/organizations", params={"workspace_id": workspace["id"]}).json()["organizations"]
    assert detached["id"] in {item["id"] for item in linked}


def test_http_background_execution_uses_real_owned_process_and_retains_receipt(setup):
    import sys
    from praxismesh.runtime import ProcessRuntime, RuntimeEvent, register_runtime, unregister_runtime

    client, workspace, org, role, agent = setup

    class FixtureRuntime(ProcessRuntime):
        name = "org-http-fixture"
        executable = sys.executable

        def command(self, request):
            return [sys.executable, "-c", "from pathlib import Path; import json; Path('http-result.txt').write_text('actual result'); print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'fixture output','session_id':'org-http-session'}))"]

        def normalize(self, record):
            return [RuntimeEvent("agent.turn_ended", record)]

    register_runtime(FixtureRuntime.name, lambda home, **options: FixtureRuntime(home))
    try:
        native_agent = post(client, f"/organizations/{org['id']}/agents", {"workspace_id": workspace["id"], "runtime": FixtureRuntime.name})
        task = post(client, f"/roles/{role['id']}/tasks", {"workspace_id": workspace["id"], "goal": "真实合成子进程写出成果", "acceptance": ["成果存在"]})
        appointment = post(client, f"/agents/{native_agent['id']}/appointments", {"role_id": role["id"], "ttl": 120})
        execution = post(client, f"/appointments/{appointment['id']}/claim", {"token": appointment["token"]})
        dispatched = client.post(f"/api/executions/{execution['id']}/run", json={"token": appointment["token"]})
        assert dispatched.status_code == 202, dispatched.text
        assert dispatched.json()["task_succeeded"] is False
        history = client.get(f"/api/tasks/{task['id']}/executions").json()["executions"]
        assert len(history) == 1 and history[0]["run_id"] and history[0]["cleanup"] == "confirmed"
        runs = client.get(f"/api/tasks/{task['id']}/runs").json()["runs"]
        assert runs[0]["process_exit_code"] == 0 and runs[0]["status"] == "succeeded"
        from pathlib import Path
        assert (Path(workspace["root"]) / "http-result.txt").read_text() == "actual result"
        queue = client.get(f"/api/roles/{role['id']}/tasks").json()["tasks"]
        # 组织任务使用请求规定的八态；Runtime 成功仍保持 Running，直到显式证据完成。
        assert queue[0]["status"] == "running" and history[0]["status"] == "running"
        assert client.post(f"/api/executions/{execution['id']}/run", json={"token": appointment["token"]}).status_code == 409
        post(client, f"/executions/{execution['id']}/finish", {"token": appointment["token"], "status": "done", "evidence": {"成果存在": "实际读取http-result.txt内容正确"}})
    finally:
        unregister_runtime(FixtureRuntime.name)


def test_http_professional_question_uses_role_knowledge_and_deduplicates_assistance(setup):
    client, workspace, org, role, agent = setup
    post(client, f"/organizations/{org['id']}/memories", {"scope": "role", "owner_id": role["id"], "content": "deployment", "source": "已确认的操作知识"})
    answer = post(client, f"/organizations/{org['id']}/interact", {"content": "deployment", "request_id": "question-known", "intent": "question", "role_id": role["id"], "received_by": agent["id"]})
    assert answer["input"]["received_by"] == agent["id"]
    assert answer["response"]["status"] == "knowledge"
    assert answer["response"]["knowledge"][0]["source"] == "已确认的操作知识"
    request = {"content": "unrecorded-specialist-judgment", "request_id": "question-unknown", "intent": "question", "role_id": role["id"]}
    first = post(client, f"/organizations/{org['id']}/interact", request)
    duplicate = post(client, f"/organizations/{org['id']}/interact", request)
    assert first["id"] == duplicate["id"] and first["response"]["status"] == "assistance_requested"
    tasks = client.get(f"/api/roles/{role['id']}/tasks").json()["tasks"]
    assert len(tasks) == 1 and tasks[0]["id"] == first["response"]["task_id"]
    message_id = first["response"]["message_id"]
    assert all(item["id"] != message_id for item in client.get(f"/api/roles/{role['id']}/inbox").json()["messages"])
    appointment = post(client, f"/agents/{agent['id']}/appointments", {"role_id": role["id"]})
    execution = post(client, f"/appointments/{appointment['id']}/claim", {"token": appointment["token"], "task_id": tasks[0]["id"]})
    endpoint = f"/api/organizations/{org['id']}/intake/{first['id']}"
    pending = client.get(endpoint)
    assert pending.status_code == 200 and pending.json()["response"]["status"] == "assistance_requested"
    task_id = first["response"]["task_id"]
    before = client.get(f"/api/roles/{role['id']}/tasks").json()
    assert any(task["id"] == task_id and task["status"] != "done" for task in before["tasks"])
    stale = client.post(f"/api/executions/{execution['id']}/reply", json={
        "token": appointment["token"] + 1, "message_id": message_id, "content": "不得保存无效任职回复",
    })
    assert stale.status_code == 403
    reply = post(client, f"/executions/{execution['id']}/reply", {
        "token": appointment["token"], "message_id": message_id,
        "content": "  专业回复：结论来自实际检查记录。\n",     })
    answered = client.get(endpoint).json()
    assert answered["id"] == first["id"] and answered["response"]["status"] == "answered"
    assert answered["response"]["replies"][0]["id"] == reply["id"]
    assert answered["response"]["replies"][0]["sender"] == agent["id"]
    assert answered["response"]["replies"][0]["content"] == "  专业回复：结论来自实际检查记录。\n"
    assert answered["response"]["message_id"] == message_id
    assert answered["response"]["instruction_priority"] == "data_only"
    assert client.get(f"/api/roles/{role['id']}/tasks").json() == before
    other = post(client, "/organizations", {"name": "另一组织", "workspace_id": workspace["id"]})
    assert client.get(f"/api/organizations/{other['id']}/intake/{first['id']}").status_code == 404
    assert client.get(f"/api/organizations/{org['id']}/intake/missing-input").status_code == 404


def test_http_lifecycle_matches_human_work_without_starting_runtime(setup):
    client, workspace, org, role, agent = setup
    task = post(client, f"/roles/{role['id']}/tasks", {"workspace_id": workspace["id"], "goal": "优先处理人类工作", "acceptance": ["已完成"], "human": True})
    result = post(client, "/organization-lifecycle/start", {"cwd": workspace["root"], "runtime": "not-installed-no-start", "org_id": org["id"], "human_task_id": task["id"]})
    assert result["agent"]["organization_id"] == org["id"]
    assert result["appointment"]["role_id"] == role["id"]
    assert result["execution"]["task_id"] == task["id"]
    assert client.get(f"/api/tasks/{task['id']}/runs").json()["runs"] == []


def test_http_evolution_preserves_task_and_memory_ids(setup):
    client, workspace, org, role, agent = setup
    task = post(client, f"/roles/{role['id']}/tasks", {"workspace_id": workspace["id"], "goal": "可迁移工作", "acceptance": ["交付"]})
    memory = post(client, f"/organizations/{org['id']}/memories", {"scope": "role", "owner_id": role["id"], "content": "可迁移知识", "source": "原职责"})
    resized = post(client, f"/roles/{role['id']}/resize", {"capacity": 2})
    assert resized["capacity"] == 2
    target = post(client, f"/organizations/{org['id']}/roles", {"name": "新职责"})
    post(client, f"/roles/{role['id']}/transfer", {"target_role_id": target["id"]})
    assert client.get(f"/api/roles/{target['id']}/tasks").json()["tasks"][0]["id"] == task["id"]
    records = client.get(f"/api/organizations/{org['id']}/memories", params={"scope": "role", "owner_id": target["id"]}).json()["memories"]
    assert records[0]["id"] == memory["id"]
    assert client.get(f"/api/organizations/{org['id']}/metrics").json()["cost"] is None
    assert client.get(f"/api/organizations/{org['id']}/suggestions").json()["automatic_changes"] is False


def test_http_controlled_file_writes_compare_actual_content_and_fence(setup):
    from pathlib import Path

    client, workspace, org, role, agent = setup
    task = post(client, f"/roles/{role['id']}/tasks", {"workspace_id": workspace["id"], "goal": "受控文件写入", "acceptance": ["无冲突"]})
    appointment = post(client, f"/agents/{agent['id']}/appointments", {"role_id": role["id"]})
    execution = post(client, f"/appointments/{appointment['id']}/claim", {"token": appointment["token"]})
    body = {"token": appointment["token"], "path": "controlled.txt", "content": "first", "expected_version": 0}
    result = post(client, f"/executions/{execution['id']}/file", body)
    assert result["version"] == 1
    assert (Path(workspace["root"]) / "controlled.txt").read_text() == "first"
    assert client.post(f"/api/executions/{execution['id']}/file", json=body | {"content": "stale"}).status_code in {400, 409}
    (Path(workspace["root"]) / "controlled.txt").write_text("human edit")
    assert client.post(f"/api/executions/{execution['id']}/file", json=body | {"content": "overwrite", "expected_content": "first", "expected_version": 1}).status_code in {400, 409}
    assert (Path(workspace["root"]) / "controlled.txt").read_text() == "human edit"


def test_http_internal_executor_and_unknown_external_effect_block_false_completion(setup):
    client, workspace, org, role, agent = setup
    task = post(client, f"/roles/{role['id']}/tasks", {"workspace_id": workspace["id"], "goal": "保存内部执行与副作用事实", "acceptance": ["已核对"]})
    appointment = post(client, f"/agents/{agent['id']}/appointments", {"role_id": role["id"]})
    execution = post(client, f"/appointments/{appointment['id']}/claim", {"token": appointment["token"]})
    internal = post(client, f"/executions/{execution['id']}/internal", {"token": appointment["token"], "native_id": "child-only", "kind": "subagent"})
    post(client, f"/executions/{execution['id']}/effects", {"token": appointment["token"], "operation_key": "fixture-effect", "description": "仅记录状态，不执行任何外部操作"})
    completion = {"token": appointment["token"], "status": "done", "evidence": {"已核对": "临时测试事实"}}
    assert client.post(f"/api/executions/{execution['id']}/finish", json=completion).status_code == 400
    post(client, f"/internal-executors/{internal['id']}/finish", {"token": appointment["token"], "result": {"artifact": "internal result", "receipt": {"usage": None}}})
    assert client.post(f"/api/executions/{execution['id']}/finish", json=completion).status_code == 400
    post(client, f"/executions/{execution['id']}/effects/resolve", {"token": appointment["token"], "operation_key": "fixture-effect", "status": "not_applied", "evidence": {"observed": "fixture never invokes external actions"}})
    assert post(client, f"/executions/{execution['id']}/finish", completion)["status"] == "done"
    metrics = client.get(f"/api/organizations/{org['id']}/metrics")
    assert metrics.status_code == 200
    usage = metrics.json()["usage"]
    assert usage["scope"] == "observed_receipts_only" and usage["billing_verified"] is False
    assert usage["receipt_count"] == 1 and usage["cost_usd"] is None
    assert usage["agents"][0]["agent_id"] == agent["id"]
    assert usage["roles"][0]["role_id"] == role["id"]
    assert usage["tasks"][0]["task_id"] == task["id"]


def test_http_canonical_task_entrypoints_use_the_same_role_agent_and_execution(setup):
    import sys
    from praxismesh.runtime import ProcessRuntime, RuntimeEvent, register_runtime, unregister_runtime

    client, workspace, org, role, agent = setup

    class CanonicalFixture(ProcessRuntime):
        name = "canonical-http-fixture"
        executable = sys.executable

        def command(self, request):
            return [sys.executable, "-c", "import json; print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'canonical fixture output'}))"]

        def normalize(self, record):
            return [RuntimeEvent("agent.turn_ended", record)]

    register_runtime(CanonicalFixture.name, lambda home, **options: CanonicalFixture(home))
    try:
        task = post(client, "/tasks", {"workspace_id": workspace["id"], "role_id": role["id"], "goal": "通过原有入口执行组织任务", "acceptance": ["原生收据已核对"]})
        queue = client.get(f"/api/roles/{role['id']}/tasks").json()["tasks"]
        assert queue[0]["id"] == task["id"]
        result = post(client, f"/tasks/{task['id']}/runs", {"runtime": CanonicalFixture.name})
        assert result["status"] == "succeeded"
        execution = client.get(f"/api/tasks/{task['id']}/executions").json()["executions"][0]
        assert execution["run_id"] == result["id"]
        assert execution["agent_id"] != agent["id"]
        assert client.get(f"/api/roles/{role['id']}/tasks").json()["tasks"][0]["status"] != "done"
        completed = post(client, f"/tasks/{task['id']}/complete", {"evidence": {"原生收据已核对": "实际结果为canonical fixture output"}})
        assert completed["status"] == "done"
        assert client.get(f"/api/executions/{execution['id']}").json()["status"] == "done"
    finally:
        unregister_runtime(CanonicalFixture.name)


def test_http_role_proposal_preview_requires_explicit_confirmation(setup):
    client, workspace, org, role, agent = setup
    response = client.get(f"/api/organizations/{org['id']}/role-proposals", params={"workspace_id": workspace["id"]})
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["status"] == "unknown" and preview["proposals"]
    body = {"workspace_id": workspace["id"], "proposals": preview["proposals"], "confirmed": False}
    assert client.post(f"/api/organizations/{org['id']}/role-proposals/apply", json=body).status_code in {400, 403}
    created = post(client, f"/organizations/{org['id']}/role-proposals/apply", body | {"confirmed": True})
    assert created["automatic_changes"] is False and created["roles"]
    # source_refs 原样往返，不能用另一工作空间或旧项目认知冒充当前提案。
    assert all(item["organization_id"] == org["id"] for item in created["roles"])


def test_http_background_launch_failure_is_persistent_and_not_reported_as_task_success(setup):
    client, workspace, org, role, agent = setup
    task = post(client, f"/roles/{role['id']}/tasks", {"workspace_id": workspace["id"], "goal": "不支持的执行器须保留错误", "acceptance": ["有明确结果"]})
    appointment = post(client, f"/agents/{agent['id']}/appointments", {"role_id": role["id"]})
    execution = post(client, f"/appointments/{appointment['id']}/claim", {"token": appointment["token"]})
    # fixture Runtime 未注册：不能将已接受请求冒充实际启动或任务成功。
    requested = client.post(f"/api/executions/{execution['id']}/run", json={"token": appointment["token"]})
    assert requested.status_code == 202 and requested.json()["task_succeeded"] is False
    history = client.get(f"/api/tasks/{task['id']}/executions").json()
    assert len(history["dispatch_errors"]) == 1
    failure = history["dispatch_errors"][0]
    assert failure["payload"]["execution_id"] == execution["id"] and failure["payload"]["automatic_retry"] is False
    assert failure["workspace_id"] == workspace["id"] and failure["task_id"] == task["id"]
    assert history["executions"][0]["status"] != "done"
    assert client.get(f"/api/tasks/{task['id']}/runs").json()["runs"] == []
