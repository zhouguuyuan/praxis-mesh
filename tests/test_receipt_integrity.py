"""Receipt integrity through actual Platform and owned synthetic Python clients only."""
from __future__ import annotations

import json
import sys

import pytest

from praxismesh.runtime import ClaudeCodeRuntime
from praxismesh.runtime.receipts import classify_receipt
from praxismesh.sdk import Platform
from test_receipts import ACP, CLAUDE


def without_seatmux_exit():
    return {key: value for key, value in ACP.items() if key != "seatmux_exit_code"}


@pytest.mark.parametrize("receipt,status", [
    (without_seatmux_exit(), "succeeded"),
    *[({**ACP, "seatmux_exit_code": value}, "unknown") for value in (None, False, True, 0.0, "0", [], {})],
    *[({**CLAUDE, "error": value}, "failed") for value in ({}, [], False, 0)],
    ({**CLAUDE, "error": {"code": []}}, "failed"),
    ({**CLAUDE, "error": {"code": {}}}, "failed"),
    ({**CLAUDE, "status": []}, "unknown"),
    ({**CLAUDE, "status": {}}, "unknown"),
    ({**ACP, "error": None}, "succeeded"),
    (CLAUDE, "succeeded"),
])
def test_receipt_requires_real_exit_evidence_and_no_error_marker(receipt, status):
    assert classify_receipt(receipt, 0)["status"] == status


@pytest.mark.parametrize("receipt,status", [
    (without_seatmux_exit(), "succeeded"),
    ({**ACP, "seatmux_exit_code": False}, "unknown"),
    ({**ACP, "seatmux_exit_code": 0.0}, "unknown"),
    ({**CLAUDE, "error": {}}, "failed"),
    ({**CLAUDE, "error": []}, "failed"),
    ({**CLAUDE, "error": {"code": []}}, "failed"),
    ({**CLAUDE, "error": {"code": {}}}, "failed"),
    ({**CLAUDE, "status": []}, "unknown"),
    ({**CLAUDE, "status": {}}, "unknown"),
    ({**CLAUDE, "permission_denials": [{"tool_name": "Write"}]}, "blocked"),
    (ACP, "succeeded"),
    (CLAUDE, "succeeded"),
])
def test_platform_retains_artifact_but_does_not_promote_incomplete_receipt(tmp_path, receipt, status):
    root = tmp_path / "project"
    root.mkdir()
    # Synthetic wrapper receipts; no SeatMux/official Claude CLI executed.
    payload = {**CLAUDE, **receipt, "session_id": "synthetic-session"}
    executable = tmp_path / "synthetic-client"
    executable.write_text(
        f"#!{sys.executable}\nimport json,sys\nfrom pathlib import Path\n"
        "sys.stdin.read()\nPath('artifact.txt').write_text('actual synthetic artifact')\n"
        f"print({json.dumps(json.dumps(payload, ensure_ascii=False))})\n"
    )
    executable.chmod(0o700)

    def factory(name, home, **options):
        return ClaudeCodeRuntime(home, executable=str(executable))

    with Platform(tmp_path / "state", runtime_factory=factory) as platform:
        workspace = platform.workspaces.attach(root)
        task = platform.create_task(workspace.id, "Produce this synthetic artifact", acceptance=("Check actual file",))
        run = platform.run(task.id, "claude-code")
        assert run.process_exit_code == 0, "Preserve synthetic client’s actual zero exit"
        assert (root / "artifact.txt").read_text() == "actual synthetic artifact"
        assert run.status == status
        assert run.result["receipt"] == payload
        assert run.result["classification"]["status"] == status
        if status == "succeeded":
            assert platform.tasks.get(task.id).status == "awaiting_acceptance"
        else:
            assert platform.tasks.get(task.id).status not in {"awaiting_acceptance", "done"}
