"""Skills/Hooks Temporary HOME dedicated to browser tests; real clients are not read or modified."""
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
        skill.write_text("---\nname: find-skills\ndescription: Local skill discovery example\n---\nBody is not returned")
        (home / ".claude/settings.json").write_text(json.dumps({
            "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "SYNTHETIC_SECRET_COMMAND"}]}]}}))
        os.environ["HOME"] = str(home)
        app = create_app(Path(root) / "state", token="client-browser-test-only",
                         allowed_origins=("http://127.0.0.1:4188",))
        uvicorn.run(app, host="127.0.0.1", port=58788, log_level="warning", access_log=False)
