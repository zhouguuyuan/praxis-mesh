"""浏览器集成测试独有的本地服务，不读取生产数据或调用模型。"""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
from agentos.server import create_app
from agentos.runtime import register_runtime
from agentos.runtime.terminal import TerminalRuntime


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
    with TemporaryDirectory(prefix="agentos-browser-state-") as home:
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
        app = create_app(home, token="browser-integration-test-only",
                         allowed_origins=("http://127.0.0.1:4173",))
        uvicorn.run(app, host="127.0.0.1", port=58765, log_level="warning", access_log=False)
