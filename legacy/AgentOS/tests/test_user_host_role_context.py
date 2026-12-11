"""发现钩子须给出可执行的角色分派契约，而非仅声明两个模型别名。"""
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from AgentOS.integrations.claude_code import user_host_runtime as runtime


class RoleContextTest(unittest.TestCase):
    def test_both_events_deliver_dispatch_and_consumption_contract(self):
        binding = {
            "home": "/tmp/host with space", "name": "example",
            "project_root": "/tmp/project", "state_root": "/tmp/state",
            "config_dir": "/tmp/config",
        }
        for event in ("SessionStart", "SubagentStart"):
            with self.subTest(event=event):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    runtime._emit_hook(event, binding)
                hook = json.loads(out.getvalue())["hookSpecificOutput"]
                self.assertEqual(hook["hookEventName"], event)
                text = hook["additionalContext"]
                for required in ("实际派发给 Sub", "独占文件", "聚焦验收",
                                 "不递归转派", "provider/model/usage", "超时或拒绝"):
                    self.assertIn(required, text)
                self.assertIn("dispatch --task", text)

    def test_unregistered_project_emits_no_governance_context(self):
        out = io.StringIO()
        with patch.object(runtime, "_read_payload", return_value={"cwd": "/tmp/off"}), \
             patch.object(runtime, "_resolve", return_value=None), \
             contextlib.redirect_stdout(out):
            self.assertEqual(runtime._hook(["--event", "SessionStart"], None, None), 0)
        self.assertEqual(out.getvalue(), "")
