#!/usr/bin/env python3
"""汇总已执行实验的真实收据；本工具不调用模型，不推断缺失成本或成功。"""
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
        raise ValueError("每条收据必须是 JSON 对象")
    for field in ("variant", "task_id"):
        if not isinstance(record.get(field), str) or not record[field].strip():
            raise ValueError(f"缺少 {field}")
    if type(record.get("attempt")) is not int or record["attempt"] < 1:
        raise ValueError("attempt 必须是从 1 开始的整数")
    if record.get("goal_verified") not in (True, False, None) or type(record.get("goal_verified")) not in (bool, type(None)):
        raise ValueError("goal_verified 须为 true/false/null")
    if "goal_verified" not in record:
        raise ValueError("必须显式报告 goal_verified；未知使用 null")
    if record["goal_verified"] is True and not str(record.get("acceptance_evidence") or "").strip():
        raise ValueError("目标成功必须附 acceptance_evidence；不能只凭退出码")
    if not _number(record.get("elapsed_seconds")):
        raise ValueError("elapsed_seconds 必须是有限非负实测值")
    for field in ("cost_usd", "human_interventions"):
        value = record.get(field)
        if value is not None and not _number(value):
            raise ValueError(f"{field} 必须是有限非负值或 null")
    interventions = record.get("human_interventions")
    if interventions is not None and type(interventions) is not int:
        raise ValueError("human_interventions 须为整数或 null")
    exit_code = record.get("process_exit_code")
    if exit_code is not None and type(exit_code) is not int:
        raise ValueError("process_exit_code 须为整数或 null")
    return record


def summarize(records: list[dict]) -> dict:
    variants = defaultdict(list)
    seen = set()
    for item in records:
        row = validate(item)
        identity = (row["variant"], row["task_id"], row["attempt"])
        if identity in seen:
            raise ValueError(f"重复收据：{identity}")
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
        "interpretation": "仅汇总输入收据；没有运行基准、验证证据真实性或证明因果收益。耗时为所有尝试耗时之和，不是并行墙钟吞吐量。",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipts", type=Path, help="人工审阅过的 JSONL 实验收据")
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
                    raise ValueError(f"第 {number} 行不是有效 JSON") from exc
        print(json.dumps(summarize(records), ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, ValueError) as exc:
        parser.exit(2, f"无法汇总：{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
