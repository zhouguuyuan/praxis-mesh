# 可编辑的角色文件

使用 `org role template` 创建角色目录，再用 `org role import` 将职责、正式指令和知识显式写入组织数据库。不会自动扫描项目、调用模型、执行输入文件或授予原生工具权限；任务、任职、收件箱和执行记录仍只由 SQLite 保存。

## 目录与格式

```text
research/
├── role.toml
├── instructions.md
└── knowledge/
    └── experiment.md
```

`role.toml`：

```toml
schema = "agentos.role/1"

[role]
name = "Research"
purpose = "持续研究与实验验证"
requirements = []
capacity = 1
responsibilities = ["研究设计", "实验验证"]
authority = ["提出研究建议"]
scope = ["research"]
interfaces = ["提供带来源的研究结论"]
```

只有 `name` 必填；其余字段使用模板中的默认值。声明中的 `authority` 是组织职责描述，不会改变 Runtime 的工具权限或业务执行授权。`model`、`command`、`permissions` 及其他未知字段会被拒绝。

- `instructions.md` 导入现有 Role Memory，类型为 `instruction`；有效内容由执行上下文确定性加载，不参与相似度排名。
- `knowledge/*.md` 导入类型为 `knowledge` 的 Role Memory；可由现有 FTS5／可选检索入口查询，不自动成为指令。只读取该层的 `.md` 文件，不递归读取项目或历史会话。
- 来源使用 `role-file:<绝对文件路径>`。正文按 UTF-8 原样保存，空文件不产生 Memory。

## CLI

以下 `STATE` 和 `ORG` 分别表示调用方明确选择的数据目录和已有组织 ID。源码开发请使用隔离数据目录，不将部署状态导入源码。

```bash
praxismesh --data-home STATE org role template ./research --name Research
# 编辑上述三个位置，再显式导入：
praxismesh --data-home STATE org role import ORG ./research
# 更新已有 Role 时，ROLE 为上次返回的真实 role.id：
praxismesh --data-home STATE org role import ORG ./research --role-id ROLE
```

模板要求目标目录不存在，包括既有空目录也不会覆盖。首次导入创建 Role；遇到同名职责会拒绝，不能仅按名称覆盖。更新必须明确提供同组织的有效 Role ID；不会迁移、复制或重新认领该 Role 的任务。

## 无需搬运 ID 的本地示例

在仓库根目录直接执行，或使用已安装源码包的 Python 环境执行。此例只使用临时目录与 SQLite，不调用模型、不启动服务，也不修改生产状态。

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from praxismesh.organization_role_files import RoleFiles
from praxismesh.sdk import Platform

with TemporaryDirectory(prefix='role-files-doc-') as temporary:
    root = Path(temporary)
    project = root / 'project'
    project.mkdir()
    with Platform(root / 'data') as platform:
        workspace = platform.workspaces.attach(project, kind='persistent')
        organization = platform.organization.create('本地角色示例', workspace_id=workspace.id)
        files = RoleFiles(platform.organization)
        directory = root / 'research'
        files.template(directory, name='Research')
        (directory / 'instructions.md').write_text('保留已有成果。\n', encoding='utf-8')
        imported = files.apply(organization.id, directory)
        role_id = imported['role']['id']
        assert len(imported['memory_ids']) == 1
        unchanged = files.apply(organization.id, directory, role_id=role_id)
        assert unchanged['changed'] is False
        agent = platform.organization.register(organization.id, workspace.id, 'manual')
        lease = platform.organization.acquire(agent.id, role_id)
        task = platform.organization.create_task(role_id, workspace.id, '检查上下文', ['指令已加载'])
        execution = platform.organization.claim(lease.id, lease.token, task.id)
        context = platform.organization.build_context(execution.id, lease.token)
        assert context['instructions'][0]['content'] == '保留已有成果。\n'
        assert platform.tasks.runs(task.id) == []
```

## 更新、回退与失败

一次导入先验证全部文件，再事务更新 Role、Memory、FTS 与来源事件；任何验证或数据库错误都会拒绝本次更新。重复导入未变化的文件保持 Memory ID，不重复追加正文。`role.files_applied` 记录显式导入动作，即使内容未变也可追溯这次操作。

更新只替换或失效**同一目录来源**的 Memory：修改文件创建带 `supersedes` 的新版本，移除或清空文件使该来源的旧 Memory 失效；其他人类指令、手工 Memory、任务及其他目录来源不受影响。移动目录后来源不同，不会自动撤销旧目录的指令，需要明确失效旧记录，不能把路径变化默认为授权撤销。

回退时恢复版本控制中的角色文件，再对同一 Role ID 显式导入；历史 Memory 仍保留，不删除用户数据。有效任职者必须满足更新后的能力需求，席位不能缩减到有效任职数量以下；冲突时先通过既有任职／能力接口处理，导入不会擅自撤任或切换模型。

输入仅接受实际目录与普通 UTF-8 文件，拒绝符号链接和 FIFO。单文件最多256000字节，最多100个知识文件，指令和知识总计最多1000000字节。该读取边界不是 OS 沙箱，也不改变同 Unix 用户进程的文件权限。

## 验证与参考

```bash
python3 -m pytest tests/test_organization_role_files.py tests/test_organization_role_files_cli.py -q
```

测试使用实际临时 SQLite、CLI 重开连接和文件系统，覆盖上下文消费、角色持续存在、更新失效、重复导入、输入拒绝和任职约束；不证明真实模型的研究质量或生产迁移已经验收。

有界公开检索参考了 [Codex TOML 角色模板](https://github.com/Friz-zy/ai-capability-registry/blob/main/templates/agents/codex/agent-role.toml)、[Theta Manifest](https://github.com/tamarillo-ai/theta-spec/blob/main/docs/manifest/index.md) 与 [ttal roles.toml](https://github.com/tta-lab/ttal-cli/blob/main/templates/ttal/roles.toml)。采用 TOML 与独立指令文件的可读形式，不复制其代码、不引入依赖，也不导入它们的模型、工具、权限或 Hook 配置；实时状态继续复用本仓库唯一数据库。
