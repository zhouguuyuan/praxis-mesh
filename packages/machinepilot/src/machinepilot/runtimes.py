"""只消费宿主提供的 JSON；外部命令是可信本地代码而非沙箱。"""
import json
import math
import os
import shutil
from pathlib import Path

from .config import ConfigError, fields, parse_json, validate_runtime
from .process import run_process


RESULT_FIELDS = {"output", "provider", "model", "usage", "cost_usd"}


def _result(reply):
    fields(reply, RESULT_FIELDS, {"output"})
    if not isinstance(reply["output"], dict):
        raise ConfigError("Runtime output 必须是 JSON 对象")
    for key in ("provider", "model"):
        if reply.get(key) is not None and not isinstance(reply[key], str):
            raise ConfigError(f"Runtime {key} 必须为字符串或 null")
    if reply.get("usage") is not None and not isinstance(reply["usage"], dict):
        raise ConfigError("Runtime usage 必须为对象或 null")
    cost = reply.get("cost_usd")
    if cost is not None and (type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0):
        raise ConfigError("Runtime cost_usd 必须为非负有限数字或 null")
    return {key: reply.get(key) for key in RESULT_FIELDS}


def run_runtime(runtime_config, request, workspace):
    validate_runtime(runtime_config)
    fields(request, {"task", "context", "output_schema"}, {"task", "context", "output_schema"})
    if not isinstance(request["task"], str) or not isinstance(request["context"], dict) or not isinstance(request["output_schema"], dict):
        raise ConfigError("Runtime 请求需要 task 字符串、context 对象和 output_schema 对象")
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
    env = dict(os.environ)
    for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_PARENT_SESSION"):
        env.pop(name, None)
    # 进程不持有原仓工具；模型网络请求仍可能外发，必须由调用者明确授权。
    if runtime_config["kind"] == "external":
        argv = list(runtime_config["argv"])
    else:
        executable = shutil.which("claude")
        if not executable:
            raise RuntimeError("未安装 Claude Code；可配置 external Runtime 或使用离线策略")
        argv = [executable, "-p", "--output-format", "json", "--json-schema",
                json.dumps(request["output_schema"], ensure_ascii=False), "--tools", "",
                "--disable-slash-commands", "--strict-mcp-config", "--mcp-config", "{}",
                "--safe-mode", "--no-session-persistence", "--permission-mode", "dontAsk"]
        if runtime_config.get("model"):
            argv += ["--model", runtime_config["model"]]
    result = run_process(argv, input_text=json.dumps(request, ensure_ascii=False, allow_nan=False),
                         cwd=workspace, env=env, timeout=runtime_config.get("timeout_seconds", 60),
                         max_output_bytes=runtime_config.get("max_output_bytes", 1024 * 1024))
    if result["returncode"]:
        # 不把外部程序可能输出的凭据或完整输入复制到终端和数据库。
        raise RuntimeError(f"Runtime 退出失败（{result['returncode']}），不重放；请检查所选程序与认证")
    try:
        envelope = parse_json(result["stdout"])
    except (ValueError, UnicodeError) as error:
        raise ConfigError("Runtime 未返回合法的单个 JSON 结果，不使用部分输出") from error
    if runtime_config["kind"] == "external":
        return _result(envelope)
    if not isinstance(envelope, dict) or envelope.get("subtype") != "success" or envelope.get("is_error") is not False:
        raise RuntimeError("Claude Code 未返回明确 success/is_error=false；不视为完成")
    if envelope.get("permission_denials"):
        raise RuntimeError("Claude Code 报告权限拒绝；不重放或切换模型")
    if "structured_output" not in envelope:
        raise RuntimeError("Claude Code 没有 structured_output；可能拒绝、超预算或未完成")
    # configured model 只表示请求，不冒充实际 served model。
    return _result({"output": envelope["structured_output"], "provider": envelope.get("provider"),
                    "model": envelope.get("model"), "usage": envelope.get("usage"),
                    "cost_usd": envelope.get("total_cost_usd")})
