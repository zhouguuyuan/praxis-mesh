"""AgentOS 2.0 自治协作运行器与双规格联合调度执行引擎。

负责：
- 隔离环境与 Settings 自动生成（subordinate / superior 分离）
- Claude Code Headless 进程派发（继承平台权限，不使用 --bare / bypassPermissions）
- 从独占写域派生 Edit(//绝对路径) 与精确 Bash 验证规则，经 --allowedTools 追加；
  平台/Hook 的 deny 始终优先，裸 Bash 不代表全局授权
- 每任务 fresh CLI session，仅注入明确目标、独占写域、契约与验收
- 独立真实验证门禁（执行成功与验收通过分离，禁止假绿）
- 失败自愈重试与向 superior 阶梯升级
- 完整 RunTrace 追踪、代际 Fencing Token 与 Checkpoint 治理
- CLI session / usage / 上下文选择落盘为可审计收据
"""
from __future__ import annotations

import hashlib
import contextvars
import functools
import threading
import json
import os
import re
import selectors
import shlex
import signal
import subprocess
import tempfile
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from AgentOS.coop import protocol, supervisor, workspace as coop_workspace, workspace_mgr
from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.integrations.claude_code import temporary_environment

# Subordinate 只保留任务必需的读写执行工具；MCP/Skill 等自动注入工具不进入白名单。
SUBORDINATE_ALLOWED_TOOLS = ("Bash", "Read", "Edit", "Write")
# 权限规则中会改变匹配含义的 glob / 控制字符；owned 路径必须拒绝。
PERMISSION_RULE_UNSAFE_CHARS = frozenset("*?[]{}()!\\") | frozenset(
    chr(code) for code in range(0, 32)
) | frozenset({"\x7f"})
# Subordinate 不加载全量说明文本；Superior 默认设置保持原样。
SUBORDINATE_CLAUDE_MD_EXCLUDES = (
    "**/CLAUDE.md",
    "**/AGENTS.md",
    "**/.claude/rules/**",
)
DEFAULT_CONTEXT_BUDGET_BYTES = 16 * 1024
MAX_RETRY_ERROR_CHARS = 500
MAX_SUMMARY_CHARS = 2000
COST_BASIS_UNKNOWN_CLI_ESTIMATE = "unknown_cli_estimate"
STREAM_JSON_OUTPUT_FORMAT = "stream-json"
# 事件流读取的硬上限：单行、stderr 尾部、落盘事件日志均有界，避免大输出撑爆内存。
MAX_STREAM_LINE_BYTES = 1024 * 1024
MAX_STREAM_STDERR_BYTES = 64 * 1024
MAX_EVENT_LOG_BYTES = 8 * 1024 * 1024
STREAM_READ_CHUNK_BYTES = 64 * 1024
PERMISSION_DENIAL_PREFIX = "Permission to use "
PERMISSION_DENIAL_SUFFIX = " has been denied"
USAGE_INCOMPLETE_NOTE = "usage 未测/不完整；缺失不得视为真实 0 费用"

_CONTEXT_REF_RE = re.compile(r"^(?P<path>.+):(?P<start>\d+):(?P<end>\d+)$")
# 请求上下文只接受 ASCII 安全值；坏值直接拒绝，绝不静默截断或改写。
REQUEST_CONTEXT_VALUE_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
# 旧 AgentOS 客户端身份标识统一替换，避免父会话身份污染当前 fresh 执行。
REQUEST_CONTEXT_REPLACED_HEADERS = frozenset({"x-session-id", "x-run-id"})
REQUEST_CONTEXT_HEADER_PREFIX = "x-agentos-"
REQUEST_CONTEXT_HEADER_ORDER = (
    "x-agentos-project-id",
    "x-agentos-mission-id",
    "x-agentos-task-id",
    "x-agentos-run-id",
    "x-agentos-role",
    "x-session-id",
)


def normalize_root(raw_path: str, label: str = "root") -> str:
    """把显式根路径规范化为真实目录；空串保持为空（沿用既有 cwd/环境语义）。

    显式传入的路径必须真实存在且为目录，符号链接会先解析再校验，防止
    project/state 边界被链接绕过。空串不在这里推导，由调用方保留旧语义。
    """
    value = str(raw_path or "").strip()
    if not value:
        return ""
    if "\x00" in value:
        raise AgentOSError(f"{label} 路径包含非法 NUL 字符")
    real = os.path.realpath(value)
    if not os.path.isdir(real):
        raise AgentOSError(f"{label} 不是有效目录: {value}（realpath={real}）")
    return real


def validate_request_context_value(field: str, value: Any) -> str:
    """校验请求上下文值：ASCII 安全、非空、最多 128；坏值拒绝且不截断。"""
    text = str(value if value is not None else "").strip()
    if not REQUEST_CONTEXT_VALUE_RE.match(text):
        raise AgentOSError(
            f"请求上下文 {field} 必须是 1-128 个 ASCII 安全字符"
            f"（[A-Za-z0-9_.:-]），拒绝坏值且不截断: {text!r}"
        )
    return text


def derive_project_id(project_root: str = "") -> str:
    """从规范化项目路径派生稳定 project_id（SHA256 前 16 位），不泄露本地路径。"""
    base = os.path.realpath(project_root or os.getcwd())
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]


def build_request_headers(
    request_context: Dict[str, str],
    existing: str = "",
) -> str:
    """合并 `ANTHROPIC_CUSTOM_HEADERS`：保留非 AgentOS 自定义头并替换旧身份。

    旧 `x-agentos-*`、`x-session-id`、`x-run-id` 一律丢弃后由本次 fresh 执行
    重新注入；其它自定义头逐行保留（不重排、不改写值）。
    """
    lines: List[str] = []
    for raw in (existing or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        name = line.split(":", 1)[0].strip().lower()
        if name.startswith(REQUEST_CONTEXT_HEADER_PREFIX) or name in REQUEST_CONTEXT_REPLACED_HEADERS:
            continue
        lines.append(line)
    for name in REQUEST_CONTEXT_HEADER_ORDER:
        if name not in request_context:
            continue
        lines.append(f"{name}: {request_context[name]}")
    for name, value in request_context.items():
        if name in REQUEST_CONTEXT_HEADER_ORDER:
            continue
        lines.append(f"{name}: {value}")
    return "\n".join(lines)


def build_agentos_capability_note(
    *,
    project_root: str,
    state_root: str,
    project_id: str,
    mission_id: str,
    task_id: str,
) -> str:
    """生成很短的 AgentOS 能力说明；仅明确接入 project_id 时调用。"""
    home = os.environ.get("AGENTOS_HOME") or "~/.claude/AgentOS"
    entry = os.path.abspath(os.path.join(os.path.expanduser(home), "agentos"))
    project = os.path.realpath(project_root or os.getcwd())
    state = os.path.realpath(state_root) if state_root else os.path.realpath(
        persistence.store_root()
    )
    quoted_entry = shlex.quote(entry)
    quoted_project = shlex.quote(project)
    quoted_mission = shlex.quote(mission_id)
    quoted_task = shlex.quote(task_id)
    return "\n".join(
        [
            "## AgentOS 能力（已接入，按需使用）",
            f"- 当前项目: {project}；状态根: {state}；project_id: {project_id}",
            f"- 全局入口: {entry}（宿主根可用 AGENTOS_HOME 覆盖）",
            f"- 任务上下文: {quoted_entry} --project {quoted_project} exec -- "
            f"context build {quoted_mission} --task {quoted_task}",
            f"- 端到端验证: {quoted_entry} --project {quoted_project} exec -- "
            f"verify e2e {quoted_mission} --command '<聚焦命令>' --accept <AC-ID>",
            f"- 证据回写: {quoted_entry} --project {quoted_project} exec -- "
            f"task state {quoted_mission} --id {quoted_task} "
            "--set DONE --evidence '<命令+读数>'",
            "- 这些命令只用于查询上下文与登记真实证据；status 绿不等于完成，"
            "未通过独立验证不得标记完成。",
        ]
    )


def make_worker_settings(
    model_alias: str,
    output_path: str,
    gateway_url: str = "http://127.0.0.1:8000",
    *,
    tier: str = "",
    request_context: Optional[Dict[str, str]] = None,
) -> str:
    """生成隔离的 Claude Code 配置文件。

    仅当 `tier="subordinate"` 时额外排除全量 CLAUDE/AGENTS/Rules 文本，关闭
    项目 MCP / 插件自动注入、autoMemory / autoDream，并收敛线程数与认证占位符；
    Hook 配置不在此禁用，仍由平台设置生效。
    未指定 tier 时保持原有配置，superior 默认不受影响。
    `request_context` 显式提供时，把本次 fresh 执行的追踪身份写入
    `ANTHROPIC_CUSTOM_HEADERS`，保留非 AgentOS 自定义头并替换旧身份。
    """
    cfg: Dict[str, Any] = {
        "env": {
            "ANTHROPIC_BASE_URL": gateway_url,
            "ANTHROPIC_API_KEY": "sk-agentos-internal",
            "ANTHROPIC_MODEL": model_alias,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": model_alias,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": model_alias,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": model_alias,
            "ANTHROPIC_DEFAULT_FABLE_MODEL": model_alias,
            "NO_PROXY": "127.0.0.1,localhost,::1",
            "no_proxy": "127.0.0.1,localhost,::1",
            "CLAUDE_DISABLE_TELEMETRY": "1",
            "DISABLE_TELEMETRY": "1",
            "DO_NOT_TRACK": "1",
        }
    }
    if request_context is not None:
        cfg["env"]["ANTHROPIC_CUSTOM_HEADERS"] = build_request_headers(
            request_context, os.environ.get("ANTHROPIC_CUSTOM_HEADERS", "")
        )
    if tier == "subordinate":
        cfg["claudeMdExcludes"] = list(SUBORDINATE_CLAUDE_MD_EXCLUDES)
        # 项目级 MCP 与插件默认不加载；工具面另由 --tools 白名单收紧。
        cfg["enableAllProjectMcpServers"] = False
        cfg["enabledMcpjsonServers"] = []
        cfg["enabledPlugins"] = {}
        cfg["autoMemoryEnabled"] = False
        cfg["autoDreamEnabled"] = False
        cfg["env"].update(
            {
                # 占位 token 与既有 API_KEY 一致，绝不继承父会话真实凭证。
                "ANTHROPIC_AUTH_TOKEN": "sk-agentos-internal",
                "OPENBLAS_NUM_THREADS": "1",
                "OMP_NUM_THREADS": "1",
                "MKL_NUM_THREADS": "1",
            }
        )
    # 调用级设置优先于用户设置，避免全局默认值覆盖本次显式临时目录。
    temp_env = temporary_environment(os.environ)
    cfg["env"].update({key: temp_env[key] for key in ("CLAUDE_CODE_TMPDIR", "TMPDIR")})
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    return output_path


def make_sanitized_env() -> Dict[str, str]:
    """生成子进程隔离环境变量，剥离父会话干扰。"""
    env = temporary_environment(os.environ, prepare=True)
    # 原生嵌套保护由客户端决定，不能清空 CLAUDECODE 绕过拒绝。
    env["CLAUDE_CODE_CHILD_SESSION"] = ""
    env["CLAUDE_CODE_SESSION_ID"] = ""
    env["CLAUDE_CODE_ENTRYPOINT"] = ""
    # 强制本地回环绕过代理，外部流量保留代理
    env["NO_PROXY"] = "127.0.0.1,localhost,::1"
    env["no_proxy"] = "127.0.0.1,localhost,::1"
    return env


def _atomic_write_text(path: str, text: str) -> None:
    """原子写文本证据（大输出落盘，不进入主会话）。"""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=directory, prefix=".agentos-", suffix=".txt", delete=False
    )
    try:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        os.replace(handle.name, path)
    except BaseException:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


def _confined_real_path(root: str, raw_path: str) -> str:
    """把输入路径限制在项目根内，解析符号链接后仍须位于根内。"""
    if not raw_path or "\x00" in raw_path:
        raise AgentOSError("上下文路径为空或非法")
    base = os.path.realpath(root or os.getcwd())
    candidate = raw_path if os.path.isabs(raw_path) else os.path.join(base, raw_path)
    real = os.path.realpath(candidate)
    try:
        inside = os.path.commonpath([base, real]) == base
    except ValueError:
        inside = False
    if not inside:
        raise AgentOSError(f"路径越界（必须位于项目根 {base} 内）: {raw_path}")
    return real


def _reject_unsafe_permission_path(raw_path: str) -> None:
    """拒绝会改变权限规则含义的 glob / 控制字符。"""
    value = str(raw_path)
    unsafe = sorted({ch for ch in value if ch in PERMISSION_RULE_UNSAFE_CHARS})
    if unsafe:
        shown = ", ".join(repr(ch) for ch in unsafe)
        raise AgentOSError(
            f"独占路径包含会改变权限规则含义的字符 {shown}: {value}"
        )


def derive_owned_edit_rules(root: str, owned_files: Optional[List[str]]) -> List[str]:
    """从已校验的独占写域派生 `Edit(//绝对路径)` 权限规则。

    空写域返回空列表：不得由派生权限写任何新文件。
    """
    base = os.path.realpath(root or os.getcwd())
    rules: List[str] = []
    for raw in owned_files or []:
        item = str(raw).strip()
        if not item:
            continue
        _reject_unsafe_permission_path(item)
        real = _confined_real_path(base, item)
        rel = os.path.relpath(real, base)
        if rel == "." or rel == ".." or rel.startswith(".." + os.sep):
            raise AgentOSError(f"独占路径必须指向项目内的具体文件: {item}")
        rule = f"Edit(//{real.lstrip(os.sep)})"
        if rule not in rules:
            rules.append(rule)
    return sorted(rules)


def _partition_allowed_tools(
    allowed_tools: Optional[List[str]],
) -> Tuple[List[str], List[str]]:
    """区分工具可用名与显式权限规则。

    `--tools` 只接收 Read/Edit/Write/Bash 等可用名；本次任务的
    `Edit(//绝对路径)` 只由 owned_files 派生，显式 Edit 规则一律拒绝；
    `Bash(精确验证命令)` 单独走 `--allowedTools`。
    裸 Bash 只是可用性，不等于全局授权。
    """
    names: List[str] = []
    rules: List[str] = []
    for raw in allowed_tools or []:
        item = str(raw).strip()
        if not item:
            continue
        if item in SUBORDINATE_ALLOWED_TOOLS:
            names.append(item)
            continue
        if item.startswith("Edit(") or item == "Edit":
            # Edit 权限只能由 spec.owned_files 派生；显式 Edit 规则可能把
            # /etc/... 或项目内未声明文件额外授予，直接拒绝。
            raise AgentOSError(
                "不接受显式 Edit 权限规则；Edit 权限只能由 owned_files 派生: "
                f"{item}"
            )
        if item.startswith("Bash(") and item.endswith(")"):
            inner = item[len("Bash("):-1].strip()
            if not inner or inner in {"*", ":*", "**"}:
                raise AgentOSError(
                    f"Bash 权限规则必须为精确验证命令，不能是通配/全局授权: {item}"
                )
            rules.append(item)
            continue
        raise AgentOSError(
            "subordinate 只允许 Read/Edit/Write/Bash 可用名及显式 "
            f"Bash(精确命令) 规则（Edit 规则只能由 owned_files 派生），收到: {item}"
        )
    return names, rules


def _build_subordinate_permission_rules(
    root: str,
    owned_files: Optional[List[str]],
    explicit_rules: Optional[List[str]],
) -> List[str]:
    """构造本次任务的显式允许规则：Read + 声明文件的 Edit + 声明的验证命令。

    显式规则只接受 Read 与精确 Bash(...)；Edit 权限只由 owned_files 派生，
    防止调用方通过额外规则授予外部路径或未声明文件。
    """
    rules: List[str] = ["Read"]
    for rule in derive_owned_edit_rules(root, owned_files):
        if rule not in rules:
            rules.append(rule)
    for raw in explicit_rules or []:
        item = str(raw).strip()
        if not item:
            continue
        if item.startswith("Edit(") or item == "Edit":
            raise AgentOSError(
                "不接受显式 Edit 权限规则；Edit 权限只能由 owned_files 派生: "
                f"{item}"
            )
        if item == "Read":
            continue
        if item.startswith("Bash(") and item.endswith(")"):
            inner = item[len("Bash("):-1].strip()
            if not inner or inner in {"*", ":*", "**"}:
                raise AgentOSError(
                    f"Bash 权限规则必须为精确验证命令，不能是通配/全局授权: {item}"
                )
        else:
            raise AgentOSError(
                f"subordinate 显式权限规则只允许 Read 或精确 Bash(...)，收到: {item}"
            )
        if item not in rules:
            rules.append(item)
    return rules


def load_context_snippets(
    root: str,
    context_snippets: Optional[List[str]] = None,
    *,
    budget_bytes: int = DEFAULT_CONTEXT_BUDGET_BYTES,
) -> Tuple[List[Dict[str, Any]], int]:
    """按 `PATH:START:END`（1 基、闭区间）读取调用方明确选择的片段。

    片段总字节不得超过显式预算；超限直接拒绝，绝不静默截断。
    返回 (片段列表, 总字节数)，每项含 meta（相对路径/行范围/字节/hash）与正文。
    """
    if budget_bytes <= 0:
        raise AgentOSError(f"上下文预算必须为正整数，收到 {budget_bytes}")
    base = os.path.realpath(root or os.getcwd())
    snippets: List[Dict[str, Any]] = []
    total_bytes = 0
    for raw in context_snippets or []:
        raw = str(raw).strip()
        match = _CONTEXT_REF_RE.match(raw)
        if not match:
            raise AgentOSError(f"上下文片段格式必须为 PATH:START:END（1 基、闭区间）: {raw}")
        start, end = int(match.group("start")), int(match.group("end"))
        if start < 1 or end < start:
            raise AgentOSError(f"上下文行范围非法（需 1 <= START <= END）: {raw}")
        real = _confined_real_path(base, match.group("path"))
        if not os.path.isfile(real):
            raise AgentOSError(f"上下文路径不是常规文件: {match.group('path')}")
        selected: List[str] = []
        size = 0
        line_no = 0
        try:
            # 逐行流式读取，内存只与选中的片段相关，不整文件读入。
            with open(real, "r", encoding="utf-8") as handle:
                for line in handle:
                    line_no += 1
                    if line_no < start:
                        continue
                    if line_no > end:
                        break
                    size += len(line.encode("utf-8"))
                    if total_bytes + size > budget_bytes:
                        raise AgentOSError(
                            f"上下文片段超出明示预算: 已用 {total_bytes} + 本段 {size} > "
                            f"{budget_bytes} bytes（拒绝静默截断）"
                        )
                    selected.append(line)
        except UnicodeDecodeError as exc:
            raise AgentOSError(f"上下文文件不是 UTF-8 文本: {raw} ({exc})") from exc
        except OSError as exc:
            raise AgentOSError(f"读取上下文文件失败: {raw} ({exc})") from exc
        if line_no < end:
            raise AgentOSError(
                f"上下文行范围越界: {raw}（文件仅 {line_no} 行，拒绝截断或夹取）"
            )
        text = "".join(selected)
        meta = {
            "path": os.path.relpath(real, base),
            "start": start,
            "end": end,
            "bytes": size,
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        }
        snippets.append({"meta": meta, "text": text})
        total_bytes += size
    return snippets, total_bytes


def _build_dispatch_prompt(
    spec: protocol.TaskSpec,
    snippets: List[Dict[str, Any]],
    *,
    capability_note: str = "",
) -> str:
    """构造 fresh 任务 prompt：只含明确目标、已知结论、写域、契约、验收与边界。"""
    owned = "\n".join(f"- {p}" for p in spec.owned_files) or "- （未声明独占文件：禁止写文件）"
    requirements = "\n".join(f"- {r}" for r in spec.requirements) or "- （未声明）"
    criteria = "\n".join(f"- {c}" for c in spec.acceptance_criteria) or "- （未声明）"
    forbidden = (
        "\n".join(f"- {f}" for f in spec.forbidden_actions)
        or "- 未声明额外禁止项；仍须遵守平台权限与项目规则，不得越权"
    )
    parts = [
        f"完成任务 {spec.task_id}: {spec.title}",
        "",
        "## 唯一目标",
        spec.description or spec.title,
        "",
        "## 归属与独占写域",
        f"- mission: {spec.mission_id}",
        f"- task: {spec.task_id}",
        "- 只能修改以下独占文件：",
        owned,
        "",
        "## 工程目标绑定（同一范围的正式权威，不是额外授权）",
        json.dumps(getattr(spec, "targets", []), ensure_ascii=False, sort_keys=True),
        "",
        "## 必要条件",
        requirements,
        "",
        "## 验收标准（须独立验证）",
        criteria,
        "",
        "## 安全边界与禁止事项",
        forbidden,
    ]
    if spec.context_summary.strip():
        parts.extend(["", "## 已知结论（调用方提供）", spec.context_summary.strip()])
    if snippets:
        parts.extend(["", "## 已选上下文片段（明确提供，勿外推）"])
        for snippet in snippets:
            meta = snippet["meta"]
            parts.extend(
                [
                    f"### {meta['path']}:{meta['start']}-{meta['end']} "
                    f"bytes={meta['bytes']} sha256={meta['sha256']}",
                    "```",
                    snippet["text"].rstrip("\n"),
                    "```",
                ]
            )
    else:
        parts.extend(["", "## 已选上下文片段", "- 无（不加载整套说明文件）"])
    if capability_note.strip():
        parts.extend(["", capability_note.strip()])
    parts.extend(
        [
            "",
            "## 执行规则",
            "- 本任务是全新会话，不依赖任何旧对话；只依据本 prompt 与仓库代码。",
            "- 只修改独占写域内的文件；不得读取整套项目说明，也不得扩大权限。",
            "- 权限仅覆盖本次声明的独占文件与验证命令；平台/Hook 拒绝优先。",
            "- 遇到权限拒绝立即停止并如实报告，不得绕过或改用其他工具规避。",
            "- 完成后运行聚焦验证，并如实报告通过/失败；不得把未验证当已验收。",
            "",
            "## 最终结果格式",
            '- 最终回复只输出一个 JSON 对象，包含 summary、knowledge_changes；不要在 JSON 外附正文。',
            '- 无长期知识变化时明确返回 {"summary":"实际结果","knowledge_changes":[]}；',
            "  不清楚或尚未完成时返回 knowledge_changes: null，并在 summary 说明，不能冒充空数组。",
            "- 有长期知识变化时，每项必须包含 subject_ref、fact_type、scope、operation、target_ref；",
            "  operation 为 update/reference/unchanged，evidence_refs 为实际证据引用数组（可选）。",
            "- subject_ref 使用目标工程对象；target_ref 指向已有对应权威文档，不以新增审计报告代替回写。",
            "- 引用可读不证明文档已修改、测试已通过或算法正式采用；实验不能自行升级为采用结论。",
        ]
    )
    return "\n".join(parts)


def _retry_prompt(base_prompt: str, error: str) -> str:
    """重试时保留完整原任务，只附短错误；新进程不加载旧对话。"""
    short = (error or "").strip()
    if len(short) > MAX_RETRY_ERROR_CHARS:
        short = short[:MAX_RETRY_ERROR_CHARS] + "…(已截断)"
    return (
        f"{base_prompt}\n\n"
        "## 上一轮失败（本轮是全新会话，旧对话不可用）\n"
        f"- 失败摘要: {short}\n"
        "- 请修复该失败并重新验证；上述目标、独占写域、验收标准与安全边界保持不变。"
    )


CLI_SUCCESS_SUBTYPE = "success"
CLI_BUDGET_TERMINAL_SUBTYPES = ("error_max_budget_usd", "error_budget_exceeded")
CLI_EXTERNAL_WAIT_SUBTYPES = (
    "pause_turn",
    "paused",
    "waiting",
    "external_wait",
    "awaiting_input",
)
FAILURE_PERMISSION_DENIED = "permission_denied"
FAILURE_BUDGET_EXHAUSTED = "budget_exhausted"
FAILURE_EXTERNAL_WAIT = "external_wait"
FAILURE_TECHNICAL_CRASH = "technical_crash"
FAILURE_MODEL_SELF_TERMINATED = "model_self_terminated"
FAILURE_INVALID_OUTPUT = "invalid_output"
FAILURE_VERIFICATION = "verification_failed"


def _parse_cli_output(stdout: str) -> Dict[str, Any]:
    """解析 CLI 的 JSON 输出；失败时返回空字典，由调用方按失败处理。

    空字典只是「无法解析」的占位，调用方必须经 `_cli_output_blockers` 校验，
    不得仅凭退出码 0 或 verifier 通过就判成功。
    """
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _parse_knowledge_changes(
    out_json: dict[str, Any], *, repo_root: str, required: bool = False,
) -> tuple[list[dict[str, Any]] | None, dict[str, Any], list[str]]:
    """仅解析 CLI 最终结果的显式声明；未声明/未知/畸形绝不转换为 []。

    structured_output 优先且无效时不回退。result 只接受完整 JSON 对象或完整
    JSON 围栏，不从普通说明、工具日志或示例中截取看似合法的声明。旧无目标绑定
    任务允许保持未声明；目标绑定任务的 UNKNOWN 构成明确结果缺口。
    """
    changes = None
    declared = False
    parse_problem = ""

    def unique_object(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f"重复 JSON 字段：{key}")
            value[key] = item
        return value

    try:
        if "structured_output" in out_json:
            payload = out_json["structured_output"]
            if not isinstance(payload, dict):
                raise ValueError("structured_output 必须是对象")
        else:
            raw = out_json.get("result", "")
            if isinstance(raw, dict):
                payload = raw
            elif isinstance(raw, str):
                text = raw.strip()
                fenced = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```", text, re.DOTALL)
                if fenced:
                    text = fenced.group(1)
                # 普通旧版文本不是结构化声明；保留 UNKNOWN 而非凭词项挖 JSON。
                if not text.startswith(("{", "[")):
                    if required or '"knowledge_changes"' in text or text.startswith("```"):
                        raise ValueError("最终 result 不是完整 JSON 对象")
                    payload = {}
                else:
                    if len(text.encode("utf-8")) > MAX_STREAM_LINE_BYTES:
                        raise ValueError("最终知识声明超过 1 MiB 解析预算")
                    payload = json.loads(text, object_pairs_hook=unique_object)
            else:
                raise ValueError("最终 result 必须是 JSON 文本或对象")
            if not isinstance(payload, dict):
                raise ValueError("最终结果须为 JSON 对象")
        declared = "knowledge_changes" in payload
        changes = payload.get("knowledge_changes")
        if changes is not None and not isinstance(changes, list):
            raise ValueError("knowledge_changes 必须为数组或 null")
    except (ValueError, TypeError) as exc:
        parse_problem = str(exc)
        changes = None

    try:
        from AgentOS.knowledge.writeback import validate_changes

        validation = validate_changes(repo_root, changes)
        if (not isinstance(validation, dict) or validation.get("status") not in
                {"UNKNOWN", "UNRESOLVED", "NO_DURABLE_CHANGE", "REFERENCES_VALID"}):
            raise ValueError("知识引用校验器未返回有效状态")
    except (AgentOSError, OSError, ValueError, TypeError, ImportError) as exc:
        changes = None  # 原声明仍在 stdout/事件证据中；畸形内容不能进入正式结果契约。
        validation = {"status": "UNRESOLVED", "content_verified": False,
                      "problems": [{"kind": "VALIDATION_FAILED", "detail": str(exc)}]}
        parse_problem = parse_problem or str(exc)
    if parse_problem:
        validation = {**validation, "status": "UNKNOWN", "content_verified": False,
                      "parse_problem": parse_problem}
    blockers = []
    if (parse_problem or validation["status"] == "UNRESOLVED"
            or (validation["status"] == "UNKNOWN" and (required or declared))):
        detail = parse_problem or json.dumps(validation.get("problems", []), ensure_ascii=False)
        blockers.append("KNOWLEDGE_WRITEBACK_UNKNOWN: " + _short(detail))
    return changes, validation, blockers


def _cli_output_blockers(out_json: Dict[str, Any]) -> Tuple[List[str], bool]:
    """校验 CLI 是否为结构化成功收据；返回 (阻断项, 是否预算终态)。

    成功必须同时具备：真实非空 session_id、显式布尔 is_error、明确终态
    subtype="success"。空/畸形输出、缺字段与预算终态一律不得视为成功。
    """
    blockers: List[str] = []
    budget_terminal = False
    if not out_json:
        return ["CLI_OUTPUT_INVALID: 空输出或非 JSON 对象，不能视为成功"], budget_terminal

    session_id = out_json.get("session_id")
    if not isinstance(session_id, str) or not session_id.strip():
        blockers.append("CLI_OUTPUT_INVALID: 缺少真实 session_id")

    if "is_error" not in out_json:
        blockers.append("CLI_OUTPUT_INVALID: 缺少明确 is_error 标记")
    elif not isinstance(out_json.get("is_error"), bool):
        blockers.append("CLI_OUTPUT_INVALID: is_error 必须为布尔值")

    subtype = out_json.get("subtype")
    if not isinstance(subtype, str) or not subtype.strip():
        blockers.append("CLI_OUTPUT_INVALID: 缺少明确终态 subtype")
    elif subtype != CLI_SUCCESS_SUBTYPE:
        if subtype in CLI_BUDGET_TERMINAL_SUBTYPES or "budget" in subtype.lower():
            budget_terminal = True
            blockers.append(f"BUDGET_LIMIT_REACHED: 预算终态 subtype={subtype}")
        else:
            blockers.append(f"CLI_TERMINAL_STATE: 非成功终态 subtype={subtype}")
    return blockers, budget_terminal


def _usage_is_reported(out_json: Dict[str, Any]) -> bool:
    """仅在终态带有实际 token 字段时宣称 usage 已测。"""
    usage = out_json.get("usage")
    if not isinstance(usage, dict):
        return False
    return any(key in usage and usage.get(key) is not None for key in (
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
    ))


def _attempt_failure_class(
    *,
    proc_rc: int,
    timed_out: bool,
    executor_exception: bool,
    denial: bool,
    budget_terminal: bool,
    turn_limit_reached: bool,
    subtype: str,
    is_error: bool,
    output_blockers: List[str],
    final_result_seen: bool,
    attempt_ok: bool,
) -> str:
    """把一次执行归入唯一失败类，供重试策略与收据消费。"""
    if denial:
        return FAILURE_PERMISSION_DENIED
    if budget_terminal or turn_limit_reached:
        return FAILURE_BUDGET_EXHAUSTED
    if timed_out or subtype.lower() in CLI_EXTERNAL_WAIT_SUBTYPES:
        return FAILURE_EXTERNAL_WAIT
    if attempt_ok:
        return ""
    if executor_exception or proc_rc < 0 or is_error or proc_rc != 0:
        return FAILURE_TECHNICAL_CRASH
    if not final_result_seen and proc_rc == 0:
        return FAILURE_MODEL_SELF_TERMINATED
    if output_blockers:
        return FAILURE_INVALID_OUTPUT
    return FAILURE_VERIFICATION


def _progress_marker(
    out_json: Dict[str, Any],
    stdout: str,
    stderr: str,
    verification_reading: str,
    verification_ok: Optional[bool] = None,
) -> str:
    """生成稳定进度指纹，排除 session、usage 等每轮变化的原始收据字段。

    可解析终态只使用规范化结果、终态和验收反馈；无法解析时才保留有限的
    原始错误指纹，以便相同的无结果崩溃触发有界停止。
    """
    if out_json:
        payload = {
            "result": out_json.get("result"),
            "subtype": out_json.get("subtype"),
            "is_error": out_json.get("is_error"),
            "verification_ok": verification_ok,
            "verification": _short(verification_reading),
        }
    else:
        payload = {
            "raw_error": _short(stderr or stdout),
            "verification_ok": verification_ok,
            "verification": _short(verification_reading),
        }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _platform_permission_denial(event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """只识别平台真实 tool_result 权限拒绝。

    真实形状为 type=user / message.content[].type=tool_result /
    is_error=true，且 content 字符串以 ``Permission to use ... has been
    denied`` 开头；普通包含 permission 字样的错误文本不得当作拒绝。
    """
    if event.get("type") != "user":
        return None
    message = event.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if not isinstance(content, list):
        return None
    for item in content:
        if not isinstance(item, dict):
            continue
        if item.get("type") != "tool_result" or item.get("is_error") is not True:
            continue
        text = item.get("content")
        if not isinstance(text, str):
            continue
        if (
            text.startswith(PERMISSION_DENIAL_PREFIX)
            and PERMISSION_DENIAL_SUFFIX in text
        ):
            return {
                "source": "stream.tool_result",
                "tool_use_id": item.get("tool_use_id"),
                "content": _short(text),
            }
    return None


def _terminal_permission_denials(event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """终态 result 携带非空 permission_denials 时同样视为真实拒绝。"""
    denials = event.get("permission_denials")
    if isinstance(denials, list) and denials:
        return {
            "source": "result.permission_denials",
            "permission_denials": denials,
        }
    return None


def _signal_process_group(pgid: int, sig: int) -> None:
    """只向指定组 id 发信号；组不存在或无权限时静默忽略。"""
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _process_group_exists(pgid: int) -> bool:
    """判断进程组是否仍有成员；无权限探测时按存在处理，避免误伤。"""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True
    return True


def _terminate_process_group(proc: subprocess.Popen) -> None:
    """只终止本任务 start_new_session 创建的进程组，不触碰其它服务。

    leader 退出不等于组内成员退出：子进程会继承同一进程组与 stdout。
    因此即使 leader 已被回收，也必须对 ``proc.pid`` 这个组 id 发信号：
    先 SIGTERM，再在有限窗口内等待 leader 回收与组消失，仍存活才升级
    SIGKILL。leader 未回收前其 pid 不会复用，killpg 不会误伤其它组。
    """
    if hasattr(os, "killpg"):
        pgid = proc.pid
        _signal_process_group(pgid, signal.SIGTERM)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            # poll() 会回收已退出的 leader，避免僵尸让组看起来一直存活。
            leader_reaped = proc.poll() is not None
            if leader_reaped and not _process_group_exists(pgid):
                break
            time.sleep(0.02)
        if _process_group_exists(pgid):
            _signal_process_group(pgid, signal.SIGKILL)
    elif proc.poll() is None:
        # 无进程组语义的平台只能终止 leader 本身。
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


_TASK_ADMISSION = contextvars.ContextVar("agentos_task_admission", default=None)


class ResourceExecutionError(AgentOSError):
    """已准入执行发生资源错误，不可当作模型失败自动重放。"""


def _check_task_resources():
    lease = _TASK_ADMISSION.get()
    if lease is not None:
        try:
            if not lease.borrowed:
                lease.rebalance()
            error = lease.resource_error()
        except Exception as exc:
            raise ResourceExecutionError(f"资源监护失败: {exc}") from exc
        if error:
            raise ResourceExecutionError(error)


def _budgeted_task(fn):
    """复用唯一Admission；取得物理预算后才进入原槽位认领。"""
    @functools.wraps(fn)
    def call(self, spec, **kwargs):
        request = spec.resource_request
        if request is None:
            return fn(self, spec, **kwargs)
        # Admission 计量当前进程树；同进程线程不能各自声称拥有独立的树预算。
        if threading.current_thread() is not threading.main_thread():
            raise AgentOSError("带资源声明的Worker须在独立进程主线程运行，不能在线程中独立预留父预算")
        if _TASK_ADMISSION.get() is not None:
            raise AgentOSError("带资源声明的Worker不能嵌套执行，请由外层调度独立进程")
        from AgentOS.coop import resource_budget as rb
        state = rb.default_state_dir()
        lease = rb.Admission.inherited(state, request["cpu"], request["memory_mb"])
        if lease is None:
            lease = rb.Admission(
                state, request["cpu"], request["memory_mb"], 2048, rb._host_resources,
                label=f"worker:{spec.task_id}", minimum_cpu=request["cpu"],
                minimum_memory_mb=request["memory_mb"])
        with lease.acquire(timeout=request.get("wait_seconds", 0)):
            token = _TASK_ADMISSION.set(lease)
            try:
                _check_task_resources()
                return fn(self, spec, **kwargs)
            finally:
                _TASK_ADMISSION.reset(token)
    return call


def _run_streaming_cli(
    cmd: List[str],
    env: Dict[str, str],
    *,
    cwd: Optional[str],
    timeout_seconds: float,
    event_log_path: str,
    on_started: Optional[Callable[[int], None]] = None,
    on_heartbeat: Optional[Callable[[], None]] = None,
) -> Dict[str, Any]:
    """以 stream-json 运行 CLI，逐行有界读取事件并在真实权限拒绝时立即终止。

    返回最终 type=result 事件（作为既有 stdout JSON）、有界 stderr 尾部、
    超时/拒绝标记与落盘事件日志路径；不一次性把整段转录读入内存。
    超时由 monotonic deadline 约束，即使子进程持续输出无换行内容也不能绕过。
    """
    os.makedirs(os.path.dirname(os.path.abspath(event_log_path)), exist_ok=True)
    proc = subprocess.Popen(
        cmd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=False,
        bufsize=0,
        cwd=cwd,
        start_new_session=True,
        **({"pass_fds": _TASK_ADMISSION.get().pass_fds()}
           if _TASK_ADMISSION.get() is not None else {}),
    )
    if on_started is not None:
        try:
            on_started(proc.pid)
        except BaseException:
            # 启动确认失败不能留下未受管子进程，也不能被当作已运行继续消费。
            _terminate_process_group(proc)
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
            raise

    selector = None
    log_handle = None
    try:
        selector = selectors.DefaultSelector()
        log_handle = open(event_log_path, "wb")
        stdout_fd = proc.stdout.fileno() if proc.stdout is not None else -1
        stderr_fd = proc.stderr.fileno() if proc.stderr is not None else -1
        open_fds = set()
        for fd in (stdout_fd, stderr_fd):
            if fd < 0:
                continue
            os.set_blocking(fd, False)
            selector.register(fd, selectors.EVENT_READ)
            open_fds.add(fd)
    except BaseException:
        _terminate_process_group(proc)
        if selector is not None:
            selector.close()
        if log_handle is not None:
            log_handle.close()
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()
        raise

    deadline = time.monotonic() + timeout_seconds
    heartbeat_at = time.monotonic() + 5.0
    resource_check_at = time.monotonic()
    stdout_buffer = bytearray()
    stderr_tail = bytearray()
    last_result: Optional[Dict[str, Any]] = None
    denial: Optional[Dict[str, Any]] = None
    timed_out = False
    event_log_truncated = False
    logged_bytes = 0
    line_overflow = False

    def write_event_log(payload: bytes) -> None:
        nonlocal logged_bytes, event_log_truncated
        if event_log_truncated:
            return
        remaining = MAX_EVENT_LOG_BYTES - logged_bytes
        if remaining <= 0:
            event_log_truncated = True
            try:
                log_handle.write(b"[... event log truncated ...]\n")
            except OSError:
                pass
            return
        chunk = payload[:remaining]
        try:
            log_handle.write(chunk)
            logged_bytes += len(chunk)
            if len(chunk) < len(payload):
                event_log_truncated = True
                log_handle.write(b"[... event line truncated ...]\n")
        except OSError:
            event_log_truncated = True

    def handle_event(raw: bytes, oversized: bool) -> None:
        nonlocal last_result, denial
        if oversized:
            return
        try:
            event = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(event, dict):
            return
        if event.get("type") == "result":
            last_result = event
            terminal = _terminal_permission_denials(event)
            if terminal is not None:
                denial = terminal
        found = _platform_permission_denial(event)
        if found is not None:
            denial = found

    def handle_line(raw: bytes, oversized: bool) -> None:
        write_event_log(raw + b"\n")
        if oversized:
            write_event_log(b"[... oversized line truncated ...]\n")
        handle_event(raw, oversized)

    def consume_stdout(chunk: bytes) -> None:
        nonlocal line_overflow
        stdout_buffer.extend(chunk)
        while True:
            newline = stdout_buffer.find(b"\n")
            if newline < 0:
                if len(stdout_buffer) > MAX_STREAM_LINE_BYTES:
                    del stdout_buffer[MAX_STREAM_LINE_BYTES:]
                    line_overflow = True
                return
            raw = bytes(stdout_buffer[:newline])
            del stdout_buffer[: newline + 1]
            oversized = line_overflow
            line_overflow = False
            if oversized or len(raw) > MAX_STREAM_LINE_BYTES:
                raw = raw[:MAX_STREAM_LINE_BYTES]
                oversized = True
            handle_line(raw, oversized)

    def consume_stderr(chunk: bytes) -> None:
        stderr_tail.extend(chunk)
        if len(stderr_tail) > MAX_STREAM_STDERR_BYTES:
            del stderr_tail[: len(stderr_tail) - MAX_STREAM_STDERR_BYTES]

    def flush_stdout_buffer() -> None:
        nonlocal line_overflow
        if not stdout_buffer:
            return
        oversized = line_overflow or len(stdout_buffer) > MAX_STREAM_LINE_BYTES
        raw = bytes(stdout_buffer[:MAX_STREAM_LINE_BYTES])
        stdout_buffer.clear()
        line_overflow = False
        handle_line(raw, oversized)

    try:
        try:
            while open_fds:
                now = time.monotonic()
                if _TASK_ADMISSION.get() is not None and now >= resource_check_at:
                    _check_task_resources()
                    resource_check_at = now + 0.5
                if on_heartbeat is not None and now >= heartbeat_at:
                    on_heartbeat()
                    heartbeat_at = now + 5.0
                remaining = deadline - now
                if remaining <= 0:
                    timed_out = True
                    break
                try:
                    ready = selector.select(min(remaining, 0.5))
                except OSError:
                    break
                if not ready:
                    continue
                for key, _mask in ready:
                    fd = key.fd
                    try:
                        chunk = os.read(fd, STREAM_READ_CHUNK_BYTES)
                    except BlockingIOError:
                        continue
                    except OSError:
                        chunk = b""
                    if not chunk:
                        open_fds.discard(fd)
                        try:
                            selector.unregister(fd)
                        except (KeyError, ValueError, OSError):
                            pass
                        continue
                    if fd == stdout_fd:
                        consume_stdout(chunk)
                    else:
                        consume_stderr(chunk)
                    if denial is not None:
                        break
                if denial is not None:
                    break
        finally:
            flush_stdout_buffer()

        if denial is not None or timed_out:
            _terminate_process_group(proc)
        else:
            # 管道已 EOF；给进程一个有限收尾窗口，绝不无限等待。
            try:
                proc.wait(timeout=max(0.1, min(5.0, deadline - time.monotonic())))
                # 进程所有权不依赖可选资源准入；关闭 stdio 的后代也不能遗留。
                if _process_group_exists(proc.pid):
                    _terminate_process_group(proc)
                    raise ResourceExecutionError("CLI退出时仍有本任务进程组后代，已尝试回收且不计成功")
                _check_task_resources()
            except subprocess.TimeoutExpired:
                timed_out = True
                _terminate_process_group(proc)
    except BaseException:
        # leader退出不代表后代退出；异常时仍按本次自有进程组清理。
        _terminate_process_group(proc)
        raise
    finally:
        try:
            selector.close()
        except Exception:
            pass
        try:
            log_handle.flush()
            log_handle.close()
        except OSError:
            pass
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass

    stderr = stderr_tail.decode("utf-8", errors="replace")
    if timed_out:
        stderr = f"{stderr}\n[内部超时] 超过 {timeout_seconds}s，已终止并保留部分读数".strip()
    elif denial is not None:
        stderr = f"{stderr}\n[权限拒绝] 已立即终止 CLI 进程组并保留事件证据".strip()

    return {
        "stdout": json.dumps(last_result, ensure_ascii=False) if last_result else "",
        "stderr": stderr,
        "returncode": proc.returncode if proc.returncode is not None else 1,
        "timed_out": timed_out,
        "denial": denial,
        "final_result_seen": last_result is not None,
        "usage_reported": bool(last_result and _usage_is_reported(last_result)),
        "event_log_path": event_log_path,
        "event_log_truncated": event_log_truncated,
        "abort_reason": (
            "permission_denied"
            if denial is not None
            else ("timeout" if timed_out else "")
        ),
    }


def _short(text: Any, limit: int = MAX_RETRY_ERROR_CHARS) -> str:
    value = str(text or "").strip()
    return value if len(value) <= limit else value[:limit] + "…(已截断)"


def _as_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _extract_usage(out_json: Dict[str, Any]) -> Dict[str, int]:
    """提取 CLI 报告的 input/output/cache token 用量。"""
    usage = out_json.get("usage")
    if not isinstance(usage, dict):
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        }
    result: Dict[str, int] = {}
    for key in (
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
    ):
        try:
            result[key] = int(usage.get(key) or 0)
        except (TypeError, ValueError):
            result[key] = 0
    return result


class AutonomousRunner:
    """双规格模型自治任务执行引擎。"""

    def __init__(
        self,
        *,
        ws_mgr: Optional[workspace_mgr.WorkspaceManager] = None,
        sup: Optional[supervisor.Supervisor] = None,
        gateway_url: str = "http://127.0.0.1:8000",
        root: str = "",
        project_root: str = "",
        state_root: str = "",
        project_id: str = "",
        worker_id: str = "",
        worker_capacity: int = 1,
    ):
        """初始化 Runner；旧 `root=` 同时作为 project/state 的兼容基准。

        - `project_root`：上下文读取、独占写域校验与 CLI cwd 的边界；
        - `state_root`：WorkspaceManager / Supervisor、协作工作区与全部状态/证据；
        - `project_id`：显式接入身份；缺省时从规范化项目路径派生短期标识。
        没有传新参数时，二者都回落到 `root`，保持既有调用语义不变。
        `worker_id` 是稳定派发者标识，缺省同进程共享；`worker_capacity` 声明
        当前可同时执行的任务槽，缺省1。它不代替Admission的CPU/RAM/GPU预算。
        无槽立即拒绝，不提前领取或创建等待中的任务工作区。
        """
        if (isinstance(worker_capacity, bool) or not isinstance(worker_capacity, int)
                or worker_capacity < 1):
            raise AgentOSError("worker_capacity 必须是正整数")
        if not isinstance(worker_id, str):
            raise AgentOSError("worker_id 必须是字符串")
        # 同一派发进程的不同Runner实例共用槽位，不能用每任务随机session绕过上限。
        self.worker_id = worker_id.strip() or f"runner-{os.getpid()}"
        self.worker_capacity = worker_capacity
        legacy_root = str(root or "").strip()
        self.root = legacy_root
        explicit_project = str(project_root or "").strip()
        explicit_state = str(state_root or "").strip()
        # 只有显式新参数才校验目录；旧 root= 的既有语义原样保留（空串仍表示
        # cwd / AGENTOS_ROOT / 默认存储根，由下游按旧规则解析）。
        self.project_root = normalize_root(explicit_project, "project_root")
        self.state_root = normalize_root(explicit_state, "state_root")
        if not self.project_root and legacy_root:
            self.project_root = os.path.realpath(legacy_root)
        if not self.state_root and legacy_root:
            self.state_root = os.path.realpath(legacy_root)

        explicit_id = str(project_id or "").strip()
        if not explicit_id:
            env_id = os.environ.get("AGENTOS_PROJECT_ID", "").strip()
            env_project = os.environ.get("AGENTOS_PROJECT_ROOT", "").strip()
            # 父环境身份只在它声明的项目根就是本次选中根时才可采用；
            # 显式选了项目 B 却继承父 A 的 ID，会把 A 身份接到 B 上。
            # 未指定任何项目根时保持旧兼容，沿用环境身份。
            if env_id and (
                not self.project_root
                or (
                    env_project
                    and os.path.realpath(env_project) == self.project_root
                )
            ):
                explicit_id = env_id
        self.project_id_explicit = bool(explicit_id)
        if explicit_id:
            self.project_id = validate_request_context_value(
                "x-agentos-project-id", explicit_id
            )
            self.project_id_source = "explicit"
        else:
            self.project_id = derive_project_id(self.project_root)
            self.project_id_source = "derived"

        state_mgr_root = self.state_root
        self.ws_mgr = ws_mgr or workspace_mgr.WorkspaceManager(root=state_mgr_root)
        self.sup = sup or supervisor.Supervisor(ws_mgr=self.ws_mgr, root=state_mgr_root)
        if not self.state_root:
            # 调用方显式注入 ws_mgr 时，用其真实存储根记录状态位置（不改变行为）。
            injected_root = str(getattr(self.ws_mgr, "root", "") or "").strip()
            if injected_root:
                self.state_root = os.path.realpath(injected_root)
        self.gateway_url = gateway_url

    @_budgeted_task
    def _execute(
        self,
        spec: protocol.TaskSpec,
        *,
        model_tier: str = "subordinate",
        max_attempts: int = 2,
        verification_fn: Optional[Callable[[], Tuple[bool, str]]] = None,
        timeout_seconds: float = 120.0,
        executor_fn: Optional[Callable[[List[str], Dict[str, str]], Tuple[int, str, str]]] = None,
        max_turns: Optional[int] = None,
        context_snippets: Optional[List[str]] = None,
        context_budget_bytes: int = DEFAULT_CONTEXT_BUDGET_BYTES,
        require_verification: bool = True,
    ) -> Tuple[protocol.TaskResult, protocol.RunTrace]:
        """按指定规格模型执行任务生命周期。"""
        if max_attempts < 1:
            raise AgentOSError(f"max_attempts 必须 >= 1，收到 {max_attempts}")
        if timeout_seconds <= 0:
            raise AgentOSError(f"timeout_seconds 必须 > 0，收到 {timeout_seconds}")
        if max_turns is not None and max_turns < 1:
            raise AgentOSError(f"max_turns 必须 >= 1，收到 {max_turns}")

        # 片段先校验再登记工作区：越界/超预算时不得留下半成品会话。
        # 上下文边界只由 project_root 决定；state_root 不参与写域放宽。
        snippets, context_bytes = load_context_snippets(
            self.project_root, context_snippets, budget_bytes=context_budget_bytes
        )
        allowed_tools = list(spec.allowed_tools or [])
        tool_names: List[str] = []
        permission_rules: List[str] = []
        if model_tier == "subordinate":
            tool_names, explicit_permission_rules = _partition_allowed_tools(allowed_tools)
            if allowed_tools:
                # 保留旧的“仅权限规则”默认工具语义，但显式空集合不作回退。
                tool_names = tool_names or list(SUBORDINATE_ALLOWED_TOOLS)
                permission_rules = _build_subordinate_permission_rules(
                    self.project_root, spec.owned_files, explicit_permission_rules
                )
        else:
            tool_names = allowed_tools

        prefix = "sup" if model_tier == "superior" else "sub"
        session_id = f"{prefix}-{uuid.uuid4().hex[:12]}"
        run_id = f"run-{uuid.uuid4().hex[:8]}"
        model_alias = f"agentos-{model_tier}"

        # 请求身份在登记任何工作区之前校验：坏头不得产生状态或模型调用。
        request_context: Dict[str, str] = {
            "x-agentos-project-id": validate_request_context_value(
                "x-agentos-project-id", self.project_id
            ),
            "x-agentos-mission-id": validate_request_context_value(
                "x-agentos-mission-id", spec.mission_id
            ),
            "x-agentos-task-id": validate_request_context_value(
                "x-agentos-task-id", spec.task_id
            ),
            "x-agentos-run-id": validate_request_context_value(
                "x-agentos-run-id", run_id
            ),
            # role 只表示本次执行规格，不代表真实 provider/model。
            "x-agentos-role": validate_request_context_value(
                "x-agentos-role", model_tier
            ),
            # fresh 会话 ID 可用于粘滞；不是每请求 ID，也不继承父会话。
            "x-session-id": validate_request_context_value(
                "x-session-id", session_id
            ),
        }
        capability_note = ""
        if self.project_id_explicit:
            capability_note = build_agentos_capability_note(
                project_root=self.project_root,
                state_root=self.state_root,
                project_id=self.project_id,
                mission_id=request_context["x-agentos-mission-id"],
                task_id=request_context["x-agentos-task-id"],
            )

        ws = self.sup.lease_worker(
            session_id=session_id,
            worker_id=self.worker_id,
            capacity=self.worker_capacity,
            task_key=f"{self.project_id}:{spec.mission_id}:{spec.task_id}",
            run_id=run_id,
            model_class=model_tier,
            task_id=spec.task_id,
            owned_files=spec.owned_files,
        )

        status = "FAILED"
        try:
            settings_path = os.path.join(ws.scratch_dir, "settings.json")
            make_worker_settings(
                model_alias,
                settings_path,
                self.gateway_url,
                tier=model_tier,
                request_context=request_context,
            )
            env = make_sanitized_env()
            # CLI启动早期也须使用本次模型/入口，不能等settings加载才覆盖父环境。
            # 复用刚生成的配置，避免进程环境和worker settings形成两套真源。
            with open(settings_path, encoding="utf-8") as settings_file:
                env.update(json.load(settings_file)["env"])
            if _TASK_ADMISSION.get() is not None:
                for key in ("CQ_BATCH_ADMISSION_FD", "CQ_BATCH_ADMISSION_PATH"):
                    if key in os.environ:
                        env[key] = os.environ[key]
                for key in ("CQ_INNER_THREADS", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                            "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
                    env[key] = "1"
            # settings 与子进程 env 同时写：无论平台如何合并，父身份都不会渗入。
            env["ANTHROPIC_CUSTOM_HEADERS"] = build_request_headers(
                request_context, env.get("ANTHROPIC_CUSTOM_HEADERS", "")
            )
            # 子进程只能看到本次选中根与身份；父项目的根/ID 不得渗入。
            # 写域边界仍只由 project_root 决定，state_root 不用于放宽写权限。
            env["AGENTOS_PROJECT_ROOT"] = self.project_root or os.path.realpath(os.getcwd())
            env["AGENTOS_ROOT"] = self.state_root or os.path.realpath(
                persistence.store_root()
            )
            env["AGENTOS_PROJECT_ID"] = self.project_id

            t0 = time.time()
            last_readings: List[str] = []
            last_commands: List[str] = []
            blockers: List[str] = []
            attempt_records: List[Dict[str, Any]] = []
            summary = ""
            total_cost = 0.0
            total_turns = 0
            actual_model = model_alias
            usage_totals = {
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            }
            model_usage_totals: Dict[str, Any] = {}
            cli_session_ids: List[str] = []
            last_execution_ok = False
            last_verification_ok: Optional[bool] = None
            last_knowledge_changes: list[dict[str, Any]] | None = None
            last_knowledge_validation: dict[str, Any] = {
                "status": "UNKNOWN", "content_verified": False,
                "problems": [{"kind": "NOT_DECLARED"}],
            }
            base_prompt = _build_dispatch_prompt(
                spec, snippets, capability_note=capability_note
            )
            status = "FAILED"
            retry_error = ""
            seen_progress: set[str] = set()
            last_failure_class = ""

            def add_blocker(message: str) -> None:
                if message and message not in blockers:
                    blockers.append(message)

            for attempt in range(1, max_attempts + 1):
                attempt_t0 = time.time()
                self.sup.record_heartbeat(session_id, fencing_token=ws.fencing_token)

                goal_prompt = base_prompt
                if attempt > 1:
                    goal_prompt = _retry_prompt(base_prompt, retry_error)

                cmd = [
                    "claude",
                    "--model", model_alias,
                    "--settings", settings_path,
                    "--output-format",
                    "json" if executor_fn is not None else STREAM_JSON_OUTPUT_FORMAT,
                ]
                if executor_fn is None:
                    # 真实 CLI 走 stream-json，才能在任何最终结果之前观察到拒绝事件。
                    cmd.append("--verbose")
                if model_tier == "subordinate":
                    # 与已成功的 bootstrap 一致：空 MCP 配置 + 禁用 slash commands。
                    # 不禁 Hook、不用 --bare/--permission-mode，也不 resume/continue。
                    cmd.extend(
                        [
                            "--strict-mcp-config",
                            "--mcp-config", '{"mcpServers":{}}',
                            "--disable-slash-commands",
                        ]
                    )
                cmd.extend(["-p", goal_prompt])
                if max_turns is not None:
                    cmd.extend(["--max-turns", str(max_turns)])
                cmd.extend(["--tools", ",".join(tool_names)])
                if not allowed_tools:
                    # --tools 只限制内置工具；空集合还须关闭 MCP 工具。
                    cmd.extend(["--disallowedTools", "mcp__*"])
                if model_tier == "subordinate" and permission_rules:
                    # 追加显式权限规则；平台/Hook 的 deny 仍优先于 --allowedTools。
                    cmd.extend(["--allowedTools", *permission_rules])

                prompt_path = os.path.join(ws.artifacts_dir, f"attempt-{attempt}.prompt.txt")
                _atomic_write_text(prompt_path, goal_prompt)

                proc_rc = 1
                stdout = ""
                stderr = ""
                timed_out = False
                denial_evidence: Optional[Dict[str, Any]] = None
                final_result_seen = False
                usage_reported = False
                stream_abort_reason = ""
                executor_exception = False
                event_log_path = os.path.join(
                    ws.artifacts_dir, f"attempt-{attempt}.events.jsonl"
                )
                event_log_truncated = False
                try:
                    if executor_fn is not None:
                        # 同步注入执行器在本进程实际进入调用，不伪造子进程PID。
                        self.sup.confirm_started(
                            session_id, pid=os.getpid(), fencing_token=ws.fencing_token
                        )
                        proc_rc, stdout, stderr = executor_fn(cmd, env)
                        _check_task_resources()
                    else:
                        # 真实 CLI：逐行有界读取 stream-json，拒绝/超时只清理本任务进程组。
                        stream_result = _run_streaming_cli(
                            cmd,
                            env,
                            cwd=self.project_root or None,
                            timeout_seconds=timeout_seconds,
                            event_log_path=event_log_path,
                            on_started=lambda pid: self.sup.confirm_started(
                                session_id, pid=pid, fencing_token=ws.fencing_token
                            ),
                            on_heartbeat=lambda: self.sup.record_heartbeat(
                                session_id, fencing_token=ws.fencing_token
                            ),
                        )
                        proc_rc = int(stream_result.get("returncode") or 0)
                        stdout = str(stream_result.get("stdout") or "")
                        stderr = str(stream_result.get("stderr") or "")
                        timed_out = bool(stream_result.get("timed_out"))
                        denial_evidence = stream_result.get("denial")
                        final_result_seen = bool(stream_result.get("final_result_seen"))
                        usage_reported = bool(stream_result.get("usage_reported"))
                        event_log_truncated = bool(
                            stream_result.get("event_log_truncated")
                        )
                        stream_abort_reason = str(
                            stream_result.get("abort_reason") or ""
                        )
                except ResourceExecutionError as exc:
                    executor_exception = True
                    proc_rc, stdout, stderr = 1, "", str(exc)
                    stream_abort_reason = "resource_budget"
                except subprocess.TimeoutExpired as exc:
                    timed_out = True
                    stdout = exc.stdout or "" if isinstance(exc.stdout, str) else ""
                    stderr = f"[内部超时] 超过 {timeout_seconds}s: {exc}"
                    proc_rc = 1
                    stream_abort_reason = "timeout"
                except Exception as exc:  # executor 异常同样如实记为执行失败
                    executor_exception = True
                    proc_rc = 1
                    stderr = f"executor 异常: {exc}"
                    stdout = ""

                stdout = stdout or ""
                stderr = stderr or ""
                stdout_path = os.path.join(ws.artifacts_dir, f"attempt-{attempt}.stdout.json")
                stderr_path = os.path.join(ws.artifacts_dir, f"attempt-{attempt}.stderr.txt")
                _atomic_write_text(stdout_path, stdout)
                _atomic_write_text(stderr_path, stderr)

                out_json = _parse_cli_output(stdout)
                output_blockers, budget_terminal = _cli_output_blockers(out_json)
                last_knowledge_changes, last_knowledge_validation, knowledge_blockers = (
                    _parse_knowledge_changes(
                        out_json, repo_root=self.project_root or os.getcwd(),
                        required=bool(getattr(spec, "targets", [])),
                    )
                )
                output_blockers.extend(knowledge_blockers)
                budget_terminal = budget_terminal or stream_abort_reason == "resource_budget"
                if out_json:
                    final_result_seen = True
                    usage_reported = usage_reported or _usage_is_reported(out_json)
                cli_session_id = str(out_json.get("session_id") or "")
                if cli_session_id:
                    cli_session_ids.append(cli_session_id)
                is_error = bool(out_json.get("is_error"))
                permission_denials = out_json.get("permission_denials") or []
                if not isinstance(permission_denials, list):
                    permission_denials = [str(permission_denials)]
                if denial_evidence and denial_evidence not in permission_denials:
                    permission_denials.append(denial_evidence)
                subtype = str(out_json.get("subtype") or "")
                num_turns = int(out_json.get("num_turns") or 0)
                total_turns += num_turns if num_turns > 0 else (1 if proc_rc == 0 else 0)
                total_cost += _as_float(out_json.get("total_cost_usd"))
                model_usage = out_json.get("modelUsage") or {}
                if isinstance(model_usage, dict):
                    model_usage_totals.update(model_usage)
                    if model_usage:
                        actual_model = list(model_usage.keys())[0]
                usage_reported = usage_reported or _usage_is_reported(out_json)
                # 缺失 usage 时保留 None 并明确标记未测，绝不伪装成真实 0 费用。
                usage = _extract_usage(out_json) if usage_reported else None
                if usage is not None:
                    for key in usage_totals:
                        usage_totals[key] += usage[key]
                attempt_summary = str(out_json.get("result") or "")
                if attempt_summary:
                    summary = attempt_summary

                execution_ok = (
                    proc_rc == 0
                    and not timed_out
                    and not is_error
                    and not permission_denials
                    and not output_blockers
                    and final_result_seen
                    and denial_evidence is None
                )
                if not final_result_seen and not timed_out and denial_evidence is None:
                    no_result_blocker = (
                        "CLI_OUTPUT_INVALID: 未观察到结构化 type=result 终态"
                    )
                    if no_result_blocker not in output_blockers:
                        output_blockers.append(no_result_blocker)
                attempt_blockers: List[str] = []
                if timed_out:
                    attempt_blockers.append(f"TIMEOUT: 超过 {timeout_seconds}s，已保留部分读数")
                if proc_rc != 0:
                    attempt_blockers.append(f"CLI_EXIT_{proc_rc}: {_short(stderr)}")
                if is_error:
                    attempt_blockers.append(f"CLI_IS_ERROR: subtype={subtype or 'unknown'}")
                if permission_denials:
                    attempt_blockers.append(
                        "PERMISSION_DENIED: " + _short(json.dumps(permission_denials, ensure_ascii=False))
                    )
                attempt_blockers.extend(output_blockers)
                # 明确的 error_max_turns 终态与是否显式传入预算无关：即使调用方
                # 继承平台预算（max_turns=None），也必须记录并立即停止，不换会话重试。
                # 数字比较只作为终态标记缺失时的补充判据。
                turn_limit_reached = bool(
                    subtype == "error_max_turns"
                    or (
                        not execution_ok
                        and max_turns is not None
                        and num_turns
                        and num_turns >= max_turns
                    )
                )
                if turn_limit_reached:
                    budget_label = (
                        f"轮数预算 {max_turns} 已触顶"
                        if max_turns is not None
                        else "平台轮数预算已触顶（调用方未指定显式轮数上限）"
                    )
                    attempt_blockers.append(
                        f"TURN_LIMIT_REACHED: {budget_label}，已保留部分读数"
                    )
                for message in attempt_blockers:
                    add_blocker(message)

                v_ok: Optional[bool] = None
                v_reading = ""
                # 权限拒绝是权限边界信号：绝不调用 verifier，也绝不换会话重试，
                # 否则等于把被拒动作交给父进程验证器执行。
                if verification_fn is not None and not permission_denials:
                    try:
                        raw_verification = verification_fn()
                        _check_task_resources()
                        if (
                            not isinstance(raw_verification, tuple)
                            or len(raw_verification) != 2
                            or not isinstance(raw_verification[0], bool)
                        ):
                            v_ok = False
                            v_reading = (
                                "verification_fn 返回值必须为 (bool, reading)；"
                                f"收到 {raw_verification!r}"
                            )
                        else:
                            v_ok, v_reading = raw_verification
                    except ResourceExecutionError as exc:
                        budget_terminal = True
                        v_ok, v_reading = False, f"verification_fn资源错误: {exc}"
                    except Exception as exc:  # 验证器自身异常不得被当成通过
                        v_ok, v_reading = False, f"verification_fn 异常: {exc}"
                    v_reading = str(v_reading)
                    last_commands.append("verification_fn()")
                    last_readings.append(v_reading)

                if verification_fn is None and require_verification:
                    attempt_blockers.append(
                        "ACCEPTANCE_UNVERIFIED: 未提供独立验证，执行成功不能视为已验收交付"
                    )
                    add_blocker(attempt_blockers[-1])

                if verification_fn is not None and v_ok is False:
                    acceptance_message = (
                        "ACCEPTANCE_FAILED: " + _short(v_reading or "独立验证未通过")
                    )
                    attempt_blockers.append(acceptance_message)
                    add_blocker(acceptance_message)
                acceptance_ok = v_ok is True if verification_fn is not None else False
                attempt_ok = execution_ok and acceptance_ok and not turn_limit_reached
                if verification_fn is None and not require_verification:
                    # 兼容既有 superior 行为：执行成功即返回 SUCCESS，但收据明确标为未验收。
                    attempt_ok = execution_ok and not turn_limit_reached
                if (
                    not attempt_ok
                    and not turn_limit_reached
                    and max_turns is not None
                    and num_turns >= max_turns
                ):
                    turn_limit_reached = True
                    attempt_blockers.append(
                        f"TURN_LIMIT_REACHED: 轮数预算 {max_turns} 已触顶，已保留部分读数"
                    )
                    add_blocker(attempt_blockers[-1])

                failure_class = _attempt_failure_class(
                    proc_rc=proc_rc,
                    timed_out=timed_out,
                    executor_exception=executor_exception,
                    denial=bool(permission_denials or denial_evidence),
                    budget_terminal=budget_terminal,
                    turn_limit_reached=turn_limit_reached,
                    subtype=subtype,
                    is_error=is_error,
                    output_blockers=output_blockers,
                    final_result_seen=final_result_seen,
                    attempt_ok=attempt_ok,
                )
                progress_marker = _progress_marker(
                    out_json, stdout, stderr, v_reading, verification_ok=v_ok
                )
                no_new_progress = not attempt_ok and progress_marker in seen_progress
                seen_progress.add(progress_marker)
                if no_new_progress:
                    attempt_blockers.append(
                        "NO_NEW_PROGRESS: 本轮与此前执行没有可观测新增进度，停止 fresh 重试"
                    )
                    add_blocker(attempt_blockers[-1])
                if failure_class:
                    last_failure_class = failure_class

                last_execution_ok = execution_ok
                last_verification_ok = v_ok
                attempt_duration = time.time() - attempt_t0
                attempt_records.append(
                    {
                        "attempt": attempt,
                        "cli_session_id": cli_session_id,
                        "usage": usage,
                        "usage_reported": usage_reported,
                        "usage_incomplete": not usage_reported,
                        "usage_note": "" if usage_reported else USAGE_INCOMPLETE_NOTE,
                        "model_usage": model_usage,
                        "total_cost_usd": _as_float(out_json.get("total_cost_usd")),
                        "cost_basis": COST_BASIS_UNKNOWN_CLI_ESTIMATE,
                        "costBasis": "unknown",
                        "is_error": is_error,
                        "permission_denials": permission_denials,
                        "final_result_seen": final_result_seen,
                        "abort_reason": stream_abort_reason,
                        "event_log_path": event_log_path if executor_fn is None else "",
                        "event_log_truncated": event_log_truncated,
                        "subtype": subtype,
                        "num_turns": num_turns,
                        "exit_code": proc_rc,
                        "execution_ok": execution_ok,
                        "failure_class": failure_class,
                        "progress_marker": progress_marker,
                        "no_new_progress": no_new_progress,
                        "verification": {"ok": v_ok, "reading": _short(v_reading)},
                        "knowledge_changes": last_knowledge_changes,
                        "knowledge_writeback": last_knowledge_validation,
                        "failure_reasons": attempt_blockers,
                        "timed_out": timed_out,
                        "turn_limit_reached": turn_limit_reached,
                        "prompt_path": prompt_path,
                        "prompt_bytes": len(goal_prompt.encode("utf-8")),
                        "stdout_path": stdout_path,
                        "stderr_path": stderr_path,
                        "duration_seconds": attempt_duration,
                    }
                )

                if attempt_ok:
                    # 只有最终 attempt 的验收决定交付；历史失败保留在收据 attempts 中。
                    status = "SUCCESS"
                    blockers = []
                    last_failure_class = ""
                    break

                # 权限拒绝、预算终态、外部等待、轮数触顶不得通过换会话重试。
                if failure_class in {
                    FAILURE_PERMISSION_DENIED,
                    FAILURE_BUDGET_EXHAUSTED,
                    FAILURE_EXTERNAL_WAIT,
                }:
                    break
                if no_new_progress or verification_fn is None or attempt >= max_attempts:
                    break
                if failure_class not in {
                    FAILURE_TECHNICAL_CRASH,
                    FAILURE_MODEL_SELF_TERMINATED,
                    FAILURE_INVALID_OUTPUT,
                    FAILURE_VERIFICATION,
                }:
                    break

                if not execution_ok:
                    retry_error = "; ".join(attempt_blockers) or _short(stderr)
                else:
                    retry_error = v_reading

            if summary:
                summary = _short(summary, MAX_SUMMARY_CHARS)
            else:
                summary = _short(
                    "执行失败: " + ("; ".join(blockers) if blockers else stderr or "无输出"),
                    MAX_SUMMARY_CHARS,
                )

            total_duration = time.time() - t0
            if verification_fn is not None:
                acceptance_status = "PASSED" if last_verification_ok else "FAILED"
            else:
                acceptance_status = "NOT_VERIFIED"

            usage_complete = bool(attempt_records) and all(
                bool(record.get("usage_reported")) for record in attempt_records
            )
            token_usage = {
                **usage_totals,
                "total_cost_usd": total_cost,
                "cost_basis": COST_BASIS_UNKNOWN_CLI_ESTIMATE,
                "costBasis": "unknown",
                "usage_complete": usage_complete,
                "usage_note": "" if usage_complete else USAGE_INCOMPLETE_NOTE,
                "model_usage": model_usage_totals,
                "cli_session_ids": cli_session_ids,
            }

            receipt = {
                "task_id": spec.task_id,
                "mission_id": spec.mission_id,
                "worker_session_id": session_id,
                "worker_run_id": run_id,
                "model_tier": model_tier,
                "model_alias": model_alias,
                "gateway_url": self.gateway_url,
                # 项目与状态分离时，两项都留真实路径；request_context 是实际注入值。
                "project_root": self.project_root,
                "state_root": self.state_root,
                "project_id": self.project_id,
                "project_id_source": self.project_id_source,
                "request_context": dict(request_context),
                "started_at": t0,
                "finished_at": time.time(),
                "duration_seconds": total_duration,
                "cost_basis": COST_BASIS_UNKNOWN_CLI_ESTIMATE,
                "costBasis": "unknown",
                "selected_context": {
                    "budget_bytes": context_budget_bytes,
                    "total_bytes": context_bytes,
                    "snippets": [snippet["meta"] for snippet in snippets],
                },
                "attempts": attempt_records,
                "aggregated_usage": usage_totals,
                "usage_complete": usage_complete,
                "usage_note": token_usage["usage_note"],
                "acceptance": {
                    "required": bool(require_verification or verification_fn is not None),
                    "verified": bool(last_verification_ok) if verification_fn is not None else False,
                    "status": acceptance_status,
                },
                "execution_ok": last_execution_ok,
                "failure_class": last_failure_class,
                "knowledge_changes": last_knowledge_changes,
                "knowledge_writeback": last_knowledge_validation,
                "final_status": status,
                "blockers": blockers,
            }
            lease = _TASK_ADMISSION.get()
            receipt["resource_management"] = ({
                "status": "MANAGED", "request": spec.resource_request,
                "metrics": lease.metrics(),
                "gpu_io_scope": "阶段消费者另行准入，不代表全入口GPU/IO已受控",
            } if lease is not None else {"status": "UNMANAGED"})
            receipt_path = os.path.join(ws.artifacts_dir, "dispatch_receipt.json")
            persistence.atomic_write_json(receipt_path, receipt)

            # 保存执行检查点
            ckpt_data = {
                "task_id": spec.task_id,
                "status": status,
                "summary": summary,
                "attempts": len(attempt_records),
                "duration": total_duration,
                "execution_ok": last_execution_ok,
                "acceptance": receipt["acceptance"],
                "receipt_path": receipt_path,
            }
            self.ws_mgr.save_checkpoint(session_id, ckpt_data, ws.fencing_token)

            evidence_paths = [
                receipt_path,
                os.path.join(ws.artifacts_dir, "result.json"),
                os.path.join(ws.artifacts_dir, "trace.json"),
            ]
            for record in attempt_records:
                evidence_paths.extend(
                    [record["prompt_path"], record["stdout_path"], record["stderr_path"]]
                )
                event_log = record.get("event_log_path")
                if event_log and os.path.isfile(event_log):
                    evidence_paths.append(event_log)

            result = protocol.TaskResult(
                task_id=spec.task_id,
                status=status,
                summary=summary,
                modified_files=spec.owned_files,
                verification_commands=last_commands,
                verification_readings=last_readings,
                evidence_paths=evidence_paths,
                token_usage=token_usage,
                blockers=blockers,
                # 任务发布归属 Mission 代际；workspace trace/checkpoint 仍用自身代际。
                # 未绑定任务租约的旧调用保留原 workspace token 行为。
                fencing_token=spec.fencing_token or ws.fencing_token,
                knowledge_changes=last_knowledge_changes,
            )

            trace = protocol.RunTrace(
                run_id=run_id,
                session_id=session_id,
                incarnation=ws.incarnation,
                model_used=actual_model,
                turn_count=total_turns,
                duration_seconds=total_duration,
                total_cost_usd=total_cost,
                exit_code=0 if status == "SUCCESS" else 1,
                fencing_token=ws.fencing_token,
            )

            res_path = os.path.join(ws.artifacts_dir, "result.json")
            tr_path = os.path.join(ws.artifacts_dir, "trace.json")
            persistence.atomic_write_json(res_path, result.to_dict())
            persistence.atomic_write_json(tr_path, trace.to_dict())
            return result, trace
        finally:
            # 释放本会话的活跃工作区声明，否则后续同文件派发会被误判为所有权冲突。
            # 协作租约登记在 state_root；若调用方显式注入 ws_mgr 且未给 state_root，
            # 回落到其真实存储根，避免在错误目录留下未释放声明。
            release_root = self.state_root or getattr(self.ws_mgr, "root", "") or ""
            try:
                for row in coop_workspace.list_workspaces(active_only=True, root=release_root):
                    if row.get("session_id") == session_id:
                        coop_workspace.release_workspace(
                            row["workspace_id"], root=release_root
                        )
            except Exception:
                pass
            self.sup.close_session(
                session_id, reason=status, fencing_token=ws.fencing_token
            )

    def execute_subordinate(
        self,
        spec: protocol.TaskSpec,
        *,
        max_attempts: int = 2,
        verification_fn: Optional[Callable[[], Tuple[bool, str]]] = None,
        timeout_seconds: float = 120.0,
        executor_fn: Optional[Callable[[List[str], Dict[str, str]], Tuple[int, str, str]]] = None,
        max_turns: Optional[int] = None,
        context_snippets: Optional[List[str]] = None,
        context_budget_bytes: int = DEFAULT_CONTEXT_BUDGET_BYTES,
        require_verification: bool = True,
    ) -> Tuple[protocol.TaskResult, protocol.RunTrace]:
        """由 subordinate 规格模型执行任务生命周期。

        缺独立验证时不得返回 SUCCESS（执行成功 != 验收通过）。
        """
        return self._execute(
            spec=spec,
            model_tier="subordinate",
            max_attempts=max_attempts,
            verification_fn=verification_fn,
            timeout_seconds=timeout_seconds,
            executor_fn=executor_fn,
            max_turns=max_turns,
            context_snippets=context_snippets,
            context_budget_bytes=context_budget_bytes,
            require_verification=require_verification,
        )

    def execute_superior(
        self,
        spec: protocol.TaskSpec,
        *,
        max_attempts: int = 2,
        verification_fn: Optional[Callable[[], Tuple[bool, str]]] = None,
        timeout_seconds: float = 300.0,
        executor_fn: Optional[Callable[[List[str], Dict[str, str]], Tuple[int, str, str]]] = None,
        max_turns: Optional[int] = None,
        context_snippets: Optional[List[str]] = None,
        context_budget_bytes: int = DEFAULT_CONTEXT_BUDGET_BYTES,
        require_verification: bool = False,
    ) -> Tuple[protocol.TaskResult, protocol.RunTrace]:
        """由 superior 规格模型执行任务生命周期（默认保持既有执行语义）。"""
        return self._execute(
            spec=spec,
            model_tier="superior",
            max_attempts=max_attempts,
            verification_fn=verification_fn,
            timeout_seconds=timeout_seconds,
            executor_fn=executor_fn,
            max_turns=max_turns,
            context_snippets=context_snippets,
            context_budget_bytes=context_budget_bytes,
            require_verification=require_verification,
        )

    def execute_task(
        self,
        spec: protocol.TaskSpec,
        *,
        model_class: Optional[str] = None,
        **kwargs,
    ) -> Tuple[protocol.TaskResult, protocol.RunTrace]:
        """统一任务执行入口。"""
        tier = (model_class or spec.target_model_tier or "subordinate").lower()
        if tier == "superior":
            return self.execute_superior(spec, **kwargs)
        return self.execute_subordinate(spec, **kwargs)

    def escalate_to_superior(
        self,
        spec: protocol.TaskSpec,
        failure_result: protocol.TaskResult,
    ) -> protocol.MessageEnvelope:
        """向 superior 规格发起仲裁/决策升级请求。"""
        req_msg = protocol.MessageEnvelope(
            sender=f"subordinate:{spec.task_id}",
            recipient="superior",
            message_type="DECISION_REQUEST",
            task_id=spec.task_id,
            priority="HIGH",
            body={
                "task_spec": spec.to_dict(),
                "failure_summary": failure_result.summary,
                "readings": failure_result.verification_readings,
                "reason": "Subordinate autonomous retry exhausted or permission blocker encountered",
            },
        )
        return req_msg
