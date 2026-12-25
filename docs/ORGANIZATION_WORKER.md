# Orchestra 组织角色工作入口

主 Agent 是 Super；任意组织角色先由现有生命周期入口选择并认领，`--model` 填实际的 Super 目标 ID。认领后只允许调查、拆分和独立运行验证，禁止亲自做任何具体实现（哪怕一行）：

```bash
# 只匹配并认领，不启动 Runtime。
praxismesh org lifecycle start /path/to/project orchestra --model <SUPER_TARGET_ID>

# 对已认领的父 Execution 派发一个叶子 Sub；--accept/--constraint 可重复。
praxismesh org execution dispatch EXECUTION_ID TOKEN \
  --key leaf-research --goal '调查现有入口' \
  --accept '结论可复现' --accept '不修改源码' \
  --context '只读调查' --constraint '禁止实现' --sub <SUB_TARGET_ID> --execute

# 查看叶子，逐项提交实际证据，再结束父 Execution。
praxismesh org execution subtasks EXECUTION_ID TOKEN
praxismesh org execution accept-sub EXECUTION_ID TOKEN \
  --key leaf-research --evidence ./evidence.json
praxismesh org execution finish EXECUTION_ID TOKEN done --evidence ./parent-evidence.json
```

`--sub` 省略时使用 canonical Sub；新版 Orchestra 插件的专用入口需要 `--sub-only`，避免回落到 Super。Sub 不递归、不再派工。失败只能修复或用新 key 显式替代（例如 `--replaces leaf-research`），不能把失败切成 Super，也不能重放原 key。所有叶子都逐项验收后，Super 才能 `execution finish` 父 Execution。

入口复用现有 `OrganizationLifecycle` 与 `Platform`，不新建队列、守护进程、重试器或模型路由。没有合适工作时返回空闲，不制造任务，也不构造 Runtime。原生审批、业务执行授权和模型池保持不变；非组织框架继续使用各自独立入口。

## 选择范围与实际结果

- 可选 `--organization-id`、`--role-id`、`--task-id` 明确已有职责范围；省略时使用现有自动选择。没有任何适合工作的 Agent 保持空闲。
- 可重复提供 `--capability`，与 `start` 使用同一能力匹配，不因为选择某个模型而虚构能力。
- `--model`、`--timeout`、`--access` 传给既有执行链路；超时须为有限正数。`--session-id` 仅用于宿主已经核实的原生 Session，不自动选择最近会话。
- 每次最多执行一个任务，其他工作留在原队列；不在原生失败、权限拒绝、未知结果或进程退出后自动重派。
- stdout 是 JSON，包含最终的 `agent`、`appointment`、`execution`、选择 `reason`、实际 `run` 与 `task_status`。空闲时 `run=null`、`execution=null`、`task_status=null`；指定空缺职责时仍可持有任职。
- 有实际 Run 时，只有其状态为 `succeeded` 才返回退出码 0；失败、权限阻塞或 Unknown 返回 2，并保留 stdout 中的实际 Run。输入、授权或启动异常返回 2，stderr 给出结构化错误。已选择后却未能返回身份的异常会关闭本次 Agent 并撤销任职，保留任务、执行历史、成果和真实清理状态，不把失败变成永久占位。空闲本身返回 0，但不是任务成功。

## 验收、任职与退出

原生成功只是执行事实，**不是任务验收**。本入口保留显式执行的原有语义：成功 Run 的任务继续为 `running`，结果与检查点持久保存，不能自动标记 Done。调用方实际检查成果后，才通过既有 `execution finish` 或 SDK `organization.finish()` 提交逐项证据。

命令不会在返回后继续维护心跳。返回的任职与代次不是永久权限；租约过期、撤任或职责迁移后，旧代次仍被拒绝。需要接管时沿用 `start/recover`，先读取已有检查点与成果，不盲目重放未知外部操作。需要主动停止时使用现有 `lifecycle stop` 或人类控制入口，不能把终端关闭推断为所有外部副作用已停止。

原生工具审批、业务执行授权和模型池保持不变。`--execute` 不授予上线、资金或扩大工具权限的能力。

## 可复现测试

```bash
python -m pytest tests/test_organization_worker_cli.py tests/test_organization_cli.py tests/test_organization_lifecycle.py -q
```

测试使用临时 SQLite、合成原生收据、真实本机合成子进程和独立 CLI 进程，验证选择、实际文件成果、确定性指令输入、持久检查点、空闲不调用 Runtime、授权前置与非成功退出；不调用外部模型或生产服务，不证明所有 Runtime、真实模型效果或部署成功。
