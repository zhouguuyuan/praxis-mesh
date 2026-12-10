# Agent Runtime

本模块管理已安装的官方 Agent CLI 的进程和原始事件，不实现模型推理循环，不审批工具权限，不判断用户目标是否完成。

## 已实现

- `ClaudeCodeRuntime`：`claude --print --verbose --output-format stream-json`，支持明确 session ID 的恢复。
- `CodexRuntime`：`codex --sandbox ... exec --json`，支持明确 thread ID 的恢复和原生 `read-only` / `workspace-write` sandbox。
- `OpenCodeRuntime`：`opencode run --format json`，从 stdin 读取提示，使用明确 session ID 恢复，不使用 `--auto`。只在工具完成时上报的事件不会被伪造成 `tool.started`。
- `ACPRuntime`：可选官方 `agent-client-protocol==1.1.0` SDK，协商协议及 `loadSession`，接收会话更新；取消先发送 `session/cancel`，超过宽限期再清理私有进程组。文件、终端客户端能力不开放，所有权限请求明确拒绝，不自动授权。
- 启动、事件消费、等待、取消和进程组清理。
- 私有日志目录、原始 stdout/stderr、可重放的规范化事件。
- stdout 默认最多 64 MiB，stderr 默认最多 16 MiB；超过预算停止本次进程并保留实际退出码和限制原因。单条超过 1 MiB 的原生事件只保留原始日志，发出明确 warning，不冒充已解析。

运行中 `send`、ACP 模型选项协商、ACP 的非 Local 环境尚未实现，会明确返回 Unsupported。OpenCode CLI、真实模型、真实远端 SSH 与真实容器尚未实机验收，不将参数构建或合成 Agent 往返冒充这些验收。

## 使用

以下示例会启动真实 Agent，可能消耗所配置服务的额度；只有在用户已经授权该任务时运行。模型与认证沿用官方 CLI 当前配置，不自动回退、不复制认证文件、不注入 bypass flags。

```python
from agentos.runtime import RuntimeRequest, runtime_for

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

## 按需执行环境

默认 `environment=None`，即本机现有工作目录。只在确有需要时显式传入环境：

```python
from agentos.runtime import WorktreeEnvironment, runtime_for

runtime = runtime_for(
    "claude-code", "/path/to/platform-state",
    environment=WorktreeEnvironment("/path/outside/source/isolated-worktrees"),
)
```

- `LocalEnvironment()`：保持 argv 与工作目录，不套 Shell。
- `WorktreeEnvironment(parent, remove_clean=False)`：从当前已提交 HEAD 建立 detached worktree，保留原目录的相对位置。**不复制未提交修改**。默认保留工作树；显式允许清理时也不删除含修改、未跟踪或忽略文件的工作树，不使用 `--force`，不提交或推送代码。Worktree 是写入隔离，不是安全沙箱。
- `SSHEnvironment(target, remote_cwd)`：明确指定主机与远端绝对路径，使用 BatchMode、已知主机严格检查、不创建转发；所有远端参数逐项 quote。不传本机代理或复制凭据。取消只能保证本机 SSH transport 清理，不能证明远端所有后代已终止，结果明确为 `remote_unknown`。尚无远端只读策略，因此只读请求明确拒绝。
- `ContainerEnvironment(image, daemon_socket="/var/run/docker.sock")`：仅连接明确的本机 Unix socket，不继承可能指向生产的 Docker context。只用已有镜像（`--pull=never`），默认无网络、非 root UID、只读根文件系统、去除 capabilities、禁止提权并限制 CPU／RAM／进程数；只绑定当前工作目录，不挂载宿主凭据或 Docker socket。只清理本次唯一名称且归属标签匹配的容器。镜像中必须已有所需程序；不会自动安装或联网。

`ProcessResult.environment` 保存实际环境和清理结果。清理失败是错误，不会静默记为资源已释放。ACP SDK worker 当前仅支持 Local，避免把宿主的 helper 路径或原工作目录错误映射到远端／容器。

## 状态与隐私

`ProcessResult` 只包含进程退出码、已上报或明确恢复的 session ID、日志路径、取消／超时事实和采集错误。它**没有任务成功状态**。`agent.turn_ended` 保留原生事件，上层不能仅据此宣称 `Task succeeded`。用量字段仅转发原生报告，不估造费用或 served model。

事件通过 `events.jsonl` 从磁盘流式读取，慢消费者不使内存队列无限增长。原生 JSON 与工具输入输出可能含私有信息，三个日志文件均以 `0600` 创建，Run 目录以 `0700` 创建；不上传日志。stderr 是原始错误日志，不被伪装成结构化事件。

## 无模型测试

```bash
python3 -m pytest tests/test_runtime.py tests/test_runtime_extensions.py -q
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
