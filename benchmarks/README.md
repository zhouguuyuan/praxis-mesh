# 可复现对照实验

提供有界执行器 `runner.py` 与已有 JSONL 汇总器 `summarize.py`。执行器默认只生成计划，不调用模型；没有真实模型 baseline／AgentOS 对照结果，不宣称成本、成功率或耗时收益。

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

## 五组实际消费的能力

| variant | 实际路径 | 不作的推断 |
| --- | --- | --- |
| native | 同一个原生 Runtime Adapter 的 start/wait，初始 prompt 直接为目标 | 不是去掉所有 adapter 开销的裸 CLI 基线 |
| platform | 全新 Platform／Task／Run，调用 Platform.run | 不把进程结束当 Task 验收 |
| map | 在该变体工作副本执行 scan，再由真实 Context Engine 注入地图 | 不冒充语义 LLM 分析或一般项目认知收益 |
| memory | 向该变体的共享知识写入显式 seeded memories，由真实检索进入 Runtime prompt | 不把候选数量或 seeded fixture 当真实跨会话经验复用 |
| routing | execute_proposal → 显式绑定 → 同一个 Platform.run | 不创建池、不更改 canonical 顺序、不因失败追加升级 |

API 为 `run_benchmark(cases, output, *, runtime, ..., execute=False, verifier=None)`；`BenchmarkCase` 描述明确初始文件与知识，`verifier(case, workspace)` 是可信宿主提供的独立 callback，必须返回 `Verification(true/false/null, evidence)`。成功必须有实际目标证据；不能返回 Agent 的 `success` 或只检查退出码。callback 自行对测试／外部进程设置有界时限，不能从不可信项目或 JSON 配置导入验收代码。CLI 只支持逐字节检查显式 `expected` 文件内容，不执行任意 scorer import。

routing 另需显式 `bindings`（CLI 在 manifest 中使用与 run-adaptive 相同的 RuntimeBinding JSON）和可选公开 `profiles`。初始 Runtime/model 在计划中保留；路由的模型变化是事先声明的实验处理，不从失败临时派生。绑定的时限不能超过本轮时限，也不能夹带 PTY 或不同访问权限。CLI 不导入 callable/executable，不提供升级许可开关。确定性 host callback 仅通过可信 SDK 绑定提供。

每个变体具有独立的全新 workspace 和 state home，不读前一组产物或共享 AgentOS 知识。**新目录不是 OS 沙箱**：同 Unix 用户的恶意原生程序可能越界读取其他目录，若实验需要抗恶意隔离、隐藏测试保密或严格可复现系统环境，应显式使用合适 OS 沙箱，并固定原生客户端配置。当前工具不是 SWE-bench Verified 执行器，也不包含其镜像或数据。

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
| `variant` | 对照组名称，例如 baseline 或 agentos；不得混合不同配置而不说明 |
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
