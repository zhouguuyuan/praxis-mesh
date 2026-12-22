# 本地工作台 API

`praxismesh.server.create_app()` 是 FastAPI 薄适配层，Workspace、Task、Run、扫描及事件统一消费 `praxismesh.sdk.Platform`。它不重写 Runtime 推理循环，不接管原生工具审批。

## 启动与连接

包含已构建工作台的发行 wheel 安装 API extra 后，运行 `praxismesh serve`，直接打开终端显示的本机地址，在“设置”页输入同一终端显示的 Bearer token。运行工作台不需要 Node／Vite；缺少构建资源时首页明确返回 503 和准备命令，不伪造空白可用页面。只有固定首页和 assets 是公开静态资源，仍校验 Host／Origin；所有 API 和终端认证保持不变。

安装 API extra 后，也可以直接构造服务：

```python
import uvicorn
from praxismesh.server import create_app

app = create_app()
print("本地工作台 Bearer token：", app.state.access_token, flush=True)
uvicorn.run(app, host="127.0.0.1", port=8765)
```

默认状态位置遵循 `PRAXISMESH_DATA_HOME`，不读取旧部署实例的数据库。调用 `create_app(home=...)` 可选择独立数据目录。请使用单个服务进程：运行取消只定位同进程真正启动并持有的 Runtime，不根据数据库里的历史 PID 杀进程。

所有 `/api/` HTTP 请求都需要 `Authorization: Bearer <token>`；浏览器 WebSocket 使用下述首帧认证。Token 不放进 URL，不通过 API 返回，不写入浏览器持久存储；工作台的“设置”页只在当前页面内存保存它。重启后随机 Token 会更换，除非启动方明确提供自己的值。不要把 Token 提交到源码或发送到外部服务。

服务拒绝非本机 Host、跨站 Origin 和超出 256 KiB 的请求体。默认不开放 CORS。Vite 代理会保留浏览器 Origin，开发时需明确配置，例如：

```python
app = create_app(allowed_origins=("http://127.0.0.1:5173",))
```

前端开发代理默认指向本机 8765 端口，可用 `PRAXISMESH_API_TARGET` 选择其他本机服务，不能将其指向外部主机。没有默认公网监听、隧道或远程部署。

## 统一入口

参考 [Backstage 的插件标识和显示标题分离](https://backstage.io/docs/frontend-system/architecture/plugins/)（Apache-2.0），沿用现有 React 导航和 Query 缓存，不引入第二套插件框架。功能名只用于呈现；Runtime ID、API 路径、命令、许可来源、用户输入和原始记录保持原值。

使用 `praxismesh open` 登录当前本机工作台，不需要另开网关或算力监控页面。按 Ctrl / ⌘ + K 可按路径切换目录、打开当前空间的任务或跳转功能页。首页列出最近创建的 5 个任务；任务页按状态筛选、查看近 14 个本地日的创建数。运行记录页选择一行可回到对应任务和原始日志。

顶栏可在任意页面切换工作空间。选中任务后，任务栏可返回任务或已打开的日志、查看该任务的运行、选择执行目标或检查全机算力。算力是主机共享余额，不是该任务的用量。「查看整个工作空间」或清除当前任务可退出任务范围；切换空间也会清除任务和日志。自动化触发、项目分析来源与实时活动中的运行可直接打开原始日志，不会重新执行。

`workspace`、`task`、`run` 依次由所属列表核对，`view=targets|service` 定位调度子页，默认模型池。刷新、前进、后退可恢复这些位置。URL 不保存目标正文、执行参数或登录信息。参考了 [TanStack Router 的参数保留方式](https://tanstack.com/router/latest/docs/api/router/retainSearchParamsFunction)（MIT）；现有 History API 已能按层清除选择，不引入第二套路由。

选中任务后，进入「模型调度 → 执行目标」查看运行目录，点「用于当前任务」只预填托管目标。仍要在任务页确认并开始执行；本机前提满足不代表认证、生成或目标验收成功。「模型调度 → 服务连接」管理执行器版本与权限，外部托管实例不提供启停、升级或切回开关。服务端仍使用既有内部连接，浏览器数据请求只访问工作台同源 API。

「本机算力」按共享池的整单元展示可新增量，区别于系统当前可用量；读数不是预留。采样失败时点刷新，不应把未知当作空闲。工作台复用 [Lucide](https://lucide.dev/)（ISC，含 MIT 来源图标）、[Radix Dialog](https://www.radix-ui.com/primitives/docs/components/dialog) 和 [TanStack Query](https://tanstack.com/query/)（MIT），沿用打包许可与查询缓存，不增加外部图表服务、字体或 CDN。

首页「待跟进」按等待验收、需输入、受阻、失败、未知、运行中、待执行的顺序给出当前空间的任务计数，不重复列出任务；点状态进入已按该状态筛选的任务页。Ctrl / ⌘ + K 的任务结果按创建时间倒序，可用目标、ID、状态名或验收条件检索。

核对一批任务时，先搜索、按状态筛选和排序，再打开详情。「上一个 / 下一个」按筛选结果跨页切换，不执行任务；「定位当前任务」回到选中行。若任务不再匹配，只有点击「清除筛选并定位」才会去掉筛选，排序不变。首页仍显示最近 5 项。列表条件、页码和按任务分开的验收草稿只保存在当前工作空间的页面内存里，换空间、重新连接或刷新页面会清除，不写 URL 或本地存储。验收成功只移除对应草稿。

复用 [React 父级状态](https://react.dev/learn/preserving-and-resetting-state)，参考 [TanStack Table 受控分页](https://tanstack.com/table/latest/docs/framework/react/guide/table-state)（MIT），现有列表不需要引入表格库。任务页每页渲染 30 项，筛选、排序和统计仍消费完整工作空间数据，不是服务端分页。超过 60 个目录时，选择器复用 Radix 搜索框，按完整路径检索，每次展开 30 项。对比了 [React 延迟渲染](https://react.dev/reference/react/useDeferredValue) 与 [TanStack Virtual](https://tanstack.com/virtual/latest/docs/framework/react/react-virtual)（均为 MIT 项目）：仅延迟更新不会减少节点；普通分页能保留可变行高和原生按钮键盘操作，无需另加虚拟滚动依赖。大列表回归见 `apps/web/tests/task-list.spec.ts`。

## 接口

| 方法与路径 | 输入／结果 |
| --- | --- |
| GET `/api/workspaces` | `{workspaces: [...]}` |
| POST `/api/workspaces` | `{path, kind}`；kind 为 temporary／persistent／external；只登记、不移动源码 |
| GET `/api/system/resources` | 当前共享预算的整核与内存单元、保护水位、承诺与压力读数；无路径、租约内容和环境变量。 |
| GET `/api/workspaces/{id}/runs` | `{runs: [...]}`，此空间最近 20 条，按创建时间和 ID 倒序，只返回运行与任务 ID、Runtime、状态、时间。 |
| GET `/api/tasks?workspace_id=...` | `{tasks: [...]}` |
| POST `/api/tasks` | `{workspace_id, goal, acceptance, context?, constraints?}`；验收条件不得为空 |
| GET `/api/tasks/{id}/runs` | `{runs: [...]}` |
| POST `/api/tasks/{id}/runs` | `{runtime, model?, timeout?, session_id?, access?, terminal?: false}`；显式执行一次，不重试、不接受任意 shell／可执行路径参数 |
| POST `/api/runs/{id}/cancel` | 仅取消本进程真实持有的活跃 Runtime；无 handle 返回失败，不假装已取消 |
| POST `/api/tasks/{id}/complete` | `{evidence: {验收条件: 证据说明}}`；必须恰好覆盖全部条件且 Task 已等待验收 |
| GET `/api/runtimes` | 真实 Runtime 发现与能力；文件存在不证明已认证或模型可用 |
| GET `/api/workspaces/{id}/map` | 原始项目地图；尚未扫描返回可操作的 404 |
| GET `/api/workspaces/{id}/changes` | 只读已跟踪文件状态，最多 500 条，明确 `truncated` 和 `untracked=not_enumerated`；非 Git／不可用不冒充 clean |
| GET `/api/workspaces/{id}/changes/diff?path=...` | 工作文件原始内容相对 HEAD 的有界差异，`basis=raw_worktree_vs_head`；不是仅未暂存 diff，二进制／截断显式报告；不接受任意仓库、命令或 ref |
| POST `/api/workspaces/{id}/scan` | 确定性只读扫描，结果持久化；不调用模型 |
| GET `/api/events?workspace_id=...&task_id=...&after=0` | 作用域过滤、按 seq 排序的 `{events: [...]}` |
| GET `/api/events/stream?...` | 同样作用域的 SSE，支持 after 游标和无事件心跳；once=true 用于有界消费测试 |
| GET `/api/memory/search?workspace_id=...&q=...` | `{records: [...], retrieval: {vector: {status: ...}}}`；status 为 not_configured／available／degraded，仅 Global／Workspace 公开记忆，均为 data_only |
| POST `/api/workspaces/{id}/memory/index` | `{record_ids: [...]}`；显式索引 1–100 个不重复的当前 Workspace 有效记录；未配置 409，模型／索引失败 503，不改 SQLite 正文 |
| POST `/api/workspaces/{id}/memory` | `{content, source, kind?}`；仅写入当前 Workspace，kind 为 knowledge／decision／experience／procedure |
| PATCH `/api/workspaces/{id}/memory/{memory_id}` | 明确提供 `content` 或 `source`；只更新提供的字段，不更改类型／归属／优先级 |
| POST `/api/workspaces/{id}/memory/{memory_id}/invalidate` | 显式失效当前 Workspace 的有效记录；保留数据库原记录，不永久删除 |
| GET `/api/capabilities` | 平台声明与当前 API 实际接入状态；未接入的管理能力明确 disabled |

Run POST 当前是同步执行请求；其他线程仍可消费实际 SSE、查询 Run、请求取消。浏览器断开不等于取消 Runtime。不要把 HTTP 完成、进程退出或模型回合结束当作任务目标完成。

### 写请求幂等与协议事实

创建 Task、启动 Run、取消、恢复、完成和 `POST /api/automation/tick` 均支持可选 HTTP 头 `Idempotency-Key`。除取消与 tick 外，也可在 JSON 中传 `idempotency_key`；两者不一致返回 400。工作台每次主动提交生成新键，同一请求重发沿用原键；不自动重试。恢复 Session 可额外传 `resume_from_run_id` 精确指定来源。周期 job 不能预置固定键。同一 key 必须重复提交相同 command 与 payload，已应用请求返回第一次持久化结果；payload 不同返回 HTTP 409 `conflict`，已有 pending 请求返回 `in_flight`，历史失败请求返回 `already_failed`，均不自动重放。带宿主 callback、Runtime 对象或私有运行参数的请求不能通过 key 复用。

平台在同一 SQLite 真源中记录协议 `CommandEnvelope`、`ExecutionGrant`、`RunAttempt`、`Observation`、`Receipt` 与 `Attestation`，同时维护旧 Task／Run／Events JSON 投影。HTTP 返回的 Run 仍是兼容投影；需要核对一次执行的事实时，应读取 Run、事件和明确的恢复／验收状态，而不能把 HTTP 200 或 Run 结束当作业务完成。详见[协议说明](PROTOCOL.md)。

Task 完成接口记录的是显式 `caller_attestation`，不是服务端独立验证了测试／业务结果；调用方应提供真实可核验的产物与证据。没有证据时保持等待验收。

## 工作空间记忆管理

工作台“记忆”页可显式写入有来源的记录、检索后编辑正文／来源，或二次确认使记录失效。失效不是物理删除，原记录仍保留；不会自动恢复失效记录。所有写操作直接调用 ContextEngine，FTS 与 metadata-only 事件沿用同一事务，外部更新经 SSE 刷新当前检索。正文最多 64000 字符、来源最多 2000 字符，并继续受 HTTP 256 KiB 请求体上限约束。记录始终是 `data_only`，输入不接受 scope／owner／Task／Session 或指令优先级。全局记录可检索但在此只读；其他 Workspace、Task、Session 记录及失效记录的修改返回通用 404，不泄露正文。

适配参考：[FastAPI PATCH／exclude_unset](https://fastapi.tiangolo.com/tutorial/body-updates/)、[TanStack mutation 缓存失效](https://tanstack.com/query/latest/docs/framework/react/guides/mutations) 及其 [GitHub 示例说明](https://github.com/TanStack/query/blob/main/docs/framework/react/guides/optimistic-updates.md)。复用当前依赖与平台状态；不引入 SQLModel、第二个记忆库或乐观伪造的成功记录。

复现：`python -m pytest tests/test_memory_api.py tests/test_context_event_api.py -q`；前端 `npx playwright test tests/memory.spec.ts`（在 `apps/web` 中）。均使用临时本机状态，不调用模型。

## 隔离和边界

每个同步请求在同一线程内创建、消费并关闭 Platform；SSE 每次轮询独立打开短连接，不跨线程或跨 yield 复用 SQLite connection。工作空间事件接口不广播任何 Task 私有事件；指定 Task 必须属于同一 Workspace。

这是本机用户的管理 API，Bearer 持有者能显式选择任务；它不是多租户身份系统，也不能把同一管理 Token 下发给不可信任务片后声称已实现强隔离。执行者上下文由实际 Run 派生，不接受客户端自报 slice 权限。第三方进程的操作系统隔离与远程业务授权仍是独立边界。

底部活动输出保持只读，`terminal.output` 按 base64 原始字节显示。任务页可在 Runtime 声明 `terminal_opt_in` 时明确勾选 PTY，再按具体 Run 打开原生交互终端；未启用的批处理 Run 不能转换成 Shell。生产模型配置与公开模型目录尚未接入管理界面；模型需求建议不等于已选择服务或已获得执行权限。

## 显式无头语义分析

POST `/api/workspaces/{id}/map/understand` 复用 CLI `map understand` 的同一个 `semantic_service`，不是新的模型执行器。输入必须明确提供 `sub_runtime` 和 `super_runtime`，可选 `sub_model`／`super_model`；默认 `execute=false`，未明确执行时返回 403，**不扫描、不创建 Task／Run、不向 Runtime 交数据**。

明确 `execute=true` 后，将有界结构摘要以及平台作用域内的有界参考上下文交给所选 Runtime；后者可能使用外部 Provider 和订阅／付费额度。网页不额外读取或打包源码片段，接口不接受 `source_snippets`、任意 `runtime_options`、可执行路径、Session 或回调导入。

- 默认最多 2 次 Sub 加 1 次 Super；`max_sub_calls` 只能为 1–8 的明确整数，每次 `timeout` 默认 60 秒、至多 300 秒。请求摘要固定至多 8000 字节，结构化回复至多 16000 字节；预算不足保留 partial／blocked／unknown，不冒充完整理解。
- 默认 `access=read-only`，不支持原生只读时不降级。选择 `read-write` 必须明确知晓沿用原生权限及审批，提示词约束不等于 OS 沙箱。
- `refresh=false` 复用有效缓存和原 Task／Run 引用，不重复调用或重复统计 usage；显式 refresh 才跳过缓存。
- 每次实际模型调用进入统一 Task／Run／Events。结构输出通过不等于业务验收，Task 仍可为 awaiting_acceptance；网页显示真实请求模型、已报告的实际模型与每个引用，未报告保持未知。
- 原生拒绝／未知／运行错误保留并停止该分析链，不自动重试或换账号／模型。关闭页面不会取消；可在任务页沿实际 Run 请求取消。
- 同期更新地图产生 409 `semantic_conflict`，响应保留此次分析 document 与 Task／Run 引用，绝不覆盖更新的地图；网页仅重新读取现有地图，不重新执行模型请求。

工作台“项目认知”下的“配置本次无头分析”默认折叠且不选择 Runtime；每次执行需重新勾选外发／额度确认。HTTP 真实服务测试见 `tests/test_semantic_api.py`；`apps/web/tests/semantic.spec.ts` 使用真实子进程生产明确标为合成的结构输出，不是模型质量或生产 Provider 验收。

## 原生终端传输

GET `/api/tasks/{task_id}/runs/{run_id}/terminal` 返回 `terminal/active/read/send/resize` 实际能力。相同路径的 WebSocket 只连接已登记且属于该 Task 的 PTY，不隐式创建进程。Host 与 Origin 均校验，所有 URL query 拒绝；连接后 5 秒内必须发送 `{"type":"auth","token":"<当前本机令牌>","offset":0}`，offset 为非负字节偏移。

- `ready` 返回当前 Run 的能力；结束后的日志只读，不能发送输入或 resize。
- `output` 帧含 base64 `data`、`offset/next_offset/eof`，交给 xterm 的字节接口，保留分片 UTF-8 与非 UTF-8 输出，不猜测思考或成功收据。
- 输入帧为 `{"type":"input","data":"...","encoding":"utf-8"}`，也支持 base64。`input_ack` 返回 requested/written/complete，部分写入不自动补发；网页停止输入并明确提示。
- 尺寸帧为 `{"type":"resize","rows":24,"cols":80}`；尺寸限定 1–1000，每个 JSON 文本帧至多 64 KiB。CLI 的 Uvicorn 启动也设置 `ws_max_size=65536`，独立 ASGI 宿主必须保留同等传输层限制。
- 网页每次输入至多 16 KiB，等待明确 ACK 后才发送下一份新输入，待发队列至多 64 KiB。超额输入整体拒绝并提示，不静默截断。
- 断开网页只清理传输，不取消、恢复或重放原生 Run；重新打开是同 Run 的只读日志回放加当前活跃输入能力，不重新执行目标。`eof`、退出 0 与终端关闭都不是 Task 验收。

`apps/web/tests/terminal.spec.ts` 已通过真实浏览器→Vite WS 代理→Uvicorn→SDK→临时 PTY 回显程序，验证 UTF-8 双向输入、断开后同进程回放、手机布局与结束不自动成功；这不是 Claude/Codex/OpenCode 实机 TUI 或模型服务验收。

## 工作空间与地图维护

- POST `/api/workspaces/{id}/status` 接受 `{status: "active"|"idle"|"archived"}`。未交付 Task 阻止闲置或归档，不改变源码。
- POST `/api/workspaces/{id}/recycle` 接受 `{dry_run?: true}`，默认只预览；仅已闲置／归档的 temporary 空间允许显式 apply。只移除派生地图和基线，保留源文件、Git 修改、任务、日志、记忆和成果。
- GET `/api/workspaces/{id}/cleanup` 查询 Smart Cleanup 的同一持久计划；POST `/api/workspaces/{id}/cleanup/schedule` 默认 `enabled=false,dry_run=true`，每天检查，1 天闲置／7 天归档／30 天回收临时派生地图；可显式传入正间隔及单调非负阈值。不接受内部维护 Run 身份，不允许网页豁免任意未交付 Task。
- GET `/api/workspaces/{id}/map/maintenance` 返回真实最近生成时间与持久计划，freshness 仍可为 unknown，execution_gate 始终 false。
- POST `/api/workspaces/{id}/map/schedule` 接受 `{interval_seconds?: 3600, enabled?: false}`，复用 `project_scan` callback 与已有队列，默认禁用；重复创建明确失败，不悄悄覆盖计划。通过既有自动化 state 接口启停，用显式 tick 或 CLI worker 消费。周期扫描不调用模型，没有独立后台扫描器或实时监视。

## 已连接的可选管理能力

插件管理复用 `PluginManager`，不直接读取注册表：

- GET `/api/plugins` 返回安装记录与当前 Profile。
- POST `/api/plugins/install-directory` 接受 `{path}`；POST `/api/plugins/install-github` 接受 `{repository, revision, subdirectory?}`，revision 必须是完整 40 位提交 ID；subdirectory 是可选安全相对目录，不接受父目录或链接。安装保持 disabled，不运行安装脚本。后者是显式网络操作，本轮没有真实下载验收。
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
