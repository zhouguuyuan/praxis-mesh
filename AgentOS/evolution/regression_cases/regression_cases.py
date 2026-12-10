"""回归案例：**事故的可执行复现**，不是一句「以后注意」。

⭐ 用户设计 §3.8：`regression_cases/` 只登记「场景 + 追溯关系」，
实际执行复用既有测试通道（`verification/e2e/` 或普通 pytest），⛔ 不另造测试框架。

每条案例必须能回答三件事：
1. 复现的是哪个事故（`incident_id` 必须存在）；
2. 用哪条命令、哪个 `test_*` 判据；
3. 判据现在是否仍然存在（文件被删/改名 ⇒ `MISSING`，⛔ 不沿用旧结论）。
"""
from __future__ import annotations

import ast
import fcntl
import hashlib
import os
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone

from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import now, require_text
from AgentOS.reality import workspace

SCHEMA = "agentos.regression-case/1"
_ID = re.compile(r"^REG-[0-9]{4}$")


def _dir(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "evolution", "regression")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, case_id: str) -> str:
    if not isinstance(case_id, str) or not _ID.fullmatch(case_id):
        raise AgentOSError(f"回归案例 id 形如 REG-0001，收到 {case_id!r}")
    return os.path.join(_dir(root), f"{case_id}.json")


def _constant_truth(node: ast.AST):
    """字面量的真值；非常量返回 `None`。用于识别恒真断言与死分支。"""
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return bool(node.elts)
    if isinstance(node, ast.Dict):
        return bool(node.keys)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        inner = _constant_truth(node.operand)
        return None if inner is None else not inner
    return None


def _unreachable_branch(node: ast.AST) -> bool:
    """`if False:` / `while 0:` / `if TYPE_CHECKING:` 的执行体静态不可能运行。"""
    if _constant_truth(node) is False:
        return True
    return isinstance(node, ast.Name) and node.id == "TYPE_CHECKING"


def _has_assertion(node: ast.AST) -> bool:
    """只检查当前测试**可达执行体**里的断言形态；嵌套定义与恒真断言不计入。

    ⛔ `assert True` / `if False: assert False` 都永远不会失败 ⇒ 不得算「可伪证」。
    """
    pending = list(getattr(node, "body", ()))
    while pending:
        child = pending.pop()
        if isinstance(child, ast.Assert):
            if _constant_truth(child.test) is True:
                continue
            return True
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(child, (ast.If, ast.While)) and _unreachable_branch(child.test):
            pending.extend(child.orelse)
            continue
        if isinstance(child, ast.Call):
            func = child.func
            name = (func.attr if isinstance(func, ast.Attribute)
                    else func.id if isinstance(func, ast.Name) else "")
            if name.startswith("assert") or name in ("raises", "fail"):
                return True
        pending.extend(ast.iter_child_nodes(child))
    return False


def _execution_passed(exit_code, timed_out: bool, before_sha256: str, after_sha256: str,
                      stdout: bytes, stderr: bytes) -> tuple[bool, str]:
    """pytest 退出码 0 不等于判据通过：skipped / xfailed / 空收集同样返回 0。"""
    if timed_out:
        return False, "执行超时"
    if before_sha256 != after_sha256:
        return False, "执行期间源文件发生变化"
    if exit_code != 0:
        return False, f"pytest 退出码 {exit_code}"
    text = (stdout + b"\n" + stderr).decode("utf-8", "replace")
    if "no tests ran" in text:
        return False, "没有测试被执行"
    non_pass = re.search(r"\b\d+ (?:skipped|xfailed|xpassed|deselected|errors?|failed)\b", text)
    if non_pass:
        return False, f"执行含非通过结果：{non_pass.group(0)}"
    passed = re.search(r"\b([1-9][0-9]*) passed\b", text)
    if not passed:
        return False, "输出未证明有测试通过"
    return True, f"{passed.group(1)} passed"


def _pytest_node(path: str, test: str) -> str:
    """Return an exact pytest node id for module-level or unittest-style tests."""
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    classes = [node.name for node in ast.walk(tree)
               if isinstance(node, ast.ClassDef)
               and any(isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and child.name == test for child in node.body)]
    if len(classes) > 1:
        raise AgentOSError(f"{path} 中有多个类定义 {test}；需提供唯一测试路径")
    suffix = f"::{classes[0]}::{test}" if classes else f"::{test}"
    return f"{path}{suffix}"


def _falsifiable(source: str, test: str) -> tuple[str, str]:
    """返回 `(状态码, 说明)`：`OK` / `NO_ASSERTION` / `MISSING_TEST` / `AMBIGUOUS_TEST` / `UNPARSABLE`。

    ⛔ 只接受模块级测试函数或类的直接方法；嵌套定义不能映射到 pytest node id。
    调用方按状态码分支，不得从说明文字里找关键词。
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return "UNPARSABLE", f"无法解析：{exc.msg}"
    candidates = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == test:
            candidates.append(node)
        elif isinstance(node, ast.ClassDef):
            candidates.extend(child for child in node.body
                             if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                             and child.name == test)
    if not candidates:
        return "MISSING_TEST", f"没有模块级或类直接方法 {test} 判据"
    if len(candidates) > 1:
        return "AMBIGUOUS_TEST", f"存在多个可定位的 {test} 定义"
    if _has_assertion(candidates[0]):
        return "OK", ""
    return "NO_ASSERTION", f"{test} 体内未发现显式断言；静态检查无法证明该测试可失败"


def register(*, incident_id: str, path: str, test: str, root: str = "",
             by: str = "") -> dict:
    from AgentOS.evolution import incidents as incident_mod

    incident_mod.get(incident_id, root)                # 不存在则抛，⛔ 不留悬空追溯
    full = os.path.abspath(require_text(path, "--path"))
    test = require_text(test, "--test")
    if not re.fullmatch(r"test_[A-Za-z0-9_]+", test):
        raise AgentOSError(f"--test 必须是 test_* 判据名，收到 {test!r}")
    if not os.path.isfile(full):
        raise AgentOSError(f"回归文件不存在：{path}")
    with open(full, encoding="utf-8") as handle:
        source = handle.read()
    state, why = _falsifiable(source, test)
    if state != "OK":
        raise AgentOSError(f"{path}：{why} ⇒ 无法为假，不能充当回归")
    directory = _dir(root)
    with open(os.path.join(directory, ".ids.lock"), "a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            serials = [int(name[4:8]) for name in os.listdir(directory)
                       if re.fullmatch(r"REG-[0-9]{4}\.json", name)]
            serial = max([persistence.id_highwater(directory), *serials]) + 1
            if serial > 9999:
                raise AgentOSError("REG 编号已用尽")
            persistence.set_id_highwater(directory, serial)
            case_id = f"REG-{serial:04d}"
            row = {"schema": SCHEMA, "case_id": case_id, "incident_id": incident_id,
                   "path": full, "test": test,
                   "source_revision": workspace.revision(persistence.REPO_ROOT),
                   "registered_at": now(), "registered_by": by}
            persistence.atomic_write_json(_path(root, case_id), row)
            return row
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def get(case_id: str, root: str = "") -> dict:
    return persistence.read_json(_path(root, case_id))


def list_cases(root: str = "") -> list[dict]:
    return [persistence.read_json(os.path.join(_dir(root), name))
            for name in sorted(os.listdir(_dir(root)))
            if re.fullmatch(r"REG-[0-9]{4}\.json", name)]


def status(case_id: str, root: str = "") -> dict:
    """判据现在还在不在、还能不能变红：`ALIVE` / `MISSING` / `RENAMED` / `NO_ASSERTION`。"""
    row = get(case_id, root)
    if not os.path.isfile(row["path"]):
        return {"case_id": case_id, "status": "MISSING", "detail": "回归文件已不存在"}
    with open(row["path"], encoding="utf-8") as handle:
        source = handle.read()
    state, why = _falsifiable(source, row["test"])
    if state == "MISSING_TEST":
        return {"case_id": case_id, "status": "RENAMED",
                "detail": f"{row['path']} 中已没有 {row['test']}"}
    if state != "OK":
        return {"case_id": case_id, "status": state, "detail": why}
    return {"case_id": case_id, "status": "ALIVE", "detail": "",
            "current_revision": workspace.revision(persistence.REPO_ROOT),
            "registered_revision": row.get("source_revision", "")}


def execute(case_id: str, root: str = "", *, repo_root: str = "",
            timeout: int = 120) -> dict:
    """执行已登记的单个 pytest 判据并保存独立运行记录。"""
    row = get(case_id, root)
    current = status(case_id, root)
    if current["status"] != "ALIVE":
        raise AgentOSError(f"回归案例当前不可执行：{current['status']}：{current['detail']}")
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        raise AgentOSError("--timeout 必须是正整数秒")
    repo_root = os.path.realpath(os.path.abspath(repo_root or persistence.REPO_ROOT))
    path = os.path.realpath(row["path"])
    try:
        inside_repo = os.path.commonpath((repo_root, path)) == repo_root
    except ValueError:
        inside_repo = False
    if not inside_repo:
        raise AgentOSError(f"回归文件越出仓库根目录：{row['path']}")

    with open(path, "rb") as handle:
        before_sha256 = hashlib.sha256(handle.read()).hexdigest()
    argv = [sys.executable, "-m", "pytest", _pytest_node(path, row["test"]), "-q"]
    started = time.monotonic()
    try:
        completed = subprocess.run(argv, cwd=repo_root, capture_output=True,
                                   timeout=timeout, check=False)
        exit_code = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        exit_code = None
        stdout, stderr = exc.stdout or b"", exc.stderr or b""
        timed_out = True
    except OSError as exc:
        raise AgentOSError(f"pytest 无法启动：{type(exc).__name__}: {exc}") from exc
    duration = round(time.monotonic() - started, 3)
    with open(path, "rb") as handle:
        after_sha256 = hashlib.sha256(handle.read()).hexdigest()
    output_sha256 = hashlib.sha256(stdout + b"\0" + stderr).hexdigest()
    passed, pass_detail = _execution_passed(
        exit_code, timed_out, before_sha256, after_sha256, stdout, stderr)
    run_id = "RGR-" + uuid.uuid4().hex[:16]
    record = {
        "schema": "agentos.regression-execution/1", "run_id": run_id,
        "case_id": case_id, "incident_id": row["incident_id"], "argv": argv,
        "repo_root": repo_root, "source_revision": workspace.revision(repo_root),
        "source_sha256_before": before_sha256, "source_sha256_after": after_sha256,
        "exit_code": exit_code, "timed_out": timed_out, "timeout_seconds": timeout,
        "duration_seconds": duration, "passed": passed, "pass_detail": pass_detail,
        "output_sha256": output_sha256,
        "stdout_tail": stdout[-2000:].decode("utf-8", "replace"),
        "stderr_tail": stderr[-2000:].decode("utf-8", "replace"),
        "observed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    record["status"] = ("PASS" if passed else "TIMEOUT" if timed_out else
                        "SOURCE_CHANGED" if before_sha256 != after_sha256 else "FAIL")
    directory = os.path.join(_dir(root), "runs", case_id)
    os.makedirs(directory, exist_ok=True)
    artifact = os.path.join(directory, f"{run_id}.json")
    persistence.atomic_write_json(artifact, record)
    return {**record, "artifact": artifact}


def audit(root: str = "", *, execute_tests: bool = False,
          repo_root: str = "", timeout: int = 120) -> list[dict]:
    """检查 CLOSED 事故的回归；可选逐项执行判据，而非只查静态存在。"""
    from AgentOS.evolution import incidents as incident_mod

    if execute_tests and (not isinstance(timeout, int) or isinstance(timeout, bool)
                          or timeout <= 0):
        raise AgentOSError("--timeout 必须是正整数秒")
    gaps = []
    cases = list_cases(root)
    by_incident: dict[str, list[dict]] = {}
    for case in cases:
        by_incident.setdefault(case["incident_id"], []).append(case)
        state = status(case["case_id"], root)
        if state["status"] != "ALIVE":
            gaps.append({"kind": "regression-case-not-alive", "case": case["case_id"],
                         "incident": case["incident_id"], "status": state["status"],
                         "detail": state["detail"]})
            continue
        if execute_tests:
            try:
                run = execute(case["case_id"], root, repo_root=repo_root, timeout=timeout)
            except AgentOSError as exc:
                gaps.append({"kind": "regression-case-execution-unavailable",
                             "case": case["case_id"], "incident": case["incident_id"],
                             "detail": str(exc)})
            else:
                if not run["passed"]:
                    gaps.append({"kind": "regression-case-execution-failed",
                                 "case": case["case_id"], "incident": case["incident_id"],
                                 "status": run["status"], "artifact": run["artifact"]})
    for incident in incident_mod.list_incidents(root):
        if incident.get("status") != "CLOSED":
            continue
        if not by_incident.get(incident["incident_id"]):
            gaps.append({"kind": "closed-incident-without-regression-case",
                         "incident": incident["incident_id"],
                         "detail": "事故已关闭但没有登记可执行回归案例"})
        pointer_gap = _close_pointer_gap(incident, root)
        if pointer_gap:
            gaps.append(pointer_gap)
    return gaps


def _close_pointer_gap(incident: dict, root: str) -> dict | None:
    """关闭依据本身也要复核：指针对准的判据失效时，不得靠另登记的案例顶替。"""
    pointer = incident.get("regression")
    if not isinstance(pointer, dict) or not pointer.get("path"):
        return {"kind": "closed-incident-without-close-evidence",
                "incident": incident["incident_id"],
                "detail": "关闭记录没有可复核的 regression 判据指针"}
    path = pointer["path"]
    if not os.path.isfile(path):
        return {"kind": "closed-incident-close-evidence-not-alive",
                "incident": incident["incident_id"], "status": "MISSING",
                "detail": f"关闭引用的回归文件已不存在：{path}"}
    with open(path, encoding="utf-8") as handle:
        source = handle.read()
    test = str(pointer.get("criterion") or "").rsplit("::", 1)[-1].strip()
    state, why = _falsifiable(source, test) if re.fullmatch(r"test_[A-Za-z0-9_]+", test) \
        else ("MISSING_TEST", f"关闭 criterion 未指向 test_* 判据：{pointer.get('criterion')!r}")
    if state != "OK":
        return {"kind": "closed-incident-close-evidence-not-alive",
                "incident": incident["incident_id"], "status": state, "detail": why}
    return None
