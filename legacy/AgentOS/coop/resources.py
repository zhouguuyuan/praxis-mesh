"""AgentOS 通用资源准入 CLI 消费者。

资源预算和租约判据唯一维护在 :mod:`resource_budget`；本模块只负责将稳定
Admission API 接到跨项目 CLI，并运行一个有界的 argv 命令。资源池默认位于
用户级状态目录，不随项目仓库分叉。
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from . import resource_budget


DEFAULT_RAM_FLOOR_MB = 2048
DEFAULT_SWAP_LIMIT_PCT = 90.0
DEFAULT_MEMORY_MB = 1024
DEFAULT_TIMEOUT_SECONDS = 120.0
DEFAULT_WAIT_SECONDS = 0.0
REBALANCE_INTERVAL_SECONDS = 0.5


def resource_state_dir() -> Path:
    """Return the core-owned shared pool path without creating it."""
    override = os.environ.get("AGENTOS_RESOURCE_STATE_DIR")
    if override:
        return Path(override).expanduser().resolve()
    # The core is the single source of truth for cross-project pool placement:
    # XDG_RUNTIME_DIR/agentos/resource_budget, then its user-host fallback.
    return Path(resource_budget.default_state_dir()).expanduser().resolve()


def _cpu_totals() -> tuple[int, int] | None:
    try:
        first = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()
        if not first or first[0] != "cpu":
            return None
        counters = [int(value) for value in first[1:]]
        if len(counters) < 5:
            return None
        return sum(counters), sum(counters) - counters[3] - counters[4]
    except (OSError, ValueError, IndexError):
        return None


def _cpu_busy_units() -> float | None:
    """Measure busy logical-core units from a bounded /proc/stat delta."""
    before = _cpu_totals()
    if before is None:
        return None
    time.sleep(0.05)
    after = _cpu_totals()
    if after is None:
        return None
    total_delta = after[0] - before[0]
    busy_delta = after[1] - before[1]
    if total_delta <= 0:
        return None
    return max(0.0, min(1.0, busy_delta / total_delta)) * (os.cpu_count() or 1)


def host_resources() -> dict[str, Any]:
    """Read current host facts for Admission; do not derive allocation here."""
    values: dict[str, int] = {}
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                key, sep, rest = line.partition(":")
                if not sep:
                    continue
                with contextlib.suppress(ValueError, IndexError):
                    values[key] = int(rest.strip().split()[0])
    except OSError:
        pass
    total = values.get("SwapTotal", 0)
    free = values.get("SwapFree", 0)
    swap_used_pct = ((total - free) * 100.0 / total) if total else 0.0
    with contextlib.suppress(AttributeError, OSError):
        load_1m = os.getloadavg()[0]
    if "load_1m" not in locals():
        load_1m = 0.0
    return {
        "mem_available_mb": values.get("MemAvailable", 0) // 1024,
        "swap_used_pct": swap_used_pct,
        "nproc": os.cpu_count() or 1,
        "load_1m": load_1m,
        "cpu_busy_units": _cpu_busy_units(),
        "cpu_busy_scope": "host",
        "memory_pressure_full_avg10": resource_budget._read_psi_full_avg10("memory"),
        "io_pressure_full_avg10": resource_budget._read_psi_full_avg10("io"),
    }


def _cpu_identity() -> dict[str, Any]:
    """Expose measured CPU identity/topology without synthesizing a score."""
    model = "unknown"
    physical_pairs: set[tuple[str, str]] = set()
    try:
        current: dict[str, str] = {}
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition(":")
            if sep:
                current[key.strip()] = value.strip()
            if not line.strip() and current:
                model = model if model != "unknown" else current.get("model name", model)
                if "physical id" in current and "core id" in current:
                    physical_pairs.add((current["physical id"], current["core id"]))
                current = {}
        if current:
            model = model if model != "unknown" else current.get("model name", model)
            if "physical id" in current and "core id" in current:
                physical_pairs.add((current["physical id"], current["core id"]))
    except OSError:
        pass
    try:
        affinity = sorted(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        affinity = list(range(os.cpu_count() or 1))
    return {
        "model": model,
        "topology": {
            "logical_cpus": os.cpu_count() or 1,
            "affinity_cpus": affinity,
            "physical_cores": len(physical_pairs) or None,
        },
    }


def _memory_units(memory_mb: int) -> int:
    quantum = int(getattr(resource_budget, "MEMORY_QUANTUM_MB", 256))
    if memory_mb <= 0:
        raise ValueError("--memory-mb 必须为正")
    return max(quantum, int(math.ceil(memory_mb / quantum)) * quantum)


def _snapshot(state_dir: Path, reader: Callable[[], Any]) -> dict[str, Any]:
    """Read the core-owned snapshot without creating or inspecting pool state here."""
    return resource_budget.snapshot(state_dir=state_dir, resource_reader=reader)


def status(*, as_json: bool = True) -> dict[str, Any]:
    """Return a read-only current pool snapshot; never creates state directories."""
    state_dir = resource_state_dir()
    payload = _snapshot(state_dir, host_resources)
    payload.setdefault("state_dir", str(state_dir))
    host = payload.get("host")
    if not isinstance(host, dict):
        host = host_resources()
    payload["host"] = host
    payload.setdefault("active_count", len(payload.get("active_leases") or ()))
    payload.setdefault("memory_quantum_mb", int(getattr(resource_budget, "MEMORY_QUANTUM_MB", 256)))
    payload.setdefault("cpu_unit", "logicalcore")
    payload.setdefault("default_memory_mb", DEFAULT_MEMORY_MB)
    payload.setdefault("ram_floor_mb", DEFAULT_RAM_FLOOR_MB)
    payload.setdefault("swap_limit_pct", DEFAULT_SWAP_LIMIT_PCT)
    identity = _cpu_identity()
    host = payload.get("host") if isinstance(payload.get("host"), dict) else {}
    identity["effective_quota"] = host.get("effective_cpu")
    payload.setdefault("cpu", identity)
    gpu = resource_budget.gpu_snapshot(payload.get("active_leases") or [])
    payload["gpu"] = gpu
    active = payload.get("active_leases") or []
    payload["io"] = {
        **payload.get("capacity", {}).get("io", {}),
        "active_stages": [item for item in active if item.get("io_class") in {"read", "write"}],
        "scope": "managed-only",
        "bandwidth_isolation": "UNCONTROLLED",
    }
    payload.setdefault("capabilities", {
        "gpu": {"status": "SUPPORTED", "admission": "stage-only",
                "probe_status": gpu["status"]},
        "vram": {"status": "SUPPORTED", "isolation": "software-reservation"},
        "disk_io": {"status": "SUPPORTED", "admission": "stage-only",
                    "scope": "managed-only", "bandwidth_isolation": "UNCONTROLLED"},
    })
    return payload


def _jsonable(value: Any) -> Any:
    """Keep core metrics/adjustment records serializable without changing semantics."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return repr(value)


def _rebalance(lease: Any) -> tuple[bool, Any]:
    if getattr(lease, "borrowed", False):
        return False, {"status": "UNSUPPORTED", "reason": "borrowed_lease_owner_managed"}
    method = getattr(lease, "rebalance", None)
    if not callable(method):
        raise RuntimeError("Admission.rebalance() 是资源闭环必需接口，但核心未提供")
    try:
        value = _jsonable(method())
        if isinstance(value, dict) and value.get("error"):
            raise RuntimeError(str(value["error"]))
        return True, value
    except Exception as exc:  # noqa: BLE001 - caller terminates the owned process group
        raise RuntimeError(f"Admission.rebalance() 失败: {exc}") from exc


def _metrics(lease: Any) -> tuple[bool, Any]:
    method = getattr(lease, "metrics", None)
    if not callable(method):
        raise RuntimeError("Admission.metrics() 是资源闭环必需接口，但核心未提供")
    try:
        value = _jsonable(method())
        if isinstance(value, dict) and value.get("error"):
            raise RuntimeError(str(value["error"]))
        return True, value
    except Exception as exc:  # noqa: BLE001 - caller terminates the owned process group
        raise RuntimeError(f"Admission.metrics() 失败: {exc}") from exc


def _record_actual_adjustments(
    value: Any, seen: set[str], output: list[dict[str, Any]]
) -> None:
    if not isinstance(value, dict):
        return
    rows = value.get("adjustments")
    if not isinstance(rows, list):
        return
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = json.dumps(row, ensure_ascii=False, sort_keys=True, default=repr)
        if key not in seen:
            seen.add(key)
            output.append(row)
    del output[:-32]


def _group_is_running(pgid: int) -> bool:
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            if os.getpgid(int(pid)) == pgid:
                fields = Path("/proc", pid, "stat").read_bytes().rsplit(b")", 1)[1].split()
                if int(fields[2]) == pgid and fields[0] not in {b"Z", b"X"}:
                    return True
        except (FileNotFoundError, ProcessLookupError):
            continue
    return False


def _finish_group(proc: subprocess.Popen[Any]) -> bool:
    """Reap an exclusively owned leader after its last live group member exits."""
    if proc.returncode is not None:
        return False
    running = _group_is_running(proc.pid)
    remaining = running
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not remaining:
            break
        os.killpg(proc.pid, sig)
        deadline = time.monotonic() + 1.0
        while remaining and time.monotonic() < deadline:
            time.sleep(0.02)
            remaining = _group_is_running(proc.pid)
    if remaining:
        raise resource_budget.AdmissionError("未能确认命令进程组已结束")
    proc.wait()
    return running


def run(
    argv: list[str],
    *,
    cpu_units: int = 1,
    memory_mb: int = DEFAULT_MEMORY_MB,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    wait: float = DEFAULT_WAIT_SECONDS,
    output_dir: str = "",
    ram_floor: int = DEFAULT_RAM_FLOOR_MB,
    state_dir: Path | None = None,
    minimum_memory_mb: int | None = None,
) -> tuple[int, dict[str, Any]]:
    """Acquire one core lease and run ``argv`` without a shell."""
    if not argv:
        return 2, {"ok": False, "error": "run 需要 -- 后的命令 argv"}
    if (cpu_units <= 0 or ram_floor < 0 or not math.isfinite(timeout) or timeout < 0
            or not math.isfinite(wait) or wait < 0):
        return 2, {"ok": False, "error": "cpu-units 必须为正，timeout、wait、ram-floor 必须为非负有限值"}
    requested_memory = int(memory_mb)
    if requested_memory <= 0:
        return 2, {"ok": False, "error": "memory-mb 必须为正"}
    try:
        memory = _memory_units(requested_memory)
        if minimum_memory_mb is not None:
            if (isinstance(minimum_memory_mb, bool) or not isinstance(minimum_memory_mb, int)
                    or minimum_memory_mb <= 0):
                raise ValueError("minimum-memory-mb 必须是正整数")
            minimum_memory_mb = _memory_units(minimum_memory_mb)
            if minimum_memory_mb > memory:
                raise ValueError("minimum-memory-mb 不能超过 memory-mb 的量化上限")
    except ValueError as exc:
        return 2, {"ok": False, "error": str(exc)}
    state = Path(state_dir) if state_dir is not None else resource_state_dir()
    out = Path(output_dir).expanduser().resolve() if output_dir else None
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
    stdout_handle = stderr_handle = None
    if out is not None:
        stdout_handle = (out / "stdout.log").open("w", encoding="utf-8")
        stderr_handle = (out / "stderr.log").open("w", encoding="utf-8")

    started = time.monotonic()
    acquired_at = None
    peak_rss = 0
    timed_out = False
    resource_error = ""
    return_code: int | None = None
    proc: subprocess.Popen[Any] | None = None
    adjustments: list[dict[str, Any]] = []
    monitor_samples: list[dict[str, Any]] = []
    seen_adjustments: set[str] = set()
    core_metrics: Any = None
    rebalance_supported = False
    metrics_supported = False
    allocated_cpu_unit_seconds = 0.0
    usage_before = _children_usage()
    try:
        inherited = resource_budget.Admission.inherited(
            state_dir=state, cpu=int(cpu_units), memory_mb=memory,
        )
        lease = inherited or resource_budget.Admission(
            state_dir=state, cpu=int(cpu_units), memory_mb=memory,
            ram_floor=int(ram_floor), resource_reader=host_resources,
            label="agentos resources run",
            **({"minimum_memory_mb": minimum_memory_mb} if minimum_memory_mb is not None else {}),
        )
        try:
            if inherited is not None and minimum_memory_mb is not None:
                if (inherited.memory_mb < minimum_memory_mb
                        or getattr(inherited, "minimum_memory_mb", 256) < minimum_memory_mb):
                    raise resource_budget.AdmissionError("父租约未保证最低内存需求，不能由子租约升级")
            with lease.acquire(timeout=float(wait)), contextlib.ExitStack() as cleanup:
                acquired_at = time.monotonic()
                env = os.environ.copy()
                proc = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=stdout_handle,
                    stderr=stderr_handle,
                    start_new_session=True,
                    close_fds=True,
                    pass_fds=lease.pass_fds(),
                    env=env,
                )
                cleanup.callback(_finish_group, proc)
                with contextlib.suppress(Exception):
                    peak_rss = int(resource_budget.process_tree_rss_mb(proc.pid))
                monitor_started = time.monotonic()
                monitor_last = monitor_started
                next_rebalance = monitor_started
                # Keep the leader's PID reserved until group cleanup has finished.
                while os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
                    now = time.monotonic()
                    allocated_cpu_unit_seconds += max(
                        0.0, float(getattr(lease, "cpu", cpu_units))
                    ) * max(0.0, now - monitor_last)
                    monitor_last = now
                    with contextlib.suppress(Exception):
                        rss = int(resource_budget.process_tree_rss_mb(proc.pid))
                        peak_rss = max(peak_rss, rss)
                    if now >= next_rebalance:
                        try:
                            rebalance_supported, adjustment = _rebalance(lease)
                            metric_supported_now, core_metrics = _metrics(lease)
                        except RuntimeError as exc:
                            resource_error = str(exc)
                            break
                        metrics_supported = metrics_supported or metric_supported_now
                        _record_actual_adjustments(adjustment, seen_adjustments, adjustments)
                        _record_actual_adjustments(core_metrics, seen_adjustments, adjustments)
                        monitor_samples.append({
                            "at_seconds": max(0.0, now - monitor_started),
                            "rebalance": adjustment,
                            "metrics": core_metrics,
                            "allocated_cpu_units": int(getattr(lease, "cpu", cpu_units)),
                        })
                        del monitor_samples[:-128]
                        next_rebalance = now + REBALANCE_INTERVAL_SECONDS
                    current_error = lease.resource_error()
                    if current_error:
                        resource_error = current_error
                        break
                    if now - acquired_at >= float(timeout):
                        timed_out = True
                        break
                    time.sleep(0.05)
                final_now = time.monotonic()
                allocated_cpu_unit_seconds += max(
                    0.0, float(getattr(lease, "cpu", cpu_units))
                ) * max(0.0, final_now - monitor_last)
                with contextlib.suppress(Exception):
                    peak_rss = max(peak_rss, int(resource_budget.process_tree_rss_mb(proc.pid)))
                if _finish_group(proc) and not timed_out and not resource_error:
                    resource_error = "命令退出时进程组仍有运行成员，已清理"
                return_code = proc.returncode
                if not resource_error and not monitor_samples:
                    try:
                        rebalance_supported, adjustment = _rebalance(lease)
                        metric_supported_now, core_metrics = _metrics(lease)
                    except RuntimeError as exc:
                        resource_error = str(exc)
                    else:
                        metrics_supported = metrics_supported or metric_supported_now
                        _record_actual_adjustments(adjustment, seen_adjustments, adjustments)
                        _record_actual_adjustments(core_metrics, seen_adjustments, adjustments)
                        monitor_samples.append({
                            "at_seconds": max(0.0, time.monotonic() - monitor_started),
                            "rebalance": adjustment,
                            "metrics": core_metrics,
                            "allocated_cpu_units": int(getattr(lease, "cpu", cpu_units)),
                        })
                elif not resource_error:
                    try:
                        metric_supported_now, core_metrics = _metrics(lease)
                    except RuntimeError as exc:
                        resource_error = str(exc)
                    else:
                        metrics_supported = metrics_supported or metric_supported_now
        except resource_budget.AdmissionBusy as exc:
            result = {
                "ok": False, "status": "RESOURCE_UNAVAILABLE", "error": str(exc),
                "cpu_units": int(cpu_units), "memory_mb": memory,
                "requested_memory_mb": requested_memory,
                "wait_seconds": max(0.0, time.monotonic() - started),
                "queue_wait_sec": max(0.0, time.monotonic() - started),
                "state_dir": str(state),
            }
            return 2, result
        except (resource_budget.AdmissionError, ValueError) as exc:
            return 2, {"ok": False, "status": "RESOURCE_ERROR", "error": str(exc),
                        "cpu_units": int(cpu_units), "memory_mb": memory,
                        "requested_memory_mb": requested_memory, "state_dir": str(state)}
    except FileNotFoundError as exc:
        return_code = 1
        resource_error = str(exc)
    finally:
        for handle in (stdout_handle, stderr_handle):
            if handle is not None:
                handle.close()

    usage_after = _children_usage()
    cpu_seconds = max(0.0, usage_after - usage_before)
    wall = time.monotonic() - started
    status_name = "TIMEOUT" if timed_out else ("RESOURCE_LIMIT" if resource_error else "COMPLETED")
    if return_code is None:
        return_code = 1
    rc = 2 if resource_error else (124 if timed_out else (int(return_code) if return_code else 0))
    queue_wait_sec = max(0.0, (acquired_at or time.monotonic()) - started)
    controller_tree_cpu_seconds = None
    if isinstance(core_metrics, dict):
        core_peak = core_metrics.get("peak_rss_mb")
        if isinstance(core_peak, (int, float)):
            peak_rss = max(peak_rss, int(core_peak))
        controller_tree_cpu_seconds = core_metrics.get("observed_cpu_seconds")
        core_wait = core_metrics.get("queue_wait_sec")
        if isinstance(core_wait, (int, float)):
            queue_wait_sec = max(queue_wait_sec, float(core_wait))
        core_allocated = core_metrics.get(
            "allocated_cpu_unit_seconds",
            core_metrics.get("allocation_cpu_unit_seconds"),
        )
        if isinstance(core_allocated, (int, float)) and core_allocated >= 0:
            allocated_cpu_unit_seconds = float(core_allocated)
    utilization_ratio = (
        cpu_seconds / allocated_cpu_unit_seconds
        if allocated_cpu_unit_seconds > 0 else 0.0
    )
    completed_commands = 1 if rc == 0 else 0
    throughput_commands_per_sec = completed_commands / wall if wall > 0 else 0.0
    result: dict[str, Any] = {
        "ok": rc == 0,
        "status": status_name,
        "return_code": int(return_code),
        "exit_code": rc,
        "command": list(argv),
        "cpu_units": int(cpu_units),
        "memory_mb": memory,
        "requested_memory_mb": requested_memory,
        "memory_quantum_mb": int(getattr(resource_budget, "MEMORY_QUANTUM_MB", 256)),
        "ram_floor_mb": int(ram_floor),
        "timeout_seconds": float(timeout),
        "wait_seconds": queue_wait_sec,
        "queue_wait_sec": queue_wait_sec,
        "wall_seconds": wall,
        "cpu_seconds": cpu_seconds,
        "cpu_seconds_scope": "child_processes",
        "controller_tree_cpu_seconds": controller_tree_cpu_seconds,
        "controller_tree_cpu_seconds_scope": "controller_process_tree_core_observer",
        "allocated_cpu_unit_seconds": allocated_cpu_unit_seconds,
        "cpu_utilization": {
            "cpu_seconds": cpu_seconds,
            "allocated_unit_seconds": allocated_cpu_unit_seconds,
            "ratio": utilization_ratio,
        },
        "throughput": {
            "completed_commands": completed_commands,
            "commands_per_wall_sec": throughput_commands_per_sec,
        },
        "peak_rss_mb": peak_rss,
        "rebalance_supported": rebalance_supported,
        "metrics_supported": metrics_supported,
        "adjustments": adjustments,
        "monitor_samples": monitor_samples,
        "core_metrics": core_metrics,
        "resource_error": resource_error,
        "state_dir": str(state),
    }
    if out is not None:
        result["output_dir"] = str(out)
        result["summary_path"] = str(out / "summary.json")
        (out / "summary.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return rc, result


def compact_result(payload: dict[str, Any]) -> dict[str, Any]:
    """Render a concise terminal summary; full metrics remain in summary.json."""
    keys = (
        "ok", "status", "exit_code", "return_code", "queue_wait_sec", "wall_seconds",
        "cpu_seconds", "cpu_seconds_scope", "controller_tree_cpu_seconds",
        "allocated_cpu_unit_seconds", "cpu_utilization", "throughput", "peak_rss_mb",
        "rebalance_supported", "metrics_supported", "resource_error", "output_dir",
        "summary_path",
    )
    compact = {key: payload[key] for key in keys if key in payload}
    compact["adjustments"] = payload.get("adjustments") or []
    compact["adjustment_count"] = len(compact["adjustments"])
    return compact


def _children_usage() -> float:
    try:
        import resource
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        return float(usage.ru_utime + usage.ru_stime)
    except (ImportError, OSError):
        return 0.0


__all__ = ["host_resources", "resource_state_dir", "run", "status"]
