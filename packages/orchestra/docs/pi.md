# Pi 作为 Super

适用于 Linux、Pi coding agent 0.73.1 和已配置的本机 Orchestra。Pi 保留会话、工具与项目规则；Orchestra 管理模型池与执行策略。不依赖 Pi 内建子代理。Super 通过 Orchestra 启动独立的 Pi 无头进程，叶子 Sub 不再派发。

工具只将筛选后的结果或固定失败分类发给 Super；失败仍标为工具错误。完整收据、失败时的标准错误和无法解析的输出保存在本地工具 `details`，可能随会话落盘。分享日志前先脱敏。只有收据明确报告 `tool_errors=0` 且满足执行契约才转发子任务自述。错误计数缺失时保留为未知，须自行核查产物。旧版 CLI 若缺少进程退出、清理状态或请求别名等必要字段，示例会返回 `contract_mismatch`，请先核对 CLI 版本和实际产物，不要重派。

## 安装与撤回

1. 确认 `~/.local/bin/orchestra url` 返回所选本机实例的 `http://127.0.0.1:端口`，Super 池已通过 Messages 验收。确认 `orchestra sub --harness pi --host-channel gateway --dispatch-plan` 的顺序与预算。计划不会验证额度。**扩展拥有本机用户权限**，只在可信目录使用；确认现有池的费用与权限符合要求。
2. 检查 `examples/pi/orchestra.ts`，备份原有 Pi 配置。将此文件复制到 `~/.pi/agent/extensions/orchestra.ts`，不要覆盖同名自定义文件。无需复制任何厂商凭据。扩展在启动时取实例地址；切换实例后重新启动 Pi。
3. 把以下字段合入 `~/.pi/agent/settings.json`，不是覆盖整个配置。`retry` 是 Pi 全局设置，两个层次均禁用自动重试，避免失败后重复调用；如其他 provider 需要不同设置，可通过 `PI_CODING_AGENT_DIR` 单独配置。

```json
{
  "defaultProvider": "orchestra",
  "defaultModel": "agentos-superior",
  "defaultThinkingLevel": "high",
  "retry": {"enabled": false, "provider": {"maxRetries": 0}}
}
```

4. `pi --list-models orchestra` 后在项目中启动 `pi`，使用 `/sub-plan`。验收请求应当要求读取一个只有本机测试文件才包含的随机串，确认工具事件和最终回复，而不只看模型列表。真实请求会消耗所选池的额度。撤回时将扩展移出发现目录，恢复原先字段并重启 Pi，不动已有会话或网关配置。

## 可选：匿名公开检索

[检索扩展示例](../examples/pi/research.ts) 独立于派工扩展，不随网关安装。仅在允许向第三方发送**公开词汇**时启用。`web_search` 默认使用 Exa；明确限流时按 `Retry-After` 在本机冷却，缺少有效期限时等 60 秒。冷却中，或 [Exa MCP](https://github.com/exa-labs/exa-mcp-server) 超时、连接中断、返回 HTTP 408/502/503/504 时，名称明确的 API / SDK 文档查询优先用 Context7，同名文档未命中或文档服务不可用时，以及其他查询，使用 Bing RSS 摘要。临时网络故障不写限流记录。35 秒总预算内，Exa 最多 16 秒、备用文档最多 7 秒、RSS 最多 10 秒，避免首个超时耗尽全部时间。备用检索成功只标明实际来源，不重复输出倒计时，也不代表 Exa 已恢复。备用检索也失败时才显示完整诊断。查询中有 `site:example.org` 形式的独立域名条件时，备用检索跳过 Context7，只保留 Bing RSS 中该域名或其子域名的链接，无匹配时明确报错。`library_docs` 始终只用 Context7。首次没有缓存不是错误；验证页不是搜索结果。不会为 Exa 的 401/403 切换来源。

Linux 示例要求 Python ≥3.12、[MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) `>=1.30,<2`（MIT）和 [HTTPX](https://github.com/encode/httpx) `>=0.27,<1`（BSD-3-Clause）。检查 `examples/pi/research.ts` 的 Python 路径（默认是 uv 安装的 PraxisMesh 工具环境）和 `examples/pi/public_research.py` 的 `PROXY`（默认 `http://127.0.0.1:7890`）。不继承代理环境变量，不读取认证配置。只在可信目录启用，输入过滤不能代替隐私审查；远端结果不可信。冷却文件 `~/.cache/pi-public-research/exa-until` 只记录到期时间，Pi 自己仍可能保存调用记录。

在 `packages/orchestra/` 中先运行离线测试；确认目标不存在再安装。已有同名文件时不要覆盖。

```bash
python="$HOME/.local/share/uv/tools/praxismesh/bin/python"
"$python" -I -B -m unittest discover -s examples/pi/tests -p 'test_*.py'
agent="${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}"
mkdir -p "$agent/lib" "$agent/extensions"
cp -n examples/pi/public_research.py "$agent/lib/"
cp -n examples/pi/research.ts "$agent/extensions/"
```

用 `/reload` 加载。获准联网后可用 `web_search` 查询 `HTTPX API documentation`，核对实际链接和来源。撤回时只移走本次安装的两个文件并重新加载，不改网关或模型设置。

## 派工 API

- Pi 以 `-nc` 或 `--no-context-files` 启动时，配套扩展设置 `ORCHESTRA_PI_NO_CONTEXT_FILES=1`，由 Pi 执行器给叶子 CLI 增加原生 `--no-context-files`。这会关闭自动加载 AGENTS.md / CLAUDE.md，不禁止获准的显式文件读取，也不是沙箱。需同步更新扩展与执行器；其他执行器不使用该变量。

- 宿主 `--harness pi` 默认使用 `--executor auto` → `pi`。扩展向子进程声明 `ORCHESTRA_HOST=pi` 和 `ORCHESTRA_HOST_CHANNEL=gateway`，因此 Pi 的 Bash 和继承环境的 PraxisMesh 入口也能识别。显式参数优先；不从模型名猜宿主。其他宿主和无声明的脚本保留 `target` 行为。可显式选 `target`、`pi`、`claude-code`、`gemini` 或 `agy`；指定执行器时不会自动换客户端。
- 不指定 `--model`：一次 `pi --mode json -p --no-session` 请求 `orchestra/agentos-subordinate`。**Pi 执行工具，网关选择推理后端**。官方桥可能在网关内调用原生 CLI，SeatMux 可能使用 ACP；它们不是替代 Pi 的任务执行器。目标顺序是候选，不是命中证据。若执行策略不允许整个别名可能使用的通道或方式，启动前拒绝。不要重放。
- `--model` 是目标 ID，不是模型名。Pi 只可直连有 Messages 别名的 HTTP 目标。固定原生或 SeatMux 目标会报 `incompatible_executor`；确实需要目标自身客户端时才显式选 `--executor target`。`--sub-only` 进一步约束为非空 canonical Sub 池内的叶子任务。
- 只读计划：`GET /admin/sub-dispatch?harness=pi&host_channel=gateway&executor=auto`，可加 `target_id`；不接收任务、目录或提示词。CLI `--dispatch-plan` 和本地执行共用下列选择规则，计划不代表准入或已执行。

```python
from orchestra.dispatch import Dispatch
from orchestra.sub_executor import SubTask

route = Dispatch(harness="pi", host_channel="gateway", executor="auto", sub_only=True)
plan = route.plan(cfg)  # cfg 为所选实例的 GatewayConfig；继承宿主可用 Dispatch.from_env()
# 仅在任务获准后调用一次：
# receipt, code, diagnostic = route.run(cfg, SubTask(prompt, cwd, timeout=60))
```

PraxisMesh 的 `runtime_for("orchestra", home, harness="pi", host_channel="gateway", executor="auto", sub_only=True)` 将选项交给绑定的 managed CLI。使用新版 Orchestra 和 Pi 扩展配套部署，不需要将 Orchestra 导入平台核心。它不是在平台内另装一个名为 `pi` 的 Runtime。

## 派发边界

`orchestra_sub` 的 `task` 写目标、只读范围或独占文件、验收命令、预算；可选 `timeout` 为 1–3600 秒，默认 600 秒，仍受 CLI 策略约束。Pi 可以在同一轮并行发多个调用，每会话最多四个在途；它会等本轮工具返回，不是后台任务队列或跨会话总量限制。CLI 从 stdin 读取任务；正文不能为空或全为空白，按 UTF-8 计入 `--sub-only` 追加的契约后最多 2 MiB。收到 `invalid_prompt` 时检查输入管道和正文长度，任务未启动。工具与下列 Bash 调用二选一：

```bash
orchestra sub --harness pi --host-channel gateway --cwd "$PWD" <<'TASK'
只读检查 README.md 的运行指令是否自洽，返回行号。不得改文件或再次派发。限一分钟。
TASK
```

只读范围是任务约定，不是操作系统沙箱。原生执行器负责认证、权限、超时和各自成功契约。退出失败、拒绝和无效收据按错误返回，不自动换目标重放；Super 核实收据和实际产物，不能从请求别名推断服务模型。不要把密钥或完整会话塞进任务。工具调用只在选择本 provider 时可用。

Pi 收据应有 `worker=pi`、`native_cli=pi`、`native_exit_code=0`、`stop_reason=stop`、非空回复且无残留进程。检查 `tool_errors` 和实际产物；若工具已开始却缺少结束事件、`isError` 不是布尔值，或最终 `toolResult` 与结束事件不符，收据返回 `invalid_result`。此时 `tool_errors` 只统计已确认的失败，不能用零证明工具全部成功。未返回的 `target_id`、`served_model`、`selected_account` 均为未知。叶子模式不注册派工工具，CLI 也拒绝嵌套；环境标记不是安全沙箱。

显式使用 `--executor target`、网关宿主且启用原生桥时，`/admin/sub-admission` 给同一官方目标返回桥上仍有效的 `native_cooldown`，新 Sub 在启动前跳过它。不认识额度、冷却到期或旧版网关返回 `null` 时仍由官方 CLI 判断。只复用桥已经观察到的冷却，不从 CLI 错误文案猜重置时间，不持久化跨重启状态；单独 Sub 遇到限制不意味着桥已获知。独立原生入口仍不要求网关服务。

扩展使用 Pi 本机 Messages 适配器、按会话设置 `metadata.user_id`，将别名触发的旧式思考预算改为自适应档位。`off` 不强制关闭上游思考。258K 上下文、32K 输出为客户端配置值，并非所有后端保证；只声明文本。界面零成本是混合池占位，不能作为计费证据。

## 本地回归

```bash
python -m pytest -o addopts= -q tests/test_pi_extension.py tests/test_pi_executor.py
python -m pytest -o addopts= -q tests/test_execution_targets.py tests/test_sub_pool.py tests/test_execution_policy.py
```

第一项需要已安装 Pi，在临时 HOME 下运行实装 CLI，回环 SSE 服务为替身，分别测试宿主调度和真实 Pi 叶子进程。验证双会话、并行子任务、失败收据和工具续接，不证明生产额度。第二项用真实 ASGI 路由检查已知冷却、到期、普通独立入口和执行策略。

选型：复用 [Pi 扩展接口](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/extensions.md) 与 [自定义 provider](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/custom-provider.md)（本机 Pi 包标注 MIT）。[Pi 子代理示例](https://github.com/earendil-works/pi/tree/main/packages/coding-agent/examples/extensions/subagent) 和 [pi-subagents](https://github.com/emizuki/pi-subagents) 适合 Pi 子进程，本场景通过 Orchestra 复用 CliWeave 进程组清理和现有网关混合池，不安装或复制第三方实现。
