# 旧项目数据导入

`python -m praxismesh.legacy_import` 将明确选择的 `agentos.project/1` 登记及其 `agentos.mission/1` JSON 转成新核心的 Organization、Role、Workspace、Task 和依赖。它不加载旧框架，不启动 Runtime，不恢复会话，不重放业务操作。它不是全部宿主交接工具；网关、客户端接入和项目运行库需要分别迁移。

## 使用

从已安装 PraxisMesh 的 Python 环境运行，先只读预演：

```bash
python -m praxismesh.legacy_import /private/old-project/project.json
python -m praxismesh.legacy_import /private/old-project/project.json \
  --data-home /private/praxismesh-state --apply
```

默认不创建新平台数据。`--apply` 才导入。源项目目录已经搬迁时，可显式加 `--project-root /new/workspace`；业务源码不复制。先停止对应旧任务写者，确认迁移期间来源不再变化。禁用登记不会自动启用，也不为失效测试目录建立 Workspace。

## 数据与状态

- 每个启用登记建立一个组织、链接一个持久 Workspace，按旧 owner.role 建立职责；没有旧职责时明确记为“待确认职责”。不创建或任命 Agent。
- 每个 Mission 本身和每个子 Task 各建立一个新任务；Mission 汇总任务依赖全部子任务，子任务的明确依赖保持不变。缺失、自引用、重复身份或环拒绝导入。
- 验收支持字符串数组和旧 `{id, statement}` 数组。后者转换为 `id: statement`，保留 ID 与正文；未知结构、空条件或重复验收 ID 拒绝导入。子任务没有自己的验收时继承 Mission 条件。
- `DONE` 转为 `awaiting_acceptance`，不是新平台 `done`；`CANCELLED`、`FAILED` 保持失败语义；没有旧 execution 的 `OPEN`、`READY`、`PROPOSED` 转为 `ready`，有依赖则为 `pending`；其余为 `blocked`。这不授权执行。
- 未决任务须先核实旧成果、阻塞原因与外部动作状态，再通过正常职责/任务 API 接管。`organization.requeue(task_id, reason=...)` 是显式重新排队，不是继续旧进程。独立验收仍消费新核心要求的真实成果和执行证据；导入器不伪造 Run、Execution 或成功验收。
- 旧证据引用、历史和检查点保留为 `data_only` 的任务 context，不提升为指令；旧 fencing、lease、session、PID、token 字段不进入新任务上下文。原始记录仅保存在平台数据目录 `legacy-snapshots/` 的私有快照，不能提交到公共源码或作为新权限。

每项目的组织、职责、任务、依赖和 `migration.legacy_project` 映射事件在同一 SQLite 事务提交。返回的 mapping 关联旧 Mission/Task ID 与新 Task ID。新状态与其他平台功能共用同一个 Store，不建立第二套任务账本。

同一来源重复导入复用既有映射，不重置迁入后进度；源数据或目标 Workspace 变化会拒绝覆盖。数据库写入失败回滚该项目的新组织和任务，可能保留已登记 Workspace 及私有快照供诊断，修复后可重试。导入失败不应通过删验收、删依赖或改写旧 `DONE` 状态绕过。

## 验证和回退

```bash
python -m pytest tests/test_legacy_import.py -q
```

用新平台正常 Task/Organization 读接口核对计数、目标、验收条件、依赖、职责和映射，并重新打开数据库确认持久化。确认没有新 Run/Execution，不把命令零退出当作业务验收。旧状态在验收前保留只读；尚未退役前回退可停止新执行消费者并继续使用原始登记。迁入任务已经产生新进度后，不用旧快照覆盖新数据库。宿主物理清理必须等所有旧路径进程、Hook 和客户端消费者切换完成。

## 项目执行库交接

旧批处理调用方若需要资源准入或有界输出，可迁到独立的 `praxismesh.resource_budget` 与 `praxismesh.process_output`，不需要恢复旧治理框架。两库保留原来的 flock 租约、动态预算和输出失败语义；资源库的默认路径归属新平台。迁移期间可显式设置 `PRAXISMESH_RESOURCE_STATE_DIR` 指向**现有同一资源池**。有活动持有者时不能复制锁文件或建立第二个空池；所有调用方切换前仍须消费同一锁和租约。本文不把库已安装当作业务项目已经改用新库，也不授权停止、重放或接管在途业务作业。
