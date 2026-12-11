import pytest

from praxismesh.runtime.receipts import classify_receipt


ACP = dict(status="success", protocol="acp", auth_method="oauth-personal", stop_reason="end_turn",
           process_cleanup="terminated", native_exit_code=-15, seatmux_exit_code=0)
CLAUDE = dict(type="result", subtype="success", is_error=False, permission_denials=[])


@pytest.mark.parametrize("receipt,code,status", [
    (ACP, 0, "succeeded"), ({**ACP, "process_cleanup": "exited", "native_exit_code": 0}, 0, "succeeded"),
    ({**ACP, "process_cleanup": "failed"}, 0, "failed"), ({**ACP, "native_exit_code": 0}, 0, "failed"),
    ({**ACP, "auth_method": None}, 0, "unknown"), ({**ACP, "stop_reason": "cancelled"}, 0, "unknown"),
    ({**ACP, "error": {"code": "permission_required"}}, 1, "blocked"),
    ({**ACP, "seatmux_exit_code": 1}, 0, "failed"), (ACP, 1, "failed"), (ACP, None, "unknown"),
    (CLAUDE, 0, "succeeded"), ({**CLAUDE, "permission_denials": ["Write"]}, 0, "blocked"),
    ({**CLAUDE, "is_error": True}, 0, "failed"), ({**CLAUDE, "is_error": None}, 0, "unknown"),
    ({**CLAUDE, "subtype": "error_max_turns"}, 0, "failed"),
    ({**CLAUDE, "native_exit_code": -15}, 0, "unknown"), (CLAUDE, -15, "failed"),
    (dict(status="success", native_exit_code=0), 0, "succeeded"),
    (dict(status="success", native_exit_code=-15), 0, "failed"), (dict(status="success"), 0, "unknown"),
    (dict(response="done"), 0, "unknown"), (dict(stop_reason="end_turn"), 0, "unknown"),
    (dict(status="failed"), 0, "failed"), ({}, 0, "unknown"),
    ({**CLAUDE, "error": {"code": "auth_required"}}, 0, "failed"),
    ({**CLAUDE, "protocol": "unknown"}, 0, "unknown"), (CLAUDE, False, "failed"),
])
def test_receipts(receipt, code, status):
    assert classify_receipt(receipt, code)["status"] == status
