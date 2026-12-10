# Context Engine

`agentos.context.ContextEngine` 复用平台 Store 的 `contexts`、`context_fts` 和 `project_maps`，不维护另一套任务或记忆数据库。Core 可以不加载这项能力。

## 已实现

- Global、Workspace、Task、Session 四类作用域。
- 知识、决策、经验、操作方法四类记忆；明确来源、创建／更新时间、软失效。
- SQLite FTS5 检索、中文子串补充检索、RRF 排序融合。
- 可选 VectorSearch port。向量候选仍必须通过 SQLite 的作用域和失效过滤，不能借外部索引读取其他任务片。
- 根据实际 Run 推导工作空间、Task、Slice 和 Session，构建有界任务上下文、项目区域摘要与相关记忆。
- 所有检索记录标记 `instruction_priority=data_only`。不自动导入全部会话，不将记忆内容提升为指令。

工作空间公开知识可以在该空间共享。同一任务片的 Task 内容可按任务片协作读取；其他任务片、其他工作空间的私有内容不可见。Session 内容还绑定当前 Task 与实际 Run 中记录的原生会话，不能因为两个任务使用相同 Session 字符串就互相读取。

`workspace_scope()` 只提供 Global 与 Workspace 内容，不能用来读写 Task／Session 记忆。执行器应调用 `scope_for_run()`；不要将客户端自报的 `ContextScope` 当作认证。网络 API 和工具调用仍需由宿主绑定真实执行身份，Python 对象和本地 SQLite 不是恶意同用户进程的操作系统沙箱。

## 使用

```python
from agentos.core.store import Store
from agentos.context import ContextEngine

with Store() as store:
    memory = ContextEngine(store)
    scope = memory.scope_for_run(actual_run_id)
    record = memory.write(
        scope,
        "已验证的项目经验",
        source="tests/test_example.py::test_behavior",
        kind="experience",
        target="workspace",
    )
    matches = memory.search(scope, "项目经验")
    memory.update(scope, record["id"], content="经新证据修正后的经验")
    memory.invalidate(scope, record["id"])
    context = memory.build(actual_run_id, query="当前任务关键词", max_chars=16000)
```

上下文预算单位明确是字符，不冒充精确 token 数。用户目标与约束不能被静默截断；预算过低会要求提高预算。项目区域及记忆摘要在裁剪时报告 `truncated`／`excerpt_truncated`，完整来源仍保留在状态库。

## 可选语义检索

实现 `VectorSearch.search(query, limit) -> list[str]` 即可接入本地向量索引。返回值是记忆 ID，原文与访问边界仍由 ContextEngine 持有。不同检索器的原始分数不可直接相加，使用排名进行 RRF 融合。

本轮没有安装或下载 BGE-M3、SentenceTransformers、Qdrant，也没有宣称已完成这些库的实际集成。外部 embedding 服务、模型下载或网络存储需要独立选择与授权；默认 SQLite 路径不依赖它们。

## 验证

`tests/test_context.py` 使用真实临时 SQLite 库，检查跨任务片／跨工作空间／跨会话过滤、私有作用域推导、FTS 更新与失效、中文检索、查询转义、恶意向量候选过滤、上下文数据优先级与跨 Store 恢复。不使用真实模型或生产状态。

这些库级测试不证明 Web／CLI／MCP 已经接线，也不证明恶意插件已获操作系统隔离。对应连接必须分别用真实消费测试确认。
