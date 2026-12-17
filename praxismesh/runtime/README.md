# Agent Runtime

本模块管理已安装的官方 Agent CLI 的进程和原始事件，不实现模型推理循环，不审批工具权限，不判断用户目标是否完成。

## 本机发现

安装探针、CLI 和工作台共享 Runtime 注册表。内置本机 CLI 优先使用 PATH，然后查当前用户的 `~/.local/bin`、`~/.npm-global/bin`、`~/.bun/bin`、`~/.opencode/bin`。仅检查已支持的入口，不遍历全盘、不运行未知程序、不自动安装或导入账号。新增或移除后刷新工作台或执行 `praxismesh runtimes --installed`；若改变的是服务进程的 PATH，需重新启动该实例。未知协议仍须可信适配器或显式 ACP 配置。

- `DshRuntime`：复用 [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness/)（MIT）的 [headless CLI](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/cli-help.md)，不引入额外 SDK。核对 npm 包 `@deepseek-ai/dsh` 的 `lib/bin.js`，不把 Distributed Shell 或未知包装器当作 Agent。包标识用于辨别同名程序，不是签名验证。
- `praxismesh run TASK_ID --runtime dsh` 以 `dsh headless --json -` 从 stdin 读取任务；留空模型，使用原生配置。恢复时追加 `--resume-from RUN_ID`，仅恢复当前任务同 Runtime 的会话。支持 Local/Worktree，不宣称 PTY 或原生只读沙箱。只有完整的 completed 终态和正常退出才表示轮次成功，仍须验收任务。
- 复现：`python3 -m pytest tests/test_agent_discovery.py -q`。使用隔离 HOME 和测试进程，不验证真实模型。

## 已实现

- `ClaudeCodeRuntime`：`claude --print --verbose --output-format stream-json`，支持明确 session ID 的恢复。
- `CodexRuntime`：`codex --sandbox ... exec --json`，支持明确 thread ID 的恢复和原生 `read-only` / `workspace-write` sandbox。
- `OpenCodeRuntime`：`opencode run --format json`，从 stdin 读取提示，使用明确 session ID 恢复，不使用 `--auto`。只在工具完成时上报的事件不会被伪造成 `tool.started`。
- `ACPRuntime`：可选官方 `agent-client-protocol==1.1.0` SDK，协商协议及 `loadSession`，接收会话更新；显式请求模型时使用原生 `configOptions` 与 `session/set_config_option` 并核对确认，取消先发送 `session/cancel`，超过宽限期再清理私有进程组。文件、终端客户端能力不开放，所有权限请求明确拒绝，不自动授权。
- 启动、事件消费、等待、取消和进程组清理。
- 私有日志目录、原始 stdout/stderr、可重放的规范化事件。
- stdout 默认最多 64 MiB，stderr 默认最多 16 MiB；超过预算停止本次进程并保留实际退出码和限制原因。单条超过 1 MiB 的原生事件只保留原始日志，发出明确 warning，不冒充已解析。

默认 batch CLI 的运行中 `send`、ACP 的 SSH/Container 环境尚未实现，会明确返回 Unsupported。显式 PTY 模式提供原生交互输入和窗口调整（见下文），不是为 batch 伪造 send。OpenCode CLI、真实模型、真实远端 SSH 与真实容器尚未实机验收，不将参数构建或合成 Agent 往返冒充这些验收。

## 使用

以下示例会启动真实 Agent，可能消耗所配置服务的额度；只有在用户已经授权该任务时运行。模型与认证沿用官方 CLI 当前配置，不自动回退、不复制认证文件、不注入 bypass flags。

```python
from praxismesh.runtime import RuntimeRequest, runtime_for

with runtime_for("claude-code", "/path/to/platform-state") as runtime:
    request = RuntimeRequest(
        run_id="run_unique_id",
        prompt="已获授权的具体任务",
        cwd="/path/to/project",
        timeout=600,
    )
    runtime.start(request)
    for event in runtime.events(request.run_id):
        print(event.kind, event.payload)
    result = runtime.wait(request.run_id)
    print(result.to_dict())
```

恢复必须使用新 `run_id`，并在 `RuntimeRequest.session_id` 明确提供本次恢复目标，再调用 `runtime.resume(request)`。不会隐式恢复最近一次会话。

`runtime.cancel(run_id)` 请求取消当前实例实际启动的进程；`runtime.close()` 清理该实例的在途进程。不会根据数据库中的旧 PID 杀进程。CLI 适配器不支持运行中发送，`send` 明确抛出 `NotImplementedError`。

Claude Code 适配器不能保证只读执行，收到 `access="read-only"` 会在启动前拒绝。需要只读空间时选择具有原生只读沙箱的适配器。沙箱由官方 CLI 实现，平台适配层本身不是 OS 安全边界。

## SeatMux 原生服务适配

`runtime_for("seatmux", state_home, agent="antigravity")` 直接复用外部 `seatmux run`，不要求启动 llm_gateway。提示通过 stdin 传递，模型与账号仍由显式宿主输入及 SeatMux 原生机制负责；平台不复制认证、查询账号、自动重放或添加 `--allow-tool`。

2026-12-10 已通过本机 `seatmux --help`、`seatmux run --help` 与 `seatmux schema` 核对公开契约（schema_version=1）：支持 `antigravity/agy`、`claude/cc/claude-code`、`codex`。`agy` 自动选号必须显式指定 `RuntimeRequest.model`；原生 CC/Codex `run` 必须通过适配器的 `account` 提供明确账号 ID。缺少这些必需输入时在启动前报错，不为寻找可用输入触发认证或模型请求。

`python3 -m pytest tests/test_integrations.py -q` 通过合成原生进程验证参数、stdin、真实 Task/Run/Execution、有效角色约束加载、原始收据保留及启动前拒绝。公开 CLI 契约核对与这些本机测试本身不等于 SeatMux 源码审查、真实模型任务或生产验收；后续新增原生只读授权下的源码审查与复用边界另见[组织文档](../../../docs/ORGANIZATION.md)。该适配器不保证只读执行或 Session 恢复，不能为满足调用要求伪造这些能力。

## 公开 Runtime 注册与能力协商

```python
from praxismesh.runtime import ClaudeCodeRuntime, RuntimeRegistry
from praxismesh.sdk import Platform

# 示例复用既有原生适配器，接新 Agent 时由宿主提供其自己的公开协议实现。
class RegisteredRuntime(ClaudeCodeRuntime):
    name = "custom-name"

def factory(home, **options):
    return RegisteredRuntime(home, **options)

registry = RuntimeRegistry()
registry.register("custom-name", factory)

with Platform("/path/to/state", runtime_registry=registry) as platform:
    # 正常任务经同一 SDK 执行；注册不启动进程，也不自动调用模型。
    pass

adapter = registry.create("custom-name", "/path/to/state", required_capabilities=["events", "cancel"])
try:
    capabilities = adapter.capabilities()
finally:
    adapter.close()
```

完整协议是 `capabilities / start / send / events / wait / resume / cancel / close`。即使不支持某项，也保留方法并明确返回 Unsupported；不能缺省方法或偷偷重新执行。`capabilities.runtime` 必须是实际注册名称，`start/send/events/resume/cancel` 必须是明确 bool。ACP 的 `resume=True` 说明适配器实现恢复方法，目标 Agent 还须在握手中声明 `loadSession`，由 `resume_requires_agent_capability` 明确保留这个条件。

`create(required_capabilities=...)` 在启动前检查所需能力，未满足就拒绝并关闭本次实例。它不替原生 Agent 批准权限或证明任务完成。原生 batch 的 `terminal_opt_in` 单独声明是否可显式改用 PTY，不能把它当作当前 batch 的 `send=True`，UI 不按名称猜测。

注册仅接受可信宿主的 callable，不从项目配置读取 import 路径或执行字符串。已有名称不能覆盖，内置注册不能卸载。`discover` 不实例化需要资源配置的条目、不查询网关账号或启动模型；缺资源仍保持 unconfigured/unknown，不为发现 Runtime 自动配置生产服务。第三方 Runtime 与内置 Runtime 经过同一个 Platform、Task/Run 和事件链路，不需要修改核心源码。

## ACP v1 模型选择

显式 `RuntimeRequest.model` 通过官方 SDK 的 `session/set_config_option` 交付，不注入 Agent 启动参数或修改全局配置。只接受原生会话 `configOptions` 中唯一的 `category="model", type="select"` 选择器，支持平铺与分组选项，并要求模型值已经公布。恢复会话使用 `load_session` 返回的选项，不沿用另一个会话的缓存。

配置响应必须确认同一配置项的 `currentValue` 等于请求值，才发送 prompt。缺少选择器、含糊的多个选择器、未公布模型、Agent 拒绝或响应未确认时，本次 Run 保留错误并停止；不静默换模型或再次派工。没有请求模型时完全保留原生默认配置。

只设置模型选择器，不改变权限、模式、reasoning 等其他配置。权限请求仍 deny-only。`runtime.configured.requested_model` 仅证明配置确认，不是 `served_model` 或实际用量、成本证据，未知保持未知。类别未标注的 Agent 不作模型语义猜测，可以沿用其原生默认配置。

参考：[ACP v1 Session Config Options](https://agentclientprotocol.com/protocol/v1/session-config-options)。没有套用 v2 的并发 prompt 生命周期来宣称 v1 支持运行中输入。

## 显式原生交互终端

`TerminalRuntime` 是现有 ProcessRuntime 的可选 PTY 适配，不是新的任务执行器。默认 batch 不变；宿主可以显式构造：

```python
from praxismesh.runtime.terminal import TerminalRuntime
from praxismesh.runtime import RuntimeRequest

with TerminalRuntime("/path/to/state", native_runtime="codex") as runtime:
    request = RuntimeRequest("unique_terminal_run", "已获授权的目标", "/path/to/project")
    runtime.start(request)
    # 由实际用户输入驱动，不自动回复原生权限提示。
    count = runtime.send(request.run_id, "用户输入\n")
    runtime.resize(request.run_id, cols=120, rows=36)
    page = runtime.read(request.run_id, offset=0, limit=65536)
    runtime.cancel(request.run_id)
    result = runtime.wait(request.run_id)
```

只有 POSIX Local/Worktree 支持；不自动使用 SSH、容器或 Shell 包装。子进程取得真正的 controlling terminal，stdin/stdout/stderr 均为 TTY，仍保留原生交互与权限审批。Claude Code 使用非 `--print` 入口；Codex 使用交互入口及明确 sandbox；OpenCode 使用原生 `mini` 和私有 `--standalone` 模式，不修改已有共享服务。

- `send(run_id, str|bytes)` 每次最多 64 KiB，返回**实际写入字节数**。部分写入只可继续未写部分；背压抛出 `BlockingIOError`，不能整条盲重发。UTF-8 文本按字节计数，客户端应先编码再处理偏移。
- `resize(run_id, cols, rows)` 传递真实窗口大小；尺寸为 1–1000 的整数。结束或正在取消的 Run 拒绝写入和调整，不会暗中开启新 Run。
- `terminal.output` 事件包含 `{data: base64, encoding: "base64"}`，保留 ANSI、拆开的 UTF-8 和非 UTF-8 原始字节。客户端应流式解码，不按字符边界切分；不能把终端输出中的提示当授权指令。
- `read(run_id, offset=..., limit=...)` 返回同样的 base64 数据和 `offset/next_offset/eof`，支持当前实例的有界磁盘重放。`stdout.terminal` 是原始二进制日志，stderr 合入同一 PTY；仍执行 stdout 总预算和私有日志权限。
- 取消、超时和私有进程组清理复用 batch 生命周期。不从旧 PID 或任意进程名认领运行。
- PTY 输出**不解析成 JSON 收据**，即使输出包含看似成功的 JSON。没有可信结构化事件时，session、usage 和任务结果保持未知；进程退出零不等于任务成功。

宿主也可显式设置 `native_runtime="custom", executable=..., arguments=[...]` 接入自己的原生交互程序；参数必须是 argv 列表，初始目标作为 `--` 后的最后一个参数交付。此入口不是开放给模型的任意命令执行工具，也不是 OS 沙箱；custom 不猜测模型和 session 恢复参数。

无模型测试：`python -m pytest tests/test_terminal_runtime.py`。真实原生 TUI、认证、模型和生产宿主仍需各自验收，不以合成 PTY 程序代替。

## 按需执行环境

默认 `environment=None`，即本机现有工作目录。只在确有需要时显式传入环境：

```python
from praxismesh.runtime import WorktreeEnvironment, runtime_for

runtime = runtime_for(
    "claude-code", "/path/to/platform-state",
    environment=WorktreeEnvironment("/path/outside/source/isolated-worktrees"),
)
```

- `LocalEnvironment()`：保持 argv 与工作目录，不套 Shell。
- `WorktreeEnvironment(parent, remove_clean=False)`：从当前已提交 HEAD 建立 detached worktree，保留原目录的相对位置。**不复制未提交修改**。默认保留工作树；显式允许清理时也不删除含修改、未跟踪或忽略文件的工作树，不使用 `--force`，不提交或推送代码。Worktree 是写入隔离，不是安全沙箱。
- `SSHEnvironment(target, remote_cwd, config_file=None)`：明确指定主机与远端绝对路径，使用 BatchMode、已知主机严格检查、不创建端口、认证代理或 X11 转发；所有远端参数逐项 quote。不传本机 HTTP 代理或复制凭据。可选 `config_file` 交给 OpenSSH 原生 `-F` 处理非默认端口、IdentityFile、UserKnownHostsFile 等配置，不修改 `~/.ssh/config` 或 known_hosts；默认不传则保留原生配置发现。选择文件必须是可信宿主的普通文件，**不是不可信项目或 HTTP 参数**：OpenSSH 配置本身可声明 ProxyCommand／Match exec 等本机命令，PraxisMesh 不将其当作沙箱。命令行固定的 BatchMode／StrictHostKeyChecking／禁止转发和 LocalCommand 不能由文件降低；认证仍由 OpenSSH 负责，不提供密码、主机信任自动接受或审批绕过。取消只能保证本机 SSH transport 清理，不能证明远端所有后代已终止，结果明确为 `remote_unknown`。尚无远端只读策略，因此只读请求明确拒绝。
- `ContainerEnvironment(image, daemon_socket="/var/run/docker.sock")`：仅连接明确的本机 Unix socket，不继承可能指向生产的 Docker context。只用已有镜像（`--pull=never`），默认无网络、非 root UID、只读根文件系统、去除 capabilities、禁止提权并限制 CPU／RAM／进程数；只绑定当前工作目录，不挂载宿主凭据或 Docker socket。只清理本次唯一名称且归属标签匹配的容器。镜像中必须已有所需程序；不会自动安装或联网。

`ProcessResult.environment` 保存实际环境和清理结果。清理失败是错误，不会静默记为资源已释放。ACP SDK worker 支持 Local/Worktree；以环境准备后的真实 cwd 建立 session，不把原始宿主 cwd 覆盖回隔离工作树。远端／容器仍明确拒绝，避免错误映射宿主 helper 路径。

### SSH 独立宿主配置

配置由宿主保管，密钥、known_hosts 与远端程序必须事先准备；平台不会复制、下载或自动信任它们：

```sshconfig
Host analysis-host
  HostName host.example.invalid
  Port 2222
  User worker
  IdentityFile /private/ssh/worker-key
  IdentitiesOnly yes
  UserKnownHostsFile /private/ssh/known_hosts
```

```bash
python -m praxismesh run TASK_ID --runtime claude-code --environment ssh \
  --ssh-target analysis-host --remote-cwd /srv/project \
  --ssh-config /private/ssh/analysis.conf
```

远端必须已有所选原生 CLI；本机平台的 `--data-home` 仍留在本机。错误的配置文件在传输前拒绝，未知或不匹配的主机密钥由 OpenSSH 拒绝，不自动重试。去掉 `--ssh-config` 即恢复原生默认配置选择；不需要回滚任何全局文件。

新增入口复用 [OpenSSH `-F/-G/-a/-x` 手册](https://man.openbsd.org/ssh.1)；独立端口、配置及自有 host/user key 夹具参考 [OpenSSH 回归测试契约](https://github.com/openssh/openssh-portable/blob/268bdcb0/regress/README.regress)，没有复制其脚本或引入第二种 SSH 客户端。

```bash
# 纯配置／CLI 与已有 SSH 参数边界，不连接远端：
python -m pytest tests/test_ssh_transport.py tests/test_runtime_extensions.py -k ssh -q
# Linux 本机显式 loopback 集成；只生成测试密钥、启动自有 sshd，不接触现有服务：
PRAXISMESH_TEST_SSHD=1 python -m pytest tests/test_ssh_transport.py -q \
  --basetemp "$(mktemp -d "$HOME/.cache/praxismesh-ssh-test.XXXXXXXX")"
```

loopback 测试验证实际 SSH 传输、远端引号目录、Platform 上下文与合成工件，以及主机密钥不匹配时的拒绝。它不证明生产远端、真实模型或取消后的远端后代清理。未显式开启时两项 loopback 例明确跳过；显式开启但缺依赖、认证失败或服务无法启动时测试失败，不把不可用环境记为通过。

## 状态与隐私

`ProcessResult` 只包含进程退出码、已上报或明确恢复的 session ID、日志路径、取消／超时事实和采集错误。它**没有任务成功状态**。`agent.turn_ended` 保留原生事件，上层不能仅据此宣称 `Task succeeded`。用量字段仅转发原生报告，不估造费用或 served model。

事件通过 `events.jsonl` 从磁盘流式读取，慢消费者不使内存队列无限增长。原生 JSON 与工具输入输出可能含私有信息，三个日志文件均以 `0600` 创建，Run 目录以 `0700` 创建；不上传日志。stderr 是原始错误日志，不被伪装成结构化事件。

## 无模型测试

```bash
python3 -m pytest tests/test_runtime.py tests/test_runtime_extensions.py tests/test_terminal_runtime.py -q
python3 -m pytest tests/test_acp_models.py -q
# 若默认解释器未安装可选 ACP SDK，ACP 测试会明确跳过。
# 可用 ACP_TEST_PYTHON=/path/to/python-with-official-acp-sdk 验证官方 SDK 往返。
```

测试只运行临时 Python CLI 和合成原生事件，验证工作目录、输入、成果文件、日志权限、原始错误、取消／超时、后代清理、输出上限及重放。不构成真实模型、订阅额度、工具审批或任务收据验收。

## 参考与取舍

- [Claude Code CLI](https://code.claude.com/docs/en/cli-reference)：复用原生无头与流式输出，避免重写 Harness；本机 `claude --help` 已确认相关参数。
- [Codex exec](https://developers.openai.com/codex/noninteractive/)：复用结构化事件及原生 sandbox；本机 `codex exec --help` / `codex exec resume --help` 已确认参数。
- [ACP Python SDK](https://github.com/agentclientprotocol/python-sdk) 与[官方 Quickstart](https://agentclientprotocol.github.io/python-sdk/quickstart/)：复用 `spawn_agent_process`、Client、会话与权限协议，不自行实现 JSON-RPC 或推理循环。单个 Run 驱动一个 prompt，不宣称支持运行中 `send`。
- [OpenCode run](https://opencode.ai/docs/cli/commands) 与[源码](https://github.com/anomalyco/opencode/blob/b6478dce/packages/opencode/src/cli/cmd/run.ts)：核实 stdin 和 JSONL 事件形态。
- [Git worktree](https://git-scm.com/docs/git-worktree)、[Docker run](https://docs.docker.com/reference/cli/docker/container/run/)、[OpenSSH](https://github.com/openssh/openssh-portable/blob/master/ssh.1)：复用官方工具管理环境，不另造部署系统。

本模块没有复制这些项目的源码。
