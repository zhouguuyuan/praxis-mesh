# Context Engine

`praxismesh.context.ContextEngine` 复用平台 Store 的 `contexts`、`context_fts` 和 `project_maps`，不维护另一套任务或记忆数据库。Core 可以不加载这项能力。

## 已实现

- Global、Workspace、Task、Session 四类作用域。
- 知识、决策、经验、操作方法四类记忆；明确来源、创建／更新时间、软失效。
- 写入、更新、失效与对应 Events 同事务提交；事件仅含 ID／scope／kind，不复制记忆正文或来源。Task／Session 变更保留在任务事件流，不向工作空间公共流广播。
- SQLite FTS5 检索、中文子串补充检索、RRF 排序融合。
- 可选 VectorSearch port。向量候选仍必须通过 SQLite 的作用域和失效过滤，不能借外部索引读取其他任务片。
- 根据实际 Run 推导工作空间、Task、Slice 和 Session，构建有界任务上下文、项目区域摘要与相关记忆。
- 所有检索记录标记 `instruction_priority=data_only`。不自动导入全部会话，不将记忆内容提升为指令。

工作空间公开知识可以在该空间共享。同一任务片的 Task 内容可按任务片协作读取；其他任务片、其他工作空间的私有内容不可见。Session 内容还绑定当前 Task 与实际 Run 中记录的原生会话，不能因为两个任务使用相同 Session 字符串就互相读取。

`workspace_scope()` 只提供 Global 与 Workspace 内容，不能用来读写 Task／Session 记忆。执行器应调用 `scope_for_run()`；不要将客户端自报的 `ContextScope` 当作认证。网络 API 和工具调用仍需由宿主绑定真实执行身份，Python 对象和本地 SQLite 不是恶意同用户进程的操作系统沙箱。

## 使用

```python
from praxismesh.core.store import Store
from praxismesh.context import ContextEngine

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

## API／工作台宿主启用

默认 `praxismesh serve` 仅使用 SQLite FTS5，不加载模型、不下载文件、不扫描已有记忆。可信宿主可选择已核实来源的本地官方 BGE-M3 ONNX 目录：

```bash
python -m pip install -e '.[api,vectors,embeddings-onnx]'
praxismesh --data-home /path/to/state serve \
  --context-model /path/to/trusted-bge-m3-onnx \
  --context-index /path/to/local-qdrant-index
```

两个参数必须同时提供；HTTP 不能选择模型、目录、后端或可执行文件。CLI 是唯一资源 owner，在服务结束或启动失败时关闭索引。Python 宿主可调用 `create_app(home, context_index=index)` 借用既有索引；调用方负责在 API 停止后关闭它，Platform／每次 HTTP 请求不会关闭共享索引。

合法流程是：写入有来源的 Workspace 记忆 → 显式 `POST /api/workspaces/{id}/memory/index`，body 为 `{"record_ids":["实际记忆ID"]}` → `GET /api/memory/search?workspace_id=...&q=...`。两个请求均需本机 Bearer token；索引操作只允许当前 Workspace 有效记录，不索引全局或 Task／Session 私有内容。整批范围先验证，再编码；一次最多 100 条，不自动导入会话。正文更新后旧向量会被版本检查排除，必须再次显式索引；失效后的向量不再返回。工作台检索后显示实际可用／回退状态，已配置宿主时可在当前空间的单条结果上点击“建立语义索引”；该按钮只提交这一条 ID，不自动重建其他记录。

检索响应保留 `records` 并返回 `retrieval.vector.status`：未配置为 `not_configured`；查询成功为 `available`（不表示所有记忆已索引）；运行失败为 `degraded`，同时返回异常类型及 `fallback=sqlite_fts5`，不返回模型错误中的本机路径或凭据。索引失败返回 503，SQLite 正文和 FTS 保留，不伪报索引成功。

共享 Qdrant 本地 client 与编码器由同一锁串行使用，各 API 请求仍在自己的线程创建／关闭 SQLite Store；没有跨线程复用平台 Store。该本地模式适用于小规模单进程宿主，不是跨进程共享服务。Qdrant 官方 [线程参数契约](https://github.com/qdrant/qdrant-client/blob/v1.20.0/qdrant_client/qdrant_client.py) 要求调用方承担外部同步，本实现不把关闭线程检查当作线程安全本身。

回退：停止该服务，省略两个 `--context-*` 参数重新启动；SQLite 记忆保留，索引目录不会自动删除。这里连接的是 Global／Workspace／Task／Session 四级 Context，不是组织五层 Memory bridge，也不证明长期检索质量或收益。

## 可选语义检索

实现 `VectorSearch.search(query, limit) -> list[str]` 即可接入本地向量索引。返回值是记忆 ID，原文与访问边界仍由 ContextEngine 持有。不同检索器的原始分数不可直接相加，使用排名进行 RRF 融合。

`praxismesh.vectors.QdrantMemoryIndex` 已对接官方 Qdrant Client 的本地持久模式，不能传 URL 或 API key，不开启服务、不上传内容。只显式索引选中的记忆 ID；vector payload 保存 ID、版本、模型标识与作用域键，不复制原文。查询先按作用域筛选，再由 SQLite 复核；失效、其他任务片／Session、已更新但尚未重建的旧向量都不会返回。不同模型标识分离，collection 维度不符会拒绝，不覆盖旧数据。

```bash
python -m pip install -e '.[vectors]'       # 仅可选 Qdrant Client
# 需要本地 BGE-M3 时才安装较重的 torch/SentenceTransformers 依赖：
python -m pip install -e '.[embeddings]'
```

```python
from pathlib import Path
from praxismesh.sdk import Platform
from praxismesh.vectors import BGEM3Embedder, QdrantMemoryIndex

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

### 官方 ONNX dense 路径（不安装 torch）

`BGEM3ONNXEmbedder` 通过 FastEmbed 的公开自定义模型接口，复用 tokenizer、CLS pooling 和 L2 归一化。它只做 CPU、1024 维 dense，不冒充 sparse／ColBERT。原 `BGEM3Embedder` 的 safetensors 安全契约不变；不会为了兼容官方 pickle 而降低加载约束。

```bash
python -m pip install -e '.[vectors,embeddings-onnx]'
```

```python
from praxismesh.vectors import BGEM3ONNXEmbedder, QdrantMemoryIndex

# 可信宿主预先准备并核实官方权重；不是不可信项目提交的路径。
embedder = BGEM3ONNXEmbedder(model_path, batch_size=1, threads=2)
# 然后仍使用上例同一个 QdrantMemoryIndex → Platform(context_index=...) 接线。
```

目录须包含 `config.json`、`tokenizer_config.json`、`special_tokens_map.json`、`tokenizer.json`、`onnx/model.onnx`、`onnx/model.onnx_data`。模型元数据及文件大小有界，文件不能通过符号链接逃逸；ONNX 外部张量只可引用图同目录的 `model.onnx_data`，包括子图／属性张量。加载器不导入模型目录 Python、不注册第三方自定义算子库，不接受 URL 或下载开关；FastEmbed 使用 `specific_model_path`／`local_files_only=True` 与 CPU provider。权重真实性、许可及适配版本仍由宿主负责；这不是抵御任意恶意原生模型解析器的 OS 沙箱。

默认 batch_size=1、ONNX threads=2，均只可显式选 1–8；这不预留或保证宿主有足够 RAM。2.27 GB 官方模型仍需数 GiB 内存，长文本受所选 tokenizer 的序列上限截断，不代表全文精确检索。模型名 `BAAI/bge-m3:onnx:dense` 与原后端分离，不用同维度推断可混用的向量空间。缺文件／依赖时明确失败，不转换 pickle、不下载、不换后端；去掉可选索引即可继续 FTS5。

2026-12-10 的有界公开研究确认：[官方模型](https://huggingface.co/BAAI/bge-m3)（MIT），所选发布 revision `5617a9f61b028005a4858fdac845db406aefb181` 提供 ONNX 图与外部数据；没有根 `model.safetensors`。其真实输出为 `token_embeddings`／`sentence_embedding`，这里显式选择前者并由 FastEmbed 执行 CLS／归一化。复用 [FastEmbed 公开本地加载 API](https://github.com/qdrant/fastembed/blob/main/fastembed/text/text_embedding.py)；没有照搬其未合并的 BGE-M3 PR、修改库内注册表实现或自行重写 tokenizer／推理循环。后端自身不负责模型下载，源代码包不附带这些权重。

```bash
# 无权重的微型真实 ONNX/FastEmbed 接线及路径边界；不是语义模型实测：
python -m pytest tests/test_bge_onnx.py -q
# 已有经核实的官方本地权重时显式实测，缺少路径时明确 skip，不自动下载：
PRAXISMESH_BGE_M3_ONNX_MODEL_PATH=/private/verified-bge-m3 \
  OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2 \
  python -m pytest tests/test_bge_onnx_model.py -q -s
```

向量适配器异常时仍用 SQLite FTS5，`engine.vector_status` 与构建结果的 `retrieval.vector` 明确标记 degraded 和异常类型，不把异常里的私有内容复制进上下文。索引生命周期由可信宿主负责，`Platform.close()` 不擅自关闭共享索引。默认 CLI/API/MCP 不加载权重，Core 也不依赖这些包。

真实 Qdrant Client 1.16.2 本地持久化、作用域过滤、重启、失效及 `Platform.run → 原生合成进程收到向量检索上下文` 已测试。原 SentenceTransformers 加载路径仍仅有合成契约测试。2026-12-10，官方固定版本 ONNX 在本机 CPU 的两项小样本实测通过：中文凭据保护问题将英文相关句排在两个无关英文句之前（cosine 约 0.623／0.341／0.318）；无 FTS 命中的英文记忆经真实 BGE → Qdrant／RRF → Platform.run 进入合成原生进程，Task 仍等待目标验收。FastEmbed 0.9.1／ONNX Runtime 1.32.0，batch=1、threads=2，本次含初始化 5.72 秒、Linux 峰值 RSS 1,660,236 KiB；运行设 AS≤6 GiB、CPU≤120秒并禁止 Python 网络连接。这只是该机器、该版本、短文本与两个固定 toy case 的观测，不是长文本／大批量资源上界、通用语义质量、生成模型能力或成本收益验收。

## 验证

`tests/test_context.py` 使用真实临时 SQLite 库，检查跨任务片／跨工作空间／跨会话过滤、私有作用域推导、FTS 更新与失效、中文检索、查询转义、恶意向量候选过滤、上下文数据优先级与跨 Store 恢复。不使用真实模型或生产状态。

这些库级测试不证明 Web／CLI／MCP 已经接线，也不证明恶意插件已获操作系统隔离。对应连接必须分别用真实消费测试确认。
