# 执行经验进入角色知识

绑定 Execution 的组织 MCP 可以通过 `role_knowledge_remember` 显式保存本职责的可共享经验，继任 Agent 使用现有 `memory_search` 检索，不需要宿主重新复制正文。

## 工具契约

仅当可信宿主预绑定有效的 Workspace、Role、Execution、token，并明确启用 `enable_execution=True` 时提供：

```text
role_knowledge_remember(content: str, supersedes: str | None = None)
```

返回 `memory`、`data_only=True`、`native_permissions_changed=False`。`memory` 是现有 Memory 对象，不是第二份笔记或队列：

- Role 由实际 Appointment 和 Task 归属决定，类型固定为 `knowledge`，来源固定为 `execution:实际Execution ID`。工具不能选择组织、角色、类型、来源或 token。
- 正文为 1–64000 字符。只保存有来源、可复用的显式经验，不自动提取整段私有上下文、内部推理或全部 transcript。保存到 Role 意味着本职责未来的合法检索者可以读取这段正文。
- 更新须提供当前有效的 `supersedes` ID，只能替代同一 Role、由 Execution 产生的普通知识；通过真实 `role.knowledge_learned` 事件核对来源，人工自填 `execution:` 前缀不算原生写入证明。不能覆盖人工或角色文件来源知识，更不能替代 `instruction`、`constraint`。人类仍可使用已有宿主记忆管理接口更正或失效知识。
- 有效 Execution/token 检查、版本更新、Memory/FTS 写入与来源事件处于同一 SQLite 写事务中。租约到期、撤任、执行结束或 Task 归属变化后拒绝写入；不能用旧内容重试绕过代次检查。
- 同一 Execution 的相同正文和 `supersedes` 精确重试，若对应版本仍有效，复用原 Memory ID，不堆积重复记录。若版本已被继续更新，旧更新请求不能分叉。
- `role.knowledge_learned` 事件关联真实 Task、Execution、Agent、Role 及 Memory；来源只证明记录来自哪次执行，不证明模型结论正确、任务已完成或费用已核实。

默认只读服务不提供该工具。底层复用 `OrganizationService.learn()` 和原有 `remember()` 的同一事务写入实现，不新建版本表、后台提炼 Agent、权限系统或 RAG 服务。

## 五层知识的原生检索范围

`memory_search(query, limit=10)` 保持原有参数，不接受调用者自报的 scope、owner、Task 或 Agent。未绑定 Execution 的服务仍只检索 Organization、当前 Workspace、当前 Role 三层公共记录。宿主预绑定有效 Execution 后，额外检索该执行唯一 Task 和实际 Agent 的两层私有记忆；即使未开启写工具，也可以在有效绑定范围内只读。

私有范围的代次/归属校验与检索在同一事务中执行。撤任、执行结束或 Task 归属变化后拒绝检索，不悄悄降级为“查无记录”；同一职责其他 Task、其他 Agent 和其他 Role 的私有记录不会因检索词相同而可见。旧平台 Context 仍只补充 Workspace 公共资料，不据调用者自报 Slice 扩大私有范围。结果继续是 `data_only`。

## 完整离线继承示例

以下代码不调用模型、不启动服务。所有身份来自实际返回值；任职释放后，新的 Agent 重新认领原任务并检索前任经验。

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from praxismesh.sdk import Platform

with TemporaryDirectory() as temporary:
    root = Path(temporary)
    project = root / 'project'
    project.mkdir()
    home = root / 'state'
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        service = platform.organization
        org = service.create('知识继承示例', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Research')
        task = service.create_task(role.id, workspace.id, '核对实验结果', ['已核对'])
        first = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(first.id, role.id)
        execution = service.claim(lease.id, lease.token, task.id)
        memory = service.learn(execution.id, lease.token, '实验样本需要保留异期对照。')
        assert memory.kind == 'knowledge'
        assert service.learn(execution.id, lease.token, memory.content).id == memory.id
        service.release(lease.id, lease.token)
    with Platform(home) as reopened:
        service = reopened.organization
        successor = service.register(org.id, workspace.id, 'manual')
        next_lease = service.acquire(successor.id, role.id)
        next_execution = service.claim(next_lease.id, next_lease.token, task.id)
        inherited = service.memories(org.id, 'role', role.id, query='实验样本')
        assert [item.id for item in inherited] == [memory.id]
        context = service.build_context(next_execution.id, next_lease.token)
        assert context['instructions'] == []  # 经验不是新增指令。
```

知识检索仍标记为 `data_only`，不会因为相似度或正文声称“必须执行”而进入确定性指令层。不自动以知识记录替代验收，不声称模型抗注入或原生 OS 沙箱已经验证。

## 验证与参考

针对性测试入口，每批不超过三个文件：

```bash
python3 -m pytest -v tests/test_organization_learning.py tests/test_organization_memory_updates.py
# 后一批需要已有的官方 mcp 可选依赖环境：
python3 -m pytest -v tests/test_organization_learning_mcp.py tests/test_organization_learning_stdio.py
# 五层检索与私有读取撤任竞态：
python3 -m pytest -v tests/test_organization_memory_scope.py
```

覆盖实际数据库重开与继任检索、来源保护、跨归属拒绝、版本分叉拒绝、独立连接撤任竞争及事件失败回滚。原生工具另由官方 MCP 内存会话和真实 CLI stdio 子进程验证；它们不使用真实模型，也不证明任意 Runtime 已自动配置此工具。

有界参考：[magpie 的来源保护与作用域](https://github.com/yetone/magpie/blob/main/docs/subsystems/memory.md)、[memspec 的显式范围](https://github.com/siimvene/memspec)、[mnemonic 的更新契约](https://github.com/danielmarbach/mnemonic)。采用来源保护、明确作用域和显式更新的最小契约；不采用其文件真源、自动 Git 同步、额外索引或审查流程，继续使用现有 SQLite Memory/FTS。没有复制第三方代码或增加依赖。
