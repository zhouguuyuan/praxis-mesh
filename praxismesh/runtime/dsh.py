"""DeepSeek Harness 的本机 headless JSONL 适配器。"""
import json
from pathlib import Path
import shutil

from .process import ProcessRuntime, RuntimeEvent, RuntimeRequest


def _headless_cli(executable: str) -> str | None:
    # 同名的 Distributed Shell 也叫 dsh。发现时只核对 npm 入口，不运行候选程序。
    candidate = shutil.which(executable)
    if not candidate:
        return None
    try:
        entry = Path(candidate).resolve(strict=True)
        if entry.name != "bin.js" or entry.parent.name != "lib":
            return None
        manifest = entry.parent.parent / "package.json"
        if not manifest.is_file():
            return None
        with manifest.open("rb") as stream:
            package = json.loads(stream.read(65536))
    except (OSError, ValueError, RuntimeError, RecursionError):
        return None
    if (isinstance(package, dict) and package.get("name") == "@deepseek-ai/dsh"
            and isinstance(package.get("bin"), dict) and package["bin"].get("dsh") == "lib/bin.js"):
        return str(entry)
    return None


class DshRuntime(ProcessRuntime):
    name = "dsh"
    executable = "dsh"
    supports_resume = True

    def capabilities(self) -> dict:
        installed = _headless_cli(self.executable) is not None
        return super().capabilities() | {
            "installed": installed,
            "provider_status": "unverified",
            "model_selection": "native-only",
            "detail": ("DeepSeek Harness headless；沿用原生权限和模型，不自动批准"
                       if installed else "未识别到 @deepseek-ai/dsh 的 npm 入口"),
        }

    def command(self, request: RuntimeRequest) -> list[str]:
        if request.model is not None:
            raise ValueError("dsh headless 不支持指定模型，请使用原生配置并留空 model")
        if self.environment is not None and self.environment.name not in ("local", "worktree"):
            raise NotImplementedError("dsh 仅支持本机或 Worktree 执行")
        entry = _headless_cli(self.executable)
        if not entry:
            raise FileNotFoundError("未识别到 DeepSeek Harness，请检查本机的 @deepseek-ai/dsh")
        command = [entry, "headless", "--json"]
        if request.session_id:
            command.extend(["--session-id", request.session_id])
        return [*command, "-"]

    def session(self, record: dict) -> str | None:
        value = record.get("sessionId")
        if record.get("type") in ("session", "final") and isinstance(value, str) and value:
            return value
        return None

    def normalize(self, record: dict) -> list[RuntimeEvent]:
        kind = record.get("type")
        if kind == "tool_call":
            return [RuntimeEvent("tool.started", record)]
        if kind == "tool_result":
            return [RuntimeEvent("tool.finished", record)]
        if kind == "status" and record.get("phase") == "step_end" and isinstance(record.get("usage"), dict):
            return [RuntimeEvent("usage.updated", {"usage": record["usage"]})]
        if kind != "final":
            return []
        # text 事件可能重复最终答案，只有 final 是完整正文。
        reason = record.get("reason")
        receipt = {**record, "protocol": "dsh-headless", "response": record.get("text")}
        if isinstance(reason, dict) and reason.get("kind") == "error":
            receipt["error"] = reason.get("error") or {"message": "dsh 原生执行失败"}
        events = []
        if isinstance(record.get("text"), str) and record["text"]:
            events.append(RuntimeEvent("agent.message", {"text": record["text"]}))
        events.append(RuntimeEvent("agent.turn_ended", receipt))
        return events
