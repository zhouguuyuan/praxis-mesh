from pathlib import Path
import importlib.util

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("benchmark_summary", ROOT / "benchmarks/summarize.py")
metrics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(metrics)


def receipt(attempt=1, success=True, cost=1, **kwargs):
    return {"variant": "baseline", "task_id": "case-1", "attempt": attempt,
            "goal_verified": success, "acceptance_evidence": "fixture:assertions",
            "elapsed_seconds": 2, "cost_usd": cost, "human_interventions": 0,
            "process_exit_code": 0, **kwargs}


def result(rows):
    return metrics.summarize(rows)["variants"]["baseline"]


def test_failed_attempts_count_toward_cost_and_time():
    value = result([receipt(1, False, 2), receipt(2, True, 3)])
    assert value["task_success_rate"] == 1
    assert value["cost_per_successful_task_usd"] == 5
    assert value["seconds_per_successful_task"] == 4


def test_missing_cost_is_not_zero():
    value = result([receipt(cost=None)])
    assert value["total_cost_usd"] is None
    assert value["cost_per_successful_task_usd"] is None
    assert value["cost_complete"] is False
    assert result([receipt(cost=0)])["total_cost_usd"] == 0


def test_success_requires_independent_evidence():
    with pytest.raises(ValueError, match="acceptance_evidence"):
        result([receipt(acceptance_evidence="")])
    value = result([receipt(success=False, process_exit_code=0)])
    assert value["successful_tasks"] == 0
    assert value["cost_per_successful_task_usd"] is None


def test_exit_code_does_not_override_verified_goal():
    value = result([receipt(process_exit_code=1)])
    assert value["successful_tasks"] == 1
    assert value["nonzero_process_exits"] == 1


def test_unknown_outcome_is_not_reported_as_failed_or_complete_rate():
    value = result([receipt(success=None)])
    assert value["unknown_tasks"] == 1
    assert value["task_success_rate"] is None


def test_repeated_failure_is_explicitly_per_attempt():
    value = result([receipt(1, False), receipt(2, False), receipt(3, True)])
    assert value["repeated_failure_count"] == 1
    assert value["repeated_failure_rate_per_attempt"] == pytest.approx(1 / 3)


def test_missing_intervention_data_is_unknown():
    assert result([receipt(human_interventions=None)])["human_interventions"] is None


@pytest.mark.parametrize("kwargs", [
    {"elapsed_seconds": True}, {"elapsed_seconds": float("inf")},
    {"cost_usd": -1}, {"cost_usd": float("nan")},
    {"human_interventions": 0.5}, {"goal_verified": 1},
])
def test_invalid_scientific_values_rejected(kwargs):
    with pytest.raises(ValueError):
        result([receipt(**kwargs)])


def test_duplicate_receipt_is_not_double_counted():
    with pytest.raises(ValueError, match="Duplicate receipt"):
        result([receipt(), receipt()])
