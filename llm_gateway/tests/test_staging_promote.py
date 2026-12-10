"""隔离验证晋升门禁：批准降级不抹掉失败证据，缺失证据仍拒绝。"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import sys
from pathlib import Path
import subprocess

import pytest


@pytest.fixture
def staging(tmp_path):
    source = Path(__file__).resolve().parents[1] / "staging" / "stage.sh"
    stage_dir = tmp_path / "staging"
    results = stage_dir / "results"
    results.mkdir(parents=True)
    script = stage_dir / "stage.sh"
    script.write_bytes(source.read_bytes())
    candidate = stage_dir / "providers.candidate.yaml"
    candidate.write_text("candidate\n", encoding="utf-8")
    live = tmp_path / "config" / "providers.live.yaml"
    live.parent.mkdir()
    live.write_text("original\n", encoding="utf-8")
    code = tmp_path / "llm_gateway" / "stub.py"
    code.parent.mkdir()
    code.write_text("# stub\n", encoding="utf-8")
    code_line = f"{hashlib.sha256(code.read_bytes()).hexdigest()}  llm_gateway/stub.py\n"
    code_sha = hashlib.sha256(code_line.encode()).hexdigest()
    candidate_sha = hashlib.sha256(candidate.read_bytes()).hexdigest()
    for kind, result in (("accept", "PASS"), ("verify", "FAIL")):
        (results / f"{kind}-20261031-000000.txt").write_text(
            f"candidate_sha256={candidate_sha}\ncode_sha256={code_sha}\nRESULT={result}\n",
            encoding="utf-8",
        )
    gw = tmp_path / "gw.sh"
    gw.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    gw.chmod(0o700)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    curl.chmod(0o700)
    return script, results, live, gw, {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}


def promote(staging, *args):
    script, _, _, _, env = staging
    return subprocess.run(
        ["bash", str(script), "promote", *args],
        env=env, capture_output=True, text=True, timeout=15,
    )


def test_failed_verify_requires_explicit_approved_degraded(staging):
    result = promote(staging)
    assert result.returncode == 3
    assert staging[2].read_text() == "original\n"
    assert not list(staging[1].glob("promotion-*.txt"))


def test_canonical_pool_cannot_promote_without_full_task_evidence(staging):
    script, results, live, _, _ = staging
    candidate = script.parent / "providers.candidate.yaml"
    candidate.write_text("execution_targets: {}\nproviders: {}\n")
    current = hashlib.sha256(candidate.read_bytes()).hexdigest()
    for kind in ("accept", "verify"):
        path = results / f"{kind}-20261031-000000.txt"
        lines = path.read_text().splitlines()
        path.write_text("\n".join(
            f"candidate_sha256={current}" if line.startswith("candidate_sha256=")
            else "RESULT=PASS" if line.startswith("RESULT=") else line for line in lines
        ) + "\n")
    result = promote(staging)
    assert result.returncode == 3
    assert "统一池缺少完整任务证据" in result.stderr
    assert live.read_text() == "original\n"


def test_approved_degraded_preserves_failed_verify(staging):
    verify = staging[1] / "verify-20261031-000000.txt"
    original = verify.read_text()
    result = promote(staging, "--approved-degraded")
    assert result.returncode == 0, result.stdout + result.stderr
    assert staging[2].read_text() == "candidate\n"
    assert verify.read_text() == original
    receipt, = staging[1].glob("promotion-*.txt")
    text = receipt.read_text()
    assert "verify_result=RESULT=FAIL" in text
    assert text.endswith("RESULT=DEPLOYED_APPROVED_DEGRADED\n")
    assert sum(line.startswith("RESULT=") for line in text.splitlines()) == 1


@pytest.mark.parametrize("defect", ["missing_verify", "stale_verify", "failed_accept"])
def test_approval_cannot_override_missing_stale_or_failed_accept(staging, defect):
    results = staging[1]
    if defect == "missing_verify":
        (results / "verify-20261031-000000.txt").unlink()
    else:
        path = results / ("verify-20261031-000000.txt" if defect == "stale_verify" else "accept-20261031-000000.txt")
        text = path.read_text()
        if defect == "stale_verify":
            text = text.replace("candidate_sha256=", "candidate_sha256=stale-")
        else:
            text = text.replace("RESULT=PASS", "RESULT=FAIL")
        path.write_text(text, encoding="utf-8")
    assert promote(staging, "--approved-degraded").returncode == 3
    assert staging[2].read_text() == "original\n"


def test_approved_degraded_rolls_back_when_restart_fails(staging):
    staging[3].write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    assert promote(staging, "--approved-degraded").returncode == 4
    assert staging[2].read_text() == "original\n"
    receipt, = staging[1].glob("promotion-*.txt")
    assert receipt.read_text().endswith("RESULT=ROLLED_BACK\n")


def external_staging(staging):
    """全为synthetic；只在tmp目录检验现有promote写入与回滚。"""
    import yaml

    script, results, live, _, _ = staging
    root = script.parent.parent
    source = Path(__file__).resolve().parents[1] / "staging" / "external_sub_release.py"
    (script.parent / source.name).write_bytes(source.read_bytes())
    python = root / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    python.chmod(0o700)
    # 包含cliproxy以证明外部分支不会调用未配备的CPA helper。
    raw = {"settings": {"synthetic": True}, "providers": {"cpa": {"cliproxy": {"group": "synthetic"}}}}
    live.write_text(yaml.safe_dump(raw))
    raw["external_sub"] = {
        "executable": str(root / "synthetic-seatmux"), "home": str(root / "synthetic-state"),
        "model": "gemini-4-hydrogen-medium", "timeout": 300,
    }
    candidate = script.parent / "providers.candidate.yaml"
    candidate.write_text(yaml.safe_dump(raw))
    cand_sha = hashlib.sha256(candidate.read_bytes()).hexdigest()
    code_sha = (results / "accept-20261031-000000.txt").read_text().split("code_sha256=", 1)[1].splitlines()[0]
    (results / "accept-20261031-000000.txt").write_text(
        f"candidate_sha256={cand_sha}\ncode_sha256={code_sha}\nRESULT=PASS\n"
    )
    evidence = results / "synthetic-external.json"
    evidence.write_text(json.dumps({
        "scope": "external-sub", "candidate_sha256": cand_sha, "code_sha256": code_sha,
        "result": {"status": "success", "agent": "antigravity", "model": "gemini-4-hydrogen-medium",
                   "requested_model": "gemini-4-hydrogen-medium", "channel": "seatmux", "native_cli": "agy",
                   "native_exit_code": 0, "seatmux_exit_code": 0, "response": "SEATMUX_EXTERNAL_SUB_OK",
                   "served_model": None},
    }))
    verify = results / "verify-20261031-000001.txt"
    verify.write_text(
        f"candidate_sha256={cand_sha}\ncode_sha256={code_sha}\nscope=external-sub\n"
        f"external_sub_contract=PASS\nexternal_sub_verify=PASS\nexternal_sub_evidence={evidence}\n"
        f"external_sub_evidence_sha256={hashlib.sha256(evidence.read_bytes()).hexdigest()}\nRESULT=PASS\n"
    )
    return candidate, evidence, verify


def test_external_sub_promotes_without_cpa_and_keeps_old_failure(staging):
    candidate, _, _ = external_staging(staging)
    old_failure = (staging[1] / "verify-20261031-000000.txt").read_bytes()
    result = promote(staging, "--external-sub")
    assert result.returncode == 0, result.stdout + result.stderr
    assert staging[2].read_bytes() == candidate.read_bytes()
    assert (staging[1] / "verify-20261031-000000.txt").read_bytes() == old_failure
    assert "CPA 逐腿" not in result.stdout


def test_default_promote_rejects_external_scope(staging):
    external_staging(staging)
    assert promote(staging).returncode == 3


@pytest.mark.parametrize("defect", ["missing_evidence", "changed_evidence", "failed_result", "stale_evidence", "http_change", "missing_scope", "failed_contract", "mixed_mode"])
def test_external_sub_scope_cannot_bypass_checks(staging, defect):
    import yaml

    candidate, evidence, verify = external_staging(staging)
    before = staging[2].read_bytes()
    if defect == "missing_evidence":
        evidence.unlink()
    elif defect == "changed_evidence":
        evidence.write_text("{}")
    elif defect in ("failed_result", "stale_evidence"):
        data = json.loads(evidence.read_text())
        if defect == "failed_result":
            data["result"]["status"] = "error"
        else:
            data["code_sha256"] = "stale"
        evidence.write_text(json.dumps(data))
        lines = verify.read_text().splitlines()
        verify.write_text("\n".join(
            "external_sub_evidence_sha256=" + hashlib.sha256(evidence.read_bytes()).hexdigest()
            if x.startswith("external_sub_evidence_sha256=") else x for x in lines
        ) + "\n")
    elif defect == "http_change":
        data = yaml.safe_load(staging[2].read_text())
        data["settings"]["synthetic"] = False
        staging[2].write_text(yaml.safe_dump(data))
        before = staging[2].read_bytes()
    elif defect == "missing_scope":
        verify.write_text(verify.read_text().replace("scope=external-sub\n", ""))
    elif defect == "failed_contract":
        verify.write_text(verify.read_text().replace("external_sub_contract=PASS", "external_sub_contract=FAIL"))
    args = ("--external-sub", "--approved-degraded") if defect == "mixed_mode" else ("--external-sub",)
    result = promote(staging, *args)
    assert result.returncode == (2 if defect == "mixed_mode" else 3), result.stdout + result.stderr
    assert staging[2].read_bytes() == before


def test_external_sub_rolls_back_when_restart_fails(staging):
    external_staging(staging)
    before = staging[2].read_bytes()
    staging[3].write_text("#!/bin/sh\nexit 1\n")
    result = promote(staging, "--external-sub")
    assert result.returncode == 4, result.stdout + result.stderr
    assert staging[2].read_bytes() == before
