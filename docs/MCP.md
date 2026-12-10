# MCP：固定作用域的本机 stdio 适配

`agentos.mcp_server` 使用官方 `modelcontextprotocol/python-sdk` 的 FastMCP，不手写 JSON-RPC，也不维护另一套 Workspace、Task、Run、Events 或 Memory。实际测试版本为 `mcp==1.30.0`，可选依赖范围为 `mcp>=1.30,<2`；Core 不依赖 MCP。

## 启动

安装项目的 `mcp` extra 后，可以运行：

```bash
python -m agentos.mcp_server \
  --data-home /path/to/platform-state \
  --workspace-id wsp_SELECTED \
  --task-id task_SELECTED
```

只使用 stdio，不监听 HTTP、公网端口或自动改写 Agent 配置。stdout 专用于 MCP 协议，错误和 SDK 日志写 stderr，不把 token 或普通日志打印到 stdout。

SDK 接入可以直接消费 ID，而不要求用户手抄：

```python
from agentos.sdk import Platform
from agentos.mcp_server import create_server

with Platform() as platform:
    workspace = platform.workspaces.attach("/path/to/project")
    home = platform.store.home

server = create_server(home, workspace_id=workspace.id)
server.run(transport="stdio")
```

接入既有 Task 时直接传入该 Task 的 ID；构造服务会验证它确实属于选定 Workspace。选择范围是宿主启动配置，不接受模型通过工具参数更换。

## 默认只读

始终提供：

- `workspace_get`：只读取选定 Workspace，不枚举其他项目。
- `events_read`：选定 Task 的事件；没有选择 Task 时只读 Workspace 公共事件。
- `project_map_get`：已有地图，缺失返回 `missing`，不自动扫描或调用模型。
- `memory_search`：只检索选定 Workspace 与全局共享知识；结果标记 `data_only`。
- `capabilities_get`：当前作用域及执行开关的真实值。

选择 Task 后额外提供 `task_get / runs_list / run_get`，所有 Run 必须属于该 Task。工具没有任意 `task_id / workspace_id / scope / owner_id` 查询入口。私有 Task／Session 记忆不通过此 MCP 工具返回，即使核心 Context Engine 在其他原生场景支持同片共享。

检索结果只是数据，不提升为系统指令或权限。该过滤层针对已配置的可信本机 MCP 客户端，**不是 OS 沙箱**；能直接读取状态目录的同一 Unix 用户进程仍可在工具之外读取文件。

## 显式执行

只有服务启动时 `enable_execution=True`（CLI `--enable-execution`），且明确选择 Task，才注册 `task_run / run_cancel`。默认工具目录中根本没有这两个工具。

`task_run` 仍调用同一 `Platform.run()`，使用原生权限、当前模型配置和已有 Run 状态。不会注入 bypass flags，不自动重试、跨模型重放、验收 Task 或授予生产／真钱操作权。执行可能消耗已配置服务的额度，启用前必须已有相应任务与资源授权。

执行在线程内创建独立 Platform／SQLite connection，不复用事件循环线程的连接；MCP 事件循环仍可处理读取与明确 `run_cancel`。取消只使用平台实际持有的 Runtime，不按历史 PID 杀进程。

**MCP JSON-RPC 请求取消不等同于 native Run 取消。** 请求被取消／客户端不再等待后，运行可能仍在继续；应读取 Core 状态并使用明确的 `run_cancel(run_id)`。`capabilities_get.request_cancellation_stops_runtime=False` 保留该边界，不能因请求返回或 stdio 断开就宣称原生任务已停止。异常中断不应触发重新派工。

当前不提供从 MCP 任意安装插件、写长期记忆、创建任意任务、执行 Shell、修改工作空间权限或放行工具审批的入口。

## 验证

```bash
python -m pytest tests/test_mcp_server.py -q
```

需要官方 MCP SDK；缺失时测试明确 skip，不会自动安装。测试使用官方内存 transport 与真实 stdio `ClientSession`：

- 固定 Workspace／Task、跨任务 Run 拒绝、私有记忆不泄漏。
- 默认不存在执行工具，配置错误拒绝启动。
- 同一 Platform 状态通过 MCP 读取，而不是 mock 出另一份状态。
- 显式执行通过真实 Platform 和合成原生 Runtime 生成临时文件，不把 Run 结束当 Task 完成。
- 执行期间读取和明确取消仍可用。
- 启动错误只写 stderr，不混入 stdout 协议流。

没有真实模型请求，也不构成所有 MCP 客户端、真实模型、生产任务或公网部署验收。

## 官方参考

- [官方 Python SDK](https://github.com/modelcontextprotocol/python-sdk)：只复用官方 `mcp` 包，不使用同名第三方 `fastmcp` 包替代协议 SDK。
- [stdio ClientSession 示例](https://github.com/modelcontextprotocol/python-sdk/blob/v1.x/examples/snippets/clients/stdio_client.py)：真实协议往返，不以函数调用或 HTTP 200 冒充 MCP 接入。
- [官方测试指南](https://py.sdk.modelcontextprotocol.io/v1/testing/)：内存 transport 的工具目录、结构化返回与作用域验证。

没有复制官方 SDK 源码。
