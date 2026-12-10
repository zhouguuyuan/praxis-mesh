import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from AgentOS.coop import runner, subordinate


def test_subordinate_execution_packet_prompt(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("# placeholder\n", encoding="utf-8")
    spec = subordinate.build_task_spec(
        task="fixture",
        owned=["a.py"],
        verify="fixture-check",
        root=str(tmp_path),
    )
    prompt_sub = runner._build_dispatch_prompt(spec, [], capability_note="GOVERNANCE_MARKER")
    assert "GOVERNANCE_MARKER" not in prompt_sub
    assert "Sub 执行包" in prompt_sub

    spec.target_model_tier = "superior"
    prompt_sup = runner._build_dispatch_prompt(spec, [], capability_note="GOVERNANCE_MARKER")
    assert "GOVERNANCE_MARKER" in prompt_sup
