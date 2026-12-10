# 本地工作台 API

`agentos.server.create_app()` 是 FastAPI 薄适配层，Workspace、Task、Run、扫描及事件统一消费 `agentos.sdk.Platform`。它不重写 Runtime 推理循环，不接管原生工具审批。

## 启动与连接

安装 API extra 后，可以直接构造服务：

```python
import uvicorn
from agentos.server import create_app

app = create_app()
print("本地工作台 Bearer token：", app.state.access_token, flush=True)
uvicorn.run(app, host="127.0.0.1", port=8765)
```

默认状态位置遵循 `AGENTOS_DATA_HOME`，不读取旧部署实例的数据库。调用 `create_app(home=...)` 可选择独立数据目录。请使用单个服务进程：运行取消只定位同进程真正启动并持有的 Runtime，不根据数据库里的历史 PID 杀进程。

所有 `/api/` 请求都需要 `Authorization: Bearer <token>`。Token 不放进 URL，不通过 API 返回，不写入浏览器持久存储；工作台的“设置”页只在当前页面内存保存它。重启后随机 Token 会更换，除非启动方明确提供自己的值。不要把 Token 提交到源码或发送到外部服务。

服务拒绝非本机 Host、跨站 Origin 和超出 256 KiB 的请求体。默认不开放 CORS。Vite 代理会保留浏览器 Origin，开发时需明确配置，例如：

```python
app = create_app(allowed_origins=("http://127.0.0.1:5173",))
```

前端开发代理默认指向本机 8765 端口，可用 `AGENTOS_API_TARGET` 选择其他本机服务，不能将其指向外部主机。没有默认公网监听、隧道或远程部署。

## 接口

| 方法与路径 | 输入／结果 |
| --- | --- |
| GET `/api/workspaces` | `{workspaces: [...]}` |
| POST `/api/workspaces` | `{path, kind}`；kind 为 temporary／persistent／external；只登记、不移动源码 |
| GET `/api/tasks?workspace_id=...` | `{tasks: [...]}` |
| POST `/api/tasks` | `{workspace_id, goal, acceptance, context?, constraints?}`；验收条件不得为空 |
| GET `/api/tasks/{id}/runs` | `{runs: [...]}` |
| POST `/api/tasks/{id}/runs` | `{runtime, model?, timeout?, session_id?, access?}`；显式执行一次，不重试、不接受任意 shell／可执行路径参数 |
| POST `/api/runs/{id}/cancel` | 仅取消本进程真实持有的活跃 Runtime；无 handle 返回失败，不假装已取消 |
| POST `/api/tasks/{id}/complete` | `{evidence: {验收条件: 证据说明}}`；必须恰好覆盖全部条件且 Task 已等待验收 |
| GET `/api/runtimes` | 真实 Runtime 发现与能力；文件存在不证明已认证或模型可用 |
| GET `/api/workspaces/{id}/map` | 原始项目地图；尚未扫描返回可操作的 404 |
| POST `/api/workspaces/{id}/scan` | 确定性只读扫描，结果持久化；不调用模型 |
| GET `/api/events?workspace_id=...&task_id=...&after=0` | 作用域过滤、按 seq 排序的 `{events: [...]}` |
| GET `/api/events/stream?...` | 同样作用域的 SSE，支持 after 游标和无事件心跳；once=true 用于有界消费测试 |
| GET `/api/memory/search?workspace_id=...&q=...` | `{records: [...]}`，仅 Global／Workspace 公开记忆，均为 data_only |
| GET `/api/capabilities` | 平台声明与当前 API 实际接入状态；未接入的管理能力明确 disabled |

Run POST 当前是同步执行请求；其他线程仍可消费实际 SSE、查询 Run、请求取消。浏览器断开不等于取消 Runtime。不要把 HTTP 完成、进程退出或模型回合结束当作任务目标完成。

Task 完成接口记录的是显式 `caller_attestation`，不是服务端独立验证了测试／业务结果；调用方应提供真实可核验的产物与证据。没有证据时保持等待验收。

## 隔离和边界

每个同步请求在同一线程内创建、消费并关闭 Platform；SSE 每次轮询独立打开短连接，不跨线程或跨 yield 复用 SQLite connection。工作空间事件接口不广播任何 Task 私有事件；指定 Task 必须属于同一 Workspace。

这是本机用户的管理 API，Bearer 持有者能显式选择任务；它不是多租户身份系统，也不能把同一管理 Token 下发给不可信任务片后声称已实现强隔离。执行者上下文由实际 Run 派生，不接受客户端自报 slice 权限。第三方进程的操作系统隔离与远程业务授权仍是独立边界。

当前 xterm 输出为只读事件流，不是交互 Shell。生产模型配置与公开模型目录尚未接入管理界面；模型需求建议不等于已选择服务或已获得执行权限。

## 已连接的可选管理能力

插件管理复用 `PluginManager`，不直接读取注册表：

- GET `/api/plugins` 返回安装记录与当前 Profile。
- POST `/api/plugins/install-directory` 接受 `{path}`；POST `/api/plugins/install-github` 接受 `{repository, revision}`，revision 必须是完整 40 位提交 ID。安装保持 disabled，不运行安装脚本。后者是显式网络操作，本轮没有真实下载验收。
- POST `/api/plugins/{id}/enable` 必须显式传入 `{granted_permissions: [...]}`；`/disable` 不需要请求体。UI 逐项勾选，不从 Manifest 自动授予权限。
- GET `/api/plugins/{id}/versions`、POST `/api/plugins/{id}/version` 的 `{version}` 支持明确切换；DELETE `/api/plugins/{id}` 只委托插件自己的卸载边界。
- POST `/api/profile` 接受 `{name, custom?}`。Minimal 关闭非核心插件；阻止的启用要求原样返回，不伪造成功。

插件依赖未安装返回可操作的 503；无真实 OS 沙箱的第三方进程插件仍 Unsupported，不通过网页裸跑。

自动化复用 `Platform.automation()` 的唯一 `agent_task` callback：

- GET `/api/automation/jobs?workspace_id=...`；POST `/api/automation/jobs` 接受 `{id, task, run, trigger, interval_seconds?, risk?}`。task 使用上述 Task 输入；run 使用上述 Run 输入但不能携带 Session，因为每次触发创建新 Task。
- 计划默认 disabled；POST `/api/automation/jobs/{id}/state` 用明确布尔 `{enabled}` 切换。
- POST `/api/automation/jobs/{id}/manual` 用 `{request_id}` 幂等入队，**不自动执行**。GET `/api/automation/jobs/{id}/triggers` 返回实际触发状态。
- POST `/api/automation/tick?limit=1` 显式在全局消费至多一个到期／排队任务，可能调用实际 Runtime。没有后台线程、常驻调度或公网 Webhook listener。高风险没有真实领域授权时 blocked，不自动给予业务权限。

`dispatched` 只表示实际 Task／Run 已存在，不等于目标完成。服务崩溃后的在途未知状态不能由网页自动重放。触发器的私有 payload 不应放入工作空间公共事件。

POST `/api/models/suggest` 接受 complexity／risk／deterministic、required_capabilities、context_tokens／budget_usd、transport，调用既有 `propose()`。它不读生产认证，不选择账号，不修改模型池，不发模型请求。此 API 的公开目录当前为空，因此实际服务模型、费用和候选匹配保持未知，不推测定价。

## 验证

- `tests/test_server.py`：真实 ASGI 请求与临时 SQLite，检查 Bearer／Host／Origin／体积限制、Workspace／Task／扫描／地图、公开与私有事件、SSE 和记忆检索。
- `apps/web/tests/platform.spec.ts`：真实浏览器经过 Vite 代理访问隔离的本地 API，登记临时项目、创建有验收条件的任务、扫描并展示实际文件。
- `apps/web/tests/workbench.spec.ts`：明确标注的合成 HTTP 夹具，另测断线、图表切换、语义推断与静态结构分层、手机布局。

这些测试不调用真实模型、不访问生产网关、不证明付费模型／远程环境／持续调度已获授权或通过验收。依赖版本产生的警告与失败保留在测试输出中。

实现参考：FastAPI 官方 [Security](https://fastapi.tiangolo.com/reference/security/) 与 [Advanced Dependencies](https://fastapi.tiangolo.com/advanced/advanced-dependencies/)。复用框架的路由、校验与 StreamingResponse，不额外引入 SSE 执行器；SQLite 生命周期显式局限在消费线程，避免依赖 teardown 版本差异。
