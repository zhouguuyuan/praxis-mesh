#!/usr/bin/env python3
"""Summarize actual executed-experiment receipts without model calls or inferred missing costs/success."""
from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def validate(record: dict) -> dict:
    if not isinstance(record, dict):
        raise ValueError("Each receipt must be a JSON object")
    for field in ("variant", "task_id"):
        if not isinstance(record.get(field), str) or not record[field].strip():
            raise ValueError(f"Missing {field}")
    if type(record.get("attempt")) is not int or record["attempt"] < 1:
        raise ValueError("attempt must be an integer starting at1")
    if record.get("goal_verified") not in (True, False, None) or type(record.get("goal_verified")) not in (bool, type(None)):
        raise ValueError("goal_verified must be true/false/null")
    if "goal_verified" not in record:
        raise ValueError("Explicit goal_verified is required; use null for unknown")
    if record["goal_verified"] is True and not str(record.get("acceptance_evidence") or "").strip():
        raise ValueError("Verified goals require acceptance_evidence, not exit codes alone")
    if not _number(record.get("elapsed_seconds")):
        raise ValueError("elapsed_seconds must be a finite nonnegative measured value")
    for field in ("cost_usd", "human_interventions"):
        value = record.get(field)
        if value is not None and not _number(value):
            raise ValueError(f"{field} must be finite/nonnegative or null")
    interventions = record.get("human_interventions")
    if interventions is not None and type(interventions) is not int:
        raise ValueError("human_interventions must be an integer or null")
    exit_code = record.get("process_exit_code")
    if exit_code is not None and type(exit_code) is not int:
        raise ValueError("process_exit_code must be an integer or null")
    return record


def summarize(records: list[dict]) -> dict:
    variants = defaultdict(list)
    seen = set()
    for item in records:
        row = validate(item)
        identity = (row["variant"], row["task_id"], row["attempt"])
        if identity in seen:
            raise ValueError(f"Duplicate receipt: {identity}")
        seen.add(identity)
        variants[row["variant"]].append(row)
    results = {}
    for variant, attempts in sorted(variants.items()):
        tasks = defaultdict(list)
        for row in attempts:
            tasks[row["task_id"]].append(row)
        succeeded = unknown = repeated_failures = 0
        for rows in tasks.values():
            rows.sort(key=lambda row: row["attempt"])
            if any(row["goal_verified"] is True for row in rows):
                succeeded += 1
            elif rows[-1]["goal_verified"] is None:
                unknown += 1
            previous_failure = False
            for row in rows:
                if previous_failure and row["goal_verified"] is False:
                    repeated_failures += 1
                previous_failure = row["goal_verified"] is False
        costs_known = all(row.get("cost_usd") is not None for row in attempts)
        interventions_known = all(row.get("human_interventions") is not None for row in attempts)
        cost = sum(row["cost_usd"] for row in attempts) if costs_known else None
        elapsed = sum(row["elapsed_seconds"] for row in attempts)
        results[variant] = {
            "tasks": len(tasks), "attempts": len(attempts),
            "successful_tasks": succeeded, "unknown_tasks": unknown,
            "task_success_rate": succeeded / len(tasks) if not unknown else None,
            "total_cost_usd": cost,
            "cost_per_successful_task_usd": cost / succeeded if cost is not None and succeeded else None,
            "total_attempt_seconds": elapsed,
            "seconds_per_successful_task": elapsed / succeeded if succeeded else None,
            "human_interventions": sum(row["human_interventions"] for row in attempts) if interventions_known else None,
            "repeated_failure_count": repeated_failures,
            "repeated_failure_rate_per_attempt": repeated_failures / len(attempts),
            "nonzero_process_exits": sum(row.get("process_exit_code") not in (None, 0) for row in attempts),
            "cost_complete": costs_known,
        }
    return {
        "schema": "agentos.benchmark-summary/1", "variants": results,
        "interpretation": "Summarizes supplied receipts only; runs no benchmarks, authenticates no evidence and proves no causal benefit. Elapsed time sums all attempts, not parallel wall-clock throughput.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipts", type=Path, help="Human-reviewed JSONL experiment receipts")
    args = parser.parse_args(argv)
    try:
        records = []
        with args.receipts.open(encoding="utf-8") as file:
            for number, line in enumerate(file, 1):
                if not line.strip():
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    raise ValueError(f"Line {number} is not valid JSON") from exc
        print(json.dumps(summarize(records), ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, ValueError) as exc:
        parser.exit(2, f"Cannot summarize: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
