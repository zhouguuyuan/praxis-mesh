"""Skills/Hooks 浏览器测试专用临时 HOME，不读取或修改真实客户端。"""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from praxismesh.server import create_app

if __name__ == "__main__":
    with TemporaryDirectory(prefix="praxismesh-client-browser-") as root:
        home = Path(root) / "user"
        skill = home / ".claude/skills/find-skills/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: find-skills\ndescription: 本地技能发现示例\n---\n不返回正文")
        (home / ".claude/settings.json").write_text(json.dumps({
            "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "SYNTHETIC_SECRET_COMMAND"}]}]}}))
        os.environ["HOME"] = str(home)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        os.environ.pop("CODEX_HOME", None)
        executable = home / ".local/bin/claude"
        executable.parent.mkdir(parents=True)
        executable.write_text("#!/bin/sh\nexit 1\n")
        executable.chmod(0o700)
        app = create_app(Path(root) / "state", token="client-browser-test-only",
                         allowed_origins=("http://127.0.0.1:4188",))
        uvicorn.run(app, host="127.0.0.1", port=58788, log_level="warning", access_log=False)
