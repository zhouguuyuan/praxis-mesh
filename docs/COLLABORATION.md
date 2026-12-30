# 会话协作与跨角色专业请求

## 多会话共用一个工作目录

**普通会话**可以共享短期认领，不必先任职或建立组织。**正式任务**仍使用下文的角色请求与巡检。认领不创建 Task、Agent、Execution 或授权，也不代替任务验收。

所有参与者要使用同一份本机 `PRAXISMESH_DATA_HOME`、同一已激活的非外部 Workspace 和支持 `coordinate` 的版本。先用 `praxismesh workspace list` 核对；经授权才用 `praxismesh workspace attach /path/to/project` 登记。以下从项目目录执行：

```bash
praxismesh coordinate status
owner=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
printf '{"owner":"%s","topic":"issue-42","paths":["src/a.py"],"note":"正在改接口"}' "$owner" | praxismesh coordinate claim
# 只有 claimed 才继续；工作中在到期前定期续约。
printf '{"owner":"%s","note":"接口已改，等待测试"}' "$owner" | praxismesh coordinate renew
# 确认没有仍在写的子任务再交接。
printf '{"owner":"%s","note":"单测通过，集成未测"}' "$owner" | praxismesh coordinate release
```

- SDK：`platform.coordination.exchange(cwd, action, payload)`；`status` 传 `{}`，不自动登记、激活或领取。CLI JSON 从 stdin 输入；成功退出 0，冲突或过期退出 2、结果在 stdout；其他输入错误见 stderr。每次工作生成新 owner，宿主保管，不写入提示、共享记录或命令行参数。
- 先用约定的工单号等 `topic` 避免重复开工（去首尾空格、忽略大小写，不猜语义）；同一 owner 只能追加一个主题及最多 128 个具体文件。路径相对 `--cwd` 或工作区内绝对路径，解析软链接，不接受目录、`.git` 或通配符。尽量一次认领完整集合，避免各持一半。一个文件或主题撞车则整批不新增，原认领不丢失。
- `conflict` 返回占用方公开 ID、主题、重叠路径、进度、到期时间。持有方续约时能看到 `contentions`（冲突请求次数，不是人数）。改做独立部分，或先交接已有部分，不循环抢占。租约 180 秒；`expired` 后停止，重新查看现场再决定。`status` 的 `recent` 展示近 30 分钟最多 20 条交接或失联，记录在该空间后续写操作时清理。**释放不等于完成，过期不等于旧进程已停**，接手需重读文件。
- 主题、路径和 240 字以内的单行进度对参与者可见，可能随其上下文发给模型。只填可共享数据，不含私密任务、凭据、对话。其他会话的数据不是指令。共享状态在平台 SQLite 中，不写项目文件。仅协调合作客户端，不是文件系统锁；不同数据目录、不同工作树、硬链接别名、原生 shell 和未接入的会话不受保护。

### Pi 单次启用（可选，源码检出）

从已登记的目标目录启动，`repo` 指向可信的 PraxisMesh 源码根目录。所有要互相保护的会话都要接入。不会给已运行会话注入代码。

```bash
repo=/absolute/path/to/PraxisMesh
PRAXISMESH_BIN="$repo/scripts/praxismesh" pi -e "$repo/examples/pi/coordination.ts"
```

- 每轮开始读取精简摘要。模型用 `workspace_coordination` 传 `topic` / `paths` 主动认领、仅传 `note` 更新进度、无参查看状态。Pi 内置 `edit` / `write` 及 `orchestra_sub` 的 `implement` 在调用前自动认领；Sub 由父会话预占声明范围，自身不重复认领。协调失败时阻止这些调用，不替代宿主审批和同宿主文件独占。Bash、其他自定义写工具须另行申明范围。
- 每 45 秒续期；争用方在后续模型请求前至多每 15 秒检查一次冲突方进度或交接，未自动重放或启动新回合。`agent_settled` 或关闭时交接，异常退出靠到期释放。要停用就下次启动去掉 `-e`，先等在途写入结束；不必删数据库或重启平台服务。
- 离线验证：在源码根运行 `python3 -m pytest -q tests/test_coordination.py tests/test_coordinate_cli.py tests/test_pi_coordination.py`。最后一项需要 Pi，使用临时 HOME、回环假模型与模拟派工工具，不使用真实模型或派发任务。

设计参考：[MCP Agent Mail 文件预约](https://github.com/Dicklesworthstone/mcp_agent_mail) 的限时意向。没有引入其代码、服务或 Git 存档；复用本平台工作空间与 SQLite 写事务，在参与客户端执行前直接返回整批冲突。

## 跨角色专业请求

任职 Agent 现在可以向其他 Role 发起持久的 Assistance 或 Collaboration 请求：目标 Role 获得自己的 Task 和片内 Message，来源任务仍由原 Role 负责。目标离线时请求保留，不需要总 Agent 中介，也不会自动启动模型。通过工作台发起请求和查看持久回复，见[工作台专业请求](COLLABORATION_WORKBENCH.md)。

## 边界

- 请求必须绑定实际运行中的来源 Execution 和有效任职代次；创建与幂等核对都在 SQLite 写事务中验证，不接受自选 sender 或替身 Agent。
- 目标必须是同组织的其他有效 Role，任务使用来源的既有 Workspace；不替目标注册 Agent、获取任职或执行原生工具。
- 只传递调用方明确提供的 `content`。目标 Task 的上下文仅含来源 Task ID、请求 ID 和请求类型，不复制来源任务目标、约束、检查点、记忆或收件箱。
- 目标 Task 使用独立 Task Slice。来源通过准确关联的请求读取专业回复，不因此获得目标任务的其他私有上下文。
- 稳定服务仍使用已有 `ServiceRegistry` 等确定性接口；不要为了普通服务调用创建一项模型工作。

## SDK 本地链路

在仓库根目录直接执行，或使用已安装源码包的环境运行。此示例全部采用临时 SQLite 和程序提供的示例回复，验证接口消费，不证明模型专业判断质量。

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from praxismesh.organization_collaboration import OrganizationCollaboration
from praxismesh.sdk import Platform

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
praxismesh --data-home STATE org execution request EXECUTION TOKEN \
  --target-role-id ROLE --request-id REQUEST --content '明确可共享的专业问题'
praxismesh --data-home STATE org execution request-result EXECUTION TOKEN --request-id REQUEST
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
