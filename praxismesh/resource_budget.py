#!/usr/bin/env python3
"""Short-lived cross-process batch resource admission leases.

Admission holds the lock only during allocation: ``admission.lock``; active tasks are represented by an exclusive
``flock`` on ``*.lease`` files. This module provides no kernel-level isolation; RSS and
CPU affinity checks are safety budgets before startup/resume.
"""
from __future__ import annotations

import contextlib
from collections import deque
import fcntl
import glob
import json
import math
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Optional


MEMORY_QUANTUM_MB = 256
CPU_QUANTUM = 1
CPU_PLACEMENTS = ("physical-core-first", "logical-order")
DEFAULT_RAM_FLOOR_MB = 2048
MEMORY_WINDOW_SECONDS = 60.0
MEMORY_SAMPLE_MAX_GAP_SECONDS = 15.0
GPU_PROBE_TIMEOUT_SECONDS = 0.5
MEMORY_PRESSURE_BLOCK_PCT = 10.0
IO_PRESSURE_BLOCK_PCT = 20.0


def _read_psi_full_avg10(resource: str) -> Optional[float]:
    """Read PSI full avg10; missing, malformed, NaN or out-of-range is UNKNOWN."""
    try:
        text = Path("/proc/pressure").joinpath(resource).read_text(encoding="utf-8")
        for line in text.splitlines():
            fields = line.split()
            if fields and fields[0] == "full":
                for field in fields[1:]:
                    key, sep, value = field.partition("=")
                    if key == "avg10" and sep:
                        parsed = float(value)
                        return parsed if math.isfinite(parsed) and 0.0 <= parsed <= 100.0 else None
    except (OSError, TypeError, ValueError):
        pass
    return None


def _psi_values(source: Any) -> dict[str, Optional[float]]:
    missing = object()
    result: dict[str, Optional[float]] = {}
    for resource in ("memory", "io"):
        key = f"{resource}_pressure_full_avg10"
        value = _value(source, key, missing)
        if value is missing or value is None:
            value = _read_psi_full_avg10(resource) if source is None else None
        try:
            parsed = float(value) if value is not None else None
        except (TypeError, ValueError):
            parsed = None
        result[key] = parsed if parsed is not None and math.isfinite(parsed) and 0.0 <= parsed <= 100.0 else None
    return result


def _pressure_value(source: Any, name: str) -> Optional[float]:
    value = _value(source, name, None)
    try:
        parsed = float(value) if value is not None else None
    except (TypeError, ValueError):
        parsed = None
    return parsed if parsed is not None and math.isfinite(parsed) and 0.0 <= parsed <= 100.0 else None


def quantize_memory_mb(memory_mb: int) -> int:
    value = int(memory_mb)
    if value <= 0:
        raise ValueError("memory_mb must be a positive integer")
    return ((value + MEMORY_QUANTUM_MB - 1) // MEMORY_QUANTUM_MB) * MEMORY_QUANTUM_MB


def default_state_dir() -> Path:
    """Locate the shared pool only; explicit paths preserve the existing lease as the sole source of truth during handoff."""
    configured = os.environ.get("PRAXISMESH_RESOURCE_STATE_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    runtime_root = Path(runtime).expanduser() if runtime else None
    if runtime_root is not None and runtime_root.is_dir() and os.access(runtime_root, os.W_OK):
        return runtime_root / "praxismesh" / "resource_budget"
    from .core.store import data_home
    return data_home() / "resource_budget"


def _reader_values(resource_reader: Optional[Callable[[], Any]]) -> dict[str, Any]:
    raw = resource_reader() if resource_reader else _host_resources()
    missing = object()
    busy = _value(raw, "cpu_busy_units", missing)
    if busy is missing or busy is None:
        with contextlib.suppress(AdmissionError):
            busy = cpu_busy_units()
    values: dict[str, Any] = {
        "mem_available_mb": _value(raw, "mem_available_mb", missing),
        "swap_used_pct": _value(raw, "swap_used_pct", missing),
        "load_1m": _value(raw, "load_1m", 0),
        "cpu_busy_units": busy,
        "cpu_busy_scope": str(_value(raw, "cpu_busy_scope", "pool") or "pool"),
        "nproc": _value(raw, "nproc", os.cpu_count() or 1),
        "memory_pressure_full_avg10": _value(raw, "memory_pressure_full_avg10", None),
        "io_pressure_full_avg10": _value(raw, "io_pressure_full_avg10", None),
    }
    values.update(_psi_values(raw))
    for name in ("mem_available_mb", "swap_used_pct", "load_1m", "cpu_busy_units"):
        value = values[name]
        if value is missing or value is None:
            values[name] = None
            continue
        try:
            values[name] = float(value)
        except (TypeError, ValueError):
            values[name] = None
    try:
        values["nproc"] = max(1, int(values["nproc"]))
    except (TypeError, ValueError):
        values["nproc"] = None
    return values


def _capacity_state(
    host: dict[str, Any],
    active: list[dict[str, Any]],
    affinity: set[int],
    effective_cpu: float,
    *,
    ram_floor: int = DEFAULT_RAM_FLOOR_MB,
    requested_cpu: Optional[int] = None,
    requested_memory_mb: Optional[int] = None,
    errors: Optional[list[str]] = None,
    io_class: Optional[str] = None,
    expanding: bool = True,
) -> dict[str, Any]:
    """Derive measured, committed and admissible pool capacity in one place."""
    problems = errors if errors is not None else []
    raw_memory = host.get("mem_available_mb")
    raw_swap = host.get("swap_used_pct")
    raw_busy = host.get("cpu_busy_units")
    if host.get("cpu_busy_scope", "pool") not in {"host", "pool"}:
        problems.append(f"Unknown cpu_busy_scope: {host.get('cpu_busy_scope')}")
    if not all(isinstance(value, (int, float)) and math.isfinite(float(value))
               for value in (raw_memory, raw_swap, raw_busy, effective_cpu)):
        problems.append("Resource measurement UNKNOWN: finite RAM/Swap/CPU capacity is missing")
    reserved_cpu = sum(max(0, int(item.get("cpu", 0))) for item in active)
    reserved_memory = sum(max(0, int(item.get("memory_mb", 0))) for item in active)
    reserved_hole = 0.0
    observed_active = 0.0
    used_ids: set[int] = set()
    for item in active:
        if int(item.get("cpu", 0)) > 0:
            observed_active += max(0.0, float(item.get("observed_cpu_units", 0.0)))
        used_ids.update(int(cpu_id) for cpu_id in item.get("cpu_ids", []))
        pid = int(item.get("pid", 0))
        rss = 0
        if pid > 0 and os.path.isdir(f"/proc/{pid}"):
            current_start = _proc_start(pid)
            if item.get("start_time") and current_start and current_start != item["start_time"]:
                problems.append(f"Active lease PID {pid} has been reused")
                continue
            try:
                rss = process_tree_rss_mb(pid)
            except AdmissionError as exc:
                problems.append(f"Active lease PID {pid} RSS cannot be sampled reliably: {exc}")
                continue
        reserved_hole += max(0, int(item.get("memory_mb", 0)) - rss)
    external_busy = None
    admissible_cpu = None
    admissible_memory = None
    blocked_reason = None
    status = "UNKNOWN" if problems else "OK"
    if not problems:
        external_busy = max(0.0, float(raw_busy) - observed_active)
        admissible_cpu = max(0.0, min(
            float(effective_cpu) - reserved_cpu - external_busy,
            len(affinity - used_ids),
        ))
        admissible_memory = max(0.0, float(raw_memory) - max(0, int(ram_floor)) - reserved_hole)
        if float(raw_swap) > 90.0:
            admissible_cpu = admissible_memory = 0.0
            status, blocked_reason = "BLOCKED", "Swap usage exceeds 90%"
        memory_pressure = _pressure_value(host, "memory_pressure_full_avg10")
        io_pressure = _pressure_value(host, "io_pressure_full_avg10")
        if status == "OK" and expanding and memory_pressure is not None and memory_pressure >= MEMORY_PRESSURE_BLOCK_PCT:
            status, blocked_reason = "BLOCKED", f"memory PSI full avg10={memory_pressure:.1f}%"
        if status == "BLOCKED":
            admissible_cpu = admissible_memory = 0.0
    io_committed = sum(1 for item in active if item.get("io_class") in {"read", "write"})
    io_status, io_reason = status, blocked_reason
    io_pressure = _pressure_value(host, "io_pressure_full_avg10")
    if io_status == "OK" and io_pressure is not None and io_pressure >= IO_PRESSURE_BLOCK_PCT:
        io_status, io_reason = "BLOCKED", f"io PSI full avg10={io_pressure:.1f}%"
    if io_status == "OK" and io_committed >= 1:
        io_status, io_reason = "BLOCKED", "managed I/O stage is occupied"
    if io_class:
        status, blocked_reason = io_status, io_reason
    return {
        "io": {
            "capacity": 1, "committed": io_committed,
            "admissible": None if io_status == "UNKNOWN" else int(io_status == "OK"),
            "status": io_status, "blocked_reason": io_reason,
        },
        "host": {
            "affinity_cpus": sorted(affinity),
            "effective_cpu": effective_cpu,
            "ram_floor_mb": int(ram_floor),
        },
        "requested": {
            "cpu": requested_cpu,
            "memory_mb": requested_memory_mb,
        },
        "measured": {
            "memory_available_mb": raw_memory,
            "swap_used_pct": raw_swap,
            "cpu_busy_units": raw_busy,
            "effective_cpu": effective_cpu,
            "cpu_busy_scope": host.get("cpu_busy_scope", "pool"),
            "memory_pressure_full_avg10": _pressure_value(host, "memory_pressure_full_avg10"),
            "io_pressure_full_avg10": _pressure_value(host, "io_pressure_full_avg10"),
        },
        "committed": {
            "cpu": reserved_cpu,
            "memory_mb": reserved_memory,
            "memory_hole_mb": reserved_hole if not problems else None,
            "observed_cpu_units": observed_active,
            "external_cpu_busy": external_busy,
            "cpu_ids": sorted(used_ids),
        },
        "admissible": {
            "cpu": admissible_cpu,
            "memory_mb": admissible_memory,
            "status": status,
            "blocked_reason": blocked_reason,
        },
        "errors": problems,
    }


def snapshot(
    state_dir: Path,
    resource_reader: Optional[Callable[[], Any]] = None,
    *,
    ram_floor: int = DEFAULT_RAM_FLOOR_MB,
) -> dict[str, Any]:
    """Return a read-only resource/lease snapshot; never creates ``state_dir``."""
    state = Path(state_dir)
    errors: list[str] = []
    try:
        host = _reader_values(resource_reader)
        cgroup_available = _cgroup_memory_available_mb()
        if host["mem_available_mb"] is not None and cgroup_available is not None:
            host["mem_available_mb"] = min(host["mem_available_mb"], cgroup_available)
    except Exception as exc:  # noqa: BLE001 - status must expose UNKNOWN, not zero
        host = {"mem_available_mb": None, "swap_used_pct": None,
                "load_1m": None, "cpu_busy_units": None,
                "cpu_busy_scope": "unknown", "nproc": None}
        errors.append(f"Resource read UNKNOWN: {exc}")
    affinity, effective_cpu = _effective_cpu_ids()
    host_ids = set(range(os.cpu_count() or 1))
    if host.get("cpu_busy_scope") == "host" and affinity != host_ids:
        try:
            host["cpu_busy_units"] = cpu_busy_units(affinity)
            host["cpu_busy_scope"] = "pool"
        except AdmissionError as exc:
            host["cpu_busy_units"] = None
            errors.append(f"CPU pool utilization UNKNOWN: {exc}")
    active: list[dict[str, Any]] = []
    # Writers hold admission.lock while replacing metadata in-place; snapshot
    # takes the same short lock so it cannot observe half-written JSON.
    with contextlib.ExitStack() as stack:
        lock_path = state / "admission.lock"
        if state.is_dir() and lock_path.exists():
            lock_handle = stack.enter_context(lock_path.open("r"))
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        if state.is_dir():
            for filename in glob.glob(str(state / "*.lease")):
                path = Path(filename)
                try:
                    probe = os.open(path, os.O_RDONLY)
                except OSError:
                    continue
                try:
                    try:
                        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        try:
                            item = _read_json_locked(path)
                        except AdmissionError as exc:
                            errors.append(str(exc))
                        else:
                            item["path"] = str(path)
                            active.append(item)
                finally:
                    os.close(probe)
    capacity = _capacity_state(
        host, active, affinity, effective_cpu, ram_floor=ram_floor, errors=errors,
    )
    admissible = capacity["admissible"]
    host["effective_cpu"] = effective_cpu
    host["affinity_cpus"] = sorted(affinity)
    return {
        "host": host,
        "units": {
            "memory_quantum_mb": MEMORY_QUANTUM_MB,
            "memory_available_units": (None if admissible["memory_mb"] is None else
                                        max(0, math.floor(admissible["memory_mb"] / MEMORY_QUANTUM_MB))),
            "cpu_quantum": CPU_QUANTUM,
            "cpu_available_units": (None if admissible["cpu"] is None else
                                     max(0, math.floor(admissible["cpu"]))),
        },
        "active_leases": active,
        "capacity": capacity,
        "budget": {
            "reserved_cpu": capacity["committed"]["cpu"],
            "reserved_memory_mb": capacity["committed"]["memory_mb"],
            "reserved_memory_units": math.ceil(capacity["committed"]["memory_mb"] / MEMORY_QUANTUM_MB),
            "available_memory_mb": admissible["memory_mb"],
            "available_cpu": admissible["cpu"],
            "ram_floor_mb": int(ram_floor),
            "blocked": admissible["status"] != "OK",
            "status": admissible["status"],
        },
        "errors": errors,
    }


status_snapshot = snapshot
state_snapshot = snapshot


class AdmissionBusy(TimeoutError):
    """Shared resources remained insufficient within the wait deadline."""


class AdmissionError(RuntimeError):
    """Admission state is corrupt, resource readings unreliable or request invalid."""


def _value(source: Any, name: str, default: Any = None) -> Any:
    if isinstance(source, dict):
        return source.get(name, default)
    return getattr(source, name, default)


_CPU_BUSY_CACHE: dict[Optional[tuple[int, ...]], tuple[Any, ...]] = {}


def _read_proc_cpu_totals(cpu_ids: Optional[set[int]] = None) -> tuple[int, int, int]:
    """Return busy/total ticks for a CPU pool, excluding iowait."""
    busy = total = count = 0
    wanted = None if cpu_ids is None else set(cpu_ids)
    try:
        lines = Path("/proc/stat").read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise AdmissionError(f"Cannot read /proc/stat: {exc}") from exc
    has_per_cpu = any(
        (line.split() and line.split()[0].startswith("cpu") and line.split()[0][3:].isdigit())
        for line in lines
    )
    for line in lines:
        fields = line.split()
        if not fields or len(fields) < 8:
            continue
        name = fields[0]
        if name == "cpu":
            if wanted is not None or has_per_cpu:
                continue
        elif name.startswith("cpu") and name[3:].isdigit():
            if wanted is None or int(name[3:]) in wanted:
                pass
            else:
                continue
        else:
            continue
        try:
            values = [int(value) for value in fields[1:11]]
        except ValueError:
            continue
        busy_ticks = sum(values[0:3]) + sum(values[5:8])
        idle_ticks = values[3] + values[4]
        busy += max(0, busy_ticks)
        total += max(0, busy_ticks + idle_ticks)
        count += 1
    if wanted is not None and count == 0:
        return 0, 0, max(1, len(wanted))
    return busy, total, max(1, count - (0 if wanted is not None else 1))


def cpu_busy_units(cpu_ids: Optional[set[int]] = None) -> float:
    """Return non-iowait busy logical-core units for the requested CPU pool."""
    key = None if cpu_ids is None else tuple(sorted(cpu_ids))
    now = time.monotonic()
    busy, total, nproc = _read_proc_cpu_totals(cpu_ids)
    previous = _CPU_BUSY_CACHE.get(key)
    if previous is None:
        old_busy, old_total, old_nproc = busy, total, nproc
        time.sleep(0.05)
        busy, total, nproc = _read_proc_cpu_totals(cpu_ids)
        delta_total = total - old_total
        if delta_total <= 0:
            raise AdmissionError("Initial /proc/stat sample has no valid delta")
        units = max(0.0, min(float(nproc), (busy - old_busy) / delta_total * nproc))
        _CPU_BUSY_CACHE[key] = (time.monotonic(), busy, total, nproc, units)
        return units
    if len(previous) == 4:
        _, old_busy, old_total, old_nproc = previous
        old_units = 0.0
    else:
        _, old_busy, old_total, old_nproc, old_units = previous
    delta_total = total - old_total
    if delta_total <= 0:
        # A fast repeated read is not evidence of an idle pool.
        return float(old_units)
    units = max(0.0, min(float(nproc), (busy - old_busy) / delta_total * nproc))
    _CPU_BUSY_CACHE[key] = (now, busy, total, nproc, units)
    return units


def _host_resources() -> dict[str, Any]:
    available = swap_pct = None
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            values: dict[str, int] = {}
            for line in handle:
                key, _, rest = line.partition(":")
                if _:
                    try:
                        values[key] = int(rest.strip().split()[0])
                    except (ValueError, IndexError):
                        continue
            available = values.get("MemAvailable", 0) // 1024
            total = values.get("SwapTotal", 0)
            free = values.get("SwapFree", 0)
            swap_pct = ((total - free) * 100.0 / total) if total else 0.0
    except (OSError, ValueError):
        pass
    try:
        load = os.getloadavg()[0]
    except (AttributeError, OSError):
        load = 0.0
    return {
        "mem_available_mb": available if available is not None else 0,
        "swap_used_pct": swap_pct if swap_pct is not None else 0.0,
        "nproc": os.cpu_count() or 1,
        "load_1m": load,
        "cpu_busy_units": cpu_busy_units(),
        "cpu_busy_scope": "host",
        "memory_pressure_full_avg10": _read_psi_full_avg10("memory"),
        "io_pressure_full_avg10": _read_psi_full_avg10("io"),
    }


def _proc_start(pid: int) -> str:
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        # comm may contain spaces/parentheses; the final ')' is the delimiter.
        fields = text.rsplit(")", 1)[-1].split()
        return fields[19] if len(fields) > 19 else ""
    except (OSError, IndexError):
        return ""


def _proc_cpu_seconds(root_pid: int, pids: Optional[set[int]] = None) -> float:
    """Return process-tree user+system CPU seconds, or fail closed."""
    ticks = 0
    clock = os.sysconf("SC_CLK_TCK")
    for pid in pids if pids is not None else _pids_in_tree(root_pid):
        try:
            fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[-1].split()
            if len(fields) < 13:
                raise ValueError("Insufficient stat fields")
            ticks += int(fields[11]) + int(fields[12])
        except FileNotFoundError:
            continue
        except (OSError, ValueError, IndexError) as exc:
            if pid == root_pid:
                raise AdmissionError(f"Cannot reliably sample process {pid} CPU: {exc}") from exc
    return ticks / float(clock)


def _pids_in_tree(root_pid: int) -> set[int]:
    """Return root and descendants via per-thread children files only."""
    found = {int(root_pid)}
    pending = [int(root_pid)]
    while pending:
        parent = pending.pop()
        task_root = Path(f"/proc/{parent}/task")
        try:
            tids = os.listdir(task_root)
        except OSError:
            continue
        for tid in tids:
            try:
                raw = Path(task_root / tid / "children").read_text(encoding="utf-8")
            except OSError:
                continue
            for token in raw.split():
                try:
                    child = int(token)
                except ValueError:
                    continue
                if child not in found:
                    found.add(child)
                    pending.append(child)
    return found


def process_tree_rss_mb(root_pid: int, pids: Optional[set[int]] = None) -> int:
    """Sample RSS of ``root_pid`` and descendants, rounded up to MiB.

    A missing root or unreadable RSS is an error rather than an optimistic zero.
    A descendant that exits between the tree snapshot and read is ignored.
    """
    pids = pids if pids is not None else _pids_in_tree(int(root_pid))
    if not os.path.isdir(f"/proc/{root_pid}"):
        raise AdmissionError(f"Process {root_pid} exited; RSS cannot be sampled reliably")
    pagesize = os.sysconf("SC_PAGE_SIZE")
    total = 0
    for pid in pids:
        try:
            fields = Path(f"/proc/{pid}/statm").read_text(encoding="utf-8").split()
            if len(fields) < 2:
                raise ValueError("Insufficient statm fields")
            total += int(fields[1]) * pagesize
        except FileNotFoundError:
            continue
        except PermissionError as exc:
            raise AdmissionError(f"Cannot reliably sample process {pid} RSS: {exc}") from exc
        except (OSError, ValueError, IndexError) as exc:
            if pid == root_pid:
                raise AdmissionError(f"Cannot reliably sample process {pid} RSS: {exc}") from exc
    return int(math.ceil(total / (1024 * 1024)))


def _probe_nvidia_smi() -> dict[int, dict[str, int]]:
    """Read bounded NVIDIA device facts; failure is explicit UNKNOWN."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=index,memory.total,memory.used",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=GPU_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise AdmissionError(f"GPU status UNKNOWN: nvidia-smi unavailable: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "returncode=%s" % result.returncode).strip()
        raise AdmissionError(f"GPU status UNKNOWN: nvidia-smi failed: {detail}")
    devices: dict[int, dict[str, int]] = {}
    try:
        for line in result.stdout.splitlines():
            fields = [part.strip() for part in line.split(",")]
            if len(fields) != 3:
                raise ValueError("Incorrect field count")
            device_id, total, used = (int(value) for value in fields)
            if device_id < 0 or total < 0 or used < 0 or used > total:
                raise ValueError("Invalid GPU capacity")
            devices[device_id] = {"total_vram_mb": total, "used_vram_mb": used}
    except (TypeError, ValueError) as exc:
        raise AdmissionError(f"GPU status UNKNOWN: nvidia-smi output cannot be parsed") from exc
    if not devices:
        raise AdmissionError("GPU status UNKNOWN: no devices found")
    return devices


def _gpu_capacity(
    gpu_ids: tuple[int, ...], vram_mb: int,
    active: list[dict[str, Any]],
    probe: Callable[[], Any],
) -> dict[str, Any]:
    """Check per-device GPU capacity with conservative accounting.

    Global ``nvidia-smi`` usage cannot prove which lease consumed VRAM, so
    software commitments are added unless a probe supplies matching PID,
    process-start identity, and per-process usage for the lease.
    """
    if not gpu_ids:
        return {"status": "UNREQUESTED", "scope": "none", "devices": {}}
    try:
        raw = probe()
    except AdmissionError:
        raise
    except Exception as exc:  # noqa: BLE001 - injected probes must fail closed
        raise AdmissionError(f"GPU status UNKNOWN: {exc}") from exc
    if not isinstance(raw, dict):
        raise AdmissionError("GPU status UNKNOWN: probe returned a non-mapping")
    committed: dict[int, int] = {device_id: 0 for device_id in gpu_ids}
    for item in active:
        for device_id in item.get("gpu_ids", []):
            if int(device_id) in committed:
                committed[int(device_id)] += max(0, int(item.get("vram_mb", 0)))
    devices: dict[int, dict[str, int]] = {}
    for device_id in gpu_ids:
        record = raw.get(device_id)
        if not isinstance(record, dict):
            raise AdmissionError(f"GPU status UNKNOWN: device {device_id} unreadable")
        try:
            total = int(record["total_vram_mb"])
            used = int(record["used_vram_mb"])
        except (KeyError, TypeError, ValueError) as exc:
            raise AdmissionError(f"GPU status UNKNOWN: device {device_id} Invalid field") from exc
        if total < 0 or used < 0 or used > total:
            raise AdmissionError(f"GPU status UNKNOWN: device {device_id} Invalid capacity")
        process_rows = record.get("processes")
        process_usage: dict[int, tuple[str, int]] = {}
        if process_rows is not None:
            if not isinstance(process_rows, list):
                raise AdmissionError(f"GPU status UNKNOWN: device {device_id} Invalid process table")
            try:
                for row in process_rows:
                    if not isinstance(row, dict):
                        raise ValueError("Invalid process record")
                    pid = int(row["pid"])
                    start_time = str(row["start_time"])
                    usage = int(row["used_vram_mb"])
                    if pid <= 0 or not start_time or usage < 0:
                        raise ValueError("Invalid process record value")
                    process_usage[pid] = (start_time, usage)
            except (KeyError, TypeError, ValueError) as exc:
                raise AdmissionError(f"GPU status UNKNOWN: device {device_id} Invalid process table") from exc
        consumed = 0
        unmatched_commit = False
        for item in active:
            if device_id not in {int(value) for value in item.get("gpu_ids", [])}:
                continue
            commitment = max(0, int(item.get("vram_mb", 0)))
            if not commitment:
                continue
            pid = int(item.get("pid", 0))
            expected_start = str(item.get("start_time", ""))
            observed = process_usage.get(pid)
            if observed is None or not expected_start or observed[0] != expected_start:
                unmatched_commit = True
                continue
            current_start = _proc_start(pid)
            if not current_start or current_start != expected_start:
                unmatched_commit = True
                continue
            consumed += min(commitment, observed[1])
        consumed = min(consumed, used)
        accounted = used + committed[device_id] - consumed
        scope = (
            "nvidia-smi-used-plus-verified-process-dedup"
            if not unmatched_commit else "nvidia-smi-used-plus-commit"
        )
        devices[device_id] = {
            "total_vram_mb": total, "measured_used_vram_mb": used,
            "committed_vram_mb": committed[device_id],
            "verified_process_vram_mb": consumed,
            "admissible_vram_mb": max(0, total - accounted),
        }
        if devices[device_id]["admissible_vram_mb"] < vram_mb:
            return {"status": "BUSY", "scope": scope, "devices": devices}
    return {"status": "OK", "scope": scope if gpu_ids else "none", "devices": devices}


def gpu_snapshot(active: list[dict[str, Any]], probe=None) -> dict[str, Any]:
    """Read-only GPU observation; unknown probes neither block CPU nor pretend VRAM usage is zero."""
    try:
        raw = (probe or _probe_nvidia_smi)()
        if not isinstance(raw, dict) or not raw:
            raise AdmissionError("GPU probe returned no devices")
        ids = tuple(sorted(raw))
        if any(isinstance(device, bool) or not isinstance(device, int) or device < 0
               for device in ids):
            raise AdmissionError("Invalid GPU device identity")
        return _gpu_capacity(ids, 0, active, lambda: raw)
    except Exception as exc:  # Report diagnostic failure separately from CPU admission.
        return {"status": "UNKNOWN", "scope": "unavailable_probe", "devices": None,
                "error": f"{type(exc).__name__}: {exc}"}


def _cgroup_paths(kind: str) -> list[Path]:
    """Locate v2 controller files from the current cgroup through its parents."""
    if kind not in {"memory", "cpu"}:
        return []
    try:
        cgroup = Path("/proc/self/cgroup").read_text(encoding="utf-8")
        rel = next((line.split(":", 2)[2] for line in cgroup.splitlines() if line.startswith("0::")), "")
    except OSError:
        rel = ""
    mount = Path("/sys/fs/cgroup")
    result: list[Path] = []
    current = (mount / rel.lstrip("/")).resolve()
    while True:
        result.append(current / f"{kind}.max")
        if current == mount or current.parent == current:
            break
        current = current.parent
    return result


def _unknown_cpu_topology() -> dict[str, Any]:
    return {"status": "UNKNOWN", "physical_cores": None, "groups": []}


def _parse_cpu_list(text: str) -> list[int]:
    """Parse kernel cpulists with bounded expansion so malformed ranges cannot create unbounded work."""
    limit = max(1, os.cpu_count() or 1)
    result: set[int] = set()
    if not text.strip():
        raise ValueError("Empty CPU list")
    for token in text.strip().split(","):
        parts = token.strip().split("-")
        if len(parts) not in (1, 2) or any(not part.isdecimal() for part in parts):
            raise ValueError("Invalid CPU list")
        first, last = int(parts[0]), int(parts[-1])
        if first > last or last - first + 1 > limit:
            raise ValueError("CPU range invalid or exceeds host logical core count")
        result.update(range(first, last + 1))
        if len(result) > limit:
            raise ValueError("CPU list exceeds host logical core count")
    return sorted(result)


def _project_cpu_topology(topology: dict[str, Any], cpu_ids: Iterable[int]) -> dict[str, Any]:
    """Project only actually committed IDs; unknown/mismatched metadata never establishes physical placement."""
    wanted = set(cpu_ids)
    if not wanted:
        return {"status": "KNOWN", "physical_cores": 0, "groups": []}
    try:
        if topology["status"] != "KNOWN":
            return _unknown_cpu_topology()
        rows = {row["cpu_id"]: row for row in topology["groups"]}
        if len(rows) != len(topology["groups"]) or not wanted.issubset(rows):
            return _unknown_cpu_topology()
        groups = []
        for cpu in sorted(wanted):
            row = rows[cpu]
            if any(type(row[key]) is not int or row[key] < 0
                   for key in ("cpu_id", "package_id", "core_id")):
                return _unknown_cpu_topology()
            siblings = row["thread_siblings"]
            if (not isinstance(siblings, list) or not siblings or cpu not in siblings
                    or any(type(peer) is not int or peer < 0 for peer in siblings)
                    or len(set(siblings)) != len(siblings)):
                return _unknown_cpu_topology()
            groups.append({"cpu_id": cpu, "package_id": row["package_id"],
                           "core_id": row["core_id"], "thread_siblings": sorted(siblings)})
        for left in groups:
            for right in groups:
                same = (left["package_id"], left["core_id"]) == (right["package_id"], right["core_id"])
                if (same != (right["cpu_id"] in left["thread_siblings"])
                        or (same and left["thread_siblings"] != right["thread_siblings"])):
                    return _unknown_cpu_topology()
        return {"status": "KNOWN", "physical_cores": len({
            (row["package_id"], row["core_id"]) for row in groups}), "groups": groups}
    except (KeyError, TypeError, ValueError):
        return _unknown_cpu_topology()


def _read_cpu_topology(cpu_ids: Iterable[int]) -> dict[str, Any]:
    """Read sysfs once per CPU selection; never cache global inference across leases or hotplug."""
    wanted = set(cpu_ids)
    groups = []
    try:
        for cpu in sorted(wanted):
            if type(cpu) is not int or cpu < 0:
                return _unknown_cpu_topology()
            root = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
            package = int((root / "physical_package_id").read_text(encoding="utf-8").strip())
            core = int((root / "core_id").read_text(encoding="utf-8").strip())
            try:
                mask = (root / "core_cpus_list").read_text(encoding="utf-8")
            except FileNotFoundError:
                mask = (root / "thread_siblings_list").read_text(encoding="utf-8")
            groups.append({"cpu_id": cpu, "package_id": package, "core_id": core,
                           "thread_siblings": _parse_cpu_list(mask)})
        return _project_cpu_topology({"status": "KNOWN", "groups": groups}, wanted)
    except (OSError, ValueError, TypeError):
        return _unknown_cpu_topology()


def _select_cpu_ids(
    allowed: set[int], used: set[int], count: int, *, policy: str,
    topology: dict[str, Any], preferred: Iterable[int] = (),
) -> list[int]:
    """Spread across physical cores before SMT, selecting only uncommitted pool logical CPUs currently allowed."""
    if policy not in CPU_PLACEMENTS:
        raise ValueError("Unknown cpu_placement")
    candidates = sorted(allowed - used)
    if type(count) is not int or count < 0 or len(candidates) < count:
        raise ValueError("Insufficient CPU candidates or invalid request")
    if count == 0:
        return []
    topology = _project_cpu_topology(topology, allowed | used)
    if policy == "logical-order" or topology["status"] != "KNOWN":
        return candidates[:count]
    keys = {row["cpu_id"]: (row["package_id"], row["core_id"])
            for row in topology["groups"]}
    occupancy: dict[tuple[int, int], int] = {}
    for cpu in used:
        key = keys[cpu]
        occupancy[key] = occupancy.get(key, 0) + 1
    preferred_ids = set(preferred)
    selected = []
    while len(selected) < count:
        cpu = min(candidates, key=lambda item: (
            occupancy.get(keys[item], 0), item not in preferred_ids, item,
        ))
        selected.append(cpu)
        candidates.remove(cpu)
        key = keys[cpu]
        occupancy[key] = occupancy.get(key, 0) + 1
    return selected


def _effective_cpu_ids(base_affinity: Optional[set[int]] = None) -> tuple[set[int], float]:
    if base_affinity is not None:
        allowed = set(base_affinity)
    else:
        try:
            allowed = set(os.sched_getaffinity(0))
        except (AttributeError, OSError):
            allowed = set(range(os.cpu_count() or 1))
    effective = float(len(allowed))
    for path in _cgroup_paths("cpu"):
        try:
            raw = path.read_text(encoding="utf-8").strip().split()
            if len(raw) != 2 or raw[0] == "max":
                continue
            quota, period = int(raw[0]), int(raw[1])
            if period > 0:
                effective = min(effective, quota / period)
        except (OSError, ValueError):
            continue
    return allowed, effective


def _cgroup_memory_available_mb() -> Optional[int]:
    values: list[int] = []
    for path in _cgroup_paths("memory"):
        try:
            limit = path.read_text(encoding="utf-8").strip()
            if limit == "max":
                continue
            current = path.with_name("memory.current").read_text(encoding="utf-8").strip()
            values.append(max(0, (int(limit) - int(current)) // (1024 * 1024)))
        except (OSError, ValueError):
            continue
    return min(values) if values else None


def _other_process_holds_inode(path: Path, own_pid: int) -> bool:
    """Do not unlink a lease while a passed FD is still held by a child."""
    try:
        target = path.stat()
    except OSError:
        return False
    try:
        entries = os.listdir("/proc")
    except OSError:
        return True  # fail closed: preserving the lease is safer than unlinking it
    for entry in entries:
        if not entry.isdigit() or int(entry) == own_pid:
            continue
        fd_dir = Path("/proc") / entry / "fd"
        try:
            for fd_name in os.listdir(fd_dir):
                try:
                    candidate = os.stat(fd_dir / fd_name)
                except OSError:
                    continue
                if (candidate.st_dev, candidate.st_ino) == (target.st_dev, target.st_ino):
                    return True
        except OSError:
            continue
    return False


def _read_json_locked(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
        # One narrowly-scoped compatibility path for the verified legacy
        # writer: ftruncate without seek left NUL padding before one complete
        # JSON object. Reject NUL anywhere after the prefix or any other damage.
        payload = raw.lstrip(b"\x00")
        if not payload or b"\x00" in payload:
            raise ValueError("Invalid NUL layout")
        data = json.loads(payload.decode("utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise AdmissionError(f"Corrupt active lease metadata: {path}") from exc
    required = {"cpu", "memory_mb", "pid", "start_time", "cpu_ids", "label"}
    if not isinstance(data, dict) or not required.issubset(data) or not isinstance(data["cpu_ids"], list):
        raise AdmissionError(f"Incomplete active lease fields: {path}")
    try:
        data["cpu"] = int(data["cpu"])
        data["memory_mb"] = int(data["memory_mb"])
        data["requested_cpu"] = int(data.get("requested_cpu", data["cpu"]))
        data["requested_memory_mb"] = int(data.get("requested_memory_mb", data["memory_mb"]))
        minimum_memory = data.get("minimum_memory_mb", MEMORY_QUANTUM_MB)
        if (isinstance(minimum_memory, bool) or not isinstance(minimum_memory, int)
                or minimum_memory <= 0 or minimum_memory > data["memory_mb"]
                or minimum_memory % MEMORY_QUANTUM_MB):
            raise ValueError("minimum_memory_mb invalid or exceeds current lease")
        data["minimum_memory_mb"] = minimum_memory
        data["pid"] = int(data["pid"])
        data["cpu_ids"] = [int(x) for x in data["cpu_ids"]]
        data["gpu_ids"] = [int(x) for x in data.get("gpu_ids", [])]
        data["vram_mb"] = int(data.get("vram_mb", 0))
        data["io_class"] = data.get("io_class")
        if data["io_class"] not in {None, "read", "write"}:
            raise ValueError("Invalid io_class")
        if (data["cpu"] < 0 or data["memory_mb"] <= 0 or data["pid"] <= 0
                or data["vram_mb"] < 0 or any(x < 0 for x in data["gpu_ids"])
                or not isinstance(data["start_time"], str) or not data["start_time"]):
            raise ValueError("Invalid numeric value or start_time")
        paused = data.get("paused", data["cpu"] == 0)
        if not isinstance(paused, bool) or paused != (data["cpu"] == 0):
            raise AdmissionError(f"Inconsistent active lease paused/cpu state: {path}")
        data["paused"] = paused
    except (TypeError, ValueError) as exc:
        raise AdmissionError(f"Invalid active lease field type: {path}") from exc
    return data


class Admission:
    """Cross-session resource admission lease."""

    def __init__(
        self,
        state_dir: Path,
        cpu: int,
        memory_mb: int,
        ram_floor: int,
        resource_reader: Callable[[], Any],
        label: str = "",
        gpu_ids: Optional[Iterable[int]] = None,
        vram_mb: int = 0,
        gpu_probe: Optional[Callable[[], Any]] = None,
        minimum_cpu: Optional[int] = None,
        io_class: Optional[str] = None,
        minimum_memory_mb: Optional[int] = None,
        cpu_placement: str = "physical-core-first",
    ) -> None:
        if int(cpu) < 0 or int(ram_floor) < 0:
            raise ValueError("cpu and ram_floor must be nonnegative")
        quantized_memory = quantize_memory_mb(memory_mb)
        self.state_dir = Path(state_dir)
        self.cpu = int(cpu)
        if minimum_cpu is None:
            minimum_cpu = min(1, self.cpu)
        if (isinstance(minimum_cpu, bool) or not isinstance(minimum_cpu, int)
                or minimum_cpu < min(1, self.cpu) or minimum_cpu > self.cpu):
            raise ValueError("minimum_cpu must be an integer in 0..cpu and at least 1 for a positive CPU request")
        self.minimum_cpu = minimum_cpu
        if minimum_memory_mb is None:
            minimum_memory_mb = MEMORY_QUANTUM_MB
        if (isinstance(minimum_memory_mb, bool) or not isinstance(minimum_memory_mb, int)
                or minimum_memory_mb <= 0):
            raise ValueError("minimum_memory_mb must be a positive integer")
        self.minimum_memory_mb = quantize_memory_mb(minimum_memory_mb)
        if self.minimum_memory_mb > quantized_memory:
            raise ValueError("minimum_memory_mb cannot exceed the declared memory ceiling")
        self.memory_mb = quantized_memory
        self.ram_floor = int(ram_floor)
        self.resource_reader = resource_reader
        self.label = label
        if not isinstance(cpu_placement, str) or cpu_placement not in CPU_PLACEMENTS:
            raise ValueError("cpu_placement must be physical-core-first/logical-order")
        self._cpu_placement: str | None = cpu_placement
        # Snapshot only current and candidate CPU sets for commit/rollback; metrics never rereads sysfs.
        self._cpu_topology_cache: dict[tuple[int, ...], dict[str, Any]] = {}
        normalized_gpu_ids = tuple(sorted({int(device_id) for device_id in (gpu_ids or ())}))
        if any(device_id < 0 for device_id in normalized_gpu_ids) or int(vram_mb) < 0:
            raise ValueError("gpu_ids and vram_mb must be nonnegative")
        if normalized_gpu_ids and int(vram_mb) <= 0:
            raise ValueError("GPU requests require positive vram_mb")
        if not normalized_gpu_ids and int(vram_mb) > 0:
            raise ValueError("vram_mb requests must also specify gpu_ids")
        self.gpu_ids = normalized_gpu_ids
        self.vram_mb = int(vram_mb)
        if io_class not in {None, "read", "write"}:
            raise ValueError("io_class must be None/read/write")
        if io_class and (self.cpu != 0 or self.gpu_ids):
            raise ValueError("io_class applies only to independent zero-CPU I/O stages and cannot mix with CPU/GPU requests")
        self.io_class = io_class
        self.gpu_probe = gpu_probe or _probe_nvidia_smi
        self._gpu_state: dict[str, Any] = {"status": "UNREQUESTED", "scope": "none", "devices": {}}
        self._pressure: dict[str, Optional[float]] = {
            "memory_pressure_full_avg10": None, "io_pressure_full_avg10": None,
        }
        self.fd = -1
        self.owner_pid = os.getpid()
        self.borrowed = False
        self._lease_path: Optional[Path] = None
        self._original_affinity: Optional[set[int]] = None
        try:
            self._capacity_affinity: Optional[set[int]] = set(os.sched_getaffinity(0))
        except (AttributeError, OSError):
            self._capacity_affinity = None
        self._requested_cpu = self.cpu
        self._requested_memory_mb = self.memory_mb
        self._env_previous: dict[str, Optional[str]] = {}
        self._queue_started: Optional[float] = None
        self._queue_wait_sec = 0.0
        self._last_sample_mono: Optional[float] = None
        self._last_cpu_seconds: Optional[float] = None
        self._last_rss_mb: Optional[int] = None
        self._peak_rss_mb = 0
        self._memory_samples: deque[tuple[float, int]] = deque(maxlen=128)
        self._memory_sample_since: Optional[float] = None
        self._memory_last_sample: Optional[float] = None
        self._memory_tree_ids: Optional[frozenset[int]] = None
        self._memory_low_windows = 0
        self._memory_growth_blocked = ""
        self._observed_cpu_units = 0.0
        self._lease_start_epoch: Optional[float] = None
        self._allocation_cpu_unit_seconds = 0.0
        self._last_rebalance_mono: Optional[float] = None
        self._rebalance_window_started: Optional[float] = None
        self._rebalance_cpu_started: Optional[float] = None
        self._observed_cpu_total_seconds = 0.0
        self._saturated_windows = 0
        self._adjustments: list[dict[str, Any]] = []
        self._metrics_lock = threading.RLock()

    @property
    def cpu_placement(self) -> str | None:
        """Undeclared legacy parent policy stays unknown; this process defaults never impersonate actual parent placement."""
        return self._cpu_placement

    def _placement_readout(self) -> dict[str, Any]:
        try:
            meta = _read_json_locked(self._lease_path) if self._lease_path is not None else {}
            ids = list(meta.get("cpu_ids", []))
            policy = meta.get("cpu_placement")
            if not isinstance(policy, str) or policy not in CPU_PLACEMENTS:
                policy = None
            topology = _project_cpu_topology(meta.get("cpu_topology", {}), ids)
        except AdmissionError:
            ids, policy, topology = [], None, _unknown_cpu_topology()
        return {"cpu_ids": ids, "cpu_placement": policy, "cpu_topology": topology}

    @property
    def requested_cpu(self) -> int:
        return self._requested_cpu

    @property
    def requested_memory_mb(self) -> int:
        return self._requested_memory_mb

    @classmethod
    def inherited(
        cls,
        state_dir: Path,
        cpu: int,
        memory_mb: int,
        gpu_ids: Optional[Iterable[int]] = None,
        vram_mb: int = 0,
        gpu_probe: Optional[Callable[[], Any]] = None,
    ) -> Optional["Admission"]:
        """Validate and borrow a parent lease; trust only FDs whose inode, metadata and OS lock all agree."""
        fd_text, path_text = os.environ.get("CQ_BATCH_ADMISSION_FD"), os.environ.get("CQ_BATCH_ADMISSION_PATH")
        if not fd_text or not path_text:
            return None
        try:
            fd = int(fd_text)
            path = Path(path_text).resolve()
            root = Path(state_dir).resolve()
            if path.parent != root or not path.name.endswith(".lease"):
                return None
            st_fd, st_path = os.fstat(fd), path.stat()
            if (st_fd.st_dev, st_fd.st_ino) != (st_path.st_dev, st_path.st_ino):
                return None
            # The supplied descriptor itself must be able to acquire its
            # existing open-description lock (inherited descriptors succeed;
            # unrelated or merely-open fake descriptors do not).
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return None
            # An independent probe must observe the held lock; forged environment variables alone cannot pass.
            probe = os.open(path, os.O_RDONLY)
            try:
                try:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    return None
            finally:
                os.close(probe)
            meta = _read_json_locked(path)
            requested_memory = quantize_memory_mb(memory_mb)
            requested_gpu_ids = tuple(sorted({int(device_id) for device_id in (gpu_ids or ())}))
            requested_vram = int(vram_mb)
            parent_gpu_ids = tuple(int(device_id) for device_id in meta.get("gpu_ids", []))
            parent_vram = int(meta.get("vram_mb", 0))
            if (int(cpu) > int(meta.get("requested_cpu", meta["cpu"]))
                    or requested_memory > int(meta.get("requested_memory_mb", meta["memory_mb"]))
                    or requested_gpu_ids != tuple(parent_gpu_ids)
                    or requested_vram > parent_vram):
                raise AdmissionError("Borrowed request exceeds parent request ceiling")
        except AdmissionError as exc:
            if str(exc).startswith("Borrowed request exceeds parent lease"):
                raise
            return None
        except (OSError, ValueError):
            return None
        obj = cls(
            root, int(cpu), requested_memory, 0, _host_resources,
            str(meta.get("label", "")), gpu_ids=requested_gpu_ids,
            vram_mb=requested_vram, gpu_probe=gpu_probe,
            minimum_cpu=min(
                int(cpu), int(meta.get("minimum_cpu", min(1, int(meta.get("requested_cpu", cpu)))))
            ),
            io_class=meta.get("io_class"),
            minimum_memory_mb=min(requested_memory, int(meta["minimum_memory_mb"])),
        )
        parent_policy = meta.get("cpu_placement")
        obj._cpu_placement = parent_policy if isinstance(parent_policy, str) and parent_policy in CPU_PLACEMENTS else None
        obj.fd = fd
        obj.owner_pid = meta["pid"]
        obj.cpu = min(int(cpu), int(meta["cpu"]))
        obj._requested_cpu = min(int(cpu), int(meta.get("requested_cpu", meta["cpu"])))
        obj.memory_mb = min(requested_memory, int(meta["memory_mb"]))
        obj._requested_memory_mb = min(requested_memory, int(meta.get("requested_memory_mb", meta["memory_mb"])))
        obj.borrowed = True
        obj._lease_path = path
        return obj

    @contextlib.contextmanager
    def acquire(self, timeout: float) -> Iterator["Admission"]:
        if self.borrowed:
            yield self
            return
        self._queue_started = time.monotonic()
        deadline = self._queue_started + max(0.0, float(timeout))
        announced = 0.0
        self.state_dir.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                with self._metrics_lock:
                    with self._allocation_lock():
                        ids = self._try_allocate()
                        # Lease creation, metadata commit and affinity assignment
                        # stay inside the same allocation transaction.
                        if ids is not None:
                            self._activate(ids)
                if ids is not None:
                    try:
                        yield self
                    finally:
                        self._release()
                    return
            except AdmissionError:
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AdmissionBusy(self._wait_message())
            now = time.monotonic()
            if now - announced >= 10.0:
                print(self._wait_message(), file=sys.stderr, flush=True)
                announced = now
            time.sleep(min(0.25, remaining))

    @contextlib.contextmanager
    def _allocation_lock(self) -> Iterator[None]:
        path = self.state_dir / "admission.lock"
        with path.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _resource_snapshot(self) -> tuple[float, float, float, float, int, str]:
        try:
            raw = self.resource_reader() if self.resource_reader else _host_resources()
        except Exception as exc:
            raise AdmissionError(f"Resource read failed: {exc}") from exc
        missing = object()
        available = _value(raw, "mem_available_mb")
        swap = _value(raw, "swap_used_pct", missing)
        load = _value(raw, "load_1m", 0.0)
        busy = _value(raw, "cpu_busy_units", None)
        scope = str(_value(raw, "cpu_busy_scope", "pool") or "pool")
        if scope not in {"host", "pool"}:
            raise AdmissionError(f"Unknown cpu_busy_scope: {scope}")
        if available is None:
            raise AdmissionError("Resource reading lacks valid mem_available_mb")
        if swap is missing or swap is None:
            raise AdmissionError("Resource reading lacks valid swap_used_pct")
        try:
            available, swap, load = float(available), float(swap), float(load or 0)
            busy = float(cpu_busy_units(self._capacity_affinity) if busy is None else busy)
        except (TypeError, ValueError) as exc:
            raise AdmissionError("Resource reading fields cannot be converted") from exc
        if not all(math.isfinite(value) for value in (available, swap, load, busy)):
            raise AdmissionError("Resource reading contains NaN/inf and is unreliable")
        nproc = _value(raw, "nproc", os.cpu_count() or 1)
        try:
            nproc = int(nproc)
        except (TypeError, ValueError):
            nproc = os.cpu_count() or 1
        cgroup_avail = _cgroup_memory_available_mb()
        if cgroup_avail is not None:
            available = min(available, float(cgroup_avail))
        capacity = self._capacity_affinity
        host_ids = set(range(os.cpu_count() or 1))
        if scope == "host" and capacity is not None and capacity != host_ids:
            busy = cpu_busy_units(capacity)
            scope = "pool"
        self._pressure = {
            "memory_pressure_full_avg10": _pressure_value(raw, "memory_pressure_full_avg10"),
            "io_pressure_full_avg10": _pressure_value(raw, "io_pressure_full_avg10"),
        }
        return available, swap, load, max(0.0, busy), max(1, nproc), scope

    def _active(self, exclude_self: bool = False, _allocation_locked: bool = False) -> list[dict[str, Any]]:
        if not _allocation_locked:
            with self._allocation_lock():
                return self._active(exclude_self=exclude_self, _allocation_locked=True)
        active: list[dict[str, Any]] = []
        for filename in glob.glob(str(self.state_dir / "*.lease")):
            path = Path(filename)
            try:
                probe = os.open(path, os.O_RDONLY)
            except FileNotFoundError:
                continue
            try:
                try:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    data = _read_json_locked(path)
                    if not exclude_self or path != self._lease_path:
                        data["path"] = path
                        active.append(data)
                # unlocked remnants are deliberately left in place.
            finally:
                os.close(probe)
        return active

    def _try_allocate_for(
        self,
        cpu: int,
        memory_mb: int,
        exclude_self: bool = False,
        own_rss_mb: Optional[int] = None,
    ) -> Optional[list[int]]:
        available, swap, load, busy, nproc, busy_scope = self._resource_snapshot()
        if swap > 90.0:
            return None
        active = self._active(_allocation_locked=True)
        if exclude_self and self._lease_path is not None:
            active = [item for item in active
                      if Path(item.get("path", "")) != self._lease_path]
        affinity, effective = _effective_cpu_ids(self._capacity_affinity)
        capacity = _capacity_state(
            {"mem_available_mb": available, "swap_used_pct": swap,
             "cpu_busy_units": busy, "cpu_busy_scope": busy_scope,
             **self._pressure},
            active, affinity, effective, ram_floor=self.ram_floor,
            requested_cpu=cpu, requested_memory_mb=memory_mb,
            io_class=self.io_class,
            expanding=(not exclude_self or cpu > self.cpu or memory_mb > self.memory_mb),
        )
        admissible = capacity["admissible"]
        if admissible["status"] == "UNKNOWN":
            raise AdmissionError("Resource capacity UNKNOWN; atomic admission rejected: "
                                 + "; ".join(capacity["errors"]))
        if admissible["status"] == "BLOCKED":
            return None
        required_increment = memory_mb
        if exclude_self:
            if own_rss_mb is None:
                own_rss_mb = process_tree_rss_mb(os.getpid())
            required_increment = max(0, memory_mb - int(own_rss_mb))
        if float(admissible["memory_mb"]) < required_increment:
            return None
        used_ids = set(capacity["committed"]["cpu_ids"])
        if self.gpu_ids:
            self._gpu_state = _gpu_capacity(self.gpu_ids, self.vram_mb, active, self.gpu_probe)
            if self._gpu_state["status"] != "OK":
                return None
        candidates = sorted(affinity - used_ids)
        if float(admissible["cpu"]) < cpu:
            return None
        if len(candidates) < cpu:
            return None
        old_ids = self._current_cpu_ids() if exclude_self else []
        if exclude_self and len(old_ids) == cpu:
            # RAM transactions never set affinity; invalid original IDs reject expansion without silently rewriting running CPUs.
            return old_ids if set(old_ids).issubset(candidates) else None
        topology = _read_cpu_topology(affinity | used_ids) if cpu else _project_cpu_topology({}, [])
        ids = _select_cpu_ids(affinity, used_ids, cpu, policy=self._cpu_placement,
                              topology=topology, preferred=old_ids)
        old_key, new_key = tuple(sorted(old_ids)), tuple(sorted(ids))
        previous = self._cpu_topology_cache.get(old_key)
        self._cpu_topology_cache = {new_key: _project_cpu_topology(topology, ids)}
        if previous is not None and old_key != new_key:
            self._cpu_topology_cache[old_key] = previous
        return ids

    def _highest_fit(
        self,
        cpu_upper: int,
        memory_mb: int,
        exclude_self: bool = False,
        own_rss_mb: Optional[int] = None,
    ) -> tuple[Optional[list[int]], int]:
        """Bounded highest-fit search; never iterate an untrusted CPU request."""
        affinity, effective = _effective_cpu_ids(self._capacity_affinity)
        upper = min(max(0, int(cpu_upper)), int(effective), len(affinity))
        if upper <= 0:
            return None, 0
        if exclude_self and own_rss_mb is None:
            own_rss_mb = process_tree_rss_mb(os.getpid())
        for target in range(upper, max(1, self.minimum_cpu) - 1, -1):
            ids = self._try_allocate_for(target, memory_mb, exclude_self, own_rss_mb)
            if ids is not None:
                return ids, target
        return None, 0

    def _try_allocate(self) -> Optional[list[int]]:
        if self._requested_cpu == 0:
            ids = self._try_allocate_for(0, self.memory_mb)
            if ids is not None:
                self.cpu = 0
            return ids
        ids, target = self._highest_fit(self._requested_cpu, self.memory_mb)
        if ids is not None:
            self.cpu = target
        return ids

    def _activate(self, cpu_ids: list[int]) -> None:
        self.owner_pid = os.getpid()
        self._lease_path = self.state_dir / f"{self.owner_pid}-{time.time_ns()}.lease"
        self.fd = os.open(self._lease_path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        self._original_affinity = (set(os.sched_getaffinity(0))
                                   if cpu_ids and hasattr(os, "sched_getaffinity") else None)
        self._lease_start_epoch = time.time()
        self._write_metadata(cpu_ids)
        try:
            if cpu_ids and hasattr(os, "sched_setaffinity"):
                os.sched_setaffinity(0, cpu_ids)
        except OSError:
            self._release()
            raise AdmissionError("Cannot set current process CPU affinity")
        # Stage GPU leases never replace process-level CPU parent leases; parallel thread entry/exit may interleave.
        if not ((self.gpu_ids and self.cpu == 0) or self.io_class):
            self._env_previous = {key: os.environ.get(key) for key in ("CQ_BATCH_ADMISSION_FD", "CQ_BATCH_ADMISSION_PATH")}
            os.environ["CQ_BATCH_ADMISSION_FD"] = str(self.fd)
            os.environ["CQ_BATCH_ADMISSION_PATH"] = str(self._lease_path)
        if self._queue_started is not None:
            self._queue_wait_sec = max(0.0, time.monotonic() - self._queue_started)
        self._last_sample_mono = time.monotonic()
        self._rebalance_window_started = self._last_sample_mono
        with contextlib.suppress(AdmissionError):
            self._last_cpu_seconds = _proc_cpu_seconds(self.owner_pid)
            self._rebalance_cpu_started = self._last_cpu_seconds
            self._last_rss_mb = process_tree_rss_mb(self.owner_pid)

    def _write_metadata(self, cpu_ids: list[int]) -> None:
        assert self._lease_path is not None
        data = {
            "cpu": self.cpu,
            "memory_mb": self.memory_mb,
            "requested_cpu": self._requested_cpu, "minimum_cpu": self.minimum_cpu,
            "requested_memory_mb": self._requested_memory_mb,
            "minimum_memory_mb": self.minimum_memory_mb,
            "observed_cpu_units": self._observed_cpu_units,
            "paused": self.cpu == 0,
            "pid": self.owner_pid,
            "start_time": _proc_start(self.owner_pid),
            "start_time_epoch": self._lease_start_epoch or time.time(),
            "cpu_ids": list(cpu_ids),
            "cpu_placement": self._cpu_placement,
            "cpu_topology": self._cpu_topology_cache.get(
                tuple(sorted(cpu_ids)), _project_cpu_topology({}, cpu_ids),
            ),
            "gpu_ids": list(self.gpu_ids),
            "vram_mb": self.vram_mb,
            "gpu_scope": self._gpu_state.get("scope", "none"),
            "io_class": self.io_class,
            "label": self.label,
        }
        payload = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
        os.lseek(self.fd, 0, os.SEEK_SET)
        os.ftruncate(self.fd, 0)
        view = memoryview(payload)
        while view:
            written = os.write(self.fd, view)
            if written <= 0:
                raise OSError("Lease metadata write returned zero bytes")
            view = view[written:]
        os.fsync(self.fd)

    def _release(self) -> None:
        if self.borrowed or self.fd < 0:
            return
        with self._metrics_lock:
            self._metrics_locked()
            with self._allocation_lock():
                try:
                    if self._original_affinity is not None and hasattr(os, "sched_setaffinity"):
                        os.sched_setaffinity(0, self._original_affinity)
                except OSError:
                    pass
                for key, previous in self._env_previous.items():
                    if previous is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = previous
                path, fd = self._lease_path, self.fd
                keep_for_child = path is not None and _other_process_holds_inode(path, os.getpid())
                self.fd = -1
                try:
                    os.close(fd)
                finally:
                    if path is not None and not keep_for_child:
                        with contextlib.suppress(FileNotFoundError):
                            path.unlink()

    def pause(self) -> None:
        if self.borrowed:
            raise AdmissionError("Borrowed leases cannot pause/resume")
        if self.fd < 0:
            raise AdmissionError("Lease has not been acquired")
        with self._metrics_lock:
            self._metrics_locked()
            with self._allocation_lock():
                self.cpu = 0
                self._write_metadata([])
                if self._original_affinity is not None and hasattr(os, "sched_setaffinity"):
                    with contextlib.suppress(OSError):
                        os.sched_setaffinity(0, self._original_affinity)
                self._last_sample_mono = time.monotonic()
                with contextlib.suppress(AdmissionError):
                    self._last_cpu_seconds = _proc_cpu_seconds(os.getpid())

    def try_resume(self) -> bool:
        if self.borrowed:
            raise AdmissionError("Borrowed leases cannot pause/resume")
        if self.fd < 0:
            raise AdmissionError("Lease has not been acquired")
        with self._metrics_lock:
            self._metrics_locked()
            with self._allocation_lock():
                old_ids = list(self._current_cpu_ids())
                ids, target_cpu = self._highest_fit(self._requested_cpu, self.memory_mb, exclude_self=True)
                if ids is None:
                    return False
                self.cpu = target_cpu
                try:
                    self._write_metadata(ids)
                    self._set_tree_affinity(ids)
                except OSError:
                    self.cpu = 0
                    self._write_metadata([])
                    with contextlib.suppress(OSError):
                        self._set_tree_affinity(old_ids)
                    return False
                self._last_sample_mono = time.monotonic()
                with contextlib.suppress(AdmissionError):
                    self._last_cpu_seconds = _proc_cpu_seconds(os.getpid())
            return True

    def _set_tree_affinity(self, cpu_ids: list[int]) -> None:
        if not cpu_ids or not hasattr(os, "sched_setaffinity"):
            return
        tree = _pids_in_tree(os.getpid())
        for pid in tree:
            try:
                tids = os.listdir(f"/proc/{pid}/task")
            except OSError:
                continue
            for tid in tids:
                with contextlib.suppress(OSError, ValueError):
                    os.sched_setaffinity(int(tid), cpu_ids)
        os.sched_setaffinity(0, cpu_ids)

    def _invalidate_memory_window(self) -> None:
        self._memory_samples.clear()
        self._memory_sample_since = None
        self._memory_last_sample = None
        self._memory_tree_ids = None
        self._memory_low_windows = 0

    def _record_memory_sample(self, now: float, rss: int, pids: set[int]) -> None:
        tree = frozenset(pids)
        if (self._memory_last_sample is None or now < self._memory_last_sample
                or now - self._memory_last_sample > MEMORY_SAMPLE_MAX_GAP_SECONDS
                or self._memory_tree_ids != tree):
            self._invalidate_memory_window()
            self._memory_sample_since = now
        self._memory_tree_ids = tree
        self._memory_last_sample = now
        # Keep each second maximum; frequent metrics calls still need only about 61 window entries.
        if self._memory_samples and int(self._memory_samples[-1][0]) == int(now):
            stamp, peak = self._memory_samples[-1]
            self._memory_samples[-1] = (stamp, max(peak, rss))
        else:
            self._memory_samples.append((now, rss))
        cutoff = now - MEMORY_WINDOW_SECONDS
        # Retain the bucket covering cutoff, protecting an extra fraction of a second rather than losing an in-window peak.
        while len(self._memory_samples) > 1 and self._memory_samples[1][0] <= cutoff:
            self._memory_samples.popleft()

    def _memory_window_ready(self, now: float) -> bool:
        return (self._memory_sample_since is not None
                and self._memory_last_sample is not None
                and now - self._memory_sample_since >= MEMORY_WINDOW_SECONDS
                and 0 <= now - self._memory_last_sample <= MEMORY_SAMPLE_MAX_GAP_SECONDS)

    def _memory_target(self, rss: int, now: float) -> int:
        # Until the continuous window matures, full-run peak evidence protects allocation; troughs cannot justify shrinking.
        peak = max((value for _, value in self._memory_samples), default=rss)
        if not self._memory_window_ready(now):
            peak = max(peak, self._peak_rss_mb)
        peak = max(int(rss), peak)
        margin = max(64, int(math.ceil(peak * 0.25)))
        return min(self._requested_memory_mb,
                   max(self.minimum_memory_mb, quantize_memory_mb(peak + margin)))

    def _memory_readout(self, now: float) -> dict[str, Any]:
        return {
            "recent_peak_rss_mb": max((value for _, value in self._memory_samples), default=None),
            "memory_window_ready": self._memory_window_ready(now),
            "memory_sample_age_seconds": (None if self._memory_last_sample is None
                                          else max(0.0, now - self._memory_last_sample)),
            "reclaimed_memory_mb": max(0, self._requested_memory_mb - self.memory_mb),
            "memory_growth_blocked": self._memory_growth_blocked or None,
        }

    def metrics(self) -> dict[str, Any]:
        with self._metrics_lock:
            return self._metrics_locked()

    def _metrics_locked(self) -> dict[str, Any]:
        """Return measured usage and efficiency without claiming kernel isolation."""
        now = time.monotonic()
        observed_cpu = None
        observed_rss = self._last_rss_mb
        sample_window = 0.0
        if self.fd >= 0:
            try:
                sample_pids = _pids_in_tree(os.getpid())
                cpu_seconds = _proc_cpu_seconds(os.getpid(), sample_pids)
                observed_rss = process_tree_rss_mb(os.getpid(), sample_pids)
            except AdmissionError as exc:
                self._invalidate_memory_window()
                return {
                    **self._memory_readout(now),
                    **self._placement_readout(),
                    "queue_wait_sec": self._queue_wait_sec,
                    "current_cpu": self.cpu,
                    "current_memory_mb": self.memory_mb,
                    "requested_cpu": self._requested_cpu, "minimum_cpu": self.minimum_cpu,
                    "requested_memory_mb": self._requested_memory_mb,
                    "minimum_memory_mb": self.minimum_memory_mb,
                    "allocation_cpu_unit_seconds": self._allocation_cpu_unit_seconds,
                    "allocated_cpu_unit_seconds": self._allocation_cpu_unit_seconds,
                    "allocated_cpu": self.cpu,
                    "allocated_memory_mb": self.memory_mb,
                    "adjustments": list(self._adjustments),
                    "observed_cpu_seconds": self._observed_cpu_total_seconds,
                    "observed_cpu_delta_seconds": None,
                    "observed_cpu_utilization": None,
                    "observed_rss_mb": observed_rss,
                    "peak_rss_mb": self._peak_rss_mb,
                    "gpu": self._gpu_state,
                    "sample_window_sec": sample_window,
                    "error": str(exc),
                }
            self._record_memory_sample(now, int(observed_rss), sample_pids)
            if self._last_sample_mono is not None and self._last_cpu_seconds is not None:
                sample_window = max(0.0, now - self._last_sample_mono)
                observed_cpu = max(0.0, cpu_seconds - self._last_cpu_seconds)
                self._observed_cpu_total_seconds += observed_cpu
                self._allocation_cpu_unit_seconds += self.cpu * sample_window
            self._last_sample_mono = now
            self._last_cpu_seconds = cpu_seconds
            self._last_rss_mb = observed_rss
            if observed_rss is not None:
                self._peak_rss_mb = max(self._peak_rss_mb, int(observed_rss))
        utilization = (observed_cpu / sample_window) if observed_cpu is not None and sample_window > 0 else None
        if utilization is not None:
            self._observed_cpu_units = min(float(self.cpu), max(0.0, float(utilization)))
            if self.fd >= 0 and not self.borrowed:
                with self._allocation_lock():
                    self._write_metadata(self._current_cpu_ids())
        return {
            **self._memory_readout(now),
            **self._placement_readout(),
            "queue_wait_sec": self._queue_wait_sec,
            "current_cpu": self.cpu,
            "current_memory_mb": self.memory_mb,
            "requested_cpu": self._requested_cpu, "minimum_cpu": self.minimum_cpu,
            "requested_memory_mb": self._requested_memory_mb,
            "minimum_memory_mb": self.minimum_memory_mb,
            "allocation_cpu_unit_seconds": self._allocation_cpu_unit_seconds,
            "allocated_cpu_unit_seconds": self._allocation_cpu_unit_seconds,
            "allocated_cpu": self.cpu,
            "allocated_memory_mb": self.memory_mb,
            "adjustments": list(self._adjustments),
            "observed_cpu_seconds": self._observed_cpu_total_seconds,
            "observed_cpu_delta_seconds": observed_cpu,
            "observed_cpu_utilization": utilization,
            "observed_rss_mb": observed_rss,
            "peak_rss_mb": self._peak_rss_mb,
            "gpu": self._gpu_state,
            "sample_window_sec": sample_window,
            "sampling_isolation": "RSS/affinity are observations and constraints, not kernel-enforced isolation",
        }

    def _reset_rebalance_window(self, now: Optional[float] = None, *,
                                cpu_seconds: Optional[float] = None) -> None:
        stamp = time.monotonic() if now is None else now
        self._last_rebalance_mono = stamp
        self._rebalance_window_started = stamp
        if cpu_seconds is not None:
            self._rebalance_cpu_started = cpu_seconds
        else:
            with contextlib.suppress(AdmissionError):
                self._rebalance_cpu_started = _proc_cpu_seconds(os.getpid())

    def rebalance(self, window_sec: float = 5.0) -> dict[str, Any]:
        with self._metrics_lock:
            return self._rebalance_locked(window_sec)

    def _rebalance_locked(self, window_sec: float = 5.0) -> dict[str, Any]:
        """Adjust current CPU/RAM commitments from a bounded usage window."""
        if self.borrowed:
            raise AdmissionError("Borrowed leases cannot rebalance")
        if self.fd < 0:
            raise AdmissionError("Lease has not been acquired")
        window = max(5.0, min(10.0, float(window_sec)))
        now = time.monotonic()
        if self._last_rebalance_mono is not None and now - self._last_rebalance_mono < window:
            return self.metrics()
        if self._rebalance_window_started is None or self._rebalance_cpu_started is None:
            self._reset_rebalance_window(now)
            return self.metrics()
        measured = self.metrics()
        if measured.get("error"):
            self._memory_low_windows = 0
            return measured
        # Reuse paired CPU/RSS samples from the same process tree instead of rescanning before decisions and window resets.
        sample_cpu = self._last_cpu_seconds
        sample_stamp = self._last_sample_mono
        window_cpu = max(0.0, sample_cpu - self._rebalance_cpu_started)
        elapsed = max(0.0, sample_stamp - self._rebalance_window_started)
        memory_now = time.monotonic()
        rss = measured.get("observed_rss_mb")
        if elapsed < window:
            return measured
        utilization = window_cpu / elapsed if elapsed > 0 else 0.0
        measured["sample_window_sec"] = elapsed
        measured["observed_cpu_delta_seconds"] = window_cpu
        measured["observed_cpu_utilization"] = utilization
        old_cpu, old_memory = self.cpu, self.memory_mb
        desired_cpu = old_cpu
        if old_cpu == 0:
            # pause() is an explicit CPU release; only try_resume may restore it.
            self._saturated_windows = 0
        elif old_cpu > 1 and utilization < max(0.5, old_cpu * 0.5):
            desired_cpu = max(self.minimum_cpu, min(self._requested_cpu, int(math.ceil(utilization))))
            self._saturated_windows = 0
        elif old_cpu < self._requested_cpu and utilization >= max(0.8, old_cpu * 0.8):
            self._saturated_windows += 1
            if self._saturated_windows >= 1:
                desired_cpu = min(self._requested_cpu, max(old_cpu + 1, int(math.ceil(utilization))))
        else:
            self._saturated_windows = 0
        desired_memory = old_memory
        if isinstance(rss, (int, float)) and not measured.get("error"):
            target = self._memory_target(int(rss), memory_now)
            if target >= old_memory:
                desired_memory = target
                self._memory_low_windows = 0
            elif self._memory_window_ready(memory_now):
                self._memory_low_windows += 1
                if self._memory_low_windows >= 2:
                    desired_memory = target
            else:
                self._memory_low_windows = 0
        else:
            self._memory_low_windows = 0
        if desired_cpu == old_cpu and desired_memory == old_memory:
            self._reset_rebalance_window(sample_stamp, cpu_seconds=sample_cpu)
            return measured
        with self._metrics_lock:
            with self._allocation_lock():
                old_ids = list(self._current_cpu_ids())
                if desired_memory < old_memory:
                    # Working set may grow while waiting for the lock; recheck before shrinking rather than cutting off new RSS.
                    fresh_rss = process_tree_rss_mb(os.getpid())
                    if fresh_rss > int(rss):
                        self._memory_low_windows = 0
                        desired_memory = max(old_memory, self._memory_target(fresh_rss, time.monotonic()))
                    rss = fresh_rss
                own_rss = int(rss) if isinstance(rss, (int, float)) else None
                if desired_cpu == 0:
                    # A paused owner may return stably idle RAM without regaining CPU.
                    ids = self._try_allocate_for(0, desired_memory, exclude_self=True,
                                                 own_rss_mb=own_rss)
                    fitted_cpu = 0
                else:
                    ids, fitted_cpu = self._highest_fit(
                        desired_cpu, desired_memory, exclude_self=True, own_rss_mb=own_rss,
                    )
                if ids is not None:
                    desired_cpu = fitted_cpu
                # A shrink is always safe; growth must win a fresh atomic capacity check.
                if ids is None and (desired_cpu > old_cpu or desired_memory > old_memory):
                    desired_cpu = min(old_cpu, desired_cpu)
                    desired_memory = min(old_memory, desired_memory)
                    ids = old_ids
                if ids is None:
                    self._reset_rebalance_window(sample_stamp, cpu_seconds=sample_cpu)
                    return measured
                self.cpu, self.memory_mb = desired_cpu, desired_memory
                try:
                    self._write_metadata(ids)
                    self._set_tree_affinity(ids)
                except OSError as exc:
                    self.cpu, self.memory_mb = old_cpu, old_memory
                    self._write_metadata(old_ids)
                    with contextlib.suppress(OSError):
                        self._set_tree_affinity(old_ids)
                    raise AdmissionError(f"Cannot atomically update rebalance affinity: {exc}") from exc
        if desired_cpu != old_cpu or desired_memory != old_memory:
            self._adjustments.append({
                "at": time.time(), "cpu_from": old_cpu, "cpu_to": desired_cpu,
                "memory_mb_from": old_memory, "memory_mb_to": desired_memory,
                "observed_cpu_utilization": utilization, "observed_rss_mb": rss,
            })
            del self._adjustments[:-32]
        self._reset_rebalance_window(sample_stamp, cpu_seconds=sample_cpu)
        result = self.metrics()
        result["sample_window_sec"] = elapsed
        result["observed_cpu_delta_seconds"] = window_cpu
        result["observed_cpu_utilization"] = utilization
        return result

    def _current_cpu_ids(self) -> list[int]:
        if self._lease_path is None:
            return []
        try:
            return _read_json_locked(self._lease_path).get("cpu_ids", [])
        except AdmissionError:
            return []

    def resource_error(self) -> str:
        try:
            rss = process_tree_rss_mb(os.getpid())
        except AdmissionError as exc:
            return str(exc)
        if rss > self._requested_memory_mb:
            return f"Process-tree RSS {rss} MiB exceeds declared ceiling {self._requested_memory_mb} MiB"
        margin = max(64, int(math.ceil(rss * 0.25)))
        if rss + margin > self.memory_mb and not self.borrowed and self.fd >= 0:
            with self._metrics_lock:
                old_memory = self.memory_mb
                target = max(self.memory_mb, self._memory_target(rss, time.monotonic()))
                if target <= self.memory_mb:
                    return ""
                with self._allocation_lock():
                    ids = self._try_allocate_for(self.cpu, target, exclude_self=True, own_rss_mb=rss)
                    if ids is not None:
                        self.memory_mb = target
                        self._memory_growth_blocked = ""
                        self._write_metadata(ids)
                        self._adjustments.append({
                            "at": time.time(), "reason": "memory_growth",
                            "cpu_from": self.cpu, "cpu_to": self.cpu,
                            "memory_mb_from": old_memory, "memory_mb_to": target,
                            "observed_rss_mb": rss,
                        })
                        del self._adjustments[:-32]
                        return ""
            self._memory_growth_blocked = f"Target {target}MiB lacks atomic expansion capacity"
            if rss > self.memory_mb:
                return f"Process-tree RSS {rss} MiB exceeds lease budget {self.memory_mb} MiB; atomic expansion unavailable"
            # Missing headroom is not an existing breach; keep current allocation instead of killing work after denied pre-expansion.
            return ""
        if rss > self.memory_mb:
            return f"Process-tree RSS {rss} MiB exceeds lease budget {self.memory_mb} MiB"
        return ""

    def pass_fds(self) -> tuple[int, ...]:
        return () if self.fd < 0 else (self.fd,)

    def _wait_message(self) -> str:
        active = []
        try:
            active = self._active()
            available, swap, load, busy, nproc, busy_scope = self._resource_snapshot()
            affinity, effective_cpu = _effective_cpu_ids(self._capacity_affinity)
        except AdmissionError as exc:
            return f"Admission state unreliable; startup rejected: {exc}"
        active_cpu = sum(max(0, int(item.get("cpu", 0))) for item in active)
        observed_active = sum(max(0.0, float(item.get("observed_cpu_units", 0.0))) for item in active)
        external_busy = max(0.0, busy - observed_active)
        cpu_gap = max(0.0, self.cpu - max(0.0, effective_cpu - active_cpu - external_busy))
        reserved_hole = 0.0
        for item in active:
            rss = 0
            if os.path.isdir(f"/proc/{item['pid']}"):
                try:
                    rss = process_tree_rss_mb(item["pid"])
                except AdmissionError as exc:
                    return f"Admission state unreliable; startup rejected: {exc}"
            reserved_hole += max(0, int(item.get("memory_mb", 0)) - rss)
        memory_gap = max(0.0, self.memory_mb - max(0.0, available - self.ram_floor - reserved_hole))
        waited = max(0.0, time.monotonic() - self._queue_started) if self._queue_started else 0.0
        details = []
        io_active = [item for item in active if item.get("io_class") in {"read", "write"}]
        pressure_details = []
        memory_pressure = self._pressure.get("memory_pressure_full_avg10")
        io_pressure = self._pressure.get("io_pressure_full_avg10")
        if memory_pressure is not None and memory_pressure >= MEMORY_PRESSURE_BLOCK_PCT:
            pressure_details.append(f"memory PSI full avg10={memory_pressure:.1f}%")
        if io_pressure is not None and io_pressure >= IO_PRESSURE_BLOCK_PCT:
            pressure_details.append(f"io PSI full avg10={io_pressure:.1f}%")
        now = time.time()
        for item in active:
            age = max(0.0, now - float(item.get("start_time_epoch", now))) if "start_time_epoch" in item else 0.0
            details.append(f"pid={item['pid']}/label={item.get('label', '')}/elapsed={age:.1f}s")
        io_detail = (f"; I/O occupancy={io_active[0].get('io_class')}（managed-only stage slot）"
                     if io_active else "")
        pressure_detail = f"; pressure blocked={','.join(pressure_details)}" if pressure_details else ""
        return (f"Insufficient resources; waiting {waited:.1f}s; CPU deficit={cpu_gap:.2f} cores, RAM={memory_gap:.1f} MiB、"
                f"Swap={swap:.1f}%{io_detail}{pressure_detail}; active leases: {', '.join(details) or 'None'}")


@contextlib.contextmanager
def io_stage(
    state_dir: Path,
    io_class: str,
    *,
    timeout: float = 30.0,
    resource_reader: Optional[Callable[[], Any]] = None,
    label: str = "io-stage",
) -> Iterator[Admission]:
    """Reserve one managed read/write I/O stage slot in the shared pool.

    This is a coordination slot only; it does not claim disk bandwidth or
    control unrelated external processes. The stage requests no CPU units and
    preserves any parent admission affinity/environment contract.
    """
    if io_class not in {"read", "write"}:
        raise ValueError("io_class must be read/write")
    timeout = float(timeout)
    if not math.isfinite(timeout) or not 0 <= timeout <= 300:
        raise ValueError("I/O stage timeout must be within 0..300 seconds")
    lease = Admission(
        state_dir=state_dir, cpu=0, memory_mb=256, ram_floor=2048,
        resource_reader=resource_reader or _host_resources, label=label,
        io_class=io_class,
    )
    with lease.acquire(timeout=timeout):
        yield lease


@contextlib.contextmanager
def gpu_stage(
    state_dir: Path,
    gpu_ids: Iterable[int],
    vram_mb: int,
    *,
    timeout: float = 0.0,
    memory_mb: int = MEMORY_QUANTUM_MB,
    ram_floor: int = 0,
    resource_reader: Optional[Callable[[], Any]] = None,
    gpu_probe: Optional[Callable[[], Any]] = None,
    label: str = "gpu-stage",
) -> Iterator[Admission]:
    """Temporarily reserve GPU/VRAM for one computation stage.

    The stage uses the existing lease FD and admission lock, requests no CPU
    units, and accepts an injected probe for controlled callers. ``vram_mb`` is
    reserved per requested device. VRAM is a software reservation; the probe
    scope is named in the yielded lease state.
    """
    lease = Admission(
        state_dir=state_dir,
        cpu=0,
        memory_mb=memory_mb,
        ram_floor=ram_floor,
        resource_reader=resource_reader or _host_resources,
        label=label,
        gpu_ids=gpu_ids,
        vram_mb=vram_mb,
        gpu_probe=gpu_probe,
    )
    with lease.acquire(timeout=timeout):
        yield lease


__all__ = [
    "Admission", "AdmissionBusy", "AdmissionError", "process_tree_rss_mb",
    "MEMORY_QUANTUM_MB", "CPU_QUANTUM", "DEFAULT_RAM_FLOOR_MB",
    "quantize_memory_mb", "cpu_busy_units", "default_state_dir", "snapshot",
    "gpu_stage", "io_stage", "gpu_snapshot", "status_snapshot", "state_snapshot",
]
