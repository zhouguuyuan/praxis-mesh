#!/usr/bin/env python3
"""绑定 merge SHA 的最小部署适配器（github 只读观察 / command 受控执行），不复制发布状态机。"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import time
from typing import Any, Callable
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SHELL_NAMES = frozenset({"sh", "bash", "zsh", "fish", "dash", "ksh", "csh", "tcsh"})
MAX_OUTPUT_BYTES = 5 * 1024 * 1024
BASE_ENV_KEYS = ("PATH", "HOME", "LANG")
DEPLOY_STATUSES = frozenset({"none", "not_configured", "blocked", "waiting", "failed", "unknown", "healthy"})


def _load_baton_statefile():
    spec = importlib.util.spec_from_file_location("local_baton_loader", ROOT / "integration" / "run_baton.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 integration/run_baton.py")
    loader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loader)
    loader.load_baton()
    from baton import statefile
    return statefile


statefile = _load_baton_statefile()


def _result(status: str, repo: str, merged_sha: str, reason: str, **extra: Any) -> dict[str, Any]:
    if status not in DEPLOY_STATUSES:
        raise ValueError(f"非法部署状态: {status}")
    payload: dict[str, Any] = {
        "status": status,
        "repo": repo,
        "merged_sha": merged_sha,
        "reason": reason,
    }
    payload.update(extra)
    return payload


def _is_valid_argv(value: Any) -> bool:
    if not isinstance(value, list) or not value:
        return False
    if any(not isinstance(item, str) or not item for item in value):
        return False
    if Path(value[0]).name in SHELL_NAMES:
        return False
    return True


def _substitute_sha(argv: list[str], merged_sha: str) -> list[str]:
    return [arg.replace("{sha}", merged_sha) for arg in argv]


def _build_command_env(env_keys: list[str]) -> dict[str, str]:
    env: dict[str, str] = {}
    for key in BASE_ENV_KEYS:
        if key in os.environ:
            env[key] = os.environ[key]
    for key in env_keys:
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _default_runner(
    argv: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float = 60.0,
    max_output_bytes: int = MAX_OUTPUT_BYTES,
) -> dict[str, Any]:
    proc = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
    )
    assert proc.stdout is not None and proc.stderr is not None
    sel = selectors.DefaultSelector()
    streams = {
        proc.stdout: {"chunks": [], "size": 0, "truncated": False},
        proc.stderr: {"chunks": [], "size": 0, "truncated": False},
    }
    for stream in streams:
        sel.register(stream, selectors.EVENT_READ)

    deadline = time.monotonic() + float(timeout)
    timed_out = False
    try:
        while sel.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            events = sel.select(timeout=remaining)
            if not events:
                timed_out = True
                break
            for key, _ in events:
                stream = key.fileobj
                chunk = os.read(stream.fileno(), 65536)
                if not chunk:
                    sel.unregister(stream)
                    continue
                state = streams[stream]
                if state["size"] < max_output_bytes:
                    keep = max_output_bytes - state["size"]
                    if len(chunk) > keep:
                        state["chunks"].append(chunk[:keep])
                        state["size"] += keep
                        state["truncated"] = True
                    else:
                        state["chunks"].append(chunk)
                        state["size"] += len(chunk)
                else:
                    state["truncated"] = True

        if not timed_out:
            remaining = deadline - time.monotonic()
            try:
                proc.wait(timeout=max(0.0, remaining))
            except subprocess.TimeoutExpired:
                timed_out = True

        if timed_out:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
    finally:
        sel.close()
        proc.stdout.close()
        proc.stderr.close()

    stdout_bytes = b"".join(streams[proc.stdout]["chunks"])
    stderr_bytes = b"".join(streams[proc.stderr]["chunks"])
    truncated = streams[proc.stdout]["truncated"] or streams[proc.stderr]["truncated"]
    if timed_out:
        return {
            "returncode": None,
            "stdout": stdout_bytes,
            "stderr": stderr_bytes,
            "timed_out": True,
            "truncated": truncated,
        }
    return {
        "returncode": proc.returncode,
        "stdout": stdout_bytes,
        "stderr": stderr_bytes,
        "timed_out": False,
        "truncated": truncated,
    }


def _decode_bytes(raw: bytes | str) -> str:
    if isinstance(raw, str):
        return raw
    return raw.decode("utf-8", errors="replace")


def _gh_api_json(repo: str, endpoint: str, runner: Callable[..., dict[str, Any]], timeout: float) -> tuple[Any, str | None]:
    argv = ["gh", "api", endpoint]
    try:
        # gh 观察请求沿用宿主代理；不扩大命令式部署的环境白名单。
        env = _build_command_env([
            "GH_TOKEN", "GITHUB_TOKEN",
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
            "http_proxy", "https_proxy", "all_proxy", "no_proxy",
        ])
        res = runner(argv, env=env, timeout=timeout, max_output_bytes=MAX_OUTPUT_BYTES)
    except OSError as exc:
        return None, f"gh_exec_error:{type(exc).__name__}"
    if res.get("timed_out"):
        return None, "gh_timeout"
    if res.get("truncated"):
        return None, "gh_output_truncated"
    if res.get("returncode") != 0:
        return None, f"gh_exit_{res.get('returncode')}"
    try:
        return json.loads(_decode_bytes(res.get("stdout", b""))), None
    except json.JSONDecodeError:
        return None, "gh_invalid_json"


def _reconcile_github(
    repo: str,
    merged_sha: str,
    deploy: dict[str, Any],
    runner: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    if not REPO_RE.fullmatch(repo):
        return _result("not_configured", repo, merged_sha, "missing_github_repo")
    workflow = deploy.get("workflow")
    environment = deploy.get("environment")
    if not isinstance(workflow, str) or not workflow.strip() or not isinstance(environment, str) or not environment.strip():
        return _result("not_configured", repo, merged_sha, "missing_workflow_or_environment")
    workflow = workflow.strip()
    environment = environment.strip()
    timeout = deploy.get("timeout_seconds", 20)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 120:
        return _result("blocked", repo, merged_sha, "invalid_timeout")

    dep_endpoint = f"repos/{repo}/deployments?sha={quote(merged_sha, safe='')}&environment={quote(environment, safe='')}&per_page=20"
    deployments, dep_err = _gh_api_json(repo, dep_endpoint, runner, float(timeout))
    if dep_err is not None or not isinstance(deployments, list):
        return _result("unknown", repo, merged_sha, dep_err or "invalid_deployments_payload", environment=environment, workflow=workflow)

    matching_deps = [
        d for d in deployments
        if isinstance(d, dict)
        and str(d.get("sha", "")).lower() == merged_sha
        and d.get("environment") == environment
        and d.get("id") is not None
    ]
    matching_deps.sort(key=lambda d: (str(d.get("created_at", "")), int(d.get("id", 0))), reverse=True)

    deployment_success = None
    deployment_log_url = ""
    if matching_deps:
        dep_id = matching_deps[0]["id"]
        statuses, st_err = _gh_api_json(repo, f"repos/{repo}/deployments/{dep_id}/statuses?per_page=20", runner, float(timeout))
        if st_err is not None or not isinstance(statuses, list):
            return _result("unknown", repo, merged_sha, st_err or "invalid_deployment_statuses_payload", environment=environment, workflow=workflow, deployment_id=dep_id)
        if not statuses:
            return _result("waiting", repo, merged_sha, "deployment_status_missing", environment=environment, workflow=workflow, deployment_id=dep_id)
        latest_state = str(statuses[0].get("state", "")).lower()
        if latest_state == "success":
            deployment_success = dep_id
            deployment_log_url = statuses[0].get("log_url") or ""
        elif latest_state in ("pending", "queued", "in_progress", "waiting"):
            return _result("waiting", repo, merged_sha, f"deployment_{latest_state}", environment=environment, workflow=workflow, deployment_id=dep_id)
        elif latest_state in ("failure", "error", "inactive"):
            return _result("failed", repo, merged_sha, f"deployment_{latest_state}", environment=environment, workflow=workflow, deployment_id=dep_id)
        else:
            return _result("unknown", repo, merged_sha, f"deployment_state_{latest_state or 'empty'}", environment=environment, workflow=workflow, deployment_id=dep_id)

    run_endpoint = f"repos/{repo}/actions/workflows/{quote(workflow, safe='')}/runs?head_sha={quote(merged_sha, safe='')}&per_page=20"
    runs_payload, run_err = _gh_api_json(repo, run_endpoint, runner, float(timeout))
    if run_err is not None or not isinstance(runs_payload, dict):
        return _result("unknown", repo, merged_sha, run_err or "invalid_runs_payload", environment=environment, workflow=workflow)

    runs = [
        r for r in runs_payload.get("workflow_runs", [])
        if isinstance(r, dict) and str(r.get("head_sha", "")).lower() == merged_sha
    ]
    runs.sort(key=lambda r: (str(r.get("created_at", "")), int(r.get("id", 0))), reverse=True)
    if not runs:
        stale_reason = "stale_deployment" if deployments else "workflow_run_missing"
        status = "failed" if deployments else "waiting"
        return _result(status, repo, merged_sha, stale_reason, environment=environment, workflow=workflow)

    latest_run = runs[0]
    run_status = str(latest_run.get("status", "")).lower()
    conclusion = str(latest_run.get("conclusion") or "").lower()
    if run_status in ("queued", "in_progress", "waiting", "requested", "pending"):
        return _result("waiting", repo, merged_sha, "workflow_in_progress", environment=environment, workflow=workflow, run_id=latest_run.get("id"))
    if conclusion == "success" and run_status == "completed":
        # 同 SHA 的另一个 workflow 也可能部署；必须有状态日志指向指定 run 的关联证据。
        if deployment_success is not None:
            run_url = f"https://github.com/{repo}/actions/runs/{latest_run.get('id')}"
            linked = deployment_log_url == run_url or deployment_log_url.startswith(run_url + "/")
            if not linked:
                return _result("unknown", repo, merged_sha, "deployment_workflow_link_unverified", environment=environment,
                               workflow=workflow, deployment_id=deployment_success, run_id=latest_run.get("id"))
            return _result("healthy", repo, merged_sha, "workflow_and_deployment_success", environment=environment,
                           workflow=workflow, deployment_id=deployment_success, run_id=latest_run.get("id"))
        return _result("failed", repo, merged_sha, "deployment_missing_after_workflow_success", environment=environment, workflow=workflow, run_id=latest_run.get("id"))
    if conclusion in ("failure", "timed_out", "cancelled", "action_required", "startup_failure"):
        return _result("failed", repo, merged_sha, f"workflow_{conclusion}", environment=environment, workflow=workflow, run_id=latest_run.get("id"))
    return _result("unknown", repo, merged_sha, f"workflow_status_{run_status or 'empty'}", environment=environment, workflow=workflow, run_id=latest_run.get("id"))


def _receipt_path(state_dir: Path, merged_sha: str) -> Path:
    return Path(state_dir) / f"deploy-{merged_sha}.json"


def _read_receipt(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.exists():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, "corrupt_receipt"
    if not isinstance(data, dict):
        return None, "corrupt_receipt"
    return data, None


def _write_receipt(path: Path, payload: dict[str, Any]) -> None:
    statefile.replace(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n", mode=0o600, dir_mode=0o700)


def _check_health(
    health_argv: list[str],
    merged_sha: str,
    env: dict[str, str],
    timeout: float,
    runner: Callable[..., dict[str, Any]],
) -> tuple[str, str]:
    try:
        res = runner(health_argv, env=env, timeout=timeout, max_output_bytes=MAX_OUTPUT_BYTES)
    except OSError as exc:
        return "unknown", f"health_exec_error:{type(exc).__name__}"
    if res.get("timed_out"):
        return "unknown", "health_timeout"
    if res.get("truncated"):
        return "failed", "health_output_truncated"
    if res.get("returncode") != 0:
        return "failed", f"health_exit_{res.get('returncode')}"
    try:
        data = json.loads(_decode_bytes(res.get("stdout", b"")))
    except json.JSONDecodeError:
        return "failed", "health_invalid_json"
    if not isinstance(data, dict):
        return "failed", "health_invalid_json"
    if data.get("healthy") is not True:
        return "failed", "health_not_healthy"
    if str(data.get("sha", "")).lower() != merged_sha:
        return "failed", "health_sha_mismatch"
    return "healthy", "health_ok"


def _reconcile_command(
    repo: str,
    merged_sha: str,
    deploy: dict[str, Any],
    state_dir: Path,
    runner: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    if deploy.get("approved") is not True:
        return _result("blocked", repo, merged_sha, "deploy_not_approved")
    target = deploy.get("target")
    raw_argv = deploy.get("argv")
    raw_health_argv = deploy.get("health_argv")
    if not isinstance(target, str) or not target.strip():
        return _result("not_configured", repo, merged_sha, "missing_target")
    if not isinstance(raw_argv, list) or not raw_argv or not isinstance(raw_health_argv, list) or not raw_health_argv:
        return _result("not_configured", repo, merged_sha, "missing_argv_or_health_argv")
    if not _is_valid_argv(raw_argv) or not _is_valid_argv(raw_health_argv):
        return _result("blocked", repo, merged_sha, "invalid_or_shell_argv")

    env_keys = deploy.get("env_keys", [])
    if not isinstance(env_keys, list) or any(not isinstance(k, str) or not k for k in env_keys):
        return _result("blocked", repo, merged_sha, "invalid_env_keys")

    timeout = deploy.get("timeout_seconds", 60)
    health_timeout = deploy.get("health_timeout_seconds", 15)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 300:
        return _result("blocked", repo, merged_sha, "invalid_timeout")
    if isinstance(health_timeout, bool) or not isinstance(health_timeout, (int, float)) or not 0 < health_timeout <= 60:
        return _result("blocked", repo, merged_sha, "invalid_health_timeout")

    target = target.strip()
    deploy_argv = _substitute_sha(raw_argv, merged_sha)
    health_argv = _substitute_sha(raw_health_argv, merged_sha)
    env = _build_command_env(env_keys)
    receipt_file = _receipt_path(state_dir, merged_sha)

    existing, receipt_err = _read_receipt(receipt_file)
    if receipt_err is not None:
        return _result("blocked", repo, merged_sha, receipt_err, target=target, attempted_deploy=False)

    if existing is not None:
        if (
            existing.get("repo") != repo
            or str(existing.get("merged_sha", "")).lower() != merged_sha
            or existing.get("target") != target
        ):
            return _result("blocked", repo, merged_sha, "receipt_mismatch", target=target, attempted_deploy=False)
        prev_status = existing.get("status")
        if prev_status == "healthy":
            return _result("healthy", repo, merged_sha, "already_deployed", target=target, attempted_deploy=False)
        if prev_status == "failed":
            return _result("failed", repo, merged_sha, "previous_deploy_failed_no_retry", target=target, attempted_deploy=False)
        # intent / unknown：不重放部署副作用，先通过 health 判断同 SHA 是否已真实部署
        h_status, h_reason = _check_health(health_argv, merged_sha, env, float(health_timeout), runner)
        if h_status == "healthy":
            _write_receipt(receipt_file, {
                "repo": repo,
                "merged_sha": merged_sha,
                "target": target,
                "status": "healthy",
                "reason": "recovered_via_health",
                "updated_at": time.time(),
            })
            return _result("healthy", repo, merged_sha, "recovered_via_health", target=target, attempted_deploy=False)
        _write_receipt(receipt_file, {
            "repo": repo,
            "merged_sha": merged_sha,
            "target": target,
            "status": "unknown",
            "reason": h_reason,
            "updated_at": time.time(),
        })
        return _result("unknown", repo, merged_sha, f"intent_exists_{h_reason}", target=target, attempted_deploy=False)

    # 先持久化 intent，再执行有副作用的部署命令
    _write_receipt(receipt_file, {
        "repo": repo,
        "merged_sha": merged_sha,
        "target": target,
        "status": "intent",
        "created_at": time.time(),
        "updated_at": time.time(),
    })

    try:
        res = runner(deploy_argv, env=env, timeout=float(timeout), max_output_bytes=MAX_OUTPUT_BYTES)
    except OSError as exc:
        _write_receipt(receipt_file, {
            "repo": repo,
            "merged_sha": merged_sha,
            "target": target,
            "status": "unknown",
            "reason": f"deploy_exec_error:{type(exc).__name__}",
            "updated_at": time.time(),
        })
        return _result("unknown", repo, merged_sha, f"deploy_exec_error:{type(exc).__name__}", target=target, attempted_deploy=True)

    if res.get("timed_out"):
        _write_receipt(receipt_file, {
            "repo": repo,
            "merged_sha": merged_sha,
            "target": target,
            "status": "unknown",
            "reason": "deploy_timeout",
            "updated_at": time.time(),
        })
        return _result("unknown", repo, merged_sha, "deploy_timeout", target=target, attempted_deploy=True)

    if res.get("truncated"):
        _write_receipt(receipt_file, {
            "repo": repo,
            "merged_sha": merged_sha,
            "target": target,
            "status": "failed",
            "reason": "deploy_output_truncated",
            "updated_at": time.time(),
        })
        return _result("failed", repo, merged_sha, "deploy_output_truncated", target=target, attempted_deploy=True)

    rc = res.get("returncode")
    if rc != 0:
        _write_receipt(receipt_file, {
            "repo": repo,
            "merged_sha": merged_sha,
            "target": target,
            "status": "failed",
            "reason": f"deploy_exit_{rc}",
            "returncode": rc,
            "updated_at": time.time(),
        })
        return _result("failed", repo, merged_sha, f"deploy_exit_{rc}", target=target, returncode=rc, attempted_deploy=True)

    h_status, h_reason = _check_health(health_argv, merged_sha, env, float(health_timeout), runner)
    final_status = h_status
    _write_receipt(receipt_file, {
        "repo": repo,
        "merged_sha": merged_sha,
        "target": target,
        "status": final_status,
        "reason": h_reason,
        "updated_at": time.time(),
    })
    return _result(final_status, repo, merged_sha, h_reason, target=target, attempted_deploy=True)


def reconcile(
    repo: str,
    merged_sha: str,
    policy: dict[str, Any],
    state_dir: Path,
    *,
    runner: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """根据 policy 与绑定 merge SHA 的部署状态，返回真实部署结果。"""
    if not isinstance(merged_sha, str) or not SHA_RE.fullmatch(merged_sha):
        return _result("blocked", str(repo), str(merged_sha), "invalid_merged_sha")
    normalized_sha = merged_sha.lower()

    if policy is None or policy == {}:
        return _result("not_configured", repo, normalized_sha, "missing_deploy_policy")
    if not isinstance(policy, dict):
        return _result("blocked", repo, normalized_sha, "invalid_deploy_policy")
    if policy.get("manual_gate") is True:
        return _result("blocked", repo, normalized_sha, "manual_gate_required")

    deploy_type = policy.get("type")
    if deploy_type == "none":
        return _result("none", repo, normalized_sha, "deploy_none")
    if not deploy_type:
        return _result("not_configured", repo, normalized_sha, "missing_deploy_type")

    exec_fn = runner or _default_runner
    if deploy_type == "github":
        return _reconcile_github(repo, normalized_sha, policy, exec_fn)
    if deploy_type == "command":
        return _reconcile_command(repo, normalized_sha, policy, Path(state_dir), exec_fn)
    return _result("blocked", repo, normalized_sha, f"unsupported_deploy_type:{deploy_type}")
