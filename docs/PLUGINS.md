# 插件使用与开发

插件作者可以用 Manifest 声明扩展，使用者可以安装固定快照、启停、切换版本及卸载；声明式上下文、宿主能力调用与顺序 Workflow 已有实际消费路径。

**当前边界：** 宿主不导入安装包里的 Python 模块；普通快照安装不执行 `setup.py`、Hook 或脚本。进程扩展只有在可信宿主显式注入 `BubblewrapSandbox`、真实隔离探测通过且权限明确授予后才能执行；默认 CLI/API 不启用该进程执行器。另有明确的“部署并启用”操作：用户选择固定市场来源并授予执行权限后，由宿主在插件专有 Python 环境安装独立软件、接入外部 Runtime 和用户级服务，而不是在平台进程 import 插件。该环境**不是 OS 沙箱**，须信任所选项目及其依赖；Manifest 权限仍不是原生工具审批或业务授权。随包市场索引位于 `praxismesh/plugins/index.json`，不要求另建索引仓库。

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
from praxismesh.plugins import PluginManager

with tempfile.TemporaryDirectory(prefix="praxismesh-plugin-example-") as home:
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

包根文件名为 `praxismesh-plugin.toml`。完整最小示例见 [examples/plugin](../examples/plugin/praxismesh-plugin.toml)。字段由 `Manifest.parse()` 校验：

| 字段 | 要求 |
| --- | --- |
| `schema_version` | 整数 `1` |
| `id` | 小写字母数字，以点或连字符分段的稳定标识 |
| `name`、`description` | 有界非空文本 |
| `version` | PEP 440 版本；不是 Git 分支名 |
| `requires_praxismesh` | PEP 440 兼容范围；预发布版本遵循 `packaging` 的原生规则 |
| `permissions` | 显式权限数组；不接受未知值或通配符 |
| `profiles` | `developer/team/researcher/automation` 中的标签；不是授权 |
| `extensions` | 1–64 个不重复扩展，每个有 `id/point/kind` |

支持的扩展点名称：`runtime`、`model_provider`、`context_provider`、`analyzer`、`workflow`、`trigger`、`tool`、`ui_extension`、`integration`。**扩展点可声明不等于已有执行器**；声明式处理器由 `PluginSDK.support()` 查询，宿主沙箱的实际支持状态由 `PluginManager.get()/list()` 的 `extensions` 字段查询。

声明式扩展的 `kind="declarative"`，指定 `handler` 与 JSON 兼容的 `config`，不得混用 `command`。现有内建处理器：

| 扩展点 | Handler | 实际行为 |
| --- | --- | --- |
| `context_provider` | `context.template` | 用 `string.Template` 格式化显式标量参数，返回有来源的上下文数据 |
| `tool/integration/analyzer/trigger` | `capability.call` | 调用 `HostServices` 中明确登记的能力；没有能力则返回 Unsupported，不退化成命令 |
| `workflow` | `workflow.sequence` | 按序调用 1–32 个宿主能力步骤；拒绝或错误传播，不重试后继步骤 |

进程扩展的 `kind="process"`，声明 `command=["binary", "argument", ...]` 与 `process.execute`，协议与宿主接线见下面的“隔离进程扩展”。仅安装元数据不构成进程执行授权或运行验收。

## 权限与宿主能力

已知权限：`workspace.read`、`workspace.write`、`context.read`、`context.write`、`network`、`process.execute`、`ui.extend`。

安装默认禁用。`enable(id, granted_permissions=[...])` 仅接受 Manifest 已声明的权限；未明确授予的请求返回 `permission_required`。能力调用需要同时满足 Manifest 声明、已授予集合及宿主能力要求。原生审批、敏感操作和资金/上线授权仍由宿主执行服务检查。

宿主可信代码可以注册能力，**不得从安装包自动 import 回调**：

```python
from praxismesh.plugins import HostServices

host = HostServices()

async def project_summary(arguments, invocation):
    # 此处薄调用现有平台服务；工作区/任务身份与真实审批由该服务校验。
    return {"requested_scope": arguments["scope"], "runtime_verified": False}

host.register("project.summary", project_summary,
              required_permissions=["workspace.read"])
```

对应声明式扩展配置为 `handler="capability.call"`，`config={capability="project.summary", arguments={scope="src"}}`。插件调用方显式传入 `host`；没有宿主服务不会建立第二套任务或 Agent 管理系统。

`PluginSDK.register_handler(point, name, callback, required_permissions=...)` 供 Core 或可信官方模块接入其他扩展点。它不是第三方进程导入接口。所有参数和结果有 JSON/体积校验。

### 直接绑定平台只读能力

`praxismesh.plugins.platform_host.platform_host(platform, workspace_id=... | run_id=...)` 是现成的可信宿主绑定器，复用同一个 Platform 的公开服务。两个身份必须且只能选一个；Run 必须真实存在，其 Task、Workspace、任务片和 Session 由平台推导。插件参数不能覆盖这些身份，绑定器不读取内部 SQL、不创建任务或 Run、不扫描、不执行模型、不写记忆。宿主负责选择允许该插件读取的范围，并在 SQLite 所属线程内使用；不要把绑定器缓存为不同请求共享的权限上下文。

| 能力 | 参数 | 所需插件权限 | 结果与边界 |
| --- | --- | --- | --- |
| `project.map` | 可选 `offset`（非负整数）、`limit`（1–10，默认 10） | `workspace.read` | 已保存地图的状态、生成时间、模型理解状态及区域摘要；未扫描返回 `status=missing`，不自动扫描。区域返回稳定 ID、路径、职责和理解状态，`next_offset` 用于分页 |
| `context.search` | 必填 `query`（1–400 字符），可选 `limit`（1–10，默认 10） | `context.read` | 直接复用 ContextEngine 检索与可选索引，保留来源、作用域、有效性、排序和向量降级状态；不导出 owner 身份或完整历史 |
| `task.get` | 不接受参数；仅 Run 绑定提供 | `context.read` | 当前 Run 所属 Task 的目标摘要和真实状态；不接受任意 Task ID，不推进验收、不导出私有进度或整段任务 Context |

输出始终是 `data_only`。记忆正文/来源分别至多 3072/1024 UTF-8 字节，区域职责/路径分别至多 2048/1024 字节，任务目标至多 4096 字节；截断均带独立 `*_truncated` 标记，不回写原始内容。静态观察、模型推断及运行验证状态原样区分；地图缺少运行验证字段时返回 `null`，不推断成功。读取不刷新地图或修改 Task 状态；要停止读取，宿主丢弃绑定器即可，停用或卸载插件仍走同一 Manager。

下面从仓库根直接使用源码运行完整示例，仅使用新建临时工程和临时状态，不联网、不启动 Runtime；一级包可直接导入，不需要 `PYTHONPATH=src`：

```bash
PYTHONPATH=. python - <<'PY'
import asyncio
import tempfile
from pathlib import Path
from praxismesh.sdk import Platform
from praxismesh.plugins import PluginManager
from praxismesh.plugins.platform_host import platform_host

with tempfile.TemporaryDirectory(prefix="praxismesh-platform-plugin-") as temporary:
    home = Path(temporary)
    project = home / "project"
    project.mkdir()
    (project / "main.py").write_text("def hello():\n    return 1\n")
    with Platform(home / "state") as platform:
        workspace = platform.workspaces.attach(project)
        platform.scan(workspace.id)
        engine = platform.context(workspace_id=workspace.id)
        engine.write(engine.workspace_scope(workspace.id),
                     "示例知识：地图是静态观察", source="example")
        manager = PluginManager(home / "state")
        manager.install_directory(Path("examples/platform-plugin"))
        manager.enable("example.platform",
                       granted_permissions=["workspace.read", "context.read"])
        result = asyncio.run(manager.invoke(
            "example.platform", "overview",
            host=platform_host(platform, workspace_id=workspace.id),
        ))
        assert result["result"]["steps"][0]["status"] == "complete"
        assert result["result"]["steps"][1]["records"][0]["source"] == "example"
        print("地图与记忆通过同一平台服务读取；未启动 Runtime")
PY
```

复现测试：`python -m pytest tests/test_plugin_platform_host.py -o addopts= -q`。这条接线解决了能力声明没有平台生产者的问题；不使第三方进程获得 HostServices RPC，也不开放数据库、Shell、网络、资金或任务执行权限。其他扩展仍须由可信宿主显式接入。

实现参考：[Pluggy 官方显式注册 API](https://pluggy.readthedocs.io/en/latest/api_reference.html)、[官方最小示例](https://github.com/pytest-dev/pluggy/blob/master/docs/examples/toy-example.py)。这里适配其显式宿主注册方式，直接复用已有 HostServices，不新增 Pluggy 依赖或自动导入插件模块。

Workflow 不承诺事务回滚：如果某步骤在原生服务中产生效果，后续失败不能抹去该效果。步骤的 Task/Run/Events 与取消属于宿主服务，插件模块只负责声明消费，既不伪造任务成功，也不重放失败操作。

## 隔离进程扩展

可信宿主可以显式提供 Linux 单进程沙箱。实现复用系统 `bubblewrap`、`prlimit` 和 `libseccomp.so.2`，不安装系统包、不创建服务或修改系统权限。工具、内核命名空间、seccomp 或资源限制不可用时返回 `UnsupportedPlugin`，不会退化成裸进程。

包中的 Manifest 可以声明：

```toml
[[extensions]]
id = "main"
point = "tool"
kind = "process"
command = ["/usr/bin/python3", "-I", "/plugin/worker.py"]
```

完整 Manifest 仍须声明 `permissions = ["process.execute"]`。`worker.py` 在隔离进程内执行，不在宿主 import。示例处理器只接收标准输入的一份 JSON：

```python
import json
import sys

request = json.load(sys.stdin)
print(json.dumps({"received": request["arguments"]}))
```

可信宿主接线：

```python
import asyncio
from pathlib import Path
from praxismesh.plugins import PluginManager
from praxismesh.plugins.sandbox import BubblewrapSandbox, SandboxLimits

sandbox = BubblewrapSandbox(limits=SandboxLimits())
print(sandbox.support())  # 真实启动系统 true；不会执行插件或调用模型。
manager = PluginManager(sandbox=sandbox)
manager.install_directory(Path("path/to/plugin"))
manager.enable("example.process", granted_permissions=["process.execute"])
result = asyncio.run(manager.invoke("example.process", "main", {"goal": "离线处理"}))
print(result["result"]["data"])
```

默认保护边界：

- 独立 user/PID/network/IPC/UTS/mount 命名空间，丢弃全部 capability，禁止后续 user namespace；新会话、父退出时终止、关闭无关文件描述符。
- 只读系统 `/usr` 与运行库、只读 `/plugin` 执行快照、私有 `/proc`、最小设备和有界临时目录。没有宿主 HOME、运行数据、凭证环境或网络代理。不会导入宿主 Python site 配置；示例解释器显式使用 `-I`。
- seccomp 禁止 fork/clone/线程、新命名空间、socket、ptrace、挂载和 io_uring 等高风险入口，因此**最多一个插件进程**，不声称支持 Node 等需要线程的执行环境。默认不提供 HostServices RPC。
- 默认 wall 10 秒、CPU 2 秒、地址空间 256 MiB、stdout+stderr 共 64 KiB、单文件 1 MiB、临时文件系统 16 MiB、打开描述符 64 个、禁用 core dump。CPU/地址空间覆盖单进程插件；地址空间不是 RSS 账单，Workspace 写入也不是总磁盘配额。
- stdout 必须是单个严格 JSON 对象，重复字段、NaN、多份文档、非零退出和输出超限都失败；stderr 也计入共享输出预算。不自动重试。取消调用方的 asyncio Task、超时或失败会回收实际创建的进程组和执行快照。

进程协议输入包含 `schema="agentos.plugin-process/1"`、`plugin_id/version/extension_id`、`arguments`、`workspace` 与 `workspace_access`。默认 `workspace=null`。如宿主明确挂载项目：

```python
# Manifest 和 enable 都必须包含 workspace.read；写入还必须包含 workspace.write。
result = await manager.invoke(
    "example.process", "main", {"goal": "分析"},
    workspace=Path("/explicit/project"), workspace_access="read-only",
)
```

只接受现有、非符号链接目录；逐级以 `O_NOFOLLOW` 打开并固定目录句柄，再通过 bubblewrap 的 `--ro-bind-fd/--bind-fd` 挂载，防止校验后路径被替换。挂载句柄不会传给插件。拒绝系统目录、整个 HOME、HOME 的父目录，以及与平台数据根任意祖先/后代重叠的目录。HOME 内的独立项目可明确授权。挂载后项目内的文件属于已授权读取范围，**不会声称自动发现并隐藏项目内所有秘密**；不要为不可信插件授权含敏感文件的项目。`read-write` 是真实文件写权限，不代表资金、部署或其他业务授权。此版本始终不提供网络；请求 `network` 的进程插件明确不支持，而非共享宿主网络。

停用、回退 Profile 或移除宿主的 `sandbox=` 注入可阻止后续执行；已运行调用必须通过其 asyncio Task 显式取消。删除沙箱不会删除原插件源码或 Workspace 成果。

## 安装、版本与回退

公开生命周期入口为 `praxismesh.plugins.PluginManager`，CLI/API 应薄调用这些方法，不读其内部表：

- `install_directory(path, expected_id=None, expected_version=None)`：复制受预算约束的本地快照，不修改原始目录。
- `install_github(repository, revision, subdirectory=None, ...)`：只接受 `owner/repository` 与完整 40 位 Git commit。分支和可移动 tag 被拒绝。默认包位于仓库根；显式 `subdirectory="examples/plugin"` 可选择单仓中的插件包，来源记录保留该路径。
- `versions(id)`、`select_version(id, version)`：列出和选择已安装版本。
- `enable(id, granted_permissions=...)`、`disable(id)`、`get(id)`、`list()`。
- `uninstall(id)`：删除登记与经过所有权检查的平台快照，保留原始本地目录。

同版本安装拒绝覆盖。新版本安装不改变当前选择；显式 `select_version()` 才切换。新版本请求未获授权限或执行方式不受支持时，切换后保持禁用，不自动扩大权限。回退使用同一个 `select_version()`，不重建安装源。

`disable()` 阻止后续调用；已经进入可信宿主服务的操作由该服务的 Task/Run 生命周期管理，不能把禁用登记冒充已取消运行。

状态目录是 `<平台数据根>/plugins/`；默认平台数据根遵循 `PRAXISMESH_DATA_HOME`、`XDG_DATA_HOME/praxismesh`、`~/.local/share/praxismesh`。包快照、注册数据与下载暂存由插件服务拥有；源项目、凭据和旧生产安装不迁移进来。

### GitHub 下载边界

归档下载只向 `codeload.github.com` 发送通用 User-Agent，不附带用户身份或认证。每次下载在新的独立空目录解包，解释器不从该目录启动。默认本地代理为 `http://127.0.0.1:7890`；远程执行宿主由其配置显式传入 `network_proxy=None` 直连。

下载、gzip 展开、文件数量、单文件和总文件体积都受 `PackageLimits` 约束。拒绝绝对路径、路径穿越、链接、设备、FIFO、稀疏成员、重复条目、文件/目录拓扑冲突和多根归档；不使用 `extractall()`。固定 commit 提供明确来源版本，不等于插件经过安全审计或获得执行授权。

`subdirectory` 是严格相对 POSIX 目录，不是 URL 片段；拒绝绝对路径、空分量、`.`、`..`、反斜线、控制字符及 URL 编码/分隔字符。选目录时逐级 `O_NOFOLLOW`，不会跟随链接。索引可绑定该字段，`install_from_registry()` 不允许调用方覆盖条目路径。

根安装保留原有全归档最多 512 个成员的预算。显式子目录安装时，全归档最多检查 `max_archive_entries=4096` 个成员头，只将所选包落盘，目标包仍最多 512 个成员。两种方式都保留下载 8 MiB、gzip 展开 tar 20 MiB、所选文件 2 MiB、包总量 16 MiB 与深度 24 的默认限制。未选内容不运行、不落盘，但其路径、类型、链接、重复和拓扑仍检查；危险的外部条目同样导致安装失败。这样可以从含大量无关源码的单仓选择小插件，而不是放宽插件包本身的限制。

下载失败不自动重试。安装只解析元数据与复制快照，永不执行归档中的安装脚本。

## Orchestra 可选插件

[Orchestra](../packages/orchestra/) 在本仓维护，负责原生 Harness 执行策略、协作派工与资源调度。市场按本仓的固定提交和 `packages/orchestra` 子目录安装，不导入工作树代码。更新时先提交包源码，核对 `pyproject.toml`、`praxismesh-plugin.toml`、`praxismesh-deployment.toml` 版本一致，再另行提交索引。旧仓库安装与新来源不同，不能原位自动换源；保留原实例，另用新的 data-home 验证，回退时切回原实例。

工作台“扩展”中选择 Orchestra，检查来源与权限后点击“部署并启用”。它建立插件专有 venv、安装所选固定源码及依赖、生成独立空白配置，登记同一 Task/Run/Events 的 Runtime，并启动自己的本机用户级服务。既有生产配置、账号、服务和客户端 settings 都不接管。软件/服务就绪但尚无认证时明确显示 `installed_unconfigured`；HTTP 健康不证明模型任务成功。

CLI 等价入口，从本仓根运行：

```bash
praxismesh plugin deploy-index orchestra --index praxismesh/plugins/index.json \\
  --grant network --grant process.execute --grant workspace.read --grant workspace.write
praxismesh orchestra status
praxismesh orchestra on
praxismesh orchestra off
# 部署适配自动提供私有配置和端点，无需手工登记 Runtime
praxismesh run task_ID --runtime orchestra
```

工作台也提供“启用服务／停用服务／刷新状态／打开控制台”。服务只操作自身登记的 systemd unit；停用插件阻止新执行，卸载先停止自有服务，保留私有环境、配置和日志，避免删除用户数据。已运行任务由其原生 Run 生命周期负责取消，不以登记停用冒充进程已停止。

普通 `plugin install-index` 和本机/GitHub 快照安装仍只复制数据并保持禁用，不因为存在部署描述就执行安装。部署失败保留私有日志，不自动重试或接管已有目录。依赖由 Python 包索引解析，不声称整个依赖闭包已锁定；只有源码版本由市场 commit 固定。

### 工作台选择执行目标与本次参数

任务页选择 Runtime 后，可以填写本次模型/别名和超时（大于 0、最多 86400 秒），只影响这次 Run，不写用户或项目设置；留空沿用项目或 Runtime 配置。切换任务、Runtime 或连接身份时清空本次参数，避免把上一任务的目标带到下一任务。原生权限、费用与用户任务验收仍由各自入口负责。

选择 Orchestra 时，模型输入改为**执行目标 ID**下拉框（需要 Orchestra 0.1.3 或更新版本），不会把原始模型名误传为目标。工作台必须明确选择一个 `task_supported=true` 且 `available=true` 的目标；这只是本地执行器和后端接线满足，**不证明账号认证、额度、原生工具授权、上游健康或生成成功**。不支持 Sub 的原生会话目标保持不可选；没有可用目标时提示从扩展页打开控制台配置，并按 Orchestra 的既有发布流程使目标生效。候选不是运行配置，读取失败不自动选择目标、不重试任务、不切换到其他网关。

目录 API 为 `GET /api/plugins/orchestra/execution-targets`。默认只连接当前 data-home 中已启用部署插件自己的 `service_state.url`，不消费平台独立的 `--gateway-url`。后端对 `GET /v1/execution-targets` 做有界、本机、无代理、无认证转发且不跟随重定向的只读投影；只接受运行中目录和公开字段，不返回账号引用、路径或上游原始错误，不把目录声明提升为模型验收。旧插件缺少目录时返回明确升级提示。

**已有独立 Orchestra 的本机绑定**：仅在操作员明确选择该实例作为目录和托管执行来源后，使用本机 CLI（不是 HTTP 服务控制接口）。`--python` 必须是可信的独立 Orchestra 安装环境，保留 venv 路径，不传凭据。

```bash
praxismesh orchestra bind --instance /absolute/orchestra-home --python /absolute/orchestra-venv/bin/python
praxismesh orchestra status
praxismesh orchestra targets
```

绑定前验证插件授权、实例登记、unit、地址、健康及目录。绑定后 `status` 返回 `owner=external`，托管执行由该实例的 Python 读取自己的配置和账本，不复制到插件目录，不接受其他配置或端点覆盖；原生模式不变。实例离线或 unit、地址漂移时拒绝执行，不自动换实例。插件不能启停独立服务，升级或卸载前先 `praxismesh orchestra unbind`。解除只撤销绑定，不恢复过期 `ready`、不启动已退役服务。验证：`python3 -m pytest tests/test_external_orchestra.py -q`。

首次空白配置的设置服务可返回空目录，这不等于该配置可执行任务。`orchestra targets` 不指定配置时只发现本机原生入口，标记 `source=unconfigured`，不扫描账号或读取旧网关；显式 `--config` 仍要求完整有效配置，空白配置会明确拒绝，不伪造 canonical 目标。

CLI/SDK 行为不因工作台增加选择器而改变；显式单目标可使用：

```bash
praxismesh run task_ID --runtime orchestra --model TARGET_ID --timeout 120
```

其中 `TARGET_ID` 来自已配置的执行目录，不是模型名；省略 `--model` 时继续遵循项目配置和 Orchestra 原有默认池语义，工作台不会伪称该默认选择已获验证。真实回归覆盖 API → 合成子进程的 ID/超时传递以及项目默认值，合成收据不计真实模型验收。

参考 [OpenCode API 的目录与会话模型选择分离](https://opencode.ai/docs/build/api)及其 [GitHub 服务契约](https://github.com/anomalyco/opencode/blob/dev/services/site/src/docs/v1/content/server.mdx)：这里只复用只读目录与单次选模分离的做法，不引入其运行依赖或复制 Provider/账号配置。

### 免网关原生任务与仅安装执行器

Orchestra 部署描述声明 `[runtime.native]` 后，同一个插件 Runtime 可按次选择 `managed`（原有配置目标派工）或 `native`（原生任务）。本轮平台索引只声明 `claude-native` 与 `claude-official`，不因独立项目新增渠道就自动扩大平台支持。旧版本没有该声明时，工作台提示明确升级，不伪造能力。

首次部署可勾选“仅安装执行器，不启动服务”；API 为 `POST /api/plugins/orchestra/deploy` 的 `start_service:false`，CLI 等价操作为：

```bash
praxismesh plugin deploy-index orchestra --index praxismesh/plugins/index.json \
  --no-service --grant network --grant process.execute --grant workspace.read --grant workspace.write
praxismesh run task_ID --runtime orchestra --execution-mode native --channel claude-native --timeout 120
# 明确覆盖本次原生模型；MODEL_NAME 不是托管目标 ID
praxismesh run task_ID --runtime orchestra --execution-mode native --channel claude-official \
  --model MODEL_NAME --timeout 120
```

原生模式无需 Gateway YAML、配置模型池或 Orchestra HTTP 服务，即使插件私有配置已移除仍不依赖它。它直接调用隔离环境声明的 `python -I -m ... task`，任务经 stdin 传入，复用同一 Task/Run/Events、取消、超时、收据分类与人工产物验收；不新增推理循环，不增加原生权限参数，不跨渠道或账号重放。显式 `--gateway-config/--gateway-url` 在原生模式会被拒绝，不静默忽略。仅安装不会停止已经运行的插件服务，升级/切回仍保留原来的启停状态；这些操作均不接管生产网关。

工作台选择“免网关原生”后须明确选择渠道，模型输入可留空；留空保留原生客户端默认，**不继承项目或 Agent 中旧的托管目标 ID**。切换模式/渠道清空本次模型。原生超时为 1–3600 秒，仍可被 Orchestra 原生策略进一步收紧；项目默认超时超界时明确拒绝，须为本次填写合法超时，不自动截断。`claude-native` 沿用客户端连接与认证；`claude-official` 的本次官方路由及默认模型由 Orchestra 原生入口负责，平台不改宿主设置。

`GET /api/plugins/orchestra/native-channels` 使用已部署环境的只读 CLI 发现，不传配置、不访问网关 HTTP、不登录、不扫描账号、不调用模型；运行上限 5 秒、stdout/stderr 合计 1 MiB，私有诊断保存为部署目录的 `native-catalog.log`。仅投影部署声明的渠道，目录 `available` 只代表本机 CLI 等前提。目录不是 SDK 执行门禁或权限批准；原生执行器仍验证本次输入与原生政策。认证、生成、实际服务模型和账号未被验证时分别保持 `false` 或 `null`。

每次插件 Run 在 `result.execution` 保存 `mode/channel/requested_model`，包含在途、失败、权限拒绝、超时和取消。该字段记录请求，不冒充实际服务模型；真实收据仍在 `result.receipt`，原生轮次成功不自动完成 Task。合成进程和浏览器测试只验证接线，不计真实模型任务验收。恢复旧工作方式时明确选回托管模式；不需要删除环境或修改默认路由。

### 显式升级与切回

市场同时显示已部署版和索引版。选择“升级到 VERSION”后重新确认四项权限，后端核对确认时的版本和完整 commit；索引已变则要求刷新，不偷偷更换来源。先在新的专有 venv 安装并校验发行版本，安装失败不停止旧服务。准备完成后才停止旧插件服务、切换已选版本并进行实际健康检查。原本停止的服务保持停止，禁用的插件不被悄悄启用；不接管其他服务或重放业务任务。

升级沿用**当前插件已有配置路径**，不导入生产配置或认证；新版服务使用新的独立运行目录和账本，**不迁移旧账本**。旧环境、账本和日志保留。切换会中断插件自有服务，请在合适的维护窗口进行；在途原生任务的结果必须另行确认，不能把版本切换成功当作任务成功。切换失败时先确认新版停止，再恢复旧版选择和原先允许恢复的服务状态；停止或恢复无法确认时明确报 `rollback_failed`，不谎报恢复、不并行启动两版、不自动重试升级。

仅安装执行器时，**两版本都声明原生任务、旧服务真实状态为停止**的升级/切回允许网关配置文件缺失；仍沿用原配置路径，保留其缺失状态，不补造 YAML，不自动启动服务，也不导入其他实例的配置。原生任务继续直接使用已部署环境。若旧托管服务仍在运行，或任一版本不支持原生任务，须先恢复原配置文件（或在两版本均支持原生时明确停止旧服务），不会为了切换版本擅自停掉无法恢复的服务。链接（含断链）、目录、越界路径、部署所有权或描述漂移仍拒绝；配置内容未在本步骤解析，不把文件存在当作可执行或已认证。

CLI 从固定索引取得目标，不需要手工复制 SHA：

```bash
python3 - <<'PY'
import json, subprocess
from pathlib import Path
index = Path('praxismesh/plugins/index.json')
entry = next(row for row in json.loads(index.read_text())['plugins'] if row['id'] == 'orchestra')
subprocess.run(['praxismesh', 'plugin', 'upgrade-index', entry['id'], '--index', str(index),
                '--version', entry['version'], '--revision', entry['revision'],
                '--grant', 'network', '--grant', 'process.execute',
                '--grant', 'workspace.read', '--grant', 'workspace.write'], check=True)
PY
# 明确选择已部署旧版；不下载、不重装，继续沿用当前配置，使用旧版自身账本
praxismesh plugin activate-version orchestra 0.1.1 \\
  --grant network --grant process.execute --grant workspace.read --grant workspace.write
```

工作台在成功切换后提供“切回 VERSION”；API 为 `POST /api/plugins/{id}/upgrade`（`version/revision/granted_permissions`）与 `POST /api/plugins/{id}/activate`（`version/granted_permissions`）。已部署插件不能通过原始 `select_version` 跳过服务生命周期，普通未部署插件的版本选择不变。并发部署、升级、切回和服务开关共用已有部署锁，忙时明确拒绝，不新增队列或第二套状态库。

实现选择参考 [uv 独立工具环境与升级](https://docs.astral.sh/uv/concepts/tools/)及其 [GitHub 使用文档](https://github.com/astral-sh/uv/blob/main/docs/guides/tools.md)、[pipx 固定版本](https://pipx.pypa.io/stable/how-to/pin-packages.html)：复用当前固定快照、venv 和插件 registry，不增加另一套包管理器；由于还需验证自有服务和失败恢复，不对正在使用的 venv 原地升级。

## Registry 与 Profile

`Registry` 读取 `agentos.plugin-index/1` JSON，条目必须包含 `id/repository/revision/version/description`，可选 `subdirectory` 字符串绑定仓库内包路径。旧条目省略该字段仍表示仓库根，返回结构不被补造字段。`install_from_registry()` 走同一个安装器，校验 Manifest 的 ID、版本与索引一致，也不能被参数覆盖索引路径。索引条目不是信任背书、权限或模型费用批准。

现有 CLI 入口复用这些公共方法：

```bash
python -m praxismesh plugin registry --index /explicit/index.json
python -m praxismesh plugin install-index example.context --index /explicit/index.json
python -m praxismesh plugin enable example.context
python -m praxismesh plugin invoke example.context summary --arguments /explicit/arguments.json
```

`arguments.json` 是明确的输入数据；仓库示例模板需要 `workspace_name` 与 `task_goal`。索引中的 revision 必须是真实、已选定的完整 commit，不要用未来 SHA 或移动分支占位。安装不会自动启用。直接 SDK 选择子目录：

```python
# repository/revision 来自调用方明确选择的真实来源，不在这里伪造官方发布条目。
manager.install_github(repository, revision, subdirectory="examples/plugin")
```

CLI 的声明式平台能力必须显式加 `plugin invoke ... --platform-context`，并在 `--workspace-id` 与 `--run-id` 中恰选一个。前者仅公共 Global/Workspace 上下文，后者从真实 Run 推导 Task/任务片/Session。不开该开关时不提供 HostServices；单独传 `--run-id` 会拒绝，JSON 参数不能覆盖绑定身份。`--access read-write` 仍不使这三个只读能力可写。

下面从仓库根通过实际 `python -m praxismesh` 进程运行临时示例；Workspace ID 从 CLI 返回值取得，不要求复制身份或修改用户全局配置：

```bash
python - <<'PY'
import json
from pathlib import Path
import subprocess
import tempfile

with tempfile.TemporaryDirectory(prefix="praxismesh-plugin-cli-") as temporary:
    home = Path(temporary)
    project = home / "project"
    project.mkdir()
    (project / "main.py").write_text("def hello():\n    return 1\n")
    def cli(*arguments):
        result = subprocess.run(["python3", "-m", "praxismesh", "--data-home", str(home / "state"), *arguments],
                                check=True, capture_output=True, text=True)
        return json.loads(result.stdout)
    workspace = cli("workspace", "attach", str(project))
    cli("map", "scan", workspace["id"])
    cli("memory", "write", workspace["id"], "示例知识：地图是静态观察", "--source", "example")
    cli("plugin", "install", "examples/platform-plugin")
    cli("plugin", "enable", "example.platform", "--grant", "workspace.read", "--grant", "context.read")
    arguments = home / "arguments.json"
    arguments.write_text("{}")
    result = cli("plugin", "invoke", "example.platform", "overview", "--arguments", str(arguments),
                 "--platform-context", "--workspace-id", workspace["id"])
    assert result["result"]["steps"][0]["status"] == "complete"
    assert result["result"]["steps"][1]["records"][0]["source"] == "example"
    print("根 CLI 已通过同一平台服务消费地图与记忆；未启动 Runtime")
PY
```

Run 绑定只改变宿主能力读取范围，不挂载 Workspace，也不创建或启动 Run；例如对已有、明确选定的 Run 使用 `--platform-context --run-id "$RUN_ID"`。该方式支持 `task.get`，但仍不接受任意 Task ID。

进程插件需要宿主额外明确提供沙箱；CLI 使用 `python -m praxismesh plugin --process-sandbox enable PLUGIN_ID --grant process.execute`，执行也必须带 `--process-sandbox invoke ...`。Workspace 挂载通过实际登记的 `--workspace-id` 选择，权限和只读/写策略仍校验。该开关不是网络请求或 Manifest 可以自动设置的批准。当前进程不支持 HostServices RPC，CLI 拒绝将 `--platform-context` 与 `--process-sandbox` 混用，避免默默忽略平台能力或把公共上下文绑定误当文件挂载。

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
python -m pytest tests/test_plugins.py tests/test_plugin_process.py -o addopts= -q
```

生命周期测试使用本地目录、合成归档和可信能力回调。进程测试会在真实沙箱内运行仓库测试自行生成的无模型程序，验证权限、文件系统、网络、fork/线程拒绝、CPU/内存/文件/输出上限、超时与取消回收；不联网、不调用真实模型。缺少宿主沙箱时实际进程测试明确 skip，不能把 skip 当运行验收。这些测试不证明任意第三方插件安全，也不代表官方索引上线。

研究参考：

- [Python 插件发现指南](https://packaging.python.org/en/latest/guides/creating-and-discovering-plugins/) 与 [Entry points 规范](https://packaging.python.org/en/latest/specifications/entry-points/)：复用注册/兼容概念，但不自动加载未知可执行 entry point。
- [`packaging` 版本与范围解析](https://packaging.pypa.io/en/stable/specifiers.html)：直接复用成熟 PEP 440 实现，不自行比较版本字符串。
- [bubblewrap 的安全模型](https://github.com/containers/bubblewrap/blob/main/README.md)：复用现有命名空间/挂载工具，策略由宿主明确构造，不把二进制存在当安全证明。
- [libseccomp BPF 导出](https://man7.org/linux/man-pages/man3/seccomp_export_bpf.3.html)：使用系统库解析本机 ABI 并生成过滤器，不自行维护系统调用编号。
- [Spec Kit Extension Architecture](https://github.com/github/spec-kit/blob/main/design/extension.md)：参考声明式扩展、固定来源与安装边界；未复制其实现，不把 Manifest 校验当沙箱。

本阶段没有发布外部仓库、改变生产服务或替用户批准第三方进程执行。
