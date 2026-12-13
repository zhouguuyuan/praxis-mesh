"""浏览器集成测试独有的本地服务，不读取生产数据或调用模型。"""
from contextlib import ExitStack
from pathlib import Path
import os
import sys
from tempfile import TemporaryDirectory

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from praxismesh.server import create_app
from praxismesh.runtime import register_runtime
from praxismesh.runtime.terminal import TerminalRuntime
from praxismesh.runtime.claude_code import ClaudeCodeRuntime


class BrowserAnalysisRuntime(ClaudeCodeRuntime):
    """真实子进程只运行本仓合成输出脚本，不是 Claude 模型或 OS 沙箱验收。"""
    name = "browser-analysis-fixture"
    supports_read_only = True
    supports_resume = False
    supports_terminal = False

    def command(self, request):
        return [sys.executable, "-I", str(Path(__file__).with_name("semantic_fixture.py")), request.prompt, request.run_id]


class BrowserTaskDefinitionRuntime(BrowserAnalysisRuntime):
    """只回报实际收到的 Task 定义，用于浏览器输入到原生请求的消费测试。"""
    name = "browser-definition-fixture"

    def command(self, request):
        return [sys.executable, "-I", str(Path(__file__).with_name("task_definition_fixture.py")), request.prompt, request.run_id]


def browser_terminal(home, *, terminal=False):
    class BrowserTerminal(TerminalRuntime):
        def capabilities(self):
            return {**super().capabilities(), "terminal_opt_in": True,
                    "terminal": terminal, "send": terminal, "resize": terminal}

        def start(self, request):
            if not terminal:
                raise NotImplementedError("浏览器测试 PTY 需要显式 opt-in")
            return super().start(request)

    adapter = BrowserTerminal(home, native_runtime="custom", executable=sys.executable,
                              arguments=(str(Path(home) / "browser_pty_fixture.py"),))
    adapter.name = "browser-pty"
    return adapter


if __name__ == "__main__":
    with TemporaryDirectory(prefix="praxismesh-browser-state-") as home, ExitStack() as resources:
        Path(home, "browser_pty_fixture.py").write_text(
            'import sys\n'
            'print("PTY_READY", flush=True)\n'
            'count = 0\n'
            'for line in sys.stdin:\n'
            '    if line.strip() == "exit":\n'
            '        print("PTY_DONE", flush=True)\n'
            '        break\n'
            '    count += 1\n'
            '    print(f"PTY_ECHO_{count}:" + line.strip(), flush=True)\n', encoding="utf-8")
        register_runtime("browser-pty", browser_terminal)
        register_runtime("browser-analysis-fixture", lambda home: BrowserAnalysisRuntime(home, executable=sys.executable))
        register_runtime("browser-definition-fixture", lambda home: BrowserTaskDefinitionRuntime(home, executable=sys.executable))
        index = None
        if os.environ.get("PRAXISMESH_TEST_CONTEXT_INDEX") == "1":
            from praxismesh.vectors import QdrantMemoryIndex
            class BrowserEncoder:
                # 仅验证浏览器消费真实本地索引，不是 BGE 质量实验。
                dimension = 2
                model_id = "browser-synthetic-2d"
                def encode(self, texts):
                    return [[1.0, 0.0] for _ in texts]
            index = resources.enter_context(QdrantMemoryIndex(Path(home) / "vectors", BrowserEncoder()))
        app = create_app(home, token="browser-integration-test-only",
                         allowed_origins=("http://127.0.0.1:4173",), context_index=index,
                         gateway_url="http://127.0.0.1:58766")
        uvicorn.run(app, host="127.0.0.1", port=58765, log_level="warning", access_log=False)
