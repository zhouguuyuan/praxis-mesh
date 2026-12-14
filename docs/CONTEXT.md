# Context Engine

`praxismesh.context.ContextEngine` reuses Store `contexts`, `context_fts` and `project_maps`, without another task/memory database. Core can operate without loading it.

## Scope and storage

- Global, Workspace, Task and Session scopes.
- Knowledge, decision, experience and procedure memories with explicit sources, created/updated times and soft invalidation.
- Writes, updates, invalidations and Events commit together. Events carry IDs/scope/kind, not copied content/sources. Task/Session changes stay in private task events rather than workspace broadcasts.
- SQLite FTS5, supplementary Chinese substring search and reciprocal-rank fusion (RRF).
- Optional VectorSearch candidates still pass SQLite ownership/invalidation checks; external indexes cannot expose other task fragments.
- Actual Runs determine Workspace, Task, Slice and Session for bounded task context, project-region summaries and relevant memories.
- Every retrieved record has `instruction_priority=data_only`. No automatic session import or promotion of memory to instructions.

Public Workspace knowledge is shared within that workspace. Tasks in the same fragment may collaborate on Task content; other fragments/workspaces remain private. Session memory also binds the current Task and native Session recorded in its actual Run. Matching session strings across tasks do not grant access.

`workspace_scope()` exposes Global/Workspace only, not Task/Session read/write. Executors use `scope_for_run()`. Caller-supplied `ContextScope` is not authentication: network/tool hosts must bind actual execution identity. Python objects/local SQLite are not OS isolation from malicious same-user processes.

## Use the existing Store

The following is an API sketch: `actual_run_id` comes from an existing Run in the selected Store.

```python
from praxismesh.core.store import Store
from praxismesh.context import ContextEngine

with Store() as store:
    memory = ContextEngine(store)
    scope = memory.scope_for_run(actual_run_id)
    record = memory.write(
        scope,
        "Verified project experience",
        source="tests/test_example.py::test_behavior",
        kind="experience",
        target="workspace",
    )
    matches = memory.search(scope, "project experience")
    memory.update(scope, record["id"], content="Experience revised by new evidence")
    memory.invalidate(scope, record["id"])
    context = memory.build(actual_run_id, query="current task keywords", max_chars=16000)
```

Budgets measure characters, not exact tokens. Goals/constraints are never silently truncated; insufficient budgets require an increase. Region/memory excerpts report `truncated/excerpt_truncated`, retaining complete sources in state.

## Enable retrieval in an API host

Default `praxismesh serve` uses SQLite FTS5 without models, downloads or scans of existing memories. A trusted host may explicitly choose a verified local official BGE-M3 ONNX directory:

```bash
python -m pip install -e '.[api,vectors,embeddings-onnx]'
praxismesh --data-home /path/to/state serve \
  --context-model /path/to/trusted-bge-m3-onnx \
  --context-index /path/to/local-qdrant-index
```

Both flags are required together. HTTP cannot choose model directories, backends or executables. The CLI owns the index and closes it after service exit/startup failure. Python hosts may lend an existing index through `create_app(home, context_index=index)` and must close it after API shutdown; Platforms/per-request handlers do not close shared indexes.

The legal flow is:

1. Write sourced Workspace memory.
2. Explicitly `POST /api/workspaces/{id}/memory/index` with `{"record_ids":["actual-memory-ID"]}`.
3. `GET /api/memory/search?workspace_id=...&q=...`.

Both requests require local Bearer authentication. Validate the entire batch before encoding. Index up to 100 current Workspace records, never global/private Task/Session data or automatic session imports. Updates invalidate old-vector versions until explicitly reindexed; invalidated records never return. The workbench shows actual availability/fallback status and, on configured hosts, can index one selected result ID without rebuilding other records.

Search retains `records` and reports `retrieval.vector.status`: `not_configured`, `available` after a successful query, or `degraded` with exception type and `fallback=sqlite_fts5`. Available does not mean every memory is indexed. Private paths/credentials from model errors are omitted. Index failures return 503 while preserving SQLite/FTS, never false success.

A shared lock serializes local Qdrant client/encoder use. Each request constructs/closes its own thread-local SQLite Store. This local mode serves small single-process hosts, not cross-process sharing. [Qdrant’s thread contract](https://github.com/qdrant/qdrant-client/blob/v1.20.0/qdrant_client/qdrant_client.py) requires external synchronization; disabling thread checks alone is not thread safety.

Rollback stops the service and restarts without both context flags. SQLite remains; indexes are not deleted. This four-scope Context connection is distinct from the organization five-layer bridge and establishes no long-term quality/benefit claim.

## Optional vector backends

Implement `VectorSearch.search(query, limit) -> list[str]` to return memory IDs. ContextEngine retains original content/access boundaries. RRF merges ranks, never incompatible raw scores.

`QdrantMemoryIndex` uses official local persistent Qdrant Client, rejects URL/API-key configuration and starts no server/uploads. Explicit selected IDs alone are indexed. Payload stores ID, version, model identity and scope keys, not text. Query filters first, then SQLite rechecks scope/invalidation. Other fragments/Sessions, invalidated records and stale versions are excluded. Model identities are separate; incompatible collection dimensions reject without overwrite.

```bash
python -m pip install -e '.[vectors]'
# Install heavier torch/SentenceTransformers only when selecting local BGE-M3.
python -m pip install -e '.[embeddings]'
```

The following sketch requires host-selected model/state/workspace/task values. The final line explicitly executes a native task and may incur model costs; it is not an offline example.

```python
from pathlib import Path
from praxismesh.sdk import Platform
from praxismesh.vectors import BGEM3Embedder, QdrantMemoryIndex

# Existing verified local weights; never automatically downloaded.
embedder = BGEM3Embedder(model_path, batch_size=2)
with QdrantMemoryIndex(Path(data_home) / "vectors", embedder) as index:
    with Platform(data_home, context_index=index) as api:
        memory = api.context(workspace_id=workspace_id)
        scope = memory.workspace_scope(workspace_id)
        record = memory.write(scope, "Verified project experience", source="explicit test provenance")
        index.index(api.store, scope, [record["id"]])
        matches = memory.search(scope, "related question")
        # Actual Run context consumes this index, deriving scope from Run identity.
        run = api.run(task_id, "codex")  # Native approvals and acceptance remain authoritative.
```

`BGEM3Embedder` provides 1024-dimensional dense embeddings only, not sparse/ColBERT. It accepts standard local SentenceTransformers Transformer/Pooling/Normalize modules on CPU with `local_files_only=True`, `trust_remote_code=False` and safetensors. Missing weights never trigger downloads/custom code. Hosts verify authenticity/licensing; model sequence limits mean long text is not exact full-text matching.

### Official ONNX dense without torch

`BGEM3ONNXEmbedder` reuses FastEmbed’s public custom-model API, tokenizer, CLS pooling and L2 normalization. It is CPU/1024-dimensional dense only. Existing safetensors security is not weakened to support official pickle.

```bash
python -m pip install -e '.[vectors,embeddings-onnx]'
```

```python
from praxismesh.vectors import BGEM3ONNXEmbedder, QdrantMemoryIndex

# Trusted host prepares/verifies official weights, not an untrusted project-supplied path.
embedder = BGEM3ONNXEmbedder(model_path, batch_size=1, threads=2)
# Continue with the same QdrantMemoryIndex -> Platform(context_index=...) connection above.
```

Required files: `config.json`, `tokenizer_config.json`, `special_tokens_map.json`, `tokenizer.json`, `onnx/model.onnx` and `onnx/model.onnx_data`. Metadata/file sizes are bounded; links cannot escape. External tensors, including subgraph/attribute tensors, may reference same-directory `model.onnx_data` only. The loader imports no model-directory Python, registers no third-party custom operator libraries and accepts no URL/download flags. FastEmbed uses `specific_model_path`, `local_files_only=True` and CPU provider. Hosts own weight authenticity, licensing and compatible versions; this is not an OS sandbox against arbitrary native-parser vulnerabilities.

Defaults are batch_size=1 and threads=2, each explicitly configurable from 1–8. They reserve no memory. The 2.27 GB model still needs several GiB RAM; tokenizer sequence truncation does not imply exact full-text retrieval. Model identity `BAAI/bge-m3:onnx:dense` is separate from the original backend; equal dimensions do not establish interchangeable spaces. Missing files/dependencies fail without pickle conversion, downloads or backend switching. Removing the optional index retains FTS5.

Bounded research on **2026-12-10** inspected [official BGE-M3](https://huggingface.co/BAAI/bge-m3), MIT, revision `5617a9f61b028005a4858fdac845db406aefb181`. It supplies ONNX graph/external data but no root model.safetensors. Actual outputs are `token_embeddings/sentence_embedding`; this path explicitly selects the former for FastEmbed CLS/normalization. It reuses [FastEmbed local loading](https://github.com/qdrant/fastembed/blob/main/fastembed/text/text_embedding.py), not an unmerged BGE-M3 PR, modified library registry or rewritten tokenizer/inference loop. Source packages contain no weights and the backend does not download them.

```bash
# Tiny actual ONNX/FastEmbed integration/path tests without model weights.
python -m pytest tests/test_bge_onnx.py -q
# Explicit real-weight test; missing local path skips without downloading.
PRAXISMESH_BGE_M3_ONNX_MODEL_PATH=/private/verified-bge-m3 \
  OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2 \
  python -m pytest tests/test_bge_onnx_model.py -q -s
```

Vector failures retain SQLite FTS5 and report degraded status/exception type through `engine.vector_status` and built `retrieval.vector`, excluding private exception content. Trusted hosts own shared-index lifetime; `Platform.close()` does not close it. Default CLI/API/MCP and Core load no weights/dependencies.

Historical coverage verified Qdrant Client 1.16.2 persistence, filtering, restart, invalidation and actual `Platform.run` delivery of vector context to a synthetic native process. The SentenceTransformers loader had synthetic contract coverage only.

On **2026-12-10**, two bounded official-ONNX CPU toy cases passed: a Chinese credential-protection query ranked the relevant English sentence above two unrelated sentences, cosine approximately 0.623/0.341/0.318; English memory without an FTS hit reached a synthetic native process through actual BGE → Qdrant/RRF → Platform.run, with Task still awaiting acceptance. FastEmbed 0.9.1/ONNX Runtime 1.32.0, batch=1/threads=2, took 5.72 seconds including initialization with Linux peak RSS 1,660,236 KiB. The run bounded AS to 6 GiB and CPU to 120 seconds and denied Python network connections. These observations establish neither general retrieval quality, long-text/batch bounds, generative capability nor cost benefit.

## Verification

`tests/test_context.py` uses temporary actual SQLite to cover cross-fragment/workspace/session filtering, private-scope derivation, FTS updates/invalidation, Chinese search, escaping, hostile vector candidates, data priority and cross-Store recovery, without real models/production state.

Library tests alone do not prove Web/CLI/MCP integration or malicious-plugin OS isolation. Verify each connection through actual consumption.
