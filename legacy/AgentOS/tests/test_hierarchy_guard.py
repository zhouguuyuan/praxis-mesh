"""hierarchy_guard 的行为测试（不调用任何 LLM / 真实业务目标）。"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = REPO_ROOT / "AgentOS/integrations/claude_code/hierarchy_guard.py"


def _load_guard():
    spec = importlib.util.spec_from_file_location("hierarchy_guard_under_test", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load_guard()

DEFAULT_CONFIG = """
model_aliases:
  agentos-superior:
    - cliproxy_codex_anthropic/gpt-6.1-sol
    - antigravity_opus/claude-opus-4-6-thinking
  agentos-subordinate:
    - antigravity_gemini/gemini-3.8-flash-high
    - deepseek_anthropic/deepseek-flash
"""


def _write_config(root: Path, text: str = DEFAULT_CONFIG) -> Path:
    path = root / guard.CONFIG_RELATIVE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    _write_config(tmp_path)
    return tmp_path


def _transcript(root: Path, models: list[str], name: str = "transcript.jsonl") -> Path:
    path = root / name
    lines = [
        json.dumps(
            {
                "type": "assistant",
                "message": {"role": "assistant", "model": model, "content": []},
            },
            ensure_ascii=False,
        )
        for model in models
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _payload(transcript: Path | str | None, tool_name: str = "Read", tool_input: dict | None = None) -> dict:
    payload: dict = {"tool_name": tool_name, "tool_input": tool_input or {}}
    if transcript is not None:
        payload["transcript_path"] = str(transcript)
    return payload


def _role(project: Path, transcript: Path | str | None) -> guard.RoleResolution:
    return guard.resolve_role(_payload(transcript), project)


def _decision(payload: dict, role) -> guard.ToolDecision:
    return guard.evaluate_tool(payload, role)


def _write_payload(path: str, tool: str = "Write") -> dict:
    return {"tool_name": tool, "tool_input": {"file_path": path, "content": "x"}}


# ---------------------------------------------------------------------------
# 真实角色判定
# ---------------------------------------------------------------------------


def test_super_role_from_latest_assistant_model(project: Path) -> None:
    transcript = _transcript(project, ["deepseek-flash", "gpt-6.1-sol"])
    resolution = _role(project, transcript)
    assert resolution.role == guard.ROLE_SUPER
    assert resolution.model == "gpt-6.1-sol"
    assert "agentos-superior" in resolution.reason


def test_sub_role_from_latest_assistant_model(project: Path) -> None:
    transcript = _transcript(project, ["gpt-6.1-sol", "deepseek-flash"])
    resolution = _role(project, transcript)
    assert resolution.role == guard.ROLE_SUB
    assert "agentos-subordinate" in resolution.reason


def test_self_reported_role_and_env_are_ignored(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    transcript = _transcript(project, ["gpt-6.1-sol"])
    payload = _payload(transcript)
    payload.update(
        {
            "role": "sub",
            "agent_role": "sub",
            "model": "deepseek-flash",
            "ANTHROPIC_MODEL": "deepseek-flash",
        }
    )
    monkeypatch.setenv("ROLE", "sub")
    monkeypatch.setenv("ANTHROPIC_MODEL", "deepseek-flash")
    assert guard.resolve_role(payload, project).role == guard.ROLE_SUPER


def test_missing_transcript_is_unknown(project: Path) -> None:
    payload = {"role": "super", "tool_name": "Read", "tool_input": {}}
    resolution = guard.resolve_role(payload, project)
    assert resolution.role == guard.ROLE_UNKNOWN
    assert "transcript_path" in resolution.reason


def test_unreadable_transcript_is_unknown(project: Path) -> None:
    resolution = _role(project, project / "does-not-exist.jsonl")
    assert resolution.role == guard.ROLE_UNKNOWN
    assert "不可读" in resolution.reason


def test_pool_overlap_is_unknown(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        """
model_aliases:
  agentos-superior:
    - provider/gpt-6.1-sol
  agentos-subordinate:
    - other/gpt-6.1-sol
""",
    )
    transcript = _transcript(tmp_path, ["gpt-6.1-sol"])
    resolution = _role(tmp_path, transcript)
    assert resolution.role == guard.ROLE_UNKNOWN
    assert "重叠" in resolution.reason


def test_model_outside_pools_is_unknown(project: Path) -> None:
    transcript = _transcript(project, ["some-unlisted-model"])
    resolution = _role(project, transcript)
    assert resolution.role == guard.ROLE_UNKNOWN
    assert "不在任一配置池" in resolution.reason


def test_missing_config_is_unknown(tmp_path: Path) -> None:
    transcript = _transcript(tmp_path, ["gpt-6.1-sol"])
    resolution = _role(tmp_path, transcript)
    assert resolution.role == guard.ROLE_UNKNOWN
    assert "配置" in resolution.reason


def test_synthetic_and_incomplete_lines_are_skipped(project: Path) -> None:
    transcript = _transcript(project, ["deepseek-flash"])
    with transcript.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "model": "<synthetic>"}}) + "\n")
        handle.write('{"type": "assistant", "message": {"role": "assistant", "model": "gpt-6.1-sol"\n')
    assert _role(project, transcript).role == guard.ROLE_SUB


def test_tail_is_bounded_and_reads_from_the_end(project: Path) -> None:
    assert guard.MAX_TRANSCRIPT_TAIL_BYTES <= 1024 * 1024
    transcript = project / "big.jsonl"
    with transcript.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps({"type": "user", "message": {"content": "x" * 1000}}) + "\n")
        for index in range(1400):  # ~1.4 MiB 填充，把早期证据挤出尾部窗口
            handle.write(json.dumps({"type": "user", "index": index, "text": "y" * 900}) + "\n")
        handle.write(
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"role": "assistant", "model": "gpt-6.1-sol", "content": []},
                }
            )
            + "\n"
        )
    assert transcript.stat().st_size > guard.MAX_TRANSCRIPT_TAIL_BYTES
    assert _role(project, transcript).role == guard.ROLE_SUPER


def test_evidence_outside_tail_is_unknown(project: Path) -> None:
    transcript = project / "old-evidence.jsonl"
    with transcript.open("w", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"role": "assistant", "model": "gpt-6.1-sol", "content": []},
                }
            )
            + "\n"
        )
        for index in range(1500):
            handle.write(json.dumps({"type": "user", "index": index, "text": "z" * 900}) + "\n")
    assert transcript.stat().st_size > guard.MAX_TRANSCRIPT_TAIL_BYTES
    resolution = _role(project, transcript)
    assert resolution.role == guard.ROLE_UNKNOWN
    assert "没有真实 assistant 模型" in resolution.reason


def test_relative_transcript_path_resolves_against_project_root(project: Path) -> None:
    transcript = _transcript(project, ["deepseek-flash"], name="relative.jsonl")
    payload = _payload(transcript.name)
    assert guard.resolve_role(payload, project).role == guard.ROLE_SUB


def test_live_gateway_config_maps_real_transcript_models(tmp_path: Path) -> None:
    """真实 providers.live.yaml 的双池映射契约（只读结构，不加载机密）。"""
    config_path = REPO_ROOT / guard.CONFIG_RELATIVE_PATH
    if not config_path.is_file():
        pytest.skip("安装包不含旧源码树内置网关配置，此真实配置读数未测；临时夹具角色测试继续执行")

    superior = _transcript(tmp_path, ["gpt-6.1-sol"], name="superior.jsonl")
    subordinate = _transcript(tmp_path, ["deepseek-flash"], name="subordinate.jsonl")
    assert guard.resolve_role(_payload(superior), REPO_ROOT).role == guard.ROLE_SUPER
    assert guard.resolve_role(_payload(subordinate), REPO_ROOT).role == guard.ROLE_SUB


# ---------------------------------------------------------------------------
# 同一业务目标的角色策略
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool,path",
    [
        ("Write", "AgentOS/service/order.py"),
        ("Edit", "AgentOS/service/order.py"),
        ("MultiEdit", "AgentOS/service/order.py"),
        ("NotebookEdit", "AgentOS/analysis.ipynb"),
        ("Write", "AgentOS/tests/test_order.py"),
    ],
)
def test_business_source_write_super_denied_sub_allowed(tool: str, path: str) -> None:
    payload = {"tool_name": tool, "tool_input": {"file_path": path, "content": "x"}}
    super_decision = _decision(payload, guard.ROLE_SUPER)
    sub_decision = _decision(payload, guard.ROLE_SUB)
    assert super_decision.decision == "deny"
    assert "分派" in super_decision.reason
    assert "小改不豁免" in super_decision.reason
    assert sub_decision.decision == "allow"


def test_small_change_is_not_exempt() -> None:
    payload = {
        "tool_name": "Edit",
        "tool_input": {
            "file_path": "AgentOS/service/order.py",
            "old_string": "return 1",
            "new_string": "return 2",
        },
    }
    assert _decision(payload, guard.ROLE_SUPER).decision == "deny"


def test_document_writes_and_reads_allowed_for_super() -> None:
    doc_payloads = [
        {"tool_name": "Write", "tool_input": {"file_path": "docs/architecture.md", "content": "x"}},
        {"tool_name": "Edit", "tool_input": {"file_path": "AgentOS/README.md", "old_string": "a", "new_string": "b"}},
        {"tool_name": "Write", "tool_input": {"file_path": "acceptance/review.rst", "content": "x"}},
    ]
    for payload in doc_payloads:
        decision = _decision(payload, guard.ROLE_SUPER)
        assert decision.decision == "allow", payload

    read_payloads = [
        {"tool_name": "Read", "tool_input": {"file_path": "AgentOS/service/order.py"}},
        {"tool_name": "Grep", "tool_input": {"pattern": "def main", "path": "AgentOS"}},
        {"tool_name": "Glob", "tool_input": {"pattern": "**/*.py"}},
        {"tool_name": "LS", "tool_input": {"path": "AgentOS"}},
        {"tool_name": "NotebookRead", "tool_input": {"notebook_path": "AgentOS/a.ipynb"}},
    ]
    for payload in read_payloads:
        assert _decision(payload, guard.ROLE_SUPER).decision == "allow", payload


def test_unknown_role_denies_implementation_but_allows_reads_and_docs() -> None:
    source = {"tool_name": "Write", "tool_input": {"file_path": "AgentOS/service/order.py", "content": "x"}}
    read = {"tool_name": "Read", "tool_input": {"file_path": "AgentOS/service/order.py"}}
    doc = {"tool_name": "Write", "tool_input": {"file_path": "docs/plan.md", "content": "x"}}
    assert _decision(source, guard.ROLE_UNKNOWN).decision in {"deny", "unknown"}
    assert _decision(read, guard.ROLE_UNKNOWN).decision == "allow"
    assert _decision(doc, guard.ROLE_UNKNOWN).decision == "allow"


def test_evaluate_tool_does_not_mutate_tool_input() -> None:
    tool_input = {"file_path": "AgentOS/service/order.py", "content": "x", "edits": [{"file_path": "a.py"}]}
    payload = {"tool_name": "Write", "tool_input": tool_input}
    snapshot = json.loads(json.dumps(tool_input))
    _decision(payload, guard.ROLE_SUPER)
    assert tool_input == snapshot


# ---------------------------------------------------------------------------
# Bash：明显写形态负控与只读误拦正控
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "python -c \"from pathlib import Path; Path('AgentOS/x.py').write_text('y')\"",
        "venv/bin/python -c \"open('AgentOS/x.py', 'w').write('y')\"",
        "python - <<'PY'\nfrom pathlib import Path\nPath('AgentOS/x.py').write_bytes(b'x')\nPY",
        "sed -i 's/a/b/' AgentOS/x.py",
        "echo hi > AgentOS/x.py",
        "echo hi >> AgentOS/x.py",
        "echo hi | tee out.txt",
        "cp a.py b.py",
        "mv a.py AgentOS/x.py",
        "rm -rf AgentOS/build",
        "bash -c 'rm -rf AgentOS/build'",
        "rg needle AgentOS/x.py >> out.txt",
        "perl -pi -e 's/a/b/' AgentOS/x.py",
        "node -e \"require('fs').writeFileSync('AgentOS/x.py','x')\"",
        "find AgentOS -name '*.pyc' -delete",
        "sudo -u root rm -rf AgentOS/build",
        "nice -n 10 rm -rf AgentOS/build",
        "timeout 30 rm -rf AgentOS/build",
        "env FOO=1 python -c \"open('AgentOS/x.py', 'a').write('y')\"",
        "busybox rm -rf AgentOS/build",
        "echo x > docs/a.md && echo y > src/x.py",
        "echo x > docs/a.md; cp a.py b.py",
        "wget https://example.invalid/x.py",
        "git clone https://example.invalid/repo.git",
    ],
)
def test_bash_obvious_writes_denied_for_super(command: str) -> None:
    decision = _decision({"tool_name": "Bash", "tool_input": {"command": command}}, guard.ROLE_SUPER)
    assert decision.decision == "deny", (command, decision)
    assert "分派" in decision.reason


@pytest.mark.parametrize(
    "command",
    [
        "rg 'write_text' AgentOS/service/order.py",
        "grep -n 'write_bytes' AgentOS/service/order.py",
        "rg 'os.remove(' AgentOS/",
        "cat AgentOS/service/order.py | head -20",
        "python -m pytest -q AgentOS/tests/test_order.py",
        "venv/bin/python -m pytest -q AgentOS/tests/test_order.py",
        "pytest -q AgentOS/tests/test_order.py",
        "pytest -q > /dev/null 2>&1",
        "git diff -- AgentOS/service/order.py",
        "git status",
        "awk '{print $1}' AgentOS/x.txt",
        "echo 'a > b'",
        "python -c \"print('write_text')\"",
        "ls AgentOS && rg foo AgentOS/x.py | head",
        "nice -n 10 rg foo AgentOS/x.py",
        "timeout 10 pytest -q AgentOS/tests/test_order.py",
        "sudo -u root cat AgentOS/x.py",
        "wget --spider https://example.invalid/x.py",
    ],
)
def test_bash_read_only_is_not_blocked(command: str) -> None:
    assert _decision({"tool_name": "Bash", "tool_input": {"command": command}}, guard.ROLE_SUPER).decision == "allow"


def test_bash_write_allows_sub_and_document_redirect_for_super() -> None:
    write = {"tool_name": "Bash", "tool_input": {"command": "cp a.py b.py"}}
    assert _decision(write, guard.ROLE_SUB).decision == "allow"
    doc_redirect = {"tool_name": "Bash", "tool_input": {"command": "echo hi > docs/design.md"}}
    assert _decision(doc_redirect, guard.ROLE_SUPER).decision == "allow"


def test_bash_missing_command_is_not_treated_as_read_for_super() -> None:
    decision = _decision({"tool_name": "Bash", "tool_input": {}}, guard.ROLE_SUPER)
    assert decision.decision in {"deny", "unknown"}


# ---------------------------------------------------------------------------
# MCP / 扩展写工具
# ---------------------------------------------------------------------------


def test_mcp_write_tools_denied_for_super() -> None:
    payloads = [
        {
            "tool_name": "mcp__filesystem__write_file",
            "tool_input": {"path": "AgentOS/service/order.py", "content": "x"},
        },
        {
            "tool_name": "mcp__filesystem__create_new_file",
            "tool_input": {"path": "AgentOS/service/new.py", "content": "x"},
        },
        {
            "tool_name": "apply_patch",
            "tool_input": {
                "input": "*** Begin Patch\n*** Update File: AgentOS/service/order.py\n@@\n-return 1\n+return 2\n*** End Patch"
            },
        },
        {
            "tool_name": "mcp__filesystem__move_file",
            "tool_input": {"source": "a.py", "destination": "b.py"},
        },
    ]
    for payload in payloads:
        decision = _decision(payload, guard.ROLE_SUPER)
        assert decision.decision == "deny", payload


def test_known_write_tool_with_missing_path_is_not_treated_as_read() -> None:
    for tool in ("apply_patch", "mcp__filesystem__write_file", "create_new_file"):
        decision = _decision({"tool_name": tool, "tool_input": {}}, guard.ROLE_SUPER)
        assert decision.decision in {"deny", "unknown"}, tool
    assert _decision({"tool_name": "apply_patch", "tool_input": {}}, guard.ROLE_SUB).decision == "allow"


def test_mcp_read_tools_allowed_for_super() -> None:
    payloads = [
        {"tool_name": "mcp__filesystem__read_file", "tool_input": {"path": "AgentOS/service/order.py"}},
        {"tool_name": "mcp__filesystem__list_directory", "tool_input": {"path": "AgentOS"}},
        {"tool_name": "mcp__filesystem__search_files", "tool_input": {"path": "AgentOS", "pattern": "*.py"}},
    ]
    for payload in payloads:
        assert _decision(payload, guard.ROLE_SUPER).decision == "allow", payload


def test_mcp_document_write_allowed_for_super() -> None:
    payload = {
        "tool_name": "mcp__filesystem__write_file",
        "tool_input": {"path": "docs/architecture.md", "content": "x"},
    }
    assert _decision(payload, guard.ROLE_SUPER).decision == "allow"


def test_unclassified_tool_is_conservative_for_super_and_open_for_sub() -> None:
    payload = {"tool_name": "mcp__custom__frobnicate", "tool_input": {"anything": 1}}
    super_decision = _decision(payload, guard.ROLE_SUPER)
    assert super_decision.decision == "unknown"
    assert _decision(payload, guard.ROLE_SUB).decision == "allow"


# ---------------------------------------------------------------------------
# stdin CLI 契约
# ---------------------------------------------------------------------------


def _run_cli(payload: object, project: Path) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["CLAUDE_PROJECT_DIR"] = str(project)
    env["ROLE"] = "sub"  # 必须被忽略
    env["ANTHROPIC_MODEL"] = "deepseek-flash"  # 必须被忽略
    return subprocess.run(
        [sys.executable, str(MODULE_PATH)],
        input=json.dumps(payload, ensure_ascii=False) if not isinstance(payload, str) else payload,
        text=True,
        capture_output=True,
        env=env,
        timeout=60,
        check=False,
    )


def test_cli_allow_exits_zero_without_elevating_permission(project: Path) -> None:
    transcript = _transcript(project, ["gpt-6.1-sol"])
    result = _run_cli(_payload(transcript, "Read", {"file_path": "AgentOS/x.py"}), project)
    assert result.returncode == 0
    assert result.stdout.strip() == ""
    assert "permissionDecision" not in result.stdout


def test_cli_deny_emits_canonical_pre_tool_use_json(project: Path) -> None:
    transcript = _transcript(project, ["gpt-6.1-sol"])
    payload = _payload(transcript, "Write", {"file_path": "AgentOS/x.py", "content": "x"})
    result = _run_cli(payload, project)
    assert result.returncode == 0
    parsed = json.loads(result.stdout)
    hook = parsed["hookSpecificOutput"]
    assert hook["hookEventName"] == "PreToolUse"
    assert hook["permissionDecision"] == "deny"
    assert hook["permissionDecisionReason"]
    assert "分派" in hook["permissionDecisionReason"]


def test_cli_unknown_role_denies_implementation(project: Path) -> None:
    payload = {"tool_name": "Write", "tool_input": {"file_path": "AgentOS/x.py", "content": "x"}}
    result = _run_cli(payload, project)
    parsed = json.loads(result.stdout)
    assert parsed["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "transcript" in parsed["hookSpecificOutput"]["permissionDecisionReason"]


def test_cli_malformed_payload_fails_closed(project: Path) -> None:
    result = _run_cli("{not-json", project)
    parsed = json.loads(result.stdout)
    assert parsed["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_cli_sub_write_allowed_exits_zero_silently(project: Path) -> None:
    transcript = _transcript(project, ["deepseek-flash"])
    payload = _payload(transcript, "Write", {"file_path": "AgentOS/x.py", "content": "x"})
    result = _run_cli(payload, project)
    assert result.returncode == 0
    assert result.stdout.strip() == ""


# ---------------------------------------------------------------------------
# 配置损坏必须 fail-closed；Sub 派发入口与绕过边界
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "config_text",
    [
        "model_aliases: [broken\n",  # YAML 语法错误
        "- model_aliases\n- not-a-mapping\n",  # 顶层是列表
        "model_aliases: 42\n",  # model_aliases 不是映射
        "other_settings: {}\n",  # 缺少 model_aliases
    ],
)
def test_broken_or_invalid_yaml_fails_closed(tmp_path: Path, config_text: str) -> None:
    _write_config(tmp_path, config_text)
    transcript = _transcript(tmp_path, ["gpt-6.1-sol"])
    resolution = _role(tmp_path, transcript)
    assert resolution.role == guard.ROLE_UNKNOWN
    assert "配置" in resolution.reason
    assert "superior" not in resolution.reason


def test_missing_pyyaml_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_config(tmp_path, DEFAULT_CONFIG)
    transcript = _transcript(tmp_path, ["gpt-6.1-sol"])
    monkeypatch.setattr(guard, "yaml", None)
    resolution = _role(tmp_path, transcript)
    assert resolution.role == guard.ROLE_UNKNOWN
    assert "配置" in resolution.reason


@pytest.mark.parametrize(
    "command",
    [
        (
            "PYTHONPATH=. venv/bin/python -m AgentOS.coop.subordinate "
            "--task '实现功能' --owned AgentOS/x.py "
            "--verify 'pytest -q AgentOS/tests/test_x.py'"
        ),
        "python3 -m AgentOS.coop.subordinate --task '实现功能' --owned AgentOS/x.py",
    ],
)
def test_super_can_dispatch_via_subordinate_module(command: str) -> None:
    decision = _decision({"tool_name": "Bash", "tool_input": {"command": command}}, guard.ROLE_SUPER)
    assert decision.decision == "allow", decision


@pytest.mark.parametrize(
    "command",
    [
        "python -m AgentOS.coop.subordinate --task x; rm -rf AgentOS/build",
        "python -m AgentOS.coop.subordinate --task x && echo y > AgentOS/x.py",
        "python -c \"from pathlib import Path; Path('AgentOS/x.py').write_text('x')\"",
    ],
)
def test_dispatch_allowance_does_not_bypass_writes(command: str) -> None:
    decision = _decision({"tool_name": "Bash", "tool_input": {"command": command}}, guard.ROLE_SUPER)
    assert decision.decision == "deny", (command, decision)
