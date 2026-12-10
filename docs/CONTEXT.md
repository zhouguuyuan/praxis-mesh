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

`agentos.vectors.QdrantMemoryIndex` 已对接官方 Qdrant Client 的本地持久模式，不能传 URL 或 API key，不开启服务、不上传内容。只显式索引选中的记忆 ID；vector payload 保存 ID、版本、模型标识与作用域键，不复制原文。查询先按作用域筛选，再由 SQLite 复核；失效、其他任务片／Session、已更新但尚未重建的旧向量都不会返回。不同模型标识分离，collection 维度不符会拒绝，不覆盖旧数据。

```bash
python -m pip install -e '.[vectors]'       # 仅可选 Qdrant Client
# 需要本地 BGE-M3 时才安装较重的 torch/SentenceTransformers 依赖：
python -m pip install -e '.[embeddings]'
```

```python
from pathlib import Path
from agentos.sdk import Platform
from agentos.vectors import BGEM3Embedder, QdrantMemoryIndex

# 这些值由宿主明确选择；模型目录必须已存在，不自动下载权重。
embedder = BGEM3Embedder(model_path, batch_size=2)
with QdrantMemoryIndex(Path(data_home) / "vectors", embedder) as index:
    with Platform(data_home, context_index=index) as api:
        memory = api.context(workspace_id=workspace_id)
        scope = memory.workspace_scope(workspace_id)
        record = memory.write(scope, "经验证的项目经验", source="明确测试来源")
        index.index(api.store, scope, [record["id"]])
        matches = memory.search(scope, "相关问题")
        # 同一个索引会被实际 Run 的 Context 构建消费，作用域从 Run 推导。
        run = api.run(task_id, "codex")  # 显式执行；保留原生审批及验收边界
```

`BGEM3Embedder` 仅做 1024 维 dense embedding，不宣称实现 BGE-M3 的 sparse／ColBERT 路径。只加载所选本地 SentenceTransformers 标准 Transformer/Pooling/Normalize 模块，CPU、`local_files_only=True`、`trust_remote_code=False`、safetensors；不会为了缺权重而联网或运行自定义模型代码。供应的权重真实性与许可仍由宿主核实，长文受模型自身序列长度限制，不冒充全文精确匹配。

向量适配器异常时仍用 SQLite FTS5，`engine.vector_status` 与构建结果的 `retrieval.vector` 明确标记 degraded 和异常类型，不把异常里的私有内容复制进上下文。索引生命周期由可信宿主负责，`Platform.close()` 不擅自关闭共享索引。默认 CLI/API/MCP 不加载权重，Core 也不依赖这些包。

真实 Qdrant Client 1.16.2 本地持久化、作用域过滤、重启、失效及 `Platform.run → 原生合成进程收到向量检索上下文` 已测试。BGE-M3 加载参数与安全拒绝仅做合成契约测试；没有下载或运行真实权重，语义质量、CPU/RAM 和端到端收益仍未验收。

## 验证

`tests/test_context.py` 使用真实临时 SQLite 库，检查跨任务片／跨工作空间／跨会话过滤、私有作用域推导、FTS 更新与失效、中文检索、查询转义、恶意向量候选过滤、上下文数据优先级与跨 Store 恢复。不使用真实模型或生产状态。

这些库级测试不证明 Web／CLI／MCP 已经接线，也不证明恶意插件已获操作系统隔离。对应连接必须分别用真实消费测试确认。
