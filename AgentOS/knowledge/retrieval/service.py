"""显式启动的同用户 Unix 查询服务；单进程复用本地模型，不另建调度器。

启动方固定项目、状态根、对象范围和模型配置。客户端只能 search/status/shutdown，
不能提供根、scope、缓存、模型或资源预算。资源租约保持到显式退出；这是逐请求采样
与 CPU 亲和性约束，不是 cgroup 内核隔离。没有自动常驻、模型下载或收费后端。
"""
from __future__ import annotations

import json
import math
import os
import signal
import socket
import sqlite3
import stat
import struct
import threading
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

from AgentOS.coop import resource_budget
from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.knowledge.retrieval import index, retrieval, semantic

MAX_REQUEST_BYTES = 16 * 1024
MAX_RESPONSE_BYTES = 256 * 1024
IO_TIMEOUT_SECONDS = 5.0


class ServiceError(AgentOSError):
    """具名的共享服务启动、协议或传输失败。"""


def _error(kind: str, detail: str) -> dict:
    return {"status": "ERROR", "error": {"kind": kind, "detail": detail}}


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ServiceError(f"JSON字段重复：{key}")
        result[key] = value
    return result


def _read_frame(connection: socket.socket, maximum: int) -> dict:
    with connection.makefile("rb") as reader:
        data = reader.readline(maximum + 1)
    if len(data) > maximum:
        raise ServiceError(f"JSON消息超过{maximum}字节上限")
    if not data.endswith(b"\n"):
        raise ServiceError("请求未在超时前提供完整换行JSON消息")
    try:
        result = json.loads(data, object_pairs_hook=_pairs)
    except (UnicodeError, ValueError) as exc:
        raise ServiceError("消息不是有效UTF-8 JSON") from exc
    if not isinstance(result, dict):
        raise ServiceError("JSON消息必须是对象")
    return result


def _send_frame(connection: socket.socket, result: dict, maximum: int) -> None:
    data = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n"
    if len(data) > maximum:
        raise ServiceError(f"JSON结果超过{maximum}字节；缩小查询limit或通过原CLI定向读取")
    connection.sendall(data)


def _socket_path(socket_path) -> Path:
    raw = Path(socket_path).absolute()
    parent = raw.parent.resolve(strict=True)
    path = parent / raw.name
    if len(os.fsencode(path)) >= 104:
        raise ServiceError("Unix socket路径过长；请选择项目内较短的独占路径")
    if parent.stat().st_uid != os.getuid() or parent.stat().st_mode & 0o022:
        raise ServiceError("socket父目录必须属于当前用户且不能由其他用户写入")
    if os.path.lexists(path):
        raise ServiceError("socket路径已有对象；保留原对象，不自动清理或覆盖")
    return path


def _same_uid(connection: socket.socket) -> bool:
    if not hasattr(socket, "SO_PEERCRED"):
        raise ServiceError("平台缺少SO_PEERCRED，不能验证Unix客户端身份")
    _, uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return uid == os.getuid()


def _unlink_owned(path: Path, identity: tuple[int, int]) -> None:
    try:
        current = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISSOCK(current.st_mode) and (current.st_dev, current.st_ino) == identity:
        path.unlink()


@contextmanager
def _signals(stop):
    previous = {}
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, lambda _sig, _frame: stop.set())
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def serve(socket_path, *, repo_root, root, scope, partitions=None, model_name="",
          model_cache="", cpu_units=1, memory_budget_mb=2048, method="") -> dict:
    """阻塞直到shutdown/终止信号；一次只执行一个查询，后续客户端复用模型缓存。"""
    if threading.current_thread() is not threading.main_thread():
        raise ServiceError("服务须在独立进程主线程显式启动，以正确管理信号和资源租约")
    if not isinstance(scope, str) or not scope or any(char in scope for char in "*?[]"):
        raise ServiceError("共享服务必须声明固定的非空精确scope")
    for name, value in (("cpu_units", cpu_units), ("memory_budget_mb", memory_budget_mb)):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ServiceError(f"{name}必须是正整数")
    repo = Path(repo_root).resolve(strict=True)
    state = Path(persistence.store_root(str(root))).resolve(strict=True)
    if not repo.is_dir() or not state.is_dir():
        raise ServiceError("项目和状态根必须是已有目录")
    allowed = index._validate_partitions(partitions)
    method = method or ("hybrid" if model_name else "lexical")
    if method not in ("lexical", "vector", "graph", "hybrid", "semantic"):
        raise ServiceError("method须为lexical/vector/graph/hybrid/semantic")
    if (method == "semantic" and not model_name) or (model_name and method not in ("hybrid", "semantic")):
        raise ServiceError("显式模型只用于hybrid/semantic；semantic必须声明模型和本地缓存")
    if model_name and (not model_cache or not Path(model_cache).is_dir()):
        raise ServiceError("已指定模型时必须提供现有本地缓存；服务不下载模型")
    cache = str(Path(model_cache).resolve()) if model_cache else ""
    path = _socket_path(socket_path)
    stop = threading.Event()
    server_id = uuid.uuid4().hex
    binding = {"repo_root": str(repo), "root": str(state), "scope": scope,
               "partitions": list(allowed)}
    completed = 0
    saved_threads = {key: os.environ.get(key) for key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS")}
    state_dir = resource_budget.default_state_dir()
    budget = resource_budget.Admission.inherited(state_dir, cpu_units, memory_budget_mb)
    if budget is not None:
        if budget.metrics()["minimum_memory_mb"] < resource_budget.quantize_memory_mb(memory_budget_mb):
            raise ServiceError("父租约最低内存不足；以minimum-memory-mb保留服务声明预算后再启动")
    else:
        budget = resource_budget.Admission(
            state_dir, cpu_units, memory_budget_mb, 2048,
            resource_budget._host_resources, label=f"knowledge-service:{scope}",
            minimum_cpu=cpu_units, minimum_memory_mb=memory_budget_mb)
    try:
        with ExitStack() as cleanup:
            cleanup.enter_context(budget.acquire(timeout=0))
            cleanup.callback(semantic.clear_model_cache)
            for key in saved_threads:
                os.environ[key] = str(budget.cpu)
            cleanup.enter_context(_signals(stop))
            listener = cleanup.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
            listener.bind(str(path))
            created = path.lstat()
            cleanup.callback(_unlink_owned, path, (created.st_dev, created.st_ino))
            path.chmod(0o600)
            listener.listen(8)
            listener.settimeout(0.25)
            while not stop.is_set():
                try:
                    connection, _ = listener.accept()
                except TimeoutError:
                    continue
                with connection:
                    connection.settimeout(IO_TIMEOUT_SECONDS)
                    try:
                        if not _same_uid(connection):
                            response = _error("ACCESS_DENIED", "仅允许同uid客户端")
                        else:
                            message = _read_frame(connection, MAX_REQUEST_BYTES)
                            extra = set(message) - {"action", "query", "limit", "expected_server_id"}
                            if extra:
                                raise ServiceError("客户端不能覆盖启动配置或传入额外字段")
                            if message.get("expected_server_id", server_id) != server_id:
                                raise ServiceError("SERVER_INSTANCE_CHANGED：服务已重启或错绑；须由启动方重新核对固定读域")
                            action = message.get("action", "search")
                            if action == "shutdown":
                                stop.set()
                                response = {"status": "STOPPING", "pid": os.getpid()}
                            elif action == "status":
                                response = {"status": "READY", "pid": os.getpid(), "scope": scope,
                                            "server_id": server_id, "binding": binding,
                                            "partitions": list(allowed), "model_name": model_name, "method": method,
                                            "model_state": "LOADED" if semantic._LOADED_MODELS else "NOT_LOADED",
                                            "completed_queries": completed, "resources": budget.metrics()}
                            elif action == "search":
                                query, limit = message.get("query", ""), message.get("limit", 10)
                                if not isinstance(query, str) or not query.strip() or len(query.encode("utf-8")) > 4096:
                                    raise ServiceError("query须为不超过4 KiB的非空文本")
                                if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
                                    raise ServiceError("limit须为1..50的整数")
                                pressure = budget.resource_error()
                                if pressure:
                                    stop.set()
                                    response = _error("RESOURCE_LIMIT", pressure)
                                else:
                                    result = retrieval.search(query, str(state), repo_root=repo,
                                        scope=scope, partitions=list(allowed), limit=limit,
                                        model_name=model_name, model_cache=cache, method=method)
                                    pressure = budget.resource_error()
                                    if pressure:
                                        stop.set()
                                        response = _error("RESOURCE_LIMIT", pressure)
                                    else:
                                        completed += 1
                                        response = {"status": "OK", "pid": os.getpid(), "result": result,
                                                    "server_id": server_id,
                                                    "execution_mode": "shared_process_query_service",
                                                    "resource_admission": "HELD_UNTIL_SHUTDOWN"}
                            else:
                                raise ServiceError("action须为search/status/shutdown")
                        _send_frame(connection, response, MAX_RESPONSE_BYTES)
                    except (AgentOSError, ValueError, OSError, sqlite3.Error) as exc:
                        # 协议/坏件不变成成功；连接损坏时仍继续服务其他合法客户端。
                        response = _error("REQUEST_FAILED", str(exc))
                        try:
                            _send_frame(connection, response, MAX_RESPONSE_BYTES)
                        except (OSError, ServiceError):
                            pass  # 对方已断开；没有可接收该错误的连接，不重复请求。
        return {"status": "STOPPED", "completed_queries": completed}
    finally:
        for key, value in saved_threads.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def validate_binding(description, *, repo_root, root, scope, partitions) -> str:
    """客户端共用的精确启动域核对；返回实例ID，不创建权限或运行状态。"""
    expected = {"repo_root": str(Path(repo_root).resolve(strict=True)),
                "root": str(Path(persistence.store_root(str(root))).resolve(strict=True)),
                "scope": scope, "partitions": list(index._validate_partitions(partitions))}
    actual = description.get("binding", {})
    if (description.get("status") != "READY" or not isinstance(actual, dict)
            or {key: actual.get(key) for key in expected if key != "partitions"}
            != {key: value for key, value in expected.items() if key != "partitions"}
            or not isinstance(actual.get("partitions"), list)
            or sorted(actual["partitions"]) != sorted(expected["partitions"])):
        raise ServiceError("SERVICE_BINDING_MISMATCH：项目/状态根/scope/分区与固定服务不一致")
    server_id = description.get("server_id")
    if not isinstance(server_id, str) or not server_id:
        raise ServiceError("SERVICE_BINDING_UNAVAILABLE：服务缺少实际启动实例标识")
    return server_id


def request(socket_path, query="", *, action="search", limit=10,
            expected_server_id="", timeout_seconds=120.0) -> dict:
    """单次有界请求；实例ID只防错绑，不授予权限，等待结果与帧I/O超时分开。"""
    if action not in ("search", "status", "shutdown"):
        raise ServiceError("action须为search/status/shutdown")
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds) or not 1 <= timeout_seconds <= 300):
        raise ServiceError("timeout_seconds须为1..300秒的有限数值")
    message = {"action": action, "query": query, "limit": limit}
    if expected_server_id:
        message["expected_server_id"] = expected_server_id
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(IO_TIMEOUT_SECONDS)
        try:
            connection.connect(os.fspath(socket_path))
            _send_frame(connection, message, MAX_REQUEST_BYTES)
            connection.settimeout(timeout_seconds if action == "search" else IO_TIMEOUT_SECONDS)
            return _read_frame(connection, MAX_RESPONSE_BYTES)
        except (OSError, ValueError) as exc:
            raise ServiceError(f"共享查询服务传输失败：{type(exc).__name__}: {exc}") from exc
