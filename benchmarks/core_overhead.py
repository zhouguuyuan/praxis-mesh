#!/usr/bin/env python3
"""Bounded deterministic cold Core lifecycle overhead, without runtimes, models or networks."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import statistics
import sys
import time

if __name__ == "__main__":
    source = Path(__file__).resolve().parents[1]
    if (source / "praxismesh/sdk.py").is_file():
        sys.path.insert(0, str(source))


def _save(path, value):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)


def _produce(project):
    value = (project / "input.txt").read_text(encoding="utf-8").upper()
    (project / "answer.txt").write_text(value, encoding="utf-8")
    if (project / "answer.txt").read_bytes() != b"HELLO\n":
        raise ValueError("Actual deliverable failed byte-for-byte acceptance")
    return {"artifact": "answer.txt", "read_back_verified": True}


def run_core_overhead(output, *, batches=3, pairs=3, execute=False):
    """At most nine runs per group; failures retain completed rows/current artifacts without continuation or replay."""
    for name, value in (("batches", batches), ("pairs", pairs)):
        if type(value) is not int or not 1 <= value <= 3:
            raise ValueError(f"{name} must be an integer from 1 to 3")
    output = Path(output).expanduser().absolute()
    if output.exists() or output.is_symlink():
        raise ValueError("Output path must be new; existing experiments cannot be overwritten or resumed")
    plan = {"execute": bool(execute), "batches": batches, "pairs_per_batch": pairs,
            "planned_trials": 2 * batches * pairs, "model_calls": 0,
            "scope": "direct vs cold role-owned deterministic Core lifecycle",
            "includes": ["Platform open/migrate/close", "Workspace attach", "Task/Role/Agent/Appointment/Execution",
                         "program callback and artifact read-back", "explicit Task acceptance"],
            "excludes": ["Python import/startup", "fixture creation", "native Runtime", "model inference",
                         "map", "retrieval", "Git snapshot", "Web/API", "production workload"],
            "limits": "One host, tiny sequential matched pairs; not general performance or model benefit evidence"}
    if not execute:
        return plan

    # Load the platform only on explicit execution; configuration/fixtures never import implementations.
    from praxismesh.sdk import Platform

    output.mkdir(mode=0o700)
    _save(output / "plan.json", plan)
    rows = []
    current = None
    attempted = 0
    try:
        for batch in range(batches):
            for pair in range(pairs):
                modes = ("direct", "platform") if (batch + pair) % 2 == 0 else ("platform", "direct")
                for mode in modes:
                    current = {"batch": batch, "pair": pair, "mode": mode}
                    attempted += 1
                    trial = output / f"{batch}-{pair}-{mode}"
                    project = trial / "project"
                    project.mkdir(parents=True)
                    (project / "input.txt").write_bytes(b"hello\n")
                    started = time.perf_counter_ns()
                    state = None
                    if mode == "direct":
                        _produce(project)
                    else:
                        with Platform(trial / "state") as api:
                            workspace = api.workspaces.attach(project)
                            task = api.create_task(workspace.id, "Uppercase input.txt into answer.txt",
                                                   acceptance=["exact artifact"])
                            service = api.organization
                            role = service.get_role(task.owner_role_id)
                            agent = service.register(role.organization_id, workspace.id, "python")
                            appointment = service.acquire(agent.id, role.id)
                            execution = service.claim(appointment.id, appointment.token, task_id=task.id)
                            if execution is None:
                                raise RuntimeError("No valid Execution; program will not start")
                            run = api.program(task.id, "uppercase", lambda: _produce(project),
                                              execution_id=execution.id, token=appointment.token)
                            if run.status != "succeeded" or api.tasks.get(task.id).status != "awaiting_acceptance":
                                raise RuntimeError("Program failed or Task did not reach awaiting acceptance")
                            # Native/program success is not Task success; verify actual files before role-aware acceptance.
                            if (project / "answer.txt").read_bytes() != b"HELLO\n":
                                raise ValueError("Refuse acceptance of mismatched actual deliverables")
                            api.complete_task(task.id, {"exact artifact": "Host read back exact HELLO newline"})
                            state = api.tasks.get(task.id).status
                            if state != "done":
                                raise RuntimeError("Role Task acceptance is incomplete")
                    elapsed = (time.perf_counter_ns() - started) / 1e9
                    if (project / "answer.txt").read_bytes() != b"HELLO\n":
                        raise ValueError("Posttiming artifact verification failed")
                    row = {**current, "elapsed_seconds": elapsed, "artifact_verified": True, "task_state": state}
                    _save(trial / "result.json", row)
                    rows.append(row)
        summary = {}
        for mode in ("direct", "platform"):
            values = [row["elapsed_seconds"] for row in rows if row["mode"] == mode]
            summary[mode] = {"samples": len(values), "median_seconds": statistics.median(values),
                             "min_seconds": min(values), "max_seconds": max(values)}
        added = []
        for batch in range(batches):
            for pair in range(pairs):
                matched = {row["mode"]: row["elapsed_seconds"] for row in rows
                           if row["batch"] == batch and row["pair"] == pair}
                added.append(matched["platform"] - matched["direct"])
        report = {**plan, "status": "completed", "python": platform.python_version(),
                  "cpu_count": os.cpu_count(), "summary": summary,
                  "median_paired_added_seconds": statistics.median(added), "rows": rows}
        _save(output / "result.json", report)
        return report
    except BaseException as exc:
        _save(output / "failure.json", {"status": "failed", "trial": current, "completed_rows": rows,
                                       "error": {"type": type(exc).__name__, "message": str(exc)},
                                       "unrun_trials": plan["planned_trials"] - attempted})
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--batches", type=int, default=3)
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--execute", action="store_true", help="Execute offline deterministic fixtures only; no other permissions granted")
    args = parser.parse_args()
    report = run_core_overhead(args.output, batches=args.batches, pairs=args.pairs, execute=args.execute)
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
