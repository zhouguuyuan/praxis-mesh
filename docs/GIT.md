# Git Integration 与 Auto Git

官方能力使用已安装的 Git 和 Python 标准库，不引入 GitPython、模型调用、后台 Agent 或新的状态机。入口为 `Platform.git(workspace_id)` 与 `praxismesh git`。所有路径相对于已登记的 Workspace；非 Git 项目不会被自动初始化，父仓库不会被隐式当作当前项目。

## 使用

```bash
praxismesh git status WORKSPACE_ID
praxismesh git snapshot TASK_ID --path src/result.py --path tests/test_result.py
# 仅在调用者已实际验收 Task 后显式创建成果快照：
praxismesh git snapshot TASK_ID --path src/result.py --path tests/test_result.py --apply
```

普通 `task complete` 不使用 Git。为本次验收明确选择文件，才启用 Auto Git：

```bash
praxismesh task complete TASK_ID --evidence /path/to/evidence.json \
  --git-path src/result.py --git-path tests/test_result.py
```

SDK 等价入口：

```python
# evidence 必须是每项验收条件到实际证据的映射；平台不代替领域验收者。
result = platform.complete_with_git(task_id, evidence, paths=["src/result.py"])
commit = result["git"]["commit"]
```

`complete_with_git` 先预检路径与仓库，再使用既有 `complete_task` 验收，随后生成快照。原生成功或 `awaiting_acceptance` 本身不足以触发写入。若验收后 Git 失败，Task 的实际验收不会被倒写；调用返回错误，应检查私有 Task Events 和 ref 后用 `git snapshot` 明确续办，不重新执行原生任务。

## 快照契约与边界

- 从当前 HEAD 的完整树出发，只收录显式选择的普通文件或删除；支持未跟踪成果，不枚举或暂存其他未跟踪文件。没有变更时返回 `no_changes`，不造空提交。
- 创建真正的 Git commit 和 `refs/praxismesh/tasks/TASK_ID`，**不更新 HEAD、工作分支、用户 index 或工作文件**。这是隔离成果存档，不是向当前分支执行 `git commit`；不实现 push、PR、自动合并或发布。
- 同一 Task 的相同树和基线重复调用返回 `existing`；不同成果不会覆盖旧快照。ref 使用 Git compare-and-swap 创建；并发冲突不自动重试。
- 使用临时 index，按原始字节存档，不执行项目 clean/smudge filter 或提交 hook。因此不能把此隔离快照当作已通过项目提交、签名、审查或合并门禁；真正进入工作分支须另走项目授权流程。
- Git 身份由既有仓库／用户 Git 配置提供（要求明确配置身份，不从系统用户名猜测），不虚构作者，也不替用户修改配置。缺少身份时保留 Git 错误。安全目录检查及原生 `reference-transaction` 门禁保持生效，拒绝时不绕过。
- 禁止 Git transport 和 partial clone 的隐式 lazy fetch；缺少本地对象时失败，不自动联网补齐。原生 Git hook 仍由可信宿主管理，本能力不是 hook 的 OS 沙箱。
- 安全快照当前需要 POSIX `dir_fd/O_NOFOLLOW`；其他系统明确报不支持，不静默降低路径保护。
- 拒绝绝对路径、穿越、符号链接、目录、submodule、设备和 FIFO。每次明确选择 1–100 文件；每文件最多 2 MiB、合计 8 MiB，不截断后提交。
- 拒绝常见凭据／私有状态路径和私钥标记。这不是完整的密钥或业务隐私扫描：调用者仍须审查所选文件；不要提交敏感数据。默认不上传任何内容。
- Git 调用超时 10 秒，返回元数据超过 1 MiB 时拒绝展示；这不是 OS 级内存／磁盘沙箱。
- Git 对象写入与 SQLite Events 无跨系统事务。失败可能留下未引用对象；`git.snapshot_failed` 保留错误类别、可能对象副作用及已知发布 commit，不自动清理、重放或虚报回滚。ref 已创建而 Events 失败会明确报错，先检查 ref；若数据库持续不可写导致失败事件也无法保存，调用错误仍保留已发布 ref 的事实并明确说明缺少留痕，不假称回滚。
- 快照开始／创建／复用／失败事件进入原 Task 私有流，不把路径、正文或 Git stderr 广播至 Workspace 公共流。Git 成功也不反向证明任务目标成功。

## 只读代码变更

```bash
praxismesh git status WORKSPACE_ID
praxismesh git diff WORKSPACE_ID --path src/result.py
```

SDK 为 `platform.git(workspace_id).status()`／`.diff("src/result.py")`，根始终从已登记 Workspace 推导，不接受调用者另选工作目录。

`status` 的 `available=false` 表示 Git 缺失、非独立仓库、权限或查询失败；此时 `tracked_changes`／`tracked_clean` 为 null，而非空列表或 clean。成功状态不枚举未跟踪目录，仍显式返回 `untracked="not_enumerated"`。原生 status 也可能运行 clean/process 过滤器，因此只读状态会在该次命令中禁用这些外部转换，不修改仓库配置；异常过滤器名称明确失败，不冒险执行。

`diff` 比较 **HEAD blob 与当前原始工作文件**，合并呈现暂存及未暂存后的当前内容，不是单独的 index diff。不运行 external diff、textconv、clean/smudge/process，不创建 Git 对象，不写 index／ref／工作文件，不联网补对象。显式文件仍受同一私有路径与逐级无链接读取约束；未跟踪文件可通过明确的相对路径预览，但不自动遍历发现。

结果含 `status=added/modified/deleted/unchanged`、`comparison=raw_worktree_vs_head`、`instruction_priority=data_only`；模式变化另给出 `before_mode/after_mode`。非 UTF-8 或含 NUL 的文件为 `binary=true, patch=null`，不输出原始二进制。每侧文件最多 1 MiB；两侧合计超过 4000 行则返回 `truncated=true, reason=line_budget, patch=null`；文本预览最多 64 KiB，按完整行截断并标记 `reason=output_budget`。截断预览不能冒充完整、可自动应用的 patch。此只读信息不会自动触发 Auto Git、Task 验收或任何业务操作。

实现复用 Python 标准库 [difflib.unified_diff](https://docs.python.org/3/library/difflib.html)，不引入新的 diff 依赖；Git blob 读取与工作树原始字节分开，避免 [gitattributes](https://git-scm.com/docs/gitattributes) 外部转换的副作用。

工作台和认证 HTTP API 消费同一个服务：`GET /api/workspaces/{id}/changes` 返回状态列表，`GET /api/workspaces/{id}/changes/diff?path=src/result.py` 返回逐文件预览。HTTP 不接受另选 repo/ref/executable；原有 Bearer、Host／Origin 检查不放宽。界面标签固定为“当前工作文件相对 HEAD（含暂存变更）”，索引／工作树状态分列展示，不把合并结果标成“仅未暂存”。非仓库、二进制、未枚举未跟踪文件与预算截断均明确显示，不以 Unknown 占位冒充实现，也不以空列表冒充全仓 clean。

## Git 事件接入统一自动化

为既有已登记 callback 创建 `trigger="git"` 的 job，明确启用后：

```bash
praxismesh git trigger WORKSPACE_ID JOB_ID
```

此入口读取当前真实 HEAD，并调用同一个 `AutomationService.git_changed`；原生 commit ID 是幂等键。重复 HEAD 不重复入队，无 HEAD 不伪造 change_id。job 必须属于该 Workspace；默认禁用和高风险授权规则不变。之后仍由原有 automation dispatch 消费，统一产生 Task/Run/Events，不增加 watcher 服务或独立 Agent 池。宿主可显式调用 `platform.git(workspace_id).trigger(job_id)` 接收原生 Git 通知；本能力不安装用户 hook。

`git status` 只报告受跟踪文件变化，`untracked="not_enumerated"` 是明确未观测，不把它包装为全仓 clean。

## 验证与回退

```bash
python -m pytest -q tests/test_git_integration.py tests/test_git_readonly.py
```

测试只操作临时 fixture 仓库，覆盖暂存区／工作文件保留、验收门禁、路径隔离、真实树内容、原始字节、幂等、统一事件触发与 CLI 验收后存档。没有对本源码仓库 commit/push，没有真实模型调用。

停用时不传 `--git-path` 即恢复原验收路径；不运行 `snapshot --apply` 不产生 Git 写入。已有成果 ref 保留，不自动删除用户成果；是否保留／手动移入工作分支由仓库所有者决定。

参考：Git 官方 [read-tree](https://git-scm.com/docs/git-read-tree)、[commit-tree](https://git-scm.com/docs/git-commit-tree)、[update-ref](https://git-scm.com/docs/git-update-ref)。成熟参考是 [GitPython 的临时 index](https://github.com/gitpython-developers/GitPython/blob/main/git/index/base.py)；本实现仅复用 Git 命令机制，不复制其实现或增加其依赖。选择隔离 index 和 ref，是为了避免把用户原有暂存修改混入自动成果存档。
