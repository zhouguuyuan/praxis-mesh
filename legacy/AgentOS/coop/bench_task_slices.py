"""Local multi-process benchmark for task-slice communication isolation.

This benchmark is deliberately non-LLM and does not use native Team support.  It
starts two Python processes for each of two slices, runs the same deterministic
work/review/acceptance exchange against a controlled free-mail baseline and
against the real ``SliceRegistry`` + module-level communication API, then writes
an auditable JSON report.

Both modes use the real module-level communication file transport.  The
baseline is a controlled policy ablation: each spawned worker patches only its
imported communication module's authorization helpers to allow registered
endpoints to exchange messages.  It does not change source files or the real
registry implementation.  The isolated run leaves the authorization policy
intact and calls ``send_message/list_messages/mark_as_read`` directly.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing as mp
import os
import queue
import shutil
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# 独立脚本和 spawn 子进程都从本代码的固定父目录解析包，不依赖调用方 PYTHONPATH。
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from AgentOS.coop import communication
from AgentOS.coop.task_slices import SliceRegistry
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.task_slice_benchmark/1"
DEFAULT_OUTPUT = str(Path(__file__).resolve().parents[2] / ".agentos" / "evidence" / "task-slice-benchmark")
DEFAULT_TIMEOUT = 20.0
SLICE_IDS = ("fundrate", "start")
WORKERS = {
    "fundrate-1": ("fundrate", "fundrate-2", "start-2", True),
    "fundrate-2": ("fundrate", "fundrate-1", "start-2", False),
    "start-1": ("start", "start-2", "fundrate-2", True),
    "start-2": ("start", "start-1", "fundrate-2", False),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _work_digest(slice_id: str) -> str:
    """Return the fixed result of one small, non-business work unit."""
    payload = f"task-slice-benchmark|{slice_id}|work-0001|v1".encode()
    return hashlib.sha256(payload).hexdigest()


def _event(events: Any, **payload: Any) -> None:
    payload.setdefault("at", _now())
    payload["pid"] = os.getpid()
    payload["ppid"] = os.getppid()
    try:
        events.put(payload)
    except (BrokenPipeError, EOFError, OSError):
        pass


def _patch_baseline_policy() -> None:
    """Disable only authorization in this spawned process for the baseline."""
    def allow_any(snapshot: dict[str, Any], sender: str, recipient: str) -> str:
        return snapshot[sender]["task_slice_id"]

    def authorize_any(registry: Any, record: dict[str, Any], requester: str) -> None:
        del registry, record, requester

    communication._authorize_pair = allow_any
    communication._authorize_record = authorize_any


def _send(root: str, sender: str, recipient: str, subject: str,
          body: dict[str, Any]) -> dict[str, Any]:
    return communication.send_message(
        from_agent=sender,
        to_agent=recipient,
        subject=subject,
        body=body,
        root=root,
    )


def _receive(root: str, worker_id: str, subject: str, deadline: float,
             pending: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], float]:
    """Receive one subject without dropping other unread messages."""
    started = time.monotonic()
    while True:
        for message_id, message in list(pending.items()):
            if message.get("subject") != subject:
                continue
            pending.pop(message_id)
            communication.mark_as_read(message_id, requester=worker_id, root=root)
            return message, time.monotonic() - started
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"timed out waiting for {subject} as {worker_id}")
        messages = communication.list_messages(
            requester=worker_id,
            to_agent=worker_id,
            unread_only=True,
            root=root,
        )
        for message in messages:
            message_id = message.get("message_id")
            if isinstance(message_id, str):
                pending.setdefault(message_id, message)
        time.sleep(min(0.01, remaining))


def _worker_entry(mode: str, root: str, worker_id: str, events: Any,
                  timeout: float) -> None:
    slice_id, peer_id, cross_peer_id, owner = WORKERS[worker_id]
    started = time.monotonic()
    _event(events, event="process_started", phase="workload", worker_id=worker_id,
           slice_id=slice_id, role="owner" if owner else "reviewer")
    try:
        if mode == "baseline":
            _patch_baseline_policy()
        registry = SliceRegistry(os.path.join(root, "coop", "task_slices.json"))
        binding = registry.resolve(worker_id)
        if binding["task_slice_id"] != slice_id:
            raise AssertionError(f"wrong persisted slice for {worker_id}: {binding}")
        deadline = time.monotonic() + timeout
        digest = _work_digest(slice_id)
        wait_seconds = 0.0
        pending: dict[str, dict[str, Any]] = {}

        if owner:
            work = _send(root, worker_id, peer_id, "WORK",
                          {"slice": slice_id, "digest": digest, "unit": "work-0001"})
            _event(events, event="message_sent", worker_id=worker_id,
                   recipient=peer_id, subject="WORK", cross_slice=False,
                   accepted=True, message_id=work.get("message_id"))
            if registry.allow(worker_id, cross_peer_id):
                raise AssertionError("cross probe endpoint unexpectedly shares a slice")
            try:
                cross = _send(root, worker_id, cross_peer_id,
                              "CROSS_PROBE", {"slice": slice_id, "probe": True})
            except AgentOSError as exc:
                if mode != "isolated":
                    raise
                _event(events, event="cross_denied", worker_id=worker_id,
                       recipient=cross_peer_id, error_type=type(exc).__name__,
                       detail=str(exc))
            else:
                _event(events, event="message_sent", worker_id=worker_id,
                       recipient=cross_peer_id, subject="CROSS_PROBE",
                       cross_slice=True, accepted=True,
                       message_id=cross.get("message_id"))

            review, waited = _receive(root, worker_id, "REVIEW", deadline, pending)
            wait_seconds += waited
            if review.get("body", {}).get("digest") != digest:
                raise AssertionError("review digest mismatch")
            _event(events, event="message_received", worker_id=worker_id,
                   sender=review.get("from_agent"), subject="REVIEW",
                   cross_slice=False, accepted=True)
            accepted = _send(root, worker_id, peer_id, "ACCEPT",
                             {"slice": slice_id, "digest": digest, "accepted": True})
            _event(events, event="message_sent", worker_id=worker_id,
                   recipient=peer_id, subject="ACCEPT", cross_slice=False,
                   accepted=True, message_id=accepted.get("message_id"))
            ack, waited = _receive(root, worker_id, "ACK", deadline, pending)
            wait_seconds += waited
            if ack.get("body", {}).get("digest") != digest:
                raise AssertionError("acceptance digest mismatch")
            _event(events, event="message_received", worker_id=worker_id,
                   sender=ack.get("from_agent"), subject="ACK",
                   cross_slice=False, accepted=True)
            _event(events, event="work_completed", worker_id=worker_id,
                   slice_id=slice_id, work_units=1, review_units=1,
                   acceptance_units=1, wait_seconds=wait_seconds)
        else:
            work, waited = _receive(root, worker_id, "WORK", deadline, pending)
            wait_seconds += waited
            if work.get("body", {}).get("digest") != digest:
                raise AssertionError("work digest mismatch")
            _event(events, event="message_received", worker_id=worker_id,
                   sender=work.get("from_agent"), subject="WORK",
                   cross_slice=False, accepted=True)
            review = _send(root, worker_id, peer_id, "REVIEW",
                            {"slice": slice_id, "digest": digest, "reviewed": True})
            _event(events, event="message_sent", worker_id=worker_id,
                   recipient=peer_id, subject="REVIEW", cross_slice=False,
                   accepted=True, message_id=review.get("message_id"))
            accepted, waited = _receive(root, worker_id, "ACCEPT", deadline, pending)
            wait_seconds += waited
            if not accepted.get("body", {}).get("accepted"):
                raise AssertionError("acceptance was not true")
            _event(events, event="message_received", worker_id=worker_id,
                   sender=accepted.get("from_agent"), subject="ACCEPT",
                   cross_slice=False, accepted=True)
            ack = _send(root, worker_id, peer_id, "ACK",
                         {"slice": slice_id, "digest": digest, "acknowledged": True})
            _event(events, event="message_sent", worker_id=worker_id,
                   recipient=peer_id, subject="ACK", cross_slice=False,
                   accepted=True, message_id=ack.get("message_id"))
            if mode == "baseline":
                cross, waited = _receive(root, worker_id, "CROSS_PROBE", deadline, pending)
                wait_seconds += waited
                if cross.get("body", {}).get("probe") is not True:
                    raise AssertionError("cross probe body mismatch")
                _event(events, event="message_received", worker_id=worker_id,
                       sender=cross.get("from_agent"), subject="CROSS_PROBE",
                       cross_slice=True, accepted=True)
            _event(events, event="work_completed", worker_id=worker_id,
                   slice_id=slice_id, work_units=0, review_units=1,
                   acceptance_units=1, wait_seconds=wait_seconds)
        _event(events, event="process_finished", phase="workload", worker_id=worker_id,
               slice_id=slice_id, duration_seconds=time.monotonic() - started)
    except BaseException as exc:
        _event(events, event="worker_error", phase="workload", worker_id=worker_id,
               slice_id=slice_id, error_type=type(exc).__name__, detail=str(exc),
               traceback=traceback.format_exc(limit=5))
        raise


def _restart_entry(mode: str, root: str, worker_id: str, peer_id: str,
                   events: Any, timeout: float) -> None:
    started = time.monotonic()
    slice_id = WORKERS[worker_id][0]
    _event(events, event="process_started", phase="restart", worker_id=worker_id,
           slice_id=slice_id, role="restarted")
    try:
        if mode == "baseline":
            _patch_baseline_policy()
        registry = SliceRegistry(os.path.join(root, "coop", "task_slices.json"))
        binding = registry.resolve(worker_id)
        if binding["session_id"] != worker_id or binding["task_slice_id"] != slice_id:
            raise AssertionError(f"restart changed identity for {worker_id}: {binding}")
        message = _send(root, worker_id, peer_id, "RESTART_CHECK",
                        {"slice": slice_id, "session_id": worker_id})
        _event(events, event="restart_identity_verified", phase="restart",
               worker_id=worker_id, slice_id=slice_id, peer_id=peer_id,
               resolved_session_id=binding["session_id"],
               resolved_slice_id=binding["task_slice_id"],
               message_id=message.get("message_id"), accepted=True)
        _event(events, event="process_finished", phase="restart", worker_id=worker_id,
               slice_id=slice_id, duration_seconds=time.monotonic() - started)
    except BaseException as exc:
        _event(events, event="worker_error", phase="restart", worker_id=worker_id,
               slice_id=slice_id, error_type=type(exc).__name__, detail=str(exc),
               traceback=traceback.format_exc(limit=5))
        raise


def _drain_restart(root: str, worker_id: str) -> bool:
    messages = communication.list_messages(
        requester=worker_id, to_agent=worker_id, unread_only=True, root=root
    )
    matches = [m for m in messages if m.get("subject") == "RESTART_CHECK"]
    for message in matches:
        communication.mark_as_read(message["message_id"], requester=worker_id, root=root)
    return bool(matches)


def _collect_events(events: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    while True:
        try:
            result.append(events.get_nowait())
        except queue.Empty:
            return result


def _join_processes(processes: list[mp.Process], timeout: float) -> tuple[bool, list[int], list[int]]:
    deadline = time.monotonic() + timeout
    for process in processes:
        remaining = max(0.0, deadline - time.monotonic())
        process.join(remaining)
    alive = [process for process in processes if process.is_alive()]
    terminated: list[int] = []
    killed: list[int] = []
    for process in alive:
        terminated.append(process.pid or -1)
        process.terminate()
    for process in alive:
        process.join(1.0)
    still_alive = [process for process in alive if process.is_alive()]
    for process in still_alive:
        killed.append(process.pid or -1)
        process.kill()
    for process in still_alive:
        process.join(1.0)
    return bool(alive), terminated, killed


def _summarize_mode(mode: str, events: list[dict[str, Any]], processes: list[mp.Process],
                    restart_processes: list[mp.Process], timed_out: bool,
                    terminated_pids: list[int], killed_pids: list[int], wall_seconds: float,
                    restart_results: list[bool], cleanup: dict[str, Any]) -> dict[str, Any]:
    sent = [e for e in events if e.get("event") == "message_sent" and e.get("accepted")]
    received = [e for e in events if e.get("event") == "message_received" and e.get("accepted")]
    cross_success = [e for e in sent if e.get("cross_slice")]
    cross_denied = [e for e in events if e.get("event") == "cross_denied"]
    same_failures = [e for e in events if e.get("event") == "worker_error"]
    completed = [e for e in events if e.get("event") == "work_completed"]
    wait_seconds = sum(float(e.get("wait_seconds", 0.0)) for e in completed)
    all_processes = processes + restart_processes
    process_evidence = []
    for process in all_processes:
        process_evidence.append({
            "pid": process.pid,
            "exitcode": process.exitcode,
            "alive_after_join": process.is_alive(),
            "phase": "restart" if process in restart_processes else "workload",
        })
    starts = [e for e in events if e.get("event") == "process_started"]
    for event in starts:
        process_evidence.append({
            "pid": event.get("pid"), "ppid": event.get("ppid"),
            "worker_id": event.get("worker_id"), "phase": event.get("phase"),
            "started_at": event.get("at"), "role": event.get("role"),
        })
    # 只计最终验收完成的工作产物，不把复核和消息各算一次交付。
    completion_units = sum(int(e.get("work_units", 0)) for e in completed)
    valid = (
        len(processes) == 4 and len(restart_processes) == 2
        and len(completed) == 4 and completion_units == 2
        and len(restart_results) == 2 and all(restart_results)
        and not same_failures and all(p.exitcode == 0 for p in all_processes)
        and len(cross_success) == (2 if mode == "baseline" else 0)
        and len(cross_denied) == (0 if mode == "baseline" else 2)
    )
    return {
        "mode": mode,
        "status": "TIMEOUT" if timed_out else ("PASSED" if valid else "FAILED"),
        "wall_seconds": round(wall_seconds, 6),
        "actual_wait_seconds": round(wait_seconds, 6),
        "completion_units": completion_units,
        "completion_units_per_second": round(completion_units / wall_seconds, 6) if wall_seconds else 0.0,
        "total_messages": len(sent),
        "total_received": len(received),
        "total_message_attempts": len(sent) + len(cross_denied),
        "cross_slice_success": len(cross_success),
        "cross_slice_denied": len(cross_denied),
        "false_denials": sum(e.get("error_type") == "AgentOSError" for e in same_failures),
        "same_slice_failures": len(same_failures),
        "restart_identity": {
            "attempted": len(restart_results),
            "verified": sum(restart_results),
            "all_verified": bool(restart_results) and all(restart_results),
        },
        "communication_tokens": {
            "status": "unknown",
            "value": None,
            "reason": "Non-LLM local benchmark; no token accounting is applicable and none was estimated.",
        },
        "process_count": len(processes),
        "restart_process_count": len(restart_processes),
        "process_evidence": process_evidence,
        "timed_out": timed_out,
        "terminated_pids": terminated_pids,
        "killed_pids": killed_pids,
        "cleanup": cleanup,
    }


def _run_mode(mode: str, timeout: float) -> dict[str, Any]:
    started = time.monotonic()
    events = mp.get_context("spawn").Queue()
    processes: list[mp.Process] = []
    restart_processes: list[mp.Process] = []
    terminated_pids: list[int] = []
    killed_pids: list[int] = []
    restart_results: list[bool] = []
    scratch_root = Path(__file__).resolve().parents[2] / "tmp"
    scratch_root.mkdir(exist_ok=True)
    state_dir = tempfile.mkdtemp(prefix=f"agentos-task-slice-{mode}-", dir=scratch_root)
    cleanup: dict[str, Any] = {"state_dir": state_dir, "state_dir_removed": False}
    try:
        os.makedirs(os.path.join(state_dir, "coop"), exist_ok=True)
        registry = SliceRegistry(os.path.join(state_dir, "coop", "task_slices.json"))
        for worker_id, (slice_id, _peer, _cross_peer, coordinator) in WORKERS.items():
            registry.bind(worker_id, slice_id, coordinator=coordinator)
        contract = {
            "same_slice": all(registry.allow(a, b) for a, b in (
                ("fundrate-1", "fundrate-2"), ("start-1", "start-2"))),
            "cross_slice_forward": not registry.allow("fundrate-1", "start-1"),
            "cross_slice_reverse": not registry.allow("start-1", "fundrate-1"),
        }
        if not all(contract.values()):
            raise AssertionError(f"task-slice registry contract failed: {contract}")
        context = mp.get_context("spawn")
        for worker_id, (slice_id, _peer, _cross_peer, _coordinator) in WORKERS.items():
            process = context.Process(
                target=_worker_entry,
                args=(mode, state_dir, worker_id, events, timeout),
                name=f"task-slice-{mode}-{worker_id}",
            )
            process.start()
            processes.append(process)
        timed_out, terminated, killed = _join_processes(processes, timeout)
        terminated_pids.extend(terminated)
        killed_pids.extend(killed)
        events_list = _collect_events(events)
        # One replacement process per slice reuses the original identity after the
        # workload.  Its message is consumed by the original peer in the parent.
        for worker_id, peer_id in (("fundrate-1", "fundrate-2"), ("start-1", "start-2")):
            process = context.Process(
                target=_restart_entry,
                args=(mode, state_dir, worker_id, peer_id, events, timeout),
                name=f"task-slice-{mode}-restart-{worker_id}",
            )
            process.start()
            restart_processes.append(process)
        restart_timed_out, terminated, killed = _join_processes(restart_processes, timeout)
        timed_out = timed_out or restart_timed_out
        terminated_pids.extend(terminated)
        killed_pids.extend(killed)
        time.sleep(0.02)
        events_list.extend(_collect_events(events))
        for worker_id in ("fundrate-2", "start-2"):
            try:
                restart_results.append(_drain_restart(state_dir, worker_id))
            except Exception:
                restart_results.append(False)
        events_list.extend(_collect_events(events))
        report = _summarize_mode(
            mode, events_list, processes, restart_processes, timed_out,
            terminated_pids, killed_pids, time.monotonic() - started,
            restart_results, cleanup,
        )
        report["registry_contract"] = contract
        report["worker_ids"] = list(WORKERS)
    finally:
        # 失败路径也回收本轮子进程；不吞掉状态清理或证据写入错误。
        _join_processes(processes + restart_processes, 0)
        events.close()
        events.join_thread()
        shutil.rmtree(state_dir)
        cleanup["state_dir_removed"] = not os.path.exists(state_dir)
    report["cleanup"] = cleanup
    return report


def _output_path(value: str) -> Path:
    path = Path(value)
    if path.suffix.lower() == ".json" or (path.exists() and path.is_file()):
        return path
    if value.endswith(os.sep) or (path.exists() and path.is_dir()):
        return path / "task_slice_benchmark.json"
    # A suffix-less --output is a valid exact evidence path, including the
    # deployment path requested by the benchmark contract.
    return path


def _build_report(mode_results: dict[str, dict[str, Any]], command: list[str],
                  timeout: float, seed: int | None, order: list[str]) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "benchmark": "task-slice-isolation",
        "implementation": "local Python multiprocessing; non-LLM; non-native-Team",
        "source_sha256": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (Path(__file__), Path(communication.__file__),
                         Path(sys.modules[SliceRegistry.__module__].__file__))
        },
        "command": command,
        "python": sys.executable,
        "parameters": {"timeout_seconds": timeout, "seed": seed},
        "execution_order": order,
        "randomization": {
            "used": False,
            "seed": seed,
            "limitation": "Modes run once in the recorded order; wall-time comparison is subject to order and host-load bias. Repeat with --order isolated,baseline for the reverse-order check.",
        },
        "modes": mode_results,
        "comparison": {
            "cross_slice_success": {name: result.get("cross_slice_success") for name, result in mode_results.items()},
            "total_messages": {name: result.get("total_messages") for name, result in mode_results.items()},
            "actual_wait_seconds": {name: result.get("actual_wait_seconds") for name, result in mode_results.items()},
            "completion_units_per_second": {name: result.get("completion_units_per_second") for name, result in mode_results.items()},
            "false_denials": {name: result.get("false_denials") for name, result in mode_results.items()},
        },
        "limitations": [
            "Both modes use the same file transport; baseline disables authorization only inside temporary spawned workers, not historical production.",
            "Only one deterministic work/review/acceptance unit is run per slice; no real business code or external API is called.",
            "communication_tokens is explicitly unknown and is not estimated.",
            "This tests single-host communication policy, not OS confinement, native Team behavior or distributed-host guarantees.",
        ],
        "created_at": _now(),
    }


def run_benchmark(*, output: str = DEFAULT_OUTPUT, timeout: float = DEFAULT_TIMEOUT,
                  seed: int | None = 0, order: tuple[str, str] = ("baseline", "isolated"),
                  command: list[str] | None = None) -> Path:
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    if set(order) != {"baseline", "isolated"} or len(order) != 2:
        raise ValueError("order must contain baseline and isolated exactly once")
    results: dict[str, dict[str, Any]] = {}
    for mode in order:
        results[mode] = _run_mode(mode, timeout)
    report = _build_report(results, command or [sys.executable, *sys.argv], timeout, seed, list(order))
    destination = _output_path(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, destination)
    return destination


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=DEFAULT_OUTPUT,
                        help="JSON file or directory for evidence (default: %(default)s)")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help="Per-mode and restart join timeout in seconds")
    parser.add_argument("--seed", type=int, default=0,
                        help="Recorded reproducibility seed; no random order is applied")
    parser.add_argument("--order", choices=("baseline,isolated", "isolated,baseline"),
                        default="baseline,isolated", help="Recorded execution order")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        destination = run_benchmark(
            output=args.output,
            timeout=args.timeout,
            seed=args.seed,
            order=tuple(args.order.split(",")),
            command=[sys.executable, Path(__file__).as_posix(), *(argv or sys.argv[1:])],
        )
    except Exception as exc:
        print(f"benchmark failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(destination)
    report = json.loads(destination.read_text(encoding="utf-8"))
    return 0 if all(mode["status"] == "PASSED" for mode in report["modes"].values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
