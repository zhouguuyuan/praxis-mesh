"""浏览器集成测试独有的本地服务，不读取生产数据或调用模型。"""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
from agentos.server import create_app


if __name__ == "__main__":
    with TemporaryDirectory(prefix="agentos-browser-state-") as home:
        app = create_app(home, token="browser-integration-test-only",
                         allowed_origins=("http://127.0.0.1:4173",))
        uvicorn.run(app, host="127.0.0.1", port=58765, log_level="warning", access_log=False)
