"""显式本地官方权重的小样本实测；不作为通用收益或真实生成模型验收。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from praxismesh.context import ContextEngine
from praxismesh.runtime.claude_code import ClaudeCodeRuntime
from praxismesh.sdk import Platform
from praxismesh.vectors import BGEM3ONNXEmbedder, QdrantMemoryIndex


QUERY = '如何避免把访问密钥泄漏到代码仓库？'
POLICY = 'Never commit API keys or access tokens to version control.'


@pytest.fixture(scope='module')
def real_embedder():
    selected = os.environ.get('PRAXISMESH_BGE_M3_ONNX_MODEL_PATH')
    if not selected:
        pytest.skip('未显式选择已有官方 BGE-M3 ONNX 权重；没有实测语义模型')
    import importlib.metadata
    import resource
    started = time.monotonic()
    import socket
    def forbidden(*args, **kwargs):
        raise AssertionError('本地 BGE-M3 实测不得联网')
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, 'connect', forbidden)
        embedder = BGEM3ONNXEmbedder(selected, batch_size=1, threads=2)
        print('真实本地 BGE-M3 dense ONNX；仅本例选定权重，不运行模型目录中的代码。', flush=True)
        print('fastembed=' + importlib.metadata.version('fastembed') + '; onnxruntime=' + importlib.metadata.version('onnxruntime'), flush=True)
        yield embedder
    print(json.dumps({'scope': 'two_local_synthetic_cases_not_general_benchmark',
                      'elapsed_seconds': time.monotonic() - started,
                      'peak_rss_kib_linux': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}, ensure_ascii=False), flush=True)


def test_real_bge_cross_language_toy_ranking(real_embedder):
    values = real_embedder.encode([QUERY, POLICY,
        'The navigation buttons adapt to a narrow phone viewport.',
        'A quarterly sales report compares revenue across regions.'])
    assert len(values) == 4 and all(len(row) == 1024 for row in values)
    assert all(abs(sum(value * value for value in row) - 1) < 1e-4 for row in values)
    scores = [sum(a * b for a, b in zip(values[0], row)) for row in values[1:]]
    print('仅这组固定 toy 句子的 cosine：' + json.dumps(scores), flush=True)
    assert scores[0] > max(scores[1:])


class SyntheticContextReceiver(ClaudeCodeRuntime):
    def command(self, request):
        program = ('import json,sys; from pathlib import Path; '
                   'Path("received-context.txt").write_text(sys.stdin.read()); '
                   'print(json.dumps({"type":"result","subtype":"success","is_error":False}))')
        return [sys.executable, '-I', '-c', program]


def test_real_bge_qdrant_rrf_reaches_platform_run(real_embedder, tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    subprocess.run(['git', 'init', '-q', str(project)], check=True, timeout=10)
    with QdrantMemoryIndex(tmp_path / 'vectors', real_embedder) as index:
        with Platform(tmp_path / 'state', context_index=index,
                      runtime_factory=lambda runtime, home, **options: SyntheticContextReceiver(home, **options)) as app:
            workspace = app.workspaces.attach(project)
            task = app.tasks.create(workspace.id, QUERY, acceptance=('真实向量命中进入合成原生进程的上下文',))
            memory = app.context(workspace_id=workspace.id)
            scope = memory.workspace_scope(workspace.id)
            record = memory.write(scope, POLICY, source='synthetic:credential-policy')
            index.index(app.store, scope, [record['id']])
            # 中英文没有 FTS 词项交集；不能只让字面匹配掩盖向量接线失败。
            assert ContextEngine(app.store).search(scope, QUERY) == []
            assert any(row['id'] == record['id'] for row in memory.search(scope, QUERY))
            run = app.run(task.id, 'claude-code', timeout=5)
            assert run.status == 'succeeded' and run.process_exit_code == 0
            assert POLICY in (project / 'received-context.txt').read_text()
            assert app.tasks.get(task.id).status == 'awaiting_acceptance'
