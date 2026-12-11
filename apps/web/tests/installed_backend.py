"""安装包端到端夹具：不加载源码 Platform，不启动 Vite／Node 或模型。"""
import os
from pathlib import Path
import sys
import tempfile

site = Path(os.environ["PRAXISMESH_INSTALLED_SITE"]).resolve(strict=True)
sys.path.insert(0, str(site))
import praxismesh

if not Path(praxismesh.__file__).resolve().is_relative_to(site):
    raise RuntimeError("必须从显式独立安装目录消费 praxismesh，不允许源码回退")

import uvicorn
from praxismesh.server import create_app

with tempfile.TemporaryDirectory(prefix="praxismesh-installed-browser-state-") as home:
    app = create_app(home, token="browser-integration-test-only")
    if not app.state.web_workbench["enabled"]:
        raise RuntimeError("安装包未提供构建工作台；先 prepare_web，再构建并安装 wheel")
    print("测试安装包工作台：", praxismesh.__file__, flush=True)
    uvicorn.run(app, host="127.0.0.1", port=58766, log_level="warning")
