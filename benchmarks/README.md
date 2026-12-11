# 可复现对照实验

提供有界执行器 `runner.py`、离线基础开销工具 `core_overhead.py` 与已有 JSONL 汇总器 `summarize.py`。两个执行工具默认只生成计划，不调用模型；源码不附带私有真实模型运行收据，仓库内合成测试不能用于宣称成本、成功率或耗时收益。

## 先计划，再显式执行

输入仅包含显式小 fixture，不扫描、复制业务仓库，不下载数据集。保存一份本地 `manifest.json`，例如：

```json
{
  "cases": [{
    "id": "write-answer",
    "goal": "读取 input.txt，将其中的小写文本转成大写后写入 answer.txt",
    "files": {"input.txt": "hello"},
    "expected": {"answer.txt": "HELLO"},
    "memories": ["文本转换规则：输出应当仅包含转换结果，不附解释。"]
  }]
}
```

```bash
# 默认只计划：不创建输出目录、不启动 Runtime、不调用验收 callback。
python benchmarks/runner.py manifest.json --output /private/new-experiment --runtime codex

# 仅在任务、所选服务额度、fixture 数据使用均已有授权时执行。
python benchmarks/runner.py manifest.json --output /private/new-experiment --runtime codex --execute

# 可选消融：每个变体单独声明；单例全部五组恰好在默认五次上限内。
python benchmarks/runner.py manifest.json --output /private/another-experiment --runtime codex \
  --variant native --variant platform --variant map --variant memory --execute
```

`--execute` 只是防误启动开关，**不授予费用、生产、权限或数据外发授权**。执行沿用原生服务的审批与账号，不自动回退。输出目录必须是全新路径，即使既有目录为空也拒绝覆盖。日志默认 0700 目录／0600 文件，不公开发布数据。

默认每例 Runtime 时限 30 秒，每次最多 5 个计划运行；可明确调整 `--timeout`（至多 600 秒）和 `--max-runs`（至多 25）。每次只接受 1–3 个样本，顺序执行，先测有界 pilot 再决定后续规模。单例最多 128 个文件、每文件 256 KiB、总量 2 MiB；禁止绝对路径、父目录逃逸、原生权限配置、环境凭据和 Git/平台状态。fixture 的依赖必须事先准备，不隐式安装或联网下载。

## 不调用模型的基础 Core 开销

`core_overhead.py` 单独测量同一确定性文件任务的直接调用与完整冷 Core 生命周期：每次独立新数据库，创建 Workspace、角色 Task、Agent、任职及 Execution，再经 `program(execution_id, token)` 执行、读回真实工件、用公开 `complete_task()` 验收为 `done`。它不使用旧 TaskManager 完成入口绕过角色门禁，也不启动任何原生 Runtime、模型或网络。

```bash
# 默认仅输出计划，不创建目录或平台状态。
python benchmarks/core_overhead.py --output /private/new-core-overhead
# 测量前检查当前主机资源；1 批 1 对先采样，再在资源许可下扩大。
python benchmarks/core_overhead.py --output /private/new-core-sample --batches 1 --pairs 1 --execute
# 默认规模为 3 批、每批 3 对，共 18 次顺序试验；不并行、不自动扩大。
python benchmarks/core_overhead.py --output /private/new-core-measurement --execute
```

输出路径必须全新，并放在已有工程根之外（如独立 `/tmp` 目录）；真实 Workspace 自动发现可能将工程内子目录归入父工程，平台数据与工程重叠时会按既有策略拒绝，不伪造 Git 标记或放宽检测。`plan.json`、每次 `result.json` 与顶层汇总均保留，工程、SQLite 和真实 `answer.txt` 留在结果目录供核验；失败时写 `failure.json`，包含已完成行、当前试验、实际错误和未启动试验数，不继续、不重放，也不伪造成功汇总。输出目录 0700、结果 JSON 0600；这些实验状态仍不应公开上传。

时钟使用标准库 `perf_counter_ns()`；匹配对交替执行顺序，报告逐次值、最小/最大/中位数及配对增加耗时中位数。计时包含平台开关/迁移和完整角色生命周期，但不含 Python 启动/导入、fixture 准备，不是常驻服务的单次请求延迟。GC 保持正常行为，不改变系统配置。参考 [Python timeit 的噪声与重复测量说明](https://docs.python.org/3/library/timeit.html) 和 [perf_counter_ns](https://docs.python.org/3/library/time.html#time.perf_counter_ns)：共享主机干扰必须说明，不将中位数或最小值外推为一般性能保证。

2026-12-10 的本地新安装包试测（Python 3.14.4、Ryzen 7 7435H、16 逻辑 CPU；非空闲主机；3 批 9 匹配对）中，直接处理中位数 0.156 ms，完整冷 Core 生命周期中位数 169.629 ms，配对增加耗时中位数 169.533 ms；18 个工件全部独立读回、9 个角色 Task 均为 `done`。该历史数据来自前置本地测量脚本，正式工具是其可复用化，不冒充正式工具的新一次运行；原始逐次结果留本地私有实验目录，不随源码发行。没有模型、地图、RAG、路由、Git 或多 Agent 收益测量，不能代替第14节完整对照验收。

复现回归：`python -m pytest tests/test_core_overhead.py -o addopts= -q`。

## 五组基础能力与显式协作变体

| variant | 实际路径 | 不作的推断 |
| --- | --- | --- |
| native | 同一个原生 Runtime Adapter 的 start/wait，初始 prompt 直接为目标 | 不是去掉所有 adapter 开销的裸 CLI 基线 |
| platform | 全新 Platform／Task／Run，调用 Platform.run | 不把进程结束当 Task 验收 |
| map | 在该变体工作副本执行 scan，再由真实 Context Engine 注入地图 | 不冒充语义 LLM 分析或一般项目认知收益 |
| memory | 向该变体的共享知识写入显式 seeded memories，由真实检索进入 Runtime prompt | 不把候选数量或 seeded fixture 当真实跨会话经验复用 |
| routing | execute_proposal → 显式绑定 → 同一个 Platform.run | 不创建池、不更改 canonical 顺序、不因失败追加升级 |
| collaboration（显式选择） | 两个同任务片 Task／两个独立 Run，委派子目标 → 宿主验收工件 → Task.complete／depend → 协调任务消费真实依赖摘要 | 不把原生 success 当交付，不强行把 Worker 绑定为 Sub，不声称并行吞吐量收益 |
| full（显式选择） | 地图扫描＋seeded memory＋两阶段自适应路由＋上述真实协作交付 | 不声称已测所有插件、前端或真实模型的完整生产收益 |

API 为 `run_benchmark(cases, output, *, runtime, ..., execute=False, verifier=None)`；`BenchmarkCase` 描述明确初始文件与知识，`verifier(case, workspace)` 是可信宿主提供的独立 callback，必须返回 `Verification(true/false/null, evidence)`。成功必须有实际目标证据；不能返回 Agent 的 `success` 或只检查退出码。callback 自行对测试／外部进程设置有界时限，不能从不可信项目或 JSON 配置导入验收代码。CLI 只支持逐字节检查显式 `expected` 文件内容，不执行任意 scorer import。

routing 另需显式 `bindings`（CLI 在 manifest 中使用与 run-adaptive 相同的 RuntimeBinding JSON）和可选公开 `profiles`。初始 Runtime/model 在计划中保留；路由的模型变化是事先声明的实验处理，不从失败临时派生。绑定的时限不能超过本轮时限，也不能夹带 PTY 或不同访问权限。CLI 不导入 callable/executable，不提供升级许可开关。确定性 host callback 仅通过可信 SDK 绑定提供。

每个变体具有独立的全新 workspace 和 state home，不读前一组产物或共享 AgentOS 知识。**新目录不是 OS 沙箱**：同 Unix 用户的恶意原生程序可能越界读取其他目录，若实验需要抗恶意隔离、隐藏测试保密或严格可复现系统环境，应显式使用合适 OS 沙箱，并固定原生客户端配置。当前工具不是 SWE-bench Verified 执行器，也不包含其镜像或数据。

## 显式本地向量检索消融（SDK）

默认 `memory/full` 仅测显式种子知识＋SQLite FTS5，不能将其成绩称为 BGE／Qdrant 实验。可信宿主可传 `context_index_factory(path)`：执行器为每个 `memory/full` 样本提供新的 `state/vector-index` 路径，先写入该样本的种子知识，再将真实记忆 ID 交给索引的 `index(store, scope, record_ids)`，随后由同一 `Platform(context_index=...)` 构建真实 Run 上下文。其他变体不构造或消费这个索引；不同样本不复用知识库。

```python
# 从源码根目录使用 SDK；可选依赖及官方本地 ONNX 文件须事先准备，见 docs/CONTEXT.md。
from benchmarks.runner import BenchmarkCase, run_benchmark
from praxismesh.vectors import BGEM3ONNXEmbedder, QdrantMemoryIndex

case = BenchmarkCase("region", "查询区域代码并写入 answer.txt", {"input.txt": "区域查询"},
                     memories=("显式提供的评测知识：目标区域代码为 violet。",))

def local_index(path):
    return QdrantMemoryIndex(path, BGEM3ONNXEmbedder("/explicit/local/bge-m3-onnx", threads=2))

plan = run_benchmark([case], "/private/new-vector-experiment", runtime="codex",
                     variants=["memory"], context_index_factory=local_index)
# 默认只计划，不调用 local_index、不加载模型、不创建目录，也不启动 Runtime。
# 已有相应授权后，才添加 execute=True 和独立 verifier；full 仍需 bindings/handoff_verifier。
```

factory 是可信宿主代码，不可从 manifest 导入，CLI 不增加任意 callable 配置。返回对象使用现有 `QdrantMemoryIndex` 契约（`for_scope/index/close`）；构造失败由 factory 自行清理未返回的资源，成功返回后由执行器在正常、索引失败或 Runtime 失败时关闭。索引须确认全部显式 ID 已写入；索引阶段权限拒绝时停止本轮后续变体，不启动模型。不会下载权重、连接远程向量服务或读取业务知识库。

`plan.memory_retrieval` 记录配置选择，`result.vector_index` 记录该变体是否请求索引及实际索引收据，**不等于查询成功或收益证明**。查询的 available/degraded 与 FTS5 回退仍由 Context Engine 在实际 Runtime prompt 的 `retrieval.vector` 中报告；索引成功但查询降级不能冒充向量检索成功。需保存、核实实际请求上下文与独立结果，再作匹配实验比较。二维确定性 Embedding／合成 Runtime 测试仅验证连通性，不测 BGE 语义质量或模型收益。旧的 FTS pilot 不因新增接口而变成向量实验。

## 两阶段协作与完整组合

原有五组与默认 `native/platform` 选择保持不变；新增两组必须用 `--variant collaboration` 或 `--variant full` 显式选择。每个协作变体计划 **2 次** Runtime／程序执行，不是一次：`planned_attempts` 是变体样本数，`planned_runs` 是全部阶段预算。单例全部七组需显式 `--max-runs 9`，默认五次预算不会静默扩成九次。`native_invocations` 记录已核实的实际原生启动次数；任何阶段启动未知时为 null。程序阶段仍占用一个计划运行位置，不冒充已观测的原生启动，实际费用仍须独立证据。

协作 fixture 另需一个不同于总体目标的 `handoff_goal`，并提供独立工件验收：

```json
{
  "cases": [{
    "id": "two-stage",
    "goal": "读取 input.txt 和已委派完成的 handoff.txt，把原文、一个空格、大写文本写入 answer.txt，不换行",
    "handoff_goal": "仅将 input.txt 转成大写并写入 handoff.txt，不执行整体任务",
    "files": {"input.txt": "hello"},
    "handoff_expected": {"handoff.txt": "HELLO"},
    "expected": {"answer.txt": "hello HELLO"},
    "memories": ["文本转换只保留原有字符，不附解释。"]
  }],
  "bindings": {"sub": {"runtime": "codex", "options": {"timeout": 120}}}
}
```

```bash
# 默认只计划，准确报告 4 次阶段运行；没有原生调用或文件写入。
python benchmarks/runner.py collaboration.json --output /private/new-two-stage --runtime codex \
  --variant collaboration --variant full --max-runs 4 --timeout 120
# 已有相应数据、额度及原生授权后，才添加 --execute。
```

SDK 增加 `BenchmarkCase(..., handoff_goal=..., handoff_features=TaskFeatures(...))`，以及 `run_benchmark(..., handoff_verifier=callback)`。`handoff_features` 省略时使用同例的 `features`，**不是**根据逻辑角色硬编码模型等级。`full` 的两个阶段分别消费各自 features 和宿主绑定；还必须提供 seeded memories。SDK 的 handoff callback 签名仍是 `(case, workspace)`，必须独立读取实际工件并返回 `Verification`；不得只读取 Native success。计划不调用 callback，执行前缺少 callback 会报错；CLI 在计划阶段就要求非空 `handoff_expected`，并采用同一逐字节验证器，不导入代码。

第一阶段必须有可核实的成功 Run **且**宿主工件验证为 true，才由现有 `Task.complete` 正式完成源 Task，再通过 `Task.depend` 导出至多 4000 字符的验收摘要；第二阶段的真实 Platform 上下文消费该依赖。`delegate/progress` 使用现有同片消息事件。摘要仅为 data_only，不提高原生权限；CLI 只传已验证工件路径，不把隐藏 expected 答案注入模型。模型自行决定下一阶段或把同一目标改名重试均不属于这个入口。

委派工件验证失败、未知、异常或返回类型错误时，协调阶段不启动，总目标未验收保持 null，源 Task 不会被伪造为完成。第二阶段之后仍有独立总体 verifier；协调 Run 完成只让 Task 等待验收，不自动完成总体 Task。各阶段真实 Run、收据、usage、时长、独立验收和未执行阶段保留在 `stages / handoff_verification / unrun_stages`；原生报告成本只有所有阶段都明确时才求和，实际现金费用仍为 null。

此对照测量的是固定、串行两阶段交付及已实现 map/memory/routing 的组合，不是另一个 Agent 规划器、并行负载调度器或经验收益证明。它也不会重放已被拒绝的 Git Integration 任务。

## 原始结果与停止条件

- `plan.json`：完整预先声明的 case／variant、Runtime 和时限，不含假成绩。
- `CASE/VARIANT/workspace`：独立输入和真实产物；`state`：原生 stdout/stderr/events 与可选平台状态。
- `CASE/VARIANT/result.json` 与 `attempts.jsonl`：实际尝试的时长、退出码、错误、原生事实、独立验收与来源。
- `not-run.jsonl`：实际权限拒绝、启动未知或日志不可核实后没有执行的本轮全部剩余样本／变体；这些不是零时长测量，不进入尝试汇总。

一旦出现权限拒绝、启动未知或日志无法核实，本轮 pilot 停止全部后续样本和变体：拒绝可能属于整个宿主，不能假定换一个 case 就有权限。既有产物和日志保留，不能再以另一个模型／通道复跑；已经被拒绝的业务任务（包括 Git Integration）不能改名放进此执行器。非零退出与验收证据分别保留，可信宿主可能观察到目标已完成但进程后来失败，不能相互覆盖。scorer 异常保持 goal_verified=null。没有实际运行的样本、执行被杀或中途停止不能记为预测成功。

`cost_usd / human_interventions / knowledge_reuse` 默认 null：没有独立计费／干预／复用观测时，不填零，不按 token 或候选数编造。原生报告的 `total_cost_usd` 单独保存在 `observations.reported_cost_usd`，**不当作实际扣款**；原始 usage 与 receipt 保留，过大观测注明截断，完整信息仍在原生私有日志。进行成功任务成本比较前需要真实完整计费依据，不能将原生订阅折算成虚构现金成本。

所有时长均为本地 monotonic 实测，包含 fixture／平台准备和独立验收；另列 setup/execution_seconds。跨进程与源码状态不自动重连，不续跑旧输出目录，不隐藏失败重试。仅有这一组小样本不能证明平台提升，需要匹配的多任务／多周期对照和不确定性说明。

## 复用调研与验证

- [Inspect Tasks](https://inspect.aisi.org.uk/tasks.html) 与 [Setting Limits](https://inspect.aisi.org.uk/setting-limits.html)：采用 sample／solver／独立 scorer 分离、明确墙钟边界和保留异常样本的机制；不引入其完整模型执行框架来重造 AgentOS Runtime。
- [SWE-bench harness](https://github.com/SWE-bench/SWE-bench/blob/main/docs/reference/harness.md)：借鉴独立初始环境、产物验收和原始日志；其 Docker 镜像／完整数据准备超出本机小 fixture 范围，不自动下载。
- pytest 用于真实合成子进程的组件消费验证，不将这些合成结果宣传为模型 benchmark。没有复制上述项目源码。

```bash
python -m pytest tests/test_benchmark_runner.py tests/test_benchmark_metrics.py -q
```

## 汇总已有结果

```bash
python benchmarks/summarize.py /path/to/reviewed-attempts.jsonl
python -m pytest -q tests/test_benchmark_metrics.py
```

汇总器不执行 Runtime、不调用模型、不校验证据真实性。实验执行仍使用原生 Runtime 的权限、费用和工具审批，不得用基准名义绕过被拒绝的操作。

每行对应一次实际尝试，字段契约如下。下表是格式说明，不是实测记录。

| 字段 | 约束与含义 |
| --- | --- |
| `variant` | 对照组名称，例如 baseline 或 praxismesh；不得混合不同配置而不说明 |
| `task_id` | 同一目标在各组使用同一标识；不包含敏感源码或个人信息 |
| `attempt` | 从 1 开始的正整数；同组同任务不重复 |
| `goal_verified` | 必须显式填写 true／false／null；null 表示未能验证，不是失败或成功 |
| `acceptance_evidence` | 成功时必须给出独立目标验收证据的位置／说明；退出码不够 |
| `elapsed_seconds` | 本次尝试的有限非负实测时长 |
| `cost_usd` | 本次尝试实际成本；未知或官方用量无法换算时填 null，不填 0 |
| `human_interventions` | 非负整数；未记录时填 null |
| `process_exit_code` | 原始整数或 null，与目标验收分开 |

空白行被忽略，非法 JSON、重复尝试和无证据的成功记录都会导致退出码 2。来源必须人工审阅；不要将不可信生成内容直接当作验收事实。

## 指标口径

- Task Success Rate：任一尝试有独立目标成功证据的任务数／输入任务数。有任务最终验收未知时，聚合率返回 null，同时报告 unknown_tasks。
- Cost per Successful Task：输入的所有尝试成本（包括失败尝试）／成功任务数。任一尝试成本未知，或没有成功任务，返回 null。
- Time per Successful Task：所有输入尝试实测时长之和／成功任务数。它不是并行执行的总墙钟时间或吞吐量。
- Human Interventions：所有输入尝试的干预次数之和；缺失即返回 null。
- Repeated Failure：同任务连续两次明确失败时，后一次计为重复失败；除以全部尝试数得到 per-attempt 比率。未知验收会中断这段连续失败。
- Nonzero Process Exits：保留非零原始退出次数。退出 0 不证明目标完成，退出非零也不覆盖独立目标证据。

`cost_complete` 只表示输入收据中的成本字段已知，不证明收据集合覆盖了全部历史。汇总器不检查遗漏的任务、缺号尝试或实验中途被丢弃的样本。

## 开始真实对照前

1. 固定源码版本、任务清单、初始仓库状态、独立验收方法、模型／Runtime 与权限配置。记录不能固定的实际服务模型、账号、用量、费用为未知，不从别名推断。
2. 两组使用匹配任务、工具权限与预算，分别使用干净隔离的工作副本。不能先让一组看另一组产物、隐藏失败重试，或只保留成功样本。
3. 先跑有界样本测资源、时长与实际费用，再决定后续规模。真实模型调用、付费回退或生产操作需要相应授权。
4. 保存每次尝试的实际错误、原始退出码、目标验收证据、耗时及官方用量。保留失败和未知结果；被杀掉的运行是未测完，不是预测成功。
5. 汇总并说明任务覆盖、重复次数、不同任务难度与不确定性。单次样本不能证明普遍收益；没有匹配对照就不作因果比较。

原始记录默认留在本地平台数据目录或另选的私有实验目录，不提交生产会话、账号、密钥和业务数据到 GitHub。本目录只有工具、协议说明和合成单元测试。
