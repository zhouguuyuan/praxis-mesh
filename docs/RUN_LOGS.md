# Run 原始日志

工作台“任务 → 实际执行”中，每个 Run 的“查看原始日志”提供只读 stdout/stderr 查看器。适用于检查原生程序报错、未知收据及未完成执行，不需要打开 PTY 或重新派工。

- 打开时读取一次；“读取后续日志”从服务返回的字节偏移继续，每次最多 32 KiB，替换当前显示，不在浏览器累积整个日志。
- “从头重新读取”清空当前显示并重置偏移。输出流、任务或 Run 切换时不混用旧日志；离开任务或关闭查看器不会取消原生进程。
- 缺失日志与已有空文件分别显示。活跃 Run 到达当前文件末尾仍不标记 EOF；读取失败明确显示错误，只有手动操作才重试。
- 日志按文本显示，不执行其中 HTML、脚本或终端指令。连续分块保留 UTF-8 解码状态；非 UTF-8 字节在文本中可能显示替换字符，SDK/API 的 base64 保留原始字节。
- PTY 的 stdout 来自 `stdout.terminal`，原生 stderr 已合入同一 PTY；没有独立 stderr 文件时显示缺失。有些 Runtime/program 不生成这类进程日志，平台不制造输出。

日志内容、EOF 和进程退出码都不证明用户目标完成；Run 的结构化收据与逐项 Task 验收仍走原有流程。

## SDK

```python
import base64
from praxismesh.sdk import Platform

with Platform('/path/to/selected/data-home') as platform:
    chunk = platform.run_logs('run_ID', stream='stderr', offset=0, limit=32768)
    if chunk['available']:
        raw_bytes = base64.b64decode(chunk['data'], validate=True)
        # 如需下一段，显式请求 offset=chunk['next_offset']。
```

`stream` 只接受 `stdout` / `stderr`，`offset` 为非负字节偏移，`limit` 为 1..65536。偏移不是字符数。偏移超过已有文件末尾时拒绝请求，调用方可选择从头重读，不静默跳过缺口。不存在的 Run 仍报错。

## 认证 API

```text
GET /api/tasks/{task_id}/runs/{run_id}/logs?stream=stdout&offset=0&limit=32768
```

沿用工作台 Bearer / 短会话、Host、Origin 与禁止缓存策略，不接受任意文件路径。Run 必须属于 URL 中的 Task；这项归属校验不改变同账号可信宿主的权限边界。

响应：

```json
{"run_id":"run_ID","stream":"stdout","available":true,"data":"aGVsbG8K","encoding":"base64","offset":0,"next_offset":6,"eof":true}
```

缺失文件返回 `available=false` 和空 `data`，不伪装为已有空日志；`eof` 只表达 Run 终态及本段位置，不代替 `available`。非法查询参数返回 422，越过文件末尾返回 400，跨 Task 返回 403；不安全或不可读日志返回受控错误，不泄露宿主文件路径。

日志路径只由已登记 Run 身份和固定文件名推导，不消费收据中的 `stdout_path` / `stderr_path`。与原 PTY 回放复用同一个安全文件读取器：逐级拒绝符号链接、拒绝硬链接和非普通文件、非阻塞打开、限制单次读取。该机制防止 HTTP 日志入口变成任意文件读取，不是同 Unix 用户之间的 OS 沙箱。

## 验证与实现依据

```bash
python -m pytest tests/test_run_logs.py tests/test_terminal_sdk.py tests/test_terminal_api.py -o addopts= -q
npm --prefix apps/web run test:browser -- tests/run-logs.spec.ts tests/task-actions.spec.ts tests/terminal.spec.ts
```

测试只使用临时数据库与真实本地合成进程，包含认证 HTTP → Run → 日志 → 浏览器链路，不代表真实模型或生产实例验收。已有服务无需为源码测试重启。

设计前检查了 [StateSet 的绝对字节偏移日志契约](https://docs.stateset.com/api-reference/sandbox/sandbox-by-processes-by-logs-get)和 [Dory 的进程输出与缺口语义](https://dory.run/docs/stream-exec/)。采用有界偏移/base64，适配现有私有日志与认证 API；不引入日志服务、额外依赖或自动重放机制。移除查看器时可直接移除 UI/API 入口，原 Run、日志和 PTY 回放仍保留。
