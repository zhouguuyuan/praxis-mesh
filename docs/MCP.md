# MCP：固定作用域的本机 stdio 适配

`praxismesh.mcp_server` 使用官方 `modelcontextprotocol/python-sdk` 的 FastMCP，不手写 JSON-RPC，也不维护另一套 Workspace、Task、Run、Events 或 Memory。实际测试版本为 `mcp==1.30.0`，可选依赖范围为 `mcp>=1.30,<2`；Core 不依赖 MCP。

## 启动

安装项目的 `mcp` extra 后，可以运行：

```bash
python -m praxismesh.mcp_server \
  --data-home /path/to/platform-state \
  --workspace-id wsp_SELECTED \
  --task-id task_SELECTED
```

只使用 stdio，不监听 HTTP、公网端口或自动改写 Agent 配置。stdout 专用于 MCP 协议，错误和 SDK 日志写 stderr，不把 token 或普通日志打印到 stdout。

SDK 接入可以直接消费 ID，而不要求用户手抄：

```python
from praxismesh.sdk import Platform
from praxismesh.mcp_server import create_server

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

选择 Task 后额外提供 `task_get / runs_list / run_get / route_propose`，所有 Run 必须属于该 Task。`route_propose(features)` 仅复用已有纯建议服务，消费宿主提供的公开模型元数据，不启动 Runtime、查询网关、写事件或要求 Task 尚无 Run。工具没有任意 `task_id / workspace_id / scope / owner_id` 查询入口。私有 Task／Session 记忆不通过此 MCP 工具返回，即使核心 Context Engine 在其他原生场景支持同片共享。

检索结果只是数据，不提升为系统指令或权限。该过滤层针对已配置的可信本机 MCP 客户端，**不是 OS 沙箱**；能直接读取状态目录的同一 Unix 用户进程仍可在工具之外读取文件。

## 可选本地向量索引（可信宿主 CLI／SDK）

`create_server(..., context_index=index)` 可借用宿主已创建的本地索引，与 `Platform(context_index=...)` 使用同一契约；默认仍仅用 SQLite FTS5。宿主负责显式写入／索引获准的记忆 ID，并在 stdio 服务停止、实际执行线程结束后关闭索引；每个工具的短期 Platform 不关闭这份共享资源。索引实现须支持读取线程与显式执行线程，不能跨线程复用 SQLite connection。已有 `QdrantMemoryIndex` 提供按作用域查询，参见 [本地向量配置](CONTEXT.md)。

可信宿主也可使用与 `serve` 一致的参数：

```bash
praxismesh --data-home /path/to/platform-state mcp \
  --workspace-id wsp_SELECTED \
  --context-model /path/to/trusted-bge-m3-onnx \
  --context-index /path/to/local-qdrant-index
```

`python -m praxismesh.mcp_server` 同样支持这两个参数。须显式安装 `mcp,vectors,embeddings-onnx` extras，模型结构见 [Context 配置](CONTEXT.md)；两个参数必须同时提供，缺参、非法模型目录或不可用依赖在创建服务前明确失败，不自动下载或回退到其他模型。省略两者不加载可选模型依赖，仍仅用 FTS5。CLI 是唯一索引资源 owner，关闭 stdio 或启动／运行异常时释放索引；stdout 仍仅用于 MCP 协议。

使用既有 SDK `.index` 或 API 显式索引选定记录作为数据 producer；MCP 不增加记忆写入工具。Qdrant 本地目录由单进程独占，不能同时交给运行中的 API 与另一个 MCP 进程；应先正常停止原宿主再切换使用，锁冲突保持失败，不复制数据、另起网络服务或绕过锁。此 CLI 配置连接四级 Context，不代表组织五层检索配置。

这不是模型工具参数：`memory_search` 仍只有 `query/limit`，不接受索引对象、路径、模型或凭据，不下载权重、不自动嵌入或调用生成模型。服务启动及 `capabilities_get` 不进行向量查询；`context_index_configured` 仅报告宿主是否提供索引，不能证明检索可用。

检索改由同一 `Platform.context(workspace_id=固定 Workspace)` 完成。向量候选还须经过真实 Context Engine 的作用域和有效性过滤；不会因传入索引或已选择 Task 就开放 Task／Session 私有记忆。返回字段保留 `records/data_only/scope`，另含实际 `retrieval.vector`：未配置、可用或降级到 FTS5 均如实报告，不把降级结果包装为向量成功。宿主显式启用执行后，真正的 Run 也消费这份索引，但沿用 Run 自己的合法上下文作用域与原生权限，不扩大只读 MCP 工具的范围。

## 显式执行

只有服务启动时 `enable_execution=True`（CLI `--enable-execution`），且明确选择 Task，才注册 `task_run / run_cancel`。默认工具目录中根本没有这两个工具。

`task_run` 仍调用同一 `Platform.run()`，使用原生权限、当前模型配置和已有 Run 状态。不会注入 bypass flags，不自动重试、跨模型重放、验收 Task 或授予生产／真钱操作权。执行可能消耗已配置服务的额度，启用前必须已有相应任务与资源授权。

执行在线程内创建独立 Platform／SQLite connection，不复用事件循环线程的连接；MCP 事件循环仍可处理读取与明确 `run_cancel`。取消只使用平台实际持有的 Runtime，不按历史 PID 杀进程。

**MCP JSON-RPC 请求取消不等同于 native Run 取消。** 请求被取消／客户端不再等待后，运行可能仍在继续；应读取 Core 状态并使用明确的 `run_cancel(run_id)`。`capabilities_get.request_cancellation_stops_runtime=False` 保留该边界，不能因请求返回或 stdio 断开就宣称原生任务已停止。异常中断不应触发重新派工。

当前不提供从 MCP 任意安装插件、写长期记忆、创建任意任务、执行 Shell、修改工作空间权限或放行工具审批的入口。

固定任务的 `task_run` 和 `run_cancel` 可传 `idempotency_key`，与 CLI、SDK、HTTP 共用[同一命令账本](PROTOCOL.md)。键不是权限，不允许改变 Task、Runtime 或请求内容。并发执行仍由宿主锁直接拒绝，不排队。`task_run_adaptive` 只接受 `features`，不支持键或历史重放；MCP 请求取消不证明原生进程已停止。

## 自适应执行：消费同一 P3 服务

宿主既选择 Task、显式启用执行，又提供非空 `routing_bindings` 时，才额外注册 `task_run_adaptive(features)`。它在线程内调用同一 `Platform.run_adaptive()` **一次**，不维护模型池、调度状态或重试循环。`capabilities_get.adaptive_execution_enabled` 报告实际注册状态。

```python
from praxismesh.orchestration import RuntimeBinding

server = create_server(
    home, workspace_id=workspace.id, task_id=task.id,
    enable_execution=True,
    routing_bindings={
        "sub": RuntimeBinding("codex", options={"timeout": 120}),
        # 只在已有资源授权时配置 super；缺少该等级不会静默降级。
    },
)
```

也可以由宿主提供 JSON 文件：

```json
{"sub":{"runtime":"codex","options":{"timeout":120}}}
```

```bash
praxismesh mcp --data-home /path/to/platform-state \
  --workspace-id wsp_SELECTED --task-id task_SELECTED \
  --routing-bindings /path/to/bindings.json --enable-execution
# 如已有公开元数据快照，再显式添加 --routing-profiles /path/to/profiles.json。
# python -m praxismesh.mcp_server 接受同样的参数。
```

`profiles` 文件是 [公开 ModelProfile](ORCHESTRATION.md) 对象数组，提供后保持目录顺序；没有目录时保留未知，不把未知价格当零。每个宿主文件最多 1 MiB，启动时只读并固定快照；提供文件本身**不启用执行**。JSON bindings 只接受 `sub/super`，其 `options` 只允许 `timeout / access / config / gateway_url / agent / account`；后四项是宿主明确选择的既有集成参数，不导入其配置到源码、不复制凭证或重建模型池。不接受 executable、agent_command、callable 或升级批准。

工具参数只有需求对象，例如：

```json
{"features":{"complexity":"low","risk":"low","required_capabilities":["code"]}}
```

- 模型不能覆写宿主 bindings、profiles、执行开关、Runtime 参数或 `allow_upgrade`；该调用固定 `allow_upgrade=False`。不从 JSON 导入确定性 callback。
- `features` 不接受 `history`，即使是空数组。模型描述不能证明原生未启动或赋予重放权。
- 自适应入口只接收**尚无 Run 的选定 Task**。已有 blocked、unknown、已启动、权限拒绝或等待验收的 Run 均拒绝再次派工；先用 `runs_list/run_get` 恢复事实，再由已有宿主显式恢复／真实授权入口处理。不能删历史、换 tier 或改变 complexity 来自动重放。
- 同一服务及使用同一 data home／Task 的多个 MCP 实例、进程共享非排队执行所有权：并发执行请求立即失败，不延迟到前次结束后再启动。自适应调用在锁内重新读取 Core Run，直至本次 dispatch 返回才释放。读取、建议和明确取消不持执行锁。
- 锁位于 `DATA_HOME/mcp-execution-locks/TASK_ID.lock`（文件名 URL 编码），使用独立 POSIX `flock`，**不复用**平台构造的 `initialize.lock`，不写入第二套 Task 状态。异常／进程退出由内核释放锁，空锁文件保留，不能在服务运行时删除或替换。该锁只协调 MCP 执行入口，不能冒充 CLI/API 的新授权或全局幂等协议；其他执行入口仍须由宿主保持明确所有权。
- 这是对**自适应工具**的绑定配置，不是给既有 `task_run` 设置 Runtime allowlist，更不是 OS 沙箱。`task_run` 仍是原有显式原生执行入口；不应由模型用来绕过已收到的权限拒绝或未知执行状态。
- 返回实际 Run，不等于目标已验收；过程失败、费用未知和待验收状态仍保留。显式预算只检查公开价格与 token 估算，不是供应商账单硬上限。

移除 `--routing-bindings` 即不再注册自适应执行工具；移除 `--enable-execution` 则恢复默认只读，既有 Core Run 与产物不删除。

## 验证

```bash
python -m pytest tests/test_mcp_server.py -q
```

需要官方 MCP SDK；缺失时测试明确 skip，不会自动安装。测试使用官方内存 transport 与真实 stdio `ClientSession`：

- 固定 Workspace／Task、跨任务 Run 拒绝、私有记忆不泄漏。
- 默认不存在执行工具，配置错误拒绝启动。
- 同一 Platform 状态通过 MCP 读取，而不是 mock 出另一份状态。
- 显式执行通过真实 Platform 和合成原生 Runtime 生成临时文件，不把 Run 结束当 Task 完成。
- 两种执行入口均验证执行期间读取和明确取消仍可用。
- 自适应工具的宿主注册条件、Sub/Super 真实文件产物、同服务并发请求不重复派工。
- blocked／unknown／待验收 Run 的真实持久事实不能被模型删 history 或换 tier 绕过，纯建议仍可读取。
- 官方真实 stdio 会话消费宿主 JSON 绑定、产生真实 Run 和文件；非法／超大宿主 JSON 在启动前失败。
- 启动错误只写 stderr，不混入 stdout 协议流。

没有真实模型请求，也不构成所有 MCP 客户端、真实模型、生产任务或公网部署验收。

## 官方参考

- [官方 Python SDK](https://github.com/modelcontextprotocol/python-sdk)：只复用官方 `mcp` 包，不使用同名第三方 `fastmcp` 包替代协议 SDK。
- [stdio ClientSession 示例](https://github.com/modelcontextprotocol/python-sdk/blob/v1.x/examples/snippets/clients/stdio_client.py)：真实协议往返，不以函数调用或 HTTP 200 冒充 MCP 接入。
- [官方测试指南](https://py.sdk.modelcontextprotocol.io/v1/testing/)：内存 transport 的工具目录、结构化返回与作用域验证。

没有复制官方 SDK 源码。
