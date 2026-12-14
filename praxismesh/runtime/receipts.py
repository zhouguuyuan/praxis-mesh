"""Interpret acquired native receipts without equating process/turn completion with user acceptance."""
from __future__ import annotations


def classify_receipt(receipt: dict, process_exit_code: int | None) -> dict:
    def outcome(status, reason):
        return {"status": status, "reason": reason}

    if not isinstance(receipt, dict):
        return outcome("unknown", "No structured native receipt")
    error = receipt.get("error")
    error_code = error.get("code") if isinstance(error, dict) else None
    if receipt.get("permission_denials") or error_code in ("permission_required", "permission_denied"):
        return outcome("blocked", "Native permission not approved; automatic replay forbidden")
    if process_exit_code is None:
        return outcome("unknown", "Outer process exit code unknown")
    if type(process_exit_code) is not int or process_exit_code != 0:
        return outcome("failed", "Outer process did not exit normally")
    status = receipt.get("status")
    if error is not None or receipt.get("is_error") or status in ("error", "failed"):
        return outcome("failed", "Native receipt contains an error or failure marker")
    if status is not None and not isinstance(status, str):
        return outcome("unknown", "Invalid native receipt status field")
    # The outer observer already records direct CLI exit; JSON need not report it again.
    # Explicit wrapper exit evidence must not treat null/bool/float as integer zero.
    seatmux_exit = receipt.get("seatmux_exit_code")
    if "seatmux_exit_code" in receipt:
        if type(seatmux_exit) is not int:
            return outcome("unknown", "SeatMux exit code is not actual integer evidence")
        if seatmux_exit != 0:
            return outcome("failed", "SeatMux exit code is nonzero")
    if receipt.get("protocol") == "acp":
        if status != "success" or receipt.get("auth_method") != "oauth-personal" or receipt.get("stop_reason") != "end_turn":
            return outcome("unknown", "Incomplete ACP success receipt evidence")
        cleanup, native = receipt.get("process_cleanup"), receipt.get("native_exit_code")
        if (cleanup == "exited" and type(native) is int and native == 0) or (cleanup == "terminated" and type(native) is int and native == -15):
            return outcome("succeeded", "SeatMux ACP explicitly succeeded with controlled cleanup; user acceptance remains separate")
        return outcome("failed", "ACP process cleanup unconfirmed or exit abnormal")
    if receipt.get("protocol"):
        return outcome("unknown", "No success-classification contract for this protocol")
    if receipt.get("type") == "result":
        native = receipt.get("native_exit_code", 0)
        if receipt.get("subtype") == "success" and receipt.get("is_error") is False and type(native) is int and native == 0:
            return outcome("succeeded", "Claude native turn explicitly succeeded; user acceptance remains separate")
        return outcome("failed" if receipt.get("subtype") not in (None, "success") else "unknown", "Claude terminal state missing or unsuccessful")
    if receipt.get("status") == "success":
        native = receipt.get("native_exit_code")
        if type(native) is int and native == 0:
            return outcome("succeeded", "legacy native receipt explicitly succeeded; user acceptance remains separate")
        return outcome("unknown" if native is None else "failed", "legacy native exit evidence incomplete or abnormal")
    return outcome("unknown", "Process exit, visible text or end_turn alone cannot establish success")
