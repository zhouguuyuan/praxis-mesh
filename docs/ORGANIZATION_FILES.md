# 组织目录声明

`organization.toml` 可以一次导入多个持久职责、指令和知识；所有变更在同一个 SQLite 事务中提交，不创建另一份任务队列或任职状态。

## 最短入口

```bash
praxismesh org definition template ./organization-definition --name "研究组织"
# 编辑 organization.toml 与 roles/* 中的角色文件后，明确导入：
praxismesh org definition import ./organization-definition
# 同一数据目录内再次导入，根据已记录的来源复用同一组织和 Role：
praxismesh org definition import ./organization-definition
```

模板只创建新目录，不覆盖既有目录，不登记 Agent、不调用模型。源码未安装时，使用 `PYTHONPATH=. python3 -m praxismesh` 代替 `praxismesh`；可用 `--data-home DIRECTORY` 选择独立数据目录。

## 文件契约

```toml
schema = "agentos.organization/1"

[organization]
name = "研究组织"
kind = "persistent"

[[roles]]
directory = "roles/generalist"

[[roles]]
directory = "roles/research"
```

每个声明目录包含[角色文件](ROLE_FILES.md)：`role.toml`、可选 `instructions.md` 和 `knowledge/*.md`。新角色目录可用 `praxismesh org role template ./organization-definition/roles/research --name Research` 创建，然后明确加入 `[[roles]]`。

- `organization` 只接受 `name`、`kind`；`kind` 为 `temporary` 或 `persistent`，默认后者。
- 必须明确列出 1–100 个角色，路径严格为 `roles/名称`，拒绝符号链接、重复路径/名称及越界路径。不自动扫描代码目录。
- 每个角色继续沿用 RoleFiles 的 UTF-8、普通文件、大小与数量限制。整个声明及所有角色文件先验证，再开始数据库写入。
- 不接受模型、Runtime 命令、原生权限、凭据或项目路径；角色文件中的 `authority` 也不是 OS 授权。
- 文件不会被执行或后台监视。修改指令只有再次成功导入才进入有效上下文；删除一个角色内部的来源文件则在再次导入该角色时使对应旧记忆失效。

## 更新与身份

首次导入默认创建组织。重复导入通过 `organization.files_applied` 来源事件恢复真实组织与 Role ID，不按名称猜测覆盖；没有第二套身份表。来源使用解析后的绝对目录，移动目录后不会自动猜测原关联。

`--organization-id ORG_ID` 明确选择既有组织；`--workspace-id WORKSPACE_ID` 明确关联既有 Workspace，不复制项目代码。ID 应来自现有调用返回值。若同一目录曾用于多个组织，省略 `--organization-id` 会拒绝歧义。

首次将某角色目录绑定到既有职责时，可在对应 `[[roles]]` 下增加 `role_id = "实际Role ID"`，并明确选择组织。目标必须同组织且有效；同一 Role 不能同时由两个声明目录覆盖。已记录的目录不能通过改写 `role_id` 偷换职责；迁移使用既有组织演化入口。

从清单省略 Role **不会**删除、归档、撤任，也不会失效其指令、转移任务或丢弃成果；响应的 `retained_role_ids` 列出保留项，重新加入仍复用原身份。职责删除和迁移需要各自显式操作。所有声明中的 Role、Memory、FTS、组织元数据、Workspace 关联及来源事件同事务提交；后面的角色导入失败会回滚前面的变更，包括缩容或能力需求与现任者冲突的情况。

## 不手工复制 ID 的离线闭环

以下示例使用临时目录，导入职责后通过显式 Role 启动领取任务，再读取真实执行上下文。`manual` 只是登记的执行来源，不代表安装了同名 Runtime Adapter；没有模型调用或外部操作，也不宣称任务完成。

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from praxismesh.organization_files import OrganizationFiles
from praxismesh.sdk import Platform

with TemporaryDirectory() as temporary:
    root = Path(temporary)
    project = root / 'project'
    project.mkdir()
    definition = root / 'definition'
    OrganizationFiles.template(definition, name='示例组织')
    (definition / 'roles/generalist/instructions.md').write_text(
        '保留已有成果，缺少证据时明确说明。', encoding='utf-8')
    with Platform(root / 'state') as platform:
        workspace = platform.workspaces.attach(project, kind='persistent')
        result = OrganizationFiles(platform.organization).apply(
            definition, workspace_id=workspace.id)
        org_id = result['organization']['id']
        role_id = result['roles'][0]['role']['id']
        task = platform.organization.create_task(
            role_id, workspace.id, '检查继承的职责指令', ['已核对有效上下文'])
        selected = platform.organization_lifecycle.start(
            project, 'manual', org_id=org_id, human_role_id=role_id)
        assert selected.execution.task_id == task.id
        context = platform.organization.build_context(
            selected.execution.id, selected.appointment.token)
        assert context['instructions'][0]['content'] == '保留已有成果，缺少证据时明确说明。'
        repeated = OrganizationFiles(platform.organization).apply(definition)
        assert repeated['organization']['id'] == org_id
        assert repeated['changed'] is False
```

失败时 CLI 返回错误，不部分导入。先修正声明或显式处理任职冲突，再重试同一入口；无需重建组织。回退源文件版本后重新导入可回退声明及文件来源记忆，**不会**回退任务、任职、执行或外部动作。

## 已验证范围与设计参考

针对性测试覆盖实际 SQLite 重开、独立连接并发首次导入、晚期写入失败整体回滚、现任者能力冲突回滚、来源歧义、身份绑定、路径拒绝和 CLI 到执行上下文的消费链路。上述 Python 示例已离线执行；不代表真实模型、生产迁移或原生权限隔离已经验收。

参考 [Agent Companies 组织包规范](https://agentcompanies.io/specification)、[ztare 启动清单](https://github.com/sparckix/ztare/blob/main/org/bootstrap_manifest.yaml) 和 [sx 清单规范](https://github.com/sleuth-io/sx/blob/main/docs/manifest-spec.md)，只采用明确入口及职责目录的表达形式；未引入其任务文件队列、自动 Git 发布、独立审计库或权限语义。没有复制第三方实现或新增依赖。
