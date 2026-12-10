# 插件使用与开发

插件作者可以用 Manifest 声明扩展，使用者可以安装固定快照、启停、切换版本及卸载；声明式上下文、宿主能力调用与顺序 Workflow 已有实际消费路径。

**当前边界：** 不导入安装包里的 Python 模块，不执行 `setup.py`、安装 Hook 或 Shell 脚本。第三方进程扩展可以安装元数据，但没有已实现并验证的 OS 沙箱适配器，启用返回 `UnsupportedPlugin`。Manifest 权限不是沙箱、原生工具审批或业务授权。官方 GitHub 索引仓库尚未由此模块创建或发布。

## 离线运行示例

从仓库根安装插件可选依赖：

```bash
python -m pip install -e '.[plugins]'
```

下面的示例运行仓库自带的声明式模板，不调用网络或模型，临时状态在退出时回收。用户数据目录不受影响。

```bash
python - <<'PY'
import asyncio
import tempfile
from pathlib import Path
from agentos.plugins import PluginManager

with tempfile.TemporaryDirectory(prefix="agentos-plugin-example-") as home:
    manager = PluginManager(home)
    manager.install_directory(Path("examples/plugin"))
    manager.enable("example.context")
    result = asyncio.run(manager.invoke(
        "example.context", "summary",
        {"workspace_name": "示例工程", "task_goal": "说明当前模块职责"},
    ))
    print(result["result"]["content"])
    manager.disable("example.context")
    manager.uninstall("example.context")
    assert manager.list() == []
PY
```

`invoke()` 返回带 `plugin_id/version/extension_id` 的结果，外层和上下文结果都标记 `instruction_priority="data_only"`。调用方不能把这些内容提升为系统指令。

## Manifest

包根文件名为 `agentos-plugin.toml`。完整最小示例见 [examples/plugin](../examples/plugin/agentos-plugin.toml)。字段由 `Manifest.parse()` 校验：

| 字段 | 要求 |
| --- | --- |
| `schema_version` | 整数 `1` |
| `id` | 小写字母数字，以点或连字符分段的稳定标识 |
| `name`、`description` | 有界非空文本 |
| `version` | PEP 440 版本；不是 Git 分支名 |
| `requires_agentos` | PEP 440 兼容范围；预发布版本遵循 `packaging` 的原生规则 |
| `permissions` | 显式权限数组；不接受未知值或通配符 |
| `profiles` | `developer/team/researcher/automation` 中的标签；不是授权 |
| `extensions` | 1–64 个不重复扩展，每个有 `id/point/kind` |

支持的扩展点名称：`runtime`、`model_provider`、`context_provider`、`analyzer`、`workflow`、`trigger`、`tool`、`ui_extension`、`integration`。**扩展点可声明不等于已有执行器**；`PluginSDK.support()` 返回当前宿主的真实支持状态。

声明式扩展的 `kind="declarative"`，指定 `handler` 与 JSON 兼容的 `config`，不得混用 `command`。现有内建处理器：

| 扩展点 | Handler | 实际行为 |
| --- | --- | --- |
| `context_provider` | `context.template` | 用 `string.Template` 格式化显式标量参数，返回有来源的上下文数据 |
| `tool/integration/analyzer/trigger` | `capability.call` | 调用 `HostServices` 中明确登记的能力；没有能力则返回 Unsupported，不退化成命令 |
| `workflow` | `workflow.sequence` | 按序调用 1–32 个宿主能力步骤；拒绝或错误传播，不重试后继步骤 |

进程扩展的 `kind="process"`，声明 `command=["binary", "argument", ...]` 与 `process.execute`。当前不能启用或运行；仅安装元数据不构成进程执行验收。未来沙箱必须证明文件系统、网络、进程与资源限制后才能接入，不以可执行文件存在作为证明。

## 权限与宿主能力

已知权限：`workspace.read`、`workspace.write`、`context.read`、`context.write`、`network`、`process.execute`、`ui.extend`。

安装默认禁用。`enable(id, granted_permissions=[...])` 仅接受 Manifest 已声明的权限；未明确授予的请求返回 `permission_required`。能力调用需要同时满足 Manifest 声明、已授予集合及宿主能力要求。原生审批、敏感操作和资金/上线授权仍由宿主执行服务检查。

宿主可信代码可以注册能力，**不得从安装包自动 import 回调**：

```python
from agentos.plugins import HostServices

host = HostServices()

async def project_summary(arguments, invocation):
    # 此处薄调用现有平台服务；工作区/任务身份与真实审批由该服务校验。
    return {"requested_scope": arguments["scope"], "runtime_verified": False}

host.register("project.summary", project_summary,
              required_permissions=["workspace.read"])
```

对应声明式扩展配置为 `handler="capability.call"`，`config={capability="project.summary", arguments={scope="src"}}`。插件调用方显式传入 `host`；没有宿主服务不会建立第二套任务或 Agent 管理系统。

`PluginSDK.register_handler(point, name, callback, required_permissions=...)` 供 Core 或可信官方模块接入其他扩展点。它不是第三方进程导入接口。所有参数和结果有 JSON/体积校验。

Workflow 不承诺事务回滚：如果某步骤在原生服务中产生效果，后续失败不能抹去该效果。步骤的 Task/Run/Events 与取消属于宿主服务，插件模块只负责声明消费，既不伪造任务成功，也不重放失败操作。

## 安装、版本与回退

公开生命周期入口为 `agentos.plugins.PluginManager`，CLI/API 应薄调用这些方法，不读其内部表：

- `install_directory(path, expected_id=None, expected_version=None)`：复制受预算约束的本地快照，不修改原始目录。
- `install_github(repository, revision, ...)`：只接受 `owner/repository` 与完整 40 位 Git commit。分支和可移动 tag 被拒绝。
- `versions(id)`、`select_version(id, version)`：列出和选择已安装版本。
- `enable(id, granted_permissions=...)`、`disable(id)`、`get(id)`、`list()`。
- `uninstall(id)`：删除登记与经过所有权检查的平台快照，保留原始本地目录。

同版本安装拒绝覆盖。新版本安装不改变当前选择；显式 `select_version()` 才切换。新版本请求未获授权限或执行方式不受支持时，切换后保持禁用，不自动扩大权限。回退使用同一个 `select_version()`，不重建安装源。

`disable()` 阻止后续调用；已经进入可信宿主服务的操作由该服务的 Task/Run 生命周期管理，不能把禁用登记冒充已取消运行。

状态目录是 `<平台数据根>/plugins/`；默认平台数据根遵循 `AGENTOS_DATA_HOME`、`XDG_DATA_HOME/agentos`、`~/.local/share/agentos`。包快照、注册数据与下载暂存由插件服务拥有；源项目、凭据和旧生产安装不迁移进来。

### GitHub 下载边界

归档下载只向 `codeload.github.com` 发送通用 User-Agent，不附带用户身份或认证。每次下载在新的独立空目录解包，解释器不从该目录启动。默认本地代理为 `http://127.0.0.1:7890`；远程执行宿主由其配置显式传入 `network_proxy=None` 直连。

下载、gzip 展开、文件数量、单文件和总文件体积都受 `PackageLimits` 约束。拒绝绝对路径、路径穿越、链接、设备、FIFO、稀疏成员、重复条目和多根归档；不使用 `extractall()`。固定 commit 提供明确来源版本，不等于插件经过安全审计或获得执行授权。

下载失败不自动重试。安装只解析元数据与复制快照，永不执行归档中的安装脚本。

## Registry 与 Profile

`Registry` 读取 `agentos.plugin-index/1` JSON，条目必须包含 `id/repository/revision/version/description`。`install_from_registry()` 仍走同一个安装器，并验证 Manifest 的 ID、版本与索引一致。索引条目不是信任背书、权限或模型费用批准。

本模块提供索引读取和固定来源安装，**未创建官方 GitHub 索引仓库，也未完成社区 PR 发布流程**。

`apply_profile()` 支持：

- **Minimal**：禁用全部非核心插件，Core 不依赖插件数据库或 `packaging`。
- **Developer / Team / Researcher / Automation**：按插件 Manifest 标签选择；只启用兼容、执行受支持且权限已授予的插件。
- **Custom**：显式提供已安装插件 ID 数组。

Profile 不安装缺失插件，不调用模型、不联网，也不授予新权限。结果分别列出 `enabled/disabled/blocked`；某个插件受阻不阻止其他符合条件的插件。`profile()` 返回当前实际保存的选择。

## 错误与恢复

捕获 `PluginError`，读取 `code` 和错误消息，不把异常吞成成功。常见代码包括 `incompatible`、`permission_required`、`disabled`、`unsupported`、`unpinned_source`、`unsafe_archive`、`download_limit`、`already_installed`、`ownership_unknown`。

卸载前检查安装所有权，先将快照移入自有暂存区，再提交注册变更；失败时恢复。若恢复受阻，`uninstall_recovery_required` 给出保留目录，不自动删除。若文件清理失败，`uninstall_cleanup_failed` 给出实际残件位置。注册记录和文件状态应按错误检查，不推断成功。

## 复现验证与研究取舍

```bash
python -m pytest tests/test_plugins.py -o addopts= -q
```

测试使用本地目录、合成归档和显式注入的可信能力回调；不联网、不运行第三方代码、不调用真实模型。它们验证生命周期、声明式执行与拒绝路径，不证明未来进程沙箱或官方索引上线。

研究参考：

- [Python 插件发现指南](https://packaging.python.org/en/latest/guides/creating-and-discovering-plugins/) 与 [Entry points 规范](https://packaging.python.org/en/latest/specifications/entry-points/)：复用注册/兼容概念，但不自动加载未知可执行 entry point。
- [`packaging` 版本与范围解析](https://packaging.pypa.io/en/stable/specifiers.html)：直接复用成熟 PEP 440 实现，不自行比较版本字符串。
- [Spec Kit Extension Architecture](https://github.com/github/spec-kit/blob/main/design/extension.md)：参考声明式扩展、固定来源与安装边界；未复制其实现，不把 Manifest 校验当沙箱。

本阶段没有发布外部仓库、改变生产服务或替用户批准第三方进程执行。
