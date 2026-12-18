# 恢复 Session 与孤儿 Run

工作台“任务 → 实际执行”的执行记录提供两个显式操作，与 CLI 共用同一 `Platform` 实现，不新增状态或重试机制。

## 恢复此 Session

失败或取消的任务不能直接“开始执行”，只能从带原生 Session 的历史 Run 继续。按钮仅在以下条件同时满足时出现：

- 该 Run 记录了 `session_id`；
- 其 Runtime 当前可用且声明 `resume` 能力（不支持时在该行说明原因）；
- 任务没有活跃 Run，且未验收成功。

确认后创建一次新 Run 和新的 `RunAttempt`，使用同一 Runtime 与 Session；旧 Attempt／Run 不覆写。可能消耗原生额度，不会自动重试、换模型或判定任务完成。平台仍校验 Session 必须来自当前 Task 且 Runtime 相同，不能借此接入其他任务的会话。恢复请求可携带 `idempotency_key`；同一 key 重试只返回原 Run，pending 或失败命令不会自动重放。等价 CLI：

```bash
praxismesh run TASK_ID --runtime RUNTIME --resume-from RUN_ID
```

## 原宿主已停止，标为未知

服务或 CLI 宿主崩溃后，Run 可能一直显示运行中，“取消”会因本服务没有活跃句柄返回 409。只有在**已确认原宿主进程已停止**时，才使用此按钮：Run 被标为 Unknown，任务释放占用，结果记录 `authority=caller_attestation`、`native_cleanup=unknown`、`automatic_replay=false`。

它不会结束原生进程、清理副作用或重新执行；原进程若仍在其他终端运行，应先在原处停止。本服务仍持有该 Run 时请求会被拒绝。等价 CLI 与 API：

```bash
praxismesh recover RUN_ID --owner-stopped
```

```text
POST /api/tasks/{task_id}/runs/{run_id}/recover   {"owner_stopped": true}
```

API 沿用工作台认证；`owner_stopped` 必须显式为 `true`，Run 必须属于 URL 中的 Task，已终结的 Run 不会被覆写。

## 验证

```bash
python -m pytest tests/test_run_recover_api.py tests/test_platform.py -o addopts= -q
npm --prefix apps/web run test:browser -- tests/run-recovery.spec.ts tests/task-actions.spec.ts
```

API 测试使用临时数据库中的真实孤儿 Run；浏览器测试使用合成 HTTP 验证确认边界和请求内容，不调用真实模型。
