#!/usr/bin/env python3
"""有界、显式执行的本机对照实验；独立验收，不提供 Agent 推理循环。"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import sys
import time
import uuid

# 源码脚本明确使用同一 checkout 的一方代码；不修改 PYTHONPATH 或原生子进程环境。
_source = Path(__file__).resolve().parents[1]
if __name__ == "__main__" and (_source / "praxismesh" / "sdk.py").is_file():
    sys.path.insert(0, str(_source))

from praxismesh.orchestration import ModelProfile, RuntimeBinding, TaskFeatures, execute_proposal  # noqa: E402
from praxismesh.runtime import RuntimeRequest, runtime_for  # noqa: E402
from praxismesh.sdk import Platform  # noqa: E402

VARIANTS = ("native", "platform", "map", "memory", "routing")
COLLABORATIVE_VARIANTS = ("collaboration", "full")
ALL_VARIANTS = VARIANTS + COLLABORATIVE_VARIANTS
MAX_FILE = 256 * 1024
MAX_FIXTURE = 2 * 1024 * 1024


def fixture_path(value):
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError("fixture 必须使用明确的相对 POSIX 文件路径")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {".", ".."} for part in value.split("/")) or not path.parts:
        raise ValueError("fixture 路径不能逃逸工作目录")
    if path.parts[0] in {".git", ".agentos", ".praxismesh", ".claude", ".codex", ".opencode"} or path.name.startswith(".env"):
        raise ValueError("fixture 不导入 Git/平台/原生权限配置或环境凭据")
    return path


@dataclass(frozen=True)
class BenchmarkCase:
    id: str
    goal: str
    files: dict[str, str]
    memories: tuple[str, ...] = ()
    features: TaskFeatures = field(default_factory=TaskFeatures)
    handoff_goal: str | None = None
    handoff_features: TaskFeatures | None = None

    def __post_init__(self):
        if not isinstance(self.id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", self.id):
            raise ValueError("case id 必须是非敏感的简短标识")
        if not isinstance(self.goal, str) or not self.goal.strip() or len(self.goal) > 4000:
            raise ValueError("goal 必须是 1–4000 字符的明确目标")
        if not isinstance(self.files, dict) or not 1 <= len(self.files) <= 128:
            raise ValueError("每例需 1–128 个显式 fixture 文件，不自动复制业务仓库")
        total = 0
        for name, content in self.files.items():
            fixture_path(name)
            if not isinstance(content, str) or len(content.encode("utf-8")) > MAX_FILE:
                raise ValueError("fixture 内容须为不超过 256 KiB 的文本")
            total += len(content.encode("utf-8"))
        if total > MAX_FIXTURE:
            raise ValueError("单例 fixture 总预算为 2 MiB")
        if not isinstance(self.features, TaskFeatures):
            raise ValueError("features 须为 TaskFeatures")
        if isinstance(self.memories, str) or len(self.memories) > 10 or any(
            not isinstance(value, str) or not value.strip() or len(value) > 4000 for value in self.memories
        ):
            raise ValueError("显式 seeded memories 最多十条，每条 1–4000 字符")
        if self.handoff_goal is not None and (
            not isinstance(self.handoff_goal, str) or not self.handoff_goal.strip()
            or len(self.handoff_goal) > 4000 or self.handoff_goal.strip() == self.goal.strip()
        ):
            raise ValueError("handoff_goal 须为 1–4000 字符的独立子目标，不能把重复原目标包装成协作")
        if self.handoff_features is not None and not isinstance(self.handoff_features, TaskFeatures):
            raise ValueError("handoff_features 须为显式 TaskFeatures 或 None")
        object.__setattr__(self, "files", dict(self.files))
        object.__setattr__(self, "memories", tuple(self.memories))


@dataclass(frozen=True)
class Verification:
    goal_verified: bool | None
    evidence: str | None = None

    def __post_init__(self):
        if type(self.goal_verified) not in (bool, type(None)):
            raise ValueError("独立验收须明确 true/false/null")
        if self.goal_verified is True and (not isinstance(self.evidence, str) or not self.evidence.strip()):
            raise ValueError("验收成功需要独立事实证据，不接受退出码或 Agent 自报")


def private_json(path, value):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)


def append_json(path, value):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n")


def observations(result, home):
    """只读取自有进程日志中的事实；不从 token、alias 或候选数量推导成本/复用。"""
    observed = {"permission_denied": False, "usage": [], "native_receipt": None,
                "reported_cost_usd": None, "observations_truncated": False, "events_complete": True}
    filename = result.get("events_path")
    if not filename:
        observed["events_complete"] = False
        return observed
    path = Path(filename).resolve()
    if not path.is_relative_to(home.resolve()):
        raise ValueError("原始事件路径不属于本实验状态目录")
    with path.open("rb") as stream:
        while line := stream.readline(4 * 1024 * 1024 + 1):
            if len(line) > 4 * 1024 * 1024:
                observed["observations_truncated"] = True
                observed["events_complete"] = False
                break
            event = json.loads(line)
            payload = event.get("payload", {})
            if event.get("kind") == "permission.denied":
                observed["permission_denied"] = True
            if event.get("kind") == "runtime.native_event":
                error = payload.get("error")
                code = error.get("code") if isinstance(error, dict) else None
                if payload.get("permission_denials") or code in {"permission_required", "permission_denied"}:
                    observed["permission_denied"] = True
            if event.get("kind") == "usage.updated":
                if len(observed["usage"]) < 100 and len(line) <= 65536:
                    observed["usage"].append(payload)
                else:
                    observed["observations_truncated"] = True
            if event.get("kind") == "agent.turn_ended":
                if len(line) <= 65536:
                    observed["native_receipt"] = payload
                    reported = payload.get("total_cost_usd")
                    if type(reported) in (int, float) and math.isfinite(reported) and reported >= 0:
                        observed["reported_cost_usd"] = reported
                else:
                    observed["observations_truncated"] = True
    return observed


def observe_safely(result, home):
    try:
        return observations(result, home)
    except Exception as exc:
        return {"permission_denied":False, "events_complete":False,
                "observations_error":{"type":type(exc).__name__, "message":str(exc)}}


def collaborative_run(api, parent, case, workspace, *, runtime, model, timeout,
                      bindings, profiles, routed, handoff_verifier):
    """显式两阶段宿主计划；真实验收后经现有 Task.complete/depend 交付，不生成规划循环。"""
    stages, handoff, error, interrupted = [], None, None, None
    permission_denied = False

    def dispatch(task, features, name):
        stage = {"stage":name, "task_id":task.id, "run_id":None, "status":"unknown",
                 "native_started":None, "result":{}}
        stages.append(stage)
        started = time.monotonic()
        try:
            run = (api.run_adaptive(task.id, features, bindings=bindings, profiles=profiles, transport="native")
                   if routed else api.run(task.id, runtime, model=model, timeout=timeout))
        except BaseException:
            actual = api.tasks.runs(task.id)
            if len(actual) == 1:
                run = actual[0]
            else:
                raise
            stage.update(run_id=run.id, status=run.status, result=run.result,
                         native_started=False if run.result.get("execution_kind") == "in_process" else run.result.get("native_started"))
            raise
        else:
            stage.update(run_id=run.id, status=run.status, result=run.result,
                         native_started=False if run.result.get("execution_kind") == "in_process" else run.result.get("native_started"))
        finally:
            stage["elapsed_seconds"] = time.monotonic() - started
            stage["observations"] = observe_safely(stage["result"], api.store.home)
        return stage

    try:
        child = api.tasks.create(parent.workspace_id, case.handoff_goal,
                                 acceptance=["benchmark_handoff_artifacts"], slice_id=parent.slice_id)
        api.tasks.message(parent.id, child.id, case.handoff_goal, operation="delegate")
        first = dispatch(child, case.handoff_features or case.features, "handoff")
        observed = first["observations"]
        if (first["status"] != "succeeded" or observed.get("permission_denied")
                or (first["native_started"] is not False and not observed.get("events_complete", False))):
            raise ValueError("子阶段未获得可核实的成功 Run；保留事实，不启动协调阶段")
        verdict = handoff_verifier(case, workspace)
        if not isinstance(verdict, Verification):
            raise ValueError("handoff_verifier 必须返回独立 Verification")
        handoff = {"goal_verified":verdict.goal_verified, "evidence":verdict.evidence}
        if verdict.goal_verified is not True:
            raise ValueError("委派工件尚未独立验收，不完成源 Task 或启动协调阶段")
        if len(verdict.evidence) > 4000:
            raise ValueError("handoff 验收摘要不能超过 4000 字符，不截断或复制完整 transcript")
        api.tasks.complete(child.id, {"benchmark_handoff_artifacts":verdict.evidence})
        api.tasks.depend(parent.id, child.id, verdict.evidence)
        api.tasks.message(child.id, parent.id, verdict.evidence, operation="progress")
        # Platform.run 构建上下文时真实读取依赖摘要；源 Task 已正式完成才可消费。
        dispatch(parent, case.features, "coordinator")
    except BaseException as exc:
        error = {"type":type(exc).__name__, "message":str(exc)}
        permission_denied = isinstance(exc, PermissionError)
        if not isinstance(exc, Exception):
            interrupted = exc
    last = stages[-1] if stages else {"result":{}, "status":"unknown"}
    starts = [stage["native_started"] for stage in stages]
    usage = [item for stage in stages for item in stage["observations"].get("usage", [])]
    costs = [stage["observations"].get("reported_cost_usd") for stage in stages]
    combined = {
        "permission_denied":permission_denied or any(stage["observations"].get("permission_denied") for stage in stages),
        "events_complete":all(stage["native_started"] is False or stage["observations"].get("events_complete", False) for stage in stages),
        "usage":usage[:100], "native_receipt":last.get("observations", {}).get("native_receipt"),
        "reported_cost_usd":sum(costs) if costs and all(cost is not None for cost in costs) else None,
        "observations_truncated":len(usage) > 100 or any(stage["observations"].get("observations_truncated", False) for stage in stages),
    }
    return {"stages":stages, "handoff_verification":handoff, "error":error, "interrupted":interrupted,
            "result":last["result"], "state":last["status"], "observations":combined,
            "native_started":True if True in starts else (None if None in starts else False),
            "native_invocations":None if None in starts else sum(value is True for value in starts),
            "ready_for_verifier":len(stages) == 2 and error is None,
            "halt":any(stage["status"] in {"blocked", "unknown"} for stage in stages)}


def run_benchmark(cases, output, *, runtime, model=None, variants=("native", "platform"),
                  execute=False, verifier=None, runtime_factory=None, timeout=30,
                  bindings=None, profiles=(), max_runs=5, handoff_verifier=None,
                  context_index_factory=None):
    """默认只计划；每例各变体为预先声明的独立实验，不根据失败安排重试。"""
    cases, variants, profiles = tuple(cases), tuple(variants), tuple(profiles)
    if type(execute) is not bool or type(max_runs) is not int or not 1 <= max_runs <= 25:
        raise ValueError("execute 须明确 bool，max_runs 为 1–25")
    if not 1 <= len(cases) <= 3 or any(not isinstance(case, BenchmarkCase) for case in cases):
        raise ValueError("每次先测 1–3 个显式 BenchmarkCase，再决定后续规模")
    if len({case.id for case in cases}) != len(cases):
        raise ValueError("case id 重复")
    if not variants or len(set(variants)) != len(variants) or set(variants) - set(ALL_VARIANTS):
        raise ValueError("variant 须是 native/platform/map/memory/routing/collaboration/full 的不重复子集")
    runs_per_variant = {variant:2 if variant in COLLABORATIVE_VARIANTS else 1 for variant in variants}
    planned_runs = len(cases) * sum(runs_per_variant.values())
    if planned_runs > max_runs:
        raise ValueError("计划超出 max_runs；先缩小有界样本，不截断或隐藏样本")
    if not isinstance(runtime, str) or not runtime.strip():
        raise ValueError("须明确选择 Runtime，不自动发现/接管原生会话")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 600:
        raise ValueError("timeout 须为 0–600 秒之间的有限正数")
    if {"routing", "full"} & set(variants) and not bindings:
        raise ValueError("routing/full 消融须明确提供执行绑定，不创建新模型池")
    if {"memory", "full"} & set(variants) and any(not case.memories for case in cases):
        raise ValueError("memory/full 消融须明确提供 seeded memories，不伪造知识来源")
    if context_index_factory is not None:
        if not callable(context_index_factory):
            raise ValueError("context_index_factory 须为可信宿主 callback，不从配置导入代码")
        if not {"memory", "full"} & set(variants):
            raise ValueError("向量索引只用于显式 memory/full 消融，不改变其他基线")
    collaborative = bool(set(variants) & set(COLLABORATIVE_VARIANTS))
    if collaborative and any(case.handoff_goal is None for case in cases):
        raise ValueError("collaboration/full 需显式 handoff_goal，不自动生成子任务或复制原目标")
    if collaborative and execute and not callable(handoff_verifier):
        raise ValueError("协作执行需独立 handoff_verifier，不能用原生 success 冒充交付")
    prepared_bindings = {}
    for tier, binding in (bindings or {}).items():
        if isinstance(binding, RuntimeBinding):
            options = dict(binding.options)
            selected_timeout = options.get("timeout", timeout)
            if type(selected_timeout) not in (int, float) or not math.isfinite(selected_timeout) or not 0 < selected_timeout <= timeout:
                raise ValueError("路由绑定 timeout 不能超过本次评测的明确时限")
            if options.get("access", "read-write") != "read-write" or options.get("terminal", False):
                raise ValueError("此对照只比较相同 read-write/batch 权限模式，不把 PTY 或权限改变混入消融")
            options["timeout"] = selected_timeout
            prepared_bindings[tier] = RuntimeBinding(binding.runtime, binding.model, binding.profile_id, options)
        else:
            prepared_bindings[tier] = binding
    plan = {"schema":"agentos.benchmark-plan/1", "execute":execute,
            "cases":[case.id for case in cases], "variants":list(variants),
            "planned_runs":planned_runs, "planned_attempts":len(cases)*len(variants),
            "runs_per_variant":runs_per_variant,
            "collaboration_stages":["handoff", "independent_verification_and_export", "coordinator"] if collaborative else [],
            "runtime":runtime, "requested_model":model,
            "memory_retrieval":"host_local_vector_and_fts5" if context_index_factory is not None else "sqlite_fts5",
            "timeout":timeout, "isolation":"fresh_directory_not_os_sandbox",
            "baseline":"native_cli_via_same_process_adapter_not_unwrapped_cli"}
    if not execute:
        return plan
    if not callable(verifier):
        raise ValueError("执行前必须有可信宿主的独立验收 callback，不从配置导入代码")
    root = Path(output).expanduser().resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    private_json(root / "plan.json", plan)
    factory = runtime_factory or runtime_for
    records = []
    stopped = False  # 权限与启动事实不明可能属于整个宿主，不跨 case 再次尝试。
    for case in cases:
        for variant in variants:
            if stopped:
                append_json(root / "not-run.jsonl", {"task_id":case.id, "variant":variant,
                            "measurement_status":"not_run", "reason":"prior_permission_denial_or_unknown_execution"})
                continue
            started = time.monotonic()
            directory = root / case.id / variant
            workspace, home = directory / "workspace", directory / "state"
            workspace.mkdir(mode=0o700, parents=True)
            for name, content in case.files.items():
                path = workspace.joinpath(*fixture_path(name).parts)
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    stream.write(content)
            result, error, interrupted = {}, None, None
            workflow = None
            vector_index = {"requested":context_index_factory is not None and variant in {"memory", "full"},
                            "index_result":None}
            native_started = False
            state = "unknown"
            setup_done = time.monotonic()
            execution_started = None
            try:
                if variant == "native":
                    adapter = factory(runtime, home)
                    try:
                        request = RuntimeRequest("bench_"+uuid.uuid4().hex, case.goal, workspace, model=model, timeout=timeout)
                        setup_done = execution_started = time.monotonic()
                        native_started = None  # start 抛错时不能猜测已经启动还是未启动。
                        adapter.start(request)
                        native_started = True
                        result = adapter.wait(request.run_id).to_dict()
                        state = "process_exited"
                    finally:
                        adapter.close()
                else:
                    with ExitStack() as resources:
                        index = None
                        if vector_index["requested"]:
                            index = context_index_factory(home / "vector-index")
                            resources.callback(index.close)
                        api = resources.enter_context(Platform(home, runtime_factory=factory, context_index=index))
                        selected = api.workspaces.attach(workspace)
                        task = api.tasks.create(selected.id, case.goal, acceptance=["可信宿主在运行结束后独立验收实际产物"])
                        if variant in {"map", "full"}:
                            api.scan(selected.id)
                        if variant in {"memory", "full"}:
                            engine = api.context(workspace_id=selected.id)
                            scope = engine.workspace_scope(selected.id)
                            record_ids = [engine.write(scope, content, source="benchmark_explicit_fixture")["id"]
                                          for content in case.memories]
                            if index is not None:
                                indexed = index.index(api.store, scope, record_ids)
                                if not isinstance(indexed, dict) or type(indexed.get("indexed")) is not int or indexed["indexed"] != len(record_ids):
                                    raise ValueError("context index 须确认所有显式 seeded memories 已索引")
                                if len(json.dumps(indexed, allow_nan=False).encode()) > 16_384:
                                    raise ValueError("context index 收据超出 16 KiB，不启动 Runtime")
                                vector_index["index_result"] = indexed
                        setup_done = execution_started = time.monotonic()
                        if variant in COLLABORATIVE_VARIANTS:
                            workflow = collaborative_run(api, task, case, workspace, runtime=runtime,
                                model=model, timeout=timeout, bindings=prepared_bindings, profiles=profiles,
                                routed=variant == "full", handoff_verifier=handoff_verifier)
                            result, state = workflow["result"], workflow["state"]
                            native_started, error, interrupted = workflow["native_started"], workflow["error"], workflow["interrupted"]
                            stopped = stopped or workflow["halt"]
                        else:
                            native_started = None
                            try:
                                if variant == "routing":
                                    run = execute_proposal(api, task.id, case.features, bindings=prepared_bindings, profiles=profiles, transport="native")
                                else:
                                    run = api.run(task.id, runtime, model=model, timeout=timeout)
                            except BaseException:
                                actual = api.tasks.runs(task.id)
                                if len(actual) == 1:
                                    result, state = actual[0].result, actual[0].status
                                    native_started = False if result.get("execution_kind") == "in_process" else result.get("native_started")
                                raise
                            result, state = run.result, run.status
                            native_started = False if result.get("execution_kind") == "in_process" else result.get("native_started")
            except BaseException as exc:
                error = {"type":type(exc).__name__, "message":str(exc)}
                if not isinstance(exc, Exception):
                    interrupted = exc
                if isinstance(exc, PermissionError):
                    state = "blocked"
                if native_started is None:
                    stopped = True
            execution_done = time.monotonic()
            if execution_started is None:
                setup_done = execution_started = execution_done
            observed = workflow["observations"] if workflow is not None else observe_safely(result, home)
            denied = observed.get("permission_denied") is True or state == "blocked"
            unknown_execution = native_started is not False and not observed.get("events_complete", False)
            stopped = stopped or denied or unknown_execution
            verdict, verifier_error = Verification(None), None
            if (not denied and not unknown_execution and interrupted is None
                    and (workflow is None or (workflow["ready_for_verifier"] and not workflow["halt"]))):
                try:
                    verdict = verifier(case, workspace)
                    if not isinstance(verdict, Verification):
                        raise ValueError("verifier 必须返回 Verification，不接受 Agent 的 success 或退出码")
                except Exception as exc:
                    verdict = Verification(None)
                    verifier_error = {"type":type(exc).__name__, "message":str(exc)}
            row = {"variant":variant, "task_id":case.id, "attempt":1,
                   "goal_verified":verdict.goal_verified, "acceptance_evidence":verdict.evidence,
                   "elapsed_seconds":time.monotonic()-started, "setup_seconds":setup_done-started,
                   "execution_seconds":execution_done-execution_started,
                   "cost_usd":None, "human_interventions":None, "knowledge_reuse":None,
                   "process_exit_code":result.get("process_exit_code"), "execution_status":state,
                   "native_started":native_started, "error":error, "verifier_error":verifier_error,
                   "native_result":result, "observations":observed,
                   "workspace":str(workspace), "state_home":str(home),
                   "memory_mode":"seeded_shared_knowledge" if variant in {"memory", "full"} else "empty",
                   "vector_index":vector_index,
                   "planned_runs":runs_per_variant[variant],
                   "native_invocations":workflow["native_invocations"] if workflow is not None else (None if native_started is None else int(native_started)),
                   "stages":workflow["stages"] if workflow is not None else [],
                   "handoff_verification":workflow["handoff_verification"] if workflow is not None else None,
                   "unrun_stages":[name for name in ("handoff", "coordinator")
                                   if name not in {stage["stage"] for stage in workflow["stages"]}] if workflow is not None else [],
                   "automatic_replay":False}
            private_json(directory / "result.json", row)
            append_json(root / "attempts.jsonl", row)
            records.append(row)
            if interrupted is not None:
                raise interrupted
    return {"plan":plan, "records":records, "output":str(root)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runtime", required=True)
    parser.add_argument("--model")
    parser.add_argument("--variant", action="append", choices=ALL_VARIANTS)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--max-runs", type=int, default=5)
    args = parser.parse_args(argv)
    try:
        if args.manifest.stat().st_size > 4 * 1024 * 1024:
            raise ValueError("manifest 超过 4 MiB；先缩小样本")
        document = json.loads(args.manifest.read_text(encoding="utf-8"))
        cases, expectations, handoff_expectations = [], {}, {}
        collaborative = bool(set(args.variant or ()) & set(COLLABORATIVE_VARIANTS))
        for item in document["cases"]:
            cases.append(BenchmarkCase(item["id"], item["goal"], item["files"], tuple(item.get("memories", ())),
                TaskFeatures(**item.get("features", {})), handoff_goal=item.get("handoff_goal"),
                handoff_features=TaskFeatures(**item["handoff_features"]) if item.get("handoff_features") is not None else None))
            expected = item.get("expected", {})
            if not isinstance(expected, dict) or not expected:
                raise ValueError("CLI 每例须有独立 expected 文件内容，不能只检验退出码")
            for name, content in expected.items():
                fixture_path(name)
                if not isinstance(content, str) or len(content.encode()) > MAX_FILE:
                    raise ValueError("expected 须是有界文件内容")
            expectations[item["id"]] = expected
            if collaborative:
                handoff_expected = item.get("handoff_expected")
                if not isinstance(handoff_expected, dict) or not handoff_expected:
                    raise ValueError("collaboration/full 每例需显式 handoff_expected 工件验收，不接受原生 success 代替")
                for name, content in handoff_expected.items():
                    fixture_path(name)
                    if not isinstance(content, str) or len(content.encode()) > MAX_FILE:
                        raise ValueError("handoff_expected 须是有界文件内容")
                handoff_expectations[item["id"]] = handoff_expected
        def verify_files(expected, directory):
            for name, content in expected.items():
                path = directory.joinpath(*fixture_path(name).parts)
                if not path.resolve().is_relative_to(directory.resolve()) or path.is_symlink() or not path.is_file():
                    return Verification(False, f"缺失或逃逸的验收文件：{name}")
                if path.stat().st_size > MAX_FILE or path.read_bytes() != content.encode():
                    return Verification(False, f"文件内容不匹配：{name}")
            return Verification(True, "宿主逐字节核对显式工件：" + json.dumps(list(expected), ensure_ascii=False)
                                + "；实际数据在当前 workspace 工件中，验收答案不注入模型")
        def verify(case, directory):
            return verify_files(expectations[case.id], directory)
        def verify_handoff(case, directory):
            return verify_files(handoff_expectations[case.id], directory)
        configured_bindings = {}
        for tier, item in document.get("bindings", {}).items():
            if set(item) - {"runtime", "model", "profile_id", "options"} or set(item.get("options", {})) - {"timeout", "access"}:
                raise ValueError("CLI binding 只允许原生 Runtime/model/profile_id 与 timeout/access，不导入代码或 executable")
            configured_bindings[tier] = RuntimeBinding(**item)
        result = run_benchmark(cases, args.output, runtime=args.runtime, model=args.model,
            variants=args.variant or ("native", "platform"), execute=args.execute, verifier=verify,
            timeout=args.timeout, max_runs=args.max_runs, bindings=configured_bindings,
            profiles=[ModelProfile(**item) for item in document.get("profiles", [])],
            handoff_verifier=verify_handoff if collaborative else None)
        print(json.dumps(result["plan"] if args.execute else result, ensure_ascii=False, allow_nan=False))
        return 0
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(2, f"评测未执行或失败，保留已有记录：{exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
