"""Backend dedicated to organization browser acceptance; temporary database and synthetic subprocesses, no models or production configuration."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from praxismesh.server import create_app
from praxismesh.runtime import register_runtime
from praxismesh.runtime.claude_code import ClaudeCodeRuntime


class OrganizationFixture(ClaudeCodeRuntime):
    name = "organization-browser-fixture"
    supports_read_only = True
    supports_resume = False
    supports_terminal = False

    def command(self, request):
        return [sys.executable, "-I", str(Path(__file__).with_name("organization_fixture.py")), request.run_id]


if __name__ == "__main__":
    register_runtime(OrganizationFixture.name, lambda home, **options: OrganizationFixture(home, executable=sys.executable))
    with TemporaryDirectory(prefix="organization-browser-state-") as home:
        app = create_app(home, token="browser-integration-test-only", allowed_origins=("http://127.0.0.1:4173",))
        uvicorn.run(app, host="127.0.0.1", port=58765, log_level="warning", access_log=False)
