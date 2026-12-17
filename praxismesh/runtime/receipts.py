"""解释已取得的原生收据，不把进程退出或轮次结束等同用户任务完成。"""
from __future__ import annotations


def classify_receipt(receipt: dict, process_exit_code: int | None) -> dict:
    def outcome(status, reason):
        return {"status": status, "reason": reason}

    if not isinstance(receipt, dict):
        return outcome("unknown", "没有结构化原生收据")
    error = receipt.get("error")
    error_code = error.get("code") if isinstance(error, dict) else None
    if receipt.get("permission_denials") or error_code in ("permission_required", "permission_denied"):
        return outcome("blocked", "原生权限未批准；禁止自动重放")
    if process_exit_code is None:
        return outcome("unknown", "外层进程退出码未知")
    if type(process_exit_code) is not int or process_exit_code != 0:
        return outcome("failed", "外层进程未正常退出")
    status = receipt.get("status")
    if error is not None or receipt.get("is_error") or status in ("error", "failed"):
        return outcome("failed", "原生收据包含错误或失败标记")
    if status is not None and not isinstance(status, str):
        return outcome("unknown", "原生收据状态字段无效")
    # 直接 CLI 的真实退出码已由外层观察；不要求其 JSON 再自报一次。
    # 包装器明确提供额外退出证据时，则不能把 null／bool／float 当整数零。
    seatmux_exit = receipt.get("seatmux_exit_code")
    if "seatmux_exit_code" in receipt:
        if type(seatmux_exit) is not int:
            return outcome("unknown", "SeatMux 退出码不是实际整数证据")
        if seatmux_exit != 0:
            return outcome("failed", "SeatMux 退出码非零")
    if receipt.get("protocol") == "dsh-headless":
        reason = receipt.get("reason")
        if (receipt.get("type") == "final" and isinstance(reason, dict) and reason.get("kind") == "completed"
                and isinstance(receipt.get("sessionId"), str) and receipt["sessionId"].strip()
                and isinstance(receipt.get("text"), str)):
            return outcome("succeeded", "dsh 原生轮次明确完成；用户任务仍需验收")
        return outcome("unknown", "dsh 缺少完整的原生完成证据")
    if receipt.get("protocol") == "acp":
        if status != "success" or receipt.get("auth_method") != "oauth-personal" or receipt.get("stop_reason") != "end_turn":
            return outcome("unknown", "ACP 成功收据证据不完整")
        cleanup, native = receipt.get("process_cleanup"), receipt.get("native_exit_code")
        if (cleanup == "exited" and type(native) is int and native == 0) or (cleanup == "terminated" and type(native) is int and native == -15):
            return outcome("succeeded", "SeatMux ACP 明确成功并完成受控回收；用户任务仍需验收")
        return outcome("failed", "ACP 进程回收未经证实或退出异常")
    if receipt.get("protocol"):
        return outcome("unknown", "尚无此协议的成功判定契约")
    if receipt.get("type") == "result":
        native = receipt.get("native_exit_code", 0)
        if receipt.get("subtype") == "success" and receipt.get("is_error") is False and type(native) is int and native == 0:
            return outcome("succeeded", "Claude 原生轮次明确成功；用户任务仍需验收")
        return outcome("failed" if receipt.get("subtype") not in (None, "success") else "unknown", "Claude 终态缺失或非成功")
    if receipt.get("status") == "success":
        native = receipt.get("native_exit_code")
        if type(native) is int and native == 0:
            return outcome("succeeded", "legacy 原生收据明确成功；用户任务仍需验收")
        return outcome("unknown" if native is None else "failed", "legacy 原生退出证据不完整或异常")
    return outcome("unknown", "进程退出、可见正文或 end_turn 不能单独证明成功")
