# 跨角色专业请求

任职 Agent 现在可以向其他 Role 发起持久的 Assistance 或 Collaboration 请求：目标 Role 获得自己的 Task 和片内 Message，来源任务仍由原 Role 负责。目标离线时请求保留，不需要总 Agent 中介，也不会自动启动模型。通过工作台发起请求和查看持久回复，见[工作台专业请求](COLLABORATION_WORKBENCH.md)。

## 边界

- 请求必须绑定实际运行中的来源 Execution 和有效任职代次；创建与幂等核对都在 SQLite 写事务中验证，不接受自选 sender 或替身 Agent。
- 目标必须是同组织的其他有效 Role，任务使用来源的既有 Workspace；不替目标注册 Agent、获取任职或执行原生工具。
- 只传递调用方明确提供的 `content`。目标 Task 的上下文仅含来源 Task ID、请求 ID 和请求类型，不复制来源任务目标、约束、检查点、记忆或收件箱。
- 目标 Task 使用独立 Task Slice。来源通过准确关联的请求读取专业回复，不因此获得目标任务的其他私有上下文。
- 稳定服务仍使用已有 `ServiceRegistry` 等确定性接口；不要为了普通服务调用创建一项模型工作。

## SDK 本地链路

在仓库根目录设置 `PYTHONPATH=src`，或使用已安装源码包的环境运行。此示例全部采用临时 SQLite 和程序提供的示例回复，验证接口消费，不证明模型专业判断质量。

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from agentos.organization_collaboration import OrganizationCollaboration
from agentos.sdk import Platform

with TemporaryDirectory(prefix='collaboration-doc-') as temporary:
    root = Path(temporary)
    project = root / 'project'
    project.mkdir()
    with Platform(root / 'data') as platform:
        workspace = platform.workspaces.attach(project, kind='persistent')
        service = platform.organization
        org = service.create('本地协作示例', workspace_id=workspace.id)
        developer = service.create_role(org.id, 'Developer')
        specialist = service.create_role(org.id, 'Specialist')
        task = service.create_task(developer.id, workspace.id, '获得专业建议', ['建议已有来源'])
        agent = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(agent.id, developer.id)
        execution = service.claim(lease.id, lease.token, task.id)
        collaboration = OrganizationCollaboration(service)
        request = collaboration.request(execution.id, lease.token, specialist.id,
                                        '示例问题：请说明当前证据是否充分', 'example-1')
        assert request['status'] == 'requested'
        # 专业角色此前空缺。新 Agent 可通过既有启动协议领取请求，不调用模型。
        selected = platform.organization_lifecycle.start(project, 'manual',
                                                         human_task_id=request['target_task_id'])
        reply = service.reply(selected.execution.id, selected.appointment.token,
                              request['message_id'], '示例回复：尚无实验证据，不能确定。')
        result = collaboration.result(execution.id, lease.token, 'example-1')
        assert result['status'] == 'answered'
        assert result['replies'][0]['id'] == reply.id
        assert result['replies'][0]['content'] == reply.content
        assert platform.tasks.get(task.id).owner_role_id == developer.id
        assert platform.tasks.runs(task.id) == []
```

## CLI

已明确来源执行与任职代次时，可使用同一核心入口：

```bash
agentos --data-home STATE org execution request EXECUTION TOKEN \
  --target-role-id ROLE --request-id REQUEST --content '明确可共享的专业问题'
agentos --data-home STATE org execution request-result EXECUTION TOKEN --request-id REQUEST
```

这些值来自实际组织记录；请求不会替目标任职或自动启动模型。可选 `--mode collaboration`，默认 `assistance`。结果读取仍需要来源任务的有效执行；不是跨任务查询入口。

## MCP 与 HTTP

组织 MCP 仅在宿主已绑定实际 `execution_id/token` 且明确启用执行工具后提供：

- `organization_request(target_role_id, content, request_id, mode="assistance")`
- `organization_request_result(request_id)`

工具参数不能更换来源 Agent、Execution、代次或 Workspace；只读服务不暴露这两个工具。官方 FastMCP 会忽略未知字段，但工具始终使用宿主绑定的 Execution/token，不能把这种行为误报成未知字段被拒绝。目标任职者使用已有 `message_reply`，不是通过来源客户端替目标提交回复。既有原生工具审批不变。

HTTP 使用同一服务：

- `POST /api/executions/{execution_id}/requests`，正文为 `token`、`target_role_id`、`content`、`request_id`，可选 `mode`（`assistance` 或 `collaboration`）。
- `POST /api/executions/{execution_id}/requests/result`，正文为 `token`、`request_id`。
- 实际回复沿用 `POST /api/executions/{execution_id}/reply`；请求中不接受 sender、agent_id 等身份覆盖。

API 保留既有本机 Bearer／Host／Origin 校验；不会因此开放公网或重设认证。

## 幂等、恢复与完成

`request_id` 在来源 Task 内去重，不依赖具体 Agent 会话。同一来源任务的继任 Agent 可以继续读取原请求或重发相同请求而不重复建任务；同键不同目标、内容或模式会拒绝。两个独立 SQLite 连接并发投递同键请求只产生一份目标工作。

创建的 Task、Message 与 `organization.requested` 关联事件同事务保存；事件只关联既有对象，不形成另一份队列或可独立修改的请求状态。数据库失败会一起回滚。平台重开、来源换任及目标 Role 显式迁移后，任务和实际消息 ID 仍可追溯。

返回 `status="answered"` 只表示已有准确关联的真实 `reply`，正文标记为 `data_only`，不自动成为正式指令或正确结论。目标 Task Done、退出码、非空正文或模型回合结束不能生成专业答案；`target_task_status` 和回复状态分别返回。目标 Task 与来源任务仍需各自的实际验收。

来源撤任立即阻止后续请求和受控结果读取。来源任务的取消不会自动撤销另一个 Role 的独立执行权；人类如需停止目标工作，使用目标 Task 的既有取消入口。没有模型自动重试、付费回退或跨账号重放。此机制不是同 Unix 用户进程之间的 OS 沙箱。

## 验证与研究取舍

```bash
python3 -m pytest tests/test_organization_collaboration.py tests/test_organization_collaboration_mcp.py tests/test_organization_collaboration_api.py -q
```

CLI 路径使用 `python3 -m pytest tests/test_organization_collaboration_cli.py -q` 验证。MCP／HTTP 测试需要已有的对应可选依赖；Core 的程序链路不依赖它们。测试覆盖离线任务的生命周期领取、实际回复、源任务接管、角色迁移、并发去重、跨组织／片隔离、过期代次和事务回滚；合成回复不冒充真实模型验收。

参考 [A2A specification](https://github.com/a2aproject/a2a/blob/main/docs/specification.md) 和 [Life of a Task](https://github.com/a2aproject/A2A/blob/main/docs/topics/life-of-a-task.md) 对 Message、持久 Task 和显式关联引用的区分。这里复用本仓库既有对象，不引入 A2A 服务、依赖或另一套生命周期，也不复制上游实现。
