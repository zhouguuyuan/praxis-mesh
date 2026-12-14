"""Actual root CLI → official MCP stdio → local ONNX/Qdrant.

Tiny synthetic model verifies host configuration/process boundaries/actual retrieval, not BGE weights/quality.
"""
import asyncio
import os
from pathlib import Path
import sys

import pytest

mcp = pytest.importorskip("mcp")
pytest.importorskip("qdrant_client")
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from praxismesh.sdk import Platform
from praxismesh.vectors import BGEM3ONNXEmbedder, QdrantMemoryIndex
from test_bge_onnx import tiny_model  # Reuse the verified offline graph, not another generator.


def test_real_cli_stdio_consumes_explicit_local_index_and_releases_it(tmp_path, tiny_model):
    home = tmp_path / "state"
    root = tmp_path / "source"
    root.mkdir()
    index_path = tmp_path / "local index"
    embedder = BGEM3ONNXEmbedder(tiny_model, threads=1)
    with Platform(home) as service:
        workspace = service.workspaces.attach(root)
        engine = service.context(workspace_id=workspace.id)
        scope = engine.workspace_scope(workspace.id)
        record = engine.write(scope, "English-only local evidence", source="fixture:synthetic-onnx")
        assert engine.search(scope, "无词面交集") == []
        with QdrantMemoryIndex(index_path, embedder) as index:
            assert index.index(service.store, scope, [record["id"]])["indexed"] == 1
    entry = Path(__file__).resolve().parents[1] / "scripts" / "praxismesh"
    # Reuse existing official SDK dependencies read-only; execute actual root CLI without deployment state.
    dependencies = str(Path(mcp.__file__).resolve().parents[1])
    environment = {**os.environ, "PYTHONPATH": dependencies, "HF_HUB_OFFLINE": "1",
                   "HF_HUB_DISABLE_TELEMETRY": "1", "OPENBLAS_NUM_THREADS": "2",
                   "OMP_NUM_THREADS": "2", "MKL_NUM_THREADS": "2"}
    params = StdioServerParameters(command=sys.executable, args=[str(entry),
        "--data-home", str(home), "mcp", "--workspace-id", workspace.id,
        "--context-model", str(tiny_model), "--context-index", str(index_path)],
        env=environment, cwd=str(tmp_path))

    async def consume():
        async with asyncio.timeout(30):
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = (await session.list_tools()).tools
                    assert not {"task_run", "memory_write", "run_cancel"} & {tool.name for tool in tools}
                    schema = next(tool.inputSchema for tool in tools if tool.name == "memory_search")
                    assert set(schema["properties"]) == {"query", "limit"}
                    capability = await session.call_tool("capabilities_get", {})
                    assert not capability.isError
                    assert capability.structuredContent["context_index_configured"] is True
                    found = await session.call_tool("memory_search", {"query": "无词面交集"})
                    assert not found.isError
                    result = found.structuredContent
                    assert result["retrieval"]["vector"] == {"status": "available"}
                    assert [row["id"] for row in result["records"]] == [record["id"]]
                    assert result["records"][0]["instruction_priority"] == "data_only"
    asyncio.run(consume())
    # After stdio exit the index can reopen; process exit alone does not prove retrieval success.
    with QdrantMemoryIndex(index_path, embedder) as reopened:
        assert reopened.client.count(reopened.collection).count == 1
