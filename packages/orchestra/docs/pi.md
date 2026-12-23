# Pi 作为 Super

适用于 Linux、Pi coding agent 0.73.1 和已配置的本机 Orchestra。Pi 保留会话、工具与项目规则；Orchestra 管理模型池与执行策略。没有内建 Sub 的假设，不递归启动 Pi。

## 安装与撤回

1. 确认 `~/.local/bin/orchestra url` 返回所选本机实例的 `http://127.0.0.1:端口`，Super 池已通过 Messages 验收。确认 `orchestra sub --harness other --host-channel gateway --dispatch-plan` 的顺序与预算。计划不会验证额度。**扩展拥有本机用户权限**，只在可信目录使用；确认现有池的费用与权限符合要求。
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

## 派发边界

`orchestra_sub` 的 `task` 写目标、只读范围或独占文件、验收命令、预算；可选 `timeout` 为 1–3600 秒，默认 600 秒，仍受 CLI 策略约束。Pi 可以在同一轮并行发多个调用，每会话最多四个在途；它会等本轮工具返回，不是后台任务队列或跨会话总量限制。任务通过 stdin 传递，和下列 Bash 调用二选一：

```bash
orchestra sub --harness other --host-channel gateway --cwd "$PWD" <<'TASK'
只读检查 README.md 的运行指令是否自洽，返回行号。不得改文件或再次派发。限一分钟。
TASK
```

只读范围是任务约定，不是操作系统沙箱。原生执行器负责认证、权限、超时和各自成功契约。退出失败、拒绝和无效收据按错误返回，不自动换目标重放；Super 核实收据和实际产物，不能从请求别名推断服务模型。不要把密钥或完整会话塞进任务。工具调用只在选择本 provider 时可用。

网关宿主且启用原生桥时，`/admin/sub-admission` 给同一官方目标返回桥上仍有效的 `native_cooldown`，新 Sub 在启动前跳过它。不认识额度、冷却到期或旧版网关返回 `null` 时仍由官方 CLI 判断。只复用桥已经观察到的冷却，不从 CLI 错误文案猜重置时间，不持久化跨重启状态；单独 Sub 遇到限制不意味着桥已获知。独立原生入口仍不要求网关服务。

扩展使用 Pi 本机 Messages 适配器、按会话设置 `metadata.user_id`，将别名触发的旧式思考预算改为自适应档位。`off` 不强制关闭上游思考。258K 上下文、32K 输出为客户端配置值，并非所有后端保证；只声明文本。界面零成本是混合池占位，不能作为计费证据。

## 本地回归

```bash
python -m pytest -o addopts= -q tests/test_pi_extension.py
python -m pytest -o addopts= -q tests/test_execution_targets.py tests/test_sub_pool.py tests/test_execution_policy.py
```

第一项需要已安装 Pi，在临时 HOME 下运行实装 CLI，回环 SSE 服务和派工器为替身。验证双会话、并行子任务、失败收据和工具续接，不证明生产额度。第二项用真实 ASGI 路由检查已知冷却、到期、普通独立入口和执行策略。

选型：复用 [Pi 扩展接口](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/extensions.md) 与 [自定义 provider](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/custom-provider.md)（本机 Pi 包标注 MIT）。[Pi 子代理示例](https://github.com/earendil-works/pi/tree/main/packages/coding-agent/examples/extensions/subagent) 和 [pi-subagents](https://github.com/emizuki/pi-subagents) 适合 Pi 子进程，本场景直接复用现有 CLI/ACP 混合池，不安装或复制第三方实现。
